param(
    [Parameter(Mandatory = $true)]
    [string]$InstallerPath
)

$ErrorActionPreference = "Stop"

$installer = (Resolve-Path -LiteralPath $InstallerPath).Path
$installDir = Join-Path ([System.IO.Path]::GetTempPath()) (
    "ReActor Install_日本語_{0}" -f [guid]::NewGuid().ToString("N")
)

try {
    $install = Start-Process -FilePath $installer -ArgumentList @("/S", "/D=$installDir") -Wait -PassThru
    if ($install.ExitCode -ne 0) {
        throw "NSIS installer exited with code $($install.ExitCode)."
    }

    $backendDir = Join-Path $installDir "resources\reactor-backend"
    if (-not (Test-Path -LiteralPath (Join-Path $backendDir "reactor-backend.exe") -PathType Leaf)) {
        throw "Installed backend resources were not found at the expected Tauri resource path."
    }

    & uv run --locked --extra agent --extra desktop --extra desktop-build `
        python scripts/smoke_packaged_backend.py --backend-dir $backendDir --no-copy
    if ($LASTEXITCODE -ne 0) {
        throw "Installed backend health smoke failed with exit code $LASTEXITCODE."
    }
}
finally {
    $uninstaller = Join-Path $installDir "uninstall.exe"
    if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
        # NSIS's _?= option runs the uninstaller in place. The caller must
        # remove its executable after the process exits.
        $uninstall = Start-Process -FilePath $uninstaller `
            -ArgumentList @("/S", "_?=$installDir") -Wait -PassThru
        if ($uninstall.ExitCode -ne 0) {
            throw "NSIS uninstaller exited with code $($uninstall.ExitCode)."
        }
    }

    if (Test-Path -LiteralPath $installDir -PathType Container) {
        $leftovers = @(Get-ChildItem -LiteralPath $installDir -Force -Recurse)
        $unexpected = @($leftovers | Where-Object { $_.FullName -ne $uninstaller })
        if ($unexpected.Count -gt 0) {
            $paths = $unexpected | ForEach-Object {
                $_.FullName.Substring($installDir.Length).TrimStart("\")
            }
            throw "NSIS uninstall left unexpected install files: $($paths -join ', ')"
        }

        if (Test-Path -LiteralPath $uninstaller -PathType Leaf) {
            Remove-Item -LiteralPath $uninstaller -Force
        }
        Remove-Item -LiteralPath $installDir -Force
    }
}

if (Test-Path -LiteralPath $installDir) {
    throw "NSIS uninstall left the temporary installation directory."
}

Write-Output "Per-user NSIS install, installed backend hello/health, and uninstall: PASS"
