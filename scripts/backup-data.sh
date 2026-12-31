#!/usr/bin/env bash
# Back up the live data directory to S3. Runs ON THE EC2 BOX, from cron, as root.
#
#   /usr/local/bin/backup-data.sh          # normal run
#   /usr/local/bin/backup-data.sh --dry-run # show what would upload, change nothing
#
# Why this exists: there is exactly one instance, one EBS volume, and one copy
# of every team, roster and game. `/var/backups/breakside/*.tgz` is NOT a backup
# — it is on the same disk, so it dies with the disk. This is the off-instance
# copy. See runbooks/backup-restore.md in the private breakside-ops repo for the bucket/IAM setup and, more
# importantly, for the RESTORE drill. An untested backup is not a backup.
#
# Credentials: the EC2 instance role, resolved through IMDSv2. Nothing is
# stored on disk and no access key is involved. This works because the script
# runs directly on the host — IMDSv2 is enforced with a hop limit of 1, so if
# this is ever moved inside Docker the extra network hop makes the metadata
# service unreachable and credentials silently vanish. Keep it on the host.
#
# Whose rights it uses: the data directory belongs to the account the app runs
# as, so everything that reads it (the counts and the sync) runs with that
# account's rights, not root's. That account therefore has to be able to read
# every file in the directory and to reach the instance role; the script
# checks both before it uploads anything. Root keeps what only root needs:
# the settings, the lock, the time of the last good run, the status object.
# Symbolic links are skipped, never followed, and state is read as data.
set -euo pipefail

# cron's default PATH is /usr/bin:/bin, which does NOT include /usr/sbin. That
# exact gap silently broke certbot renewals here for three months (see
# ARCHITECTURE.md § TLS Certificate Renewal), so set PATH explicitly and call
# sendmail by absolute path below rather than trusting the environment.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
# A folder every account may stand in: cron starts this in root's home, which
# the data directory's owner cannot enter, and `find` fails there.
cd /

CONFIG_FILE=/etc/breakside/backup.env
LOG_TAG=breakside-backup

