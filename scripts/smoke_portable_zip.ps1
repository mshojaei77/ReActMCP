param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$archive = (Resolve-Path -LiteralPath $ZipPath).Path
$extractDir = Join-Path ([System.IO.Path]::GetTempPath()) (
    "ReActor Portable Smoke_日本語_{0}" -f [guid]::NewGuid().ToString("N")
)

try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($archive, $extractDir)

    $backendDir = Join-Path $extractDir "resources\reactor-backend"
    foreach ($requiredPath in @(
        (Join-Path $extractDir "desktop.exe"),
        (Join-Path $backendDir "reactor-backend.exe"),
        (Join-Path $extractDir "README.md"),
        (Join-Path $extractDir "LICENSE"),
        (Join-Path $extractDir "PORTABLE.txt")
    )) {
        if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
            throw "Portable ZIP is missing a required file: $([System.IO.Path]::GetFileName($requiredPath))"
        }
    }

    Push-Location $repositoryRoot
    try {
        & uv run --locked --extra agent --extra desktop --extra desktop-build `
            python scripts/smoke_packaged_backend.py --backend-dir $backendDir --no-copy
        if ($LASTEXITCODE -ne 0) {
            throw "Portable backend smoke failed with exit code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    if (Test-Path -LiteralPath $extractDir) {
        Remove-Item -LiteralPath $extractDir -Recurse -Force
    }
}

Write-Output "Portable ZIP layout and bundled backend health: PASS"
