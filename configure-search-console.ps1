$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
. (Join-Path $PSScriptRoot 'scripts\local-secrets.ps1')

Import-BlogFlowLocalSecrets | Out-Null
Write-Host 'Google Search Console URL Inspection API 인증을 저장합니다.' -ForegroundColor Cyan
Write-Host '권장 방식: OAuth Client ID / Client Secret / Refresh Token (webmasters.readonly 범위)' -ForegroundColor DarkGray
$mode = Read-Host '임시 Access Token만 저장하려면 A, OAuth refresh 구성이면 R [R]'
if ($mode -match '^[aA]') {
    $value = Read-Host 'Google OAuth access token' -AsSecureString
    $env:GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN = [System.Net.NetworkCredential]::new('', $value).Password
} else {
    $clientId = Read-Host 'Google OAuth client ID'
    $clientSecret = Read-Host 'Google OAuth client secret' -AsSecureString
    $refreshToken = Read-Host 'Google OAuth refresh token' -AsSecureString
    $env:GOOGLE_SEARCH_CONSOLE_CLIENT_ID = $clientId
    $env:GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', $clientSecret).Password
    $env:GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN = [System.Net.NetworkCredential]::new('', $refreshToken).Password
    Remove-Item Env:GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN -ErrorAction SilentlyContinue
}

Save-BlogFlowLocalSecrets
Write-Host 'Search Console 인증을 Windows DPAPI CurrentUser로 암호화 저장했습니다.' -ForegroundColor Green
