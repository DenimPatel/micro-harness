"""micro-harness: an agent harness in one file.

An agent is a while-loop around a chat completion that may call functions.
Everything else is ergonomics and safety layered on that loop.
"""

# --- config -----------------------------------------------------------------

import json
import os
import signal
import subprocess
import sys
import urllib.error
import urllib.request

# Any OpenAI-shaped endpoint works here.
BASE_URL = os.environ.get("MICRO_BASE_URL", "https://openrouter.ai/api/v1")
MODEL = os.environ.get("MICRO_MODEL", "deepseek/deepseek-v4.1-flash-1214")

try:
    API_KEY = os.environ["OPENROUTER_API_KEY"]
except KeyError:
    sys.exit("error: OPENROUTER_API_KEY is not set (export OPENROUTER_API_KEY=...)")

MAX_STEPS = 12  # tool-call rounds per user turn; bounds the cost of a stuck model
COMMAND_TIMEOUT = 60  # seconds per shell command
MAX_TOOL_OUTPUT = 4000  # characters; one unbounded `cat` can end the session


# --- model call -------------------------------------------------------------

def call_model(messages, tools):
    """POST the whole message list and return the assistant message verbatim."""
    body = json.dumps({"model": MODEL, "messages": messages, "tools": tools})
    request = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=body.encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + API_KEY,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as error:
        # Silent API errors are the most confusing failure mode for a beginner.
        raise RuntimeError("%s %s" % (error.code, error.read().decode()))
    # OpenRouter can also report a failure in the body of a 200 response.
    error = payload.get("error") or payload["choices"][0].get("error")
    if error:
        raise RuntimeError(error)
    return payload["choices"][0]["message"]


# --- the tool ---------------------------------------------------------------
# One tool is enough: cat reads, a heredoc writes, grep searches, sed edits.
# Dedicated file tools are ergonomics, not capability.

def run_bash(command):
    process = subprocess.Popen(
        ["bash", "-c", command], errors="replace",
        stdin=subprocess.DEVNULL,  # the keyboard belongs to the user, not the command
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,  # its own process group, so children can be killed too
    )
    try:
        stdout, stderr = process.communicate(timeout=COMMAND_TIMEOUT)
        status = "exit %d" % process.returncode
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as reason:
        os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate()  # whatever it printed before the kill
        if isinstance(reason, KeyboardInterrupt):
            status = "killed: interrupted by the user"
        else:
            status = "killed: timed out after %d seconds" % COMMAND_TIMEOUT
    return "%s\nstdout:\n%s\nstderr:\n%s" % (status, stdout, stderr)


# What the model sees: a name, a description, and a JSON schema for the arguments.
TOOL_SCHEMAS = [{
    "type": "function",
    "function": {
        "name": "run_bash",
        "description": "Run a bash command and return exit code, stdout and stderr.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
}]


# --- truncation -------------------------------------------------------------

def truncate(text, n=MAX_TOOL_OUTPUT):
    """Keep the head and tail; the middle is what usually does not matter."""
    if len(text) <= n:
        return text
    half = n // 2
    return "%s\n... [%d characters truncated] ...\n%s" % (
        text[:half], len(text) - n, text[-half:],
    )


# --- approval ---------------------------------------------------------------
# This y/n prompt is the whole of the harness's safety story: nothing runs without
# it. A denial is not an exception: it returns a string to the model, which can adapt.

def approve():
    try:
        answer = input("approve? [y/N] ")
    except (EOFError, KeyboardInterrupt):  # Ctrl-D or Ctrl-C is a denial, not a crash
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


# --- tool dispatch ----------------------------------------------------------
# The one genuine validation boundary: arguments arrive as a model-authored JSON
# string and may be malformed or name an unknown tool. Failures are data for the
# model, not crashes for the user.

def run_tool(name, arguments_json):
    try:
        if name != "run_bash":
            return "error: unknown tool %s" % name
        arguments = json.loads(arguments_json)
        # Shown as escaped JSON so control characters cannot disguise a command.
        print("\n[%s %s]" % (name, json.dumps(arguments)))
        if not approve():
            return "user denied this call"
        return run_bash(**arguments)
    except Exception as error:  # bad JSON or wrong arguments
        return "error: %s: %s" % (type(error).__name__, error)


# --- system prompt ----------------------------------------------------------
# Deliberately unimpressive: prompt engineering is orthogonal to the loop.

SYSTEM_PROMPT = """\
You are a coding agent working in the current directory.
Your only tool is run_bash. Use it to read, search, write and run files.
Prefer small steps: read before you write, run what you write.
When a command fails, read the error and try a different approach.
You cannot ask the user questions; the y/n approval prompt is theirs.
When you are done, say briefly what you did and what you verified.
"""


# --- the harness ------------------------------------------------------------

def main():
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    print("micro-harness. Ctrl-C stops the current step, Ctrl-D exits.")
    while True:
        try:
            user = input("\nyou> ")
        except KeyboardInterrupt:  # clear the line, keep the conversation
            continue
        except EOFError:
            print()
            break
        if not user.strip():
            continue
        # Outer loop: one user turn. messages is the agent's entire memory.
        messages.append({"role": "user", "content": user})

        for _ in range(MAX_STEPS):
            try:
                msg = call_model(messages, TOOL_SCHEMAS)
            except KeyboardInterrupt:
                print("\n[interrupted]")
                break
            except Exception as error:  # a failed request should not end the session
                print("\n[model call failed: %s]" % error)
                break
            # Invariant 1: append the assistant message verbatim, tool_calls and all.
            messages.append(msg)

            if msg.get("content"):  # may accompany tool calls, not just end the turn
                print("\n" + msg["content"])
            if not msg.get("tool_calls"):
                break

            # Invariant 2: every tool_call gets exactly one matching role:"tool"
            # result, or the next request is rejected. No skipping, no reordering.
            for call in msg["tool_calls"]:
                function = call["function"]
                result = truncate(run_tool(function["name"], function["arguments"]))
                # Show what the model sees, minus control codes that could redraw
                # the screen.
                print("".join(c for c in result if c.isprintable() or c in "\n\t"))
                messages.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": result,
                })
        else:
            # MAX_STEPS exists so a model looping on a failing command stops costing.
            print("\n[stopped: reached MAX_STEPS tool rounds]")

        # Invariant 3: messages is append-only and resent in full every request.
        # Its growth is why real harnesses need compaction.


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ninterrupted")
