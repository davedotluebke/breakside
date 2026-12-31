/*
 * The nightly backup, scripts/backup-data.sh: what it reads, with whose
 * rights, and what it does with the time it keeps of the last good run.
 *
 * The script is written for the server (Linux, root). Here a copy of it runs
 * in a temporary directory without either: its fixed paths point into that
 * directory, the check for root is taken out, and the tools that need Linux,
 * root or a network are small stand-ins put first on its PATH. The stand-in
 * for `setpriv` hands the account's name on, so every call of `aws` is noted
 * with the account it was made as; the one for `stat` gives out the owners.
 * The stand-in for `aws s3 sync` treats links as the real one does: it
 * follows them unless told --no-follow-symlinks, and with that option it
 * finds nothing in a source directory that is itself a link.
 *
 * So these tests say what the script asks for. That the server's own
 * `setpriv`, `stat` and `aws` do it is for a dry run there.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
    chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync,
    realpathSync, rmSync, symlinkSync, utimesSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT = join(repoRoot, 'scripts', 'backup-data.sh');

const STAND_INS = {
    // Everything is root's (mode 755) but what the file "owned" lists; the
    // file "open" lists what the group may write.
    stat: `
        format=$2 path=$4 owner=root uid=0 mode=755
        [[ -e $path || -L $path ]] || exit 1
        while read -r prefix; do [[ $path/ == "$prefix"/* ]] && owner=svc uid=990; done <"$SANDBOX/owned"
        while read -r exact; do [[ $path == "$exact" ]] && mode=775; done <"$SANDBOX/open"
        case $format in
            %U) echo $owner ;;
            '%u %a') echo "$uid $mode" ;;
            '%d:%i') set -- $(ls -di "$path"); echo "1:$1" ;;
            *) exit 1 ;;
        esac`,
    id: `
        case $2 in root) echo 0 ;; svc) echo 990 ;; *) exit 1 ;; esac`,
    setsid: `
        [[ $1 == --wait ]] && shift
        exec "$@"`,
    setpriv: `
        while [[ $1 == --* ]]; do
            case $1 in
                --reuid) export ACCOUNT=$2; shift 2 ;;
                --regid) shift 2 ;;
                *) shift ;;
            esac
        done
        exec "$@"`,
    // GNU find knows -readable, the Mac's does not: ask `test -r` instead.
    find: `
        args=()
        for arg in "$@"; do
            if [[ $arg == -readable ]]; then args+=(-exec test -r '{}' ';'); else args+=("$arg"); fi
        done
        exec /usr/bin/find "\${args[@]}"`,
    timeout: 'shift; exec "$@"',
    flock: '[[ ! -e $SANDBOX/locked ]]',
    logger: 'exit 0',
    install: `
        echo "$*" >>"$SANDBOX/install.log"
        mkdir -p "\${@: -1}"`,
    sendmail: 'cat >>"$SANDBOX/mail"',
    aws: `
        as=\${ACCOUNT:-root}
        echo "$as: $*" >>"$SANDBOX/aws.log"
        case "$1 $2" in
            'sts get-caller-identity') [[ ! -e $SANDBOX/no-role-for-$as ]]; exit ;;
            's3 cp') mkdir -p "$SANDBOX/bucket/_status"; cp "$3" "$SANDBOX/bucket/_status/"; exit ;;
            's3 sync') ;;
            *) exit 1 ;;
        esac
        source=\${3%/} prefix=\${4#s3://test-bucket/} follow=-L names='*'
        [[ " $* " == *' --no-follow-symlinks '* ]] && follow=-P
        [[ " $* " == *' --include *.tgz '* ]] && names='*.tgz'
        [[ " $* " == *' --dryrun '* ]] && exit 0
        cd "$SANDBOX"
        [[ -e during-sync ]] && bash during-sync
        [[ $follow == -P && -L $source ]] && exit 0
        cd "$source" && find $follow . -type f -name "$names" ! -name '*.tmp' | while IFS= read -r name; do
            mkdir -p "$(dirname "$SANDBOX/bucket/$prefix$name")"
            cp "$name" "$SANDBOX/bucket/$prefix$name"
            echo "upload: $name"
        done`,
};

/** The script with its fixed paths inside `base`. A line that is no longer there fails the test. */
function copyForSandbox(base) {
    let text = readFileSync(SCRIPT, 'utf8');
    const put = (from, to) => {
        assert.equal(text.split(from).length, 2, `expected once in the script: ${from}`);
        text = text.replace(from, () => to);
    };
    put('PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n', `PATH=${base}/bin:/usr/bin:/bin\n`);
    put('CONFIG_FILE=/etc/breakside/backup.env\n', `CONFIG_FILE=${base}/etc/backup.env\n`);
    put('STATE_DIR=/var/lib/breakside-backup\n', `STATE_DIR=${base}/state\n`);
    put('OLD_STATE_FILE=/var/lib/breakside/backup-state/last-success\n', `OLD_STATE_FILE=${base}/app/backup-state/last-success\n`);
    put('LOCK_FILE=/var/run/breakside-backup.lock\n', `LOCK_FILE=${base}/lock\n`);
    put('[[ $EUID -eq 0 ]]', '[[ 0 -eq 0 ]]');
    put('| /usr/sbin/sendmail ', `| ${base}/bin/sendmail `);
    return text;
}

