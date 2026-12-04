from asyncio import Queue

from aiofox.queue import BaseQueue


class PriorityQueue(BaseQueue):

    def __init__(self, server, spider, serializer="pickle"):
        super().__init__(server, spider)
        self.serializer = self.__compat__[serializer]

    def qsize(self) -> int:
        """Return the length of the queue"""
        return self.server.qsize()

    async def push(self, request):
        data = self._encode_request(request)
        await self.server.put(data)

    async def pop(self, timeout: int = 0, count: int = 0) -> list:
        _item = await self.server.get()
        return [self._decode_request(_item)]

    def peek_all(self) -> list:
        """Every queued item, encoded, in the order ``pop`` returns them."""
        return list(self.server._queue)

    def extend(self, items) -> None:
        """Add encoded items (as returned by :meth:`peek_all`) to the end of the queue."""
        for item in items:
            self.server.put_nowait(item)


def memory_queue(spider) -> PriorityQueue:
    """
    async def run():
        queue = memery_queue('message:queue')
        await queue.push({"url": "https://www.baidu.com/?kw=1", "task_id": '123'})
        print(await queue.pop())


    if __name__ == "__main__":
        import asyncio
        asyncio.run(run())

    """
    server = Queue()
    return PriorityQueue(server=server, spider=spider)


spider_queue = memory_queue
