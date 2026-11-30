<#
.SYNOPSIS
  Installs agent-guard for every Antigravity agent and subagent on this machine.

.DESCRIPTION
  Idempotent; run it again after pulling a new version.
  1. Copies this folder to %USERPROFILE%\agent-tools (skipped when already running from there).
  2. Merges the "agent-guard" PreToolUse hook into %USERPROFILE%\.gemini\config\hooks.json
     (other hooks in that file are kept).
  3. Installs the always-on rules terminal-execution.md and token-budget.md in
     %USERPROFILE%\.gemini\config\rules.
  4. Installs the wave-coder skill in %USERPROFILE%\.gemini\config\skills (the coder instructions
     for waves launched with launch-wave.ps1 on the default agent).
  5. Creates guard.config.json (global defaults) if it does not exist yet.
  6. Sets user environment variables: NEXT_TELEMETRY_DISABLED, DO_NOT_TRACK, PYTHONUTF8.
  Restart Antigravity afterwards so new sessions load the hook and the variables.

  Custom agents (coder-alpha .. coder-eta) are NOT installed by default any more: since
  Antigravity CLI 1.5.17 a conversation run by a custom agent draws quota at about 4x the rate
  of the default agent (google-antigravity/antigravity-cli#1890). Without -WithCustomAgents the
  installer removes the coder-* agents it installed earlier.

.PARAMETER SandboxMode
  never | wrapped | all  (default: all). See README.md, "Sandbox".

.PARAMETER WithCustomAgents
  Also install the coder-* custom agents (billed at the custom-agent rate).

.PARAMETER Uninstall
  Removes the hook entry, the rules, the skill and the agents (keeps the folder and its logs).
#>
[CmdletBinding()]
param(
    [ValidateSet('never', 'wrapped', 'all')]
    [string]$SandboxMode = 'all',
    [switch]$WithCustomAgents,
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'

$src = $PSScriptRoot
$dst = Join-Path $env:USERPROFILE 'agent-tools'
$cfgRoot = Join-Path $env:USERPROFILE '.gemini\config'
$hooksFile = Join-Path $cfgRoot 'hooks.json'
$ruleDir = Join-Path $cfgRoot 'rules'
$ruleFile = Join-Path $ruleDir 'terminal-execution.md'
$budgetRuleFile = Join-Path $ruleDir 'token-budget.md'

function Read-Json($path) {
    if (Test-Path $path) {
        $raw = Get-Content -Path $path -Raw -Encoding UTF8
        if ($raw.Trim()) { return ($raw | ConvertFrom-Json) }
    }
    return New-Object psobject
}
function Write-Utf8NoBom($path, $text) {
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}

$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) { throw 'python was not found on PATH; agent-guard needs Python 3.9+.' }

if ($Uninstall) {
    $hooks = Read-Json $hooksFile
    if ($hooks.PSObject.Properties['agent-guard']) {
        $hooks.PSObject.Properties.Remove('agent-guard')
        Write-Utf8NoBom $hooksFile ($hooks | ConvertTo-Json -Depth 20)
    }
    Remove-Item -Path $ruleFile, $budgetRuleFile -ErrorAction SilentlyContinue
    Remove-Item -Path (Join-Path $cfgRoot 'skills\wave-coder') -Recurse -Force -ErrorAction SilentlyContinue
    foreach ($d in Get-ChildItem -Path (Join-Path $src 'agents') -Directory -ErrorAction SilentlyContinue) {
        Remove-Item -Path (Join-Path (Join-Path $cfgRoot 'agents') $d.Name) -Recurse -Force -ErrorAction SilentlyContinue
    }
    $cliSettings = Join-Path $env:USERPROFILE '.gemini\antigravity-cli\settings.json'
    if (Test-Path $cliSettings) {
        & python -c "import json,sys; p=sys.argv[1]; s=json.load(open(p,encoding='utf-8')); a=s.get('permissions',{}).get('allow',[]); r='unsandboxed(regex:.*)'; (a.remove(r) if r in a else None); json.dump(s,open(p,'w',encoding='utf-8'),indent=2,ensure_ascii=False)" $cliSettings
    }
    Write-Output "agent-guard hook, rule and sandbox permission removed. Folder kept: $dst"
    exit 0
}

# 1. code
if ((Resolve-Path $src).Path.TrimEnd('\') -ne $dst.TrimEnd('\')) {
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    foreach ($f in 'guard.py', 'run-safe.ps1', 'hooks.template.json', 'terminal-execution.md', 'token-budget.md', 'README.md', 'test_guard.py', 'install.ps1', 'launch-wave.ps1', 'templates', 'agents', 'skills') {
        $p = Join-Path $src $f
        if (Test-Path $p) { Copy-Item -Path $p -Destination $dst -Recurse -Force }
    }
}
$guardPy = Join-Path $dst 'guard.py'
# The hook command is run through cmd /c; quoting the path makes the quotes part of the
# filename that Python receives (Errno 22). Use the path bare, or its 8.3 short form if it
# contains spaces.
if ($guardPy -match '\s') { $guardPy = (New-Object -ComObject Scripting.FileSystemObject).GetFile($guardPy).ShortPath }

# 2. hook (merge)
New-Item -ItemType Directory -Force -Path $cfgRoot | Out-Null
$tpl = (Get-Content -Path (Join-Path $dst 'hooks.template.json') -Raw -Encoding UTF8).Replace('{{GUARD_PY}}', ($guardPy -replace '\\', '\\'))
$entry = ($tpl | ConvertFrom-Json).'agent-guard'
$hooks = Read-Json $hooksFile
if ($hooks.PSObject.Properties['agent-guard']) { $hooks.PSObject.Properties.Remove('agent-guard') }
$hooks | Add-Member -NotePropertyName 'agent-guard' -NotePropertyValue $entry
Write-Utf8NoBom $hooksFile ($hooks | ConvertTo-Json -Depth 20)

# 3. rules
New-Item -ItemType Directory -Force -Path $ruleDir | Out-Null
Copy-Item -Path (Join-Path $dst 'terminal-execution.md') -Destination $ruleFile -Force
Copy-Item -Path (Join-Path $dst 'token-budget.md') -Destination $budgetRuleFile -Force

# 3b. wave-coder skill: the coder instructions for waves on the default agent (launch-wave.ps1).
$skillsDst = Join-Path $cfgRoot 'skills'
foreach ($d in Get-ChildItem -Path (Join-Path $dst 'skills') -Directory -ErrorAction SilentlyContinue) {
    $target = Join-Path $skillsDst $d.Name
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Copy-Item -Path (Join-Path $d.FullName '*') -Destination $target -Recurse -Force
}

# 3c. coder-* custom agents: only with -WithCustomAgents. Since CLI 1.5.17 a custom agent's
#     conversation draws quota at ~4x the default agent's rate, so by default they are removed.
$agentsSrc = Join-Path $dst 'agents'
$agentsDst = Join-Path $cfgRoot 'agents'
$agentNames = @()
if (Test-Path $agentsSrc) {
    & python (Join-Path $agentsSrc 'make_agents.py') | Out-Null
    foreach ($d in Get-ChildItem -Path $agentsSrc -Directory) {
        $md = Join-Path $d.FullName 'agent.md'
        $target = Join-Path $agentsDst $d.Name
        if (-not (Test-Path $md)) { continue }
        if ($WithCustomAgents) {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
            Copy-Item -Path $md -Destination (Join-Path $target 'agent.md') -Force
            $agentNames += $d.Name
        } elseif (Test-Path (Join-Path $target 'agent.md')) {
            Remove-Item -Path $target -Recurse -Force
        }
    }
}

# 4. global guard config (keep the user's edits; only set the sandbox mode)
$gcFile = Join-Path $dst 'guard.config.json'
$gc = Read-Json $gcFile
if ($gc.PSObject.Properties['bypass_sandbox']) { $gc.bypass_sandbox = $SandboxMode }
else { $gc | Add-Member -NotePropertyName 'bypass_sandbox' -NotePropertyValue $SandboxMode }
Write-Utf8NoBom $gcFile ($gc | ConvertTo-Json -Depth 20)

# 5. environment
foreach ($kv in @(@('NEXT_TELEMETRY_DISABLED', '1'), @('DO_NOT_TRACK', '1'), @('PYTHONUTF8', '1'))) {
    [Environment]::SetEnvironmentVariable($kv[0], $kv[1], 'User')
}

# self-check: the hook must answer a sample payload with JSON
$sample = '{"toolCall":{"name":"run_command","args":{"CommandLine":"npm run build","Cwd":"C:\\","WaitMsBeforeAsync":5000}}}'
$answer = $sample | & python $guardPy
try { $null = $answer | ConvertFrom-Json; $ok = $true } catch { $ok = $false }

Write-Output "agent-guard installed"
Write-Output "  code:    $dst"
Write-Output "  hook:    $hooksFile"
Write-Output "  rules:   $ruleFile, $budgetRuleFile"
Write-Output "  config:  $gcFile  (bypass_sandbox=$SandboxMode)"
Write-Output "  skill:   $(Join-Path $skillsDst 'wave-coder')  (waves: launch-wave.ps1, default agent)"
if ($WithCustomAgents) { Write-Output "  agents:  $($agentNames -join ', ')  -> $agentsDst  (custom-agent quota rate, ~4x)" }
else { Write-Output '  agents:  none (coder-* removed: custom agents draw ~4x quota since CLI 1.5.17; see README)' }
if ($SandboxMode -ne 'never') {
    Write-Output '  MANUAL STEP (see README, "Sandbox permission"): add "unsandboxed(regex:.*)" to permissions.allow'
    Write-Output '  in %USERPROFILE%\.gemini\antigravity-cli\settings.json, or every out-of-sandbox command will wait for approval.'
}
Write-Output "  self-check: $(if ($ok) { 'OK' } else { 'FAILED: ' + $answer })"
Write-Output 'Restart Antigravity so new sessions load the hook and the environment variables.'
