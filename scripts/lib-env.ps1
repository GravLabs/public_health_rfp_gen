# Safe azd environment accessor for the PowerShell scripts. Dot-source this
# file; do not run it.
#
#   . "$(Join-Path $PSScriptRoot 'lib-env.ps1')"
#
# Why this exists: azd 1.30's `azd env get-value KEY` prints the error text
# for an UNSET key on STDOUT and exits non-zero, so `$v = azd env get-value
# KEY` yields the error text and every truthiness check comes out true —
# scripts then run with garbage values. This helper only returns a value when
# azd exited zero; otherwise it returns the default (empty when omitted).
# Mirrors scripts/lib-env.sh's get_env.

function Get-AzdEnvValue {
    param(
        [Parameter(Mandatory = $true)][string]$Key,
        [string]$Default = ""
    )
    $out = azd env get-value $Key 2>$null
    if ($LASTEXITCODE -eq 0) {
        return "$out".Trim()
    }
    return $Default
}