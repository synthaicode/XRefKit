param(
    [string]$Python = 'python',
    [switch]$AllPm
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (Test-Path -LiteralPath $Python -PathType Leaf) {
    $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
}
$previousPath = $env:PYTHONPATH
Push-Location -LiteralPath $root
try {
    $env:PYTHONPATH = @(
        $root
        Join-Path $root 'packages/xrefkit-skills-project-management/src'
        Join-Path $root 'packages/xrefkit-skills-brownfield/src'
        Join-Path $root 'packages/xrefkit-skills-xddp-design/src'
    ) -join [IO.Path]::PathSeparator

    $suites = @(
        'tests/test_pm_gateway.py'
        'tests/test_pm_gateway_auto.py'
        'tests/test_pm_gateway_manager.py'
        'tests/test_pm_gateway_recovery.py'
        'tests/test_pm_gateway_runner.py'
        'tests/test_pm_gateway_semantic.py'
        'tests/test_pm_gateway_stdio.py'
        'tests/test_pm_gateway_work.py'
        'tests/test_pm_chat.py'
        'tests/test_pm_chat_mcp.py'
        'tests/test_pm_single_dispatch.py'
        'tests/test_pm_skill_dispatch.py'
        'tests/test_pm_runner_entry.py'
        'tests/test_pm_formal_runner.py'
    )
    if ($AllPm) {
        $suites = @(Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter 'test_pm_*.py' |
            Sort-Object Name | ForEach-Object { $_.FullName })
        if (!$suites.Count) { throw 'No PM tests found' }
    }
    & $Python -m pytest @suites
    $code = $LASTEXITCODE
}
finally {
    $env:PYTHONPATH = $previousPath
    Pop-Location
}
exit $code
