# Backup of the database and the private files on Windows (for the laptop or a Windows server).
# Run it from Task Scheduler. Needs pg_dump on the PATH. Output goes to the BACKUP_DIR folder (default: D:\taxpolis-backups).
# The FIELD_ENCRYPTION_KEYS value in .env is NOT included on purpose: keep it somewhere else.
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
Get-Content .env | ForEach-Object { if ($_ -match '^\s*([A-Z_]+)=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2] } }
$dest = if ($env:BACKUP_DIR) { $env:BACKUP_DIR } else { 'D:\taxpolis-backups' }
$keep = if ($env:BACKUP_KEEP_DAYS) { [int]$env:BACKUP_KEEP_DAYS } else { 30 }
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
New-Item -ItemType Directory -Force $dest | Out-Null
pg_dump --format=custom --no-owner --file "$dest\db-$stamp.dump" $env:DATABASE_URL
$files = if ($env:PRIVATE_FILES_DIR) { $env:PRIVATE_FILES_DIR } else { 'private_files' }
if (Test-Path $files) { Compress-Archive -Path $files -DestinationPath "$dest\files-$stamp.zip" }
Get-ChildItem $dest -File | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$keep) } | Remove-Item
Write-Output "Backup $stamp finished in $dest. Copy this folder to a second place and keep it private: it holds client documents."
