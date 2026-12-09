"""Put the first requests into the queues of the shards, from outside the crawl.

    REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_shards/feeder.py 10

The argument is how many pages of quotes to ask for (10 by default). A request
goes to the queue of its shard, found the way the nodes find it
(``aiofox.queue.shards``): ``shard_of`` says which shard, ``shard_queue_key``
how its queue is called. The nodes (``quotes_shard.py``) take it from there.

This script runs outside any crawl: it needs nothing but Redis and the
``aiofox`` package. Use it instead of the spider's ``start_urls``; the nodes
then wait for what comes (``-s SPIDER_IDLE=True``).
"""
import os
import sys
from urllib.parse import urlsplit

from aiofox.queue.redis import priority_queue, shard_of, shard_queue_key

# QUEUE_KEY, SHARD_COUNT and SHARD_BY of the nodes, for their spider "sharded_quotes"
QUEUE_KEY = 'sharded_quotes:requests'
SHARD_COUNT = int(os.environ.get('SHARD_COUNT', 3))
SHARD_BY = 'request'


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
    """Put one request per page of quotes into the queue of its shard; returns how many wait there."""
    redis_uri = redis_uri or os.environ.get('REDIS_URI', 'redis://127.0.0.1:6379/0')
    # one queue object per shard: each has its own key
    queues = [priority_queue(key=shard_queue_key(QUEUE_KEY, shard, SHARD_COUNT), redis_tcp=connection(redis_uri))
              for shard in range(SHARD_COUNT)]
    for page in range(1, pages + 1):
        request = {
            'url': f'https://quotes.toscrape.com/page/{page}/',
            'callback': 'parse',
            'meta': {'page': page},
            'priority': pages - page,  # the first pages first
        }
        queues[shard_of(request, SHARD_COUNT, SHARD_BY)].push(request)
    return sum(queue.qsize() for queue in queues)


if __name__ == '__main__':
    how_many = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    print(f'{feed(how_many)} request(s) waiting over {SHARD_COUNT} shard(s) of {QUEUE_KEY}')
