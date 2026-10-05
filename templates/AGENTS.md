# Agent rules for this repository

Every terminal command an agent runs here passes through the machine's `agent-guard` hook
(see `%USERPROFILE%\agent-tools\README.md`): tests, builds and installs are wrapped with
timeouts, foreground servers and git/GitHub writes are blocked. Work with it, not around it.

## Commands
| Task | Command (run from) |
|---|---|
| Tests, your files only | `<test command for your own test files>` |
| Type check / lint | `<command>` |
| Build | `<command>` |
| Start / stop the app | `<start script>` / `<stop script>` (never run servers in the foreground) |

## Rules
- Commands longer than 10 s become background tasks; wait for them with the `schedule` tool using
  the task as its condition, never by polling.
- Run only your own test files; parallel agents are editing other modules.
- Tests run in-process: import and call; do not spawn CLIs from tests.
- If something is killed with exit 124, it hung: read the log, fix the cause, do not retry unchanged.
- No git or GitHub commands. Touch only the files your task assigns. No report files.
