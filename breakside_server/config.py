"""
Configuration for the Breakside server.
"""
import os
import re
from typing import Dict, Optional
from pathlib import Path

# Data directory - can be overridden via environment variable
# Default to local 'data' directory for development
_default_data_dir = Path(__file__).parent.parent / "data"
DATA_DIR = Path(os.getenv("BREAKSIDE_DATA_DIR", str(_default_data_dir)))
GAMES_DIR = DATA_DIR / "games"
TEAMS_DIR = DATA_DIR / "teams"
PLAYERS_DIR = DATA_DIR / "players"
USERS_DIR = DATA_DIR / "users"
MEMBERSHIPS_DIR = DATA_DIR / "memberships"
INVITES_DIR = DATA_DIR / "invites"
SHARES_DIR = DATA_DIR / "shares"
SESSIONS_DIR = DATA_DIR / "sessions"
EVENTS_DIR = DATA_DIR / "events"
INDEX_FILE = DATA_DIR / "index.json"

# Ensure data directories exist (only if we have write permissions)
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    GAMES_DIR.mkdir(parents=True, exist_ok=True)
    TEAMS_DIR.mkdir(parents=True, exist_ok=True)
    PLAYERS_DIR.mkdir(parents=True, exist_ok=True)
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    MEMBERSHIPS_DIR.mkdir(parents=True, exist_ok=True)
    INVITES_DIR.mkdir(parents=True, exist_ok=True)
    SHARES_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
except (OSError, PermissionError):
    # Will be created when first entity is saved
    pass

# Server configuration
HOST = os.getenv("BREAKSIDE_HOST", "0.0.0.0")
PORT = int(os.getenv("BREAKSIDE_PORT", "8000"))
DEBUG = os.getenv("BREAKSIDE_DEBUG", "False").lower() == "true"

# =============================================================================
# Supabase Authentication
# =============================================================================
# Get these from your Supabase project: Settings -> API Keys / JWT Keys.
# Which ones a server needs is in ARCHITECTURE.md § Token verification.
SUPABASE_URL = os.getenv("SUPABASE_URL", "")  # e.g., "https://abcdefgh.supabase.co"
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")  # Public anon key (safe for client)
# Admin key for deleting an auth user (account deletion). SUPABASE_SECRET_KEY
# is a secret API key (sb_secret_...) and wins when both are set;
# SUPABASE_SERVICE_KEY is the legacy service_role JWT.
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")
# Legacy shared secret for token verification. Leave unset on a project whose
# tokens are signed with a public key: SUPABASE_URL is then all that is needed.
# The real secret is long; a value under 32 bytes (a placeholder, a pair of
# quotes) refuses the start, and a blank one counts as not set.
SUPABASE_JWT_SECRET = os.getenv("SUPABASE_JWT_SECRET", "")

# Legacy auth settings (kept for potential future use)
SECRET_KEY = os.getenv("BREAKSIDE_SECRET_KEY", "change-me-in-production")
JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_HOURS = 24 * 7  # 7 days

# CORS
ALLOWED_ORIGINS = os.getenv("BREAKSIDE_ALLOWED_ORIGINS", "*").split(",")


