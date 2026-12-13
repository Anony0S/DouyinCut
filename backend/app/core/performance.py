"""Per-attempt counters. Only internal stage labels and numbers enter the log."""
import json
import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter

logger = logging.getLogger("douyincut.performance")


@dataclass
class Stage:
    calls: int = 0
    incomplete: int = 0
    active: int = 0
    peak: int = 0
    since: float = 0
    busy: float = 0
    work: float = 0


class Performance:
    def __init__(self):
        self.started = perf_counter()
        self.stages: dict[str, Stage] = {}
        self.caches: dict[str, dict[str, int]] = {}
        self.lock = threading.Lock()

    def cache(self, name: str, hit: bool):
        with self.lock:
            counts = self.caches.setdefault(name, {"hits": 0, "misses": 0})
            counts["hits" if hit else "misses"] += 1

    @contextmanager
    def measure(self, name: str):
        with self.lock:
            stage = self.stages.setdefault(name, Stage())
            start = perf_counter()
            if not stage.active:
                stage.since = start
            stage.calls += 1
            stage.active += 1
            stage.peak = max(stage.active, stage.peak)
        complete = False
        try:
            yield
            complete = True
        finally:
            with self.lock:
                end = perf_counter()
                stage.active -= 1
                stage.incomplete += int(not complete)
                stage.work += end - start
                if not stage.active:
                    stage.busy += end - stage.since

    def log(self, job: dict, state: str):
        # Worker pools have drained before the owning slot reports.
        stages = {name: dict(calls=s.calls, incomplete=s.incomplete, peak=s.peak,
                             busy_ms=round(s.busy * 1000, 1), work_ms=round(s.work * 1000, 1))
                  for name, s in self.stages.items()}
        logger.info("job=%s kind=%s state=%s total_ms=%.1f stages=%s cache=%s",
                    job["id"], job["kind"], state, (perf_counter() - self.started) * 1000,
                    json.dumps(stages), json.dumps(self.caches))


# Each worker slot owns its context. Capture the object before dispatching pool work.
attempt: ContextVar[Performance | None] = ContextVar("performance", default=None)


def current_performance() -> Performance:
    return attempt.get() or Performance()
