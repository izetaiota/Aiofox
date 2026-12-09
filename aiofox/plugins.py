"""Plugins: packages outside aiofox that bring their own middlewares, pipelines,
extensions and settings, and that a project turns on by naming them in
``PLUGINS``.

See ``doc/plugins.md``.
"""
from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any, NamedTuple, cast

from aiofox.inject import DependencyInjection
from aiofox.settings import SETTINGS_PRIORITIES, BaseSettings, Settings, get_settings_priority

# the entry point group a plugin package declares, to be listed by ``aiofox plugins``:
#
#     [project.entry-points."aiofox.plugins"]
#     demo = "aiofox_demo:Plugin"
#
GROUP = 'aiofox.plugins'
# the priority of what a plugin stores, whatever it asks for
ADDON = SETTINGS_PRIORITIES['addon']


def apply_plugins(settings: BaseSettings) -> list[Any]:
    """Give *settings* to every plugin named in ``PLUGINS``, in that order, and
    return the plugin classes.

    A plugin is a class with a class method ``add_or_modify_settings(settings)``.
    Whatever it stores is kept at the ``addon`` priority: a setting that the
    project, the spider or the command line gave keeps winning over it.
    """
    plugins = []
    for path in settings.getdict('PLUGINS') or {}:
        plugin = plugin_of(path)
        with kept_below(settings, ADDON):
            plugin.add_or_modify_settings(settings)
        plugins.append(plugin)
    return plugins


def plugin_of(path: str) -> Any:
    """The class *path* names, once it is seen to be a plugin."""
    plugin = DependencyInjection.load_object(path)
    if not callable(getattr(plugin, 'add_or_modify_settings', None)):
        raise TypeError(f'{path} is not a plugin: a plugin is a class with add_or_modify_settings(settings)')
    return plugin


def kept_below(settings: BaseSettings, ceiling: int) -> _KeptBelow:
    """What to enter around code that may only store up to *ceiling*:
    ``with kept_below(settings, 15): ...``."""
    return _KeptBelow(settings, ceiling)


class _KeptBelow:
    """While it is entered, nothing is stored through the settings object, nor
    through the settings objects it holds, with a priority above the ceiling.

    The methods that store are replaced on the objects themselves, so every way
    of storing goes through them; they are put back when it is left."""

    def __init__(self, settings: BaseSettings, ceiling: int) -> None:
        self.settings = settings
        self.ceiling = ceiling
        self.held: list[BaseSettings] = []

    def __enter__(self) -> None:
        self._hold(self.settings)

    def __exit__(self, *exc: object) -> None:
        # the class methods show again once the instance attributes are gone
        for target in reversed(self.held):
            delattr(target, 'set')
            delattr(target, 'delete')
            delattr(target, '_held_by')
        self.held.clear()

    def _hold(self, target: BaseSettings) -> None:
        ceiling = self.ceiling
        set_ = target.set
        delete_ = target.delete

        def set(name: str, value: Any, priority: str | int = 'project') -> None:
            set_(name, self._held(value), min(get_settings_priority(priority), ceiling))
            stored = target[name]
            if isinstance(stored, BaseSettings) and getattr(stored, '_held_by', None) is not self:
                # a settings object stored in its place is held from now on as well
                self._hold(stored)

        def delete(name: str, priority: str | int = 'project') -> None:
            delete_(name, min(get_settings_priority(priority), ceiling))

        setattr(target, 'set', set)
        setattr(target, 'delete', delete)
        setattr(target, '_held_by', self)
        self.held.append(target)
        for attribute in target.attributes.values():
            if isinstance(attribute.value, BaseSettings) and getattr(attribute.value, '_held_by', None) is not self:
                self._hold(attribute.value)

    def _held(self, value: Any) -> Any:
        """A settings object among the values, with nothing above the ceiling in it."""
        if not isinstance(value, BaseSettings) or (value.maxpriority() or 0) <= self.ceiling:
            return value
        held = BaseSettings()
        for name in value:
            held.set(name, value[name], min(cast(int, value.getpriority(name)), self.ceiling))
        return held


class PluginInfo(NamedTuple):
    """A plugin that declared itself in the entry point group."""
    name: str  # what its package calls it
    path: str  # where its plugin class is
    package: str  # the distribution it comes from
    version: str  # of that distribution


def installed_plugins() -> list[PluginInfo]:
    """The plugins installed, in the order of their names: those whose package
    declares an entry point in the group ``aiofox.plugins``."""
    found = []
    for entry_point in entry_points(group=GROUP):
        distribution = entry_point.dist
        found.append(PluginInfo(entry_point.name, str(entry_point.value).replace(':', '.'),
                                distribution.name if distribution is not None else '',
                                distribution.version if distribution is not None else ''))
    return sorted(found, key=lambda plugin: plugin.name)


class Additions(NamedTuple):
    """What a plugin adds to a crawl that names it in ``PLUGINS``."""
    downloader_middlewares: list[tuple[str, Any]]
    item_pipelines: list[tuple[str, Any]]
    extensions: list[tuple[str, Any]]
    settings: dict[str, Any]


def additions_of(path: str) -> Additions:
    """What the plugin at *path* adds, found by letting it act on settings of
    its own. A component is ``(class path, order)``; an order of ``None``
    means that the plugin switches it off."""
    before, after = Settings(), Settings()
    with kept_below(after, ADDON):
        plugin_of(path).add_or_modify_settings(after)

    def registered(name: str, base: str) -> list[tuple[str, Any]]:
        old, new = before.getwithbase(base), after.getwithbase(name)
        return [(key, new[key]) for key in new if key not in old or old[key] != new[key]]

    settings = {name: after[name] for name in after
                if after[name] != before[name] and not isinstance(after[name], BaseSettings)}
    return Additions(registered('DOWNLOADER_MIDDLEWARES', 'DOWNLOADER_MIDDLEWARES_BASE'),
                     registered('ITEM_PIPELINES', 'ITEM_PIPELINES_BASE'),
                     registered('EXTENSIONS', 'EXTENSIONS_BASE'),
                     settings)


def describe(additions: Additions) -> list[str]:
    """What a plugin adds, a line each: what ``aiofox plugins`` prints."""
    lines: list[str] = []
    for title, components in (('downloader middlewares', additions.downloader_middlewares),
                              ('item pipelines', additions.item_pipelines),
                              ('extensions', additions.extensions)):
        lines.extend(f'{title}  {path} (off)' if order is None else f'{title}  {path} ({order})'
                     for path, order in components)
    if additions.settings:
        lines.append('settings  ' + ', '.join(f'{name} = {value!r}' for name, value in additions.settings.items()))
    return lines
