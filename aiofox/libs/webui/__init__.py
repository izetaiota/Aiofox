"""The Web UI (``aiofox web``): a browser console over the crawls of a project.

The package has two halves that never meet in one process. :mod:`aiofox.libs.webui.reporter`
runs in a crawl and writes what the crawl does into a directory; :mod:`aiofox.libs.webui.jobs`
and :mod:`aiofox.libs.webui.app` run in the UI, start crawls, read what they wrote and serve
it. :mod:`aiofox.libs.webui.files` is what the two agree on.
"""
