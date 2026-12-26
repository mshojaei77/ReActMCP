"""Run a bundled backend without relying on system Python or a developer .env."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any


async def _request(
    process: asyncio.subprocess.Process, method: str, request_id: str
) -> dict[str, Any]:
    if process.stdin is None or process.stdout is None:
        raise RuntimeError("backend pipes were not created")
    frame = {
        "protocol_version": 1,
        "id": request_id,
        "method": method,
        "params": {},
    }
    process.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))
    await process.stdin.drain()
    while True:
        line = await asyncio.wait_for(process.stdout.readline(), timeout=10)
        if not line:
            raise RuntimeError("backend closed stdout before replying")
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("backend emitted an invalid UTF-8 protocol frame") from exc
        if message.get("type") == "response" and message.get("id") == request_id:
            if message.get("error") is not None:
                code = message["error"].get("code", "UNKNOWN")
                raise RuntimeError(f"{method} failed with {code}")
            result = message.get("result")
            if not isinstance(result, dict):
                raise RuntimeError(f"{method} returned an invalid result")
            return result


async def smoke(backend_dir: Path, *, copy_bundle: bool = True) -> None:
    executable = backend_dir / "reactor-backend.exe"
    if not executable.is_file():
        raise SystemExit(f"Bundled backend executable is missing: {executable}")
    if os.name != "nt":
        raise SystemExit("This packaging smoke test requires Windows.")

    with tempfile.TemporaryDirectory(prefix="ReActor 测试 ") as temp:
        root = Path(temp)
        if copy_bundle:
            installed_dir = (
                root / "Installed copy 日本語 with spaces" / "resources" / "reactor-backend"
            )
            installed_dir.parent.mkdir(parents=True)
            shutil.copytree(backend_dir, installed_dir)
        else:
            installed_dir = backend_dir
        data_dir = root / "User data with spaces_用户"
        data_dir.mkdir()
        system_root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        env = {
            "SYSTEMROOT": str(system_root),
            "WINDIR": os.environ.get("WINDIR", str(system_root)),
            "PATH": os.pathsep.join((str(system_root / "System32"), str(system_root))),
            "TEMP": str(root),
            "TMP": str(root),
            "PYTHONUTF8": "1",
            "PYTHONNOUSERSITE": "1",
            "REACTOR_DATA_DIR": str(data_dir),
            "REACTOR_CONFIG": str(data_dir / "reactor.yaml"),
        }
        process = await asyncio.create_subprocess_exec(
            str(installed_dir / executable.name),
            cwd=installed_dir,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=0x08000000,
        )
        assert process.stderr is not None
        stderr_drain = asyncio.create_task(process.stderr.read())
        try:
            hello = await _request(process, "system.hello", "hello-smoke")
            if hello.get("protocol_version") != 1:
                raise RuntimeError("system.hello returned an incompatible protocol")

            health = await _request(process, "system.health", "health-smoke")
            runtime = health.get("runtime")
            database = health.get("database")
            if health.get("ok") is not True:
                raise RuntimeError("system.health did not report readiness")
            if not isinstance(runtime, dict) or runtime.get("bundled_runtime") is not True:
                raise RuntimeError("backend is not running from its bundled Python runtime")
            if (
                not isinstance(database, dict)
                or Path(database.get("path", "")) != data_dir / "reactor.db"
            ):
                raise RuntimeError("backend did not use the isolated Unicode data path")
            if not (data_dir / "reactor.db").is_file():
                raise RuntimeError("backend did not create its database at the selected path")

            await _request(process, "system.shutdown", "shutdown-smoke")
            if process.stdin is None:
                raise RuntimeError("backend stdin disappeared before shutdown")
            stdin = process.stdin
            stdin.close()
            await stdin.wait_closed()
            await asyncio.wait_for(process.wait(), timeout=10)
            if process.returncode != 0:
                raise RuntimeError("backend did not exit cleanly")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            await stderr_drain


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--backend-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1]
        / "desktop"
        / "src-tauri"
        / "resources"
        / "reactor-backend",
    )
    parser.add_argument(
        "--no-copy",
        action="store_true",
        help="run the backend from the supplied directory instead of copying it",
    )
    args = parser.parse_args()
    asyncio.run(smoke(args.backend_dir.resolve(), copy_bundle=not args.no_copy))
    print("system.hello: PASS")
    print("system.health: PASS (bundled Python; Unicode install/data paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
