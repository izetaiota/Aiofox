"""
aiofox like for Aiofox signals

These signals are documented in doc/components.md (section 5.2). Please don't
add new signals here without documenting them there.
"""
from __future__ import annotations

engine_started = object()
engine_stopped = object()
spider_opened = object()
spider_idle = object()
spider_closed = object()
spider_error = object()
request_scheduled = object()
request_dropped = object()
request_reached_downloader = object()
# kept for code written against the Scrapy signal list: nothing in aiofox sends it
request_left_downloader = object()
response_received = object()
response_downloaded = object()
item_scraped = object()
item_dropped = object()
item_error = object()

# for backward compatibility
stats_spider_opened = spider_opened
stats_spider_closing = spider_closed
stats_spider_closed = spider_closed

item_passed = item_scraped

request_received = request_scheduled
