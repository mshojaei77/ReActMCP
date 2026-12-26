"""Build the bundled Windows x64 Python backend in PyInstaller one-folder mode."""

from __future__ import annotations

import json
import os
import shutil
import struct
import sys
import tempfile
import uuid
from pathlib import Path

from PyInstaller.__main__ import run as pyinstaller_run

APP_NAME = "reactor-backend"
MANIFEST_NAME = ".reactor-bundle-manifest.json"


def build() -> Path:
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise SystemExit("The desktop backend must be built on Windows x64.")
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("The desktop backend must be built with Python 3.12.")

    root = Path(__file__).resolve().parents[1]
    source = root / "src" / "reactmcp" / "desktop" / "entrypoint.py"
    resources = root / "desktop" / "src-tauri" / "resources"
    destination = resources / APP_NAME
    resources.mkdir(parents=True, exist_ok=True)
    build_root = root / "build"
    build_root.mkdir(parents=True, exist_ok=True)

    if destination.is_symlink():
        raise SystemExit(f"Refusing to replace a symlinked backend resource: {destination}")
    if destination.exists():
        manifest_path = destination / MANIFEST_NAME
        if not manifest_path.is_file():
            raise SystemExit(f"Refusing to replace unowned backend resources: {destination}")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(
                f"Refusing to replace invalid backend manifest: {destination}"
            ) from exc
        if manifest.get("managed_by") != "scripts/build_desktop_backend.py":
            raise SystemExit(f"Refusing to replace unowned backend resources: {destination}")

    with tempfile.TemporaryDirectory(prefix="reactor-pyinstaller-", dir=build_root) as temp:
        work = Path(temp)
        dist = work / "dist"
        spec = work / "spec"
        original_cwd = Path.cwd()
        try:
            os.chdir(root)
            pyinstaller_run(
                [
                    "--clean",
                    "--noconfirm",
                    "--onedir",
                    "--name",
                    APP_NAME,
                    "--distpath",
                    str(dist),
                    "--workpath",
                    str(work / "work"),
                    "--specpath",
                    str(spec),
                    "--paths",
                    str(root / "src"),
                    "--hidden-import",
                    "reactmcp.desktop.workspace",
                    "--collect-submodules",
                    "reactmcp.agents",
                    "--collect-submodules",
                    "reactmcp.providers",
                    "--collect-submodules",
                    "langchain",
                    "--collect-submodules",
                    "langchain_openai",
                    "--collect-submodules",
                    "langgraph",
                    "--collect-all",
                    "keyring",
                    "--collect-data",
                    "tzdata",
                    str(source),
                ]
            )
        finally:
            os.chdir(original_cwd)
        built = dist / APP_NAME
        executable = built / f"{APP_NAME}.exe"
        if not executable.is_file():
            raise SystemExit("PyInstaller completed without the backend executable.")
        internal = built / "_internal"
        for package in ("mypy", "pytest", "ruff"):
            if internal.exists() and any(
                child.name == package or child.name.startswith(f"{package}-")
                for child in internal.iterdir()
            ):
                raise SystemExit(f"Developer-only package '{package}' entered the backend bundle.")

        staging = Path(tempfile.mkdtemp(prefix=".reactor-backend-staging-", dir=resources))
        backup = resources / f".reactor-backend-backup-{uuid.uuid4().hex}"
        try:
            shutil.copytree(built, staging, dirs_exist_ok=True)
            staging.joinpath(MANIFEST_NAME).write_text(
                json.dumps(
                    {
                        "managed_by": "scripts/build_desktop_backend.py",
                        "python": ".".join(map(str, sys.version_info[:3])),
                        "architecture": "x86_64-pc-windows-msvc",
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            if destination.exists():
                destination.rename(backup)
            try:
                staging.rename(destination)
            except BaseException:
                if backup.exists() and not destination.exists():
                    backup.rename(destination)
                raise
            if backup.exists():
                shutil.rmtree(backup)
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    return destination


if __name__ == "__main__":
    print(build())
