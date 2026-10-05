#!/usr/bin/env python3
"""agent-guard: Antigravity `PreToolUse` hook for `run_command`.

Agents lose minutes, or hang for hours, on terminal commands that a person never
notices: a prompt waiting for a key, a server that never exits, a test runner
whose worker processes deadlock inside the sandbox, a 20-second build that the
tool sends to the background so the agent spends turns polling it. This hook
fixes the command *before* it runs, for every agent and every project:

1. Fast read-only commands (Get-ChildItem, Get-Content, Test-Path...) pass
   through untouched.
2. Long-running servers launched in the foreground (uvicorn, next dev/start,
   npm run dev, docker compose up without -d, tail -f...) are denied with
   instructions to start them detached.
3. Everything else is wrapped in run-safe.ps1: empty stdin, CI/no-telemetry/
   UTF-8 environment, a hard timeout and an inactivity timeout that kill the
   whole process tree (exit 124). The command is passed base64-encoded, so no
   quoting is lost.
4. Known test runners get single-process flags (vitest --pool=threads,
   node --test --test-isolation=none, jest --runInBand), because their default
   multi-process modes are what deadlock in the Windows terminal sandbox.
5. WaitMsBeforeAsync is raised above the timeout, so the command returns in the
   same turn instead of becoming a background task the agent has to poll.

A project can tune all of this with a `.agent-guard.json` file in its root (or
any parent of the command's working directory); see README.md.

The hook never raises: on any internal error it lets the command through
unchanged and logs the error, because a broken guard must not stop all work.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path

HOME = Path(__file__).resolve().parent
# run_command's WaitMsBeforeAsync is capped at 10 s by the tool schema; longer commands
# always become background tasks, so asking for more is pointless.
MAX_WAIT_MS = 10_000
RUN_SAFE = HOME / "run-safe.ps1"
LOG_FILE = HOME / "logs" / "guard.log"
GLOBAL_CONFIG = HOME / "guard.config.json"
PROJECT_CONFIG_NAME = ".agent-guard.json"

DEFAULT_CONFIG: dict = {
    "enabled": True,
    # seconds: hard limit / kill after this long without any new output
    "categories": {
        "test": {"timeout": 240, "idle": 90},
        "build": {"timeout": 480, "idle": 150},
        "install": {"timeout": 900, "idle": 240},
        "other": {"timeout": 600, "idle": 180},
    },
    # extra seconds the tool waits beyond the timeout before backgrounding
    "wait_margin_s": 30,
    "inject_single_process_flags": True,
    # environment added to every wrapped command (K: V)
    "env": {},
    # extra regexes (matched against the whole command, case-insensitive)
    "passthrough_patterns": [],
    "daemon_patterns": [],
    "never_wrap_patterns": [],
    # "never": leave the sandbox decision to the agent/tool.
    # "wrapped": commands this guard wraps run OUTSIDE the terminal sandbox (auto-approved).
    # "all": every command that is not denied runs outside the sandbox (auto-approved).
    #   Measured 2026-10-04: inside the Antigravity sandbox 539 of 540 commands exceeded the
    #   tool's 10 s synchronous window (median startup ~45-60 s) and child processes froze;
    #   outside it the median was 3-5 s.
    "bypass_sandbox": "never",
    # Always denied, sandbox or not (agents in these workflows must not touch git/GitHub).
    "deny_patterns": [
        r"\bgit\s+(commit|push|pull|merge|rebase|reset|checkout|switch|restore|clean|stash|tag|cherry-pick|revert|am|apply|branch\s+-[dDmM]|remote\s+(add|remove|set-url)|config)\b",
        r"(^|[\s;&|(])gh\s+",
        r"\bSet-ExecutionPolicy\b",
        r"\bformat(\.com)?\s+[a-z]:",
    ],
}

# First tokens of commands that are fast and read-only: run them as they are.
PASSTHROUGH_TOKENS = {
    "get-childitem", "gci", "ls", "dir", "get-content", "gc", "cat", "type",
    "test-path", "select-string", "sls", "get-location", "pwd", "echo",
    "write-output", "write-host", "get-item", "get-itemproperty", "resolve-path",
    "measure-object", "where.exe", "get-command", "get-date", "split-path",
    "join-path", "new-item", "mkdir", "md", "copy-item", "cp", "move-item", "mv",
    "remove-item", "rm", "del", "rename-item", "set-content", "add-content",
    "out-file", "get-process", "stop-process", "get-nettcpconnection",
    "start-process", "start-sleep", "sort-object", "select-object",
    "where-object", "foreach-object", "format-table", "format-list",
    "convertfrom-json", "convertto-json", "get-filehash", "compare-object",
    "cd", "set-location", "push-location", "pop-location", "clear-host",
    "get-psdrive", "get-ciminstance", "tasklist", "netstat", "hostname",
    "whoami", "findstr", "sort", "more", "tree",
}
PASSTHROUGH_REGEXES = [
    r"^git\s+(status|diff|log|show|branch|rev-parse|ls-files)\b",
    r"^(python|py|node|npm|npx|pip|uv)(\.exe)?\s+(-v|-V|--version)\s*$",
]

# Long-running processes that never exit by design.
DAEMON_REGEXES = [
    r"\buvicorn\b", r"\bgunicorn\b", r"\bhypercorn\b", r"\bflask\s+run\b",
    r"manage\.py\s+runserver", r"\bstreamlit\s+run\b", r"\bhttp\.server\b",
    r"\bnext\s+(dev|start)\b", r"\bnpm\s+(run\s+)?(dev|start|serve|preview)\b",
    r"\b(yarn|pnpm)\s+(run\s+)?(dev|start|serve)\b", r"\bnodemon\b",
    r"\bvite(\.cmd)?\s*($|--|dev\b|serve\b)", r"\bwebpack\s+serve\b",
    r"\bcelery\b.*\bworker\b", r"\bredis-server\b", r"\bmongod\b",
    r"\bdocker(-compose|\s+compose)\s+up\b(?!.*\s-d\b)(?!.*--detach)",
    r"\btail\s+-f\b", r"get-content\b.*\s-wait\b", r"\s--watch\b(?!=false)",
    r"\bjest\b.*--watch(all)?\b(?!=false)",
]
# Signs that the agent is already launching something detached.
DETACHED_REGEXES = [
    r"\bstart-process\b", r"\bstart-job\b", r"\bstart_demo\b", r"\bnohup\b",
    r"\bstart\s+/b\b", r"\s&\s*$",
]

TEST_REGEX = re.compile(
    r"\b(pytest|vitest|jest|mocha|ava|playwright\s+test|node\s+--test|"
    r"(npm|yarn|pnpm)\s+(run\s+)?test|go\s+test|cargo\s+test|dotnet\s+test|"
    r"mvn\b.*\btest|gradle\b.*\btest|unittest)\b", re.I)
BUILD_REGEX = re.compile(
    r"\b(npm|yarn|pnpm)\s+(run\s+)?(build|typecheck|lint|check)\b|"
    r"\b(next|vite|tsc|eslint|webpack|rollup|esbuild)\b|"
    r"\b(cargo|go|dotnet)\s+build\b|\bmvn\b|\bgradle\b|\bdocker\s+build\b", re.I)
INSTALL_REGEX = re.compile(
    r"\b(npm|yarn|pnpm)\s+(install|i|ci|add)\b|\bpip3?\s+install\b|"
    r"\buv\s+(sync|pip|add)\b|\bpoetry\s+(install|add)\b|\bwinget\b|\bchoco\b|"
    r"\bcargo\s+fetch\b|\bgo\s+mod\s+download\b", re.I)


# ── plumbing ────────────────────────────────────────────────────────────────
def log(entry: dict) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        entry["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def decode_arg(value):
    """Return (value, was_json_encoded).

    The live hook payload carries plain values ("npm test", 10000). Transcripts store them
    JSON-encoded ('"npm test"', '"10000"'); accept that form too, but only when the whole
    string is one JSON string or number, so a real command is never altered.
    """
    if isinstance(value, str) and len(value) >= 2:
        if (value[0] == '"' and value[-1] == '"') or value.isdigit():
            try:
                return json.loads(value), True
            except ValueError:
                pass
    return value, False


PS_WRAPPER = re.compile(
    r"""^\s*&?\s*(?:powershell|pwsh)(?:\.exe)?\s+(?:-[A-Za-z]+(?:\s+(?!-)\S+)?\s+)*?-(?:Command|c)\s+(?P<q>["']?)(?P<inner>.*)(?P=q)\s*$""",
    re.I | re.S,
)


def inner_command(cmd: str) -> str:
    """`powershell -NoProfile -Command "Get-ChildItem src"` -> `Get-ChildItem src` (for classification)."""
    m = PS_WRAPPER.match(cmd)
    return m.group("inner").strip() if m else cmd


def encode_like(value, encoded: bool):
    return json.dumps(value, ensure_ascii=False) if encoded else value


def load_config(cwd: str | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    sources = [GLOBAL_CONFIG]
    if cwd:
        p = Path(cwd)
        chain = [p, *p.parents]
        for d in reversed(chain):  # outermost first, innermost wins
            f = d / PROJECT_CONFIG_NAME
            if f.is_file():
                sources.append(f)
    for f in sources:
        try:
            if f.is_file():
                merge(cfg, json.loads(f.read_text(encoding="utf-8-sig")))
        except Exception as exc:
            log({"event": "config_error", "file": str(f), "error": repr(exc)})
    return cfg


def merge(base: dict, extra: dict) -> None:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            merge(base[k], v)
        elif isinstance(v, list) and isinstance(base.get(k), list):
            base[k] = base[k] + v
        else:
            base[k] = v


def segments(cmd: str) -> list[str]:
    parts = re.split(r";|\|\||&&|\||\r?\n", cmd)
    return [p.strip() for p in parts if p.strip()]


def first_token(segment: str) -> str:
    seg = segment.lstrip("&. ").strip()
    tok = re.split(r"\s+", seg, maxsplit=1)[0] if seg else ""
    return tok.strip("'\"").lower()


def is_passthrough(cmd: str, cfg: dict) -> bool:
    if any(re.search(p, cmd, re.I) for p in cfg["passthrough_patterns"]):
        return True
    segs = segments(cmd)
    if not segs:
        return True
    for seg in segs:
        tok = first_token(seg)
        if tok.startswith("$"):  # variable assignment / expression
            continue
        if tok in PASSTHROUGH_TOKENS:
            if tok in ("get-content", "gc", "cat", "type") and re.search(r"\s-wait\b", seg, re.I):
                return False
            continue
        if any(re.search(rx, seg, re.I) for rx in PASSTHROUGH_REGEXES):
            continue
        return False
    return True


def is_daemon(cmd: str, cfg: dict) -> bool:
    if any(re.search(rx, cmd, re.I) for rx in DETACHED_REGEXES):
        return False
    return any(re.search(rx, cmd, re.I) for rx in DAEMON_REGEXES + cfg["daemon_patterns"])


def category(cmd: str) -> str:
    if TEST_REGEX.search(cmd):
        return "test"
    if INSTALL_REGEX.search(cmd):
        return "install"
    if BUILD_REGEX.search(cmd):
        return "build"
    return "other"


def read_package_script(cwd: str | None, name: str) -> str:
    if not cwd:
        return ""
    for d in [Path(cwd), *Path(cwd).parents]:
        pj = d / "package.json"
        if pj.is_file():
            try:
                return json.loads(pj.read_text(encoding="utf-8-sig")).get("scripts", {}).get(name, "") or ""
            except Exception:
                return ""
    return ""


def inject_flags(cmd: str, cwd: str | None) -> tuple[str, list[str]]:
    """Single-process modes for runners whose worker processes deadlock in the sandbox."""
    notes: list[str] = []
    out = cmd
    if re.search(r"\bvitest\b", out) and "--pool" not in out:
        out = re.sub(r"\bvitest(\s+run)?\b", lambda m: m.group(0) + " --pool=threads", out, count=1)
        notes.append("vitest --pool=threads")
    if re.search(r"\bnode\s+--test\b", out) and "--test-isolation" not in out:
        out = re.sub(r"\bnode\s+--test\b", "node --test --test-isolation=none", out, count=1)
        notes.append("node --test-isolation=none")
    if re.search(r"\bjest\b", out) and not re.search(r"--runInBand|\s-i\b", out):
        out = re.sub(r"\bjest\b", "jest --runInBand", out, count=1)
        notes.append("jest --runInBand")
    m = re.search(r"\b(npm|yarn|pnpm)\s+(run\s+)?test\b(?!\s+--)", out)
    if m and "--pool" not in out and "--runInBand" not in out:
        script = read_package_script(cwd, "test")
        extra = ""
        if "vitest" in script and "--pool" not in script:
            extra = " --pool=threads"
        elif "jest" in script and "--runInBand" not in script:
            extra = " --runInBand"
        if extra:
            out = out[: m.end()] + " --" + extra + out[m.end():]
            notes.append(f"{m.group(1)} test --{extra}")
    return out, notes


def build_wrapped(cmd: str, cfg: dict, cat: str) -> tuple[str, int]:
    limits = cfg["categories"].get(cat) or cfg["categories"]["other"]
    timeout, idle = int(limits["timeout"]), int(limits["idle"])
    script = (
        f"{cmd}\n"
        "$__ok = $?\n"
        "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE } elseif (-not $__ok) { exit 1 } else { exit 0 }\n"
    )
    b64 = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    env_args = "".join(f" -Env {k}={v}" for k, v in cfg["env"].items())
    wrapped = (
        f'powershell -NoProfile -ExecutionPolicy Bypass -File "{RUN_SAFE}" '
        f"-TimeoutSec {timeout} -IdleSec {idle}{env_args} -B64 {b64}; exit $LASTEXITCODE"
    )
    return wrapped, timeout


def decide(payload: dict) -> dict:
    call = payload.get("toolCall") or {}
    if call.get("name") != "run_command":
        return {}
    args = call.get("args") or {}
    raw_cmd = args.get("CommandLine", "")
    cmd, cmd_enc = decode_arg(raw_cmd)
    cwd, _ = decode_arg(args.get("Cwd", ""))
    wait, wait_enc = decode_arg(args.get("WaitMsBeforeAsync", 0))
    cmd = cmd if isinstance(cmd, str) else str(cmd)
    cfg = load_config(cwd if isinstance(cwd, str) else None)
    base = {"event": "pre", "cwd": cwd, "cmd": cmd[:300]}
    # Agents often wrap commands as `powershell -Command "..."`; classify by what is inside.
    inner = inner_command(cmd)

    if not cfg.get("enabled", True) or ("run-safe.ps1" in cmd and "-B64" in cmd):
        log({**base, "action": "skip"})
        return {}
    for p in cfg["deny_patterns"]:
        if re.search(p, inner, re.I) or re.search(p, cmd, re.I):
            log({**base, "action": "deny_pattern", "pattern": p})
            return {"decision": "deny",
                    "reason": f"agent-guard: blocked by policy ({p}). This operation is reserved for the human/architect."}
    mode = cfg.get("bypass_sandbox", "never")

    def out_of_sandbox(result: dict, wrapped: bool) -> dict:
        """Run outside the terminal sandbox when configured ("all", or "wrapped" for wrapped commands)."""
        if mode == "all" or (mode == "wrapped" and wrapped):
            raw = args.get("BypassSandbox")
            _, enc = decode_arg(raw) if raw is not None else (None, cmd_enc)
            ow = result.setdefault("overwrite", {})
            ow["BypassSandbox"] = encode_like(True, enc)
            result["decision"] = "allow"
            # Running unsandboxed needs its own permission; without a grant a hidden subagent
            # waits forever for an approval prompt nobody sees. Grant it for this exact command.
            final, _ = decode_arg(ow.get("CommandLine", cmd))
            result["permissionOverrides"] = [f"unsandboxed({final})"]
        return result

    if any(re.search(p, inner, re.I) for p in cfg["never_wrap_patterns"]):
        log({**base, "action": "never_wrap"})
        return out_of_sandbox({}, wrapped=False)
    if is_daemon(inner, cfg):
        log({**base, "action": "deny_daemon"})
        return {
            "decision": "deny",
            "reason": (
                "agent-guard: this looks like a long-running server/watch process started in the "
                "foreground; it would never return and block you. Start it detached instead, e.g. "
                "Start-Process -FilePath <exe> -ArgumentList <args> -WindowStyle Hidden "
                "-RedirectStandardOutput <out.log> -RedirectStandardError <err.log>, or the repo's "
                "start script (scripts/start_demo.ps1). Then poll its health URL for at most 60 s, "
                "and stop it before you finish."
            ),
        }
    if "run-safe.ps1" in cmd:
        # Already wrapped by the agent: only make sure the tool waits for it.
        m = re.search(r"-TimeoutSec\s+(\d+)", cmd)
        timeout = int(m.group(1)) if m else 300
        need = min((timeout + int(cfg["wait_margin_s"])) * 1000, MAX_WAIT_MS)
        log({**base, "action": "fix_wait", "wait_from": wait, "wait_to": need})
        result = {} if isinstance(wait, (int, float)) and wait >= need else \
            {"overwrite": {"WaitMsBeforeAsync": encode_like(need, wait_enc)}}
        return out_of_sandbox(result, wrapped=True)
    if is_passthrough(inner, cfg):
        log({**base, "action": "pass"})
        return out_of_sandbox({}, wrapped=False)

    cat = category(inner)
    new_cmd, notes = (inject_flags(cmd, cwd) if cfg["inject_single_process_flags"] else (cmd, []))
    wrapped, timeout = build_wrapped(new_cmd, cfg, cat)
    need = (timeout + int(cfg["wait_margin_s"])) * 1000
    log({**base, "action": "wrap", "category": cat, "flags": notes, "timeout": timeout, "sandbox_mode": mode})
    result: dict = {"overwrite": {
        "CommandLine": encode_like(wrapped, cmd_enc),
        "WaitMsBeforeAsync": encode_like(min(need, MAX_WAIT_MS), wait_enc),
    }}
    return out_of_sandbox(result, wrapped=True)


def main() -> int:
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    try:
        payload = json.loads(raw) if raw.strip() else {}
        result = decide(payload)
    except Exception as exc:  # never block the agent because the guard failed
        log({"event": "guard_error", "error": repr(exc), "raw": raw[:500]})
        result = {}
    if os.environ.get("AGENT_GUARD_DEBUG") == "1":
        log({"event": "debug", "raw": raw[:2000], "result": result})
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
