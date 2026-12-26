param(
    [Parameter(Mandatory = $true)]
    [string]$OutputDirectory,
    [switch]$RequireCleanCheckout
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if ([System.IO.Path]::IsPathRooted($OutputDirectory)) {
    $outputDir = [System.IO.Path]::GetFullPath($OutputDirectory)
}
else {
    $outputDir = [System.IO.Path]::GetFullPath((Join-Path $repositoryRoot $OutputDirectory))
}
$outputParent = Split-Path -Path $outputDir -Parent

$configPath = Join-Path $repositoryRoot "desktop\src-tauri\tauri.conf.json"
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$binaryPath = Join-Path $repositoryRoot "desktop\src-tauri\target\release\desktop.exe"
$backendDir = Join-Path $repositoryRoot "desktop\src-tauri\resources\reactor-backend"
$installerDir = Join-Path $repositoryRoot "desktop\src-tauri\target\release\bundle\nsis"
$installerMatches = @(Get-ChildItem -LiteralPath $installerDir -Filter "*_x64-setup.exe" -File)

if (-not (Test-Path -LiteralPath $binaryPath -PathType Leaf)) {
    throw "The production desktop executable was not found."
}
if (-not (Test-Path -LiteralPath (Join-Path $backendDir "reactor-backend.exe") -PathType Leaf)) {
    throw "The bundled Python backend was not found."
}
if ($installerMatches.Count -ne 1) {
    throw "Expected one Windows x64 NSIS installer; found $($installerMatches.Count)."
}
if (Test-Path -LiteralPath $outputDir) {
    throw "Refusing to overwrite an existing artifact directory."
}
$revision = (& git -C $repositoryRoot rev-parse --verify HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $revision -notmatch "^[0-9a-f]{40}$") {
    throw "Could not read the checked-out Git revision for the release manifest."
}
$gitStatus = @(& git -C $repositoryRoot status --porcelain --untracked-files=all)
if ($LASTEXITCODE -ne 0) {
    throw "Could not determine whether the checkout is clean."
}
$workingTreeClean = $gitStatus.Count -eq 0
if ($RequireCleanCheckout -and -not $workingTreeClean) {
    throw "Release CI packaging requires a clean Git checkout."
}

$artifactStagingDir = Join-Path $outputParent (
    ".reactor-release-staging-{0}" -f [guid]::NewGuid().ToString("N")
)
New-Item -ItemType Directory -Path $outputParent -Force | Out-Null
New-Item -ItemType Directory -Path $artifactStagingDir | Out-Null
$stagingDir = Join-Path ([System.IO.Path]::GetTempPath()) (
    "ReActor Portable Package_日本語_{0}" -f [guid]::NewGuid().ToString("N")
)

try {
    New-Item -ItemType Directory -Path $stagingDir | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $stagingDir "resources") | Out-Null
    Copy-Item -LiteralPath $binaryPath -Destination $stagingDir
    Copy-Item -LiteralPath $backendDir -Destination (Join-Path $stagingDir "resources") -Recurse
    Copy-Item -LiteralPath (Join-Path $repositoryRoot "README.md") -Destination $stagingDir
    Copy-Item -LiteralPath (Join-Path $repositoryRoot "LICENSE") -Destination $stagingDir
    $portableNotes = @(
        "ReActor for Windows x64 - portable ZIP",
        "",
        "Extract the complete archive and start desktop.exe.",
        "Keep resources\reactor-backend beside desktop.exe; it contains the bundled Python runtime.",
        "The portable ZIP requires the Microsoft Edge WebView2 Runtime and does not create shortcuts.",
        "The NSIS installer can install WebView2 when needed.",
        "",
        "See README.md and LICENSE."
    )
    [System.IO.File]::WriteAllLines(
        (Join-Path $stagingDir "PORTABLE.txt"),
        $portableNotes,
        [System.Text.UTF8Encoding]::new($false)
    )

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $product = [string]$config.productName
    $version = [string]$config.version
    $portableName = "${product}_${version}_x64-portable.zip"
    $portablePath = Join-Path $artifactStagingDir $portableName
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $stagingDir,
        $portablePath,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $false
    )

    $installer = $installerMatches[0]
    $installerPath = Join-Path $artifactStagingDir $installer.Name
    Copy-Item -LiteralPath $installer.FullName -Destination $installerPath

    $artifactRecords = @(
        [ordered]@{
            file   = $installer.Name
            sha256 = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        [ordered]@{
            file   = $portableName
            sha256 = (Get-FileHash -LiteralPath $portablePath -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    )
    $manifestPath = Join-Path $artifactStagingDir "release-manifest.json"
    $manifest = [ordered]@{
        schema_version = 1
        product        = $product
        version        = $version
        revision       = $revision
        working_tree_clean = $workingTreeClean
        target         = "x86_64-pc-windows-msvc"
        signed         = $false
        artifacts      = $artifactRecords
    }
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText(
        $manifestPath,
        (($manifest | ConvertTo-Json -Depth 5) + "`n"),
        $utf8
    )

    $checksumLines = @(
        foreach ($file in @($installerPath, $portablePath, $manifestPath)) {
            $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
            "$hash  $([System.IO.Path]::GetFileName($file))"
        }
    )
    [System.IO.File]::WriteAllLines(
        (Join-Path $artifactStagingDir "SHA256SUMS"),
        $checksumLines,
        $utf8
    )

    Move-Item -LiteralPath $artifactStagingDir -Destination $outputDir
    Write-Output "Windows x64 release artifacts created:"
    Get-ChildItem -LiteralPath $outputDir -File | Sort-Object Name | ForEach-Object {
        Write-Output "  $($_.Name)"
    }
}
finally {
    if (Test-Path -LiteralPath $stagingDir) {
        Remove-Item -LiteralPath $stagingDir -Recurse -Force
    }
    if (Test-Path -LiteralPath $artifactStagingDir) {
        Remove-Item -LiteralPath $artifactStagingDir -Recurse -Force
    }
}
