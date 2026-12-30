"""
The JSON answer the API gives.

A stored document is whatever a client once sent, and two things can sit in
one that JSON as the server writes it cannot carry: a number that is not
finite, and half of a character pair (document_checks.py has how they get
there). Neither can be written the usual way, and an answer that cannot be
written is an answer nobody gets: for that document, and for a list it is on.

New documents have both repaired on the way in (``document_checks.settle``).
This is for what is stored already, and for routes that store without that
walk. The usual answer is written the usual way; only when that fails is the
content written again, with every number that is not finite as null and the
text escaped to ASCII, which JSON can always carry and a client reads back
as the text it was.
"""
import json
import logging
import math
import time
from typing import Any

from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# Said at most this often: an answer that needs the second way is usually
# asked for again every few seconds.
_SAY_EVERY_SECONDS = 600
_last_said = 0.0


def _finite(value: Any) -> Any:
    """A copy of ``value`` with every number that is not finite as None."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(child) for child in value]
    return value


class SafeJSONResponse(JSONResponse):
    """``JSONResponse`` that does not fail on a stored value JSON cannot
    carry. The app's default answer (main.py)."""

    def render(self, content: Any) -> bytes:
        try:
            return super().render(content)
        except ValueError:
            # A number that is not finite, or (UnicodeEncodeError is a
            # ValueError too) text that is not whole.
            body = json.dumps(
                _finite(content), ensure_ascii=True, allow_nan=False, separators=(",", ":"),
            ).encode("ascii")
        global _last_said
        now = time.monotonic()
        if now - _last_said >= _SAY_EVERY_SECONDS or _last_said == 0.0:
            _last_said = now
            logger.warning(
                "An answer held a value JSON cannot carry (a number that is not finite, "
                "or half of a character pair); it was written with that value as null "
                "or escaped. A stored document holds it."
            )
        return body
