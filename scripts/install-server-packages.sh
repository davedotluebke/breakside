#!/usr/bin/env bash
# Install the server's Python packages from the lock, every file checked.
#
# Usage — from a dev machine, piping THIS file to the server:
#
#   ssh breakside 'sudo bash -s' < scripts/install-server-packages.sh
#   ssh breakside 'sudo bash -s -- --install' < scripts/install-server-packages.sh
#
# The first only looks: it changes nothing and says what an install would
# change. The second installs, and restarts the service if a package changed.
# It is piped for the reason scripts/deploy-backend.sh is: the copy that runs
# is the one on your machine, not one in the checkout it works on.
#
# WHAT IS INSTALLED. breakside_server/requirements.lock as the server's
# checkout has it, so a changed lock reaches the server with a deploy first
# (scripts/deploy-backend.sh), and the packages follow with this. Code that
# needs a package the server does not have yet therefore goes out after the
# lock, not with it.
#
# The lock must be the committed file, and hold nothing but comments and
# requirements that each name one exact version and its SHA-256 hashes;
# otherwise the run stops before pip is started. pip then takes a file only if
# its hash is in the lock (--require-hashes), takes no source archive
# (--only-binary :all:, so nothing is built on the server), and installs the
# listed packages and nothing they ask for besides (--no-deps: the lock is the
# whole set, and `pip check` says afterwards whether it fits together).
#
# WHAT IS NOT CHECKED. A package that is already installed at the version the
# lock names is left as it is: pip compares versions, it does not look at the
# installed files again. The hashes guard what is downloaded from now on.
#
# NOTHING FROM OUTSIDE. pip reads settings from PIP_* variables, from a
# pip.conf of the user, of the machine (/etc/pip.conf) and of the venv, and
# from the file PIP_CONFIG_FILE names. Any of them can add a second index or
# switch a check off. So pip is started with an empty environment, with
# PIP_CONFIG_FILE=/dev/null (pip then reads no configuration file at all) and
# with --isolated (no variable, no user file). --isolated alone is not enough:
# it leaves the machine's and the venv's pip.conf in force. The interpreter
# is started with -I, as in scripts/deploy-backend.sh. The index is named on
# the command line.
#
# IF THE INSTALL FAILS. pip downloads and checks every file before it changes
# anything, so a file that cannot be had, or whose hash is not in the lock,
# leaves the venv as it was. A failure later (a full disk, say) can leave some
# packages new and some old. For that the venv is copied before the install,
# to $REPO-venv-before-<time>, and the script prints the commands that put the
# copy back. The service is never restarted onto a set that did not install
# whole or that `pip check` finds broken. The copies are not removed by this
# script: delete one when the install it belongs to has proved itself.
#
# THE RESTART. A running server keeps the modules it has loaded and reads
# the rest from the disk when it first needs them, and so does every process
# it starts. After an install the two no longer match, so this script restarts
# the service itself, at once, and checks it the way the deploy does. The
# deploy cannot do it: it restarts only when the checkout moves.
#
# Everything is in one function that the last line calls: bash has then read
# the whole file before it runs any of it, and no command below can take the
# rest of the script for its input (the script arrives on standard input).
set -euo pipefail
# Letters and digits mean ASCII ones in every test below, and every tool
# answers in the same words, whatever locale the caller has.
export LC_ALL=C

REPO=/opt/breakside
UNIT=breakside
VENV="$REPO/venv"
VENV_PY="$VENV/bin/python"
LOCK_IN_REPO=breakside_server/requirements.lock
LOCK="$REPO/$LOCK_IN_REPO"
INDEX=https://pypi.org/simple

