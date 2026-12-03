import asyncio


class Scheduler:

    def __init__(self, _queue_df, spider, stats, dupefilter=None):
        self.queue = _queue_df
        self.stats = stats
        self.spider = spider
        self.dupefilter = dupefilter

    @classmethod
    def from_crawler(cls, crawler):
        raise NotImplementedError(
            '{} from_crawler method must define'.format(cls.__class__.__name__))

    @staticmethod
    def dupefilter_from_crawler(crawler):
        """Build the duplicate filter named by ``DUPEFILTER_CLASS``.

        Setting ``DUPEFILTER_CLASS = None`` disables duplicate filtering.
        """
        path = crawler.settings.get('DUPEFILTER_CLASS')
        if not path:
            return None
        dupefilter_cls = crawler.DI.load_object(path)
        return crawler.DI.create_instance(dupefilter_cls, crawler.settings, crawler)

    async def enqueue_request(self, request):
        if not request.dont_filter and self.dupefilter is not None \
                and self.dupefilter.request_seen(request):
            if self.stats:
                self.stats.inc_value('dupefilter/filtered', spider=self.spider)
            self.dupefilter.log(request, self.spider)
            return False
        if self.stats:
            self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)
        await self.queue.push(request)
        return True

    async def async_next_request(self, count=None):
        # Use the provided count or get from settings
        if count is None:
            count = getattr(self.spider, 'settings', {}).get('TASK_BEAT_BATCH_SIZE', 100)

        _results = await self.queue.pop(count=count)
        if self.stats and _results:
            self.stats.inc_value('scheduler/dequeued/redis', count=len(_results), spider=self.spider)
        return _results

    async def open(self, start_requests):
        if asyncio.iscoroutine(self.queue):
            self.queue = await self.queue
        if self.dupefilter is not None:
            self.dupefilter.open()
        async for request in start_requests:
            await self.enqueue_request(request)

    async def close(self, slot):
        if slot.inprogress:
            # Requests still in flight go straight back into the queue, bypassing
            # the dupefilter that has already seen them, so that a persistent
            # queue can resume them in a later run.
            for request in slot.inprogress:
                if self.stats:
                    self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)
                await self.queue.push(request)
        await self.queue.close()
        if self.dupefilter is not None:
            self.dupefilter.close('finished')

    def __len__(self):
        return self.queue.qsize()

    async def has_pending_requests(self):
        return len(self) > 0
