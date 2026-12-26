"""Keeping slow work off the event loop (rule R5, decision 0015, D-5b).

The api and the worker run on asyncio: ONE thread switches between all waiting tasks. A call that blocks that thread (a
sync library, a CPU-heavy loop) freezes every request and every handler in the process. So:
  - ``run_io(fn, ...)`` runs a BLOCKING call (a library with no async version) on a bounded thread pool, with a timeout.
    Bounded, so a burst of slow calls cannot create thousands of threads.
  - ``run_cpu(fn, ...)`` runs CPU-HEAVY work (document parsing from step 7) in a separate process pool. Threads do not
    help here: Python runs only one thread of Python code at a time. The pool exists only in the worker role and only
    when EURUS_AI_PROCESSES_MAX > 0, so a large PDF can never slow the api down.
"""

import asyncio
import contextvars
import functools
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")


class ProcessPoolDisabled(Exception):
    """run_cpu was called where no process pool exists (the api role, or EURUS_AI_PROCESSES_MAX=0)."""


class Blocking:
    def __init__(self, threads_max: int, processes_max: int = 0) -> None:
        self._threads = ThreadPoolExecutor(max_workers=threads_max, thread_name_prefix="eurus-io")
        self._processes = ProcessPoolExecutor(max_workers=processes_max) if processes_max > 0 else None

    async def run_io(self, fn: Callable[..., T], *args: Any, timeout_s: float, **kwargs: Any) -> T:
        """Runs a blocking call on the thread pool. Log context (request id, tenant) travels with it.

        On timeout the caller stops waiting; the thread itself cannot be killed and finishes in the background, which is
        why every blocking library call should also have its own timeout.
        """
        loop = asyncio.get_running_loop()
        call = functools.partial(contextvars.copy_context().run, functools.partial(fn, *args, **kwargs))
        return await asyncio.wait_for(loop.run_in_executor(self._threads, call), timeout_s)

    async def run_cpu(self, fn: Callable[..., T], *args: Any, timeout_s: float) -> T:
        """Runs CPU-heavy work in another process. `fn` and its arguments must be picklable (a top-level function)."""
        if self._processes is None:
            raise ProcessPoolDisabled("no process pool here; CPU-heavy work belongs in the worker role")
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(self._processes, functools.partial(fn, *args)), timeout_s)

    def close(self) -> None:
        self._threads.shutdown(wait=False, cancel_futures=True)
        if self._processes is not None:
            self._processes.shutdown(wait=False, cancel_futures=True)
