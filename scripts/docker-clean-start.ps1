# Docker Desktop on this machine leaves orphaned AF_UNIX reparse points behind
# whenever it exits uncleanly. On the next launch it tries to remove them, fails
# with "The file cannot be accessed by the system", and dies at startup.
#
# The files themselves can't be deleted (Windows refuses to open them), but the
# *containing directory* can be renamed, which is enough — Docker recreates it.
#
#   powershell -ExecutionPolicy Bypass -File scripts\docker-clean-start.ps1

$ErrorActionPreference = "Continue"

Write-Host "Stopping Docker Desktop..."
Get-Process -Name "Docker Desktop", "com.docker.backend", "com.docker.build" -ErrorAction SilentlyContinue |
    Stop-Process -Force
Start-Sleep -Seconds 4

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
foreach ($dir in @("$env:LOCALAPPDATA\Docker\run", "$env:LOCALAPPDATA\docker-secrets-engine")) {
    if (-not (Test-Path $dir)) { continue }
    $orphans = Get-ChildItem $dir -Force -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Attributes -match 'ReparsePoint' }
    if (-not $orphans) { continue }
    $newName = (Split-Path $dir -Leaf) + ".orphan-$stamp"
    try {
        Rename-Item -LiteralPath $dir -NewName $newName -ErrorAction Stop
        Write-Host "  cleared $dir ($($orphans.Count) orphaned socket(s))"
    } catch {
        Write-Warning "  could not clear $dir : $($_.Exception.Message)"
    }
}

# Prune old orphan dirs so they don't accumulate forever.
Get-ChildItem "$env:LOCALAPPDATA\Docker" -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '\.(orphan|broken|old)' -and $_.CreationTime -lt (Get-Date).AddDays(-7) } |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

Write-Host "Starting Docker Desktop..."
Start-Process "C:\Program Files\Docker\Docker\Docker Desktop.exe"
Write-Host "Launched. Poll with: docker version"
