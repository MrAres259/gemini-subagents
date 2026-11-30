#!/usr/bin/env python3
"""agent-guard: Antigravity `PreToolUse` hook for `run_command`, `view_file` and `write_to_file`.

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
6. Token budget. Whatever a tool returns stays in the agent's context and is
   re-sent on every turn, so a single huge output is paid again and again from a
   quota all agents share. Terminal output is cut to max_output_lines x
   max_line_chars; printing a binary, a project "heavy" file or a big file without
   a bound is denied; view_file needs a line range on big files; write_to_file may
   not rewrite an existing big file (edit it in place instead).

A project can tune all of this with a `.agent-guard.json` file in its root (or
any parent of the command's working directory); see README.md.

The hook never raises: on any internal error it lets the command through
unchanged and logs the error, because a broken guard must not stop all work.
"""
from __future__ import annotations

import base64
import glob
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
    # Token budget: every byte a tool returns stays in the agent's context and is re-sent on
    # every later turn. Measured 2026-11-28: five agents spent a 5-hour quota in 4 minutes,
    # mostly on one 145 KB HTML line printed by Select-String and on 100 KB files read whole.
    "budget": {
        "enabled": True,
        "max_output_lines": 150,     # terminal output kept per command (per stream when wrapped)
        "max_line_chars": 300,       # longer lines are cut with a "...[+N chars]" marker
        "view_max_bytes": 40000,     # view_file/readers: larger files need a line range or bound
        "view_max_lines": 400,       # widest view_file range allowed on a large file
        "overwrite_max_bytes": 30000,  # write_to_file may not replace an existing file this big
        # regexes matched against the file's absolute path (forward slashes); always denied
        "heavy_paths": [],
    },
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

