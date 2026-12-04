from __future__ import annotations

import asyncio
import os

from importlib import import_module
from importlib.util import module_from_spec
from pkgutil import iter_modules
from typing import TYPE_CHECKING, Any

from aiofox.settings import Settings
from aiofox.utils.tools import singleton, get_project_settings

if TYPE_CHECKING:
    from types import ModuleType
    from aiofox.crawler import Crawler


@singleton
class CSlot:

    def __init__(self) -> None:
        self._object_slot_cls: dict[str, Any] = {}

    def get(self, sets: str, default: Any = None) -> object:
        return self._object_slot_cls.get(sets, default)

    def set(self, sets: str, obj: object) -> None:
        self._object_slot_cls.__setitem__(sets, obj)

    def empty(self) -> bool:
        return not bool(len(self._object_slot_cls))


class Slot:

    def __init__(self, settings: Settings | None, crawler: Crawler | None) -> None:
        self._objects_slot: dict[str, Any] = {
            'settings': settings,
            'crawler': crawler
        }
        self._modules_slot: list[ModuleType] = []
        self._close: bool | None = None
        self.live_beat: asyncio.Task[None] | None = None

    @property
    def is_live(self) -> bool:
        return bool(self._close)

    def get(self, sets: str, default: Any = None) -> object:
        return self._objects_slot.get(sets, default)

    def set(self, sets: str, obj: object) -> None:
        self._objects_slot.__setitem__(sets, obj)

    def clear(self) -> None:
        del self._objects_slot
        self._modules_slot = []
        self._close = True

    def close(self) -> None:
        if self.live_beat:
            self.live_beat.cancel()


class DependencyInjection:
    # set by the DependencyInjectionCls subclass; the base class only touches
    # it through load_object_slot(cls=True), which subclass instances always
    # provide
    c_slot: Any

    def __init__(self, settings: Settings | None = None, crawler: Crawler | None = None) -> None:
        if not settings:
            settings = Settings()
        self.settings = settings
        self.crawler = crawler
        self.slot = Slot(settings, crawler)

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler | None) -> DependencyInjection:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> DependencyInjection:
        return cls.from_settings(crawler.settings, crawler)

    def load(self, key: str) -> Any:
        return self.slot.get(key)

    @staticmethod
    def load_all_spider(dirname: str) -> dict[str, Any]:
        _class_objects: dict[str, Any] = {}
        # an absolute path: Python keeps one file finder per path string, and a
        # relative one went on pointing at the directory of an earlier call
        dirname = os.path.abspath(dirname)

        def load_all_spider_inner(dirname: str) -> None:
            importer: Any
            for importer, package_name, ispkg in iter_modules([dirname]):
                if ispkg:
                    load_all_spider_inner(dirname + '/' + package_name)
                else:
                    spec = importer.find_spec(package_name)
                    if spec is None or spec.loader is None:
                        continue
                    module = module_from_spec(spec)
                    spec.loader.exec_module(module)
                    for cls_name in module.__dir__():
                        if cls_name == "__spiders__":
                            class_object = getattr(module, cls_name)
                            for co in class_object:
                                _class_objects[co.name] = co
                        if not cls_name.startswith('__'):
                            class_object = getattr(module, cls_name)
                            if hasattr(class_object, "name") and getattr(class_object, "name"):
                                _class_objects[class_object.name] = class_object


        load_all_spider_inner(dirname)
        return _class_objects

    @staticmethod
    def load_object(path: str) -> Any:
        try:
            dot = path.rindex('.')
        except ValueError:
            raise ValueError("Error loading object '%s': not a full path" % path)

        module, name = path[:dot], path[dot + 1:]
        mod = import_module(module)

        try:
            obj = getattr(mod, name)
        except AttributeError:
            raise NameError("Module '%s' doesn't define any object named '%s'" % (module, name))
        else:
            return obj

    def load_object_slot(self, key: str, path: str, cls: bool | None = None) -> Any:
        obj = self.load_object(path)
        if cls is None:
            obj = self.create_instance(obj, self.settings, self.crawler)
            self.slot.set(key, obj)
        else:
            self.c_slot.set(key, obj)
        return obj

    def walk_modules(self, path: str) -> list[ModuleType]:
        mods: list[ModuleType] = []
        if hasattr(self, "slot"):
            mods = self.slot._modules_slot
        mod = import_module(path)
        mods.append(mod)
        if hasattr(mod, '__path__'):
            for _, subpath, ispkg in iter_modules(mod.__path__):
                fullpath = path + '.' + subpath
                if ispkg:
                    mods += self.walk_modules(fullpath)
                else:
                    submod = import_module(fullpath)
                    mods.append(submod)
        return mods

    def create_instance(self, objcls: Any, settings: Settings | None,
                        crawler: Crawler | None, *args: Any, **kwargs: Any) -> Any:
        if settings is None:
            if crawler is None:
                raise ValueError("Specify at least one of settings and crawler.")
            settings = crawler.settings
        if not (type(objcls) == "function"):
            objcls = call_grace_instance(objcls, only_instance=True)
        if crawler and hasattr(objcls, 'from_crawler'):
            return objcls.from_crawler(crawler, *args, **kwargs)
        elif hasattr(objcls, 'from_settings'):
            return objcls.from_settings(settings, *args, **kwargs)
        else:
            return objcls(*args, **kwargs)

    async def inject_runner(self) -> None:
        if any([not self.settings.get('DI_CONFIG'), not self.settings.get('DI_CONFIG_CLS')]):
            raise KeyError('Settings DI_CONFIG/DI_CONFIG_CLS not be None')
        for key, value in self.settings['DI_CONFIG'].items():
            if key == 'scheduler' and self.settings.get('SCHEDULER'):
                # follow SCHEDULER as this crawler ended up with it (custom_settings,
                # -s, code), not the value the settings were first loaded with
                value = self.settings['SCHEDULER']
            self.load_object_slot(key, value)
        # self.slot.live_beat = asyncio.create_task(self.live_beat())

    async def live_beat(self) -> None:
        while 1:
            if not self.slot.is_live:
                await asyncio.sleep(20)
                break
            asyncio.create_task(self.inject_runner())


class DependencyInjectionCls(DependencyInjection):

    def __init__(self) -> None:
        self.c_slot = CSlot()
        self.settings = get_project_settings()

    def inject(self) -> CSlot:
        if self.c_slot.empty():
            for key, value in self.settings['DI_CONFIG_CLS'].items():
                self.load_object_slot(key, value, cls=True)
        return self.c_slot


_create_dependency = DependencyInjectionCls()
load_object = _create_dependency.load_object
walk_modules = _create_dependency.walk_modules
settings_ins = _create_dependency.settings


class object_ref(type):
    def __init__(msc: Any, *args: Any, **kwargs: Any) -> None:
        msc.di = _create_dependency.inject()
        msc.logger = msc.di.get("log").logger
        super().__init__(*args, **kwargs)


def call_grace_instance(obj: Any, *args: Any, only_instance: bool | None = None, **kwargs: Any) -> Any:

    if isinstance(obj, str):
        obj = load_object(settings_ins['DI_CREATE_CLS'].get(obj))

    class Inner(obj, metaclass=object_ref):
        pass
    if only_instance is None:
        return Inner(*args, **kwargs)
    else:
        return Inner
