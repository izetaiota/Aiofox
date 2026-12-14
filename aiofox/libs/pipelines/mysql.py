"""Store every item as a row in a MySQL table (settings ``MYSQL_*``).

See ``doc/databases.md``.
"""
from __future__ import annotations

import hashlib
import json
import re

from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.libs.pipelines.buffer import BufferedPipeline

if TYPE_CHECKING:
    from aiofox.crawler import Crawler

INSTALL_HINT = "PyMySQL is not installed. Install it with 'pip install aiofox[mysql]'"
# seconds to wait for the server, for the connection and for what is sent to it
TIMEOUT = 5
# a table is named the way a spider is: letters, digits and underscores; short enough for
# the name of its unique index to fit too
_TABLE_NAME = re.compile(r'[A-Za-z0-9_]{1,59}')
_CHARSET = re.compile(r'[A-Za-z0-9_]{1,32}')
# what PyMySQL says when the server closed the connection: the batch is tried
# again on a new one, see MySQLStore.write
_GONE = frozenset({2006, 2013, 2055})

# the item is the JSON document; the key it is known by is kept readable next to
# a hash of it, which is what the unique index is on (any length of key fits)
CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS `{table}` (
    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `data` JSON NOT NULL,
    `uniq` VARCHAR(255) NULL,
    `uniq_hash` CHAR(64) CHARACTER SET ascii NULL,
    `created` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    `updated` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    UNIQUE KEY `{table}_uniq` (`uniq_hash`)
) ENGINE = InnoDB DEFAULT CHARSET = {charset}
"""


def pymysql() -> Any:
    """The PyMySQL package, imported here because it is an optional dependency.

    Missing, this raises ``ImportError`` with the way to get it, and not
    ``NotConfigured``: a pipeline that is registered must not be skipped
    quietly, the items would be lost.
    """
    try:
        import pymysql as module
    except ImportError as exc:
        raise ImportError(INSTALL_HINT) from exc
    return module


class MySQLStore:
    """A table of a MySQL database: ``open`` connects and creates the table
    when it is missing, ``write`` stores documents as rows, ``close`` lets go
    of the connection.

    Synchronous, for a worker thread, one statement at a time (the pipeline
    flushes under a lock of its own). Every batch is one transaction: it is
    stored whole or not at all, so writing it again is harmless.
    """

    def __init__(self, host: str, port: int, user: str | None, password: str | None, database: str,
                 table: str, charset: str = 'utf8mb4', unique_key: str | None = None,
                 connect_args: dict[str, Any] | None = None) -> None:
        if not _TABLE_NAME.fullmatch(table):
            raise ValueError(f'{table!r} cannot be the name of a MySQL table (letters, digits and underscores, '
                             '59 at the most): pick another with MYSQL_TABLE')
        if not _CHARSET.fullmatch(charset):
            raise ValueError(f'{charset!r} cannot be a MySQL charset: letters, digits and underscores only')
        self.table = table
        self.charset = charset
        self.unique_key = unique_key
        self._pymysql = pymysql()
        self._arguments: dict[str, Any] = {
            'host': host, 'port': port, 'user': user, 'password': password, 'database': database,
            'charset': charset, 'autocommit': False,
            'connect_timeout': TIMEOUT, 'read_timeout': TIMEOUT, 'write_timeout': TIMEOUT,
            **(connect_args or {}),
        }
        self._connection: Any = None

    def open(self) -> None:
        """Connect, and make sure the table is there as this store needs it."""
        self._connect()
        try:
            with self._connection.cursor() as cursor:
                cursor.execute(CREATE_TABLE.format(table=self.table, charset=self.charset))
            self._connection.commit()
        except self._pymysql.err.Error:
            self.close()
            raise

    def write(self, documents: list[dict[str, Any]]) -> int:
        """Store *documents*, each as the JSON of the row; return 0 (a batch is
        taken whole or not at all, no row is ever refused on its own).

        A connection the server closed in the meantime (it was idle for long,
        the server restarted, the connection dropped) is noticed here: a new
        one is made and the batch goes in again, once. Nothing of it can have
        been kept by the old one: a transaction dies with its connection.
        """
        try:
            self._insert(documents)
            return 0
        except Exception as exc:
            # the driver's errors, or a document JSON cannot say: nothing of the batch stays
            self._rollback()
            if not self._is_gone(exc):
                raise
        self.close()
        self._connect()
        try:
            self._insert(documents)
        except Exception:
            self._rollback()
            raise
        return 0

    def close(self) -> None:
        if self._connection is not None:
            connection, self._connection = self._connection, None
            try:
                connection.close()
            except self._pymysql.err.Error:
                pass

    def _connect(self) -> None:
        self._connection = self._pymysql.connect(**self._arguments)

    def _is_gone(self, exc: Exception) -> bool:
        """Whether the server closed the connection."""
        return isinstance(exc, self._pymysql.err.Error) and bool(exc.args) and exc.args[0] in _GONE

    def _insert(self, documents: list[dict[str, Any]]) -> None:
        """The batch, in one transaction."""
        connection = self._connection
        rows = [self._row_of(document) for document in documents]
        with connection.cursor() as cursor:
            if self.unique_key:
                cursor.executemany(
                    f'INSERT INTO `{self.table}` (`data`, `uniq`, `uniq_hash`) VALUES (%s, %s, %s) '
                    'ON DUPLICATE KEY UPDATE `data` = VALUES(`data`)', rows)
            else:
                cursor.executemany(f'INSERT INTO `{self.table}` (`data`) VALUES (%s)', rows)
        connection.commit()

    def _row_of(self, document: dict[str, Any]) -> tuple[str | None, ...]:
        """The values of the item's row: its JSON, then (with a unique key)
        the key as text and the hash of it."""
        data = json.dumps(document, ensure_ascii=False)
        if not self.unique_key:
            return (data,)
        return (data, *self._key_of(document))

    def _key_of(self, document: dict[str, Any]) -> tuple[str | None, str | None]:
        """The item's key as text, and the hash of it the unique index is on."""
        key = self.unique_key
        if key is None or key not in document or document[key] is None:
            return None, None
        value = document[key]
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
        return text[:255], hashlib.sha256(text.encode('utf-8')).hexdigest()

    def _rollback(self) -> None:
        if self._connection is None:
            return
        try:
            self._connection.rollback()
        except self._pymysql.err.Error:
            # the connection is gone: the server dropped the transaction with it
            pass


