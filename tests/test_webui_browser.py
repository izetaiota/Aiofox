"""The built Web UI in a real browser: ``aiofox web`` in a process of its own, a crawl started
from its pages, watched on its page and found ended in the list. Skipped without the built
pages (a checkout where ``pnpm build`` never ran) or without Playwright's chromium."""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aiofox.libs.webui import app as app_module
from aiofox.libs.webui import files
from test_crawl_e2e import _Handler, _Server, playwright_available
from test_webui_jobs import make_project


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestThePagesInABrowser(unittest.IsolatedAsyncioTestCase):
    """Needs `playwright install chromium` and the built pages as well."""

    async def asyncSetUp(self):
        if not (app_module.STATIC_DIR / 'index.html').is_file():
            self.skipTest('the front end is not built (pnpm build in web/)')
        from playwright.async_api import async_playwright
        try:
            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch()
        except Exception as exc:  # no chromium on this machine is no failure
            self.skipTest(f'Playwright cannot start chromium (python -m playwright install chromium): {exc}')
        self.addAsyncCleanup(self.browser.close)
        self.addAsyncCleanup(self.playwright.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = make_project(Path(tmp.name) / 'demo')
        self.site = _Server(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'aiofox', 'web', '--port', '0', '--no-browser'], cwd=self.project,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.said: list[str] = []
        threading.Thread(target=self.read, daemon=True).start()
        self.addCleanup(self.end)

    def read(self):
        for line in self.process.stdout:
            self.said.append(line)

    def end(self):
        """A crawl the pages started is asked to end first; the UI goes once it is over, and the
        temporary directory after both."""
        jobs = self.project / '.aiofox' / 'jobs'
        deadline = time.monotonic() + 60
        while self.process.poll() is None and time.monotonic() < deadline:
            written = list(jobs.glob(f'*/{files.JOB_FILE}'))
            for path in written:
                (path.parent / files.STOP_FILE).touch()
            if not any((files.read_json(path) or {}).get('state') == 'running' for path in written):
                break
            time.sleep(0.2)
        self.process.terminate()
        self.process.wait(timeout=60)
        self.process.stdout.close()
        # behind the python.exe of a venv on Windows stands the interpreter itself, which runs
        # in the project directory and lets go of it a moment after the launcher is gone
        away = self.project.with_name('leaving')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                self.project.rename(away)
            except PermissionError:
                time.sleep(0.1)
            else:
                away.rename(self.project)
                break

    def address_of(self, timeout=120):
        """The address the UI said it listens on."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = re.search(r'Open (http://\S+) for the Web UI', ''.join(self.said))
            if found:
                return found.group(1)
            if self.process.poll() is not None:
                break
            time.sleep(0.05)
        self.fail('aiofox web did not say where it listens:\n' + ''.join(self.said))

    async def test_a_crawl_started_from_the_pages_is_watched_to_its_end(self):
        page = await self.browser.new_page()
        page.set_default_timeout(30000)
        problems: list[str] = []
        page.on('pageerror', lambda exc: problems.append(str(exc)))
        page.on('console', lambda message: problems.append(message.text) if message.type == 'error' else None)

        # the login page has the default account filled in: one click, and the overview is there
        await page.goto(self.address_of(), wait_until='domcontentloaded')
        card = page.locator('.login-card')
        await card.wait_for()
        self.assertEqual(await card.locator('input').nth(0).input_value(), 'aiofox')
        self.assertTrue(await card.locator('input[type="password"]').input_value())
        await page.get_by_role('button', name='登录').click()
        await page.get_by_role('heading', name='demo').wait_for()

        # start a crawl of the site from the spiders page and go to its page
        base = f'http://127.0.0.1:{self.site.server_port}'
        await page.get_by_role('menuitem', name='爬虫').click()
        row = page.locator('.el-table__row', has_text='site')
        await row.get_by_role('button', name='运行').click()
        dialog = page.get_by_role('dialog')
        await dialog.wait_for()
        arguments = dialog.locator('.el-form-item').filter(has_text='爬虫参数')
        await arguments.get_by_placeholder('名称').nth(0).fill('start')
        await arguments.get_by_placeholder('值').nth(0).fill(base)
        await page.get_by_role('button', name='启动并查看').click()

        # its page follows it to the end, with what it got
        await page.get_by_text('已完成', exact=True).first.wait_for(timeout=120000)
        shown = await page.inner_text('body')
        self.assertRegex(shown, r'site')  # its name at the top of the page
        self.assertRegex(shown, r'[1-9]\d*\s+页面')  # and the pages it crawled, counted

        # and the list has it as ended
        await page.get_by_role('menuitem', name='任务').click()
        await page.locator('.el-table__row', has_text='已完成').first.wait_for()
        self.assertEqual(problems, [])
