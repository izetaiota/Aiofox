from aiofox.core.scheduler import Scheduler
from aiofox.queue.memory import memory_queue


class MemoryScheduler(Scheduler):

    @classmethod
    def from_crawler(cls, crawler):
        return cls(_queue_df=memory_queue(crawler.spider), stats=crawler.stats, spider=crawler.spider,
                   dupefilter=cls.dupefilter_from_crawler(crawler))
