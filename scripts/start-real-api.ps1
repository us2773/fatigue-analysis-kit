#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch] $Config,
    [switch] $NoBuild
)

$ErrorActionPreference = 'Stop'

function Invoke-RealApiCompose {
    & docker compose --env-file .env --project-name fatigue-analysis-kit @args
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose failed with exit code ${LASTEXITCODE}: $($args -join ' ')"
    }
}

$projectDir = Split-Path -Parent $PSScriptRoot
$composeFiles = @('-f', 'compose.yaml', '-f', 'compose.api.yaml')
# Compose normally prioritizes exported variables over .env.
$previousSettings = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(FF_|DB_|API_|DOCKER_(UID|GID|SOCKET_GID|COMPOSE_PROJECT|HOST_PROJECT_DIR|OPENFACE_USER)$|STACK_)' })

Push-Location -LiteralPath $projectDir
try {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        throw 'Copy .env.example to .env and fill in the deployment settings.'
    }
    foreach ($setting in $previousSettings) {
        Remove-Item -LiteralPath "Env:$($setting.Name)"
    }
    $baseCompose = Invoke-RealApiCompose @composeFiles config --format json api | Out-String | ConvertFrom-Json
    $mode = $baseCompose.services.api.environment.FF_ANALYSIS_MODE
    if ($mode -notin @('real', 'sample')) {
        throw 'Set FF_ANALYSIS_MODE to real or sample.'
    }
    if ($mode -eq 'real') {
        $composeFiles += @('-f', 'compose.real.yaml')
    }
    if ($Config) {
        Invoke-RealApiCompose @composeFiles config api
        return
    }
    if ($mode -eq 'real' -and -not (Test-Path -LiteralPath 'fatigued-face-space/pyproject.toml' -PathType Leaf)) {
        throw 'Initialize the analysis submodule with git submodule update --init --recursive.'
    }

    $resolvedCompose = Invoke-RealApiCompose @composeFiles config --format json api | Out-String | ConvertFrom-Json
    $environmentName = $resolvedCompose.services.api.environment.FF_ENV
    if ($mode -eq 'real' -and (-not $environmentName -or $environmentName -in '.', '..' -or $environmentName -match '[/\\]' -or
        -not (Test-Path -LiteralPath (Join-Path 'fatigued-face-space/conf' $environmentName) -PathType Container))) {
        throw 'Set FF_ENV in .env to an environment folder in fatigued-face-space/conf.'
    }

    New-Item -ItemType Directory -Force -Path 'data/01_raw/movie' | Out-Null
    if ($NoBuild) {
        Invoke-RealApiCompose @composeFiles up --no-build --pull never api
        return
    }
    if ($mode -eq 'real') {
        Invoke-RealApiCompose -f compose.yaml build kedro
        Invoke-RealApiCompose -f compose.yaml pull openface
    }
    Invoke-RealApiCompose @composeFiles up --build api
}
finally {
    foreach ($setting in $previousSettings) {
        Set-Item -LiteralPath "Env:$($setting.Name)" -Value $setting.Value
    }
    Pop-Location
}
