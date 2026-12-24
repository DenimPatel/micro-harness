# micro-harness

An agent harness you can read in ten minutes: one Python file, one tool,
standard library only.

The thesis: **an agent is a while-loop around a chat completion that is allowed
to call functions.** Everything else is ergonomics and safety layered on that loop.

## Example: Flappy Bird

```text
you> write me a flappy bird game I can play in the terminal, as a bash script called flappy.sh -- without using any library
```

![Flappy Bird in a terminal: green pipes, a yellow bird and a score of 7](examples/flappy.png)

`deepseek-v4.1-flash-1214` wrote [`examples/flappy.sh`](examples/flappy.sh) and an
auto-player to test it. It took that prompt and one bug report. Here is the real
session, with long commands cut at `…` and some steps skipped at `[...]`:

```text
I'll start by checking what's available in the environment.

[run_bash {"command": "bash --version | head -2; echo \"---\"; uname -a; …"}]
approve? [y/N] y

[...]

[run_bash {"command": "cat > flappy.sh <<'SCRIPT_EOF'\n#!/usr/bin/env bash\n…"}]
approve? [y/N] y

[...]

Bot scored 18 without dying — the game is playable. Now testing death → game over → restart → quit, plus high-score persistence and frame rate.

[run_bash {"command": "cd . && cat > /tmp/deathtest.py <<'PY'\n…"}]
approve? [y/N] y

[stopped: reached MAX_STEPS tool rounds]

you> it works, but after game over the screen says SPACE = play again and SPACE does nothing, only R restarts. fix that, nothing else

[...]

SPACE now restarts and begins a new game immediately.
```

Play it with `bash examples/flappy.sh`.

## Run it

You need Python 3, bash and an [OpenRouter](https://openrouter.ai/keys) API key.

```sh
git clone https://github.com/DenimPatel/micro-harness
export OPENROUTER_API_KEY=sk-or-...
mkdir scratch && cd scratch
python3 ../micro-harness/microharness.py
```

The default model is `deepseek/deepseek-v4.1-flash-1214`; set `MICRO_MODEL` to use
another. Any OpenAI-shaped `/chat/completions`
endpoint works too: set `MICRO_BASE_URL`, and put that endpoint's key in
`OPENROUTER_API_KEY` (any value will do for a local server that ignores it).

## Safety

Every command waits for your y/n. That prompt is the entire safety story: there
is no sandbox. An approved command runs with your privileges and can reach any
file you can, and its output is sent to the model provider. The scratch directory
is a habit, not a boundary. Use a container if that matters to you.

## Why only bash

One tool is enough: `cat` reads, a heredoc writes, `grep` searches, `sed` edits.
Dedicated file tools make a model more reliable, not more capable.

## The loop, in prose

`messages` starts as just the system prompt and is the agent's entire memory.
Each user turn is appended, then the harness enters an inner loop of at most
`MAX_STEPS` steps. Each step calls the model with the full message list and
appends the assistant message **verbatim**. If that message has no `tool_calls`,
the turn is over. Otherwise every `tool_call` is run and answered by exactly one
`role: "tool"` message carrying a matching `tool_call_id`. The list is
append-only and resent in full on every request, which is why real harnesses
need compaction. Tool failures are returned as tool results, so the model can
recover instead of the process dying.

## What is deliberately missing

- **Streaming** — the whole reply arrives at once; real harnesses stream tokens.
- **Retries / backoff** — one flaky request ends the turn; real harnesses retry.
- **Context compaction** — `messages` grows forever; real harnesses summarise.
- **A permissions policy** — one y/n prompt, not a rule set per command and path.
- **Sandboxing** — the shell runs with your privileges, in your directory.
- **Session persistence and resume** — memory dies with the process.
- **Subagents** — one loop, no delegation or fan-out.
- **MCP** — the one tool is hardcoded, not discovered from a protocol.
- **Parallel tool execution** — calls run one at a time.
- **Token accounting** — no counts, no budget, no cost estimate.
- **Prompt caching** — the full list is resent and re-billed every step.
- **Structured file editing** — shell commands, not a search/replace tool.

These are the layers, not the core. To see them added back:

- [macro-harness](https://github.com/DenimPatel/macro-harness) — the same loop
  with these twelve put back, one module each.
- [deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) — a
  production harness, where the loop is the `core/agent-loop` package.

## License

[MIT](LICENSE)
