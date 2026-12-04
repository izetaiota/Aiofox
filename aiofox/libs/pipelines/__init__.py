"""Pipelines that download the media an item points to.

Register them in ``ITEM_PIPELINES``::

    ITEM_PIPELINES = {'aiofox.libs.pipelines.FilesPipeline': 1}

See ``doc/pipelines.md``.
"""
from aiofox.libs.pipelines.files import FileException, FilesPipeline
from aiofox.libs.pipelines.images import ImageException, ImagesPipeline

__all__ = ['FileException', 'FilesPipeline', 'ImageException', 'ImagesPipeline']