/** A server in a directory: app/ belongs to the account "svc", app/data holds three files, outside/ is somebody else's. */
function sandbox(t) {
    const base = realpathSync(mkdtempSync(join(tmpdir(), 'backup-script-')));
    t.after(() => rmSync(base, { recursive: true, force: true }));
    const at = (...path) => join(base, ...path);
    for (const dir of ['bin', 'etc', 'app/data/games', 'app/backup-state', 'outside/folder']) {
        mkdirSync(at(dir), { recursive: true });
    }
    for (const [name, body] of Object.entries(STAND_INS)) {
        writeFileSync(at('bin', name), `#!/bin/bash\n${body}\n`, { mode: 0o755 });
    }
    writeFileSync(at('backup-data.sh'), copyForSandbox(base));
    writeFileSync(at('owned'), `${at('app')}\n`);
    writeFileSync(at('open'), '');
    for (const name of ['teams.json', 'games/one.json', 'games/two.json']) writeFileSync(at('app/data', name), `app: ${name}\n`);
    writeFileSync(at('outside/file.json'), 'not the app\'s\n');
    writeFileSync(at('outside/folder/inner.json'), 'not the app\'s\n');
    const settings = (extra = {}) => writeFileSync(at('etc/backup.env'), Object.entries({
        BACKUP_BUCKET: 'test-bucket',
        BREAKSIDE_DATA_DIR: at('app/data'),
        BACKUP_SNAPSHOT_DIR: at('snapshots'),
        BACKUP_MIN_FILES: '3',
        ...extra,
    }).map(([name, value]) => `${name}='${value}'\n`).join(''));
    settings();
    const text = path => (existsSync(at(path)) ? readFileSync(at(path), 'utf8') : '');
    return {
        at, settings, text,
        run(...args) {
            const done = spawnSync('bash', [at('backup-data.sh'), ...args], {
                encoding: 'utf8',
                timeout: 60_000,
                env: { PATH: process.env.PATH, SANDBOX: base, HOME: base },
            });
            return { code: done.status, out: done.stdout, err: done.stderr };
        },
        /** The calls of aws so far, each as "account: arguments". */
        calls: () => text('aws.log').split('\n').filter(Boolean),
        syncs: () => text('aws.log').split('\n').filter(line => line.includes(': s3 sync ')),
        /** The files under a prefix of the bucket, sorted. */
        uploaded: prefix => (existsSync(at('bucket', prefix))
            ? readdirSync(at('bucket', prefix), { recursive: true, withFileTypes: true })
                .filter(entry => entry.isFile())
                .map(entry => join(entry.parentPath, entry.name).slice(at('bucket', prefix).length + 1)).sort()
            : []),
    };
}

const now = () => Math.floor(Date.now() / 1000);
const DAY = 86400;
const APP_FILES = ['games/one.json', 'games/two.json', 'teams.json'];

