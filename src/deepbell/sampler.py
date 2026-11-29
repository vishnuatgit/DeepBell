"""Sampling this process's own CPU and memory on a background thread."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import psutil

logger = logging.getLogger("deepbell")


@dataclass(frozen=True)
class Sample:
    """One reading: epoch seconds, CPU as a percentage of one core, resident memory in MB."""

    at: float
    cpu_percent: float
    memory_mb: float


class Sampler:
    """Polls this process's CPU and RSS every ``interval`` seconds on its own daemon thread.

    ``on_sample`` is called on that thread with each :class:`Sample`; an exception in it is
    logged and never stops sampling. A metric psutil cannot read is skipped (the sample is
    dropped), never raised. Only the newest ``history`` samples are kept (bounded memory).
    ``start`` and ``stop`` are idempotent and a stopped sampler can be started again.
    """

    def __init__(
        self,
        interval: float = 2.0,
        on_sample: Callable[[Sample], None] | None = None,
        history: int = 300,
        pid: int | None = None,
    ):
        if interval <= 0:
            raise ValueError("interval must be positive")
        self.interval = interval
        self.on_sample = on_sample
        self._samples: deque[Sample] = deque(maxlen=max(1, history))
        self._pid = pid
        self._process: psutil.Process | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def latest(self) -> Sample | None:
        return self._samples[-1] if self._samples else None

    @property
    def history(self) -> list[Sample]:
        return list(self._samples)

    def read(self) -> Sample | None:
        """Take one reading now, or None if the process metrics are unavailable."""
        try:
            if self._process is None:
                self._process = psutil.Process(self._pid)
                self._process.cpu_percent(None)  # the first call only primes the counter
            cpu = float(self._process.cpu_percent(None))
            rss = float(self._process.memory_info().rss) / (1024 * 1024)
        except (psutil.Error, OSError, ValueError) as e:
            logger.debug("deepbell: metric unavailable: %s", e)
            self._process = None
            return None
        return Sample(at=time.time(), cpu_percent=round(cpu, 1), memory_mb=round(rss, 1))

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._stop = threading.Event()
            self.read()  # prime the CPU counter so the first sample is meaningful
            self._thread = threading.Thread(
                target=self._run, args=(self._stop,), name="deepbell-sampler", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(self.interval):
            sample = self.read()
            if sample is None:
                continue
            self._samples.append(sample)
            if self.on_sample is not None:
                try:
                    self.on_sample(sample)
                except Exception:  # a callback must never kill the sampler
                    logger.exception("deepbell: on_sample callback failed")
