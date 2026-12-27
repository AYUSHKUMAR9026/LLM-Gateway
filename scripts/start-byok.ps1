param(
    [Parameter(Mandatory)]
    [ValidateSet('real', 'demo')]
    [string]$Mode,
    [switch]$UpdateDashboard,
    [switch]$UpdateApi
)

$ErrorActionPreference = 'Stop'
$project = 'gateway-byok-demo'
$root = Split-Path -Parent $PSScriptRoot
$keyDirectory = Join-Path $env:LOCALAPPDATA 'LLM-Gateway'
$keyFile = Join-Path $keyDirectory "$project-keyring.json"
$keyring = $null
$keyVersion = $null
$environmentNames = @('BYOK_ENCRYPTION_KEYS', 'BYOK_KEY_VERSION', 'GATEWAY_COMPOSE_ENV_FILE',
    'API_PORT', 'DASHBOARD_PORT', 'POSTGRES_PORT', 'REDIS_PORT', 'CACHE_REDIS_PORT',
    'DASHBOARD_ORIGIN', 'GATEWAY_PUBLIC_URL', 'WITH_SEMANTIC')
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

function Invoke-Compose {
    docker @composeArgs @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose failed (exit $LASTEXITCODE)." }
}

Push-Location $root
try {
    docker info --format '{{.ServerVersion}}' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop first.' }

    # Keep the keyring from the existing API, including when it is stopped.
    $containerId = docker ps -aq --filter "label=com.docker.compose.project=$project" --filter 'label=com.docker.compose.service=api' --filter 'label=com.docker.compose.oneoff=False'
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the existing API container.' }
    if ($containerId) {
        $containerEnv = docker inspect --format '{{json .Config.Env}}' ($containerId | Select-Object -First 1) | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0) { throw 'Could not recover the existing API configuration.' }
        $keyEntry = $containerEnv | Where-Object { $_ -like 'BYOK_ENCRYPTION_KEYS=*' } | Select-Object -First 1
        $versionEntry = $containerEnv | Where-Object { $_ -like 'BYOK_KEY_VERSION=*' } | Select-Object -First 1
        if ($keyEntry) {
            $keyring = $keyEntry.Substring('BYOK_ENCRYPTION_KEYS='.Length)
            $keyVersion = if ($versionEntry) { $versionEntry.Substring('BYOK_KEY_VERSION='.Length) } else { '1' }
        }
    }

    if (-not $keyring -and (Test-Path -LiteralPath $keyFile)) {
        $saved = Get-Content -Raw -LiteralPath $keyFile | ConvertFrom-Json
        $keyring = $saved.keyring
        $keyVersion = $saved.version
    }
    if (-not $keyring -and $env:BYOK_ENCRYPTION_KEYS) {
        $keyring = $env:BYOK_ENCRYPTION_KEYS
        $keyVersion = if ($env:BYOK_KEY_VERSION) { $env:BYOK_KEY_VERSION } else { '1' }
    }
    if (-not $keyring) {
        $volumes = docker volume ls --format '{{.Name}}'
        if ($LASTEXITCODE -ne 0) { throw 'Could not inspect Docker volumes.' }
        if ($volumes -contains "${project}_postgres_data") {
            throw 'Existing customer database found. Supply its original BYOK_ENCRYPTION_KEYS before starting.'
        }
        $bytes = New-Object byte[] 32
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        $keyring = @{ '1' = [Convert]::ToBase64String($bytes) } | ConvertTo-Json -Compress
        $keyVersion = '1'
    }

    New-Item -ItemType Directory -Force -Path $keyDirectory | Out-Null
    @{ keyring = $keyring; version = $keyVersion } | ConvertTo-Json -Compress |
        Set-Content -LiteralPath $keyFile -Encoding UTF8

    $env:BYOK_ENCRYPTION_KEYS = $keyring
    $env:BYOK_KEY_VERSION = $keyVersion
    $env:GATEWAY_COMPOSE_ENV_FILE = '.env.demo'
    $env:API_PORT = '8001'
    $env:DASHBOARD_PORT = '3101'
    $env:POSTGRES_PORT = '15432'
    $env:REDIS_PORT = '16379'
    $env:CACHE_REDIS_PORT = '16380'
    $env:DASHBOARD_ORIGIN = 'http://localhost:3101'
    $env:GATEWAY_PUBLIC_URL = 'http://localhost:8001'
    $env:WITH_SEMANTIC = if ($Mode -eq 'real') { 'true' } else { 'false' }

    $composeArgs = @('compose', '-p', $project, '--env-file', '.env.demo', '-f', 'docker-compose.yml',
        '-f', "compose.byok-$Mode.yml", '--profile', 'dashboard')

    # Real mode requires the offline CPU embedding artifact. Upgrade older images automatically.
    if ($Mode -eq 'real' -and -not $UpdateApi) {
        docker image inspect "$project-api" --format '{{.Id}}' 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $UpdateApi = $true
        } else {
            docker run --rm --pull never --entrypoint /bin/sh "$project-api" -c 'test -f /opt/models/all-MiniLM-L6-v2/model.safetensors' | Out-Null
            if ($LASTEXITCODE -ne 0) { $UpdateApi = $true }
        }
    }
    # A clean clone has no application images. Build missing images before stopping services.
    foreach ($service in @('api', 'dashboard')) {
        docker image inspect "$project-$service" --format '{{.Id}}' 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            if ($service -eq 'api') { $UpdateApi = $true }
            else { $UpdateDashboard = $true }
        }
    }
    # Rebuild requested application images before stopping services.
    if ($UpdateApi) { Invoke-Compose build api }
    if ($UpdateDashboard) { Invoke-Compose build dashboard }
    foreach ($service in @('api', 'dashboard')) {
        $image = "$project-$service"
        docker image inspect $image --format '{{.Id}}' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Existing image '$image' is required for startup." }
    }

    Invoke-Compose stop dashboard api
    Invoke-Compose up -d --wait --no-build postgres redis redis-cache
    Invoke-Compose run --rm -T --no-deps --pull never api alembic upgrade head
    Invoke-Compose up -d --wait --no-build api dashboard

    Write-Host "BYOK $Mode mode ready at http://localhost:3101/welcome"
    Write-Host 'API: http://localhost:8001'
} finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
    Pop-Location
}
