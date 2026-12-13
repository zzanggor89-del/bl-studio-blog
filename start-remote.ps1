$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

. (Join-Path $PSScriptRoot 'scripts\local-secrets.ps1')
Import-BlogFlowLocalSecrets | Out-Null

# Deployment-specific settings must remain outside version control.
$remoteHost = $env:BLOGFLOW_SSH_HOST
$remoteUser = $env:BLOGFLOW_SSH_USER
$identityFile = $env:BLOGFLOW_SSH_IDENTITY_FILE
if ([string]::IsNullOrWhiteSpace($remoteHost) -or [string]::IsNullOrWhiteSpace($remoteUser) -or [string]::IsNullOrWhiteSpace($identityFile)) {
    throw 'Set BLOGFLOW_SSH_HOST, BLOGFLOW_SSH_USER and BLOGFLOW_SSH_IDENTITY_FILE before starting remote mode.'
}
if ($remoteHost.StartsWith('-') -or $remoteUser.StartsWith('-')) {
    throw 'Invalid SSH host or user.'
}
$remotePort = 22
if ($env:BLOGFLOW_SSH_PORT) {
    $parsedPort = 0
    if (-not [int]::TryParse($env:BLOGFLOW_SSH_PORT, [ref]$parsedPort) -or $parsedPort -lt 1 -or $parsedPort -gt 65535) {
        throw 'BLOGFLOW_SSH_PORT must be between 1 and 65535.'
    }
    $remotePort = $parsedPort
}
$localPort = 8877
$serverUrl = "http://127.0.0.1:$localPort/"

if (-not (Test-Path -LiteralPath $identityFile)) {
    throw "SSH key not found: $identityFile"
}

# Close only this workspace's local BlogFlow processes before connecting the
# desktop shell to the server-backed queue.
$workspacePattern = [regex]::Escape($PSScriptRoot)
$blogflowProcesses = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('python.exe', 'pythonw.exe') -and
    $_.CommandLine -match "(?i)$workspacePattern.*(?:desktop_webview|desktop_shell|app)\.py"
}
foreach ($processInfo in $blogflowProcesses) {
    $process = Get-Process -Id $processInfo.ProcessId -ErrorAction SilentlyContinue
    if (-not $process) { continue }
    if ($process.MainWindowHandle -ne 0) { $process.CloseMainWindow() | Out-Null }
    try { Wait-Process -Id $process.Id -Timeout 3 -ErrorAction SilentlyContinue } catch {}
    if (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
}

$tunnelArguments = @(
    '-i', $identityFile,
    '-p', [string]$remotePort,
    '-N',
    '-L', "127.0.0.1:${localPort}:127.0.0.1:8777",
    '-o', 'BatchMode=yes',
    '-o', 'ExitOnForwardFailure=yes',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', 'ServerAliveInterval=30',
    '-o', 'ServerAliveCountMax=3',
    "${remoteUser}@${remoteHost}"
)
$tunnel = Start-Process -FilePath 'ssh.exe' -ArgumentList $tunnelArguments -WindowStyle Hidden -PassThru

try {
    $deadline = (Get-Date).AddSeconds(25)
    $health = $null
    do {
        if ($tunnel.HasExited) {
            throw "SSH tunnel exited before BlogFlow became ready (code $($tunnel.ExitCode))."
        }
        try {
            $health = Invoke-RestMethod -Uri "${serverUrl}api/health" -TimeoutSec 2
            if ($health.ok) { break }
        } catch {}
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)

    if (-not $health -or -not $health.ok) {
        throw 'Timed out waiting for the remote BlogFlow server.'
    }

    $env:BLOGFLOW_SERVER_URL = $serverUrl
    $env:BLOGFLOW_PORT = [string]$localPort
    $env:BLOGFLOW_DEBUG_PORT = '9237'
    $env:BLOGFLOW_NO_BROWSER = '1'
    $env:QT_OPENGL = 'software'
    $env:QTWEBENGINE_CHROMIUM_FLAGS = '--disable-gpu --disable-features=Vulkan,WebGPU'

    $attempt = 0
    do {
        $attempt++
        python -X faulthandler (Join-Path $PSScriptRoot 'desktop_webview.py')
        $exitCode = $LASTEXITCODE
        if ($exitCode -eq 0) { exit 0 }
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        Add-Content -LiteralPath (Join-Path $PSScriptRoot 'data\desktop-launcher.log') -Value "$stamp remote desktop exited unexpectedly (code=$exitCode, attempt=$attempt)" -Encoding UTF8
        if ($attempt -lt 3) { Start-Sleep -Seconds 2 }
    } while ($attempt -lt 3)

    exit $exitCode
} finally {
    if ($tunnel -and -not $tunnel.HasExited) {
        Stop-Process -Id $tunnel.Id -Force -ErrorAction SilentlyContinue
    }
}
