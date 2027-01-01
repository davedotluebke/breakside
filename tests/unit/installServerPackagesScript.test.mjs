/*
 * scripts/install-server-packages.sh: how it starts pip, what it refuses
 * before it does, and when it restarts the service.
 *
 * The script is written for the server (root, /opt/breakside, systemd). Here
 * a copy of it runs in a scratch folder: its checkout is a small repository
 * there, the check for root is taken out, and systemctl, curl, journalctl
 * and sleep are stand-ins that write down that they were called. Git is the
 * real one.
 *
 * The venv's interpreter is a stand-in too. It writes down every call with
 * its arguments, its whole environment and its umask, and then plays pip from a list of
 * what is "installed" (state/installed.txt): `freeze` prints the list, a dry
 * run reports what differs from the lock, an install changes the list, and a
 * file in state/ makes a step fail (dry-run-fails, install-fails,
 * install-fails-halfway, check-fails). The one piece of Python the script
 * runs itself (it reads pip's report) is run by a real interpreter.
 *
 * So these tests say what the script asks pip for, and what it does with the
 * answers. That pip, given those arguments, refuses a file whose hash is not
 * in the lock is pip's own doing; it was tried by hand when the script was
 * written and is tried again on a server with the look-only mode.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
    chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, renameSync, rmSync,
    symlinkSync, utimesSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { pythonStarts } from './shellPythonStarts.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT_PATH = join(repoRoot, 'scripts', 'install-server-packages.sh');
const SCRIPT = readFileSync(SCRIPT_PATH, 'utf8');
const REAL_LOCK = readFileSync(join(repoRoot, 'breakside_server', 'requirements.lock'), 'utf8');

const REAL_PYTHON = spawnSync('python3', ['-I', '-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).stdout.trim();

const digest = letter => letter.repeat(64);
const LOCK = `# A small set.
certifi==2026.10.19 \\
    --hash=sha256:${digest('a')}
pydantic_core==2.27.2 \\
    --hash=sha256:${digest('b')} \\
    --hash=sha256:${digest('c')}
# Added later.
PyYAML==6.0.3 \\
    --hash=sha256:${digest('d')}
`;
const AS_THE_LOCK = 'certifi==2026.10.19\npip==26.2.1\npydantic_core==2.27.2\nPyYAML==6.0.3\n';
const BEHIND = 'certifi==2025.11.12\npip==26.2.1\npydantic_core==2.27.2\n';

// pip, played from state/installed.txt. Its arguments are sys.argv[2:].
const PLAYED_PIP = String.raw`
import json, os, re, sys
state, args = sys.argv[1], sys.argv[2:]
assert args[:3] == ['-I', '-m', 'pip'], args
rest = args[3:]
at = lambda name: os.path.join(state, name)
norm = lambda name: re.sub(r'[-_.]+', '-', name).lower()
installed = [line.split('==') for line in open(at('installed.txt')).read().split()]
if '--version' in rest:
    print('pip 26.2.1 from /somewhere/site-packages/pip (python 3.12)')
    sys.exit(0)
command = next(arg for arg in rest if not arg.startswith('-'))
if command == 'freeze':
    sys.stdout.write(''.join('%s==%s\n' % tuple(pair) for pair in installed))
    sys.exit(0)
if command == 'check':
    if os.path.exists(at('check-fails')):
        print('fastapi 0.124.2 requires starlette, which is not installed.')
        sys.exit(1)
    print('No broken requirements found.')
    sys.exit(0)
assert command == 'install', rest
lock = open(rest[rest.index('-r') + 1]).read()
have = {norm(name): version for name, version in installed}
todo = [(name, version, first) for name, version, first in re.findall(r'^([A-Za-z0-9._-]+)==(\S+) \\\n +--hash=sha256:([0-9a-f]{64})', lock, re.M)
        if have.get(norm(name)) != version]
if '--dry-run' in rest:
    if os.path.exists(at('dry-run-fails')):
        print('ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE.')
        sys.exit(1)
    report = {'version': '1', 'install': [{
        'metadata': {'name': name, 'version': version},
        'download_info': {'url': 'https://files.example/packages/%s-%s-py3-none-any.whl' % (name, version),
                          'archive_info': {'hashes': {'sha256': first}}},
    } for name, version, first in todo]}
    json.dump(report, open(rest[rest.index('--report') + 1], 'w'))
    sys.exit(0)
# The real thing. What copies of the venv are there at this moment?
open(at('copies-at-install'), 'w').write('\n'.join(sorted(name for name in os.listdir(os.path.dirname(state)) if '-venv-' in name)))
if os.path.exists(at('install-fails')):
    print('ERROR: Could not install packages due to an OSError')
    sys.exit(1)
halfway = os.path.exists(at('install-fails-halfway'))
for name, version, _ in (todo[:1] if halfway else todo):
    installed = [pair for pair in installed if norm(pair[0]) != norm(name)] + [[name, version]]
open(at('installed.txt'), 'w').write(''.join('%s==%s\n' % tuple(pair) for pair in sorted(installed, key=lambda pair: pair[0].lower())))
if halfway:
    print('ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device')
    sys.exit(1)
print('Successfully installed ' + ' '.join('%s-%s' % (name, version) for name, version, _ in todo))
`;

/**
 * A scratch folder that stands for the server: box/ is the checkout with the
 * lock committed and a venv, state/ is what the stand-ins keep.
 */
