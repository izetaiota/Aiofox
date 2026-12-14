from __future__ import annotations

from typing import Any

from aiofox.http.request import Request


class JsonRequest(Request):
    valid_form_methods = ['POST']

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        jsondata = kwargs.pop('jsondata', None)
        if jsondata is not None and kwargs.get('method') is None:
            kwargs['method'] = 'POST'

        super().__init__(*args, **kwargs)

        if jsondata is not None:
            if self.method == 'POST':
                self.headers.setdefault(
                    b'Content-Type', [b'application/json'])
                self._set_json(jsondata)
