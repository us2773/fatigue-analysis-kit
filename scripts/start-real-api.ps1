#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()]
    [string] $AnalysisEnv
)

$ErrorActionPreference = 'Stop'

function Invoke-RealApiCompose {
    & docker compose --project-name fatigue-analysis-kit @args
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose failed with exit code ${LASTEXITCODE}: $($args -join ' ')"
    }
}

$projectDir = Split-Path -Parent $PSScriptRoot
$previousAnalysisEnv = $env:FF_API_ENV
$previousHostProjectDir = $env:FF_API_HOST_PROJECT_DIR
$composeFiles = @('-f', 'compose.yaml', '-f', 'compose.api.yaml', '-f', 'compose.real.yaml')

Push-Location -LiteralPath $projectDir
try {
    if (-not (Test-Path -LiteralPath 'fatigued-face-space/pyproject.toml' -PathType Leaf)) {
        throw 'Initialize the analysis submodule with git submodule update --init --recursive.'
    }
    if ($PSBoundParameters.ContainsKey('AnalysisEnv')) {
        $env:FF_API_ENV = $AnalysisEnv
    }
    $env:FF_API_HOST_PROJECT_DIR = $projectDir.Replace('\', '/')

    # Let Compose resolve .env and the shell using its normal precedence.
    $config = Invoke-RealApiCompose @composeFiles config --format json | Out-String | ConvertFrom-Json
    $environmentName = $config.services.api.environment.FF_API_ENV
    if (-not $environmentName -or $environmentName -in '.', '..' -or $environmentName -match '[/\\]' -or
        -not (Test-Path -LiteralPath (Join-Path 'fatigued-face-space/conf' $environmentName) -PathType Container)) {
        throw 'Choose an environment folder in fatigued-face-space/conf using -AnalysisEnv or FF_API_ENV.'
    }

    New-Item -ItemType Directory -Force -Path 'data/01_raw/movie' | Out-Null
    Invoke-RealApiCompose -f compose.yaml build kedro
    Invoke-RealApiCompose -f compose.yaml pull openface
    Invoke-RealApiCompose @composeFiles up --build -d api
}
finally {
    $env:FF_API_ENV = $previousAnalysisEnv
    $env:FF_API_HOST_PROJECT_DIR = $previousHostProjectDir
    Pop-Location
}