function scratchServer(t, { lock = LOCK, installed = AS_THE_LOCK, commitLock = true } = {}) {
    const root = realpathSync(mkdtempSync(join(tmpdir(), 'install-packages-')));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const [box, bin, state] = ['box', 'bin', 'state'].map(name => join(root, name));
    const lockPath = join(box, 'breakside_server', 'requirements.lock');
    // Its own environment: no git setting of this machine, or of a hook that runs the tests.
    const env = {
        PATH: `${bin}:${process.env.PATH}`, HOME: root, LC_ALL: 'C',
        GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1',
        GIT_AUTHOR_NAME: 'Alice', GIT_AUTHOR_EMAIL: 'alice@example.com',
        GIT_COMMITTER_NAME: 'Alice', GIT_COMMITTER_EMAIL: 'alice@example.com',
    };
    const git = (...args) => {
        const done = spawnSync('git', ['-C', box, ...args], { env, encoding: 'utf8' });
        assert.equal(done.status, 0, `git ${args.join(' ')}: ${done.stderr}`);
    };
    const standIn = (path, body) => {
        mkdirSync(dirname(path), { recursive: true });
        writeFileSync(path, `#!/bin/bash\n${body}\n`);
        chmodSync(path, 0o755);
    };

    mkdirSync(join(box, 'breakside_server'), { recursive: true });
    mkdirSync(state);
    git('init', '-q', '-b', 'main');
    writeFileSync(join(box, '.gitignore'), 'venv/\n');
    writeFileSync(join(box, 'breakside_server', 'main.py'), 'X = 1\n');
    writeFileSync(lockPath, lock);
    git('add', '.gitignore', 'breakside_server/main.py', ...(commitLock ? ['breakside_server/requirements.lock'] : []));
    git('commit', '-q', '-m', 'a change');

    writeFileSync(join(state, 'installed.txt'), installed);
    writeFileSync(join(state, 'played_pip.py'), PLAYED_PIP);
    writeFileSync(join(state, 'calls'), '');
    const noted = name => `echo "${name} $*" >> "${state}/calls"`;
    standIn(join(bin, 'systemctl'), `${noted('systemctl')}\nprintf '%s' "\${LC_ALL:-}" > "${state}/locale"\nif [[ $1 == is-active ]]; then cat "${state}/is-active" 2>/dev/null || echo active; fi`);
    standIn(join(bin, 'curl'), `${noted('curl')}\ncat "${state}/health" 2>/dev/null || printf 200`);
    standIn(join(bin, 'journalctl'), noted('journalctl'));
    standIn(join(bin, 'sleep'), noted('sleep'));
    // The interpreter: the call (its first line) and its environment are written down first.
    standIn(join(box, 'venv', 'bin', 'python'), `echo "python $*" | head -1 >> "${state}/calls"
number=$(grep -c '^python ' "${state}/calls")
env > "${state}/env.$number"
umask > "${state}/umask.$number"
if [[ $2 == -c ]]; then exec "${REAL_PYTHON}" -I -c "$3" "\${@:4}"; fi
exec "${REAL_PYTHON}" -I "${state}/played_pip.py" "${state}" "$@"`);
    writeFileSync(join(box, 'venv', 'pyvenv.cfg'), 'home = /usr/bin\ninclude-system-site-packages = false\nversion = 3.12.14\n');
    writeFileSync(join(box, 'venv', 'as-it-was'), installed);

    // The script itself, but for where it works and who may run it.
    const swap = (text, from, to) => {
        assert.equal(text.split(from).length, 2, `not found once in the script: ${from}`);
        return text.replace(from, () => to);
    };
    const copy = join(root, 'install-server-packages.sh');
    writeFileSync(copy, swap(swap(SCRIPT, '\nREPO=/opt/breakside\n', `\nREPO="${box}"\n`), '[[ $EUID -eq 0 ]]', 'true'));

    const text = path => (existsSync(path) ? readFileSync(path, 'utf8') : '');
    return {
        root, box, state, lockPath, git,
        flag: name => writeFileSync(join(state, name), ''),
        answer: (name, value) => writeFileSync(join(state, name), value),
        installed: () => text(join(state, 'installed.txt')),
        /** The locale the service's tools were last started in. */
        locale: () => text(join(state, 'locale')),
        /** The copies of the venv beside the checkout. */
        copies: () => readdirSync(root).filter(name => name.includes('-venv-')).sort(),
        /** Runs the script from `/`, with the script on standard input as a pipe through ssh has it. */
        run(args = [], extraEnv = {}, { umask } = {}) {
            writeFileSync(join(state, 'calls'), '');
            const shell = umask ? ['-c', `umask ${umask} && exec bash -s -- "$@"`, 'bash', ...args] : ['-s', '--', ...args];
            const done = spawnSync('bash', shell, {
                cwd: '/', env: { ...env, ...extraEnv }, encoding: 'utf8', input: readFileSync(copy, 'utf8'), timeout: 60_000,
            });
            const calls = text(join(state, 'calls')).split('\n').filter(Boolean);
            const plain = (done.stdout + done.stderr).replace(/\x1b\[\d*m/g, '');
            return {
                status: done.status, out: plain, calls,
                last: done.stdout.trimEnd().split('\n').at(-1).replace(/\x1b\[\d*m/g, ''),
                /** The calls of pip, each without the part that is the same for all. */
                pip: calls.filter(call => call.startsWith(`python ${PIP}`)).map(call => call.slice(`python ${PIP} `.length)),
                services: calls.filter(call => !call.startsWith('python ')),
                /** The umask each call of the interpreter was started with. */
                umasks: calls.filter(call => call.startsWith('python ')).map((call, index) => text(join(state, `umask.${index + 1}`)).trim()),
                /** The environment each call of the interpreter was started with, bash's own additions left out. */
                environments: calls.filter(call => call.startsWith('python ')).map((call, index) => ({
                    call,
                    env: Object.fromEntries(text(join(state, `env.${index + 1}`)).split('\n').filter(Boolean)
                        .map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)])
                        .filter(([name]) => !['PWD', 'OLDPWD', 'SHLVL', '_'].includes(name))),
                })),
            };
        },
    };
}