# Token budget: commands that print a file, tools that read or replace one.
READER_TOKENS = {"get-content", "gc", "cat", "type", "more"}
SEARCH_TOKENS = {"select-string", "sls", "findstr", "rg", "grep"}
BOUND_REGEX = re.compile(r"\s-(tail|totalcount|head|first|last)\s+\d+", re.I)
BINARY_EXT = {".zip", ".7z", ".rar", ".gz", ".tgz", ".tar", ".jar", ".whl", ".exe", ".dll",
              ".pdf", ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt",
              ".sqlite", ".sqlite3", ".db", ".pyc", ".bin", ".iso"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
PATH_KEYS = ("AbsolutePath", "TargetFile", "FilePath", "Path", "File")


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


# ── token budget ────────────────────────────────────────────────────────────
def budget_of(cfg: dict) -> dict:
    b = cfg.get("budget") or {}
    return b if b.get("enabled", True) else {}


def _minified(p: Path) -> bool:
    """Few, very long lines (minified code, one-line HTML/JSON): any match prints megabytes."""
    try:
        with p.open("rb") as fh:
            head = fh.read(65536)
    except OSError:
        return False
    return len(head) >= 20000 and len(head) / (head.count(b"\n") + 1) > 2000


def heavy_reason(p: Path, b: dict, bounded: bool) -> str | None:
    """Why printing or viewing this file would flood the agent's context; None if it is fine."""
    try:
        if not p.is_file():
            return None
        size = p.stat().st_size
    except OSError:
        return None
    posix = p.resolve().as_posix()
    if any(re.search(rx, posix, re.I) for rx in b.get("heavy_paths", [])):
        return f"{p.name} is marked heavy for this project"
    if p.suffix.lower() in BINARY_EXT:
        return f"{p.name} is a binary or office/archive file"
    if size > int(b.get("view_max_bytes", 40000)):
        if _minified(p):
            return f"{p.name} is {size // 1024} KB in very long lines (minified or one-line data)"
        if not bounded:
            return f"{p.name} is {size // 1024} KB"
    return None


def command_files(segment: str, cwd: str | None) -> list[Path]:
    """Existing files a command segment names (quoted, bare, comma lists and globs)."""
    base = cwd if cwd and os.path.isdir(cwd) else os.getcwd()
    found: list[Path] = []
    for m in re.finditer(r'"([^"]+)"|\'([^\']+)\'|(\S+)', segment):
        for tok in (next(g for g in m.groups() if g)).split(","):
            tok = tok.strip().rstrip(";)")
            if not tok or tok.startswith(("-", "$", "|")) or ("." not in tok and "*" not in tok):
                continue
            pattern = tok if os.path.isabs(tok) else os.path.join(base, tok)
            try:
                hits = glob.glob(pattern) if any(c in tok for c in "*?[") else [pattern]
            except Exception:
                continue
            found.extend(Path(h) for h in hits[:50])
    return found


def budget_deny_command(inner: str, cwd: str | None, b: dict) -> str | None:
    if not b:
        return None
    bounded_all = bool(BOUND_REGEX.search(inner)) or bool(re.search(r"select-object\b[^|;]*-(first|last)\s+\d+", inner, re.I))
    for seg in segments(inner):
        tok = first_token(seg)
        if tok not in READER_TOKENS and tok not in SEARCH_TOKENS:
            continue
        # A search prints matching lines, not the whole file; only binaries and one-line files hurt.
        bounded = tok in SEARCH_TOKENS or bounded_all
        for p in command_files(seg.split(None, 1)[1] if " " in seg.strip() else "", cwd):
            why = heavy_reason(p, b, bounded)
            if why:
                return why
    return None


def budget_message(why: str, b: dict) -> str:
    return (f"agent-guard (token budget): {why}. Its output would stay in your context and be re-sent "
            "on every turn, burning the quota every agent shares. Instead: summarize it with a short "
            "`python -c` that prints counts, keys or the first rows (each line cut to 200 chars); or find "
            "the spot with `rg -n <pattern> <file>` and read only that range with view_file "
            f"(StartLine/EndLine, at most {b.get('view_max_lines', 400)} lines); or bound the read "
            "(Get-Content -TotalCount/-Tail N).")


def needs_cap(inner: str) -> bool:
    """Quick commands that can still print a lot: run them through run-safe, which cuts output."""
    if re.search(r"\s-recurse\b", inner, re.I):
        return True
    return any(first_token(s) in READER_TOKENS or first_token(s) in SEARCH_TOKENS for s in segments(inner))


def decide_file_tool(name: str, args: dict) -> dict:
    """view_file / write_to_file: keep whole-file reads and rewrites of big files out of context."""
    raw = next((args[k] for k in PATH_KEYS if args.get(k)), "")
    path, _ = decode_arg(raw)
    entry = {"event": "pre", "tool": name, "keys": sorted(args), "path": str(path)[:300]}
    if not isinstance(path, str) or not path:
        log({**entry, "action": "pass"})
        return {}
    cfg = load_config(str(Path(path).parent))
    b = budget_of(cfg) if cfg.get("enabled", True) else {}
    if not b:
        log({**entry, "action": "pass"})
        return {}
    p = Path(path)
    if name == "view_file":
        start, _ = decode_arg(args.get("StartLine", ""))
        end, _ = decode_arg(args.get("EndLine", ""))
        try:
            span = int(end) - int(start) + 1
        except (TypeError, ValueError):
            span = None
        bounded = span is not None and 0 < span <= int(b.get("view_max_lines", 400))
        # Images are shown to the model as pictures, not text: the line rules do not apply.
        why = None if p.suffix.lower() in IMAGE_EXT else heavy_reason(p, b, bounded)
        if why and span is not None and not bounded:
            why += f" and the range asked is {span} lines"
        if why:
            log({**entry, "action": "deny_budget", "why": why})
            return {"decision": "deny", "reason": budget_message(why, b)}
    elif name == "write_to_file":
        try:
            size = p.stat().st_size if p.is_file() else 0
        except OSError:
            size = 0
        if size > int(b.get("overwrite_max_bytes", 30000)):
            why = f"{p.name} already exists and is {size // 1024} KB"
            log({**entry, "action": "deny_budget", "why": why})
            return {"decision": "deny", "reason": (
                f"agent-guard (token budget): {why}; rewriting it whole costs its full size in output tokens "
                "and drops every line you did not mean to touch. Edit it in place with replace_file_content "
                "or multi_replace_file_content, one function or block at a time. Generated data files are "
                "written by their script, not by hand.")}
    log({**entry, "action": "pass"})
    return {}


def build_wrapped(cmd: str, cfg: dict, cat: str) -> tuple[str, int]:
    limits = cfg["categories"].get(cat) or cfg["categories"]["other"]
    timeout, idle = int(limits["timeout"]), int(limits["idle"])
    script = (
        f"{cmd}\n"
        "$__ok = $?\n"
        "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE } elseif (-not $__ok) { exit 1 } else { exit 0 }\n"
    )
    b64 = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    env_items = [f"{k}={v}" for k, v in cfg["env"].items()]
    env_args = f" -Env {','.join(env_items)}" if env_items else ""
    b = budget_of(cfg)
    budget_args = (f" -Tail {int(b.get('max_output_lines', 150))} -MaxLineChars {int(b.get('max_line_chars', 300))}"
                   if b else "")
    wrapped = (
        f'powershell -NoProfile -ExecutionPolicy Bypass -File "{RUN_SAFE}" '
        f"-TimeoutSec {timeout} -IdleSec {idle}{budget_args}{env_args} -B64 {b64}; exit $LASTEXITCODE"
    )
    return wrapped, timeout


def decide(payload: dict) -> dict:
    call = payload.get("toolCall") or {}
    if call.get("name") in ("view_file", "write_to_file"):
        args = call.get("args") or {}
        return decide_file_tool(call["name"], args)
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

    if not cfg.get("enabled", True):
        log({**base, "action": "skip"})
        return {}
    # Already wrapped by another agent-guard hook (global + project copies both run). Returning {}
    # here leaves the call without a decision and Antigravity denies it "sin mensaje", so decode the
    # payload, re-check it against the policy and approve it explicitly.
    already = re.search(r"run-safe\.ps1\"?\s.*-B64\s+([A-Za-z0-9+/=]+)", cmd)
    if already:
        try:
            inner = base64.b64decode(already.group(1)).decode("utf-16-le")
        except Exception:
            log({**base, "action": "deny_bad_b64"})
            return {"decision": "deny", "reason": "agent-guard: malformed run-safe -B64 payload."}
    for p in cfg["deny_patterns"]:
        if re.search(p, inner, re.I) or re.search(p, cmd, re.I):
            log({**base, "action": "deny_pattern", "pattern": p})
            return {"decision": "deny",
                    "reason": f"agent-guard: blocked by policy ({p}). This operation is reserved for the human/architect."}
    b = budget_of(cfg)
    why = budget_deny_command(inner, cwd if isinstance(cwd, str) else None, b)
    if why:
        log({**base, "action": "deny_budget", "why": why})
        return {"decision": "deny", "reason": budget_message(why, b)}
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

    if already:
        log({**base, "action": "skip_wrapped"})
        result = out_of_sandbox({}, wrapped=True)
        result["decision"] = "allow"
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
        if b:  # the agent called run-safe itself: keep its output inside the budget too
            n, w = int(b.get("max_output_lines", 150)), int(b.get("max_line_chars", 300))
            capped = re.sub(r"-Tail\s+(\d+)", lambda m: f"-Tail {min(int(m.group(1)), n)}", cmd, flags=re.I)
            if not re.search(r"-MaxLineChars\b", capped, re.I):
                capped = re.sub(r"(run-safe\.ps1[\"']?)", rf"\1 -MaxLineChars {w}", capped, count=1)
            if capped != cmd:
                result.setdefault("overwrite", {})["CommandLine"] = encode_like(capped, cmd_enc)
        return out_of_sandbox(result, wrapped=True)
    if is_passthrough(inner, cfg) and not (b and needs_cap(inner)):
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
