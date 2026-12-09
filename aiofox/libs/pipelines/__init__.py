"""Item pipelines: the ones that download the media an item points to, and
the ones that store items in a database.

Register them in ``ITEM_PIPELINES``::

    ITEM_PIPELINES = {
        'aiofox.libs.pipelines.FilesPipeline': 1,
        'aiofox.libs.pipelines.MongoPipeline': 300,
    }

The media pipelines are described in ``doc/pipelines.md``, the database
pipelines in ``doc/databases.md``.
"""
from aiofox.libs.pipelines.buffer import BufferedPipeline, document_of
from aiofox.libs.pipelines.files import FileException, FilesPipeline
from aiofox.libs.pipelines.images import ImageException, ImagesPipeline
from aiofox.libs.pipelines.mongo import MongoPipeline, MongoStore
from aiofox.libs.pipelines.mysql import MySQLPipeline, MySQLStore

__all__ = ['BufferedPipeline', 'FileException', 'FilesPipeline', 'ImageException', 'ImagesPipeline',
           'MongoPipeline', 'MongoStore', 'MySQLPipeline', 'MySQLStore', 'document_of']
