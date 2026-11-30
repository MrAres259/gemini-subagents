"""Offline tests for guard.py: python -m pytest test_guard.py -q"""
import base64
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import guard  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    """Never read the machine's real guard.config.json or write to its log."""
    d = tmp_path_factory.mktemp("guard-home")
    monkeypatch.setattr(guard, "GLOBAL_CONFIG", d / "guard.config.json")
    monkeypatch.setattr(guard, "LOG_FILE", d / "guard.log")


def run(cmd: str, cwd: str = str(HERE), wait=10000, encoded=False) -> dict:
    enc = (lambda v: json.dumps(v)) if encoded else (lambda v: v)
    payload = {"toolCall": {"name": "run_command",
                            "args": {"CommandLine": enc(cmd), "Cwd": enc(cwd), "WaitMsBeforeAsync": enc(wait)}}}
    return guard.decide(payload)


def val(v):
    if isinstance(v, str) and (v.startswith('"') or v.isdigit() or v in ("true", "false")):
        return json.loads(v)
    return v


def wrapped_cmd(result: dict) -> str:
    cl = val(result["overwrite"]["CommandLine"])
    b64 = re.search(r"-B64 (\S+)", cl).group(1)
    return base64.b64decode(b64).decode("utf-16-le").split("\n")[0]


def cmdline(result: dict) -> str:
    return val(result["overwrite"]["CommandLine"])


# ── classification ─────────────────────────────────────────────────────────
def test_fast_readonly_commands_pass_through():
    for c in ["Get-ChildItem -Path backend", "git status",
              "Test-Path x; Get-Location", "$x = 1; Write-Output $x", "python --version"]:
        assert run(c) == {}, c


def test_foreground_servers_are_denied():
    for c in ["python -m uvicorn app:app --port 8001", "npm run dev", "npx next start -p 3000",
              "docker compose up", "Get-Content app.log -Wait", "npx jest --watch"]:
        assert run(c).get("decision") == "deny", c


def test_detached_launches_are_not_denied():
    for c in ['Start-Process python -ArgumentList "-m","uvicorn","app:app" -WindowStyle Hidden',
              "docker compose up -d", "powershell -File scripts/start_demo.ps1"]:
        assert run(c).get("decision") != "deny", c


def test_git_and_gh_writes_denied_but_reads_pass():
    for c in ["git commit -m x", "git push origin main", "git reset --hard", "gh pr create", "git checkout -b x"]:
        assert run(c).get("decision") == "deny", c
    assert run("git status") == {}
    assert run("git diff --stat") == {}


def test_powershell_command_wrapper_is_classified_by_inner_command():
    assert run('powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem src"') == {}
    assert run('powershell -Command "npm run dev"')["decision"] == "deny"
    assert run("powershell -c 'git push'")["decision"] == "deny"
    assert "-TimeoutSec 240" in cmdline(run('powershell -NoProfile -Command "npx vitest run"'))


# ── wrapping ───────────────────────────────────────────────────────────────
def test_tests_and_builds_are_wrapped_with_timeouts():
    r = run("python -m pytest tests/test_x.py -q")
    assert wrapped_cmd(r) == "python -m pytest tests/test_x.py -q"
    assert "-TimeoutSec 240 -IdleSec 90" in cmdline(r)
    assert "-TimeoutSec 480" in cmdline(run("npm run build"))
    assert "-TimeoutSec 900" in cmdline(run("pip install -r requirements.txt"))


def test_wait_is_capped_at_tool_maximum():
    assert val(run("npm run build")["overwrite"]["WaitMsBeforeAsync"]) == 10_000


def test_plain_and_encoded_args_round_trip():
    plain = run("npm run build")
    assert isinstance(plain["overwrite"]["WaitMsBeforeAsync"], int)
    assert plain["overwrite"]["CommandLine"].startswith("powershell ")
    enc = run("npm run build", encoded=True)
    assert json.loads(enc["overwrite"]["WaitMsBeforeAsync"]) == 10_000
    assert json.loads(enc["overwrite"]["CommandLine"]).startswith("powershell ")


def test_quoted_real_command_is_not_mangled():
    r = run(r'"C:\Program Files\nodejs\node.exe" -e "process.exit(0)"')
    assert wrapped_cmd(r) == r'"C:\Program Files\nodejs\node.exe" -e "process.exit(0)"'


def test_single_process_flags_injected():
    assert wrapped_cmd(run("npx vitest run")) == "npx vitest run --pool=threads"
    assert wrapped_cmd(run("node --test test/a.test.mjs")) == "node --test --test-isolation=none test/a.test.mjs"
    assert wrapped_cmd(run("npx jest")) == "npx jest --runInBand"