// How every call of pip begins, and what an install from the lock adds.
const PIP = '-I -m pip --isolated --no-input --disable-pip-version-check --no-cache-dir --require-virtualenv';
const fromLock = server => `install --require-hashes --only-binary :all: --no-deps --index-url https://pypi.org/simple --compile --progress-bar off -r ${server.lockPath}`;
const DRY_RUN = / --dry-run --report \S+\/report\.json$/;
const RESTART = [
    'systemctl restart breakside', 'sleep 5', 'systemctl is-active breakside',
    'curl -s -o /dev/null -w %{http_code} --max-time 10 http://127.0.0.1:8000/health',
    'journalctl -u breakside --since 2 minutes ago --no-pager',
];

/** The run stopped with the message given, before the interpreter or the service was touched. */
function assertRefused(ran, message) {
    assert.equal(ran.status, 1, ran.out);
    assert.match(ran.out, message);
    assert.deepEqual(ran.calls, [], 'something was started');
}

// ── the script as text ─────────────────────────────────────────────────

test('bash can read the script, and it is all read before any of it runs', () => {
    const done = spawnSync('bash', ['-n', SCRIPT_PATH], { encoding: 'utf8' });
    assert.equal(done.status, 0, done.stderr);
    // The script arrives on standard input: everything is in main(), called
    // on the last line with nothing to read.
    assert.equal(SCRIPT.trimEnd().split('\n').at(-1), 'main "$@" </dev/null');
    assert.match(SCRIPT, /^set -euo pipefail$/m);
    assert.match(SCRIPT, /^\s+\[\[ \$EUID -eq 0 \]\] \|\| fail /m);
});