test('bash can read the script', () => {
    const done = spawnSync('bash', ['-n', SCRIPT], { encoding: 'utf8' });
    assert.equal(done.status, 0, done.stderr);
});

test('a plain run mirrors the data as its owner, and root writes the status object and the time', t => {
    const box = sandbox(t);
    const done = box.run();
    assert.equal(done.code, 0, done.err);
    assert.equal(done.err, '');
    assert.deepEqual(box.uploaded('data'), APP_FILES);
    const statusFile = box.calls().at(-1).split(' ')[3];
    assert.ok(!existsSync(statusFile), 'the temporary file is gone');
    assert.deepEqual(box.calls(), [
        'root: sts get-caller-identity',
        'svc: sts get-caller-identity',
        `svc: s3 sync ${box.at('app/data')}/ s3://test-bucket/data/ --delete --no-follow-symlinks`
            + ' --exclude *.tmp --exclude .writable-probe-* --no-progress --sse AES256',
        `root: s3 cp ${statusFile} s3://test-bucket/_status/last-success.json`
            + ' --content-type application/json --sse AES256 --only-show-errors',
    ]);
    assert.match(done.out, /starting backup: 3 files in \S+ -> s3:\/\/test-bucket\/data\/\n/);
    assert.match(done.out, /sync complete: 3 object\(s\) uploaded\n/);
    assert.match(done.out, /backup OK: 3 files present, 3 uploaded, bucket s3:\/\/test-bucket\n$/);
    assert.match(box.text('install.log'), /^-d -o root -g root -m 700 \S+\/state\n$/);
    assert.match(box.text('state/last-success'), /^\d{10}\n$/);
    assert.equal(box.text('mail'), '');
});

test('a dry run uploads nothing and keeps no time', t => {
    const box = sandbox(t);
    const done = box.run('--dry-run');
    assert.equal(done.code, 0, done.err);
    assert.match(done.out, /s3:\/\/test-bucket\/data\/ \(dry run\)\n/);
    assert.equal(box.syncs().length, 1);
    assert.match(box.syncs()[0], / --dryrun$/);
    assert.ok(!existsSync(box.at('bucket')));
    assert.ok(!existsSync(box.at('state')));
});

// ── links ──────────────────────────────────────────────────────────────

test('links in the data directory are skipped, counted, and nothing behind them is read', t => {
    const box = sandbox(t);
    symlinkSync(box.at('outside/file.json'), box.at('app/data/a-file'));
    symlinkSync(box.at('outside/file.json'), box.at('app/data/games/three.json'));
    symlinkSync(box.at('outside/folder'), box.at('app/data/a-folder'));
    symlinkSync(box.at('outside/nothing-here'), box.at('app/data/dangling'));
    const done = box.run();
    assert.equal(done.code, 0, done.err);
    assert.deepEqual(box.uploaded('data'), APP_FILES);
    assert.match(done.err, /WARNING: 4 symbolic link\(s\) in \S+ skipped/);
    assert.match(done.out, /backup OK: 3 files present, 3 uploaded/);
    assert.equal(box.text('outside/file.json'), 'not the app\'s\n');
    assert.deepEqual(readdirSync(box.at('outside'), { recursive: true }).sort(), ['file.json', 'folder', 'folder/inner.json']);
});

test('a data directory that is itself a link is refused, with or without a slash at the end', t => {
    const box = sandbox(t);
    symlinkSync(box.at('app/data'), box.at('app/link'));
    for (const path of [box.at('app/link'), `${box.at('app/link')}/`, `${box.at('app/link')}//`]) {
        box.settings({ BREAKSIDE_DATA_DIR: path });
        const done = box.run();
        assert.equal(done.code, 2, path);
        assert.match(done.err, /must be the full path of a real directory/);
    }
    assert.deepEqual(box.calls(), []);
    assert.match(box.text('mail'), /Subject: \[Breakside\] DATA BACKUP FAILED \(exit 2\)/);
});

