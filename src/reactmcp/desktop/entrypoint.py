"""JSON-RPC sidecar entrypoint: stdin requests, stdout responses/events, stderr logs."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from reactmcp.desktop.backend import Backend
from reactmcp.desktop.dispatcher import Dispatcher
from reactmcp.desktop.protocol import (
    MAX_MESSAGE_BYTES,
    ProtocolError,
    Response,
    Event,
    parse_request,
)


async def main() -> int:
    def emit(message: object) -> None:
        if isinstance(message,Event):
            sys.stdout.buffer.write(message.model_dump_json().encode()+b"\n")
            sys.stdout.buffer.flush()

    from reactmcp.desktop.workspace import Workspace
    backend = Workspace(emit=emit)
    dispatcher = Dispatcher(backend)
    backend.register(dispatcher)
    await backend.start()
    write_lock = asyncio.Lock()
    requests: set[asyncio.Task[Any]] = set()
    shutdown = asyncio.Event()

    async def send(payload: Response) -> None:
        line = payload.model_dump_json()
        async with write_lock:
            sys.stdout.buffer.write((line + "\n").encode())
            sys.stdout.flush()

    async def handle(raw: str) -> None:
        try:
            request = parse_request(raw)
        except ProtocolError as exc:
            print(f"[desktop] malformed request: {exc.code}", file=sys.stderr, flush=True)
            return

        try:
            response = await dispatcher.dispatch(request)
        finally:
            if request.method == "system.shutdown":
                shutdown.set()
        await send(response)

    async def reader() -> None:
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.buffer.readline,MAX_MESSAGE_BYTES+1)
            if not line:
                return
            if len(line) > MAX_MESSAGE_BYTES:
                print("[desktop] oversized message; terminating", file=sys.stderr, flush=True)
                return
            task = asyncio.create_task(handle(line.decode("utf-8").rstrip("\n")))
            requests.add(task)
            task.add_done_callback(requests.discard)

    reader_task = asyncio.create_task(reader())
    shutdown_waiter = asyncio.create_task(shutdown.wait())
    try:
        await asyncio.wait(
            {reader_task, shutdown_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        shutdown_waiter.cancel()
        for task in list(requests):
            task.cancel()
        if requests:
            await asyncio.gather(*requests, return_exceptions=True)
        await backend.stop()
        reader_task.cancel()
        try:
            await reader_task
        except (asyncio.CancelledError, Exception):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