def test_npm_test_reads_package_json(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run"}}))
    assert wrapped_cmd(run("npm test", cwd=str(tmp_path))) == "npm test -- --pool=threads"


def test_already_wrapped_only_fixes_wait():
    r = run('powershell -File scripts\\run-safe.ps1 -MaxLineChars 300 -TimeoutSec 60 "npm test"', wait=5000)
    assert set(r["overwrite"]) == {"WaitMsBeforeAsync"}
    assert val(r["overwrite"]["WaitMsBeforeAsync"]) == 10_000
    assert run('powershell -File scripts\\run-safe.ps1 -MaxLineChars 300 -TimeoutSec 60 "npm test"', wait=10_000) == {}


def test_second_guard_hook_approves_what_the_first_wrapped(tmp_path):
    # Global and project copies both run; {} from the second one made Antigravity deny the call.
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"bypass_sandbox": "all"}))
    first = run("pytest -q", cwd=str(tmp_path))
    second = run(cmdline(first), cwd=str(tmp_path), wait=val(first["overwrite"]["WaitMsBeforeAsync"]))
    assert second["decision"] == "allow"
    assert second["permissionOverrides"] == [f"unsandboxed({cmdline(first)})"]
    assert run(cmdline(first), wait=10_000)["decision"] == "allow"  # bypass "never" still decides


def test_wrapped_payload_is_still_checked_against_policy():
    b64 = base64.b64encode("git push\n".encode("utf-16-le")).decode("ascii")
    r = run(f'powershell -File "C:\\x\\run-safe.ps1" -TimeoutSec 60 -B64 {b64}; exit $LASTEXITCODE')
    assert r["decision"] == "deny"


# ── configuration ──────────────────────────────────────────────────────────
def test_project_config_overrides(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({
        "categories": {"test": {"timeout": 60, "idle": 30}},
        "env": {"NEXT_AGENT_BUILD": "1"},
        "never_wrap_patterns": ["^make-coffee"],
    }))
    cl = cmdline(run("pytest -q", cwd=str(tmp_path / "sub")))
    assert "-TimeoutSec 60 -IdleSec 30" in cl and "-Env NEXT_AGENT_BUILD=1" in cl
    assert run("make-coffee --now", cwd=str(tmp_path)) == {}


def test_global_config_is_read():
    guard.GLOBAL_CONFIG.write_text(json.dumps({"categories": {"build": {"timeout": 99, "idle": 9}}}))
    assert "-TimeoutSec 99 -IdleSec 9" in cmdline(run("npm run build"))


# ── sandbox ────────────────────────────────────────────────────────────────
def test_bypass_sandbox_never_by_default():
    r = run("pytest -q")
    assert "BypassSandbox" not in r["overwrite"] and "decision" not in r


def test_bypass_wrapped_mode(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"bypass_sandbox": "wrapped"}))
    r = run("pytest -q", cwd=str(tmp_path))
    assert r["decision"] == "allow" and val(r["overwrite"]["BypassSandbox"]) is True
    assert run("Get-ChildItem", cwd=str(tmp_path)) == {}
    assert run("git push", cwd=str(tmp_path))["decision"] == "deny"


def test_bypass_all_mode_covers_quick_commands_but_not_denials(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"bypass_sandbox": "all"}))
    r = run("Get-ChildItem", cwd=str(tmp_path))
    assert r["decision"] == "allow" and val(r["overwrite"]["BypassSandbox"]) is True
    assert "CommandLine" not in r["overwrite"]
    assert run("npm run dev", cwd=str(tmp_path))["decision"] == "deny"
    assert run("git push", cwd=str(tmp_path))["decision"] == "deny"


def test_bypass_grants_unsandboxed_permission_for_exact_command(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"bypass_sandbox": "all"}))
    assert run("Get-ChildItem", cwd=str(tmp_path))["permissionOverrides"] == ["unsandboxed(Get-ChildItem)"]
    r = run("pytest -q", cwd=str(tmp_path))
    assert r["permissionOverrides"] == [f"unsandboxed({cmdline(r)})"]


# ── token budget ───────────────────────────────────────────────────────────
def tool(name: str, encoded=False, **args) -> dict:
    enc = (lambda v: json.dumps(v)) if encoded else (lambda v: v)
    return guard.decide({"toolCall": {"name": name, "args": {k: enc(v) for k, v in args.items()}}})


def big(path: Path, kb: int = 60, one_line=False) -> Path:
    line = "x" * 99
    path.write_text(("y" * kb * 1024) if one_line else "\n".join(line for _ in range(kb * 10)), encoding="utf-8")
    return path


def test_wrapped_commands_carry_output_caps():
    cl = cmdline(run("pytest -q"))
    assert "-Tail 150 -MaxLineChars 300" in cl


