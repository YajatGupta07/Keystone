# One-command first run on Windows: sync, optional setup wizard, doctor, the no-key demo.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv is required (it also installs the right Python). Install it with:"
    Write-Host '  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
    Write-Host "then open a new terminal and run .\start.ps1 again."
    exit 1
}

function Step { & $args[0] $args[1..($args.Length - 1)]; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } }

Step uv sync --quiet
$keys = Join-Path $HOME ".config\keystone\keys.env"
$done = (Test-Path -LiteralPath $keys) -and (Select-String -LiteralPath $keys -Pattern '^KEYSTONE_SETUP_DONE=1$' -Quiet)
if (-not $done) { Step uv run keystone setup }
else { Write-Host "Setup already done ($keys). Re-run it any time: uv run keystone setup" }
Step uv run keystone doctor
Step uv run keystone demo

Write-Host ""
$prof = ""
if (Test-Path -LiteralPath $keys) {
    $m = Select-String -LiteralPath $keys -Pattern '^KEYSTONE_PROFILE=(.+)$' | Select-Object -First 1
    if ($m) { $prof = " --profile " + $m.Matches[0].Groups[1].Value }
}
Write-Host "Next:"
Write-Host ('  uv run keystone job "Chase every late submittal"' + $prof + '   # a job, real model')
Write-Host "  uv run keystone story A3     # open a finished run as a story"
Write-Host "  uv run keystone serve        # the MCP server for Claude Desktop"
