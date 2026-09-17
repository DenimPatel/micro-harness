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
# Two literals, one place to add a tool: the schema sent to the model, and the
# function that answers it.

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file and return its contents.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write text to a file, replacing it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_bash",
            "description": "Run a shell command and return exit code, stdout and stderr.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
]

TOOL_FUNCS = {
    "read_file": read_file,
    "write_file": write_file,
    "run_bash": run_bash,
}

MUTATING_TOOLS = {"write_file", "run_bash"}  # read_file runs unasked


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
    if name not in TOOL_FUNCS:
        return "error: unknown tool %r" % name
    try:
        arguments = json.loads(arguments_json)
    except json.JSONDecodeError as error:
        return "error: invalid JSON arguments: %s" % error
    if not isinstance(arguments, dict):
        return "error: arguments must be a JSON object"
    if name in MUTATING_TOOLS and not approve("%s(%s)" % (name, arguments_json)):
        return "user denied this call"
    try:
        return str(TOOL_FUNCS[name](**arguments))
    except Exception as error:  # a bad path is a tool result, not a crash
        return "error: %s: %s" % (type(error).__name__, error)


# --- system prompt ----------------------------------------------------------
# Deliberately unimpressive: prompt engineering is orthogonal to the loop.

SYSTEM_PROMPT = (
    "You are a coding agent working in the current directory.\n"
    "Your tools are read_file, write_file and run_bash.\n"
    "Prefer small steps: read before you write, run what you write.\n"
    "Use run_bash for listing files, searching, and editing.\n"
    "When a tool fails, read the error and try a different approach.\n"
    "You cannot ask the user questions; the y/n approval prompt is theirs.\n"
    "When you are done, say briefly what you did and what you verified.\n"
)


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
            msg = call_model(messages, TOOLS)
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
