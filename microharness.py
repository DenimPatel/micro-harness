"""micro-harness: an agent harness in one file.

An agent is a while-loop around a chat completion that may call functions.
Everything else is ergonomics and safety layered on that loop.
"""

# --- config -----------------------------------------------------------------

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

BASE_URL = "https://api.deepseek.com"  # any OpenAI-shaped endpoint works here
MODEL = "deepseek-chat"

try:
    API_KEY = os.environ["DEEPSEEK_API_KEY"]
except KeyError:
    sys.exit("error: DEEPSEEK_API_KEY is not set (export DEEPSEEK_API_KEY=...)")

MAX_STEPS = 12  # tool-call rounds per user turn; bounds the cost of a stuck model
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
        with urllib.request.urlopen(request) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as error:
        # Silent API errors are the most confusing failure mode for a beginner.
        raise RuntimeError(
            "model call failed: %s %s" % (error.code, error.read().decode())
        )
    return payload["choices"][0]["message"]


# --- tools ------------------------------------------------------------------
# read/write/shell is a complete substrate: list_files, grep and edit are all
# shell one-liners. Shipping them would be ergonomics, not capability.

def read_file(path):
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def write_file(path, content):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)
    return "wrote %d bytes to %s" % (len(content.encode()), path)


def run_bash(command):
    completed = subprocess.run(
        command, shell=True, capture_output=True, text=True, timeout=60
    )
    return "exit %d\nstdout:\n%s\nstderr:\n%s" % (
        completed.returncode, completed.stdout, completed.stderr,
    )


# --- tool registration ------------------------------------------------------
# One row per tool: function, description, typed arguments, and whether it
# mutates the world. The schema the model sees and the dispatch table both come
# from this, so adding a tool is adding one row.

JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def tool(fn, description, params, mutating=False):
    """Build the JSON schema for fn from a {argument: python_type} table."""
    properties = {key: {"type": JSON_TYPES[kind]} for key, kind in params.items()}
    function = {
        "name": fn.__name__,
        "description": description,
        "parameters": {"type": "object", "required": list(params),
                       "properties": properties},
    }
    return {"fn": fn, "mutating": mutating,
            "schema": {"type": "function", "function": function}}


TOOLS = dict(
    read_file=tool(read_file, "Read a text file and return its contents.",
                   {"path": str}),
    write_file=tool(write_file, "Write text to a file, replacing it.",
                    {"path": str, "content": str}, mutating=True),
    run_bash=tool(run_bash, "Run a shell command and return exit code, stdout and stderr.",
                  {"command": str}, mutating=True),
)
TOOL_SCHEMAS = [spec["schema"] for spec in TOOLS.values()]  # what the model sees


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
# This y/n prompt is the whole of the harness's safety story. A denial is not
# an exception: it returns a string to the model, which can adapt.

def approve(summary):
    try:
        answer = input("approve %s? [y/N] " % summary)
    except EOFError:  # end of input is a denial, not a crash
        return False
    return answer.strip().lower() in ("y", "yes")


# --- tool dispatch ----------------------------------------------------------
# The one genuine validation boundary: arguments arrive as a model-authored JSON
# string and may be malformed or name an unknown tool. Failures are data for the
# model, not crashes for the user.

def run_tool(name, arguments_json):
    try:
        spec = TOOLS[name]
        arguments = json.loads(arguments_json)
        if spec["mutating"] and not approve("%s(%s)" % (name, arguments_json)):
            return "user denied this call"
        return str(spec["fn"](**arguments))
    except (json.JSONDecodeError, TypeError, KeyError) as error:
        # Unknown tool, malformed JSON, non-object JSON (`**` needs a mapping),
        # or argument names that do not match the signature.
        return "error: bad tool call %s: %s" % (name, error)
    except Exception as error:  # a bad path is a tool result, not a crash
        return "error: %s: %s" % (type(error).__name__, error)


# --- system prompt ----------------------------------------------------------
# Deliberately unimpressive: prompt engineering is orthogonal to the loop.

SYSTEM_PROMPT = """\
You are a coding agent working in the current directory.
Your tools are read_file, write_file and run_bash.
Prefer small steps: read before you write, run what you write.
Use run_bash for listing files, searching, and editing.
When a tool fails, read the error and try a different approach.
You cannot ask the user questions; the y/n approval prompt is theirs.
When you are done, say briefly what you did and what you verified.
"""


# --- the harness ------------------------------------------------------------

def main():
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    print("micro-harness. Ctrl-C or Ctrl-D to exit.")
    while True:
        try:
            user = input("\nyou> ")
        except EOFError:
            print()
            break
        if not user.strip():
            continue
        # Outer loop: one user turn. messages is the agent's entire memory.
        messages.append({"role": "user", "content": user})

        for _ in range(MAX_STEPS):
            msg = call_model(messages, TOOL_SCHEMAS)
            # Invariant 1: append the assistant message verbatim, tool_calls and all.
            messages.append(msg)

            if not msg.get("tool_calls"):
                print("\n" + (msg.get("content") or ""))
                break

            # Invariant 2: every tool_call gets exactly one matching role:"tool"
            # result, or the next request is rejected. No skipping, no reordering.
            for call in msg["tool_calls"]:
                function = call["function"]
                result = run_tool(function["name"], function["arguments"])
                messages.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": truncate(result),
                })
        else:
            # MAX_STEPS exists so a model looping on a failing tool stops costing money.
            print("\n[stopped: reached MAX_STEPS tool rounds]")

        # Invariant 3: messages is append-only and resent in full every request.
        # Its growth is why real harnesses need compaction.


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ninterrupted")