# A scheme, a host name of letters, digits, dots and hyphens, and maybe a port.
_APP_ORIGIN_RE = re.compile(
    r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")


def _app_origin(value: str) -> str:
    """``scheme://host[:port]`` of the site that serves the app.

    The server sends people there (invite and share links, and whoever asks
    it for the app itself), so a value it cannot use refuses the start
    instead of turning into a redirect to somewhere odd.
    """
    origin = value.strip().rstrip("/")
    if not _APP_ORIGIN_RE.fullmatch(origin):
        raise RuntimeError(
            "BREAKSIDE_APP_ORIGIN must be the scheme and host of the app's site, "
            "like https://www.example.org, with nothing after the host"
        )
    return origin


# Where the app itself is served: a static site of its own, at the root of
# its origin. Invite and share links are built on it, and the server sends
# anyone who asks it for the app there (routers/app_redirects.py). A local
# backend that should point at a local frontend sets it, for example
# BREAKSIDE_APP_ORIGIN=http://localhost:3000.
DEFAULT_APP_ORIGIN = "https://www.breakside.pro"


def _configured_app_origin(value: Optional[str]) -> str:
    """The setting as the environment gives it. One that is missing or left
    blank (``BREAKSIDE_APP_ORIGIN=``) is the default; anything else has to be
    usable."""
    if value is None or not value.strip():
        return DEFAULT_APP_ORIGIN
    return _app_origin(value)


APP_ORIGIN = _configured_app_origin(os.getenv("BREAKSIDE_APP_ORIGIN"))

# Git versioning (optional)
ENABLE_GIT_VERSIONING = os.getenv("BREAKSIDE_ENABLE_GIT_VERSIONING", "false").lower() == "true"

# =============================================================================
# Limits on what a client may send
# =============================================================================
# Every number below is one setting: change the default here, or set the
# environment variable for one server. They are read where they are used
# (``config.MAX_...``), so a test can change one for its own duration. A
# value that is not a whole number in range stops the server from starting.
#
# The rule they follow (document_checks.py): length is never a reason to
# refuse a document. A value over its limit is cut, and a field the server
# can do without is left out, because the app re-sends whole documents from
# its offline queue and gives up on one that keeps being refused. Only the
# nesting depth, the length of an ID, and a roster, a player record or an
# event record over its size are refused outright.

def _int_setting(name: str, default: int, minimum: int = 0,
                 maximum: Optional[int] = None) -> int:
    """A whole-number setting, read from the environment variable ``name``.

    Unset or blank is the default. Anything else has to be a whole number in
    range: a limit that was mistyped refuses the start instead of quietly
    becoming some other limit. The message names the variable and the range,
    and never repeats the value it was given.
    """
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    wanted = (f"a whole number of at least {minimum}" if maximum is None
              else f"a whole number from {minimum} to {maximum}")
    try:
        value = int(raw.strip())
    except ValueError:
        raise RuntimeError(f"{name} must be {wanted}") from None
    if value < minimum or (maximum is not None and value > maximum):
        raise RuntimeError(f"{name} must be {wanted}")
    return value


# How deeply a JSON document a client sends may be nested. A game as the app
# writes it is 8 levels deep (game > points > point > possessions >
# possession > events > event > a position).
MAX_JSON_DEPTH = _int_setting("BREAKSIDE_MAX_JSON_DEPTH", 32, minimum=1)
# Characters in an ID (game, team, player, event). An ID becomes a file or
# directory name, which a filesystem holds to 255 bytes; the app's own IDs
# are a name cut to 20 characters plus a suffix, and a game's ID is its date,
# both team names and a timestamp.
MAX_ID_CHARS = _int_setting("BREAKSIDE_MAX_ID_CHARS", 200, minimum=1)
# Characters in a name: a team, an opponent, a player, a nickname, an event,
# a signed-in user's display name. Longer ones are cut to this.
MAX_NAME_CHARS = _int_setting("BREAKSIDE_MAX_NAME_CHARS", 100, minimum=1)
# A team's symbol (the app makes them 4 characters).
MAX_SYMBOL_CHARS = _int_setting("BREAKSIDE_MAX_SYMBOL_CHARS", 8, minimum=1)
# A jersey number. The roster takes any text there once the coach confirms
# it, so this leaves room for more than digits.
MAX_JERSEY_CHARS = _int_setting("BREAKSIDE_MAX_JERSEY_CHARS", 20, minimum=1)
# A whole player record. The app's are a few hundred bytes.
MAX_PLAYER_BYTES = _int_setting("BREAKSIDE_MAX_PLAYER_BYTES", 16 * 1024, minimum=1024)
# A team's icon is an image inlined in the team document. The app keeps
# them under 256 KB of image, which is about 350,000 characters here.
MAX_ICON_CHARS = _int_setting("BREAKSIDE_MAX_ICON_CHARS", 400_000, minimum=1)
# A whole event record. The app's are a few thousand bytes; one with 500
# roster players, 100 pickup players, 200 games and 50 phases is some 64,000.
MAX_EVENT_BYTES = _int_setting("BREAKSIDE_MAX_EVENT_BYTES", 256 * 1024, minimum=1024)
# An event's phases ("Pool play", "Bracket"): how many, and how long each.
MAX_EVENT_PHASES = _int_setting("BREAKSIDE_MAX_EVENT_PHASES", 50, minimum=1)
MAX_PHASE_CHARS = _int_setting("BREAKSIDE_MAX_PHASE_CHARS", 40, minimum=1)
# Player IDs one game may put into the index of who played where: as many as
# a roster may hold. The rest of a longer list is left out of the index (the
# game itself is stored whole).
MAX_GAME_PLAYER_IDS = _int_setting("BREAKSIDE_MAX_GAME_PLAYER_IDS", 500, minimum=1)

# The team-icon fetcher (POST /api/proxy-image): the most it downloads, the
# most pixels it decodes, how long one errand may take from start to end,
# decoding included, and how many run at once (one more is told to try again
# in a moment; an account has one at a time). Each runs in a process of its
# own (image_errand.py), whose bound on memory follows from the pixels.
IMAGE_FETCH_MAX_BYTES = _int_setting("BREAKSIDE_IMAGE_FETCH_MAX_BYTES", 5 * 1024 * 1024, minimum=1)
IMAGE_MAX_PIXELS = _int_setting("BREAKSIDE_IMAGE_MAX_PIXELS", 16_000_000, minimum=1)
IMAGE_FETCH_SECONDS = _int_setting("BREAKSIDE_IMAGE_FETCH_SECONDS", 15, minimum=1)
IMAGE_FETCH_CONCURRENCY = _int_setting("BREAKSIDE_IMAGE_FETCH_CONCURRENCY", 2, minimum=1)

# =============================================================================
# How much an account or a team may make or use
# =============================================================================
# The rules are in quotas.py; ARCHITECTURE.md § How much an account or a team
# may make or use has the table and says what each number was sized from.
# Every number is one setting, and 0 switches that one limit off. They are
# sized so that coaching never meets one: the app's offline queue gives up on
# a write that a count keeps refusing, and holds everything back after one
# that an allowance refuses. So a limit on a route the queue writes to
# (a game, a team, a player, an event) has to be far above anything a coach, or
# one account that serves a whole league, does. Nothing is counted on a server
# that runs with authentication off: every request there is the same stand-in
# user.
#
# Counts: how many may exist at once. One over is answered 403.
#
# Teams one account coaches; asked when it creates one.
MAX_TEAMS_PER_USER = _int_setting("BREAKSIDE_MAX_TEAMS_PER_USER", 200, minimum=0)
# Events (tournaments, leagues) of one team.
MAX_EVENTS_PER_TEAM = _int_setting("BREAKSIDE_MAX_EVENTS_PER_TEAM", 200, minimum=0)
# Games of one team, scrimmages included.
MAX_GAMES_PER_TEAM = _int_setting("BREAKSIDE_MAX_GAMES_PER_TEAM", 5000, minimum=0)
# Share links of one game, or of one event, that work at the same time
# (revoked and expired ones do not count).
MAX_SHARE_LINKS_PER_TARGET = _int_setting("BREAKSIDE_MAX_SHARE_LINKS_PER_TARGET", 20, minimum=0)
# Invites of one team that can still be used.
MAX_OPEN_INVITES_PER_TEAM = _int_setting("BREAKSIDE_MAX_OPEN_INVITES_PER_TEAM", 200, minimum=0)
#
# Allowances: how much one account may do in a day (a UTC day) or a minute.
# Over it is answered 429 with Retry-After, the seconds until the day or
# minute ends.
#
# Teams created in a day: a league set up in one sitting is some 60.
NEW_TEAMS_PER_USER_PER_DAY = _int_setting("BREAKSIDE_NEW_TEAMS_PER_USER_PER_DAY", 100, minimum=0)
# Games started in a day. A scrimmage is two.
NEW_GAMES_PER_USER_PER_DAY = _int_setting("BREAKSIDE_NEW_GAMES_PER_USER_PER_DAY", 300, minimum=0)
# Bytes by which an account's saves may make the stored games grow in a day.
# Every sync stores a version of the whole game, and a game keeps its newest
# 200, so what a game leaves behind is 200 times its size at the end: 11 MB
# with every throw recorded, 35 MB for a long one with positions as well.
GAME_BYTES_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_GAME_BYTES_PER_USER_PER_DAY", 4 * 1024 * 1024 * 1024, minimum=0)
# Events created in a day.
NEW_EVENTS_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_NEW_EVENTS_PER_USER_PER_DAY", 100, minimum=0)
# Player records created in a day.
NEW_PLAYERS_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_NEW_PLAYERS_PER_USER_PER_DAY", 2000, minimum=0)
# Share links and invites created in a day, whatever became of them since.
NEW_SHARE_LINKS_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_NEW_SHARE_LINKS_PER_USER_PER_DAY", 200, minimum=0)
NEW_INVITES_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_NEW_INVITES_PER_USER_PER_DAY", 500, minimum=0)
# Pictures fetched for a team icon.
IMAGE_FETCHES_PER_USER_PER_MINUTE = _int_setting(
    "BREAKSIDE_IMAGE_FETCHES_PER_USER_PER_MINUTE", 20, minimum=0)
IMAGE_FETCHES_PER_USER_PER_DAY = _int_setting(
    "BREAKSIDE_IMAGE_FETCHES_PER_USER_PER_DAY", 200, minimum=0)
#
# And one for the whole server: free space, in bytes, that versions of games
# leave on the disk. With less than this free, a save stores the game but no
# version of it, and logs that; the losing copy of a conflict is still backed
# up, and no version can be restored. 0 switches it off.
KEEP_FREE_DISK_BYTES = _int_setting(
    "BREAKSIDE_KEEP_FREE_DISK_BYTES", 500 * 1024 * 1024, minimum=0)

# =============================================================================
# Feature flags
# =============================================================================
def auth_required() -> bool:
    """Single source of truth for whether the API enforces authentication.

    Defaults to TRUE (secure by default). The ONLY supported way to disable
    auth is to explicitly set ``BREAKSIDE_AUTH_REQUIRED=false`` — which local
    dev / agent tooling does (see ``scripts/dev-backend.sh``) and production
    never does.

    Read at call time (not frozen at import) so tests and dev servers can
    toggle the env var at runtime. Every per-request guard MUST call this
    rather than re-reading ``os.getenv`` with its own default — previously
    ``config.py`` defaulted ``false`` while the guards defaulted ``true``, so
    whether the API was open depended on which layer you looked at.
    """
    return os.getenv("BREAKSIDE_AUTH_REQUIRED", "true").lower() == "true"


# Backwards-compatible module constant, evaluated once at import. Prefer
# ``auth_required()`` for per-request checks so a runtime env change is seen.
AUTH_REQUIRED = auth_required()


def public_listing_enabled() -> bool:
    """Whether coaches can list a shared game on the breakside.pro landing
    page ("Happening on Breakside") and ``GET /api/public/games`` serves it.

    Defaults to FALSE and production leaves it there. Disabled 2026-09-07:
    any coach of any team could put a game — team name, opponent name, score
    — on the home page of the site, which is a defacement vector (a
    throwaway account plus a game named whatever you like). The share links
    themselves are unaffected; only the *listing* is gated. The code stays so
    the feature can return as an admin-only action for verified games (see
    TODO.md and ARCHITECTURE.md § Share Links). Set
    ``BREAKSIDE_PUBLIC_LISTING=true`` to turn it on for a local backend or a
    test. Read at call time, like ``auth_required()``.
    """
    return os.getenv("BREAKSIDE_PUBLIC_LISTING", "false").lower() == "true"


# =============================================================================
# AI Narration (speech-to-events)
# =============================================================================
# OpenAI is used for the fast pass (Realtime API ephemeral tokens + streaming
# ASR / function-calling). Anthropic is used for the optional slow pass that
# reviews the full transcript and issues corrections. If ANTHROPIC_API_KEY is
# empty, the slow pass is skipped and all provisional events are confirmed.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
NARRATION_SLOW_MODEL = os.getenv("NARRATION_SLOW_MODEL", "claude-haiku-4-5")

# -----------------------------------------------------------------------------
# What one narration request may carry
# -----------------------------------------------------------------------------
# Every field of a narration request is pasted into a prompt for a metered
# model, so every field has a bound, and so has the prompt they add up to. A
# request over a bound is refused (422 for a field, 413 for the prompt as a
# whole); nothing is cut to fit, so a client that overruns one shows up as an
# error instead of as a quietly shortened answer. The request models read
# these when the server starts (narration_limits.py), so a changed value
# takes a restart. ARCHITECTURE.md § Narration limits has the table.
#
# The words the coach spoke. One possession, or one called line, is a few
# hundred characters.
NARRATION_MAX_TRANSCRIPT_CHARS = _int_setting("NARRATION_MAX_TRANSCRIPT_CHARS", 8000, minimum=1)
# Players in a request: the line on the field or the active roster (events,
# lineups), and everyone the squad picker lists (squads).
NARRATION_MAX_ROSTER_PLAYERS = _int_setting("NARRATION_MAX_ROSTER_PLAYERS", 40, minimum=1)
NARRATION_MAX_SQUAD_ROSTER_PLAYERS = _int_setting(
    "NARRATION_MAX_SQUAD_ROSTER_PLAYERS", 60, minimum=1)
# A player's name or nickname, wherever a request names a player: on the
# roster, in the previous lineup, in the current selection, on a squad. A
# lineup or squads request carries the whole roster, so one player over a
# bound stops both for the team: this one and the next are far past any real
# name and number, and leave room for a remark typed into the field.
NARRATION_MAX_NAME_CHARS = _int_setting("NARRATION_MAX_NAME_CHARS", 100, minimum=1)
# A jersey number as the roster holds it ("7", "00", "12/21").
NARRATION_MAX_NUMBER_CHARS = _int_setting("NARRATION_MAX_NUMBER_CHARS", 20, minimum=1)
# What the coach calls a squad. The picker's own field stops at 20.
NARRATION_MAX_SQUAD_NAME_CHARS = _int_setting("NARRATION_MAX_SQUAD_NAME_CHARS", 40, minimum=1)
# Events the live pass already recorded for the possession under review, and
# what each may say: an id and a type, and a one-line summary.
NARRATION_MAX_PROVISIONAL_EVENTS = _int_setting("NARRATION_MAX_PROVISIONAL_EVENTS", 100)
NARRATION_MAX_EVENT_REF_CHARS = _int_setting("NARRATION_MAX_EVENT_REF_CHARS", 64, minimum=1)
NARRATION_MAX_EVENT_SUMMARY_CHARS = _int_setting(
    "NARRATION_MAX_EVENT_SUMMARY_CHARS", 300, minimum=1)
# The whole prompt, in bytes of UTF-8, counted after it is built and before
# it is sent. Bytes and not characters: what a model charges for follows the
# bytes of a text more closely than its characters. The fixed instructions
# are about 10,000 bytes of it and a real request adds a few hundred, so this
# leaves room for the longest transcript on top of a full roster; fields that
# are each inside their own bound can still add up to more, and that request
# is refused too.
NARRATION_MAX_PROMPT_BYTES = _int_setting("NARRATION_MAX_PROMPT_BYTES", 32768, minimum=1)
# What the server does with one reply of the model. A name in a reply that
# is not on the roster as written is compared with every name, every word of
# a name and every nickname on it, to find the one player it most likely is.
# How many names a reply holds and how long they are is the model's doing,
# not the coach's, so that comparing is bounded per request, two ways. A
# reply that asks for more than either is answered as a failed model call,
# and nothing is applied.
#
# The first is a count of what is compared with what: characters times
# characters (each side counted as eight at least), summed. A recording with
# a few misheard names on a roster of sixteen comes to between 30,000 and
# 40,000; twenty two-word names that were all misheard, on the largest roster
# a request may carry, to between 2,000,000 and 2,500,000.
NARRATION_MAX_NAME_SEARCH_WORK = _int_setting(
    "NARRATION_MAX_NAME_SEARCH_WORK", 3_000_000, minimum=1)
# The second is processor time, in milliseconds, because the count does not
# say how long the comparing takes: a unit of it costs about ten times as
# much for names that repeat a letter or two as for ordinary ones. The
# heaviest honest request that fits the count (twenty-eight such misheard
# names) takes about 150 milliseconds on the laptop it was measured on, so
# this is ten times that: room for a machine several times slower.
NARRATION_MAX_NAME_SEARCH_MS = _int_setting("NARRATION_MAX_NAME_SEARCH_MS", 1500, minimum=1)
# How many replies are worked out at once, for all users together. Each one
# holds a worker thread, and the rest of the API saves its files in the same
# pool of them; one that has to wait for its turn holds none.
NARRATION_DERIVATIONS_AT_ONCE = _int_setting("NARRATION_DERIVATIONS_AT_ONCE", 2, minimum=1)

# -----------------------------------------------------------------------------
# How many narration requests reach a provider
# -----------------------------------------------------------------------------
# Counted in memory by narration_limits.py, which reads these on every
# request. Past a limit the route answers 429 with a fixed sentence and sends
# nothing to the provider. A day is a UTC day and a minute a clock minute. A
# limit of 0 turns that kind of request off, and the sentence says so.
#
# How the defaults were sized: the app makes one speech-token request and at
# most one model call per recording. A coach who narrates every line (two
# recordings a point, allowing a second try) and every point (four more a
# point, one for each stretch of play) makes six of each a point; a hundred
# points, four long games, is a full tournament day: about 600 model calls
# and 600 speech tokens for that coach, and twice that for a team with two
# such coaches. The busiest minute a person can manage is some ten
# recordings. One account's day is that day with a third to spare; the day of
# all users is more than twice what the team makes.
#
# Model calls: POST /api/narration/finalize, /lineup and /squads together.
NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE = _int_setting(
    "NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE", 30)
NARRATION_MODEL_CALLS_PER_USER_PER_DAY = _int_setting(
    "NARRATION_MODEL_CALLS_PER_USER_PER_DAY", 800)
# The ceiling for all users together. When it is reached, narration is
# closed for the rest of that UTC day: the model routes refuse, and so does the
# speech-token route, so that nobody records what could not be worked out.
# 0 closes narration's model side without touching a key.
NARRATION_MODEL_CALLS_PER_DAY = _int_setting("NARRATION_MODEL_CALLS_PER_DAY", 3000)
#
# Speech tokens: POST /api/narration/token. A recording takes one before it
# makes its model call, and a recording that is stopped at once, or hears
# nothing, takes one and makes no model call: so these are no tighter than
# the limits above, and a little wider. All users together again fail
# closed, and 0 closes the speech side.
NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE = _int_setting(
    "NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE", 30)
NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY = _int_setting(
    "NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY", 900)
NARRATION_SPEECH_TOKENS_PER_DAY = _int_setting("NARRATION_SPEECH_TOKENS_PER_DAY", 4000)


def _speech_token_seconds(name: str = "NARRATION_SPEECH_TOKEN_SECONDS", default: int = 30) -> int:
    """The one whole-number setting whose range has a gap: 0, or 10 to 7200."""
    try:
        seconds = _int_setting(name, default, minimum=0, maximum=7200)
        if seconds == 0 or seconds >= 10:
            return seconds
    except RuntimeError:
        pass
    raise RuntimeError(f"{name} must be 0 or a whole number from 10 to 7200")


# How long a minted speech token can open a session at the provider, in
# seconds, counted from when it was made. The app opens its session as soon
# as it has the token and gives up on the connection after ten seconds, so
# half a minute is ample. The provider takes 10 to 7200, and uses 600 when it
# is told nothing, which is what 0 here does. A session that has started runs
# on after its token has run out.
NARRATION_SPEECH_TOKEN_SECONDS = _speech_token_seconds()

# =============================================================================
# Team mailing lists (Comms Phase 0 — see TODO.Comms.md)
# =============================================================================
# Lists live at ``<local>@MAIL_DOMAIN`` (``parents-<slug>@team.breakside.pro``).
# Inbound mail arrives via SES receiving → S3 (raw MIME) → SNS → SQS; the app
# long-polls the queue (mail/inbound.py). Outbound goes through SES. None of
# the AWS identifiers are defaults here: this repo is public, and they belong
# in /etc/breakside/env on the box (recorded in the private ops repo).
MAIL_DOMAIN = os.getenv("BREAKSIDE_MAIL_DOMAIN", "team.breakside.pro")
# Phase 0.5 (TODO.Comms.md): with a base domain set, the relay also answers
# at ``<local>@<slug>.<base>`` (``parents@cudo.breakside.pro``,
# ``team@cudo.breakside.pro``, ``alice@cudo.breakside.pro``) and at
# ``<slug>@<base>`` — the DNS side is a wildcard MX on the base domain and
# the base domain verified in SES. Empty (the default) means the list domain
# above is the only one, as for a self-hoster with a single ``team.``
# subdomain. The legacy local parts (``parents-cudo``) stay the internal
# key in every log and quarantine record whatever the spelling used.
MAIL_BASE_DOMAIN = os.getenv("BREAKSIDE_MAIL_BASE_DOMAIN", "").strip().lower().rstrip(".")
# Which spelling the app shows and the relay sends From: ``list``
# (``parents-cudo@team.breakside.pro``) or ``subdomain``
# (``parents@cudo.<base>``; needs the base identity verified for sending).
# Both spellings are always accepted inbound once a base domain is set.
MAIL_ADDRESS_STYLE = os.getenv("BREAKSIDE_MAIL_ADDRESS_STYLE", "list").strip().lower() or "list"
# System forwards at the base domain, ``local=address`` pairs separated by
# commas: ``help=you@example.org,postmaster=you@example.org``. Open to any
# sender (that is the point of a help address), relayed to the one address
# with the author in Reply-To; the real values live in the box's env. The
# ``help`` target also receives the app's in-app feedback (mail/feedback.py);
# without one, POST /api/feedback answers 503 and the app offers email.
MAIL_FORWARDS = os.getenv("BREAKSIDE_MAIL_FORWARDS", "")
# ``ses`` in production, ``file`` for local development and tests (writes each
# outbound message as .eml into MAIL_OUTBOX_DIR), ``none`` to log and discard.
MAIL_TRANSPORT = os.getenv("BREAKSIDE_MAIL_TRANSPORT", "none")
MAIL_REGION = os.getenv("BREAKSIDE_MAIL_REGION", "us-east-1")
MAIL_INBOUND_BUCKET = os.getenv("BREAKSIDE_MAIL_INBOUND_BUCKET", "")
MAIL_QUEUE_URL = os.getenv("BREAKSIDE_MAIL_QUEUE_URL", "")
MAIL_CONFIGURATION_SET = os.getenv("BREAKSIDE_MAIL_CONFIGURATION_SET", "")
# Where the PWA lives; quarantine notices link here. The app root, not
# ``/app/``: that path is not a route on the S3/CloudFront deployment (its
# 404 fallback serves an index.html whose relative assets then 404 too), see
# docs/dev-notes/password-change.md § Things that bit.
MAIL_APP_URL = os.getenv("BREAKSIDE_MAIL_APP_URL", "https://www.breakside.pro/")
MAIL_DIR = DATA_DIR / "mail"
MAIL_OUTBOX_DIR = Path(os.getenv("BREAKSIDE_MAIL_OUTBOX_DIR", str(MAIL_DIR / "_outbox")))


def mail_forwards() -> Dict[str, str]:
    """``{local: address}`` parsed from ``MAIL_FORWARDS``; malformed pairs are
    skipped. Reads the module attribute so a test can patch it."""
    out: Dict[str, str] = {}
    for pair in (MAIL_FORWARDS or "").split(","):
        local, sep, target = pair.partition("=")
        local, target = local.strip().lower(), target.strip().lower()
        if sep and local and "@" in target:
            out[local] = target
    return out


def mail_inbound_enabled() -> bool:
    """Whether the SQS poller should run: SES transport plus a queue URL.

    Read at call time so a dev backend or a test can flip it without a
    restart, same as ``auth_required()``.
    """
    return (
        os.getenv("BREAKSIDE_MAIL_TRANSPORT", "none") == "ses"
        and bool(os.getenv("BREAKSIDE_MAIL_QUEUE_URL", ""))
    )


def _choice_setting(name: str, default: str, *others: str) -> str:
    """A setting that is one of a few words. Unset or blank is the default;
    a word that is none of them refuses the start, as ``_int_setting`` does
    for a number."""
    value = os.getenv(name, "").strip().lower() or default
    if value not in (default, *others):
        raise RuntimeError(f"{name} must be {' or '.join((default, *others))}")
    return value


# ----- Limits and rules for team mail (mail/limits.py, mail/policy.py) -----
# Each is one setting, and 0 switches a limit off. The defaults are several
# times what a large youth team was seen to need in a busy week, so a team in
# ordinary use does not meet them. A message that would pass a sending limit
# is held for the coaches, not lost, and can be delivered from the app once
# there is room again.
#
# What a list post needs before it is relayed in its sender's name. ``hold``:
# the receiving service's checks must tie the message to the address in its
# From line (policy.sender_check); a known sender's message that they tie to
# nothing is held for review. ``relay``: such a message is relayed, as it was
# before; only one the checks speak against is held.
MAIL_UNVERIFIED_SENDERS = _choice_setting("BREAKSIDE_MAIL_UNVERIFIED_SENDERS", "hold", "relay")
# Some senders' mail is never tied to them: their domain has no such checks.
# With ``hold``, such a message goes out all the same once this many before
# it, one after the other, were like it and went out on the team's lists
# (coaches delivered them, or it was before there was this rule). With 0
# every one of them is held.
MAIL_UNVERIFIED_IN_A_ROW = _int_setting("BREAKSIDE_MAIL_UNVERIFIED_IN_A_ROW", 3)
# Whether a coach may deliver a held message that the receiving service's
# checks speak against (held as a possible spoof). ``allow``: yes, the coach
# has looked at it. ``refuse``: no, such a message can only be discarded.
MAIL_RELEASE_FAILED_CHECKS = _choice_setting("BREAKSIDE_MAIL_RELEASE_FAILED_CHECKS", "allow", "refuse")
# Addresses one team's lists may send to in an hour and in a day, counting
# every recipient of every relayed message, and for all teams together in a
# day (the last is the guard on the mail provider's own daily quota).
MAIL_TEAM_HOURLY_RECIPIENTS = _int_setting("BREAKSIDE_MAIL_TEAM_HOURLY_RECIPIENTS", 1500)
MAIL_TEAM_DAILY_RECIPIENTS = _int_setting("BREAKSIDE_MAIL_TEAM_DAILY_RECIPIENTS", 5000)
MAIL_SERVER_DAILY_RECIPIENTS = _int_setting("BREAKSIDE_MAIL_SERVER_DAILY_RECIPIENTS", 20000)
# What a team may send to in a day whatever all teams together have sent, so
# that a few busy teams do not use up the day of every other. It is for a
# team that set its lists up at least MAIL_TEAM_RESERVED_AFTER_DAYS ago. With
# 0 the limit for all teams together stops every team alike.
MAIL_TEAM_RESERVED_DAILY = _int_setting("BREAKSIDE_MAIL_TEAM_RESERVED_DAILY", 1000)
MAIL_TEAM_RESERVED_AFTER_DAYS = _int_setting("BREAKSIDE_MAIL_TEAM_RESERVED_AFTER_DAYS", 7)
# Messages one sender may have relayed to one team's lists in an hour (a
# message to several lists at once counts once).
MAIL_SENDER_HOURLY_MESSAGES = _int_setting("BREAKSIDE_MAIL_SENDER_HOURLY_MESSAGES", 30)
# Test messages (the button in Email Lists): per coach and for the whole
# server, in an hour.
MAIL_TEST_PER_USER_HOURLY = _int_setting("BREAKSIDE_MAIL_TEST_PER_USER_HOURLY", 5)
MAIL_TEST_SERVER_HOURLY = _int_setting("BREAKSIDE_MAIL_TEST_SERVER_HOURLY", 30)
# How much one team's directory may hold.
MAIL_MAX_CONTACTS = _int_setting("BREAKSIDE_MAIL_MAX_CONTACTS", 300)
MAIL_MAX_ADDRESSES_PER_CONTACT = _int_setting("BREAKSIDE_MAIL_MAX_ADDRESSES_PER_CONTACT", 5)
MAIL_MAX_EVENTS = _int_setting("BREAKSIDE_MAIL_MAX_EVENTS", 30)
MAIL_MAX_EVENT_CONTACTS = _int_setting("BREAKSIDE_MAIL_MAX_EVENT_CONTACTS", 100)
# And in kilobytes, whatever is in it: it is read whole for every message.
# Full to all of the above, with ordinary names and addresses, it is a third
# of this.
MAIL_MAX_DIRECTORY_KB = _int_setting("BREAKSIDE_MAIL_MAX_DIRECTORY_KB", 4096)
# Held mail one team may have waiting for review: how many messages and how
# many megabytes. Past either, a new one takes the place of the oldest from
# whoever takes up most of the room, and of a sender in the directory last of
# all (policy.gives_way). The activity log names what was discarded, and the
# coaches are told once a day.
MAIL_MAX_HELD_MESSAGES = _int_setting("BREAKSIDE_MAIL_MAX_HELD_MESSAGES", 500)
MAIL_MAX_HELD_MB = _int_setting("BREAKSIDE_MAIL_MAX_HELD_MB", 100)
# The same for all teams together, in megabytes: the guard on the data disk.
# A team may hold MAIL_HELD_MB_RESERVED megabytes whatever the others hold.
MAIL_MAX_HELD_MB_SERVER = _int_setting("BREAKSIDE_MAIL_MAX_HELD_MB_SERVER", 2000)
MAIL_HELD_MB_RESERVED = _int_setting("BREAKSIDE_MAIL_HELD_MB_RESERVED", 5)
# Lines one team's activity log takes in a day for messages that did not go
# out (held, or dropped: a loop, an automatic reply, spam), for each of three
# kinds of sender on its own (policy.sender_standing), so that what strangers
# send takes no line from anybody else. Past it such a message leaves a line
# in the server's journal only; one that is held is held all the same.
MAIL_MAX_UNSENT_ROWS_DAILY = _int_setting("BREAKSIDE_MAIL_MAX_UNSENT_ROWS_DAILY", 500)
