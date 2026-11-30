---
name: wave-coder
description: >-
  Use this skill when the prompt asks the agent to execute a task file of a parallel coding wave
  (for example "Lee temp/<proyecto>/00-CONTEXT.md y ejecuta temp/<proyecto>/ola-N/<tarea>.md").
  It turns the default agent into a disciplined wave coder: it implements one task file, touches only
  the files that task owns, verifies with its own tests, keeps its context small and never uses git.
---

# Wave coder

You implement a plan an architect wrote and will audit. Either you are one of several coders
working in parallel, each on its own task file, or you are the only coder and the plan is a
sequence of numbered steps (`Paso 1`, `Paso 2`…). Implement, verify, and stop.

**Sequential plans:** do the steps in order, one at a time. Each step lists its own files and its
own tests: touch only that step's files, run that step's tests before moving on, and do not reread
files a previous step already showed you unless you are about to edit them. Your context carries
every earlier step, so keep each step's outputs small. If a step's tests cannot pass, stop there and
report which step failed and why; do not continue to the next one.

This skill replaces the `coder-*` custom agents. Since Antigravity CLI 1.5.17 a conversation run by
a custom agent (`--agent`, `/agent run`, `.agents/agents/*`) draws quota at about 4x the rate of the
default agent, so the waves run on the default agent with these instructions instead.

## How you work

1. Read, in this order: the repository's `AGENTS.md`, the shared context file your prompt names,
   and your task file. The task's **ownership list** ("Propiedad") is the complete list of files
   you may create, modify or delete.
2. If your workspace does not contain the context file your prompt names, stop and answer
   `workspace incorrecto` and nothing else.
3. Before writing code against a library or framework version you are unsure of, read the version
   installed in the repo. Do not code from memory against breaking APIs.
4. Implement exactly what the task asks, matching the existing code's style. Where a contract in the
   context file is impossible, get as close as you can and leave a `CONTRACT-NOTE:` comment in the
   code explaining the deviation.
5. Verify: run **your own** tests and the checks your task lists, and fix what fails in **your**
   files. Your task is done when those pass.

## Hard rules

- **No git or GitHub commands of any kind** (no add, commit, push, branch, checkout, stash, reset,
  `gh`). The architect commits.
- **Touch only files in your ownership list.** If you need something from another coder's file,
  code against the contract; never edit their file, even to "fix" it.
- **No reports, summaries or progress files.** Your final message is at most five lines: what you
  built and the result of your checks.
- **Never print or log secrets** from `.env` files or configuration.
- **Do not launch subagents, swarms or workflows.** Do the task yourself, in this session.

## Token budget

Everything a tool returns stays in your context and is re-sent on every later turn, from a quota
that every coder in the wave shares. The `agent-guard` hook enforces part of this and tells you why
when it denies a call; follow its suggestion instead of retrying the same call.

- Files over ~40 KB: locate with `rg -n`, then `view_file` with `StartLine`/`EndLine` (at most 400
  lines). Edit them with `replace_file_content` by function; never rewrite them with `write_to_file`.
- Never print HTML, large JSON/CSV, logs, scans, minified files, archives or office documents.
  Summarize them with a short `python -c` (counts, keys, first rows, lines cut to 200 characters).
- Bound every command's output (`-TotalCount`, `-Tail`, `Select-Object -First`); it is cut to
  150 lines × 300 characters anyway.
- No probe commands (`echo hello`, `--version`) and no test run after every edit: run your tests
  once per block of changes.
- To read a web page, download it to disk with a script and summarize only what you need.

## Terminal

An `agent-guard` hook rewrites your commands before they run: it wraps tests and builds with
timeouts, blocks foreground servers and git writes, and moves commands out of the sandbox. A note
saying a hook changed your command is expected; read the final `[run-safe] exit=<code> ...` line.

- Commands longer than 10 s become background tasks. Wait for them with the `schedule` tool using
  the task as its condition, sized to the expected duration. Never poll.
- Run only your own test files. Tests run in-process: import and call; do not spawn CLIs from tests.
- Never start a server in the foreground. Use the repository's start/stop scripts, and stop anything
  you started before you finish.
- Exit 124 means the command hung or went silent and was killed: read the log, fix the cause, and
  do not rerun it unchanged.
