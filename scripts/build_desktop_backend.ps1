$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$hadProjectEnvironment = Test-Path Env:UV_PROJECT_ENVIRONMENT
$originalProjectEnvironment = $env:UV_PROJECT_ENVIRONMENT
$env:UV_PROJECT_ENVIRONMENT = Join-Path $repositoryRoot "build\desktop-python-build-env"

try {
    Push-Location $repositoryRoot
    try {
        & uv run --project $repositoryRoot --locked --python 3.12 --no-dev --exact `
            --extra agent --extra desktop --extra desktop-build `
            python scripts/build_desktop_backend.py
        if ($LASTEXITCODE -ne 0) {
            throw "Bundled Python backend build exited with code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    if ($hadProjectEnvironment) {
        $env:UV_PROJECT_ENVIRONMENT = $originalProjectEnvironment
    }
    else {
        Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
    }
}
