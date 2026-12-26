param(
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
$originalPath = $env:Path
$hadNsisPath = Test-Path Env:NSIS_PATH
$originalNsisPath = $env:NSIS_PATH
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

try {
    $pathEntries = foreach ($entry in $originalPath -split [System.IO.Path]::PathSeparator) {
        if ([string]::IsNullOrWhiteSpace($entry)) {
            continue
        }

        $compiler = Join-Path $entry "makensis.exe"
        if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
            $entry
        }
    }

    $env:Path = $pathEntries -join [System.IO.Path]::PathSeparator
    Remove-Item Env:NSIS_PATH -ErrorAction SilentlyContinue

    if (Get-Command makensis -ErrorAction SilentlyContinue) {
        throw "A system NSIS compiler is still on PATH; Tauri's verified toolchain will not be selected."
    }
    foreach ($tool in @("pnpm", "uv", "cargo")) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            throw "Required build tool '$tool' is not available after removing NSIS from PATH."
        }
    }

    if ($CheckOnly) {
        Write-Output "NSIS compiler selection: Tauri-managed download; pnpm, uv, and cargo remain available."
        return
    }

    Push-Location $repositoryRoot
    try {
        & pnpm --dir desktop tauri build
        if ($LASTEXITCODE -ne 0) {
            throw "Tauri build exited with code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    $env:Path = $originalPath
    if ($hadNsisPath) {
        $env:NSIS_PATH = $originalNsisPath
    }
    else {
        Remove-Item Env:NSIS_PATH -ErrorAction SilentlyContinue
    }
}