test('every Python the script starts is started in isolated mode', () => {
    const starts = pythonStarts(SCRIPT);
    for (const { line, isolated } of starts) assert.ok(isolated, `started without -I: ${line}`);
    // The interpreter is named in two places: where pip's command is put
    // together, and where pip's report is read.
    assert.equal(starts.length, 2, starts.map(({ line }) => line).join('\n'));
    assert.ok(starts[0].line.startsWith(`"$VENV_PY" ${PIP}`), starts[0].line);
    assert.ok(starts[1].line.startsWith('"$VENV_PY" -I -c '), starts[1].line);
});

// ── looking ────────────────────────────────────────────────────────────

test('with no argument it only looks: pip is asked for a dry run from the lock, with every check on', t => {
    const server = scratchServer(t);
    const ran = server.run();
    assert.equal(ran.status, 0, ran.out);
    assert.equal(ran.pip.length, 4, ran.calls.join('\n'));
    assert.deepEqual(ran.pip.slice(0, 2), ['--version', 'freeze --all']);
    assert.ok(ran.pip[2].startsWith(`${fromLock(server)} --dry-run --report `), ran.pip[2]);
    assert.match(ran.pip[2], DRY_RUN);
    assert.equal(ran.pip[3], 'check');
    assert.deepEqual(ran.services, []);
    assert.match(ran.out, /^mode     : look only, nothing is changed\ncheckout : [0-9a-f]{7,} a change\nlock     : [0-9a-f]{12}  breakside_server\/requirements\.lock, 3 requirements\ninstaller: pip 26\.2\.1 /);
    assert.match(ran.out, /installed and not in the lock \(an install leaves these as they are\):\n  pip 26\.2\.1\n/);
    assert.equal(ran.last, 'looked only: all 3 requirements of the lock are installed — an install would change nothing, no restart needed');
    assert.equal(server.installed(), AS_THE_LOCK);
    assert.deepEqual(server.copies(), []);
});

test('--look is the same as no argument', t => {
    const server = scratchServer(t);
    const ran = server.run(['--look']);
    assert.equal(ran.status, 0, ran.out);
    assert.match(ran.last, /^looked only: /);
});

test('pip gets nothing from the environment it is started in', t => {
    const server = scratchServer(t, { installed: BEHIND });
    writeFileSync(join(server.root, 'pip.conf'), '[global]\nextra-index-url = https://example.com/simple\n');
    const ran = server.run(['--install'], {
        PIP_INDEX_URL: 'https://example.com/simple', PIP_EXTRA_INDEX_URL: 'https://example.com/simple',
        PIP_CONFIG_FILE: join(server.root, 'pip.conf'), PIP_REQUIRE_HASHES: '0', PIP_NO_DEPS: '0', PIP_ONLY_BINARY: '',
        PIP_NO_BINARY: ':all:', PIP_FIND_LINKS: '/tmp/wheels', PIP_TRUSTED_HOST: 'example.com', PIP_PRE: '1',
        PIP_TARGET: '/tmp/elsewhere', PIP_CERT: '/tmp/ca.pem', PIP_PROXY: 'http://example.com:3128',
        PYTHONPATH: '/tmp/modules', PYTHONSTARTUP: '/tmp/startup.py', PYTHONHOME: '/tmp/home',
        HTTPS_PROXY: 'http://example.com:3128', https_proxy: 'http://example.com:3128', ALL_PROXY: 'http://example.com:3128',
        REQUESTS_CA_BUNDLE: '/tmp/ca.pem', SSL_CERT_FILE: '/tmp/ca.pem', XDG_CONFIG_HOME: server.root, XDG_CONFIG_DIRS: server.root,
        VIRTUAL_ENV: '/tmp/another-venv', TMPDIR: '/tmp',
    });
    assert.equal(ran.status, 0, ran.out);
    const ofPip = ran.environments.filter(({ call }) => call.startsWith(`python ${PIP}`));
    assert.equal(ofPip.length, 6, ran.calls.join('\n'));
    for (const { call, env } of ofPip) {
        assert.deepEqual(env, { HOME: '/nonexistent', PATH: '/usr/bin:/bin', PIP_CONFIG_FILE: '/dev/null', TMPDIR: '/var/tmp' }, call);
    }
});

