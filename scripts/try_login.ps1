# Sign in to Supabase as a test user and call Django's /api/me with the token.
# Needs the Django server running in another terminal:
#   .venv\Scripts\python.exe manage.py runserver 8001
# Run from backend/:  powershell -ExecutionPolicy Bypass -File scripts\try_login.ps1
# The password is typed hidden, never saved, and the token is never printed.
param([int]$Port = 8001)

$envVars = @{}
Get-Content (Join-Path $PSScriptRoot '..\..\frontend\.env') |
    Where-Object { $_ -match '^\s*([A-Z_]+)=(.*)$' } |
    ForEach-Object { $envVars[$Matches[1]] = $Matches[2].Trim() }

$email = Read-Host 'Test user email'
$secure = Read-Host 'Password (hidden)' -AsSecureString
$password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))

try {
    $login = Invoke-RestMethod -Method Post `
        -Uri "$($envVars.VITE_SUPABASE_URL)/auth/v1/token?grant_type=password" `
        -Headers @{ apikey = $envVars.VITE_SUPABASE_PUBLISHABLE_KEY } `
        -ContentType 'application/json' `
        -Body (@{ email = $email; password = $password } | ConvertTo-Json)
} catch {
    Write-Host "Supabase sign-in failed: $($_.ErrorDetails.Message)" -ForegroundColor Red
    exit 1
} finally {
    $password = $null
}
Write-Host 'Supabase sign-in OK.' -ForegroundColor Green

try {
    $me = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/me" `
        -Headers @{ Authorization = "Bearer $($login.access_token)" }
    Write-Host 'Django /api/me answered:' -ForegroundColor Green
    $me | Format-List
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    Write-Host "Django /api/me refused: HTTP $code $($_.ErrorDetails.Message)" -ForegroundColor Red
}
