$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot '../../scripts/ai/start_chat.ps1'
$global:chatTestStartup = @()
function docker {
    $global:LASTEXITCODE = 0
    $global:chatTestStartup += ,$args
}
function Invoke-WebRequest {
    param($Uri, [switch]$UseBasicParsing, $TimeoutSec)
    if ($Uri -notin @('http://127.0.0.1:8080/health/ready', 'http://127.0.0.1:8082/health/ready', 'http://127.0.0.1:5173')) {
        throw "Unexpected readiness probe: $Uri"
    }
    return @{StatusCode=200}
}
function Test-Path { return $true }
function New-Item { }
function Invoke-RestMethod { throw 'Startup must not send a model request' }
function Start-Process { throw 'Tests must not start processes' }
& $scriptPath -Build | Out-Null
if ($global:chatTestStartup.Count -ne 3 -or
    $global:chatTestStartup[1] -notcontains 'build' -or
    $global:chatTestStartup[2] -notcontains 'up' -or
    $global:chatTestStartup[2] -notcontains 'ai-service' -or
    $global:chatTestStartup[1] -notcontains 'review-worker' -or
    $global:chatTestStartup[2] -notcontains 'review-worker') {
    throw 'Expected Docker version, owner build, and startup including AI Service and sentiment worker'
}
Write-Output 'Chat startup check passed.'
