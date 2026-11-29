<#
.SYNOPSIS
  Runs a command for an automated agent: never waits for input, never hangs,
  always returns an exit code.

.DESCRIPTION
  - stdin is an empty file, so any prompt (y/N, "press a key") gets EOF at once.
  - CI / no-telemetry / UTF-8 variables are set for the child only.
  - Hard timeout (-TimeoutSec) and inactivity timeout (-IdleSec: no new output
    for N seconds). On expiry the whole process tree is killed and the exit
    code is 124, as in GNU `timeout`.
  - stdout/stderr go to log files; the last -Tail lines (at most 400, each cut to
    -MaxLineChars) are printed at the end
    with a one-line summary: "[run-safe] exit=<code> ...".

  Sandbox-proof by design. Inside the Antigravity terminal sandbox on Windows,
  .NET Process.WaitForExit(<ms>) can block forever even with a timeout (measured
  2026-10-04). So this script never waits on a process handle: it polls the PID,
  and the command itself writes its exit code to a file.

  Not for servers (uvicorn, next start, databases): those never exit by design.
  Launch them detached (Start-Process) and poll their health URL.

.EXAMPLE
  run-safe.ps1 -TimeoutSec 180 -IdleSec 90 -Cwd backend "python -m pytest tests/test_x.py -q"
.EXAMPLE
  run-safe.ps1 -TimeoutSec 300 -Cwd frontend -Env NEXT_AGENT_BUILD=1 "npm run build"

  -Cmd is ONE string run by cmd.exe; do not put double quotes inside it (Windows
  PowerShell 5.1 mangles them when passing arguments). -B64 takes a base64
  (UTF-16LE) PowerShell script instead and runs it in PowerShell with no quoting
  issues; agent-guard uses that form.
#>
[CmdletBinding()]
param(
    [int]$TimeoutSec = 300,
    [int]$IdleSec = 0,
    [string]$Cwd = (Get-Location).Path,
    [int]$Tail = 60,
    [int]$MaxLineChars = 300,
    [string[]]$Env = @(),
    [string]$B64 = '',
    [Parameter(Position = 0)]
    [string]$Cmd = ''
)

$ErrorActionPreference = 'Stop'

# Token budget: whatever is printed here stays in the agent's context for every later turn.
if ($Tail -gt 400) { $Tail = 400 }

# ── where the logs go: system temp if writable (a sandbox may forbid it), else next to the command
$logDir = Join-Path ([IO.Path]::GetTempPath()) 'run-safe'
try { New-Item -ItemType Directory -Force -Path $logDir | Out-Null; [IO.File]::WriteAllText((Join-Path $logDir '.probe'), '') }
catch { $logDir = Join-Path $Cwd '.run-safe-logs'; New-Item -ItemType Directory -Force -Path $logDir | Out-Null }

$stamp = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + $PID
$outLog = Join-Path $logDir "$stamp.out.log"
$errLog = Join-Path $logDir "$stamp.err.log"
$inFile = Join-Path $logDir "$stamp.stdin"
$exitFile = Join-Path $logDir "$stamp.exit"
[IO.File]::WriteAllText($inFile, '')

# ── what to run
if ($B64) {
    $script = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($B64))
    $shown = ($script -split "`n")[0].Trim()
    $ps1 = Join-Path $logDir "$stamp.ps1"
    [IO.File]::WriteAllText($ps1, $script, (New-Object Text.UTF8Encoding $true))
    $run = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$ps1`""
} else {
    $shown = $Cmd.Trim()
    $run = $shown
}
if (-not $shown) {
    Write-Output '[run-safe] usage: run-safe.ps1 [-TimeoutSec N] [-IdleSec N] [-Cwd dir] [-Env K=V,...] "<command line>"'
    exit 2
}
if ($shown.Length -gt 160) { $shown = $shown.Substring(0, 160) + '...' }

# ── non-interactive, no telemetry, unbuffered UTF-8; inherited by the child only
$vars = @{
    CI = '1'; NONINTERACTIVE = '1'; DEBIAN_FRONTEND = 'noninteractive'
    PYTHONUNBUFFERED = '1'; PYTHONUTF8 = '1'; PYTHONIOENCODING = 'utf-8'
    NEXT_TELEMETRY_DISABLED = '1'; DO_NOT_TRACK = '1'; NO_UPDATE_NOTIFIER = '1'
    npm_config_yes = 'true'; npm_config_fund = 'false'; npm_config_audit = 'false'
    npm_config_update_notifier = 'false'
    PIP_NO_INPUT = '1'; PIP_DISABLE_PIP_VERSION_CHECK = '1'
    GIT_TERMINAL_PROMPT = '0'; NO_COLOR = '1'; FORCE_COLOR = '0'
}
foreach ($raw in $Env) {
    foreach ($kv in ($raw -split ',')) {
        $i = $kv.IndexOf('=')
        if ($i -gt 0) { $vars[$kv.Substring(0, $i)] = $kv.Substring($i + 1) }
    }
}
foreach ($k in $vars.Keys) { Set-Item -Path "Env:$k" -Value $vars[$k] }

# cmd.exe runs the command, then records its exit code; "call echo %^ERRORLEVEL%"
# expands the level at that moment, after the command, not when the line is parsed.
$inner = "$run & call echo %^ERRORLEVEL%> `"$exitFile`""

