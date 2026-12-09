"""Store every item as a document in MongoDB (settings ``MONGO_*``).

See ``doc/databases.md``.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.libs.pipelines.buffer import BufferedPipeline
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler

INSTALL_HINT = "pymongo is not installed. Install it with 'pip install aiofox[mongodb]'"
# seconds to wait for the server when the crawl starts: after that the pipeline gives up
SELECT_TIMEOUT_MS = 5000


def pymongo() -> Any:
    """The pymongo package, imported here because it is an optional dependency.

    Missing, this raises ``ImportError`` with the way to get it, and not
    ``NotConfigured``: a pipeline that is registered must not be skipped
    quietly, the items would be lost.
    """
    try:
        import pymongo as module
    except ImportError as exc:
        raise ImportError(INSTALL_HINT) from exc
    return module


class MongoStore:
    """A MongoDB collection: ``open`` makes sure it can be reached, ``write``
    stores documents in it, ``close`` lets go of the connection.

    Synchronous, for a worker thread. With a *unique_key* a document replaces
    the one that has the same value in that field, and the collection gets a
    unique index on it when it has none (documents without the field are not
    in it: they are stored as documents of their own).
    """

    def __init__(self, uri: str, database: str, collection: str, unique_key: str | None = None) -> None:
        self.unique_key = unique_key
        self.logger = _module_logger
        self._pymongo = pymongo()
        # nothing is sent for the client: whether the server is there is settled by open()
        self._client = self._pymongo.MongoClient(uri, serverSelectionTimeoutMS=SELECT_TIMEOUT_MS)
        self._collection = self._client[database][collection]

    def open(self) -> None:
        """Make sure the server is there and the collection can be indexed as asked."""
        try:
            self._client.admin.command('ping')
        except self._pymongo.errors.PyMongoError as exc:
            raise ConnectionError(f'MongoDB cannot be used: {exc}') from exc
        if self.unique_key:
            # only the documents that have the field are in the index: the others
            # would all count as null, and only the first of them would fit
            self._collection.create_index(
                self.unique_key, unique=True, partialFilterExpression={self.unique_key: {'$gt': None}})

    def write(self, documents: list[dict[str, Any]]) -> int:
        """Store *documents*; return how many of them were given up.

        With a unique key every document is stored by an upsert, so writing
        the batch again is harmless (two crawlers racing for a key both get
        there). A batch is written unordered: a document MongoDB refuses is
        given up, with a line in the log, and the others are in. Writing them
        again would duplicate the ones without a key.
        """
        try:
            if self.unique_key:
                self._collection.bulk_write(self._operations_of(documents), ordered=False)
            else:
                self._collection.insert_many(documents, ordered=False)
        except self._pymongo.errors.BulkWriteError as exc:
            refused = self._refused(exc)
            if refused is None:
                # nothing says which documents were not taken: none can be counted on
                raise
            self.logger.error("MongoDB refused {lost} item(s): {why}",
                              **{'lost': len(refused), 'why': refused[0].get('errmsg', '')})
            return len(refused)
        return 0

    def refuses(self, exc: Exception) -> bool:
        """Whether MongoDB will never take a batch as it is: one document is
        more than it holds, a right is missing, the collection cannot be
        written to. Not so for a connection that dropped, or a write it never
        did: those are a matter of trying again."""
        errors = self._pymongo.errors
        if isinstance(exc, (errors.InvalidDocument, errors.DocumentTooLarge)):
            return True
        if isinstance(exc, errors.OperationFailure):
            if isinstance(exc, (errors.BulkWriteError, errors.WTimeoutError)):
                # the batch went in, only its acknowledgement is in doubt
                return False
            return not any(exc.has_error_label(label) for label in ('RetryableWriteError', 'NoWritesPerformed'))
        return False

    def close(self) -> None:
        self._client.close()

    def _refused(self, exc: Any) -> list[Any] | None:
        """The documents MongoDB refused in a failed batch; ``None`` when the
        failure names none."""
        details = exc.details if isinstance(exc.details, dict) else None
        return (details.get('writeErrors') or None) if details else None

    def _operations_of(self, documents: list[dict[str, Any]]) -> list[Any]:
        key = self.unique_key or ''
        operations = []
        for document in documents:
            if key in document and document[key] is not None:
                operations.append(self._pymongo.ReplaceOne({key: document[key]}, document, upsert=True))
            else:
                # nothing to tell it by: it goes in as a document of its own
                operations.append(self._pymongo.InsertOne(document))
        return operations


class MongoPipeline(BufferedPipeline):
    """Store every item as a document in a MongoDB collection.

    Register it in ``ITEM_PIPELINES`` and give it a database::

        ITEM_PIPELINES = {'aiofox.libs.pipelines.MongoPipeline': 300}
        MONGO_URI = 'mongodb://127.0.0.1:27017'
        MONGO_DATABASE = 'aiofox'

    The document is the item, see :func:`aiofox.libs.pipelines.buffer.document_of`.
    Settings: ``MONGO_URI`` and ``MONGO_DATABASE`` (both wanted, without them
    the pipeline stays out), ``MONGO_COLLECTION`` (``%(spider)s`` by default),
    ``MONGO_UNIQUE_KEY`` (the item field a document is known by: an item is
    stored once per value of it), ``MONGO_BATCH_SIZE`` and
    ``MONGO_FLUSH_INTERVAL``. The driver, pymongo, comes with the extra
    ``aiofox[mongodb]``.
    """

    name = 'mongo'

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        settings = crawler.settings
        uri = settings.get('MONGO_URI')
        if not uri:
            raise NotConfigured('MONGO_URI is not set')
        database = settings.get('MONGO_DATABASE')
        if not database:
            raise NotConfigured('MONGO_DATABASE is not set')
        store = MongoStore(
            uri, database,
            settings['MONGO_COLLECTION'] % {'spider': crawler.spider.name},
            unique_key=settings.get('MONGO_UNIQUE_KEY') or None)
        return cls(store, stats=crawler.stats,
                   batch_size=settings.getint('MONGO_BATCH_SIZE'),
                   flush_interval=settings.getfloat('MONGO_FLUSH_INTERVAL'))
