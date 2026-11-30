<#
.SYNOPSIS
  Launches a parallel coding wave: one Antigravity window per task file, each on the DEFAULT agent.

.DESCRIPTION
  Since Antigravity CLI 1.5.17, conversations run by a custom agent (`--agent`, `/agent run`,
  `.agents/agents/*`) draw quota at about 4x the rate of the default agent
  (google-antigravity/antigravity-cli#1890, closed as intentional). Measured on this machine:
  after the update, a 5-hour window held 88-190 calls instead of 447-499 with the same model
  and the same kind of wave. So waves no longer use `/agent run coder-*`.

  This script opens one interactive `agy` session per task, in the workspace folder, without
  `--agent`. The coder instructions come from the `wave-coder` skill (installed by install.ps1),
  and the agent-guard hook and rules apply as in any session. Permissions work as in your
  normal sessions: nothing is auto-approved.

  Before launching it reads `agy -p /usage` and refuses to start if the model's pool is below
  -MinRemaining (5-hour or weekly), unless -Force is given.

.PARAMETER Workspace
  Repository root. Every agent starts there. The context and task paths are relative to it.

.PARAMETER Context
  Shared context file of the wave (for example temp/proyecto/00-CONTEXT.md).

.PARAMETER Task
  One or more task files (for example temp/proyecto/ola-1/W1-A-api.md). One window per task.

.PARAMETER Model
  Model id from `agy models` (default gemini-4-hydrogen-high). Claude and GPT models use a
  separate quota pool.

.EXAMPLE
  launch-wave.ps1 -Workspace C:\repo -Context temp\p\00-CONTEXT.md -Task temp\p\ola-1\W1-A.md,temp\p\ola-1\W1-B.md

.EXAMPLE
  launch-wave.ps1 -Workspace C:\repo -Context temp\p\00-CONTEXT.md -Task temp\p\ola-1\*.md -Model claude-sonnet-4-6 -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$Workspace,
    [Parameter(Mandatory = $true)] [string]$Context,
    [Parameter(Mandatory = $true)] [string[]]$Task,
    [string]$Model = 'gemini-4-hydrogen-high',
    [ValidateSet('', 'low', 'medium', 'high', 'xhigh', 'max')] [string]$Effort = '',
    [int]$MinRemaining = 15,
    [int]$MaxParallel = 4,
    [switch]$Force,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'

$ws = (Resolve-Path -LiteralPath $Workspace).Path
$agy = (Get-Command agy -ErrorAction SilentlyContinue)
$agyPath = if ($agy) { $agy.Source } else { Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe' }
if (-not (Test-Path $agyPath)) { throw "agy was not found (PATH or $agyPath)." }

# ── files
if (-not (Test-Path -LiteralPath (Join-Path $ws $Context))) { throw "Context file not found in the workspace: $Context" }
$tasks = @()
# `powershell -File` passes "a.md,b.md" as one string: split it.
foreach ($t in @($Task | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
    $hits = @(Get-ChildItem -Path (Join-Path $ws $t) -File -ErrorAction SilentlyContinue)
    if (-not $hits) { throw "Task file not found in the workspace: $t" }
    foreach ($h in $hits) { $tasks += $h.FullName.Substring($ws.Length).TrimStart('\', '/') -replace '\\', '/' }
}
$tasks = @($tasks | Sort-Object -Unique)
if ($tasks.Count -gt $MaxParallel -and -not $Force) {
    throw "$($tasks.Count) tasks exceed -MaxParallel $MaxParallel. Every agent draws on the same quota; launch fewer, or pass -Force."
}

# ── quota
$pool = if ($Model -match '^(claude|gpt)') { 'Claude and GPT models' } else { 'Gemini Models' }
$usage = & $agyPath -p '/usage' 2>&1 | Out-String
$rows = @($usage -split "`r?`n" | Where-Object { $_ -like "$pool*" })
$low = @()
foreach ($r in $rows) {
    $cols = $r -split "`t"
    if ($cols.Count -ge 3 -and $cols[2] -match '^(\d+)%') {
        Write-Output ("  {0,-22} {1,-28} {2,5}   resets {3}" -f $cols[0], $cols[1], $cols[2], $(if ($cols.Count -ge 4) { $cols[3] } else { '' }))
        if ([int]$Matches[1] -lt $MinRemaining) { $low += "$($cols[1]) $($cols[2])" }
    }
}
if (-not $rows) { Write-Warning "Could not read /usage for '$pool'; continuing without the quota check." }
if ($low -and -not $Force) {
    throw "Quota for '$pool' is low ($($low -join ', ')). Wait for the reset, use another pool (-Model claude-sonnet-4-6) or pass -Force."
}

# ── launch
$ctx = $Context -replace '\\', '/'
foreach ($t in $tasks) {
    $name = [IO.Path]::GetFileNameWithoutExtension($t)
    $prompt = "Usa la skill wave-coder. Si en tu workspace no existe $ctx, detente y responde 'workspace incorrecto'. Lee $ctx y ejecuta $t"
    $agyArgs = @('--prompt-interactive', $prompt, '--model', $Model)
    if ($Effort) { $agyArgs += @('--effort', $Effort) }
    # PowerShell -Command string: single quotes inside are doubled.
    $quoted = ($agyArgs | ForEach-Object { "'" + ($_ -replace "'", "''") + "'" }) -join ' '
    $inner = "`$Host.UI.RawUI.WindowTitle = 'wave: $name'; Set-Location -LiteralPath '$($ws -replace "'", "''")'; & '$agyPath' $quoted"
    if ($DryRun) {
        Write-Output "[dry-run] $name -> agy $($agyArgs -join ' | ')"
        continue
    }
    # -EncodedCommand: Windows PowerShell 5.1's Start-Process does not quote arguments with spaces.
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($inner))
    Start-Process -FilePath 'powershell.exe' -WorkingDirectory $ws -ArgumentList @('-NoExit', '-NoProfile', '-EncodedCommand', $encoded) | Out-Null
    Write-Output "launched: $name  ($Model, default agent)"
    Start-Sleep -Milliseconds 800
}
if (-not $DryRun) {
    Write-Output "$($tasks.Count) window(s) opened in $ws. Each one is a normal session: answer its prompts there."
}
