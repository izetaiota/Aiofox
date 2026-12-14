from __future__ import annotations

import os
import sys
import socket
import unicodedata
import warnings
import aiofox

from loguru import logger
from typing import TYPE_CHECKING, Any
from collections.abc import Callable

from aiofox.exceptions import AiofoxDeprecationWarning
# from aiofox.settings import Settings
from aiofox.utils.tools import get_project_settings

if TYPE_CHECKING:
    from aiofox.settings import Settings


DEFAULT_LOG_LEVELS = [
    dict(name="TRACE",    icon="🔍", color="<cyan><bold>"),
    dict(name="DEBUG",    icon="🐞", color="<blue><bold>"),
    dict(name="INFO",     icon="💡", color="<bold>"),
    dict(name="SUCCESS",  icon="✅", color="<green><bold>"),
    dict(name="WARNING",  icon="⚠️", color="<yellow><bold>"),
    dict(name="ERROR",    icon="❌", color="<red><bold>"),
    dict(name="CRITICAL", icon="🔥", color="<RED><bold>"),
]


def _get_bool_setting(settings: Settings, key: str, default: bool) -> bool:
    if hasattr(settings, "getbool"):
        return settings.getbool(key, default)
    return bool(settings.get(key, default))


def _supports_unicode_icons(stream: Any = None) -> bool:
    stream = sys.stdout if stream is None else stream
    encoding = getattr(stream, "encoding", None) or ""
    if not encoding:
        return False
    try:
        "".join(level["icon"] for level in DEFAULT_LOG_LEVELS).encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def _normalize_level_icon(icon: str) -> str:
    """Pad narrow-base VS16 emoji (e.g. '⚠️') on Windows so terminals that
    advance 1 cell for a 2-cell glyph don't crowd or overlap the next token."""
    if (
        sys.platform == "win32"
        and len(icon) >= 2
        and icon.endswith("\ufe0f")
        and unicodedata.east_asian_width(icon[0]) != "W"
    ):
        return icon + " "
    return icon


def _strip_level_icon(formatter: str) -> str:
    return formatter.replace("{level.icon} ", "").replace("{level.icon}", "")


def _log_file_path(settings: Settings) -> str | None:
    """Path of the log file, or ``None`` when logs are not written to a file.

    ``LOG_FILE`` is a flag. For convenience a path assigned to it is used as
    the file name instead of ``LOG_FILENAME``.
    """
    value = settings.get("LOG_FILE", False)
    if isinstance(value, (str, os.PathLike)):
        value = os.fspath(value).strip()
        if value.lower() in ("false", "0", "no", "off", ""):
            return None
        if value.lower() not in ("true", "1", "yes", "on"):
            return value
    elif not value:
        return None
    return settings.get("LOG_FILENAME", f"{settings.get('BOT_NAME', 'aiofox')}.log")


def _local_host() -> str:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return '127.0.0.1'


def set_log_config(formatter: str, settings: Settings) -> dict[str, Any]:
    use_console_icon = _get_bool_setting(settings, "LOG_ICON", True) and _supports_unicode_icons(sys.stdout)
    console_formatter = formatter if use_console_icon else _strip_level_icon(formatter)

    _log_config: dict[str, Any] = {
        "default": {
            "handlers": [
                {
                    "sink": sys.stdout,
                    "format": console_formatter,
                    "level": settings.get('LOG_LEVEL', "TRACE")
                }
            ],
            "extra": {
                "host": _local_host(),
                'log_name': settings.get("BOT_NAME", 'default'),
                'type': 'None'
            },
            "levels": [
                {**level, "icon": _normalize_level_icon(level["icon"])}
                for level in DEFAULT_LOG_LEVELS
            ]
        }
    }
    log_file = _log_file_path(settings)
    if log_file:
        use_file_icon = _get_bool_setting(settings, "LOG_FILE_ICON", False)
        file_formatter = formatter if use_file_icon else _strip_level_icon(formatter)
        _log_config['default']['handlers'].append({
            "sink": log_file,
            "format": file_formatter,
            "level": settings.get('LOG_LEVEL', "DEBUG"),
            "rotation": settings.get("LOG_ROTATION", '1 week'),
            "retention": settings.get("LOG_RETENTION", '30 days'),
            'encoding': settings.get("LOG_ENCODING", "utf-8")
        })
    return _log_config


