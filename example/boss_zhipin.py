"""Crawl job listings from BOSS Zhipin (zhipin.com) with Aiofox + Playwright.

BOSS Zhipin protects its search API (``/wapi/zpgeek/search/joblist.json``) with
a JavaScript challenge (``security.html`` -> ``__zp_stoken__`` cookie) and
browser-fingerprint checks. Plain HTTP requests receive ``code=37`` and cannot
fetch the listing directly.

This example shows how to handle a JS-challenged SPA cleanly inside Aiofox:

1. **Browser rendering with a dedicated session** (``meta["playwright"] = True``
   and ``meta["session_id"] = "boss_zhipin"``) so the ``__zp_stoken__`` cookie
   and any verification state stay in one ``BrowserContext``.
2. **A picklable page action** (:class:`BossJobListAction`) hooked right after
   ``wait_until="commit"``: it intercepts ``joblist.json`` responses before the
   first XHR fires, waits through the automatic ``security.html`` redirect (and
   optionally waits for manual verification if ``verify.html`` appears in
   headed mode), scrolls the list to load multiple pages, and embeds the
   captured JSON into the page DOM for :meth:`BossZhipinSpider.parse`.
3. **Dual parsing**: ``parse()`` prefers the structured JSON captured from the
   API and falls back to CSS selectors on the rendered job cards.
4. **Built-in ban detection**: :class:`BanDetectionMiddleware` +
   :meth:`BossZhipinSpider.is_banned` marks refused pages (``verify.html`` /
   login redirect) instead of blindly retrying.

Prerequisites::

    pip install "aiofox[playwright]" && python -m playwright install chromium

Run it directly or via ``aiofox runspider``::

    aiofox runspider example/boss_zhipin.py -a query=AI -a city=深圳 -a max_pages=3 -o boss_sz_ai.jsonl -L INFO
    aiofox runspider example/boss_zhipin.py -a query=大模型 -a city=101280600 -o boss_llm.csv -L INFO

Optional parameters (``-a key=value``):

- ``query``: Search keyword, or comma-separated keywords (default: ``AI``).
- ``city``: City name or BOSS city code (default: ``深圳`` / ``101280600``).
- ``max_pages``: Maximum scroll pages to load per keyword, ~15 jobs/page (default: ``3``).
- ``scroll_pause``: Base seconds to wait between scroll page loads (default: ``3.5``).
- ``cookie``: Raw ``Cookie`` header string from a logged-in browser (or env ``BOSS_COOKIE``).
- ``cookie_file``: Path to a text file (raw Cookie header) or JSON cookie list.
- ``save_cookies``: Path to write session cookies (JSON) after a successful crawl for reuse.
- ``proxy``: Proxy URL for Playwright, e.g. ``http://127.0.0.1:7890``.
- ``verify_wait``: Seconds to wait for manual verification if ``verify.html`` opens (default: ``60``).

Note:
    - Do not set an outdated ``PLAYWRIGHT_USER_AGENT`` in settings — BOSS Zhipin
      compares ``User-Agent`` against Chromium's real ``sec-ch-ua`` /
      ``navigator.userAgentData`` and rejects mismatched versions.
    - Keep ``PLAYWRIGHT_HEADLESS = False`` (default here) because headless
      Chromium triggers stricter checks and cannot show the verification window.
    - Unauthenticated guests are capped by BOSS Zhipin's backend to page 1
      (15 jobs per keyword) with empty ``salaryDesc``; pass logged-in cookies
      via ``-a cookie=...`` / ``-a cookie_file=...`` to unlock multi-page
      scrolling and salary fields, or pass multiple comma-separated keywords
      in ``-a query=...`` (deduplicated automatically by ``job_id``).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.spider import Spider
from aiofox.utils.log import logger as _module_logger

BOSS_BASE_URL = 'https://www.zhipin.com'
BOSS_SEARCH_URL = f'{BOSS_BASE_URL}/web/geek/jobs'
BOSS_JOB_DETAIL_URL = f'{BOSS_BASE_URL}/job_detail/{{job_id}}.html'

# Common BOSS Zhipin city codes; unknown numeric strings are accepted as-is.
CITY_CODES: dict[str, str] = {
    '全国': '100010000',
    '北京': '101010100',
    '上海': '101020100',
    '天津': '101030100',
    '重庆': '101040100',
    '广州': '101280100',
    '深圳': '101280600',
    '杭州': '101210100',
    '南京': '101190100',
    '苏州': '101190400',
    '成都': '101270100',
    '武汉': '101200100',
    '西安': '101110100',
    '长沙': '101250100',
    '厦门': '101230200',
    '合肥': '101220100',
}

EMBED_SCRIPT_ID = '__aiofox_boss_jobs__'
CARD_SELECTOR = 'li.job-card-box, li.job-card-wrapper'
LOGIN_GATE_SELECTOR = '.zp-job-list-login-card, .guide-login-tip'
_JOB_ID_RE = re.compile(r'/job_detail/([A-Za-z0-9_~-]+)\.html')

# Playwright enables CDP Runtime.enable, which causes Chromium's console.log /
# console.table to invoke object getters/toString() and false-positive BOSS
# Zhipin's disable-devtool script (redirecting to about:blank). Binding an empty
# function preserves V8's native "[native code]" toString() signature.
_STEALTH_INIT_SCRIPT = (
    '(() => {'
    '  const noop = (function() {}).bind(null);'
    '  console.log = noop;'
    '  console.table = noop;'
    '  console.clear = noop;'
    '})();'
)


def resolve_city_code(city: str | None) -> tuple[str, str]:
    """Resolve a city name or numeric code into ``(city_code, display_name)``."""
    raw = (city or '深圳').strip()
    if raw in CITY_CODES:
        return CITY_CODES[raw], raw
    if raw.isdigit():
        for name, code in CITY_CODES.items():
            if code == raw:
                return raw, name
        return raw, raw
    supported = ', '.join(sorted(CITY_CODES))
    raise ValueError(f'Unknown city {raw!r}; pass a BOSS city code or one of: {supported}')


def build_search_url(query: str, city_code: str) -> str:
    """Build the BOSS Zhipin SPA job search URL."""
    return f'{BOSS_SEARCH_URL}?{urlencode({"query": query, "city": city_code})}'


def parse_cookies_input(cookie: str | None = None,
                        cookie_file: str | None = None) -> list[dict[str, Any]]:
    """Parse a raw Cookie header string or JSON file into Playwright cookie dicts."""
    raw_text = (cookie or '').strip()
    if not raw_text and cookie_file:
        raw_text = Path(cookie_file).read_text(encoding='utf-8').strip()
    if not raw_text:
        return []

    if raw_text.startswith('['):
        loaded = json.loads(raw_text)
        result: list[dict[str, Any]] = []
        for entry in loaded:
            if not isinstance(entry, dict) or not entry.get('name'):
                continue
            item: dict[str, Any] = {
                'name': str(entry['name']),
                'value': str(entry.get('value', '')),
                'domain': str(entry.get('domain') or '.zhipin.com'),
                'path': str(entry.get('path') or '/'),
            }
            if 'httpOnly' in entry:
                item['httpOnly'] = bool(entry['httpOnly'])
            if 'secure' in entry:
                item['secure'] = bool(entry['secure'])
            result.append(item)
        return result

    cookies: list[dict[str, Any]] = []
    for part in raw_text.split(';'):
        part = part.strip()
        if '=' not in part:
            continue
        name, value = part.split('=', 1)
        name = name.strip()
        if name:
            cookies.append({
                'name': name,
                'value': value.strip(),
                'domain': '.zhipin.com',
                'path': '/',
            })
    return cookies


def parse_embedded_payload(html: str) -> dict[str, Any]:
    """Read the JSON payload injected by :class:`BossJobListAction`."""
    pattern = (
        rf'<script[^>]*id=["\']{re.escape(EMBED_SCRIPT_ID)}["\'][^>]*>'
        r'(.*?)</script>'
    )
    match = re.search(pattern, html or '', re.S)
    if not match:
        return {}
    raw = match.group(1).strip().replace('<\\/', '</')
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


class BossJobItem(Item):
    """Structured representation of one BOSS Zhipin job posting."""

    job_id = Field(py_type=str, required=True)
    title = Field(py_type=str, required=True)
    salary = Field(py_type=str, default='')
    city = Field(py_type=str, default='')
    district = Field(py_type=str, default='')
    business_area = Field(py_type=str, default='')
    experience = Field(py_type=str, default='')
    degree = Field(py_type=str, default='')
    skills = Field(py_type=list, default=list)
    labels = Field(py_type=list, default=list)
    welfare = Field(py_type=list, default=list)
    company = Field(py_type=str, default='')
    industry = Field(py_type=str, default='')
    stage = Field(py_type=str, default='')
    scale = Field(py_type=str, default='')
    boss_name = Field(py_type=str, default='')
    boss_title = Field(py_type=str, default='')
    boss_online = Field(py_type=bool, default=False)
    job_url = Field(py_type=str, default='')
    keyword = Field(py_type=str, default='')
    source = Field(py_type=str, default='api')


def item_from_api_job(raw: dict[str, Any], keyword: str = '') -> BossJobItem | None:
    """Convert one ``jobList`` element from ``joblist.json`` to :class:`BossJobItem`."""
    job_id = str(raw.get('encryptJobId') or '').strip()
    title = str(raw.get('jobName') or '').strip()
    if not job_id or not title:
        return None
    skills = [str(s).strip() for s in (raw.get('skills') or []) if str(s).strip()]
    labels = [str(s).strip() for s in (raw.get('jobLabels') or []) if str(s).strip()]
    welfare = [str(s).strip() for s in (raw.get('welfareList') or []) if str(s).strip()]
    return BossJobItem(
        job_id=job_id,
        title=title,
        salary=str(raw.get('salaryDesc') or '').strip(),
        city=str(raw.get('cityName') or '').strip(),
        district=str(raw.get('areaDistrict') or '').strip(),
        business_area=str(raw.get('businessDistrict') or '').strip(),
        experience=str(raw.get('jobExperience') or '').strip(),
        degree=str(raw.get('jobDegree') or '').strip(),
        skills=skills,
        labels=labels,
        welfare=welfare,
        company=str(raw.get('brandName') or '').strip(),
        industry=str(raw.get('brandIndustry') or '').strip(),
        stage=str(raw.get('brandStageName') or '').strip(),
        scale=str(raw.get('brandScaleName') or '').strip(),
        boss_name=str(raw.get('bossName') or '').strip(),
        boss_title=str(raw.get('bossTitle') or '').strip(),
        boss_online=bool(raw.get('bossOnline')),
        job_url=BOSS_JOB_DETAIL_URL.format(job_id=job_id),
        keyword=keyword,
        source='api',
    )


def items_from_dom(response: Any, keyword: str = '', default_city: str = '') -> list[BossJobItem]:
    """Fallback parser extracting job cards from rendered HTML when API data is absent."""
    items: list[BossJobItem] = []
    seen: set[str] = set()
    for idx, card in enumerate(response.css(CARD_SELECTOR), start=1):
        title = (
            card.css('a.job-name::text, .job-name::text, span.job-name::text').get() or ''
        ).strip()
        if not title:
            continue
        href = (
            card.css('a.job-name::attr(href), a.job-card-left::attr(href), a::attr(href)').get()
            or ''
        ).strip()
        match = _JOB_ID_RE.search(href)
        job_id = match.group(1) if match else f'dom-{idx}-{title}'
        if job_id in seen:
            continue
        seen.add(job_id)

        salary = (card.css('.job-salary::text, span.salary::text').get() or '').strip()
        area_text = (
            card.css('.company-location::text, span.job-area::text').get() or ''
        ).strip()
        area_parts = [p.strip() for p in re.split(r'[·\s]+', area_text) if p.strip()]
        city = area_parts[0] if len(area_parts) >= 1 else default_city
        district = area_parts[1] if len(area_parts) >= 2 else ''
        business_area = area_parts[2] if len(area_parts) >= 3 else ''

        tags = [
            t.strip()
            for t in card.css('ul.tag-list li::text, .job-info .tag-list li::text').getall()
            if t.strip()
        ]
        experience = tags[0] if len(tags) >= 1 else ''
        degree = tags[1] if len(tags) >= 2 else ''

        company = (
            card.css('.boss-name::text, .company-name a::text, .company-name::text').get() or ''
        ).strip()
        company_tags = [
            t.strip()
            for t in card.css('ul.company-tag-list li::text').getall()
            if t.strip()
        ]
        industry = company_tags[0] if len(company_tags) >= 1 else ''
        stage = company_tags[1] if len(company_tags) >= 2 else ''
        scale = company_tags[2] if len(company_tags) >= 3 else ''

        job_url = (
            BOSS_JOB_DETAIL_URL.format(job_id=match.group(1))
            if match
            else (response.urljoin(href) if href else '')
        )
        items.append(BossJobItem(
            job_id=job_id,
            title=title,
            salary=salary,
            city=city,
            district=district,
            business_area=business_area,
            experience=experience,
            degree=degree,
            labels=tags,
            company=company,
            industry=industry,
            stage=stage,
            scale=scale,
            job_url=job_url,
            keyword=keyword,
            source='dom',
        ))
    return items


class BossJobListAction:
    """Picklable ``playwright_page_action`` for BOSS Zhipin's SPA job listing.

    Must live at module top level so Aiofox's scheduler can pickle requests.
    """

    def __init__(self, max_pages: int = 3, scroll_pause: float = 3.5,
                 verify_wait: float = 60.0) -> None:
        self.max_pages = max(1, int(max_pages))
        self.scroll_pause = max(0.5, float(scroll_pause))
        self.verify_wait = max(0.0, float(verify_wait))

    async def __call__(self, page: Any) -> None:
        captured_jobs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        state: dict[str, Any] = {
            'pages_loaded': 0,
            'has_more': True,
            'res_count': None,
            'login_gate': False,
            'risk_codes': [],
        }

        async def intercept_joblist(route: Any) -> None:
            try:
                resp = await route.fetch(timeout=15000)
            except Exception:
                try:
                    await route.continue_()
                except Exception:
                    pass
                return
            try:
                payload = await resp.json()
            except Exception:
                payload = None
            if isinstance(payload, dict):
                code = payload.get('code')
                if code == 0:
                    zp = payload.get('zpData') or {}
                    job_list = zp.get('jobList') or []
                    added = 0
                    for job in job_list:
                        jid = str(job.get('encryptJobId') or '')
                        if jid and jid not in seen_ids:
                            seen_ids.add(jid)
                            captured_jobs.append(job)
                            added += 1
                    if added > 0:
                        state['pages_loaded'] += 1
                        state['has_more'] = bool(zp.get('hasMore', False))
                        if zp.get('resCount') is not None:
                            state['res_count'] = zp.get('resCount')
                elif code is not None:
                    state['risk_codes'].append({
                        'code': code,
                        'message': payload.get('message', ''),
                    })
            try:
                await route.fulfill(response=resp)
            except Exception:
                pass

        await page.route('**/wapi/zpgeek/search/joblist.json*', intercept_joblist)
        try:
            await self._wait_for_initial_jobs(page, captured_jobs)
            if captured_jobs or await self._card_count(page) > 0:
                await self._scroll_more_pages(page, captured_jobs, state)
            await self._inject_payload(page, captured_jobs, state)
        finally:
            try:
                await page.unroute('**/wapi/zpgeek/search/joblist.json*', intercept_joblist)
            except Exception:
                pass

    async def _wait_for_initial_jobs(self, page: Any,
                                     captured_jobs: list[dict[str, Any]]) -> None:
        """Wait through ``security.html`` (and optional manual ``verify.html``)."""
        verify_notified = False
        start = time.monotonic()
        # Allow up to 20s for normal security.html -> joblist.json, or longer if verify appears.
        normal_deadline = start + 20.0
        verify_deadline = start + max(20.0, self.verify_wait)

        while True:
            if captured_jobs and await self._card_count(page) > 0:
                # Let the DOM finish painting page 1 before scrolling.
                await page.wait_for_timeout(800)
                return

            url_now = page.url or ''
            now = time.monotonic()

            if 'verify.html' in url_now or '/web/user/' in url_now:
                if not verify_notified:
                    verify_notified = True
                    _module_logger.warning(
                        'BOSS Zhipin opened a verification/login page ({url}). '
                        'Complete it in the browser window within {secs:.0f}s to continue.',
                        url=url_now,
                        secs=max(0.0, verify_deadline - now),
                    )
                if now >= verify_deadline:
                    return
                # Once verification finishes and redirects back, give the job page a fresh 20s.
                normal_deadline = max(normal_deadline, now + 20.0)
            elif 'about:blank' in url_now and now - start >= 5.0:
                return
            elif now >= normal_deadline:
                return

            await page.wait_for_timeout(800)

    async def _scroll_more_pages(self, page: Any, captured_jobs: list[dict[str, Any]],
                                 state: dict[str, Any]) -> None:
        """Scroll down to trigger BOSS Zhipin's infinite-scroll pagination."""
        stalled = 0
        while state['pages_loaded'] < self.max_pages and state['has_more']:
            url_now = page.url or ''
            if 'verify.html' in url_now or '/web/user/' in url_now or 'about:blank' in url_now:
                break
            if await self._has_login_gate(page):
                state['login_gate'] = True
                break

            before_jobs = len(captured_jobs)
            before_cards = await self._card_count(page)

            # Scroll last card into view + scroll window to bottom + real wheel event.
            try:
                cards = page.locator(CARD_SELECTOR)
                count = await cards.count()
                if count > 0:
                    await cards.nth(count - 1).scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            try:
                await page.evaluate(
                    'window.scrollTo(0, document.documentElement.scrollHeight)'
                )
                await page.mouse.wheel(0, 1400)
            except Exception:
                break

            # Polite jittered pause while waiting for the next XHR batch.
            wait_limit = self.scroll_pause + random.uniform(0.5, 1.5)
            waited = 0.0
            loaded_new = False
            while waited < wait_limit:
                await asyncio.sleep(0.5)
                waited += 0.5
                if len(captured_jobs) > before_jobs or await self._card_count(page) > before_cards:
                    loaded_new = True
                    # Let the new page settle and pace politely before the next scroll.
                    await asyncio.sleep(max(1.0, self.scroll_pause * 0.6) + random.uniform(0.3, 1.0))
                    break
                if await self._has_login_gate(page):
                    state['login_gate'] = True
                    return

            if not loaded_new:
                stalled += 1
                if stalled >= 2:
                    break
            else:
                stalled = 0

    @staticmethod
    async def _card_count(page: Any) -> int:
        try:
            return int(await page.locator(CARD_SELECTOR).count())
        except Exception:
            return 0

    @staticmethod
    async def _has_login_gate(page: Any) -> bool:
        try:
            return bool(await page.locator(LOGIN_GATE_SELECTOR).first.is_visible(timeout=300))
        except Exception:
            return False

    @staticmethod
    async def _inject_payload(page: Any, captured_jobs: list[dict[str, Any]],
                              state: dict[str, Any]) -> None:
        """Attach captured API jobs to the DOM so ``TextResponse`` carries them to ``parse``."""
        payload = {
            'jobs': captured_jobs,
            'pages_loaded': state['pages_loaded'],
            'has_more': state['has_more'],
            'res_count': state['res_count'],
            'login_gate': state['login_gate'],
            'risk_codes': state['risk_codes'],
        }
        serialized = json.dumps(payload, ensure_ascii=False).replace('</', '<\\/')
        try:
            await page.evaluate(
                """([scriptId, text]) => {
                    let el = document.getElementById(scriptId);
                    if (!el) {
                        el = document.createElement('script');
                        el.id = scriptId;
                        el.type = 'application/json';
                        (document.body || document.documentElement).appendChild(el);
                    }
                    el.textContent = text;
                }""",
                [EMBED_SCRIPT_ID, serialized],
            )
        except Exception:
            pass


