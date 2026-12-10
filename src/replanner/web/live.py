import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator

from replanner import db

log = logging.getLogger("replanner.live")


class LiveUpdates:
    def __init__(self, database_url: str, max_screens: int = 300):
        self.database_url = database_url
        self.max_screens = max_screens
        self.version = 0
        self.screens = 0
        self.connected = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.changed = asyncio.Event()
        self.stopping = threading.Event()

    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        threading.Thread(target=self.listen, daemon=True).start()

    def stop(self) -> None:
        self.stopping.set()
        self.wake()

    def wake(self) -> None:
        self.version += 1
        waiting, self.changed = self.changed, asyncio.Event()
        waiting.set()

    def listen(self) -> None:
        while not self.stopping.is_set():
            try:
                with db.connect(self.database_url, autocommit=True) as conn:
                    conn.execute("listen desk_changed")
                    self.connected = True
                    self.loop.call_soon_threadsafe(self.wake)
                    while not self.stopping.is_set():
                        for _ in conn.notifies(timeout=2, stop_after=1):
                            self.loop.call_soon_threadsafe(self.wake)
            except Exception as error:
                self.connected = False
                log.warning("live updates lost the database (%s), trying again", type(error).__name__)
                time.sleep(2)

    async def stream(self, still_allowed) -> AsyncIterator[str]:
        self.screens += 1
        checked = time.monotonic()
        try:
            yield "retry: 3000\n\n"
            while not self.stopping.is_set():
                waiting = self.changed
                try:
                    await asyncio.wait_for(waiting.wait(), timeout=15)
                    yield f"event: changed\ndata: {self.version}\n\n"
                except TimeoutError:
                    yield ": still here\n\n"
                if time.monotonic() - checked > 60:
                    checked = time.monotonic()
                    if not await asyncio.to_thread(still_allowed):
                        return
        finally:
            self.screens -= 1
