"""A Sampler and a Detector wired together, safe to read from other threads."""

from __future__ import annotations

import threading

from .detector import Detector, DetectorConfig
from .incident import Incident, iso
from .sampler import Sample, Sampler


class Monitor:
    """Self-monitoring in one object: ``start()`` it and read ``status()`` / ``incidents()``."""

    def __init__(self, interval: float = 2.0, config: DetectorConfig | None = None):
        self.detector = Detector(config)
        self.sampler = Sampler(interval=interval, on_sample=self.feed)
        self._lock = threading.Lock()

    def feed(self, sample: Sample) -> None:
        with self._lock:
            self.detector.observe(sample.cpu_percent, sample.memory_mb, sample.at)

    def start(self) -> None:
        self.sampler.start()

    def stop(self) -> None:
        self.sampler.stop()

    def incidents(self) -> list[Incident]:
        with self._lock:
            return list(self.detector.incidents)

    def status(self) -> dict:
        latest = self.sampler.latest
        with self._lock:
            baseline = dict(self.detector.baseline) if self.detector.baseline else None
            open_kinds = sorted(i.kind for i in self.detector.open_incidents)
            total = len(self.detector.incidents)
        if open_kinds:
            state = "anomalous"
        elif baseline is None:
            state = "learning"
        else:
            state = "normal"
        return {
            "state": state,
            "running": self.sampler.running,
            "interval_seconds": self.sampler.interval,
            "cpu_percent": latest.cpu_percent if latest else None,
            "memory_mb": latest.memory_mb if latest else None,
            "sampled_at": iso(latest.at) if latest else None,
            "baseline": baseline,
            "open_incidents": open_kinds,
            "incident_count": total,
        }
