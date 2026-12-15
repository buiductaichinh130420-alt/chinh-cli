$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$binDir = "$env:USERPROFILE\.local\bin"
New-Item -ItemType Directory -Force -Path $binDir | Out-Null

$cmdContent = "@echo off`r`npython `"$dir\opencode.py`" %*`r`n"
Set-Content -Path "$binDir\chinh.cmd" -Value $cmdContent -Encoding ASCII

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$binDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$binDir", "User")
}

if (-not (Test-Path "$dir\.opencode.json")) {
    Copy-Item "$dir\.opencode.json.example" "$dir\.opencode.json"
}

Write-Host "Installed chinh.cmd -> $binDir\chinh.cmd"
Write-Host "Edit $dir\.opencode.json with your api_key, reopen PowerShell/CMD, and run: chinh"
