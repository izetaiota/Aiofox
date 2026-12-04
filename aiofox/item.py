"""Declarative item model.

An :class:`Item` is a ``dict`` that only accepts the fields declared on its
class, so pipelines, exporters and type checkers can rely on its shape.
Plain ``dict`` items keep working everywhere an item is expected.

Fields are read and written with the item syntax (``item['url']``): the class
attribute of the same name stays the :class:`Field` declaration.
"""
from __future__ import annotations

import copy
from typing import Any

from aiofox.exceptions import ItemValidationError


class Field:
    """Declaration of one item field.

    ``py_type`` is the type every non-``None`` value must have, ``default``
    the value a new item starts with (a callable such as ``list`` is called
    for every item, any other value is deep-copied), ``required`` whether
    :meth:`Item.validate` rejects the item while the value is ``None``.
    """

    __slots__ = ('py_type', 'default', 'required')

    def __init__(self, py_type: type | None = None, default: Any = None,
                 required: bool = False) -> None:
        self.py_type = py_type
        self.default = default
        self.required = required

    def __repr__(self) -> str:
        return (f'{self.__class__.__name__}(py_type={self.py_type!r}, '
                f'default={self.default!r}, required={self.required!r})')


class Item(dict[str, Any]):
    """Base class for declarative items.

    Declare fields as class attributes::

        class QuoteItem(Item):
            url = Field(py_type=str, required=True)
            text = Field(py_type=str)
            tags = Field(py_type=list, default=list)

    Assigning an undeclared field raises ``KeyError``, assigning a value of
    the wrong type raises ``TypeError``.
    """

    fields: dict[str, Field] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        fields: dict[str, Field] = {}
        for klass in reversed(cls.__mro__):
            for name, value in vars(klass).items():
                if isinstance(value, Field):
                    fields[name] = value
        cls.fields = fields

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__()
        for name, field in self.fields.items():
            if field.default is not None:
                # every item gets its own default value, never a shared mutable one
                dict.__setitem__(self, name, self._default(field))
        if args or kwargs:
            self.update(*args, **kwargs)

    @staticmethod
    def _default(field: Field) -> Any:
        if callable(field.default):
            return field.default()
        return copy.deepcopy(field.default)

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> Item:
        return cls(values)

    def _field(self, key: str) -> Field:
        field = self.fields.get(key)
        if field is None:
            raise KeyError(
                f'{type(self).__name__} has no field {key!r} '
                f'(declared fields: {sorted(self.fields)})')
        return field

    def __setitem__(self, key: str, value: Any) -> None:
        field = self._field(key)
        if value is not None and field.py_type is not None \
                and not isinstance(value, field.py_type):
            raise TypeError(
                f'{type(self).__name__} field {key!r} expects '
                f'{field.py_type.__name__}, got {type(value).__name__}')
        dict.__setitem__(self, key, value)

    def update(self, *args: Any, **kwargs: Any) -> None:
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def setdefault(self, key: str, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]

    def validate(self) -> None:
        """Raise :class:`~aiofox.exceptions.ItemValidationError` when a required
        field is missing, a value has the wrong type or an undeclared field is
        present.
        """
        errors = []
        for name, field in self.fields.items():
            value = self.get(name)
            if value is None:
                if field.required:
                    errors.append(f'{name}: required')
            elif field.py_type is not None and not isinstance(value, field.py_type):
                errors.append(
                    f'{name}: expects {field.py_type.__name__}, got {type(value).__name__}')
        for key in self:
            if key not in self.fields:
                errors.append(f'{key}: not a declared field')
        if errors:
            raise ItemValidationError(
                f'{type(self).__name__} is invalid: ' + '; '.join(errors))
