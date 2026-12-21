param(
    [string]$ExtensionId = ""
)
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HostManifest = Join-Path $RootDir "host\com.antigravity.ytdlp.json"
$HostBat = Join-Path $RootDir "host\ytdlp_host.bat"
$KeyInfoPath = Join-Path $RootDir "host\extension_key_info.json"

if (-not $ExtensionId) {
    $ExtensionId = "bokhbbhiiojnhnmpemjccnbjmhibocjk"
    if (Test-Path $KeyInfoPath) {
        try {
            $keyInfo = Get-Content $KeyInfoPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if (($null -ne $keyInfo) -and $keyInfo.PSObject.Properties["extensionId"] -and -not [string]::IsNullOrWhiteSpace([string]$keyInfo.extensionId)) {
                $candidateId = ([string]$keyInfo.extensionId).Trim().ToLowerInvariant()
                if ($candidateId -cmatch "^[a-p]{32}$") {
                    $ExtensionId = $candidateId
                } else {
                    Write-Warning "Ignoring invalid extensionId in '$KeyInfoPath'; falling back to default Extension ID."
                }
            }
        } catch {
            Write-Warning "Failed to read/parse '$KeyInfoPath': $($_.Exception.Message). Falling back to default Extension ID."
        }
    }
}

$ExtensionId = $ExtensionId.Trim().ToLowerInvariant()
if ($ExtensionId -cnotmatch "^[a-p]{32}$") {
    throw "Invalid Chrome Extension ID '$ExtensionId' (expected 32 lowercase characters a-p)."
}

$manifestObj = [ordered]@{
    name            = "com.antigravity.ytdlp"
    description     = "YT-DLP + aria2c + IDM Native Messaging Bridge"
    path            = $HostBat
    type            = "stdio"
    allowed_origins = @("chrome-extension://$ExtensionId/")
}
$manifestJson = $manifestObj | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText($HostManifest, $manifestJson + "`n", (New-Object System.Text.UTF8Encoding($false)))

$regTargets = @(
    "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Chromium\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.antigravity.ytdlp",
    "HKCU:\Software\Vivaldi\NativeMessagingHosts\com.antigravity.ytdlp"
)

foreach ($regPath in $regTargets) {
    $parent = Split-Path -Parent $regPath
    if (-not (Test-Path $parent)) {
        New-Item -Path $parent -Force | Out-Null
    }
    New-Item -Path $regPath -Force | Out-Null
    Set-ItemProperty -Path $regPath -Name "(Default)" -Value $HostManifest
    Write-Host "[OK] Registered Native Messaging Host -> $regPath" -ForegroundColor Green
}

Write-Host "Extension ID: $ExtensionId" -ForegroundColor Cyan

Write-Host "`n=== Check tools ===" -ForegroundColor Yellow
$env:Path = "$env:LOCALAPPDATA\Microsoft\WinGet\Links;$env:USERPROFILE\.deno\bin;$env:Path"
$wgPkgs = "$env:LOCALAPPDATA\Microsoft\WinGet\Packages"

$pyCmd = $null
foreach ($cand in @("py", "python", "python3")) {
    $src = (Get-Command $cand -ErrorAction SilentlyContinue).Source
    if ($src -and ($src -notlike "*\WindowsApps\*")) {
        try {
            $args = if ($cand -eq "py") { @("-3", "-c", "import sys") } else { @("-c", "import sys") }
            & $src @args 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { $pyCmd = $src; break }
        } catch {}
    }
}
if (-not $pyCmd) {
    $pyDirs = @(
        Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue
        Get-ChildItem "C:\Python3*\python.exe" -ErrorAction SilentlyContinue
    ) | Sort-Object FullName -Descending
    if ($pyDirs.Count -gt 0) { $pyCmd = $pyDirs[0].FullName }
}
Write-Host ("  {0,-12}: {1} ({2})" -f "python", ([bool]$pyCmd), $pyCmd)

foreach ($exe in @("yt-dlp.exe", "aria2c.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe", "node.exe")) {
    $found = (Get-Command $exe -ErrorAction SilentlyContinue).Source
    if (-not $found -and (Test-Path $wgPkgs)) {
        $found = (Get-ChildItem $wgPkgs -Recurse -Filter $exe -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
    }
    Write-Host ("  {0,-12}: {1} ({2})" -f $exe, ([bool]$found), $found)
}

$idmPath = @(
    "${env:ProgramFiles(x86)}\Internet Download Manager\IDMan.exe",
    "$env:ProgramFiles\Internet Download Manager\IDMan.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
Write-Host ("  {0,-12}: {1} ({2})" -f "IDMan.exe", ([bool]$idmPath), $idmPath)

Write-Host "`nReady! Open chrome://extensions -> Enable Developer mode -> Load unpacked -> select:" -ForegroundColor Green
Write-Host "  $(Join-Path $RootDir 'extension')" -ForegroundColor White
