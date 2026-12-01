# Builds a clean ZIP for sharing: no personal config, caches or bundled VLC.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$name = "music-cli-1.1.0"
$stage = Join-Path $env:TEMP $name
$zip = Join-Path $root "$name.zip"

Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $stage | Out-Null

@(
    "music_cli.py",
    "README.md",
    "LICENSE",
    "requirements.txt",
    "run.bat",
    "config.example.json"
) | ForEach-Object { Copy-Item (Join-Path $root $_) $stage }

Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zip -Force
Remove-Item -Recurse -Force $stage

Write-Host "Created: $zip"
