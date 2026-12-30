"""Shared pytest configuration for the backend test suite."""

import os
import tempfile

import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live_llm: calls live LLM APIs (slow, non-deterministic, costs money). "
        "Skipped by default; opt in with NARRATION_LIVE_TESTS=1.",
    )

    # The run has a data directory of its own, gone when it ends. The server
    # takes its directory from the environment when ``config`` is imported,
    # and no test module is imported before this. Most fixtures then name a
    # directory for the storage they are about; whatever a test reaches beside
    # that is here and not in the checkout's data/. (Storing a game that is
    # new to the server, for one, looks for share links under its ID.)
    directory = tempfile.TemporaryDirectory(prefix="breakside-tests-")
    config.add_cleanup(directory.cleanup)
    os.environ["BREAKSIDE_DATA_DIR"] = directory.name


@pytest.fixture(autouse=True)
def no_supabase_network(monkeypatch):
    """No test reaches a real Supabase project.

    With ``SUPABASE_URL`` set the server fetches the project's public signing
    keys from it (``auth/signing_keys.py``), and a developer's shell may well
    export the real one. So every test starts with no project URL, with
    nothing in the key module's memory, and with a transport that refuses to
    open a connection, and with no place for the copy of the key set that the
    server keeps on disk. Tests of the key set put a fake endpoint in its
    place and name a file of their own (``test_signing_keys.py``).
    """
    import httpx

    import config
    from auth import signing_keys

    class NoNetwork(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise RuntimeError(
                "tests do not contact Supabase: give this test a fake key endpoint"
            )

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    monkeypatch.setattr(signing_keys, "_transport", NoNetwork())
    # The key set is also kept as a file in the data directory. No test
    # writes or reads one unless it names a place for it itself.
    monkeypatch.setattr(signing_keys, "_saved_file", lambda: None)
    signing_keys.reset()
    yield
    signing_keys.reset()


@pytest.fixture(autouse=True)
def no_narration_provider_network(request, monkeypatch):
    """No test reaches a speech or model provider.

    A developer's shell may well export the real keys, and a narration route
    whose provider call a test forgot to replace would then spend them. So
    the two places a provider request goes out on (``narration._transport``
    and ``narration_common._transport``) start every test as a transport
    that refuses to open a connection. A test of what is sent to a provider
    puts a fake one in its place.

    The evaluations marked ``live_llm`` are the one exception: they exist to
    make those calls, and skip themselves unless ``NARRATION_LIVE_TESTS=1``
    asks for them. Every other test in a run with that flag is still kept
    from the providers.
    """
    import httpx

    import narration
    import narration_common

    if request.node.get_closest_marker("live_llm") is not None:
        yield
        return

    class NoNetwork(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise RuntimeError(
                "tests do not contact a narration provider: give this test a fake transport"
            )

    monkeypatch.setattr(narration, "_transport", NoNetwork())
    monkeypatch.setattr(narration_common, "_transport", NoNetwork())
    yield


@pytest.fixture(autouse=True)
def fresh_narration_budgets():
    """Every test starts with nothing counted against narration's budgets.

    The counts are kept in memory for the life of the process
    (``narration_limits.py``), and the whole suite is one process acting as
    the same few users: without this, a test's requests would be refused
    because of the tests that ran before it in the same minute.
    """
    import narration_limits

    narration_limits.reset()
    yield
    narration_limits.reset()


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    """An empty data directory that every storage module writes to.

    Storage modules copy their directory constants at import time (see
    ``storage/_config.py``), so patching ``config`` alone would let writes
    land in the repository's real ``data/``. This patches ``config`` and every
    module-level copy: the entity directories, the three ``_index.json``
    files, the cross-entity index, the erasure deny-list and the mail
    directory. Nothing is seeded; the test builds what it needs.

    Returns the directory.
    """
    import config
    from storage import (
        event_storage, game_storage, index_storage, invite_storage,
        mail_storage, membership_storage, player_storage, share_storage,
        team_storage, tombstones, user_storage,
    )

    directories = {
        "GAMES_DIR": tmp_path / "games",
        "TEAMS_DIR": tmp_path / "teams",
        "PLAYERS_DIR": tmp_path / "players",
        "USERS_DIR": tmp_path / "users",
        "MEMBERSHIPS_DIR": tmp_path / "memberships",
        "INVITES_DIR": tmp_path / "invites",
        "SHARES_DIR": tmp_path / "shares",
        "SESSIONS_DIR": tmp_path / "sessions",
        "EVENTS_DIR": tmp_path / "events",
        "MAIL_DIR": tmp_path / "mail",
    }
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "INDEX_FILE", tmp_path / "index.json")
    # Versions of games are stored however full the machine's own disk is.
    monkeypatch.setattr(config, "KEEP_FREE_DISK_BYTES", 0)
    for name, path in directories.items():
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, name, path)

    for module, name, key in [
        (game_storage, "GAMES_DIR", "GAMES_DIR"),
        (team_storage, "TEAMS_DIR", "TEAMS_DIR"),
        (player_storage, "PLAYERS_DIR", "PLAYERS_DIR"),
        (user_storage, "USERS_DIR", "USERS_DIR"),
        (membership_storage, "MEMBERSHIPS_DIR", "MEMBERSHIPS_DIR"),
        (invite_storage, "INVITES_DIR", "INVITES_DIR"),
        (share_storage, "SHARES_DIR", "SHARES_DIR"),
        (event_storage, "EVENTS_DIR", "EVENTS_DIR"),
        (mail_storage, "MAIL_DIR", "MAIL_DIR"),
        (index_storage, "GAMES_DIR", "GAMES_DIR"),
        (index_storage, "TEAMS_DIR", "TEAMS_DIR"),
        (index_storage, "PLAYERS_DIR", "PLAYERS_DIR"),
    ]:
        monkeypatch.setattr(module, name, directories[key])

    monkeypatch.setattr(membership_storage, "INDEX_FILE",
                        directories["MEMBERSHIPS_DIR"] / "_index.json")
    monkeypatch.setattr(invite_storage, "INDEX_FILE",
                        directories["INVITES_DIR"] / "_index.json")
    monkeypatch.setattr(share_storage, "INDEX_FILE",
                        directories["SHARES_DIR"] / "_index.json")
    monkeypatch.setattr(index_storage, "INDEX_FILE", tmp_path / "index.json")
    monkeypatch.setattr(tombstones, "ERASED_FILE", tmp_path / "erased.json")

    yield tmp_path

    from main import app
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def fresh_quotas():
    """Every test starts with nothing counted against a day's or a minute's
    allowance.

    The counts are kept in memory for the life of the process (``quotas.py``),
    and the whole suite is one process acting as the same few users and
    teams: without this, a test would be refused because of what the tests
    before it created.
    """
    import quotas

    quotas.clear_all()
    yield
    quotas.clear_all()


