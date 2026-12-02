"""Linux process-tree sampling; CPU includes children already waited for by a parent."""

import os
import threading
import time
from pathlib import Path


def snapshot(roots: dict[str, int]) -> dict[str, dict[str, float | int]]:
    counters = {}
    descendants: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            pid = int(stat.parent.name)
            parent = int(fields[1])
            counters[pid] = (sum(map(int, fields[11:15])), int(fields[21]))
            descendants.setdefault(parent, []).append(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    result = {}
    for group, pid in roots.items():
        if pid not in counters:
            raise RuntimeError(f"Missing measured process tree {group}")
        todo = [pid]
        ticks = pages = 0
        while todo:
            child = todo.pop()
            cpu, rss = counters[child]
            ticks += cpu
            pages += rss
            todo.extend(descendants.get(child, []))
        result[group] = {
            "cpu_seconds": ticks / os.sysconf("SC_CLK_TCK"),
            "rss_bytes": pages * os.sysconf("SC_PAGE_SIZE"),
        }
    return result


class Sampler:
    def __init__(self, roots: dict[str, int], interval: float) -> None:
        self.roots = roots
        self.interval = interval
        self.samples: list[dict] = []
        self.failure: Exception | None = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._collect, daemon=True)

    def sample(self) -> None:
        self.samples.append({"monotonic_s": time.monotonic(), "trees": snapshot(self.roots)})

    def _collect(self) -> None:
        try:
            while not self.stop.wait(self.interval):
                self.sample()
        except Exception as error:
            self.failure = error

    def __enter__(self) -> "Sampler":
        self.sample()
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join()
        if self.failure:
            raise self.failure
        self.sample()
