"""A minimal in-memory incident: opened once per kind, with time-to-detect and time-to-recover."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import UTC, datetime

_ids = itertools.count(1)


def iso(ts: float | None) -> str | None:
    """A UTC ISO 8601 string for an epoch time (None stays None)."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds")


@dataclass
class Incident:
    """One anomaly episode of one kind (for example "cpu_spike").

    Times are epoch seconds. ``started_at`` is the first anomalous sample of the streak that
    opened the incident, ``opened_at`` is when it was confirmed, ``resolved_at`` when it closed.
    """

    kind: str
    started_at: float
    opened_at: float
    detail: str = ""
    resolved_at: float | None = None
    id: int = field(default_factory=lambda: next(_ids))

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None

    @property
    def ttd_seconds(self) -> float:
        """Time to detect: first anomalous sample until the incident opened."""
        return round(max(0.0, self.opened_at - self.started_at), 3)

    @property
    def ttr_seconds(self) -> float | None:
        """Time to recover: incident opened until it closed (None while still open)."""
        if self.resolved_at is None:
            return None
        return round(max(0.0, self.resolved_at - self.opened_at), 3)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": "open" if self.is_open else "resolved",
            "detail": self.detail,
            "started_at": iso(self.started_at),
            "opened_at": iso(self.opened_at),
            "resolved_at": iso(self.resolved_at),
            "ttd_seconds": self.ttd_seconds,
            "ttr_seconds": self.ttr_seconds,
        }
