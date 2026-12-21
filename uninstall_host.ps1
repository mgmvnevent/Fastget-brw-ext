$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HostManifest = Join-Path $RootDir "host\com.antigravity.ytdlp.json"

$paths = @(
    "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Chromium\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Vivaldi\NativeMessagingHosts\com.antigravity.ytdlp"
)

$hadError = $false
foreach ($p in $paths) {
    if (Test-Path $p) {
        try {
            Remove-Item -Path $p -Recurse -Force -ErrorAction Stop
            Write-Host "[OK] Removed $p" -ForegroundColor Yellow
        } catch {
            $hadError = $true
            Write-Warning "[ERR] Failed to remove ${p}: $_"
        }
    } else {
        Write-Host "[INFO] Not present: $p"
    }
}
if (Test-Path $HostManifest) {
    Remove-Item -Path $HostManifest -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] Removed $HostManifest" -ForegroundColor Yellow
}
if ($hadError) {
    throw "Failed to remove one or more Native Messaging registry keys."
}
