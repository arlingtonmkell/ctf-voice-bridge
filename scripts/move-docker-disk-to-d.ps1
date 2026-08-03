# Relocate Docker Desktop's WSL2 data disk off C:.
#
# Docker Desktop's own `dataFolder` setting is confirmed present in the backend
# binary (`json:"dataFolder"`) but is IGNORED by the WSL2 backend — it recreates
# the disk under %LOCALAPPDATA% regardless. The GUI's "Disk image location" works
# but needs a human click.
#
# A junction does work, with one crucial caveat: Docker will not *create* a disk
# through it (the engine 500s on every API call and never initialises), but it
# opens an *existing* one happily. So the disk must be moved through first, which
# is what this script does.
#
#   powershell -ExecutionPolicy Bypass -File scripts\move-docker-disk-to-d.ps1
#
# Reverse with revert-docker-disk.ps1.
param([string]$Target = "D:\DockerData\disk")

$ErrorActionPreference = "Stop"
$src = "$env:LOCALAPPDATA\Docker\wsl\disk"

Write-Host "stopping Docker + WSL..."
Get-Process -Name "Docker Desktop","com.docker.backend","com.docker.build" -ErrorAction SilentlyContinue |
    Stop-Process -Force
Start-Sleep -Seconds 5
wsl.exe --shutdown | Out-Null
Start-Sleep -Seconds 8

$item = Get-Item $src -ErrorAction SilentlyContinue
if ($item -and $item.LinkType -eq 'Junction') {
    Write-Host "already junctioned to $($item.Target)"
    exit 0
}

$vhdx = Join-Path $src "docker_data.vhdx"
if (-not (Test-Path $vhdx)) { throw "no vhdx at $vhdx - is Docker installed?" }
$gb = [math]::Round((Get-Item $vhdx).Length / 1GB, 2)

$targetParent = Split-Path $Target -Parent
$targetDrive  = (Split-Path $Target -Qualifier)
$free = [math]::Round((Get-PSDrive $targetDrive.TrimEnd(':')).Free / 1GB, 1)
if ($free -lt ($gb + 5)) { throw "only $free GB free on $targetDrive, need ~$($gb + 5) GB" }

Write-Host "moving $gb GB to $Target ..."
New-Item -ItemType Directory -Force $targetParent | Out-Null
if (Test-Path $Target) { Remove-Item $Target -Recurse -Force }
$t0 = Get-Date
Move-Item $src $Target -Force
Write-Host ("moved in {0:N1} min" -f ((Get-Date) - $t0).TotalMinutes)

& cmd /c mklink /J "$src" "$Target" | Out-Null
$link = Get-Item $src
if ($link.LinkType -ne 'Junction') { throw "junction not created" }

Write-Host "junction: $src -> $($link.Target)"
Write-Host ("C: free now: {0:N2} GB" -f ((Get-PSDrive C).Free / 1GB))
Write-Host "Start Docker with scripts\docker-clean-start.ps1"