class BossZhipinSpider(Spider):
    """Scrape BOSS Zhipin job postings for a given city and keyword."""

    name = 'boss_zhipin'
    custom_settings = {
        'CONCURRENT_REQUESTS': 1,
        'DOWNLOAD_DELAY': 4,
        'RETRY_TIMES': 1,
        # BOSS Zhipin rejects HeadlessChrome / mismatched UA and may show verify.html.
        'PLAYWRIGHT_HEADLESS': False,
        'PLAYWRIGHT_MAX_PAGES': 1,
        'PLAYWRIGHT_PAGE_TIMEOUT': 90,
        'PLAYWRIGHT_LAUNCH_ARGS': ['--disable-blink-features=AutomationControlled'],
        'PLAYWRIGHT_VIEWPORT': {'width': 1440, 'height': 900},
        'PLAYWRIGHT_LOCALE': 'zh-CN',
        'PLAYWRIGHT_TIMEZONE_ID': 'Asia/Shanghai',
        'PLAYWRIGHT_INIT_SCRIPTS': [_STEALTH_INIT_SCRIPT],
        # Keep images/fonts loaded so verify.html renders cleanly if triggered.
        'PLAYWRIGHT_BLOCK_RESOURCES': ['media'],
        # Mark blocked / verification pages via BanDetectionMiddleware without blind loops.
        'BAN_DETECTION_ENABLED': True,
        'BAN_ACTION': 'none',
    }

    def __init__(self, query: str = 'AI', city: str = '深圳', max_pages: int | str = 3,
                 scroll_pause: float | str = 3.5, cookie: str | None = None,
                 cookie_file: str | None = None, save_cookies: str | None = None,
                 proxy: str | None = None, verify_wait: float | str = 60,
                 **kwargs: Any) -> None:
        raw_queries = [q.strip() for q in (query or 'AI').split(',') if q.strip()]
        self.queries = raw_queries or ['AI']
        self.query = self.queries[0]
        self.city_code, self.city_name = resolve_city_code(city)
        self.max_pages = max(1, int(max_pages))
        self.scroll_pause = max(0.5, float(scroll_pause))
        self.verify_wait = max(0.0, float(verify_wait))
        self.proxy = (proxy or '').strip() or None
        self.save_cookies = (save_cookies or '').strip() or None
        self.cookies = parse_cookies_input(
            cookie=cookie or os.environ.get('BOSS_COOKIE'),
            cookie_file=cookie_file,
        )
        self._seen_job_ids: set[str] = set()
        self._scraped_count = 0
        self._districts: Counter[str] = Counter()
        self._companies: set[str] = set()
        urls = [build_search_url(q, self.city_code) for q in self.queries]
        super().__init__(start_urls=urls, **kwargs)

    async def start_requests(self):
        page_budget = max(
            45.0,
            self.verify_wait + self.max_pages * (self.scroll_pause * 2.5 + 8.0) + 20.0,
        )
        for idx, (keyword, url) in enumerate(zip(self.queries, self.start_urls)):
            meta: dict[str, Any] = {
                'playwright': True,
                'session_id': 'boss_zhipin',
                'keyword': keyword,
                # Return from goto() on commit so BossJobListAction attaches its XHR
                # route before page JS sends the first POST /wapi/zpgeek/search/joblist.json.
                'playwright_wait_until': 'commit',
                'playwright_timeout': page_budget,
                'playwright_page_action': BossJobListAction(
                    max_pages=self.max_pages,
                    scroll_pause=self.scroll_pause,
                    verify_wait=self.verify_wait,
                ),
            }
            if idx == 0 and self.cookies:
                meta['playwright_cookies'] = self.cookies
            if self.proxy:
                meta['playwright_proxy'] = self.proxy

            yield Request(url, callback=self.parse, dont_filter=True, meta=meta)

    def is_banned(self, response: Any) -> bool | None:
        """Tell BanDetectionMiddleware whether BOSS Zhipin blocked this response."""
        payload = parse_embedded_payload(response.text)
        if payload.get('jobs'):
            return False
        url = response.url or ''
        if any(marker in url for marker in ('verify.html', 'security.html', '/web/user/', 'about:blank')):
            return True
        text = response.text or ''
        if '安全验证' in text and '异常访问行为' in text:
            return True
        return None

    async def parse(self, response: Any):
        req = getattr(response, 'request', None)
        keyword = (req.meta.get('keyword') if req is not None else None) or self.query
        payload = parse_embedded_payload(response.text)
        api_jobs = payload.get('jobs') or []
        risk_codes = payload.get('risk_codes') or []

        if response.ban_reason and not api_jobs:
            self.logger.warning(
                f'BOSS Zhipin refused the request ({response.ban_reason}) at {response.url}. '
                f'Risk codes: {risk_codes}. '
                'Tip: complete verification in the browser window, pass -a cookie=... / '
                '-a cookie_file=..., or use a fresh proxy (-a proxy=http://...).'
            )
            return

        items: list[BossJobItem] = []

        for raw in api_jobs:
            item = item_from_api_job(raw, keyword=keyword)
            if item is not None and item['job_id'] not in self._seen_job_ids:
                self._seen_job_ids.add(item['job_id'])
                items.append(item)

        if not items and not api_jobs:
            # Fallback to rendered HTML cards (useful when testing saved HTML / snapshots).
            for item in items_from_dom(response, keyword=keyword, default_city=self.city_name):
                if item['job_id'] not in self._seen_job_ids:
                    self._seen_job_ids.add(item['job_id'])
                    items.append(item)

        if (items or api_jobs) and self.save_cookies and getattr(response, 'cookies', None):
            self._dump_cookies(response.cookies)

        if payload.get('login_gate') and self.max_pages > 1:
            self.logger.info(
                f'Query {keyword!r}: BOSS Zhipin caps guest browsing at page 1 (login prompt shown). '
                'Pass logged-in cookies via -a cookie_file=... for multi-page scrolling & salaries.'
            )

        self.logger.info(
            f'Parsed {len(items)} new jobs ({len(api_jobs)} fetched) for '
            f'city={self.city_name}({self.city_code}) query={keyword!r} '
            f'(api_pages={payload.get("pages_loaded", 0)}, '
            f'res_count={payload.get("res_count")}, risk_codes={risk_codes})'
        )

        for item in items:
            self._scraped_count += 1
            if item['district']:
                self._districts[item['district']] += 1
            if item['company']:
                self._companies.add(item['company'])
            yield item

    def _dump_cookies(self, cookies: dict[str, str]) -> None:
        if not self.save_cookies:
            return
        target = Path(self.save_cookies)
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = [
            {'name': name, 'value': value, 'domain': '.zhipin.com', 'path': '/'}
            for name, value in cookies.items()
        ]
        target.write_text(json.dumps(serialized, ensure_ascii=False, indent=2), encoding='utf-8')
        self.logger.info(f'Saved {len(serialized)} session cookies to {target}')

    def closed(self, reason: str) -> None:
        top_districts = ', '.join(
            f'{name}:{count}' for name, count in self._districts.most_common(5)
        )
        self.logger.info(
            f'Finished ({reason}): {self._scraped_count} jobs across '
            f'{len(self._companies)} companies'
            + (f' | top districts: {top_districts}' if top_districts else '')
        )


if __name__ == '__main__':
    BossZhipinSpider().start()
