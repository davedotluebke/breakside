"""
The process each team-icon errand runs in, and who may send one now
(POST /api/proxy-image).

image_fetch.py does the errand: it goes to an address of someone else's
choosing and decodes what comes back. That work has no place in the server's
own process, where everybody else's requests are answered. So each errand is
a short-lived program that is started for it, and all the server does is
hand it the address, read its answer, and see that it has ended.

- It has ``IMAGE_FETCH_SECONDS`` from start to end. It keeps that time
  itself, and the server ends it a second later if it is still there.
- It is given nothing of the server's: an empty environment (the server's
  holds its keys), no open file or connection, another working directory.
- Its answer is read up to a fixed size and passed on only if it is an
  inline PNG or one of the sentences image_fetch.py has.
- One errand at a time for one account, and ``IMAGE_FETCH_CONCURRENCY`` for
  the whole server. One more is told to try again in a moment. An errand
  counts until its process has ended, whether or not anybody is still
  waiting for the answer.
"""
import json
import logging
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Set, Tuple

from fastapi.concurrency import run_in_threadpool

try:  # Both import modes: `uvicorn main:app` from this directory, and the package.
    import config
    import image_fetch
except ImportError:  # pragma: no cover - which branch runs depends on how the app is started
    from breakside_server import config, image_fetch

Refused = image_fetch.Refused

logger = logging.getLogger(__name__)

# The program: isolated from the environment and from the folder it is in
# (-I), and without writing compiled files (-B).
_PROGRAM = [sys.executable, "-I", "-B", str(Path(image_fetch.__file__).resolve())]
# An icon of 256 by 256 pixels is at most about 350,000 characters.
_MAX_ANSWER_BYTES = 1_000_000
_ICON_RE = re.compile(r"data:image/png;base64,[A-Za-z0-9+/]+={0,2}")

_lock = threading.Lock()
# The accounts with an errand under way.
_out: Set[str] = set()


def _limits() -> dict:
    return {
        "seconds": config.IMAGE_FETCH_SECONDS,
        "max_bytes": config.IMAGE_FETCH_MAX_BYTES,
        "max_pixels": config.IMAGE_MAX_PIXELS,
        # The interpreter with its libraries, and the picture in full a few
        # times over while its colours are converted (4 bytes a pixel each).
        "max_memory": 192 * 1024 * 1024 + 20 * config.IMAGE_MAX_PIXELS,
        "user_agent": f"Breakside/1.0 (team icon fetcher; +{config.APP_ORIGIN})",
    }


def _run(order: dict) -> Tuple[bytes, int, bool]:
    """Start the program, give it its order and see it ended. What it said,
    how it ended (as ``subprocess`` counts it: below zero for a signal), and
    whether its time had passed."""
    seconds = order["limits"]["seconds"]
    started = time.monotonic()
    process = subprocess.Popen(
        _PROGRAM, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={}, cwd="/", start_new_session=True,
    )
    clock = threading.Timer(seconds + 1, process.kill)
    clock.daemon = True
    clock.start()
    try:
        try:
            process.stdin.write(json.dumps(order).encode("ascii"))
            process.stdin.close()
        except OSError:
            pass        # it has ended already; how, is read below
        said = process.stdout.read(_MAX_ANSWER_BYTES + 1)
    finally:
        # Ended here in every case: with its answer out it is ending anyway,
        # and one that said too much is not waited for.
        clock.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    return said, process.returncode, time.monotonic() - started >= seconds


def _icon_in(said: bytes, code: int, late: bool) -> str:
    """The icon in what the program said, or the refusal it stands for."""
    answer = None
    if len(said) <= _MAX_ANSWER_BYTES:
        try:
            answer = json.loads(said)
        except ValueError:
            pass
    if isinstance(answer, dict):
        icon, detail = answer.get("icon"), answer.get("detail")
        if isinstance(icon, str) and _ICON_RE.fullmatch(icon):
            return icon
        if isinstance(detail, str) and detail in image_fetch.SENTENCES and answer.get("status") in (400, 503, 504):
            fault = answer.get("fault")
            if isinstance(fault, str) and fault.isidentifier():
                # The kind of fault, not its text, which can quote the
                # address or the file.
                logger.info("A team icon could not be made (%s)", fault[:60])
            raise Refused(answer["status"], detail)
    if late or code in (-signal.SIGALRM, -signal.SIGXCPU):
        raise Refused(504, image_fetch.TOO_SLOW)
    logger.warning("A team icon errand ended without an answer (exit status %s)", code)
    raise Refused(400, image_fetch.NOT_A_PICTURE)


def _errand(url: str, who: str) -> str:
    """One errand from start to end, on a worker thread. The account and the
    place in the count are given back when the process has ended."""
    with _lock:
        if who in _out or len(_out) >= config.IMAGE_FETCH_CONCURRENCY:
            raise Refused(503, image_fetch.BUSY, {"Retry-After": "5"})
        _out.add(who)
    try:
        try:
            said, code, late = _run({"url": url, "limits": _limits()})
        except OSError as failure:
            logger.error("The team icon program could not be started (%s)", type(failure).__name__)
            raise Refused(503, image_fetch.NOT_AVAILABLE)
        return _icon_in(said, code, late)
    finally:
        with _lock:
            _out.discard(who)


async def icon_from(url: Any, who: str) -> str:
    """The icon for the picture at ``url``, as an inline PNG, or ``Refused``.
    ``who`` is the account that asks."""
    # An address that is wrong as written needs no process to say so.
    image_fetch.parse_address(url)
    return await run_in_threadpool(_errand, url, who)
