"""Download the images an item lists (setting ``IMAGES_STORE``).

:class:`ImagesPipeline` is a :class:`~aiofox.libs.pipelines.files.FilesPipeline`
that only keeps what is an image. With Pillow installed (extra ``images``) it
also writes thumbnails (``IMAGES_THUMBS``) and filters images smaller than
``IMAGES_MIN_WIDTH`` / ``IMAGES_MIN_HEIGHT``.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiofox.libs.pipelines.files import FileException, FilesPipeline
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response

try:
    from PIL import Image
except ImportError:  # the extra is not installed: the magic numbers are all it can check
    Image = None  # type: ignore[assignment]

# every recognized image format starts with one of these
_IMAGE_MAGICS = (
    b'\xff\xd8\xff',                      # JPEG
    b'\x89PNG\r\n\x1a\n',                 # PNG
    b'GIF87a', b'GIF89a',                 # GIF
    b'BM',                                # BMP
)
# ... except WebP: a RIFF container whose third word names the format
_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp'}
_THUMBNAIL_QUALITY = 90


def _is_image(content: bytes) -> bool:
    if content.startswith(_IMAGE_MAGICS):
        return True
    return len(content) >= 12 and content.startswith(b'RIFF') and content[8:12] == b'WEBP'


class ImageException(FileException):
    """The download is not an image, or too small to keep."""


class ImagesPipeline(FilesPipeline):
    """Store the images an item lists, one file per content.

    Settings: ``IMAGES_STORE`` (required), ``IMAGES_URLS_FIELD``,
    ``IMAGES_RESULT_FIELD``, ``IMAGES_THUMBS``, ``IMAGES_MIN_WIDTH``,
    ``IMAGES_MIN_HEIGHT`` and ``CONCURRENT_MEDIA_REQUESTS``. The record of a
    stored image gets a ``thumbnails`` mapping (``{name: path}``) when
    ``IMAGES_THUMBS`` is set and Pillow is installed.
    """

    media_name = 'image'
    store_setting = 'IMAGES_STORE'
    urls_setting = 'IMAGES_URLS_FIELD'
    result_setting = 'IMAGES_RESULT_FIELD'
    DEFAULT_URLS_FIELD = 'image_urls'
    DEFAULT_RESULT_FIELD = 'images'

    def __init__(self, store: str | Path, crawler: Crawler | None = None, download_func: Any = None) -> None:
        super().__init__(store, crawler, download_func)
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.thumbs = self.settings.getdict('IMAGES_THUMBS')
        self.min_width = self.settings.getint('IMAGES_MIN_WIDTH', 0)
        self.min_height = self.settings.getint('IMAGES_MIN_HEIGHT', 0)

    def media_content(self, request: Request, response: Response, item: Any = None) -> bytes:
        content = response.body
        if not _is_image(content):
            raise ImageException('not an image')
        if Image is None or not (self.min_width or self.min_height):
            return content
        bomb_error = getattr(Image, 'DecompressionBombError', OSError)
        try:
            with Image.open(io.BytesIO(content)) as image:
                width, height = image.size
        except (OSError, bomb_error) as exc:  # Pillow cannot make anything of it
            raise ImageException(f'cannot be read as an image: {exc}') from exc
        if width < self.min_width or height < self.min_height:
            raise ImageException(
                f'too small: {width}x{height}, at least {self.min_width}x{self.min_height} expected')
        return content

    def file_path(self, request: Request, response: Response, item: Any = None) -> str:
        stem, extension = os.path.splitext(super().file_path(request, response=response, item=item))
        # an image whose type and URL both say nothing is stored as JPEG
        return f'{stem}{extension if extension in _IMAGE_EXTENSIONS else ".jpg"}'

    def media_downloaded(self, result: dict[str, Any], request: Request, response: Response,
                         item: Any = None) -> dict[str, Any]:
        if self.thumbs and Image is not None:
            result['thumbnails'] = self.thumbnails(response.body, result['checksum'])
        return result

    def thumbnails(self, content: bytes, checksum: str) -> dict[str, str]:
        """Write the thumbnail of the image for every ``IMAGES_THUMBS`` size: ``{name: path}``."""
        written = {}
        with Image.open(io.BytesIO(content)) as image:
            for name, size in self.thumbs.items():
                thumb = self._thumbnail(image, size)
                data = io.BytesIO()
                thumb.save(data, 'JPEG', quality=_THUMBNAIL_QUALITY)
                path = f'thumbs/{name}/{checksum[:2]}/{checksum[2:4]}/{checksum}.jpg'
                self._write(path, data.getvalue())
                written[name] = path
        return written

    @staticmethod
    def _thumbnail(image: Any, size: tuple[int, int]) -> Any:
        """The image shrunk into *size* (never enlarged), as RGB for the JPEG file."""
        source = image
        if image.mode == 'P' and 'transparency' in image.info:
            source = image.convert('RGBA')  # keep the transparent pixels for the flattening below
        # a plain copy of the frame: the thumbnail of an animated image is its first frame
        thumb = source.convert(source.mode)
        thumb.thumbnail(size, Image.Resampling.LANCZOS)
        if thumb.mode == 'RGB':
            return thumb
        flattened = Image.new('RGB', thumb.size, (255, 255, 255))
        flattened.paste(thumb, mask=thumb.getchannel('A') if 'A' in thumb.getbands() else None)
        return flattened
