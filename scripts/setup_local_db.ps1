# Creates a database called "taxpolis" and its own user in the PostgreSQL on this laptop,
# then writes DATABASE_URL into backend\.env. Safe to run again (it resets the app password).
#
# Run it yourself in a terminal from the project folder:
#   powershell -ExecutionPolicy Bypass -File backend\scripts\setup_local_db.ps1
#
# It asks for the password of PostgreSQL's "postgres" admin user (the one you chose when
# PostgreSQL was installed). That password is used for this run only. It is never saved or printed.

$ErrorActionPreference = 'Stop'
$psql = 'C:\Program Files\PostgreSQL\18\bin\psql.exe'
$envFile = Join-Path $PSScriptRoot '..\.env'
if (-not (Test-Path $psql)) { throw "psql.exe not found at $psql" }
if (-not (Test-Path $envFile)) { throw "backend\.env not found. Create it first." }

$secure = Read-Host 'PostgreSQL password for the "postgres" admin user' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)

try {
    # Also proves the password works.
    $port = "$(& $psql -h 127.0.0.1 -U postgres -d postgres -tAc 'SHOW port')".Trim()
    if (-not $port) { throw 'Could not connect. Check the password and that PostgreSQL is running.' }

    # A random 32-letter-and-number password for the app's own database user.
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $chars = [char[]]'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    $appPw = -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })

    $roleSql = @'
DO $body$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'taxpolis_app') THEN
    CREATE ROLE taxpolis_app LOGIN PASSWORD '__PW__';
  ELSE
    ALTER ROLE taxpolis_app LOGIN PASSWORD '__PW__';
  END IF;
END
$body$;
'@
    & $psql -h 127.0.0.1 -U postgres -d postgres -v ON_ERROR_STOP=1 -q -c $roleSql.Replace('__PW__', $appPw)

    # No output at all means the database does not exist yet, so wrap it in a string before trimming.
    $exists = "$(& $psql -h 127.0.0.1 -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'taxpolis'")".Trim()
    if ($exists -eq '1') { & $psql -h 127.0.0.1 -U postgres -d postgres -v ON_ERROR_STOP=1 -q -c 'ALTER DATABASE taxpolis OWNER TO taxpolis_app' }
    else { & $psql -h 127.0.0.1 -U postgres -d postgres -v ON_ERROR_STOP=1 -q -c 'CREATE DATABASE taxpolis OWNER taxpolis_app' }

    # Put the connection address in backend\.env (replacing the old DATABASE_URL line).
    $url = "DATABASE_URL=postgresql://taxpolis_app:$appPw@127.0.0.1:$port/taxpolis"
    $lines = @(Get-Content $envFile | Where-Object { $_ -notmatch '^\s*DATABASE_URL\s*=' })
    $lines += $url
    [IO.File]::WriteAllLines((Resolve-Path $envFile), $lines, (New-Object Text.UTF8Encoding $false))

    Write-Host ''
    Write-Host "Done. Database 'taxpolis' is ready on port $port and backend\.env now points to it."
    Write-Host 'Tell Claude "database ready" and it will create the tables.'
}
finally {
    Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
}
