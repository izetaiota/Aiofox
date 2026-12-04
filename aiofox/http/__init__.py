from __future__ import annotations

from aiofox.http.request import Request
from aiofox.http.request.form import FormRequest
from aiofox.http.request.json import JsonRequest

from aiofox.http.response import Response
from aiofox.http.response.text import TextResponse


__all__ = [
    "Request",
    "FormRequest",
    "JsonRequest",
    "Response",
    "TextResponse",
]
