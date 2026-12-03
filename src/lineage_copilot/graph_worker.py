"""One thread that owns the read-only Relate connection.

Relate connections are thread-affine (DB-API threadsafety = 1), but both the
MCP server (asyncio) and Streamlit (a new thread per rerun) call from other
threads. `GraphWorker` opens the store on its own single worker thread and
runs every graph function there — which also serialises access to the one
connection.
"""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .lineage_graph_access import LineageGraph


class GraphWorker:
    def __init__(self, store: Path | str):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate")
        self._thread_id = self._pool.submit(threading.get_ident).result()
        try:
            self.graph: LineageGraph = self._pool.submit(LineageGraph, store).result()
        except BaseException:
            self._pool.shutdown(wait=False)
            raise

    def submit(self, fn: Callable[..., Any], *args, **kwargs) -> Future:
        """Run `fn(graph, *args, **kwargs)` on the worker thread."""
        return self._pool.submit(fn, self.graph, *args, **kwargs)

    def run(self, fn: Callable[..., Any], *args, **kwargs) -> Any:
        if threading.get_ident() == self._thread_id:  # already on the worker: run inline (no self-deadlock)
            return fn(self.graph, *args, **kwargs)
        return self.submit(fn, *args, **kwargs).result()

    def close(self) -> None:
        try:
            self._pool.submit(self.graph.close).result()
        finally:
            self._pool.shutdown()

    def __enter__(self) -> "GraphWorker":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