function Test-Alive([int]$id) { [bool](Get-Process -Id $id -ErrorAction SilentlyContinue) }

function Stop-Tree([int]$id) {
    & taskkill.exe /T /F /PID $id 2>&1 | Out-Null
    Start-Sleep -Milliseconds 500
    if (-not (Test-Alive $id)) { return }
    # Fallback when taskkill is refused: walk the tree by parent id, children first.
    $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $queue = New-Object System.Collections.Generic.List[int]; $queue.Add($id)
    $order = New-Object System.Collections.Generic.List[int]
    while ($queue.Count -gt 0) {
        $cur = $queue[0]; $queue.RemoveAt(0); $order.Insert(0, $cur)
        foreach ($c in $all | Where-Object { $_.ParentProcessId -eq $cur }) { $queue.Add([int]$c.ProcessId) }
    }
    foreach ($p in $order) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
}

$sw = [Diagnostics.Stopwatch]::StartNew()
$proc = Start-Process -FilePath $env:ComSpec -ArgumentList '/d', '/s', '/c', "`"$inner`"" `
    -WorkingDirectory $Cwd -NoNewWindow -PassThru `
    -RedirectStandardInput $inFile -RedirectStandardOutput $outLog -RedirectStandardError $errLog
$procId = $proc.Id

$reason = ''
$lastSize = -1
$lastChange = 0.0
while (Test-Alive $procId) {
    Start-Sleep -Milliseconds 500
    $now = $sw.Elapsed.TotalSeconds
    $size = 0
    foreach ($f in @($outLog, $errLog)) { if (Test-Path $f) { $size += (Get-Item $f).Length } }
    if ($size -ne $lastSize) { $lastSize = $size; $lastChange = $now }
    if ($TimeoutSec -gt 0 -and $now -ge $TimeoutSec) { $reason = "timeout ${TimeoutSec}s"; break }
    if ($IdleSec -gt 0 -and ($now - $lastChange) -ge $IdleSec) { $reason = "no output for ${IdleSec}s"; break }
}

if ($reason) {
    Stop-Tree $procId
    $code = 124
} else {
    $code = 1
    if (Test-Path $exitFile) {
        $txt = (Get-Content -Path $exitFile -Raw -ErrorAction SilentlyContinue)
        if ($txt -and $txt.Trim() -match '^-?\d+$') { $code = [int]$txt.Trim() }
    }
}
$elapsed = [Math]::Round($sw.Elapsed.TotalSeconds, 1)

foreach ($pair in @(@('stdout', $outLog), @('stderr', $errLog))) {
    if ((Test-Path $pair[1]) -and (Get-Item $pair[1]).Length -gt 0) {
        Write-Output "----- $($pair[0]) (last $Tail lines) -----"
        Get-Content -Path $pair[1] -Tail $Tail -Encoding UTF8 | ForEach-Object {
            if ($MaxLineChars -gt 0 -and $_.Length -gt $MaxLineChars) { $_.Substring(0, $MaxLineChars) + " ...[+$($_.Length - $MaxLineChars) chars]" } else { $_ }
        }
    }
}
Remove-Item -Path $inFile, $exitFile -ErrorAction SilentlyContinue
$state = if ($reason) { "KILLED ($reason)" } else { 'completed' }
Write-Output "[run-safe] exit=$code $state elapsed=${elapsed}s cmd=$shown logs=$outLog"
exit $code
