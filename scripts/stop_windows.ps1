# Stop and remove the FinAlly container. The "finally-data" volume is kept,
# so your portfolio persists. Safe to run when nothing is running.
#
# Usage:  .\scripts\stop_windows.ps1

$ErrorActionPreference = 'Stop'

$ContainerName = if ($env:CONTAINER_NAME) { $env:CONTAINER_NAME } else { 'finally' }

$existing = docker ps -aq --filter "name=^/$ContainerName$"
if ($existing) {
    docker rm -f $ContainerName | Out-Null
    Write-Host "Stopped and removed container '$ContainerName'. Data volume kept."
} else {
    Write-Host "Container '$ContainerName' is not running."
}
