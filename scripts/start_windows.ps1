# Build and start the FinAlly container, then open the app in the browser.
# Safe to run repeatedly: it always rebuilds (fast with layer caching) and
# replaces any existing "finally" container. Data persists in the
# "finally-data" volume.
#
# Usage:  .\scripts\start_windows.ps1
# (If scripts are blocked: powershell -ExecutionPolicy Bypass -File .\scripts\start_windows.ps1)

$ErrorActionPreference = 'Stop'

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$ImageName = if ($env:IMAGE_NAME) { $env:IMAGE_NAME } else { 'finally' }
$ContainerName = if ($env:CONTAINER_NAME) { $env:CONTAINER_NAME } else { 'finally' }
$VolumeName = if ($env:VOLUME_NAME) { $env:VOLUME_NAME } else { 'finally-data' }
$Port = if ($env:PORT) { $env:PORT } else { '8000' }
$Url = "http://localhost:$Port"

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Error 'Docker is not running or not installed. Start Docker Desktop and try again.'
    exit 1
}

if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Warning '.env not found - created it from .env.example. Set OPENROUTER_API_KEY in .env to enable AI chat.'
}

Write-Host "Building image '$ImageName'..."
docker build -t $ImageName .
if ($LASTEXITCODE -ne 0) { Write-Error 'docker build failed.'; exit 1 }

$existing = docker ps -aq --filter "name=^/$ContainerName$"
if ($existing) {
    Write-Host "Removing existing container '$ContainerName'..."
    docker rm -f $ContainerName | Out-Null
}

Write-Host "Starting container '$ContainerName'..."
docker run -d --name $ContainerName -v "${VolumeName}:/app/db" -p "${Port}:8000" --env-file .env $ImageName | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Error 'docker run failed.'; exit 1 }

Write-Host -NoNewline 'Waiting for the app to become healthy'
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri "$Url/api/health" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) { $healthy = $true; break }
    } catch { }
    if (-not (docker ps -q --filter "name=^/$ContainerName$")) { break }  # container exited
    Write-Host -NoNewline '.'
    Start-Sleep -Seconds 1
}
Write-Host ''

if (-not $healthy) {
    Write-Host 'Error: the app did not become healthy. Recent container logs:' -ForegroundColor Red
    docker logs --tail 50 $ContainerName
    exit 1
}

Write-Host "FinAlly is running at $Url"
Start-Process $Url
