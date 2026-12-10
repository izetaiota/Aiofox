import os
import sys
import tempfile
import tomllib
import unittest
import warnings
from datetime import timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

import aiofox
from aiofox.cmdline import _get_commands_dict
from aiofox.core.downloader.handlers.aiohttp import AioHttpDownloadHandler
from aiofox.inject import DependencyInjection
from aiofox.libs.extensions.corestats import CoreStats
from aiofox.queue.redis._queue_async import AsyncRedis
from aiofox.settings import Settings, default_settings
from aiofox.utils.common import closest_aiofox_cfg
from aiofox.utils.tools import get_project_settings


class TestPy312Upgrade(unittest.IsolatedAsyncioTestCase):
    """Regression tests for Python 3.12 upgrade and aiofox rename."""

    def test_runtime_is_py312_or_newer(self):
        self.assertGreaterEqual(sys.version_info[:2], (3, 12))

    def test_pyproject_requires_python_312(self):
        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        with pyproject.open("rb") as f:
            data = tomllib.load(f)
        self.assertEqual(data["project"]["name"], "aiofox")
        self.assertEqual(data["project"]["requires-python"], ">=3.12")
        self.assertEqual(aiofox.__version__, "1.0.0")

    def test_default_settings_module_paths(self):
        self.assertEqual(default_settings.BOT_NAME, "aiofox")
        for attr in ("DOWNLOAD_HANDLER", "SCHEDULER", "STATS_CLASS"):
            self.assertTrue(getattr(default_settings, attr).startswith("aiofox."))
        for mapping in (
            default_settings.DI_CONFIG,
            default_settings.DI_CONFIG_CLS,
            default_settings.DI_CREATE_CLS,
        ):
            for val in mapping.values():
                self.assertTrue(val.startswith("aiofox."), f"Unexpected path: {val}")

    def test_corestats_uses_timezone_aware_utc(self):
        stats = MagicMock()
        cs = CoreStats(stats)
        spider = MagicMock()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            cs.spider_opened(spider)
            cs.spider_closed(spider, "finished")
        self.assertEqual(caught, [])
        self.assertEqual(cs.start_time.tzinfo, timezone.utc)

    def test_cmdline_excludes_base_command_classes(self):
        cmds = _get_commands_dict(Settings(), inproject=True)
        self.assertNotIn("commands", cmds)
        for expected in ("crawl", "genspider", "onespider", "runspider", "startproject", "version"):
            self.assertIn(expected, cmds)

    def test_aiofox_env_prefix_not_truncated(self):
        os.environ["AIOFOX_DOWNLOAD_DELAY"] = "9"
        try:
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                settings = get_project_settings()
            self.assertEqual(settings["DOWNLOAD_DELAY"], "9")
        finally:
            del os.environ["AIOFOX_DOWNLOAD_DELAY"]

    def test_load_all_spider_uses_find_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            spider_file = Path(tmp) / "sample_spider.py"
            spider_file.write_text(
                "class DemoSpider:\n    name = 'demo_py312'\n",
                encoding="utf-8",
            )
            spiders = DependencyInjection.load_all_spider(tmp)
            self.assertIn("demo_py312", spiders)

    def test_closest_aiofox_cfg_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "aiofox.cfg"
            cfg.write_text("[settings]\ndefault = settings\n", encoding="utf-8")
            nested = Path(tmp) / "a" / "b"
            nested.mkdir(parents=True)
            self.assertEqual(Path(closest_aiofox_cfg(str(nested))).resolve(), cfg.resolve())

    def test_aiohttp_handler_init_without_running_loop(self):
        """AioHttpDownloadHandler.__init__ must not create a session, nor its
        TCPConnector, synchronously: they are made on the first request."""
        settings = Settings({"DOWNLOAD_TIMEOUT": 15})
        crawler = MagicMock()
        crawler.settings = settings
        with patch("aiohttp.ClientSession") as session_cls, patch("aiohttp.TCPConnector") as connector:
            handler = AioHttpDownloadHandler(settings, crawler)
        session_cls.assert_not_called()
        connector.assert_not_called()
        self.assertEqual(handler._idle, {})
        timeout = handler._build_timeout(15)
        self.assertIsInstance(timeout, aiohttp.ClientTimeout)
        self.assertEqual(timeout.total, 15)

    async def test_async_redis_uses_aclose(self):
        ar = AsyncRedis()
        mock_redis = AsyncMock()
        ar._AsyncRedis__redis_instance = mock_redis
        await ar.close()
        mock_redis.aclose.assert_awaited_once()
        mock_redis.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
