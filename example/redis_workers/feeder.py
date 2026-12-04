"""Put the first requests into the queue the workers share.

    REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_workers/feeder.py 10

The argument is how many pages of quotes to ask for (10 by default). The
workers (``quotes_worker.py``) take it from there. A request is given as the
queue stores it: ``callback`` names the spider method that gets the response,
and the higher a ``priority`` the earlier the request is taken.

This script runs outside any crawl: it needs nothing but Redis and the
``aiofox`` package.
"""
import os
import sys
from urllib.parse import urlsplit

from aiofox.queue.redis import priority_queue

# QUEUE_KEY of the worker, for its spider "quotes"
QUEUE_KEY = 'quotes:requests'


def connection(redis_uri):
    """What ``priority_queue`` takes for a ``redis://`` address.

    The password is passed even when the address has none: left out, the
    queue helper would assume one.
    """
    parts = urlsplit(redis_uri)
    return {
        'host': parts.hostname,
        'port': parts.port or 6379,
        'db': int(parts.path.strip('/') or 0),
        'password': parts.password,
    }


def feed(pages=10, redis_uri=None):
    """Put one request per page of quotes into the queue; returns how many wait there."""
    redis_uri = redis_uri or os.environ.get('REDIS_URI', 'redis://127.0.0.1:6379/0')
    queue = priority_queue(key=QUEUE_KEY, redis_tcp=connection(redis_uri))
    for page in range(1, pages + 1):
        queue.push({
            'url': f'https://quotes.toscrape.com/page/{page}/',
            'callback': 'parse',
            'meta': {'page': page},
            'priority': pages - page,  # the first pages first
        })
    return queue.qsize()


if __name__ == '__main__':
    how_many = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    print(f'{feed(how_many)} request(s) waiting in {QUEUE_KEY}')
