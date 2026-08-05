$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
. (Join-Path $PSScriptRoot 'scripts\local-secrets.ps1')
Import-BlogFlowLocalSecrets | Out-Null
$env:BLOGFLOW_PORT = '8777'
$env:BLOGFLOW_SERVER_URL = 'http://127.0.0.1:8777/'
$env:BLOGFLOW_DEBUG_PORT = '9237'

# Close only this workspace's BlogFlow Python processes before starting a
# fresh shell.  Never touch an unrelated Python app that happens to use
# app.py or desktop_shell.py as its filename.
$workspacePattern = [regex]::Escape($PSScriptRoot)
$blogflowProcesses = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('python.exe', 'pythonw.exe') -and $_.CommandLine -match "(?i)$workspacePattern.*(?:desktop_webview|desktop_shell|app)\.py"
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
Start-Sleep -Milliseconds 500

$env:BLOGFLOW_NO_BROWSER = '1'
$env:BLOGFLOW_IMAGE_PROVIDER = 'laozhang'
$env:BLOGFLOW_IMAGE_MODEL = 'gpt-image-2'
$env:QT_OPENGL = 'software'
$env:QTWEBENGINE_CHROMIUM_FLAGS = '--disable-gpu --disable-features=Vulkan,WebGPU'

$attempt = 0
do {
    $attempt++
    python -X faulthandler (Join-Path $PSScriptRoot 'desktop_webview.py')
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 0) { exit 0 }
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    Add-Content -LiteralPath (Join-Path $PSScriptRoot 'data\desktop-launcher.log') -Value "$stamp desktop exited unexpectedly (code=$exitCode, attempt=$attempt)" -Encoding UTF8
    if ($attempt -lt 3) { Start-Sleep -Seconds 2 }
} while ($attempt -lt 3)

exit $exitCode
