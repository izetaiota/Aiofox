"""A crawl shared by several workers through a Redis queue.

``quotes_worker.py`` is the spider each worker runs, ``feeder.py`` puts the
first requests into the queue they share.
"""