test('what root installs stays readable by the service: pip runs with umask 022, whatever the caller has', t => {
    const server = scratchServer(t, { installed: BEHIND });
    const ran = server.run(['--install'], {}, { umask: '077' });
    assert.equal(ran.status, 0, ran.out);
    assert.equal(ran.umasks.length, 7, ran.calls.join('\n'));
    assert.deepEqual([...new Set(ran.umasks)], ['0022']);
});

test('the script works in the C locale, whatever the caller has', t => {
    // What a letter is, and the words a tool answers in, do not depend on
    // the shell the script was piped into.
    const server = scratchServer(t, { installed: BEHIND });
    const ran = server.run(['--install'], { LC_ALL: 'en_US.UTF-8', LANG: 'de_DE.UTF-8', LC_COLLATE: 'de_DE.UTF-8' });
    assert.equal(ran.status, 0, ran.out);
    assert.equal(server.locale(), 'C');
});

test('a look says what an install would change, and changes nothing', t => {
    const server = scratchServer(t, { installed: BEHIND });
    const ran = server.run();
    assert.equal(ran.status, 0, ran.out);
    assert.match(ran.out, /an install would change 2 of the 3:\n/);
    assert.ok(ran.out.includes(`  certifi 2025.11.12 -> 2026.10.19   certifi-2026.10.19-py3-none-any.whl  sha256:${digest('a')}\n`), ran.out);
    assert.ok(ran.out.includes(`  PyYAML (not installed) -> 6.0.3   PyYAML-6.0.3-py3-none-any.whl  sha256:${digest('d')}\n`), ran.out);
    assert.doesNotMatch(ran.out, /pydantic/);
    assert.equal(ran.last, "looked only: an install would change 2 package(s) — nothing was changed. To install: the same command with 'sudo bash -s -- --install' (it restarts breakside)");
    assert.equal(ran.pip.length, 3);
    assert.match(ran.pip[2], DRY_RUN);
    assert.deepEqual(ran.services, []);
    assert.equal(server.installed(), BEHIND);
    assert.deepEqual(server.copies(), []);
});

// ── installing ─────────────────────────────────────────────────────────

test('--install copies the venv, installs with every check on, checks the set, restarts, and ends with the line that is looked for', t => {
    const server = scratchServer(t, { installed: BEHIND });
    const ran = server.run(['--install']);
    assert.equal(ran.status, 0, ran.out);
    assert.deepEqual(ran.pip.map(call => call.replace(DRY_RUN, ' --dry-run --report R')), [
        '--version', 'freeze --all', `${fromLock(server)} --dry-run --report R`,
        fromLock(server), 'freeze --all', 'check',
    ]);
    assert.deepEqual(ran.services, RESTART);
    assert.equal(server.installed(), AS_THE_LOCK);
    // The copy was there before pip changed anything, and holds the venv as it was.
    const copies = server.copies();
    assert.equal(copies.length, 1);
    assert.match(copies[0], /^box-venv-before-\d{8}T\d{6}Z$/);
    assert.equal(readFileSync(join(server.state, 'copies-at-install'), 'utf8'), copies[0]);
    assert.equal(readFileSync(join(server.root, copies[0], 'as-it-was'), 'utf8'), BEHIND);
    assert.match(ran.out, /changed \(< before, > now\):\n< certifi==2025\.11\.12\n> certifi==2026\.10\.19\n> PyYAML==6\.0\.3\n/);
    assert.ok(ran.out.includes(`the venv as it was is kept at ${join(server.root, copies[0])}`));
    assert.equal(ran.last, 'installed 2 package(s), breakside restarted, service active, health 200');

    // A second run finds nothing to do, restarts nothing, and names the copy that is still there.
    const again = server.run(['--install']);
    assert.equal(again.status, 0, again.out);
    assert.equal(again.last, 'nothing to install: all 3 requirements of the lock are installed — nothing was changed, no restart needed');
    assert.ok(again.out.includes(`kept from an earlier run (delete it when it is no longer wanted): ${join(server.root, copies[0])}\n`));
    assert.deepEqual(again.services, []);
    assert.equal(again.pip.length, 4);
    assert.deepEqual(server.copies(), copies);
});

