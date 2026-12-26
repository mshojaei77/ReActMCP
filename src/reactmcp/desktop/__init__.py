"""Local-first ReActor desktop sidecar package."""

from reactmcp.desktop.backend import Backend
from reactmcp.desktop.dispatcher import Dispatcher
from reactmcp.desktop.protocol import (
    BACKEND_VERSION,
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    Event,
    Request,
    Response,
)

__all__ = [
    "BACKEND_VERSION",
    "MAX_MESSAGE_BYTES",
    "PROTOCOL_VERSION",
    "Backend",
    "Dispatcher",
    "Event",
    "Request",
    "Response",
]
