"""
Shared import shim for the API routers.

The server runs in two import modes: as top-level modules (``uvicorn main:app``
from inside ``breakside_server/``, which puts the package dir on sys.path) and
as a package (``from breakside_server.main import app``). main.py used to
repeat a ~100-line import block twice to handle both; this module performs
that resolution once and re-exports the names routers use, so a router can
write ``from ._shared import save_game_version, require_game_team_coach``.

Identity matters for the auth dependencies: tests override
``app.dependency_overrides[get_current_user]`` with the function imported from
``auth.jwt_validation``, so the objects re-exported here must be the same ones
the ``auth`` package exposes (they are — this is a re-export, not a wrapper).
"""
import importlib


def import_server_module(name: str):
    """Import a server module by its top-level name (``config``) or its
    package-qualified form (``breakside_server.config``), whichever matches
    how the process was started."""
    try:
        module = importlib.import_module(name)
        # Guard against namespace-package false positives: when the process
        # runs from the repo root, a bare frontend directory like auth/ (JS,
        # no __init__.py) imports as an empty namespace package with no
        # __file__. That's not our module — fall through to the qualified
        # import instead.
        if getattr(module, "__file__", None):
            return module
    except ImportError:
        pass
    return importlib.import_module(f"breakside_server.{name}")


config = import_server_module("config")
validation = import_server_module("validation")
storage = import_server_module("storage")
auth = import_server_module("auth")

# Re-export every public storage name (storage.__all__ is the canonical list)
# so routers can import them bare, exactly as main.py used to.
globals().update({_name: getattr(storage, _name) for _name in storage.__all__})

# Auth dependencies — explicit so they stay greppable.
get_current_user = auth.get_current_user
get_optional_user = auth.get_optional_user
forget_signed_in_user = auth.forget_signed_in_user
verification_problem = auth.verification_problem
get_json_body = auth.get_json_body
is_admin = auth.is_admin
require_admin = auth.require_admin
require_team_coach = auth.require_team_coach
require_team_access = auth.require_team_access
require_game_team_coach = auth.require_game_team_coach
require_game_team_recorder = auth.require_game_team_recorder
require_game_sync_recorder = auth.require_game_sync_recorder
require_game_team_access = auth.require_game_team_access
checked_game = auth.checked_game
require_event_team_coach = auth.require_event_team_coach
require_event_team_access = auth.require_event_team_access
require_body_team_coach = auth.require_body_team_coach
require_player_edit_access = auth.require_player_edit_access
require_player_read_access = auth.require_player_read_access
require_player_erase_access = auth.require_player_erase_access
require_team_erase_access = auth.require_team_erase_access
assert_player_edit_access = auth.assert_player_edit_access
assert_team_edit_access = auth.assert_team_edit_access
recheck_game_recorder = auth.recheck_game_recorder
refuse_closed_team = auth.refuse_closed_team
team_closed_error = auth.team_closed_error
admit_roster_entries = auth.admit_roster_entries
release_roster_entries = auth.release_roster_entries
erase_scope = auth.erase_scope
may_claim_team_id = auth.may_claim_team_id

# Validation + config helpers
validate_id = validation.validate_id
is_valid_id = validation.is_valid_id
auth_required = config.auth_required
public_listing_enabled = config.public_listing_enabled
