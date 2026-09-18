# micro-harness

An agent harness in one file, standard library only. The whole thing fits in a
sitting, so you can see what an agent minimally is before you see it scaled up
and made replaceable in a production harness.

The thesis: **an agent is a while-loop around a chat completion that is allowed
to call functions.** Everything else is ergonomics and safety layered on that loop.

## Run it

```sh
export DEEPSEEK_API_KEY=sk-...
python3 microharness.py
```

It runs shell commands in the current directory, so use a scratch directory:

```sh
mkdir /tmp/scratch && cd /tmp/scratch && python3 /path/to/microharness.py
```

Any OpenAI-shaped `/chat/completions` endpoint works: change `BASE_URL` and
`MODEL` in the config section.

## Anatomy

1. **Config** — base URL, model, API key, `MAX_STEPS`, `MAX_TOOL_OUTPUT`.
2. **`call_model`** — one POST of the whole message list; HTTP errors surface the body.
3. **Three tools** — `read_file`, `write_file`, `run_bash`, each a function plus a schema.
4. **`TOOLS`** — one dict keyed by tool name holding `{fn, schema, mutating}`;
   `TOOL_SCHEMAS` is what gets sent to the model.
5. **`truncate`** — keeps tool output bounded; one unbounded `cat` can end the session.
6. **`approve`** — the y/n gate before writes and shell commands.
7. **`run_tool`** — parses model-authored JSON, dispatches, returns errors as text.
8. **`SYSTEM_PROMPT`** — a few lines of role and rules; prompt engineering is orthogonal.
9. **`main`** — the outer user loop and the inner step loop.
10. **`__main__`** — runs `main`, catches `KeyboardInterrupt`.

## The loop, in prose

`messages` starts as just the system prompt and is the agent's entire memory.
Each user turn is appended, then the harness enters an inner loop of at most
`MAX_STEPS` steps. Each step calls the model with the full message list and
appends the assistant message **verbatim**. If that message has no `tool_calls`,
the loop prints its text and the turn is over. Otherwise every `tool_call` is
run and answered by exactly one `role: "tool"` message carrying a matching
`tool_call_id`. The list is append-only and resent in full on every request,
which is why real harnesses need compaction. Tool failures are returned as tool
results, so the model can recover instead of the process dying. The y/n prompt
before writes and shell commands is the entire safety story.

## What is deliberately missing

- **Streaming** — the whole reply arrives at once; real harnesses stream tokens.
- **Retries / backoff** — one flaky request raises; real harnesses retry.
- **Context compaction** — `messages` grows forever; real harnesses summarise.
- **A permissions policy** — one y/n prompt, not a rule set per tool and path.
- **Sandboxing** — the shell runs with your privileges, in your directory.
- **Session persistence and resume** — memory dies with the process.
- **Subagents** — one loop, no delegation or fan-out.
- **MCP** — tools are hardcoded, not discovered from a protocol.
- **Parallel tool execution** — calls run one at a time.
- **Token accounting** — no counts, no budget, no cost estimate.
- **Prompt caching** — the full list is resent and re-billed every step.
- **Structured file editing** — whole-file writes, not search/replace.

These are the layers, not the core. For the same parts scaled up and made
replaceable — the loop as `core/agent-loop`, the message list as the session
log, tool dispatch as a guarded pipeline behind `ctx.tools` — see
`deepseek-harness`.
