"""Item exporters turning scraped items into JSON Lines or CSV bytes."""
from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Any

from aiofox.utils.tools import dumps_compact, to_bytes

if TYPE_CHECKING:
    from typing import BinaryIO


class BaseItemExporter:

    def __init__(self, **kwargs: Any) -> None:
        self._kwargs = kwargs
        self.encoding = kwargs.get('encoding', 'utf-8')
        # list (or ordered dict) of field names to export; None exports the item's own keys
        self.fields = kwargs.get('fields', None)
        self.export_empty_fields = kwargs.get('export_empty_fields', False)

    def start_exporting(self) -> None:
        pass

    def finish_exporting(self) -> None:
        pass

    def export_item(self, item: dict[str, Any]) -> None:
        raise NotImplementedError

    def _get_fields_to_export(self, item: dict[str, Any]) -> list[str]:
        if self.fields is None:
            return list(item.keys())
        names = list(self.fields.keys()) if isinstance(self.fields, dict) else list(self.fields)
        if self.export_empty_fields:
            return names
        return [name for name in names if name in item]


class JsonLinesItemExporter(BaseItemExporter):
    """Write one compact JSON object per line to a binary file (UTF-8, non-ASCII kept as is)."""

    def __init__(self, file: BinaryIO, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.file = file
        self.json_kwargs = {'ensure_ascii': kwargs.get('ensure_ascii', False)}
        if kwargs.get('indent') is not None:
            self.json_kwargs['indent'] = kwargs['indent']
        if kwargs.get('sort_keys'):
            self.json_kwargs['sort_keys'] = True

    def export_item(self, item: dict[str, Any]) -> None:
        itemdict = {name: item.get(name) for name in self._get_fields_to_export(item)}
        data = dumps_compact(itemdict, default=str, **self.json_kwargs) + '\n'
        self.file.write(to_bytes(data, self.encoding))


class CsvItemExporter(BaseItemExporter):
    """Write items as CSV rows; the header comes from the first item (or ``fields``)."""

    def __init__(self, file: BinaryIO, include_headers_line: bool = True, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.file = file
        self.include_headers_line = include_headers_line
        self.headers: list[str] | None = None
        self._stream = io.TextIOWrapper(file, encoding=self.encoding, newline='', write_through=True)
        self._writer = csv.writer(self._stream, lineterminator='\n')

    def export_item(self, item: dict[str, Any]) -> None:
        if self.headers is None:
            self.headers = self._get_fields_to_export(item)
            if self.include_headers_line and self._file_is_empty():
                self._writer.writerow(self.headers)
        self._writer.writerow([self._cell(item.get(name)) for name in self.headers])

    def finish_exporting(self) -> None:
        self._stream.flush()
        # hand the file back to whoever opened it; do not close it here
        self._stream.detach()

    def _file_is_empty(self) -> bool:
        try:
            return self.file.tell() == 0
        except (AttributeError, OSError):
            return True

    @staticmethod
    def _cell(value: Any) -> Any:
        if value is None:
            return ''
        if isinstance(value, (list, tuple, dict, set)):
            return dumps_compact(value, ensure_ascii=False, default=str)
        return value
