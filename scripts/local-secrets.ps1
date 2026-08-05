$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

$script:BlogFlowSecretPath = Join-Path (Split-Path $PSScriptRoot -Parent) 'data\local-secrets.json'

function Protect-BlogFlowSecret {
    param([Parameter(Mandatory)][string]$Value)
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($Value)
    $protected = [System.Security.Cryptography.ProtectedData]::Protect(
        $bytes,
        $null,
        [System.Security.Cryptography.DataProtectionScope]::CurrentUser
    )
    return [Convert]::ToBase64String($protected)
}

function Unprotect-BlogFlowSecret {
    param([Parameter(Mandatory)][string]$Value)
    $protected = [Convert]::FromBase64String($Value)
    $bytes = [System.Security.Cryptography.ProtectedData]::Unprotect(
        $protected,
        $null,
        [System.Security.Cryptography.DataProtectionScope]::CurrentUser
    )
    return [System.Text.Encoding]::UTF8.GetString($bytes)
}

function Import-BlogFlowLocalSecrets {
    if (-not (Test-Path -LiteralPath $script:BlogFlowSecretPath)) { return $false }
    try {
        $stored = Get-Content -LiteralPath $script:BlogFlowSecretPath -Raw | ConvertFrom-Json
        if ($stored.deepseek) { $env:DEEPSEEK_API_KEY = Unprotect-BlogFlowSecret ([string]$stored.deepseek) }
        if ($stored.replicate) { $env:REPLICATE_API_TOKEN = Unprotect-BlogFlowSecret ([string]$stored.replicate) }
        if ($stored.laozhang) { $env:LAOZHANG_API_KEY = Unprotect-BlogFlowSecret ([string]$stored.laozhang) }
        if ($stored.googleSearchConsoleAccessToken) { $env:GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN = Unprotect-BlogFlowSecret ([string]$stored.googleSearchConsoleAccessToken) }
        if ($stored.googleSearchConsoleClientId) { $env:GOOGLE_SEARCH_CONSOLE_CLIENT_ID = Unprotect-BlogFlowSecret ([string]$stored.googleSearchConsoleClientId) }
        if ($stored.googleSearchConsoleClientSecret) { $env:GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET = Unprotect-BlogFlowSecret ([string]$stored.googleSearchConsoleClientSecret) }
        if ($stored.googleSearchConsoleRefreshToken) { $env:GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN = Unprotect-BlogFlowSecret ([string]$stored.googleSearchConsoleRefreshToken) }
        if ($stored.dataGoKrServiceKey) { $env:DATA_GO_KR_SERVICE_KEY = Unprotect-BlogFlowSecret ([string]$stored.dataGoKrServiceKey) }
        return [bool]($env:DEEPSEEK_API_KEY -and ($env:REPLICATE_API_TOKEN -or $env:LAOZHANG_API_KEY))
    } catch {
        Write-Warning '로컬 API 설정을 복호화하지 못했습니다. 설정을 다시 저장해주세요.'
        return $false
    }
}

function Save-BlogFlowLocalSecrets {
    if (-not $env:DEEPSEEK_API_KEY -or (-not $env:REPLICATE_API_TOKEN -and -not $env:LAOZHANG_API_KEY)) {
        throw 'DeepSeek와 이미지 생성 API 값(Replicate 또는 LaoZhang)이 필요합니다.'
    }
    $payload = [ordered]@{
        schemaVersion = 4
        protection = 'Windows DPAPI CurrentUser'
        deepseek = Protect-BlogFlowSecret $env:DEEPSEEK_API_KEY
        replicate = Protect-BlogFlowSecret $env:REPLICATE_API_TOKEN
        laozhang = if ($env:LAOZHANG_API_KEY) { Protect-BlogFlowSecret $env:LAOZHANG_API_KEY } else { $null }
        googleSearchConsoleAccessToken = if ($env:GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN) { Protect-BlogFlowSecret $env:GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN } else { $null }
        googleSearchConsoleClientId = if ($env:GOOGLE_SEARCH_CONSOLE_CLIENT_ID) { Protect-BlogFlowSecret $env:GOOGLE_SEARCH_CONSOLE_CLIENT_ID } else { $null }
        googleSearchConsoleClientSecret = if ($env:GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET) { Protect-BlogFlowSecret $env:GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET } else { $null }
        googleSearchConsoleRefreshToken = if ($env:GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN) { Protect-BlogFlowSecret $env:GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN } else { $null }
        dataGoKrServiceKey = if ($env:DATA_GO_KR_SERVICE_KEY) { Protect-BlogFlowSecret $env:DATA_GO_KR_SERVICE_KEY } else { $null }
    }
    $directory = Split-Path $script:BlogFlowSecretPath -Parent
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $payload | ConvertTo-Json | Set-Content -LiteralPath $script:BlogFlowSecretPath -Encoding UTF8
}