def act_as(user):
    """Make every request of the test come from ``user`` (None: signed out)."""
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    from fastapi import HTTPException

    if user is None:
        def _refuse():
            raise HTTPException(status_code=401, detail="Not authenticated")
        app.dependency_overrides[get_current_user] = _refuse
        app.dependency_overrides[get_optional_user] = lambda: None
        return
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user


# Users the narration authorization tests act as. Only NARRATION_COACH holds
# coach membership on the team that owns NARRATION_GAME_ID.
NARRATION_COACH = {"id": "narr-coach", "email": "narr-coach@test", "role": "authenticated"}
NARRATION_OTHER_COACH = {"id": "narr-other", "email": "narr-other@test", "role": "authenticated"}
NARRATION_VIEWER = {"id": "narr-viewer", "email": "narr-viewer@test", "role": "authenticated"}
NARRATION_OUTSIDER = {"id": "narr-outsider", "email": "narr-out@test", "role": "authenticated"}

# The seeded game. Real game ids look like this, and the value has to satisfy
# validate_id() — narration bodies now carry it into a filesystem lookup.
NARRATION_GAME_ID = "2026-08-24_Narration-Team_vs_Other-Team_1"


@pytest.fixture
def narration_data(tmp_path):
    """Isolated data dir seeded for the narration authorization tests.

    Storage modules snapshot their dir constants at import time (see
    ``storage/_config.py``), so patching ``config.*`` alone would let writes
    land in the repo's real ``data/`` — patch both, and restore on teardown.
    Same shape as the fixtures in ``test_api.py`` / ``test_security.py``.

    Seeds the three positions the narration routes have to tell apart:
    a coach of the game's team, a coach of an *unrelated* team, and a viewer
    on the game's team. ``narr-outsider`` is seeded with nothing at all.

    Yields a dict with ``game_id``, ``team_id`` and ``other_team_id``.
    """
    import config
    from storage import (
        game_storage, team_storage, player_storage, user_storage,
        membership_storage, index_storage,
    )

    patches = [
        (config, "DATA_DIR", tmp_path),
        (config, "GAMES_DIR", tmp_path / "games"),
        (config, "TEAMS_DIR", tmp_path / "teams"),
        (config, "PLAYERS_DIR", tmp_path / "players"),
        (config, "USERS_DIR", tmp_path / "users"),
        (config, "MEMBERSHIPS_DIR", tmp_path / "memberships"),
        (config, "INDEX_FILE", tmp_path / "index.json"),
        (game_storage, "GAMES_DIR", tmp_path / "games"),
        (team_storage, "TEAMS_DIR", tmp_path / "teams"),
        (player_storage, "PLAYERS_DIR", tmp_path / "players"),
        (user_storage, "USERS_DIR", tmp_path / "users"),
        (membership_storage, "MEMBERSHIPS_DIR", tmp_path / "memberships"),
        (membership_storage, "INDEX_FILE", tmp_path / "memberships" / "_index.json"),
        (index_storage, "INDEX_FILE", tmp_path / "index.json"),
        (index_storage, "GAMES_DIR", tmp_path / "games"),
        (index_storage, "TEAMS_DIR", tmp_path / "teams"),
        (index_storage, "PLAYERS_DIR", tmp_path / "players"),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        if name.endswith("_DIR"):
            value.mkdir(parents=True, exist_ok=True)
        setattr(mod, name, value)

    team_id = team_storage.save_team({"name": "Narration Team"})
    other_team_id = team_storage.save_team({"name": "Other Team"})
    game_id = NARRATION_GAME_ID
    game_storage.save_game_version(game_id, {"id": game_id, "teamId": team_id})

    membership_storage.create_membership(team_id, NARRATION_COACH["id"], "coach")
    membership_storage.create_membership(team_id, NARRATION_VIEWER["id"], "viewer")
    membership_storage.create_membership(other_team_id, NARRATION_OTHER_COACH["id"], "coach")
    index_storage.rebuild_index()

    yield {"game_id": game_id, "team_id": team_id, "other_team_id": other_team_id}

    from main import app
    app.dependency_overrides.clear()
    for mod, name, original in saved:
        setattr(mod, name, original)


@pytest.fixture(autouse=True)
def fresh_mail_counts():
    """No test starts with another test's mail counts.

    How much mail a team has sent, how many notices its coaches have had
    and how many dropped messages its log has taken are counted in memory
    (``mail/limits.py``, ``mail/relay.py``), and the sending counts are
    filled from the data directory when first asked for. The relay also
    remembers the forwards it has made and the sends it could not write
    down. Each test starts and ends with none of it.
    """
    from mail import limits, relay

    def forget():
        limits.reset()
        relay._notify_times.clear()
        relay._unannounced.clear()
        relay._told_full.clear()
        relay._unsent_rows.clear()
        relay._forwarded.clear()
        relay._unrecorded.clear()

    forget()
    yield
    forget()
