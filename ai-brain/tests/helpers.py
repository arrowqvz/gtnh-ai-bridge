"""Small helpers shared by the test modules."""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Awaitable, TypeVar

T = TypeVar("T")


def run_async(awaitable: Awaitable[T]) -> T:
    """Run one coroutine to completion in a fresh event loop.

    The test suite deliberately avoids pytest-asyncio so it only depends on the
    packages named in the task requirements.
    """

    return asyncio.run(awaitable)


def deep_copy_json(value: Any) -> Any:
    import json

    return json.loads(json.dumps(value))


class ThreadedBridgeServer:
    """Run an asyncio mock bridge on its own thread.

    Needed by CLI tests because ``main()`` calls ``asyncio.run`` itself.
    """

    def __init__(self, server: Any) -> None:
        self.server = server
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def __enter__(self) -> "ThreadedBridgeServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def start(self) -> None:
        loop = asyncio.new_event_loop()

        def runner() -> None:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self.server.start())
            self._ready.set()
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(self.server.stop())
                loop.close()

        self._loop = loop
        self._thread = threading.Thread(target=runner, daemon=True, name="mock-bridge-server")
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("mock bridge server did not start in time")

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._loop = None
        self._thread = None