test('a slash at the end of a real data directory changes nothing', t => {
    const box = sandbox(t);
    box.settings({ BREAKSIDE_DATA_DIR: `${box.at('app/data')}/` });
    assert.equal(box.run().code, 0);
    assert.ok(box.syncs()[0].startsWith(`svc: s3 sync ${box.at('app/data')}/ s3://`));
});

test('a data directory that is replaced during the sync makes the run fail', t => {
    const box = sandbox(t);
    writeFileSync(box.at('during-sync'), 'mv app/data app/data.old; mkdir app/data\n');
    const done = box.run();
    assert.equal(done.code, 5);
    assert.match(done.err, /was replaced by another directory during the sync/);
    assert.equal(box.text('state/last-success'), '');
});

// ── whose rights ───────────────────────────────────────────────────────

test('a data directory of root\'s is read as root, but only if nobody else can change its path', t => {
    const box = sandbox(t);
    writeFileSync(box.at('owned'), '');
    assert.equal(box.run().code, 0);
    assert.ok(box.syncs()[0].startsWith('root: '));

    writeFileSync(box.at('open'), `${box.at('app')}\n`);
    const done = box.run();
    assert.equal(done.code, 2);
    assert.match(done.err, /is root's, but another account can change it or a folder above it/);
    assert.equal(box.syncs().length, 1);
});

test('a file the owner cannot read stops the run before anything is uploaded or removed', { skip: process.getuid?.() === 0 }, t => {
    const box = sandbox(t);
    writeFileSync(box.at('app/data/closed.json'), 'x');
    chmodSync(box.at('app/data/closed.json'), 0);
    const done = box.run();
    assert.equal(done.code, 2);
    assert.match(done.err, /ERROR: 1 file\(s\) or folder\(s\) in \S+ cannot be read by svc/);
    assert.deepEqual(box.calls(), []);
});

test('an owner without the instance role stops the run', t => {
    const box = sandbox(t);
    writeFileSync(box.at('no-role-for-svc'), '');
    const done = box.run();
    assert.equal(done.code, 4);
    assert.match(done.err, /no usable AWS credentials for svc/);
    assert.deepEqual(box.syncs(), []);
});

test('settings that another account can change are not read', t => {
    const box = sandbox(t);
    writeFileSync(box.at('open'), `${box.at('etc')}\n`);
    const done = box.run();
    assert.equal(done.code, 2);
    assert.match(done.err, /backup\.env was not read/);
    assert.deepEqual(box.calls(), []);
});

test('too few files stop the run, and a line break in a name does not count as another file', t => {
    const box = sandbox(t);
    box.settings({ BACKUP_MIN_FILES: '5' });
    writeFileSync(box.at('app/data/a\nb\nc'), '');
    const done = box.run();
    assert.equal(done.code, 3);
    assert.match(done.err, /only 4 files in/);
    assert.deepEqual(box.calls(), []);
});

test('a second run at the same time is skipped', t => {
    const box = sandbox(t);
    writeFileSync(box.at('locked'), '');
    const done = box.run();
    assert.equal(done.code, 0);
    assert.match(done.err, /another backup run holds/);
    assert.deepEqual(box.calls(), []);
});

// ── the time of the last good run ──────────────────────────────────────

test('a last good run of five days ago is reported by mail; one of yesterday is not', t => {
    const box = sandbox(t);
    mkdirSync(box.at('state'));
    writeFileSync(box.at('state/last-success'), `${now() - DAY}\n`);
    assert.equal(box.run().code, 0);
    assert.equal(box.text('mail'), '');
    writeFileSync(box.at('state/last-success'), `${now() - 5 * DAY}\n`);
    assert.equal(box.run().code, 0);
    assert.match(box.text('mail'), /Subject: \[Breakside\] Data backup had been stale for 5 days/);
    assert.ok(Number(box.text('state/last-success')) >= now() - 60);
});

// Bash arithmetic would work out the first four.
const NOT_A_TIME = ['5+5', 'SECONDS', '0x10', '0755', '08', '-5', '', 'yesterday', '1700000000 1', '1700000000\n1', '99999999999'];

test('a stored time that is not a plain number is reported, not used, and replaced', t => {
    const box = sandbox(t);
    mkdirSync(box.at('state'));
    for (const value of NOT_A_TIME) {
        writeFileSync(box.at('state/last-success'), value);
        const done = box.run();
        assert.equal(done.code, 0, JSON.stringify(value));
        assert.match(done.err, /state\/last-success does not hold a time in the past/, JSON.stringify(value));
        assert.equal(box.text('mail'), '', JSON.stringify(value));
        assert.match(box.text('state/last-success'), /^\d{10}\n$/, JSON.stringify(value));
    }
});

test('a time in the old place is carried over once, and the old file is left as it was', t => {
    const box = sandbox(t);
    const old = `${now() - 4 * DAY}\n`;
    writeFileSync(box.at('app/backup-state/last-success'), old);
    const first = box.run();
    assert.equal(first.code, 0, first.err);
    assert.match(first.out, /time of the previous backup carried over from/);
    assert.match(box.text('mail'), /stale for 4 days/);
    assert.equal(box.text('app/backup-state/last-success'), old);

    const mail = box.text('mail');
    const second = box.run();
    assert.equal(second.code, 0);
    assert.doesNotMatch(second.out, /carried over/);
    assert.equal(box.text('mail'), mail);
});

test('what is no time in the old place is not carried over', t => {
    const box = sandbox(t);
    for (const value of ['5+5', '', 'yesterday']) {
        rmSync(box.at('state'), { recursive: true, force: true });
        writeFileSync(box.at('app/backup-state/last-success'), value);
        const done = box.run();
        assert.equal(done.code, 0, JSON.stringify(value));
        assert.match(done.err, /backup-state\/last-success does not hold a time in the past/, JSON.stringify(value));
        assert.equal(box.text('mail'), '', JSON.stringify(value));
        assert.equal(box.text('app/backup-state/last-success'), value);
    }
});

// ── local snapshots ────────────────────────────────────────────────────

/** Three snapshots: a new one, one past the 30 days, and a link to a file elsewhere. */
function withSnapshots(box) {
    mkdirSync(box.at('snapshots'));
    writeFileSync(box.at('snapshots/new.tgz'), 'new');
    writeFileSync(box.at('snapshots/old.tgz'), 'old');
    utimesSync(box.at('snapshots/old.tgz'), now() - 40 * DAY, now() - 40 * DAY);
    symlinkSync(box.at('outside/file.json'), box.at('snapshots/link.tgz'));
}

test('snapshots are shipped without following links, and old ones pruned after that', t => {
    const box = sandbox(t);
    withSnapshots(box);
    const done = box.run();
    assert.equal(done.code, 0, done.err);
    assert.deepEqual(box.uploaded('snapshots'), ['new.tgz', 'old.tgz']);
    assert.equal(box.syncs()[1], `root: s3 sync ${box.at('snapshots')}/ s3://test-bucket/snapshots/`
        + ' --exclude * --include *.tgz --no-follow-symlinks --no-progress --sse AES256');
    assert.match(done.out, /pruned 1 local snapshot\(s\) older than 30 days/);
    assert.deepEqual(readdirSync(box.at('snapshots')).sort(), ['link.tgz', 'new.tgz']);
});

test('snapshots in a folder of another account\'s are handled with that account\'s rights', t => {
    const box = sandbox(t);
    withSnapshots(box);
    writeFileSync(box.at('owned'), `${box.at('app')}\n${box.at('snapshots')}\n`);
    assert.equal(box.run().code, 0);
    assert.ok(box.syncs()[1].startsWith('svc: s3 sync '));
});

test('snapshots of root\'s that another account can change are left alone, and the run still succeeds', t => {
    const box = sandbox(t);
    withSnapshots(box);
    writeFileSync(box.at('open'), `${box.at('snapshots')}\n`);
    const done = box.run();
    assert.equal(done.code, 0);
    assert.match(done.err, /snapshot tarballs NOT synced and NOT pruned/);
    assert.equal(box.syncs().length, 1);
    assert.deepEqual(readdirSync(box.at('snapshots')).sort(), ['link.tgz', 'new.tgz', 'old.tgz']);
});
