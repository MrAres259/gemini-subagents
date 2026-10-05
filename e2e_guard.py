"""End-to-end: guard rewrites a command, PowerShell runs the rewritten command line."""
import json, subprocess, sys, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import guard

CASES = [
    ("ps syntax + exit 7", r"$x = 'ok'; Write-Output ('ps-syntax ' + $x); cmd /c exit 7", r"C:\Users\Administrator\Desktop\Hackathon", 7),
    ("pytest one file", "python -m pytest tests/test_core_ids.py -q -p no:cacheprovider --basetemp=.pytest_tmp/e2e", r"C:\Users\Administrator\Desktop\Hackathon\backend", 0),
    ("npm test (vitest)", "npm test", r"C:\Users\Administrator\Desktop\Hackathon\frontend", 0),
    ("quotes inside", 'python -c "import sys; print(\'quoted \u2265 ok\'); sys.exit(0)"', r"C:\Users\Administrator\Desktop\Hackathon", 0),
]
for name, cmd, cwd, want in CASES:
    r = guard.decide({"toolCall": {"name": "run_command", "args": {"CommandLine": json.dumps(cmd), "Cwd": json.dumps(cwd), "WaitMsBeforeAsync": json.dumps(5000)}}})
    cl = json.loads(r["overwrite"]["CommandLine"])
    t = time.time()
    p = subprocess.run(["powershell", "-NoProfile", "-Command", cl], cwd=cwd, capture_output=True, timeout=300)
    out = p.stdout.decode("utf-8", "replace")
    summary = [l for l in out.splitlines() if "[run-safe]" in l]
    ok = p.returncode == want
    print(f"{'OK ' if ok else 'BAD'} {name:20} rc={p.returncode} want={want} {time.time()-t:.1f}s :: {summary[-1].split(' logs=')[0] if summary else out[-300:]}")