def test_readers_and_recursive_listings_are_wrapped_so_output_is_capped(tmp_path):
    (tmp_path / "log.txt").write_text("a\nb\n")
    for c in ["Get-Content log.txt -Tail 5", "Select-String -Path log.txt -Pattern a",
              "Get-ChildItem -Recurse", "cat log.txt"]:
        r = run(c, cwd=str(tmp_path))
        assert "-MaxLineChars 300" in cmdline(r), c
        assert wrapped_cmd(r) == c


def test_printing_big_heavy_or_binary_files_is_denied(tmp_path):
    big(tmp_path / "page.html", one_line=True)
    big(tmp_path / "data.json")
    (tmp_path / "book.xlsx").write_bytes(b"PK\x03\x04")
    for c in ["Select-String -Path page.html -Pattern caption",     # one 60 KB line: every hit floods
              "Get-Content data.json",                               # big, unbounded
              "rg -n caption page.html", "Get-Content *.html", "type book.xlsx",
              'powershell -Command "Get-Content data.json"']:
        r = run(c, cwd=str(tmp_path))
        assert r.get("decision") == "deny" and "token budget" in r["reason"], c
    # bounded reads and searches in normal big files are allowed (and capped by run-safe)
    for c in ["Get-Content data.json -TotalCount 40", "Get-Content data.json | Select-Object -First 20",
              "rg -n x data.json", "python -c \"import json; print(len(open('data.json').read()))\""]:
        assert run(c, cwd=str(tmp_path)).get("decision") != "deny", c


def test_project_heavy_paths(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"budget": {"heavy_paths": [r"/scans/[^/]+\.txt$"]}}))
    (tmp_path / "scans").mkdir()
    (tmp_path / "scans" / "a.txt").write_text("small")
    r = run("Get-Content scans/a.txt -TotalCount 5", cwd=str(tmp_path))
    assert r["decision"] == "deny" and "marked heavy" in r["reason"]
    assert tool("view_file", AbsolutePath=str(tmp_path / "scans" / "a.txt"))["decision"] == "deny"


def test_agent_called_run_safe_gets_capped():
    r = run('powershell -File "C:\\t\\run-safe.ps1" -TimeoutSec 60 -Tail 900 "npm test"')
    cl = cmdline(r)
    assert "-Tail 150" in cl and "-MaxLineChars 300" in cl


def test_view_file_needs_a_range_on_big_files(tmp_path):
    f = big(tmp_path / "mod.py")
    small = tmp_path / "small.py"; small.write_text("print(1)\n")
    assert tool("view_file", AbsolutePath=str(small)) == {}
    assert tool("view_file", AbsolutePath=str(f))["decision"] == "deny"
    assert tool("view_file", AbsolutePath=str(f), StartLine=1, EndLine=300) == {}
    assert tool("view_file", encoded=True, AbsolutePath=str(f), StartLine=1, EndLine=300) == {}
    assert tool("view_file", AbsolutePath=str(f), StartLine=1, EndLine=900)["decision"] == "deny"
    one = big(tmp_path / "one.html", one_line=True)
    assert tool("view_file", AbsolutePath=str(one), StartLine=1, EndLine=1)["decision"] == "deny"
    png = tmp_path / "shot.png"; png.write_bytes(b"\x89PNG" + b"0" * 90_000)
    assert tool("view_file", AbsolutePath=str(png)) == {}


def test_write_to_file_cannot_replace_a_big_file(tmp_path):
    f = big(tmp_path / "collector.ps1")
    r = tool("write_to_file", TargetFile=str(f), CodeContent="x", Overwrite=True)
    assert r["decision"] == "deny" and "replace_file_content" in r["reason"]
    assert tool("write_to_file", TargetFile=str(tmp_path / "new.py"), CodeContent="x") == {}
    small = tmp_path / "small.py"; small.write_text("x")
    assert tool("write_to_file", TargetFile=str(small), CodeContent="y", Overwrite=True) == {}


def test_budget_can_be_disabled_per_project(tmp_path):
    (tmp_path / ".agent-guard.json").write_text(json.dumps({"budget": {"enabled": False}}))
    f = big(tmp_path / "data.json")
    assert run("Get-Content data.json", cwd=str(tmp_path)).get("decision") != "deny"
    assert tool("view_file", AbsolutePath=str(f)) == {}
    assert "-MaxLineChars" not in cmdline(run("pytest -q", cwd=str(tmp_path)))


# ── robustness ─────────────────────────────────────────────────────────────
def test_other_tools_untouched_and_bad_input_fails_open():
    assert guard.decide({"toolCall": {"name": "view_file", "args": {}}}) == {}
    assert guard.decide({"toolCall": {"name": "replace_file_content", "args": {"TargetFile": "x"}}}) == {}
    out = subprocess.run([sys.executable, str(HERE / "guard.py")], input=b"{not json",
                         capture_output=True, timeout=20)
    assert out.returncode == 0 and json.loads(out.stdout) == {}

