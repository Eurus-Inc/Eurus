"""Running the parse child: start it, feed it, wait for it with a time limit, kill it if needed (decision D-7f).

Why a separate process for every document: a PDF parser is native code fed with untrusted bytes. A file can make it loop
forever, allocate without limit or crash outright. In a thread or a process pool, a stuck parse cannot be stopped (the
chassis's run_cpu can stop waiting, not working). A fresh child per document can always be killed, and when it dies it
takes only that one document with it.

The answer comes back as JSON (never pickle) and is checked before use: its size is capped (64 MB), and anything that
is not one JSON object counts as a crash.
"""

import asyncio
import contextlib
import json
import os
import sys

CHILD_MODULE = "eurus_ai.modules.ingestion.child"
MAX_ANSWER_BYTES = 64 * 1024 * 1024
MAX_STDERR_BYTES = 8 * 1024
READ_SIZE = 64 * 1024


class ChildTimeout(Exception):
    """The child did not answer within its wall-clock limit and was killed."""


class ChildCrashed(Exception):
    """The child died (a signal, often out of memory), exited with an error, or gave no valid answer."""


def child_environment() -> dict[str, str]:
    """Only what Python needs to start. No EURUS_* variable reaches the child, so it holds no secret."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "PYTHONHASHSEED": "0"}


async def _read_capped(stream: asyncio.StreamReader, cap: int, on_overflow=None) -> tuple[bytes, bool]:
    """Reads to the end; keeps at most `cap` bytes. Returns (kept, overflowed).

    It always reads to the end, never stops early: a child blocked on a full pipe would never exit. `on_overflow` runs
    once when the cap is passed (for the answer: kill the child at once, so a flood ends now, not at the time limit).
    """
    kept = bytearray()
    overflow = False
    while True:
        part = await stream.read(READ_SIZE)
        if not part:
            return bytes(kept), overflow
        if len(kept) + len(part) > cap:
            if not overflow and on_overflow is not None:
                on_overflow()
            overflow = True
            kept += part[: max(0, cap - len(kept))]
        else:
            kept += part


async def run_child(header: dict, data: bytes, *, timeout_s: float, command: list[str] | None = None) -> dict:
    """Runs one parse. Returns the child's JSON answer. Raises ChildTimeout or ChildCrashed.

    `command` replaces the child for tests (a child that sleeps, crashes or prints garbage).
    """
    argv = command or [sys.executable, "-I", "-m", CHILD_MODULE]
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_environment(),
        # Its own process group: a Ctrl-C meant for the worker does not reach it; we stop it ourselves.
        start_new_session=True,
    )

    async def feed() -> None:
        try:
            proc.stdin.write(json.dumps(header).encode() + b"\n")  # type: ignore[union-attr]
            proc.stdin.write(data)  # type: ignore[union-attr]
            await proc.stdin.drain()  # type: ignore[union-attr]
        except (BrokenPipeError, ConnectionResetError):
            pass  # the child died early; its exit status says why
        finally:
            with contextlib.suppress(Exception):
                proc.stdin.close()  # type: ignore[union-attr]

    try:
        async with asyncio.timeout(timeout_s):
            _, (out, too_big), (err, _) = await asyncio.gather(
                feed(),
                _read_capped(proc.stdout, MAX_ANSWER_BYTES, lambda: _kill(proc)),  # type: ignore[arg-type]
                _read_capped(proc.stderr, MAX_STDERR_BYTES),  # type: ignore[arg-type]
            )
            code = await proc.wait()
    except TimeoutError:
        _kill(proc)
        await proc.wait()
        raise ChildTimeout(f"the parse child ran longer than {timeout_s:.0f} s") from None
    except BaseException:
        # Cancelled (shutdown, lost lease) or anything unexpected: never leave a child behind.
        _kill(proc)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        raise

    if too_big:
        raise ChildCrashed("the parse child's answer was too large")
    if code < 0:
        raise ChildCrashed(f"the parse child was killed by signal {-code}")
    if code != 0:
        raise ChildCrashed(f"the parse child exited with code {code} ({len(err)} bytes on stderr)")
    try:
        answer = json.loads(out)
    except (ValueError, UnicodeDecodeError) as e:
        raise ChildCrashed("the parse child's answer is not JSON") from e
    if not isinstance(answer, dict) or not (set(answer) == {"ok"} or set(answer) == {"failure"}):
        raise ChildCrashed("the parse child's answer has the wrong shape")
    return answer


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