test('a dry run that fails stops both modes with nothing changed', t => {
    const server = scratchServer(t, { installed: BEHIND });
    server.flag('dry-run-fails');
    for (const args of [[], ['--install']]) {
        const ran = server.run(args);
        assert.equal(ran.status, 1, ran.out);
        assert.match(ran.out, /THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE\.\nERROR: the dry run failed \(above\) — nothing was changed\n$/);
        assert.equal(ran.pip.length, 3);
        assert.deepEqual(ran.services, []);
        assert.deepEqual(server.copies(), []);
        assert.equal(server.installed(), BEHIND);
    }
});

test('an install that fails before it changes anything: no restart, and the copy is not needed', t => {
    const server = scratchServer(t, { installed: BEHIND });
    server.flag('install-fails');
    const ran = server.run(['--install']);
    assert.equal(ran.status, 1, ran.out);
    assert.match(ran.out, /THE INSTALL FAILED — NOT RESTARTING\n No package changed: the venv is as it was/);
    assert.doesNotMatch(ran.out, /The way back/);
    assert.deepEqual(ran.services, []);
    assert.equal(server.installed(), BEHIND);
    assert.ok(ran.out.includes(`sudo rm -rf ${join(server.root, server.copies()[0])}\n`));
});

test('an install that fails halfway: no restart, and the way back to the copy is spelled out', t => {
    const server = scratchServer(t, { installed: BEHIND });
    server.flag('install-fails-halfway');
    const ran = server.run(['--install']);
    assert.equal(ran.status, 1, ran.out);
    assert.match(ran.out, /THE INSTALL FAILED — NOT RESTARTING\n Some packages are new and some are not\./);
    assert.deepEqual(ran.services, []);
    assert.notEqual(server.installed(), BEHIND);
    assert.notEqual(server.installed(), AS_THE_LOCK);
    const [copy] = server.copies();
    const stamp = copy.slice('box-venv-before-'.length);
    assert.ok(ran.out.includes([
        ' The way back, to the venv as it was before this run:',
        '   sudo systemctl stop breakside',
        `   sudo mv ${server.box}/venv ${server.box}-venv-failed-${stamp}`,
        `   sudo mv ${join(server.root, copy)} ${server.box}/venv`,
        '   sudo systemctl start breakside',
        "   curl -s -o /dev/null -w '%{http_code}\\n' http://127.0.0.1:8000/health",
    ].join('\n')), ran.out);
    assert.equal(readFileSync(join(server.root, copy, 'as-it-was'), 'utf8'), BEHIND);
});

