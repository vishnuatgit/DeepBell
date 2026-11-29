"""Anomaly detection: a learned baseline check, confirmed by an Isolation Forest."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from .incident import Incident

KINDS = ("cpu_spike", "memory_leak")


@dataclass(frozen=True)
class DetectorConfig:
    """Thresholds. The defaults are the ones the DeepBell demo uses."""

    train_window: int = 150  # newest normal samples the baseline is learned from
    first_fit_samples: int = 15  # normal samples needed before the first baseline
    refit_interval_sec: float = 300.0  # how often the baseline is refreshed
    cpu_min_delta: float = 15.0  # CPU points above the baseline's 95th percentile
    ram_min_delta_mb: float = 30.0  # MB above the baseline median
    open_after: int = 2  # anomalous samples in a row before an incident opens
    close_after: int = 3  # normal samples in a row before it closes
    max_incidents: int = 200  # closed incidents kept in memory (oldest dropped)

    def __post_init__(self) -> None:
        for name in ("train_window", "first_fit_samples", "open_after", "close_after"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.train_window < self.first_fit_samples:
            raise ValueError("train_window must be at least first_fit_samples")


@dataclass
class Observation:
    """The result of scoring one sample."""

    kinds: list[str]
    opened: list[Incident] = field(default_factory=list)
    closed: list[Incident] = field(default_factory=list)


class Detector:
    """Isolation Forest anomaly detection over (CPU %, RSS MB) against a baseline window.

    The baseline (the newest ``train_window`` normal samples: their 95th-percentile CPU and
    median memory) is refreshed every ``refit_interval_sec``, not on every sample. A sample is
    a candidate only when it is at least ``cpu_min_delta`` points (or ``ram_min_delta_mb``)
    above the baseline; the forest then confirms it.

    An incident opens after ``open_after`` anomalous samples in a row and closes after
    ``close_after`` normal ones; one incident per kind is open at a time (de-duplication).
    Samples taken while an incident is open never enter the baseline, so a leak that is still
    held keeps its incident open instead of becoming the new normal.

    Not thread-safe: call ``observe`` from one thread, or use :class:`deepbell.Monitor`.
    """

    def __init__(self, config: DetectorConfig | None = None):
        self.config = config or DetectorConfig()
        self.samples: deque = deque(maxlen=self.config.train_window)  # (cpu, ram)
        self.baseline: dict | None = None
        self._window = None
        self._fitted_at: float | None = None
        self._new_since_fit = 0
        self._streak = dict.fromkeys(KINDS, 0)
        self._calm = dict.fromkeys(KINDS, 0)
        self._flagged_at: dict[str, float] = {}
        self._open: dict[str, Incident] = {}
        self._closed: deque[Incident] = deque(maxlen=self.config.max_incidents)

    # -- public state -------------------------------------------------------------------
    @property
    def open_incidents(self) -> list[Incident]:
        return list(self._open.values())

    @property
    def incidents(self) -> list[Incident]:
        """Closed incidents (oldest first) followed by the open ones."""
        return [*self._closed, *self._open.values()]

    def reset(self) -> None:
        """Forget the baseline and learn a new one from the next samples."""
        self.samples.clear()
        self._window = None
        self.baseline = None
        self._fitted_at = None
        self._new_since_fit = 0

    # -- scoring ------------------------------------------------------------------------
    def _fit_due(self, now: float) -> bool:
        if self.baseline is None:
            return len(self.samples) >= self.config.first_fit_samples
        return (
            now - self._fitted_at >= self.config.refit_interval_sec
            and self._new_since_fit >= self.config.first_fit_samples
        )

    def _fit(self, now: float) -> None:
        import numpy as np

        self._window = np.array(self.samples, dtype=float)
        self.baseline = {
            "cpu": round(float(np.percentile(self._window[:, 0], 95)), 1),
            "ram": round(float(np.median(self._window[:, 1])), 1),
            "samples": len(self._window),
        }
        self._fitted_at = now
        self._new_since_fit = 0

    def _isolated(self, cpu: float, ram: float) -> bool:
        """Fit a forest on the baseline window plus this sample; True if it is an outlier.

        The candidate is part of the fit because a forest fitted on the baseline alone cannot
        rank points outside its training range.
        """
        import numpy as np
        from sklearn.ensemble import IsolationForest

        X = np.vstack([self._window, [[cpu, ram]]])
        model = IsolationForest(n_estimators=100, contamination=0.02, random_state=42).fit(X)
        return bool(model.predict([[cpu, ram]])[0] == -1)

    def classify(self, cpu: float, ram: float) -> list[str]:
        """The anomaly kinds of one sample (empty while no baseline is learned yet)."""
        if self.baseline is None:
            return []
        kinds = []
        if cpu > self.baseline["cpu"] + self.config.cpu_min_delta:
            kinds.append("cpu_spike")
        if ram > self.baseline["ram"] + self.config.ram_min_delta_mb:
            kinds.append("memory_leak")
        # The forest confirms new candidates only; an open incident stays open while the
        # deviation lasts, without a forest fit on every sample.
        if any(k not in self._open for k in kinds) and not self._isolated(cpu, ram):
            kinds = [k for k in kinds if k in self._open]
        return kinds

    def observe(self, cpu: float, ram_mb: float, now: float | None = None) -> Observation:
        """Score one sample taken at ``now`` (epoch seconds, default: the current time)."""
        now = time.time() if now is None else now
        cpu, ram = round(float(cpu), 1), round(float(ram_mb), 1)
        if self._fit_due(now):
            self._fit(now)
        kinds = self.classify(cpu, ram)
        result = Observation(kinds=kinds)
        for kind in KINDS:
            if kind in kinds:
                self._streak[kind] += 1
                self._calm[kind] = 0
                if self._streak[kind] == 1:
                    self._flagged_at[kind] = now
                if kind not in self._open and self._streak[kind] >= self.config.open_after:
                    incident = Incident(
                        kind=kind,
                        started_at=self._flagged_at[kind],
                        opened_at=now,
                        detail=self._detail(kind, cpu, ram),
                    )
                    self._open[kind] = incident
                    result.opened.append(incident)
            else:
                self._streak[kind] = 0
                self._flagged_at.pop(kind, None)
                self._calm[kind] += 1
                if kind in self._open and self._calm[kind] >= self.config.close_after:
                    incident = self._open.pop(kind)
                    incident.resolved_at = now
                    self._closed.append(incident)
                    result.closed.append(incident)
        if not kinds and not self._open:
            self.samples.append((cpu, ram))
            self._new_since_fit += 1
        return result

    def _detail(self, kind: str, cpu: float, ram: float) -> str:
        base = self.baseline
        if kind == "cpu_spike":
            return f"CPU {cpu}% (baseline {base['cpu']}%)"
        return f"Memory {ram} MB (baseline {base['ram']} MB)"