# True if nobody but root can change what is at the absolute path $1: no part
# of the path is a link, and root owns every part with no write permission for
# group or others.
only_root_can_change() {
    local path="$1" owner mode
    [[ "$path" == /* && "$(readlink -f -- "$path")" == "$path" ]] || return 1
    while :; do
        read -r owner mode < <(stat -c '%u %a' -- "$path") || return 1
        [[ "$owner" == 0 ]] || return 1
        (( (8#$mode & 8#022) == 0 )) || return 1
        [[ "$path" == / ]] && return 0
        path="${path%/*}"
        path="${path:-/}"
    done
}

# Source config FIRST, so every default below can be overridden from it. The
# bucket name is deliberately NOT hardcoded here: this repo is public. It lives
# in /etc/breakside/backup.env (root-owned, mode 600), alongside the existing
# /etc/breakside/env. See the runbook for the one line that file needs.
# It is a piece of shell that root runs, so it is read only if it is root's.
CONFIG_ERROR=''
if [[ -f "$CONFIG_FILE" ]]; then
    if only_root_can_change "$CONFIG_FILE"; then
        # shellcheck source=/dev/null
        source "$CONFIG_FILE"
    else
        CONFIG_ERROR="$CONFIG_FILE was not read: it and every folder above it must be root's, not links, and not writable by group or others"
    fi
fi

BUCKET="${BACKUP_BUCKET:-}"
DATA_DIR="${BREAKSIDE_DATA_DIR:-/var/lib/breakside/data}"
LOCAL_SNAPSHOT_DIR="${BACKUP_SNAPSHOT_DIR:-/var/backups/breakside}"
# Local tarballs older than this are pruned after a successful ship. Must match
# the bucket's snapshots/ lifecycle expiry AND the figure in privacy.html —
# a tarball is a pre-erasure copy with names in it, so it has to age out on the
# box as well as in S3 or the "gone within 30 days" promise fails locally.
SNAPSHOT_RETENTION_DAYS="${BACKUP_SNAPSHOT_RETENTION_DAYS:-30}"
# When the last good run was. Only root needs it, so it is kept where only
# root can write, not beside the app's data.
STATE_DIR=/var/lib/breakside-backup
STATE_FILE="$STATE_DIR/last-success"
# Where it was kept until December 2026: read once, if there is no STATE_FILE.
OLD_STATE_FILE=/var/lib/breakside/backup-state/last-success
LOCK_FILE=/var/run/breakside-backup.lock
ALERT_EMAIL="${BACKUP_ALERT_EMAIL:-dave@luebke.us}"
export AWS_DEFAULT_REGION="${BACKUP_REGION:-us-east-1}"

# Warn if the last SUCCESSFUL run is older than this. Catches the failure mode
# a failure-only alarm cannot: runs that stopped happening at all.
STALE_DAYS="${BACKUP_STALE_DAYS:-3}"
# Refuse to back up a suspiciously empty data dir (see preflight).
MIN_FILES="${BACKUP_MIN_FILES:-100}"

# Without a slash at the end, so that a test for a link looks at the path
# itself and not at what is behind it.
while [[ "$DATA_DIR" == ?*/ ]]; do DATA_DIR="${DATA_DIR%/}"; done
while [[ "$LOCAL_SNAPSHOT_DIR" == ?*/ ]]; do LOCAL_SNAPSHOT_DIR="${LOCAL_SNAPSHOT_DIR%/}"; done

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

log()  { printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; logger -t "$LOG_TAG" -p user.info "$*"; }
warn() { printf '%s WARNING: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >&2; logger -t "$LOG_TAG" -p user.warning "$*"; }

# Mail an alarm, matching the pattern already proven on this box in
# /usr/local/bin/cert-expiry-check.sh — syslog AND email, so a failure is
# visible whether or not anyone is reading logs. sendmail by absolute path:
# /usr/sbin is not on cron's PATH.
alert() {
    local subject="$1" body="$2"
    logger -t "$LOG_TAG" -p user.err "$subject"
    printf 'Subject: [Breakside] %s\nFrom: %s\nTo: %s\n\n%s\n\nHost: %s\nData dir: %s\nBucket: %s\nRun: %s\nLogs: journalctl -t %s --since today\n' \
        "$subject" "$ALERT_EMAIL" "$ALERT_EMAIL" "$body" \
        "$(hostname)" "$DATA_DIR" "${BUCKET:-<unset>}" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$LOG_TAG" \
        | /usr/sbin/sendmail -i -t || warn "sendmail failed — alarm went to syslog only"
}

# Print the account whose rights a directory is read with: its owner. Fails,
# saying why, if the path is a link or not a directory, if the owner is not an
# account here, or if it is root's while another account can change the path.
reader_for() {
    local dir="$1" owner
    if [[ "$dir" != /* || -L "$dir" || ! -d "$dir" ]]; then
        echo "ERROR: $dir must be the full path of a real directory, not a link to one" >&2
        return 1
    fi
    owner=$(stat -c '%U' -- "$dir") || return 1
    if ! id -u "$owner" >/dev/null 2>&1; then
        echo "ERROR: the owner of $dir is not an account on this machine" >&2
        return 1
    fi
    if [[ "$owner" == root ]] && ! only_root_can_change "$dir"; then
        echo "ERROR: $dir is root's, but another account can change it or a folder above it" >&2
        return 1
    fi
    echo "$owner"
}

# Run a command with the rights of account $1. For any account but root: in a
# session of its own (so not on the terminal of whoever started this), without
# the lock's descriptor (which would keep the lock held), with nothing on
# standard input, and with a home directory that does not exist, so no
# personal settings are read.
as_account() {
    local account="$1"
    shift
    if [[ "$account" == root ]]; then
        "$@"
        return
    fi
    setsid --wait \
        setpriv --reuid "$account" --regid "$(id -g "$account")" --init-groups --no-new-privs \
        env HOME=/nonexistent "$@" </dev/null 9>&-
}

# Count names that end in a NUL byte (find -print0): a line break inside a
# name does not count twice.
count_names() { LC_ALL=C tr -dc '\000' | wc -c | tr -d ' '; }

# The end of a log that holds file names, with control characters replaced.
last_lines() { tail -20 "$1" | LC_ALL=C tr '\000-\010\013-\037\177' '?'; }

# True if $1 is a plain number of seconds since 1970 that is not in the
# future. Only then may it be used in arithmetic.
is_past_time() { [[ "$1" =~ ^[1-9][0-9]{0,10}$ ]] && (( $1 <= $(date +%s) )); }

# Any unexpected non-zero exit mails an alarm. Without this a cron failure is
# silent, which is how you discover in an outage that backups stopped in March.
FAILED_STEP="startup"
on_exit() {
    local code=$?
    [[ $code -eq 0 ]] && exit 0
    alert "DATA BACKUP FAILED (exit $code)" \
          "The nightly backup of $DATA_DIR failed during: $FAILED_STEP

There is no other off-instance copy of this data. Investigate now:
  sudo journalctl -t $LOG_TAG --since today
  sudo /usr/local/bin/backup-data.sh --dry-run"
    exit "$code"
}
trap on_exit EXIT

# ------------------------------------------------------------- preflight ----
FAILED_STEP="preflight checks"
[[ $EUID -eq 0 ]] || { echo "ERROR: must run as root (needs to read $DATA_DIR)" >&2; exit 2; }
[[ -z "$CONFIG_ERROR" ]] || { echo "ERROR: $CONFIG_ERROR" >&2; exit 2; }
[[ -n "$BUCKET" ]] || { echo "ERROR: BACKUP_BUCKET is not set. Add it to $CONFIG_FILE — see breakside-ops runbooks/backup-restore.md" >&2; exit 2; }
[[ -d "$DATA_DIR" ]] || { echo "ERROR: data directory $DATA_DIR does not exist" >&2; exit 2; }
command -v aws >/dev/null || { echo "ERROR: aws CLI not found on PATH" >&2; exit 2; }

# One run at a time. A slow sync must not overlap the next cron tick.
# Taken before the data directory is read at all, so that a run that hangs
# anywhere after this shows up as a warning on the next tick.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    warn "another backup run holds $LOCK_FILE — skipping this tick"
    trap - EXIT
    exit 0
fi

DATA_OWNER=$(reader_for "$DATA_DIR") || exit 2
DATA_ID=$(stat -c '%d:%i' -- "$DATA_DIR")

# A file its owner cannot read would be left out of the sync, and --delete
# would then remove the copy in the bucket. So stop before that. (`test -e`:
# a file the app deleted just now is not an unreadable one.)
UNREADABLE=$({ as_account "$DATA_OWNER" find "$DATA_DIR" ! -type l ! -name '*.tmp' ! -name '.writable-probe-*' \
    ! -readable -exec test -e {} \; -print0 || true; } | count_names)
if [[ "$UNREADABLE" -ne 0 ]]; then
    echo "ERROR: $UNREADABLE file(s) or folder(s) in $DATA_DIR cannot be read by $DATA_OWNER, who owns it." >&2
    echo "       Nothing was uploaded. Find them with:" >&2
    echo "       sudo -u $DATA_OWNER find $DATA_DIR ! -readable" >&2
    exit 2
fi

# Refuse to "successfully" back up an empty directory. If a bad migration or an
# rm -rf has already emptied the data dir, uploading that result is the worst
# possible outcome — with bucket versioning it is recoverable, but the run
# should still stop and shout rather than report success.
FILE_COUNT=$(as_account "$DATA_OWNER" find "$DATA_DIR" -type f ! -name '*.tmp' -print0 | count_names)
MIN_FILES="${BACKUP_MIN_FILES:-100}"
if [[ "$FILE_COUNT" -lt "$MIN_FILES" ]]; then
    echo "ERROR: only $FILE_COUNT files in $DATA_DIR (expected >= $MIN_FILES)." >&2
    echo "       Refusing to run. If the data really did shrink this much, something" >&2
    echo "       destructive happened — read the runbook before touching the bucket." >&2
    exit 3
fi

# Fail fast and legibly if the instance role cannot be resolved, rather than
# emitting a confusing S3 error halfway through the sync (same courtesy
# deploy-staging.sh extends for its named profile).
FAILED_STEP="AWS credential check"
if ! aws sts get-caller-identity >/dev/null 2>&1; then
    echo "ERROR: no usable AWS credentials." >&2
    echo "       Expected the EC2 instance role via IMDSv2. Check that an instance" >&2
    echo "       profile is attached and that this is running on the host (not in a" >&2
    echo "       container — IMDSv2 hop limit is 1)." >&2
    exit 4
fi
# The sync itself runs as the data directory's owner, who needs the role too.
if ! as_account "$DATA_OWNER" aws sts get-caller-identity >/dev/null 2>&1; then
    echo "ERROR: no usable AWS credentials for $DATA_OWNER, who owns $DATA_DIR and runs the sync." >&2
    echo "       Root has them. Check whether a firewall rule keeps $DATA_OWNER from the" >&2
    echo "       instance metadata address." >&2
    exit 4
fi

if [[ $DRY_RUN -eq 0 ]]; then
    FAILED_STEP="preparing $STATE_DIR"
    install -d -o root -g root -m 700 "$STATE_DIR"
    if ! only_root_can_change "$STATE_DIR"; then
        echo "ERROR: another account can change $STATE_DIR or a folder above it" >&2
        exit 2
    fi
fi

# ------------------------------------------------------------ the sync ------
# WHY --delete (and why that is safe)
# -----------------------------------
# --delete makes the bucket a mirror: anything gone locally is removed
# remotely. Read naively that is the failure a backup exists to survive — a
# stray `rm -rf` faithfully replicated to the one copy that could have saved
# us. It is here anyway, for a reason that did not exist when the first draft
# of this script omitted it: the app now really erases people. When a coach
# erases a player, the player file is deleted and every game is rewritten.
# Without --delete the rewritten games sync fine, but the deleted file is
# simply never touched again, and the erased person's record — name intact —
# lives in the backup forever. The privacy notice promises that erased data
# leaves backups within 30 days; --delete is what makes that true.
#
# What makes it safe is the bucket, not this script. Versioning is ON, so a
# delete here writes a delete marker and the previous copy becomes a
# noncurrent version — recoverable, by version id, for 30 days (the lifecycle
# rule's NoncurrentVersionExpiration). The instance's IAM policy allows
# DeleteObject (writes a marker) but explicitly DENIES DeleteObjectVersion
# (purges a version), so even a fully compromised box can only *hide* history
# for 30 days; it cannot destroy it. The same 30 days is the window for
# noticing an rm -rf or a bad migration.
#
# So the trade is: an accident is recoverable for 30 days rather than forever,
# and in exchange an erasure is real in the backup rather than cosmetic.
# Restore is still a plain `aws s3 sync` back — a delete marker makes an
# object invisible to sync, so a restore returns exactly the live dataset,
# not a superset. Recovering something that was *deleted* is the per-version
# procedure in the runbook (§5d), and it has to happen inside the window.
#
# WHY A SINGLE PREFIX, NOT A DATED ONE
# ------------------------------------
# A dated prefix (s3://bucket/2026-08-24/...) starts empty every run, so sync
# has nothing to compare against and re-uploads all ~7,000 objects and ~190 MB
# every single day. That throws away the incremental behaviour that is the
# entire reason for syncing instead of tarring. Versioning gives point-in-time
# recovery without re-uploading unchanged objects, so: one stable prefix,
# versioning on, lifecycle rule to bound how long old versions are kept.
#
# *.tmp is excluded: the backend writes JSON atomically as
# "<name>.<pid>.<tid>.tmp" then os.replace()s it into place
# (breakside_server/storage/file_utils.py), so any .tmp seen mid-sync is
# transient scratch, not data.
#
# Links are not followed: the app makes none, and what a link points to is not
# the app's data. (With this option the CLI also takes a source directory that
# is itself a link for an empty one, and --delete would then empty the mirror;
# reader_for above refuses such a path.)
SYNC_ARGS=(
    "$DATA_DIR/" "s3://$BUCKET/data/"
    --delete
    --no-follow-symlinks
    --exclude '*.tmp'
    --exclude '.writable-probe-*'
    --no-progress
    --sse AES256
)
# STANDARD, deliberately not STANDARD_IA. IA bills every object at a 128 KB
# minimum; with ~7,000 mostly-small JSON files that inflates ~190 MB of real
# data into ~900 MB of billable storage, so IA would cost MORE here despite the
# lower per-GB rate. At this size the whole thing is a few cents a month.
[[ $DRY_RUN -eq 1 ]] && SYNC_ARGS+=(--dryrun)

FAILED_STEP="s3 sync of $DATA_DIR"
# Not ${DRY_RUN:+...}: that expands for ANY non-empty value, and 0 is non-empty,
# so every real run was labelled "(dry run)" in its first log line.
if [[ $DRY_RUN -eq 1 ]]; then DRY_TAG=' (dry run)'; else DRY_TAG=''; fi
log "starting backup: $FILE_COUNT files in $DATA_DIR -> s3://$BUCKET/data/$DRY_TAG"
LINK_COUNT=$({ as_account "$DATA_OWNER" find "$DATA_DIR" -type l -print0 || true; } | count_names)
if [[ "$LINK_COUNT" -ne 0 ]]; then
    warn "$LINK_COUNT symbolic link(s) in $DATA_DIR skipped: links are not backed up"
fi

SYNC_LOG=$(mktemp)

if ! as_account "$DATA_OWNER" aws s3 sync "${SYNC_ARGS[@]}" >"$SYNC_LOG" 2>&1; then
    warn "sync failed; last lines follow"
    last_lines "$SYNC_LOG" >&2
    alert "DATA BACKUP FAILED (s3 sync)" \
          "aws s3 sync returned non-zero backing up $DATA_DIR to s3://$BUCKET/data/

Last output:
$(last_lines "$SYNC_LOG")"
    rm -f "$SYNC_LOG"
    trap - EXIT
    exit 5
fi

UPLOADED=$(grep -c '^upload:' "$SYNC_LOG" || true)
log "sync complete: $UPLOADED object(s) uploaded"
rm -f "$SYNC_LOG"
if [[ "$(stat -c '%d:%i' -- "$DATA_DIR" 2>/dev/null || true)" != "$DATA_ID" ]]; then
    echo "ERROR: $DATA_DIR was replaced by another directory during the sync. Check what is" >&2
    echo "       there now, then run this again; the bucket keeps earlier versions for 30 days." >&2
    exit 5
fi

# ------------------------------------------- local snapshot tarballs --------
# /var/backups/breakside/*.tgz are dated point-in-time snapshots that already
# exist on the box. They are tiny (this dataset compresses roughly 23:1) and
# they are the easiest thing to restore from, but they are on the SAME DISK as
# the data, so they protect against nothing that matters. Shipping them costs
# almost nothing and buys dated restore points to complement versioning — and
# it means the local copies can be pruned to reclaim disk.
if [[ -d "$LOCAL_SNAPSHOT_DIR" ]] && compgen -G "$LOCAL_SNAPSHOT_DIR/*.tgz" >/dev/null; then
    FAILED_STEP="s3 sync of $LOCAL_SNAPSHOT_DIR"
    SNAP_ARGS=("$LOCAL_SNAPSHOT_DIR/" "s3://$BUCKET/snapshots/" --exclude '*' --include '*.tgz' --no-follow-symlinks --no-progress --sse AES256)
    [[ $DRY_RUN -eq 1 ]] && SNAP_ARGS+=(--dryrun)
    if ! SNAPSHOT_OWNER=$(reader_for "$LOCAL_SNAPSHOT_DIR"); then
        warn "snapshot tarballs NOT synced and NOT pruned (the main data sync succeeded); the line above says why"
    elif as_account "$SNAPSHOT_OWNER" aws s3 sync "${SNAP_ARGS[@]}" >/dev/null 2>&1; then
        log "snapshot tarballs synced to s3://$BUCKET/snapshots/"

        # Prune local tarballs past the retention window — but only here, in
        # the success branch, so nothing is ever deleted locally before it is
        # known to be in the bucket. A tarball written mid-run is by definition
        # newer than the window, so it cannot be caught. On the first run an
        # old tarball is shipped and then pruned locally, and S3 keeps it for
        # a further 30 days from upload: there is always a grace period.
        PRUNE_ARGS=("$LOCAL_SNAPSHOT_DIR" -maxdepth 1 -type f -name '*.tgz' -mtime "+$SNAPSHOT_RETENTION_DAYS")
        if [[ $DRY_RUN -eq 1 ]]; then
            WOULD_PRUNE=$(as_account "$SNAPSHOT_OWNER" find "${PRUNE_ARGS[@]}" -print | wc -l | tr -d ' ')
            log "dry run: would prune $WOULD_PRUNE local snapshot(s) older than ${SNAPSHOT_RETENTION_DAYS} days"
        else
            PRUNED=$(as_account "$SNAPSHOT_OWNER" find "${PRUNE_ARGS[@]}" -print -delete | wc -l | tr -d ' ')
            if [[ $PRUNED -gt 0 ]]; then
                log "pruned $PRUNED local snapshot(s) older than ${SNAPSHOT_RETENTION_DAYS} days (still in S3 for ${SNAPSHOT_RETENTION_DAYS} days from upload)"
            fi
        fi
    else
        warn "snapshot tarball sync failed (the main data sync succeeded); local snapshots NOT pruned"
    fi
fi

# ---------------------------------------------------- freshness beacon ------
# Publish a tiny status object. This is what makes "the backup quietly stopped"
# detectable from anywhere — one `aws s3 ls s3://BUCKET/_status/` from a laptop
# answers "when did this last work?" without shelling into the box. A
# failure-only email cannot tell you that cron stopped firing; a timestamp
# that stops advancing can.
if [[ $DRY_RUN -eq 0 ]]; then
    FAILED_STEP="status beacon upload"
    NOW_ISO=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
    STATUS_JSON=$(mktemp)
    printf '{"last_success":"%s","host":"%s","files":%s,"uploaded":%s,"data_dir":"%s"}\n' \
        "$NOW_ISO" "$(hostname)" "$FILE_COUNT" "$UPLOADED" "$DATA_DIR" >"$STATUS_JSON"
    aws s3 cp "$STATUS_JSON" "s3://$BUCKET/_status/last-success.json" \
        --content-type application/json --sse AES256 --only-show-errors || \
        warn "could not write status beacon (backup itself succeeded)"
    rm -f "$STATUS_JSON"

    # Staleness check against the PREVIOUS run, evaluated after this one
    # succeeded so a recovered backup does not keep nagging.
    PREV=''
    if [[ -e "$STATE_FILE" ]]; then
        PREV=$(head -c 32 "$STATE_FILE")
        if ! is_past_time "$PREV"; then
            warn "$STATE_FILE does not hold a time in the past; the age of the previous backup was not checked"
            PREV=''
        fi
    elif [[ -f "$OLD_STATE_FILE" ]]; then
        # Read with the data owner's rights, and for ten seconds at most: the
        # folder above this file is not root's.
        PREV=$(as_account "$DATA_OWNER" timeout 10 head -c 32 "$OLD_STATE_FILE" 2>/dev/null || true)
        if is_past_time "$PREV"; then
            log "time of the previous backup carried over from $OLD_STATE_FILE"
        else
            warn "$OLD_STATE_FILE does not hold a time in the past; the age of the previous backup was not checked"
            PREV=''
        fi
    fi
    if [[ -n "$PREV" ]]; then
        AGE_DAYS=$(( ( $(date +%s) - PREV ) / 86400 ))
        if [[ "$AGE_DAYS" -ge "$STALE_DAYS" ]]; then
            alert "Data backup had been stale for $AGE_DAYS days" \
                  "This run succeeded, but the previous successful backup was $AGE_DAYS days ago.
Something stopped the schedule in between. Check /etc/cron.d/breakside-backup
and: sudo journalctl -t $LOG_TAG --since '$AGE_DAYS days ago'"
        fi
    fi
    date +%s >"$STATE_FILE"
fi

log "backup OK: $FILE_COUNT files present, $UPLOADED uploaded, bucket s3://$BUCKET"
trap - EXIT
exit 0
