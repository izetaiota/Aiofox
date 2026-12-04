from __future__ import annotations

from typing import TYPE_CHECKING

from aiofox.middleware.manager import MiddlewareManager
from aiofox.utils.common import build_component_list

if TYPE_CHECKING:
    from aiofox.settings import Settings


class ExtensionManager(MiddlewareManager):

    component_name = 'extension'

    @classmethod
    def _get_mwlist_from_settings(cls, settings: Settings) -> list[str]:
        return build_component_list(settings.getwithbase('EXTENSIONS'))
