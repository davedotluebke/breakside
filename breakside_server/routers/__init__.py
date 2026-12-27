"""
API routers for the Breakside server.

Each module holds one endpoint group split out of the former 2000-line
main.py. Route paths are written in full in each decorator (no router
prefixes), so every path/method/status/dependency matches the original
exactly. main.py wires these together. ``app_redirects`` holds the few
paths outside ``/api/``; none of them is a catch-all, so include order does
not matter.
"""
from . import (
    app_redirects,
    auth_api,
    controller,
    events,
    feedback,
    games,
    invites,
    mail,
    misc,
    players,
    shares,
    teams,
)