red()  { printf '\033[31m%s\033[0m\n' "$*"; }
bold() { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { red "ERROR: $*"; exit 1; }

# One requirement, its continuation lines joined: a name, an exact version,
# one or more hashes, and nothing else.
REQUIREMENT='^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?==[0-9A-Za-z][0-9A-Za-z.!+_-]*( +--hash=sha256:[0-9a-f]{64})+ *$'

# Reads the lock and sets LOCK_COUNT to its number of requirements. Fails,
# naming each line, if anything in it is not a comment or such a requirement.
check_lock() {
    local line joined='' open=0 number=0 first=0 bad=0
    LOCK_COUNT=0
    while IFS= read -r line || [[ -n "$line" ]]; do
        number=$((number + 1))
        if [[ $open -eq 0 ]]; then
            [[ "$line" =~ ^[[:space:]]*$ || "$line" == '#'* ]] && continue
            first=$number
            joined=''
        elif [[ "$line" =~ ^[[:space:]]*$ || "$line" == '#'* ]]; then
            red "  line $number: a blank or comment line inside the requirement of line $first"
            bad=$((bad + 1))
            open=0
            continue
        fi
        if [[ "$line" == *'\' ]]; then
            joined+="${line%\\}"
            open=1
            continue
        fi
        joined+="$line"
        open=0
        if [[ "$joined" =~ $REQUIREMENT ]]; then
            LOCK_COUNT=$((LOCK_COUNT + 1))
        else
            red "  line $first: not name==version with its --hash=sha256 lines: ${joined:0:70}"
            bad=$((bad + 1))
        fi
    done < "$1"
    if [[ $open -eq 1 ]]; then
        red "  line $number: the file ends inside the requirement of line $first"
        bad=$((bad + 1))
    fi
    [[ $bad -eq 0 ]] || fail "$bad line(s) of $1 are not a pinned requirement with its hashes — nothing was installed"
    [[ $LOCK_COUNT -gt 0 ]] || fail "$1 holds no requirement — nothing was installed"
}

# "name version" for each `name==version` line on standard input, the name as
# pip compares names: lower case, with a dash for each run of - _ and .
names_and_versions() {
    awk -F'==' 'NF == 2 && $1 ~ /^[A-Za-z0-9][A-Za-z0-9._-]*$/ { name = tolower($1); gsub(/[-_.]+/, "-", name); sub(/[ \t\\]+$/, "", $2); print name, $2 }'
}

main() {
    local MODE=look
    case "$#:${1:-}" in
        0:|1:--look) ;;
        1:--install) MODE=install ;;
        *) fail "usage: ssh breakside 'sudo bash -s' < scripts/install-server-packages.sh    (look only), or 'sudo bash -s -- --install'" ;;
    esac

    [[ $EUID -eq 0 ]] || fail "must run as root — use: ssh breakside 'sudo bash -s' < scripts/install-server-packages.sh"
    [[ -d "$REPO/.git" ]] || fail "$REPO is not a git checkout"
    [[ -x "$VENV_PY" ]]   || fail "no interpreter at $VENV_PY"

    # Root's files must stay readable by the account the service runs as.
    umask 022
    # Nothing is read from the folder this happens to be started in.
    cd /

    # ------------------------------------------------------------- the lock --
    # The file on the disk must be the one of the checkout's commit, byte for
    # byte (--no-filters: as it lies there, no line ending converted). The two
    # are compared by their git object ids, which writes nothing: a look
    # leaves the checkout as it found it, its index included.
    [[ -f "$LOCK" && ! -L "$LOCK" ]] || fail "$LOCK is not a plain file"
    local COMMITTED ON_DISK HEAD_AT
    COMMITTED=$(git -C "$REPO" rev-parse --verify --quiet "HEAD:$LOCK_IN_REPO") \
        || fail "$LOCK_IN_REPO is not a file of the repository at the commit that is checked out"
    ON_DISK=$(git -C "$REPO" hash-object --no-filters -- "$LOCK") || fail "could not read $LOCK"
    [[ "$ON_DISK" == "$COMMITTED" ]] \
        || fail "$LOCK differs from the committed one — nothing was installed. See: sudo git -C $REPO diff HEAD -- $LOCK_IN_REPO"
    check_lock "$LOCK"
    HEAD_AT=$(git -C "$REPO" log -1 --format='%h %s')
    if [[ $MODE == install ]]; then bold "mode     : install"; else bold "mode     : look only, nothing is changed"; fi
    bold "checkout : $HEAD_AT"
    bold "lock     : ${COMMITTED:0:12}  $LOCK_IN_REPO, $LOCK_COUNT requirements"

    # ------------------------------------------------------------- the venv --
    # A venv that also sees the system's packages would count one of those as
    # "already installed", and the set in use would not be the lock's.
    grep -Eiq '^include-system-site-packages[[:space:]]*=[[:space:]]*false[[:space:]]*$' "$VENV/pyvenv.cfg" 2>/dev/null \
        || fail "$VENV/pyvenv.cfg does not say include-system-site-packages = false — nothing was installed"

    # pip, with nothing from outside (see the head of this file). TMPDIR is a
    # folder on the disk: pip unpacks what it downloads there, and /tmp is
    # memory on many systems.
    local PIP FROM_LOCK
    PIP=(
        env -i PATH=/usr/bin:/bin HOME=/nonexistent TMPDIR=/var/tmp PIP_CONFIG_FILE=/dev/null
        "$VENV_PY" -I -m pip --isolated --no-input --disable-pip-version-check --no-cache-dir --require-virtualenv
    )
    # --compile: root writes the bytecode of what it installs. The account the
    # service runs as cannot write here, as with the server's own source.
    FROM_LOCK=(
        install --require-hashes --only-binary :all: --no-deps --index-url "$INDEX"
        --compile --progress-bar off -r "$LOCK"
    )

    local WORK
    WORK=$(mktemp -d)
    # shellcheck disable=SC2064
    trap "rm -rf '$WORK'" EXIT

    local INSTALLER
    INSTALLER=$("${PIP[@]}" --version)
    bold "installer: $INSTALLER"

    "${PIP[@]}" freeze --all > "$WORK/before.txt"
    names_and_versions < "$WORK/before.txt" > "$WORK/installed.txt"
    grep -E '^[A-Za-z0-9]' "$LOCK" | names_and_versions > "$WORK/wanted.txt"
    bold "installed: $(wc -l < "$WORK/before.txt" | tr -d ' ') packages"

    # An install adds and replaces. It removes nothing.
    local EXTRA
    EXTRA=$(awk 'NR == FNR { wanted[$1] = 1; next } !($1 in wanted) { print "  " $1, $2 }' "$WORK/wanted.txt" "$WORK/installed.txt")
    if [[ -n "$EXTRA" ]]; then
        bold "installed and not in the lock (an install leaves these as they are):"
        printf '%s\n' "$EXTRA"
    fi
    grep -v '==' "$WORK/before.txt" | sed 's/^/  not installed from an index: /' || true
    local old
    for old in "$REPO"-venv-before-* "$REPO"-venv-failed-*; do
        if [[ -d "$old" ]]; then
            bold "kept from an earlier run (delete it when it is no longer wanted): $old"
        fi
    done

    # ------------------------------------------ what an install would change --
    # pip's own dry run: it picks a file for every requirement that is not
    # installed at the version named, downloads it, checks its hash, and
    # installs nothing. Its report lists them.
    if ! "${PIP[@]}" "${FROM_LOCK[@]}" --dry-run --report "$WORK/report.json" > "$WORK/dry-run.log" 2>&1; then
        cat "$WORK/dry-run.log"
        fail "the dry run failed (above) — nothing was changed"
    fi
    "$VENV_PY" -I -c '
import json, sys
for item in json.load(open(sys.argv[1]))["install"]:
    info = item["download_info"]
    print(item["metadata"]["name"], item["metadata"]["version"], info["url"].rsplit("/", 1)[-1], info["archive_info"]["hashes"]["sha256"])
' "$WORK/report.json" > "$WORK/would.txt"
    local CHANGES
    CHANGES=$(wc -l < "$WORK/would.txt" | tr -d ' ')

    if [[ "$CHANGES" -eq 0 ]]; then
        # The lock's set is what is installed. Does it fit together?
        "${PIP[@]}" check || fail "the lock's set is installed, and the check finds it broken (above): the lock needs a change"
        if [[ $MODE == install ]]; then
            bold "nothing to install: all $LOCK_COUNT requirements of the lock are installed — nothing was changed, no restart needed"
        else
            bold "looked only: all $LOCK_COUNT requirements of the lock are installed — an install would change nothing, no restart needed"
        fi
        exit 0
    fi

    bold "an install would change $CHANGES of the $LOCK_COUNT:"
    local name version file digest key was
    while read -r name version file digest; do
        key=$(printf '%s==x\n' "$name" | names_and_versions | cut -d' ' -f1)
        was=$(awk -v key="$key" '$1 == key { print $2 }' "$WORK/installed.txt")
        printf '  %s %s -> %s   %s  sha256:%s\n' "$name" "${was:-(not installed)}" "$version" "$file" "$digest"
    done < "$WORK/would.txt"

    if [[ $MODE == look ]]; then
        bold "looked only: an install would change $CHANGES package(s) — nothing was changed. To install: the same command with 'sudo bash -s -- --install' (it restarts $UNIT)"
        exit 0
    fi

    # ------------------------------------------------------------- install --
    local STAMP KEPT
    STAMP=$(date -u +%Y%m%dT%H%M%SZ)
    KEPT="$REPO-venv-before-$STAMP"
    [[ ! -e "$KEPT" ]] || fail "$KEPT exists already — nothing was changed"
    bold "copying the venv as it is to $KEPT ..."
    if ! cp -a "$VENV" "$KEPT"; then
        rm -rf "$KEPT"
        fail "could not copy the venv (is the disk full?) — nothing was changed"
    fi

    way_back() {
        red " The way back, to the venv as it was before this run:"
        red "   sudo systemctl stop $UNIT"
        red "   sudo mv $VENV $REPO-venv-failed-$STAMP"
        red "   sudo mv $KEPT $VENV"
        red "   sudo systemctl start $UNIT"
        red "   curl -s -o /dev/null -w '%{http_code}\\n' http://127.0.0.1:8000/health"
    }

    bold "installing..."
    if ! "${PIP[@]}" "${FROM_LOCK[@]}"; then
        red "=============================================================="
        red " THE INSTALL FAILED — NOT RESTARTING"
        if "${PIP[@]}" freeze --all > "$WORK/after.txt" && cmp -s "$WORK/before.txt" "$WORK/after.txt"; then
            red " No package changed: the venv is as it was, and the service"
            red " runs on. The copy is not needed: sudo rm -rf $KEPT"
        else
            red " Some packages are new and some are not. The service still runs"
            red " on what it had loaded, but reads the rest from this mix."
            way_back
        fi
        red "=============================================================="
        exit 1
    fi

    "${PIP[@]}" freeze --all > "$WORK/after.txt"
    bold "changed (< before, > now):"
    diff "$WORK/before.txt" "$WORK/after.txt" | grep '^[<>]' || true

    if ! "${PIP[@]}" check; then
        red "=============================================================="
        red " THE INSTALLED SET DOES NOT FIT TOGETHER (above) — NOT RESTARTING"
        red " The lock needs a change. Until then:"
        way_back
        red "=============================================================="
        exit 1
    fi

    # ------------------------------------------------------------- restart --
    bold "restarting $UNIT..."
    systemctl restart "$UNIT"
    sleep 5

    local ACTIVE CODE ERRS
    ACTIVE=$(systemctl is-active "$UNIT" || true)
    CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:8000/health || true)
    if [[ "$ACTIVE" != "active" || "$CODE" != "200" ]]; then
        red "=============================================================="
        red " AFTER THE RESTART: $UNIT is '$ACTIVE', health check HTTP ${CODE:-none}"
        red " Look first: journalctl -u $UNIT -n 50"
        way_back
        red "=============================================================="
        exit 1
    fi

    ERRS=$(journalctl -u "$UNIT" --since '2 minutes ago' --no-pager 2>/dev/null | grep -ciE 'error|traceback' || true)
    [[ "$ERRS" -eq 0 ]] || red "note: $ERRS error-ish log lines since restart — worth a look"

    bold "the venv as it was is kept at $KEPT — remove it when this install has proved itself: sudo rm -rf $KEPT"
    bold "installed $CHANGES package(s), $UNIT restarted, service active, health 200"
}

main "$@" </dev/null
