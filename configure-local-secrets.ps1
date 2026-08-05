$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
. (Join-Path $PSScriptRoot 'scripts\local-secrets.ps1')

Import-BlogFlowLocalSecrets | Out-Null
if (-not $env:DEEPSEEK_API_KEY) {
    $secureKey = Read-Host 'DeepSeek API key' -AsSecureString
    $env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new('', $secureKey).Password
}
if (-not $env:REPLICATE_API_TOKEN) {
    $secureToken = Read-Host 'Replicate API token' -AsSecureString
    $env:REPLICATE_API_TOKEN = [System.Net.NetworkCredential]::new('', $secureToken).Password
}
if (-not $env:DATA_GO_KR_SERVICE_KEY) {
    $secureDataKey = Read-Host '공공데이터포털 일반 인증키 (식약처 의약품 API)' -AsSecureString
    $env:DATA_GO_KR_SERVICE_KEY = [System.Net.NetworkCredential]::new('', $secureDataKey).Password
}

Save-BlogFlowLocalSecrets
Write-Host 'BlogFlow Local API 설정을 Windows 사용자 암호화 저장소에 저장했습니다.' -ForegroundColor Green