class LogFormatter:
    simple_formatter = '<green>{time:YYYY-MM-DD HH:mm:ss}</green> ' \
                       '[<cyan>{name}</cyan>] ' \
                       '<level>{level.icon} {level: <8}</level>: ' \
                       '<level>{message}</level>'

    default_formatter = '<green>{time:YYYY-MM-DD HH:mm:ss,SSS}</green> | ' \
                        '[<cyan>{extra[log_name]}</cyan>] <cyan>{module}</cyan>:<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | ' \
                        '<red>{extra[host]}</red> | ' \
                        '<level>{level.icon} {level: <8}</level> | ' \
                        '<level>{level.no}</level> | ' \
                        '<level>{extra[type]}</level> | ' \
                        '<level>{message}</level>'

    kafka_formatter = '{time:YYYY-MM-DD HH:mm:ss,SSS}| ' \
                      '[{extra[log_name]}] {module}:{name}:{function}:{line} | ' \
                      '{extra[host]} | ' \
                      '{process} | ' \
                      '{thread} | ' \
                      '{level: <8} | ' \
                      '{level.no} | ' \
                      '{extra[type]}| ' \
                      '{message}'

    @classmethod
    def setter_log_handler(cls, log: Any, callback: Callable[[Any], Any] | None = None) -> None:
        assert callable(callback), 'callback must be a callable object'
        log.add(callback, format=cls.kafka_formatter)

    @classmethod
    def get_logger(cls, log: Any, name: str | None = None, settings: Settings | None = None) -> Any:
        settings = get_project_settings() if settings is None else settings
        log_config = set_log_config(cls.simple_formatter, settings)
        config = log_config.pop('default', {})
        if name:
            config['extra']['log_name'] = name
        log.configure(**config)
        return log

    @staticmethod
    def format(spider: Any, meta: dict[str, Any]) -> Any:
        if hasattr(spider, 'logging_keys'):
            logging_txt = []
            for key in spider.logging_keys:
                if meta.get(key, None) is not None:
                    logging_txt.append(u'{0}:{1} '.format(key, meta[key]))
            logging_txt.append('successfully')
            return ' '.join(logging_txt)


def apply_log_settings(settings: Settings) -> None:
    """Configure the global logger from the final ``LOG_*`` settings.

    The logger is first configured when this module is imported, from the
    project settings alone; the command line options (``--loglevel``,
    ``--logfile``, ``--nolog``, ``-s LOG_LEVEL=...``) are only known once the
    command line was parsed. ``CrawlerProcess`` and ``aiofox shell`` call this
    before they start working.
    """
    if not settings.getbool('LOG_ENABLED', True):
        logger.remove()
    else:
        LogFormatter.get_logger(logger, settings=settings)


def logformatter_adapter(logkws: dict[str, Any]) -> tuple[str, Any, Any]:
    if not {'level', 'msg', 'args'} <= set(logkws):
        warnings.warn('Missing keys in LogFormatter method',
                      AiofoxDeprecationWarning)

    if 'format' in logkws:
        warnings.warn('`format` key in LogFormatter methods has been '
                      'deprecated, use `msg` instead',
                      AiofoxDeprecationWarning)

    level = logkws.get('level', 'INFO')
    message = logkws.get('format', logkws.get('msg'))
    args = logkws if not logkws.get('args') else logkws['args']

    return level, message, args


def std_log_aiofox_info(settings: Settings) -> None:
    icon = r"""
            _        __
      __ _ (_) ___  / _| _____  __
     / _` || |/ _ \| |_ / _ \ \/ /
    | (_| || | (_) |  _| (_) >  <
     \__,_||_|\___/|_|  \___/_/\_\
    """
    logger.info("{item}", **{'item': icon})
    logger.info("aiofox {version} started (bot: {bot})",
                **{'version': aiofox.__version__, 'bot': settings['BOT_NAME']})


lof = LogFormatter

logger = lof.get_logger(logger)
