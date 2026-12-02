param([switch]$NoBuild)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop and rerun this script.' }
try {
    $tags = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 10
} catch {
    throw 'Start Ollama (ollama serve) before starting CodeImpact.'
}
$models = @($tags.models.name)
foreach ($required in @('codellama:latest', 'nomic-embed-text:latest')) {
    if ($models -notcontains $required) {
        throw "Required model is missing: $required. Run: ollama pull $required"
    }
}
# The ingestion (5001) and RepoPilot app (5000) ports are only published for local debugging;
# the dashboard reaches them over the Docker network. If another program already uses one,
# publish on a free port instead of stopping that program.
function Test-PortFree([int]$Port) {
    -not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
          Where-Object { $_.OwningProcess -and (Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName -notmatch 'docker|wslrelay|vpnkit' })
}
foreach ($entry in @(@{ Var = 'INGESTION_HOST_PORT'; Port = 5001 }, @{ Var = 'APP_HOST_PORT'; Port = 5000 })) {
    if (-not [Environment]::GetEnvironmentVariable($entry.Var) -and -not (Test-PortFree $entry.Port)) {
        $free = ($entry.Port + 10)..($entry.Port + 60) | Where-Object { Test-PortFree $_ } | Select-Object -First 1
        Set-Item -Path "Env:$($entry.Var)" -Value $free
        Write-Host "Port $($entry.Port) is used by another program; publishing on $free instead ($($entry.Var))."
    }
}
if ($NoBuild) { docker compose up -d } else { docker compose up --build -d }
if ($LASTEXITCODE -ne 0) { throw 'Docker Compose did not complete successfully. Check the output above.' }
Write-Host 'CodeImpact AI: http://127.0.0.1:5050/'
Write-Host 'Status: docker compose ps'
