# Breakside Server

FastAPI backend for the Breakside ultimate frisbee statistics tracker.

## Features

- **Cloud Storage** - Sync games, teams, and players to the server
- **Automatic Versioning** - Every sync creates a timestamped backup
- **Offline-First** - PWA works fully offline, syncs when connected
- **Human-Readable Data** - All data stored as JSON files
- **Fast Sync** - ~25-50ms for typical game sync

## Quick Start

### Local Development

```bash
cd breakside_server
pip install -r requirements.txt
python main.py
```

Server runs at http://localhost:8000

`requirements.txt` gives the lowest version of each package and takes
whatever is newest that day. The exact set a server runs, and how to build it
on your own machine, is under [Installing the packages](#installing-the-packages).

### API Documentation

The interactive docs are development-only — they are served only when
`BREAKSIDE_DEBUG=true`, and return 404 otherwise (production must not publish
a map of every endpoint). Start the server with the flag to use them:

```bash
BREAKSIDE_DEBUG=true python main.py
```

- Swagger UI: http://localhost:8000/docs
- ReDoc: http://localhost:8000/redoc
- OpenAPI schema: http://localhost:8000/openapi.json

## Configuration

Set via environment variables or in `.env` file:

| Variable | Default | Description |
|----------|---------|-------------|
| `BREAKSIDE_DATA_DIR` | `/data` | Where game data is stored |
| `BREAKSIDE_HOST` | `0.0.0.0` | Server bind address |
| `BREAKSIDE_PORT` | `8000` | Server port |
| `BREAKSIDE_DEBUG` | `false` | Enable debug mode |
| `BREAKSIDE_ALLOWED_ORIGINS` | `*` | CORS allowed origins |
| `BREAKSIDE_APP_ORIGIN` | `https://www.breakside.pro` | Scheme and host of the site that serves the app. Invite and share links are built on it, and the server redirects there instead of serving the app itself (ARCHITECTURE.md § URL Structure) |
| `BREAKSIDE_MAIL_TRANSPORT` | `none` | Team mailing lists: `ses`, `file` (outbox dir, for dev/tests) or `none` |
| `BREAKSIDE_MAIL_DOMAIN` | `team.breakside.pro` | Domain the list addresses live at (`parents-<slug>@`) |
| `BREAKSIDE_MAIL_BASE_DOMAIN` | | Also answer at `<list>@<slug>.<base>` and `<slug>@<base>` (needs a wildcard MX and the base verified in SES); empty = list domain only |
| `BREAKSIDE_MAIL_ADDRESS_STYLE` | `list` | Spelling shown and sent From: `list` (`parents-cudo@team.…`) or `subdomain` (`parents@cudo.<base>`) |
| `BREAKSIDE_MAIL_FORWARDS` | | Open forwards at the base domain, `help=you@example.org,postmaster=you@example.org` |
| `BREAKSIDE_MAIL_QUEUE_URL` | | SQS queue fed by SES receiving; the inbound poller runs only when set (with `ses`) |
| `BREAKSIDE_MAIL_INBOUND_BUCKET` | | S3 bucket SES stores received mail in |
| `BREAKSIDE_MAIL_CONFIGURATION_SET` | | SES configuration set stamped on every send (reject events; bounces and complaints arrive as identity notifications) |
| `BREAKSIDE_MAIL_REGION` | `us-east-1` | AWS region for SES/S3/SQS |

These were prefixed `ULTISTATS_` until the project settled on its name
(renamed 2026-09-03). `config.py` accepted both for one release; that
fallback is gone, so an environment still setting an `ULTISTATS_` name gets
the *default* rather than its configured value — silently, since an unset
`BREAKSIDE_DATA_DIR` falls back to a relative path and the API comes up
healthy on an empty dataset.

## API Overview

### Games
- `POST /api/games/{id}/sync` - Save/update a game
- `GET /api/games/{id}` - Get a game
- `GET /api/games` - List all games
- `DELETE /api/games/{id}` - Delete a game, with its version backups and its share links

### Teams & Players
- `POST /api/teams/{id}/sync` - Save/update a team
- `POST /api/players/{id}/sync` - Save/update a player
- `GET /api/teams`, `GET /api/players` - List all

### Utilities
- `GET /health` - Health check. 200 while the server is up; 503 when its configuration lets it verify no sign-in token at all (ARCHITECTURE.md § Token verification)
- `POST /api/index/rebuild` - Rebuild search index

## Testing

```bash
# Health check
curl http://localhost:8000/health

# List games
curl http://localhost:8000/api/games

# Sync a game
curl -X POST http://localhost:8000/api/games/test-game/sync \
  -H "Content-Type: application/json" \
  -d '{"team": "My Team", "opponent": "Other Team"}'
```

## Installing the packages

There are two lists.

- `requirements.txt` names what the code needs, each with a lowest version
  and no highest. It is for development, and it includes what only the tests
  use.
- `requirements.lock` is the exact set a server runs: one version of every
  package, and under each the SHA-256 of every wheel PyPI has for that
  version (all platforms, no source archive). Install a server from this
  file. The head of the file tells how the set came about.

### Why the hashes

pip is told `--require-hashes`. It then installs a downloaded file only if
its SHA-256 is one of those in the lock, so a file that was changed or
swapped after the lock was written is refused, whoever serves it. With
`--only-binary :all:` pip takes no source archive, so nothing is built (and
no build script is run) on the machine. With `--no-deps` it installs what the
lock lists and nothing a package asks for besides; `pip check` says
afterwards whether the set fits together.

Two things the hashes do not do. A package that is already installed at the
version the lock names is left as it is: pip compares versions and does not
look at the installed files again. And pip itself is not in the lock: it is
the program that does the checking, and it is upgraded on its own.

### In a venv of your own

For running the test suite on the server's exact set, on Python 3.12:

```bash
python3.12 -m venv .venv-lock          # .venv*/ is ignored by git and by the deploys
.venv-lock/bin/python -m pip install --require-hashes --only-binary :all: --no-deps \
    -r breakside_server/requirements.lock
.venv-lock/bin/python -m pip check
.venv-lock/bin/python -m pytest breakside_server/ -q
```

`soundfile` is not in the lock. Only the recorded narration scenarios read
audio with it, and those run only when asked for (`NARRATION_LIVE_TESTS=1`;
they call paid services). Nothing else in the suite uses it.

### On a server

`scripts/install-server-packages.sh` does the same with the venv of a server
set up as `scripts/deploy-backend.sh` expects (a root-owned checkout at
`/opt/breakside`, its venv at `/opt/breakside/venv`, a systemd unit named
`breakside`). Like the deploy script it is piped to the server:

```bash
ssh <server> 'sudo bash -s' < scripts/install-server-packages.sh                # look only
ssh <server> 'sudo bash -s -- --install' < scripts/install-server-packages.sh   # install
```

- **Looking** changes nothing. It prints what an install would change, from
  pip's own dry run: each package with its old and new version, the file pip
  chose for this machine, and that file's hash. Packages that are installed
  and not in the lock are listed too; an install leaves those alone.
- **Installing** copies the venv first, installs, runs `pip check`, and
  restarts the service if a package changed, with the same checks as a
  deploy. If nothing would change it installs nothing and restarts nothing.
- **It installs from the lock in the server's checkout**, which must be the
  committed file. So a changed lock goes to the server with a backend deploy
  first, and the packages follow with this script. The deploy does not
  install packages. Code that needs a package the server does not have yet
  therefore goes out after the lock, not in the same deploy: the lock alone
  first (deploy, then install), then the code.
- **Nothing from outside reaches pip.** It is started with an empty
  environment, `PIP_CONFIG_FILE=/dev/null` and `--isolated`, so no `PIP_*`
  variable and no `pip.conf` (the user's, the machine's or the venv's) can
  add an index or switch a check off. `--isolated` alone still reads the
  machine's and the venv's `pip.conf`. A server that reaches PyPI only
  through a proxy needs the script changed to say so.
- **If an install fails.** pip downloads and checks every file before it
  changes anything, so a file that cannot be had, or whose hash is not in the
  lock, leaves the venv as it was. A failure after that can leave some
  packages new and some old. The service is then not restarted, and the
  script prints the commands that put the copy of the venv back. The copies
  (`/opt/breakside-venv-before-<time>`) are yours to delete.
- **The first time**, make the venv (`sudo python3.12 -m venv /opt/breakside/venv`)
  and install the systemd unit before you run it with `--install`.

### Moving one package to another version

1. Change its `name==version` line in `requirements.lock`, and its floor in
   `requirements.txt` if the code now needs the new version. Leave the hash
   lines; the next step replaces them. If the new version needs another
   package moved or added, do the same for that one (a new line needs no
   hash lines yet): step 3 says so.
2. `python3 scripts/lock-hashes.py` writes the hash lines from PyPI's list of
   files for the versions now named. It chooses no version, and it refuses a
   line that is not `name==version` and a version that has no wheel.
3. Build a venv from the lock as above. `pip check` must find nothing
   broken, and the backend suite must pass on it.
4. `node --test 'tests/unit/*.test.mjs'`, which holds the lock to its form.
5. Say what moved and why in the head of the lock, and commit both lists.
6. On the server: deploy, look, install (above).

To take a package out, remove its lines and, on the server, uninstall it by
hand: an install adds and replaces, it removes nothing.

`python3 scripts/lock-hashes.py --check` changes nothing and exits 1 when the
lock differs from PyPI's list. That happens without anybody touching the
lock when a wheel for a new platform or a new Python is added to a version
that is pinned; pip could then pick a file the lock does not have, and would
refuse it. Run the script without `--check` and commit the result.

## Production Deployment

The server is deployed on EC2 with nginx as a reverse proxy.

See [ARCHITECTURE.md](../ARCHITECTURE.md) for:
- Full deployment architecture
- Server file structure
- Data directory layout
- Infrastructure details
- Quick reference commands
