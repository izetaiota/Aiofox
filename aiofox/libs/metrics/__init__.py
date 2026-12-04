"""Runtime metrics: counters, gauges and histograms with labels.

There is one :class:`Metrics` for the whole process, ``registry``: every
crawler writes into it (``crawler.metrics`` is that registry by default) and
the series the framework keeps carry a ``spider`` label. Nothing here needs a
client library: the Prometheus text format is rendered in
``aiofox.libs.metrics.prometheus``.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

Labels = tuple[str, ...]
# reads the value of a gauge series when the metrics are collected
Reader = Callable[[], float]

# the latency of a download, in seconds
DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

_MetricT = TypeVar('_MetricT', bound='Metric')


class Metric:
    """A metric family: one series per combination of label values."""

    kind = 'untyped'

    def __init__(self, name: str, labelnames: Sequence[str] = (), help: str = '') -> None:
        self.name = name
        self.labelnames: Labels = tuple(labelnames)
        self.help = help
        self.values: dict[Labels, float] = {}

    def _key(self, labelvalues: Sequence[Any]) -> Labels:
        if len(labelvalues) != len(self.labelnames):
            raise ValueError(
                f'{self.name} takes {len(self.labelnames)} label values ({", ".join(self.labelnames)}), '
                f'got {len(labelvalues)}')
        return tuple(str(value) for value in labelvalues)

    def samples(self) -> Iterator[tuple[Labels, float]]:
        """Every series, its label values and its value, in the order of the labels."""
        yield from sorted(self.values.items())

    def __repr__(self) -> str:
        return f'<{type(self).__name__} {self.name}{{{",".join(self.labelnames)}}}>'


class Counter(Metric):
    """A value that only goes up."""

    kind = 'counter'

    def inc(self, *labelvalues: Any, amount: float = 1) -> None:
        key = self._key(labelvalues)
        self.values[key] = self.values.get(key, 0.0) + amount

    def value(self, *labelvalues: Any) -> float:
        return self.values.get(self._key(labelvalues), 0.0)


class Gauge(Metric):
    """A value that goes up and down: set as it changes, or read whenever the
    metrics are collected (:meth:`set_callback`)."""

    kind = 'gauge'

    def __init__(self, name: str, labelnames: Sequence[str] = (), help: str = '') -> None:
        super().__init__(name, labelnames, help)
        self.callbacks: dict[Labels, Reader] = {}

    def set(self, *labelvalues: Any, value: float) -> None:
        self.values[self._key(labelvalues)] = float(value)

    def inc(self, *labelvalues: Any, amount: float = 1) -> None:
        key = self._key(labelvalues)
        self.values[key] = self.values.get(key, 0.0) + amount

    def get(self, *labelvalues: Any) -> float:
        return self.values.get(self._key(labelvalues), 0.0)

    def set_callback(self, reader: Reader, *labelvalues: Any) -> None:
        """Read one series with ``reader()`` whenever the metrics are collected."""
        self.callbacks[self._key(labelvalues)] = reader

    def clear_callback(self, *labelvalues: Any) -> None:
        self.callbacks.pop(self._key(labelvalues), None)

    def samples(self) -> Iterator[tuple[Labels, float]]:
        yield from sorted(self.values.items())
        for labels in sorted(self.callbacks):
            yield labels, float(self.callbacks[labels]())


class Histogram(Metric):
    """How values are spread: the count of them up to each bound, their sum
    and their count."""

    kind = 'histogram'

    def __init__(self, name: str, labelnames: Sequence[str] = (), help: str = '',
                 buckets: Sequence[float] = DEFAULT_BUCKETS) -> None:
        super().__init__(name, labelnames, help)
        bounds = tuple(sorted({float(bucket) for bucket in buckets}))
        if not bounds:
            raise ValueError(f'{name} needs at least one bucket')
        self.upper_bounds: tuple[float, ...] = bounds
        # by series: how many values fell in each bucket, their sum, how many came in all
        # (a value above the last bound is in none of the buckets)
        self.counts: dict[Labels, list[int]] = {}
        self.sums: dict[Labels, float] = {}
        self.observed: dict[Labels, int] = {}

    def observe(self, *labelvalues: Any, value: float) -> None:
        key = self._key(labelvalues)
        counts = self.counts.setdefault(key, [0] * len(self.upper_bounds))
        for index, bound in enumerate(self.upper_bounds):
            if value <= bound:
                counts[index] += 1
                break
        self.sums[key] = self.sums.get(key, 0.0) + value
        self.observed[key] = self.observed.get(key, 0) + 1

    def get(self, *labelvalues: Any) -> tuple[list[float], float]:
        """How many values came up to each bound, and how many came in all."""
        key = self._key(labelvalues)
        cumulative: list[float] = []
        total = 0
        for count in self.counts.get(key, ()):
            total += count
            cumulative.append(float(total))
        return cumulative, float(self.observed.get(key, 0))

    def samples(self) -> Iterator[tuple[Labels, float]]:
        # the value is of no use here: a series of a histogram has several
        yield from ((labels, 0.0) for labels in sorted(self.sums))


class Metrics:
    """The metric families of a process, by name."""

    def __init__(self) -> None:
        self._metrics: dict[str, Metric] = {}

    def _get(self, cls: type[_MetricT], name: str, labelnames: Sequence[str], help: str,
             **options: Any) -> _MetricT:
        metric = self._metrics.get(name)
        if metric is None:
            metric = self._metrics[name] = cls(name, labelnames, help, **options)
        elif not isinstance(metric, cls) or metric.labelnames != tuple(labelnames):
            raise ValueError(
                f'{name} is already a {type(metric).__name__} with the labels '
                f'({", ".join(metric.labelnames)})')
        return metric

    def counter(self, name: str, labelnames: Sequence[str] = (), help: str = '') -> Counter:
        """The counter *name*, made on first use."""
        return self._get(Counter, name, labelnames, help)

    def gauge(self, name: str, labelnames: Sequence[str] = (), help: str = '') -> Gauge:
        """The gauge *name*, made on first use."""
        return self._get(Gauge, name, labelnames, help)

    def histogram(self, name: str, labelnames: Sequence[str] = (), help: str = '',
                  buckets: Sequence[float] = DEFAULT_BUCKETS) -> Histogram:
        """The histogram *name*, made on first use."""
        return self._get(Histogram, name, labelnames, help, buckets=buckets)

    def get(self, name: str) -> Metric | None:
        return self._metrics.get(name)

    def families(self) -> list[Metric]:
        """Every metric family, by name."""
        return [self._metrics[name] for name in sorted(self._metrics)]

    def clear(self) -> None:
        """Forget every family: a new process of measurement starts."""
        self._metrics.clear()

    def __contains__(self, name: object) -> bool:
        return name in self._metrics


# the metrics of the process
registry = Metrics()
