"""A crawl split in shards, each served by its own node, through Redis.

``quotes_shard.py`` is the spider each node runs, given its shard;
``feeder.py`` puts the first requests into the queues of the shards.
"""