class MySQLPipeline(BufferedPipeline):
    """Store every item as a row of a MySQL table.

    Register it in ``ITEM_PIPELINES`` and give it a database::

        ITEM_PIPELINES = {'aiofox.libs.pipelines.MySQLPipeline': 300}
        MYSQL_DB = 'aiofox'

    The table (``MYSQL_TABLE``, the spider's name by default) is created when
    it is missing: an ``id``, the item as a JSON document in ``data``, the
    item's ``MYSQL_UNIQUE_KEY`` in ``uniq`` (readable) and ``uniq_hash``
    (unique index), and ``created`` / ``updated``. With a unique key a row
    replaces the one that has the same key; without one every item is a row.

    The document is the item, see
    :func:`aiofox.libs.pipelines.buffer.document_of`. Other settings:
    ``MYSQL_HOST``, ``MYSQL_PORT``, ``MYSQL_USER``, ``MYSQL_PASSWORD``,
    ``MYSQL_CHARSET``, ``MYSQL_CONNECT_ARGS`` (any other argument of
    ``pymysql.connect()``), ``MYSQL_BATCH_SIZE`` and ``MYSQL_FLUSH_INTERVAL``.
    Without ``MYSQL_DB`` the pipeline stays out. The driver, PyMySQL, comes
    with the extra ``aiofox[mysql]``.
    """

    name = 'mysql'

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        settings = crawler.settings
        database = settings.get('MYSQL_DB')
        if not database:
            raise NotConfigured('MYSQL_DB is not set')
        store = MySQLStore(
            settings.get('MYSQL_HOST'), settings.getint('MYSQL_PORT'),
            settings.get('MYSQL_USER'), settings.get('MYSQL_PASSWORD'), database,
            settings['MYSQL_TABLE'] % {'spider': crawler.spider.name},
            charset=settings.get('MYSQL_CHARSET'),
            unique_key=settings.get('MYSQL_UNIQUE_KEY') or None,
            connect_args=settings.getdict('MYSQL_CONNECT_ARGS'))
        return cls(store, stats=crawler.stats,
                   batch_size=settings.getint('MYSQL_BATCH_SIZE'),
                   flush_interval=settings.getfloat('MYSQL_FLUSH_INTERVAL'))
