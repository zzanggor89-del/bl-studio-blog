$ErrorActionPreference = 'Stop'
$root = (Resolve-Path $PSScriptRoot).Path
if ($root -ne 'C:\Users\PC\Desktop\BL') {
    throw "예상하지 않은 빌드 경로입니다: $root"
}

Set-Location $root

# A desktop restart must replace both the WebView host and its local backend.
# Closing only desktop_webview.py leaves app.py orphaned, causing the newly
# built UI to reconnect to an old-code server.
$runningProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -in @('python.exe', 'pythonw.exe')) -and (
        $_.CommandLine -like "*$root*desktop_webview.py*" -or
        $_.CommandLine -like "*$root*desktop_shell.py*" -or
        $_.CommandLine -like "*$root*app.py*"
    )
}
foreach ($process in $runningProcesses) {
    Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
}
if ($runningProcesses) {
    Start-Sleep -Seconds 1
    $remainingProcesses = Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -in @('python.exe', 'pythonw.exe')) -and (
            $_.CommandLine -like "*$root*desktop_webview.py*" -or
            $_.CommandLine -like "*$root*desktop_shell.py*" -or
            $_.CommandLine -like "*$root*app.py*"
        )
    }
    if ($remainingProcesses) {
        throw '실행 중인 BL Studio 화면 또는 백엔드를 종료하지 못했습니다.'
    }
}

$compiler = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$source = Join-Path $root '.launcher\Program.cs'
$publishRoot = Join-Path $root '.build\launcher'
$builtExe = Join-Path $publishRoot 'BLStudio.exe'
New-Item -ItemType Directory -Path $publishRoot -Force | Out-Null

& $compiler `
    /nologo `
    /target:winexe `
    /platform:x64 `
    "/win32icon:$(Join-Path $root 'static\favicon.ico')" `
    "/out:$builtExe" `
    /reference:System.dll `
    /reference:System.Core.dll `
    /reference:System.Windows.Forms.dll `
    $source

if ($LASTEXITCODE -ne 0) {
    throw "BL Studio 런처 빌드가 실패했습니다. 종료 코드: $LASTEXITCODE"
}
if (-not (Test-Path -LiteralPath $builtExe)) {
    throw '완성된 BLStudio 실행 파일을 찾지 못했습니다.'
}

Copy-Item -LiteralPath $builtExe -Destination (Join-Path $root 'BLStudio.exe') -Force
$result = Get-Item -LiteralPath (Join-Path $root 'BLStudio.exe')
Write-Host "BL Studio 안전 런처 빌드 완료: $($result.FullName) ($([math]::Round($result.Length / 1KB, 1)) KB)"
