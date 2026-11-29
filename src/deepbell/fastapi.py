"""One-line FastAPI integration: ``add_deepbell(app)``.

Needs FastAPI (``pip install "deepbell[fastapi]"``); ``import deepbell`` itself does not.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from .detector import DetectorConfig
from .monitor import Monitor


def add_deepbell(
    app: FastAPI,
    *,
    prefix: str = "/deepbell",
    interval: float = 2.0,
    config: DetectorConfig | None = None,
    include_in_schema: bool = True,
) -> Monitor:
    """Monitor this process while ``app`` runs and mount read-only JSON endpoints.

    The sampler and detector start with the app's lifespan and stop when it shuts down (the
    app's own lifespan, if any, is kept). Endpoints, under ``prefix``:

    * ``GET {prefix}/health``: ``{"status": "ok", "monitor_running": bool}``
    * ``GET {prefix}/status``: current CPU/RAM, state (learning, normal, anomalous), baseline
    * ``GET {prefix}/incidents``: incidents with ``ttd_seconds`` and ``ttr_seconds``

    Returns the :class:`Monitor`, also stored as ``app.state.deepbell``. Protect the prefix with
    your own auth or network rules if the app is public: the data describes the process.
    """
    monitor = Monitor(interval=interval, config=config)
    router = APIRouter(prefix=prefix, tags=["deepbell"], include_in_schema=include_in_schema)

    @router.get("/health")
    def health() -> dict:
        return {"status": "ok", "monitor_running": monitor.sampler.running}

    @router.get("/status")
    def status() -> dict:
        return monitor.status()

    @router.get("/incidents")
    def incidents() -> dict:
        items = [i.to_dict() for i in monitor.incidents()]
        return {"count": len(items), "incidents": items}

    app.include_router(router)
    app.state.deepbell = monitor

    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a: FastAPI):
        monitor.start()
        try:
            async with inner(a) as state:
                yield state
        finally:
            monitor.stop()

    app.router.lifespan_context = lifespan
    return monitor
