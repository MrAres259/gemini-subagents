"""End-to-end check on this machine: the guard rewrites a command and PowerShell runs the result.

    python e2e_guard.py

Unlike test_guard.py (pure logic), this really executes run-safe.ps1, so it proves the wrapper,
the base64 hand-off, exit codes and the timeout kill all work here. Needs Windows PowerShell.
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import guard

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

work = Path(tempfile.mkdtemp(prefix="agent-guard-e2e-"))
(work / "ok.py").write_text("print('hello from python')\n", encoding="utf-8")
(work / "slow.py").write_text("import time\nprint('start', flush=True)\ntime.sleep(600)\n", encoding="utf-8")
(work / ".agent-guard.json").write_text(json.dumps({"categories": {"other": {"timeout": 6, "idle": 4}}}))

CASES = [
    # (name, command, expected exit code)
    ("powershell syntax + exit 7", "$x = 'ok'; Write-Output ('ps-syntax ' + $x); cmd /c exit 7", 7),
    ("python script", "python ok.py", 0),
    ("inner double quotes", 'python -c "import sys; print(\'quoted ok\'); sys.exit(0)"', 0),
    ("hang is killed (exit 124)", "python slow.py", 124),
]

failed = 0
for name, cmd, want in CASES:
    r = guard.decide({"toolCall": {"name": "run_command",
                                   "args": {"CommandLine": cmd, "Cwd": str(work), "WaitMsBeforeAsync": 5000}}})
    cl = r["overwrite"]["CommandLine"]
    t = time.time()
    p = subprocess.run(["powershell", "-NoProfile", "-Command", cl], cwd=work, capture_output=True, timeout=120)
    out = p.stdout.decode("utf-8", "replace")
    summary = next((l for l in reversed(out.splitlines()) if "[run-safe]" in l), out[-200:])
    ok = p.returncode == want
    failed += not ok
    print(f"{'OK ' if ok else 'BAD'} {name:28} rc={p.returncode} want={want} {time.time() - t:4.1f}s :: "
          f"{summary.split(' logs=')[0]}")

sys.exit(1 if failed else 0)