test('a set that does not fit together is not restarted onto', t => {
    const server = scratchServer(t, { installed: BEHIND });
    server.flag('check-fails');
    const ran = server.run(['--install']);
    assert.equal(ran.status, 1, ran.out);
    assert.match(ran.out, /fastapi 0\.124\.2 requires starlette, which is not installed\.\n=+\n THE INSTALLED SET DOES NOT FIT TOGETHER \(above\) — NOT RESTARTING\n/);
    assert.match(ran.out, /The way back, to the venv as it was before this run:/);
    assert.deepEqual(ran.services, []);
    assert.equal(server.copies().length, 1);

    // The same, found by a look when the lock's set is already installed.
    const settled = scratchServer(t);
    settled.flag('check-fails');
    const looked = settled.run();
    assert.equal(looked.status, 1);
    assert.match(looked.out, /the lock's set is installed, and the check finds it broken/);
    assert.deepEqual(looked.services, []);
});

test('a service that does not come back after the restart is reported with the way back', t => {
    for (const [name, value, said] of [
        ['is-active', 'failed\n', "breakside is 'failed', health check HTTP 200"],
        ['health', '502', "breakside is 'active', health check HTTP 502"],
    ]) {
        const server = scratchServer(t, { installed: BEHIND });
        server.answer('is-active', 'active\n');
        server.answer(name, value);
        const ran = server.run(['--install']);
        assert.equal(ran.status, 1, ran.out);
        assert.ok(ran.out.includes(` AFTER THE RESTART: ${said}\n`), ran.out);
        assert.match(ran.out, /The way back, to the venv as it was before this run:/);
        assert.doesNotMatch(ran.out, /installed 2 package\(s\)/);
        assert.equal(ran.services[0], 'systemctl restart breakside');
    }
});

// ── what stops a run before pip is started ─────────────────────────────

test('a lock with a line that is not a pinned requirement with its hashes stops the run before pip is started', t => {
    const good = `certifi==2026.10.19 \\\n    --hash=sha256:${digest('a')}\n`;
    for (const [why, lock, line] of [
        ['no hash', `${good}PyYAML==6.0.3\n`, 3],
        ['no hash, in the middle', `PyYAML==6.0.3\n${good}`, 1],
        ['a range', `certifi>=2026.10.19 \\\n    --hash=sha256:${digest('a')}\n`, 1],
        ['no version', 'certifi\n', 1],
        ['another index', `# The set.\n--extra-index-url https://example.com/simple\n${good}`, 2],
        ['another index in place of PyPI', `--index-url https://example.com/simple\n${good}`, 1],
        ['a folder of files', `--find-links /tmp/wheels\n${good}`, 1],
        ['a host that is not checked', `--trusted-host example.com\n${good}`, 1],
        ['source archives let in again', `--no-binary :all:\n${good}`, 1],
        ['a second file', `-r other.txt\n${good}`, 1],
        ['an address', `certifi @ https://example.com/certifi-2026.10.19-py3-none-any.whl \\\n    --hash=sha256:${digest('a')}\n`, 1],
        ['an extra', `uvicorn[standard]==0.33.0 \\\n    --hash=sha256:${digest('a')}\n`, 1],
        ['a marker', `certifi==2026.10.19 ; python_version < "3.13" \\\n    --hash=sha256:${digest('a')}\n`, 1],
        ['a weaker hash', `certifi==2026.10.19 \\\n    --hash=md5:${'a'.repeat(32)}\n`, 1],
        ['a short hash', `certifi==2026.10.19 \\\n    --hash=sha256:${'a'.repeat(63)}\n`, 1],
        ['an option after the hash', `certifi==2026.10.19 \\\n    --hash=sha256:${digest('a')} --no-binary certifi\n`, 1],
        ['a variable', `certifi==\${VERSION} \\\n    --hash=sha256:${digest('a')}\n`, 1],
        ['a comment between the hashes', `certifi==2026.10.19 \\\n# one of two\n    --hash=sha256:${digest('a')}\n`, 2],
        ['an end inside a requirement', `certifi==2026.10.19 \\\n    --hash=sha256:${digest('a')} \\\n`, 2],
        ['carriage returns', good.replaceAll('\n', '\r\n'), 1],
    ]) {
        const server = scratchServer(t, { lock });
        for (const args of [[], ['--install']]) {
            const ran = server.run(args);
            assertRefused(ran, /requirements\.lock are not a pinned requirement with its hashes — nothing was installed/);
            assert.match(ran.out, new RegExp(`^  line ${line}: `, 'm'), `${why}: ${ran.out}`);
        }
    }
    const empty = scratchServer(t, { lock: '# Nothing yet.\n' });
    assertRefused(empty.run(['--install']), /requirements\.lock holds no requirement — nothing was installed/);
});

test('a lock that is not the committed one stops the run', t => {
    const changed = scratchServer(t);
    writeFileSync(changed.lockPath, LOCK.replace(digest('a'), digest('e')));
    assertRefused(changed.run(['--install']), /requirements\.lock differs from the committed one — nothing was installed/);

    const untracked = scratchServer(t, { commitLock: false });
    assertRefused(untracked.run(['--install']), /breakside_server\/requirements\.lock is not a file of the repository/);

    const linked = scratchServer(t);
    renameSync(linked.lockPath, join(linked.root, 'elsewhere.lock'));
    symlinkSync(join(linked.root, 'elsewhere.lock'), linked.lockPath);
    assertRefused(linked.run(['--install']), /requirements\.lock is not a plain file/);

    // The bytes on the disk are compared, not what git would store for them:
    // pip reads the file, not the repository.
    const converted = scratchServer(t);
    converted.git('config', 'core.autocrlf', 'true');
    writeFileSync(converted.lockPath, LOCK.replaceAll('\n', '\r\n'));
    assertRefused(converted.run(['--install']), /requirements\.lock differs from the committed one — nothing was installed/);
});

test('a look leaves every file of the checkout as it was, git\'s own included', t => {
    /** Every file under the checkout, with a digest of what is in it. */
    const files = folder => readdirSync(folder, { withFileTypes: true, recursive: true })
        .filter(entry => entry.isFile())
        .map(entry => join(entry.parentPath, entry.name)).sort()
        .map(path => `${createHash('sha256').update(readFileSync(path)).digest('hex')} ${path}`);
    for (const installed of [AS_THE_LOCK, BEHIND]) {
        const server = scratchServer(t, { installed });
        // The lock was written again since git last looked, with the same
        // bytes: what a command that brings git's index up to date would note.
        utimesSync(server.lockPath, new Date('2026-01-02T03:04:05Z'), new Date('2026-01-02T03:04:05Z'));
        const before = files(server.box);
        assert.ok(before.some(line => line.endsWith('/.git/index')));
        const ran = server.run();
        assert.equal(ran.status, 0, ran.out);
        assert.match(ran.last, /^looked only: /);
        assert.deepEqual(files(server.box), before);
        assert.deepEqual(server.copies(), []);
    }
});

test('a venv that also sees the system\'s packages stops the run', t => {
    for (const cfg of ['home = /usr/bin\ninclude-system-site-packages = true\n', 'home = /usr/bin\n', null]) {
        const server = scratchServer(t, { installed: BEHIND });
        if (cfg === null) rmSync(join(server.box, 'venv', 'pyvenv.cfg'));
        else writeFileSync(join(server.box, 'venv', 'pyvenv.cfg'), cfg);
        assertRefused(server.run(['--install']), /pyvenv\.cfg does not say include-system-site-packages = false — nothing was installed/);
    }
});

test('an argument it does not know stops the run', t => {
    const server = scratchServer(t, { installed: BEHIND });
    for (const args of [['--force'], ['install'], ['--install', '--look'], ['--install', '--install'], ['--dry-run'], ['']]) {
        assertRefused(server.run(args), /^ERROR: usage: /);
    }
    assert.equal(server.installed(), BEHIND);
});

test('without a venv there is nothing to do', t => {
    const server = scratchServer(t);
    rmSync(join(server.box, 'venv', 'bin', 'python'));
    assertRefused(server.run(), /no interpreter at \S+\/venv\/bin\/python/);
});

// ── the lock of this repository ────────────────────────────────────────

test('the script reads the repository\'s own lock as the other readers do', t => {
    const pins = [...REAL_LOCK.matchAll(/^([A-Za-z0-9._-]+)==(\S+) \\$/gm)];
    assert.ok(pins.length >= 30);
    const server = scratchServer(t, { lock: REAL_LOCK, installed: pins.map(([, name, version]) => `${name}==${version}\n`).join('') });
    const ran = server.run();
    assert.equal(ran.status, 0, ran.out);
    assert.equal(ran.last, `looked only: all ${pins.length} requirements of the lock are installed — an install would change nothing, no restart needed`);
    assert.doesNotMatch(ran.out, /not in the lock/);
});
