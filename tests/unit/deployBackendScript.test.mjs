/*
 * How the backend deploy (scripts/deploy-backend.sh) starts Python, and what
 * it checks before it does.
 *
 * STARTING PYTHON. The script runs as root with the checkout as its working directory, and
 * every interpreter it starts is started in isolated mode (-I): modules come
 * from the interpreter's own library and the venv, not from the working
 * directory, and no PYTHON* setting is read. pip is held to the same, which
 * means it is run as `python -I -m pip`: its own command has no such option.
 *
 * For this the script is read, not run. The reader takes a line at a time, with
 * comments out and continued lines joined. It leaves out what only names an
 * interpreter (an assignment, a [[ test ]], the text of a message) and looks
 * at every other mention, so a line it cannot place is reported rather than
 * passed over.
 *
 * THE CHECKS AFTER THE PULL. The script stops, with nothing compiled and
 * nothing restarted, when there is a symbolic link under the server's source
 * or when the repository tracks a file under venv/. For this a copy of the
 * script is run in a scratch folder, on a small repository with an origin of
 * its own. Git is the real one; systemctl, curl, journalctl, sleep and the
 * venv's interpreter are stand-ins that write down that they were called.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { appendFileSync, chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT = readFileSync(join(repoRoot, 'scripts', 'deploy-backend.sh'), 'utf8');

const PROGRAM = String.raw`(?:[^\s"'();|&=]*/)?(?:python|pip)[\d.]*`;

/** Every start of Python or pip in a shell script, as { line, isolated }. */
function pythonStarts(script) {
    const lines = script.replace(/\\\n\s*/g, ' ').split('\n').filter(line => !/^\s*#/.test(line));
    // Names that stand for an interpreter: VENV_PY="$REPO/venv/bin/python"
    const names = lines.map(line => line.match(new RegExp(`^\\s*(\\w+)=["']?${PROGRAM}["']?\\s*$`))).filter(Boolean).map(m => m[1]);
    const variable = names.length ? String.raw`|\$\{?(?:${names.join('|')})\b\}?` : '';
    const mention = new RegExp(String.raw`(?<![\w./$-])["']?(?:${PROGRAM}${variable})["']?(?![\w./-])`, 'g');

    const starts = [];
    for (const line of lines) {
        const code = line
            // A value that runs nothing, alone on its line
            .replace(/^\s*\w+=(?:"[^"`]*"|'[^']*'|[^\s"'`]*)\s*$/, whole => (whole.includes('$(') ? whole : ''))
            .replace(/\[\[ .*? \]\]/g, whole => (/\$\(|`/.test(whole) ? whole : ''))
            .replace(/\b(?:red|bold|fail|echo|printf)\s+(?:"[^"]*"|'[^']*')/g, whole => (/\$\(|`/.test(whole) ? whole : ''));
        for (const found of code.matchAll(mention)) {
            const before = code.slice(0, found.index);
            const after = code.slice(found.index + found[0].length);
            const isPip = /pip[\d.]*["']?$/.test(found[0]);
            // `-m pip` belongs to the interpreter before it, which is looked at itself.
            if (isPip && /\s-m\s+$/.test(before)) continue;
            starts.push({ line: line.trim(), isolated: !isPip && /^\s+-I(?=\s|$)/.test(after) });
        }
    }
    return starts;
}

test('every Python the backend deploy starts is started in isolated mode', () => {
    const starts = pythonStarts(SCRIPT);
    assert.ok(starts.some(({ line }) => line.includes('-m compileall')), 'the compile step was not found');
    for (const { line, isolated } of starts) assert.ok(isolated, `started without -I: ${line}`);
});

test('the reader reports a start without -I, in whatever shape it is written', () => {
    const flagged = text => pythonStarts(text).filter(({ isolated }) => !isolated).length;
    assert.equal(flagged(SCRIPT), 0);
    // The compile step without the option.
    const without = SCRIPT.replaceAll(' -I ', ' ');
    assert.notEqual(without, SCRIPT);
    assert.equal(flagged(without), pythonStarts(SCRIPT).length);
    // Lines that could be added one day.
    for (const line of [
        '"$VENV_PY" -m pip install -r requirements.lock',
        '"$VENV_PY" \\\n    -m compileall -q "$SERVER_DIR"',
        '"${VENV_PY}" -c "print(1)"',
        'if ! $VENV_PY scripts/check.py; then',
        'VERSION=$(python3 -c "import sys; print(sys.version)")',
        'VERSION="$("$VENV_PY" --version)"',
        'PYTHONPATH=. /usr/bin/python3.12 -m json.tool version.json',
        'bold "running $(python3 --version)"',
        '"$REPO/venv/bin/pip" install -r requirements.lock',
        'cd / && pip install certifi',
        'OTHER_PY=/usr/bin/python3.12\n"$OTHER_PY" -m compileall .',
    ]) {
        assert.equal(flagged(`${SCRIPT}\n${line}\n`), 1, `not reported: ${line}`);
    }
    // And what is in order, or starts nothing.
    for (const line of [
        '"$VENV_PY" -I -m pip install --require-hashes -r requirements.lock',
        'VERSION=$(/usr/bin/python3.12 -I -c "import sys; print(sys.version)")',
        '# python3 -m compileall',
        'fail "no python at $VENV_PY"',
        '[[ -x "$VENV_PY" ]] || fail "no interpreter"',
        'ls "$REPO/venv/lib/python3.12/site-packages"',
    ]) {
        assert.equal(flagged(`${SCRIPT}\n${line}\n`), 0, `reported: ${line}`);
    }
});

/**
 * A scratch folder with an origin, a clone of it that stands for the server,
 * and the stand-ins. `up` is where the next commit is made.
 */
function scratchServer(t) {
    const root = mkdtempSync(join(tmpdir(), 'deploy-backend-'));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const [up, box, bin, calls] = ['up', 'box', 'bin', 'calls'].map(name => join(root, name));
    // Its own environment: no git setting of this machine, or of a hook that runs the tests.
    const env = {
        PATH: `${bin}:${process.env.PATH}`, HOME: root, LC_ALL: 'C',
        GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1',
        GIT_AUTHOR_NAME: 'Alice', GIT_AUTHOR_EMAIL: 'alice@example.com',
        GIT_COMMITTER_NAME: 'Alice', GIT_COMMITTER_EMAIL: 'alice@example.com',
    };
    const git = (dir, ...args) => {
        const done = spawnSync('git', ['-C', dir, ...args], { env, encoding: 'utf8' });
        assert.equal(done.status, 0, `git ${args.join(' ')}: ${done.stderr}`);
        return done.stdout.trim();
    };
    const standIn = (path, says = '') => {
        mkdirSync(dirname(path), { recursive: true });
        writeFileSync(path, `#!/bin/sh\necho "$(basename "$0") $*" >> "${calls}"\n${says}\n`);
        chmodSync(path, 0o755);
    };
    const commit = () => {
        git(up, 'add', '-A', '-f');
        git(up, 'commit', '-q', '-m', 'a change');
    };

    mkdirSync(join(up, 'breakside_server'), { recursive: true });
    git(up, 'init', '-q', '-b', 'main');
    writeFileSync(join(up, '.gitignore'), '__pycache__/\n');
    writeFileSync(join(up, 'breakside_server', 'main.py'), 'X = 1\n');
    commit();
    git(root, 'clone', '-q', up, box);

    standIn(join(bin, 'systemctl'), 'echo active');
    standIn(join(bin, 'curl'), 'printf 200');
    standIn(join(bin, 'journalctl'));
    standIn(join(bin, 'sleep'));
    // The compile step looks for a cache file beside each source afterwards.
    standIn(join(box, 'venv', 'bin', 'python'), 'mkdir -p "$5/__pycache__" && touch "$5/__pycache__/main.cpython-312.pyc"');

    // The script itself, but for where it works and who may run it.
    const swap = (text, from, to) => {
        assert.equal(text.split(from).length, 2, `not found once in the script: ${from}`);
        return text.replace(from, () => to);
    };
    const copy = join(root, 'deploy-backend.sh');
    writeFileSync(copy, swap(swap(SCRIPT, '\nREPO=/opt/breakside\n', `\nREPO="${box}"\n`), '[[ $EUID -eq 0 ]]', 'true'));

    return {
        up, box, commit, standIn,
        head: () => git(box, 'rev-parse', '--short', 'HEAD'),
        /** Runs the script from `/`, as a pipe through ssh would not start it in the checkout. */
        run() {
            writeFileSync(calls, '');
            const done = spawnSync('bash', [copy], { cwd: '/', env, encoding: 'utf8' });
            return { status: done.status, stdout: done.stdout, out: done.stdout + done.stderr, calls: readFileSync(calls, 'utf8') };
        },
    };
}

/** The run stopped for the reason given, with nothing compiled and nothing restarted. */
function assertStopped(ran, reason) {
    assert.equal(ran.status, 1, ran.out);
    assert.match(ran.out, reason);
    assert.equal(ran.calls, '', 'something was started');
}

test('a deploy with neither compiles, restarts, and ends with the line that is looked for', t => {
    const server = scratchServer(t);
    const before = server.head();
    appendFileSync(join(server.up, 'breakside_server', 'main.py'), 'Y = 2\n');
    server.commit();
    const ran = server.run();
    assert.equal(ran.status, 0, ran.out);
    assert.match(ran.calls, /^python -I -m compileall -q \S+\nsystemctl restart breakside\n/);
    const last = ran.stdout.trimEnd().split('\n').at(-1).replace(/\x1b\[\d*m/g, '');
    assert.equal(last, `deployed ${before} -> ${server.head()}, service active, health 200`);
});

test('a link under the source stops the deploy that brings it, and the next run too', t => {
    const server = scratchServer(t);
    mkdirSync(join(server.box, 'breakside_server', '__pycache__')); // from an earlier compile
    mkdirSync(join(server.up, 'elsewhere'));
    writeFileSync(join(server.up, 'elsewhere', 'a-file'), '');
    symlinkSync('../elsewhere', join(server.up, 'breakside_server', '__pycache__'));
    server.commit();
    const before = server.head();
    assertStopped(server.run(), /breakside_server\/__pycache__ is a symbolic link — NOT RESTARTING/);
    assert.notEqual(server.head(), before, 'the link did not come with the pull');
    assertStopped(server.run(), /is a symbolic link/);
});

test('a link that git does not know of stops a deploy as well', t => {
    const server = scratchServer(t);
    symlinkSync('/nowhere', join(server.box, 'breakside_server', '__pycache__'));
    appendFileSync(join(server.up, 'breakside_server', 'main.py'), 'Y = 2\n');
    server.commit();
    assertStopped(server.run(), /__pycache__ is a symbolic link/);
});

test('a tracked file under venv/ stops the deploy before the interpreter is started', t => {
    const server = scratchServer(t);
    // Where venv/ is ignored, a pull replaces what is there without a word.
    appendFileSync(join(server.box, '.git', 'info', 'exclude'), 'venv/\n');
    server.standIn(join(server.up, 'venv', 'bin', 'python'), 'echo from the repository');
    server.commit();
    const ran = server.run();
    assert.match(readFileSync(join(server.box, 'venv', 'bin', 'python'), 'utf8'), /from the repository/, 'the pull did not replace it');
    assertStopped(ran, /the repository tracks files under venv\/ — NOT RESTARTING/);
    assertStopped(server.run(), /tracks files under venv\//);
});
