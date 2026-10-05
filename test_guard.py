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
    for c in ["Get-ChildItem -Path backend", "Get-Content log.txt -Tail 5", "git status",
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
    r = run('powershell -File scripts\\run-safe.ps1 -TimeoutSec 60 "npm test"', wait=5000)
    assert set(r["overwrite"]) == {"WaitMsBeforeAsync"}
    assert val(r["overwrite"]["WaitMsBeforeAsync"]) == 10_000
    assert run('powershell -File scripts\\run-safe.ps1 -TimeoutSec 60 "npm test"', wait=10_000) == {}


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


# ── robustness ─────────────────────────────────────────────────────────────
def test_other_tools_untouched_and_bad_input_fails_open():
    assert guard.decide({"toolCall": {"name": "view_file", "args": {}}}) == {}
    out = subprocess.run([sys.executable, str(HERE / "guard.py")], input=b"{not json",
                         capture_output=True, timeout=20)
    assert out.returncode == 0 and json.loads(out.stdout) == {}

