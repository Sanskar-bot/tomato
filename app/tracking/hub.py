"""One Redis pub/sub connection per process, shared by every open tracking stream.

Without this, each viewer would hold its own Redis connection, and Render's free Key Value
caps connections at 50. The hub pattern-subscribes to order:*:events and hands each event
to the asyncio.Queue of every stream watching that order."""
import asyncio
import json
import logging

log = logging.getLogger("tomato.hub")
RESYNC = {"event": "__resync__"}  # tells a stream to send a fresh snapshot


class Hub:
    def __init__(self, cache):
        self.cache = cache
        self.streams: dict[int, set[asyncio.Queue]] = {}

    def join(self, order_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.streams.setdefault(order_id, set()).add(q)
        return q

    def leave(self, order_id: int, q: asyncio.Queue) -> None:
        watchers = self.streams.get(order_id)
        if watchers is not None:
            watchers.discard(q)
            if not watchers:
                del self.streams[order_id]

    @staticmethod
    def _put(q: asyncio.Queue, item: dict) -> None:
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            # A slow viewer fell behind: drop its backlog and send it a fresh snapshot instead.
            while not q.empty():
                q.get_nowait()
            q.put_nowait(RESYNC)

    def resync_all(self) -> None:
        for watchers in self.streams.values():
            for q in watchers:
                self._put(q, RESYNC)

    async def run(self) -> None:
        reconnecting = False
        while True:
            pubsub = self.cache.pubsub()
            try:
                await pubsub.psubscribe("order:*:events")
                if reconnecting:
                    self.resync_all()  # events may have been missed while we were down
                reconnecting = False
                while True:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if not msg or msg.get("type") != "pmessage":
                        continue
                    order_id = int(msg["channel"].split(":")[1])
                    watchers = self.streams.get(order_id)
                    if watchers:
                        payload = json.loads(msg["data"])
                        for q in list(watchers):
                            self._put(q, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("pub/sub dropped; reconnecting")
                reconnecting = True
                await asyncio.sleep(1)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
