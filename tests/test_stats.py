"""The stats collector of a crawler is the one STATS_CLASS names."""
import unittest

from aiofox import call_grace_instance
from aiofox.crawler import Crawler
from aiofox.libs.statscollectors import DummyStatsCollector, MemoryStatsCollector
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _StatsSpider(Spider):
    name = 'stats'


class _TaggedCollector(MemoryStatsCollector):
    """A collector of one's own, as a user would write it."""


class TestStatsClass(unittest.TestCase):

    def crawler(self, **settings):
        return call_grace_instance(Crawler, _StatsSpider, settings=Settings(settings))

    def test_by_default_the_stats_are_kept(self):
        stats = self.crawler().stats
        self.assertIsInstance(stats, MemoryStatsCollector)
        stats.inc_value('pages')
        self.assertEqual(stats.get_value('pages'), 1)

    def test_the_dummy_collector_counts_nothing(self):
        stats = self.crawler(STATS_CLASS='aiofox.libs.statscollectors.DummyStatsCollector').stats
        self.assertIsInstance(stats, DummyStatsCollector)
        stats.inc_value('pages')
        self.assertIsNone(stats.get_value('pages'))

    def test_a_collector_of_ones_own(self):
        stats = self.crawler(STATS_CLASS=f'{__name__}._TaggedCollector').stats
        self.assertIsInstance(stats, _TaggedCollector)


if __name__ == '__main__':
    unittest.main()
