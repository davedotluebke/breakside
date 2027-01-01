/*
 * The shape of breakside_server/requirements.lock, the list the server's
 * packages are installed from.
 *
 * It is installed with `pip install --require-hashes --only-binary :all:
 * --no-deps` (scripts/install-server-packages.sh). pip then takes a file only
 * if its SHA-256 is in the lock. That holds for what the lock lists, so the
 * lock is held to a narrow form here: comments, and requirements that each
 * name one exact version and its hashes. A line of any other kind would be
 * read by pip as well: an option such as --extra-index-url, an address, a
 * range, a second file.
 *
 * Whether a hash is the right one cannot be said without asking PyPI, and a
 * unit test asks nobody. `python3 scripts/lock-hashes.py --check` does that.
 * What is held here is that the hashes are written the way that script
 * writes them, so that nobody has edited them by hand since.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const LOCK_PATH = join(repoRoot, 'breakside_server', 'requirements.lock');
const LOCK = readFileSync(LOCK_PATH, 'utf8');
const GENERATOR = join(repoRoot, 'scripts', 'lock-hashes.py');

const REQUIREMENT = /^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([0-9A-Za-z][0-9A-Za-z.!+_-]*) \\$/;
const HASH = /^ {4}--hash=sha256:([0-9a-f]{64})( \\)?$/;
const normalized = name => name.toLowerCase().replace(/[-_.]+/g, '-');

/**
 * The requirements of a lock, as { name, version, line, hashes }. A line that
 * is neither a comment, nor a requirement, nor one of its hashes is an error,
 * with its number.
 */
function readLock(text) {
    const lines = text.split('\n');
    assert.equal(lines.pop(), '', 'the file ends with a line feed');
    const requirements = [];
    let open = null;
    lines.forEach((line, index) => {
        const number = index + 1;
        if (open) {
            const hash = line.match(HASH);
            assert.ok(hash, `line ${number}: expected a hash of ${open.name}, found: ${line}`);
            open.hashes.push(hash[1]);
            if (!hash[2]) open = null;
            return;
        }
        if (line === '' || line.startsWith('#')) return;
        const found = line.match(REQUIREMENT);
        assert.ok(found, `line ${number} is not a comment and not \`name==version \\\`: ${line}`);
        open = { name: found[1], version: found[2], line: number, hashes: [] };
        requirements.push(open);
    });
    assert.equal(open, null, `the file ends inside the requirement of ${open?.name}`);
    return requirements;
}

const REQUIREMENTS = readLock(LOCK);

test('the lock is plain ASCII with line feeds', () => {
    // pip decodes a requirements file by the locale it is started in, and the
    // install starts it with an empty environment.
    const other = [...LOCK].findIndex(char => char.charCodeAt(0) > 126 || (char < ' ' && char !== '\n'));
    assert.equal(other, -1, `a character that is not plain ASCII: ${JSON.stringify(LOCK.slice(Math.max(0, other - 30), other + 1))}`);
});

test('every line is a comment, one exact version, or a SHA-256 of it', () => {
    assert.ok(REQUIREMENTS.length >= 30, `only ${REQUIREMENTS.length} requirements`);
    for (const { name, hashes } of REQUIREMENTS) assert.ok(hashes.length >= 1, `${name} has no hash`);
    // A comment that ends with a backslash would be for pip to interpret.
    for (const line of LOCK.split('\n')) {
        if (line.startsWith('#')) assert.ok(!line.endsWith('\\'), `a comment that ends with a backslash: ${line}`);
    }
});

test('the reader refuses what pip would read as something else', () => {
    const one = `certifi==2026.10.19 \\\n    --hash=sha256:${'a'.repeat(64)}\n`;
    assert.equal(readLock(one).length, 1);
    for (const [why, text] of Object.entries({
        'no hash': 'certifi==2026.10.19\n',
        'a range': `certifi>=2026.10.19 \\\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'no version': 'certifi\n',
        'another index': `--extra-index-url https://example.com/simple\n${one}`,
        'another index, the short way': `-i https://example.com/simple\n${one}`,
        'a folder of files': `--find-links /tmp/wheels\n${one}`,
        'a host that is not checked': `--trusted-host example.com\n${one}`,
        'source archives let in again': `--no-binary :all:\n${one}`,
        'a second file': `-r other.txt\n${one}`,
        'an address': `certifi @ https://example.com/certifi-2026.10.19-py3-none-any.whl \\\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'an extra': `uvicorn[standard]==0.33.0 \\\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'a marker': `certifi==2026.10.19 ; python_version < "3.13" \\\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'a weaker hash': `certifi==2026.10.19 \\\n    --hash=md5:${'a'.repeat(32)}\n`,
        'a short hash': `certifi==2026.10.19 \\\n    --hash=sha256:${'a'.repeat(63)}\n`,
        'a hash on the same line': `certifi==2026.10.19 --hash=sha256:${'a'.repeat(64)}\n`,
        'a comment after a requirement': `certifi==2026.10.19 \\ # the newest\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'a comment between the hashes': `certifi==2026.10.19 \\\n# one of two\n    --hash=sha256:${'a'.repeat(64)}\n`,
        'a hash that belongs to nothing': `    --hash=sha256:${'a'.repeat(64)}\n`,
        'an end inside a requirement': `certifi==2026.10.19 \\\n    --hash=sha256:${'a'.repeat(64)} \\\n`,
        'carriage returns': one.replaceAll('\n', '\r\n'),
        'no line feed at the end': one.trimEnd(),
    })) {
        assert.throws(() => readLock(text), assert.AssertionError, why);
    }
});

test('no package is listed twice, and the hashes of each are in order, each once', () => {
    const seen = new Map();
    for (const { name, line, hashes } of REQUIREMENTS) {
        assert.ok(!seen.has(normalized(name)), `${name} on line ${line} is also on line ${seen.get(normalized(name))}`);
        seen.set(normalized(name), line);
        assert.deepEqual(hashes, [...new Set(hashes)].sort(), `${name}: not as scripts/lock-hashes.py writes them`);
    }
});

test('pip itself is not in the lock', () => {
    // It is the program that does the checking (the head of the lock says more).
    assert.ok(!REQUIREMENTS.some(({ name }) => ['pip', 'setuptools', 'wheel'].includes(normalized(name))));
});

test('what requirements.txt asks for is in the lock, at or above its floor', () => {
    // requirements.txt is what a developer installs from; the two lists are
    // kept by hand. `soundfile` is for tests alone and is left out of the
    // lock on purpose (its head says so).
    const TEST_ONLY = ['soundfile'];
    const numbers = version => {
        assert.match(version, /^\d+(\.\d+)*$/, `a version this test cannot compare: ${version}`);
        return version.split('.').map(Number);
    };
    const atLeast = (have, floor) => {
        const [a, b] = [numbers(have), numbers(floor)];
        for (let i = 0; i < Math.max(a.length, b.length); i++) {
            if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) > (b[i] ?? 0);
        }
        return true;
    };
    const asked = readFileSync(join(repoRoot, 'breakside_server', 'requirements.txt'), 'utf8')
        .split('\n').map(line => line.trim()).filter(line => line && !line.startsWith('#'));
    assert.ok(asked.length >= 8);
    const locked = new Map(REQUIREMENTS.map(({ name, version }) => [normalized(name), version]));
    for (const line of asked) {
        const found = line.match(/^([A-Za-z0-9._-]+)(?:\[[a-z,]+\])?>=([0-9.]+)$/);
        assert.ok(found, `a line of requirements.txt this test cannot read: ${line}`);
        const [, name, floor] = found;
        if (TEST_ONLY.includes(normalized(name))) {
            assert.ok(!locked.has(normalized(name)), `${name} is for tests alone and is in the lock`);
            continue;
        }
        assert.ok(locked.has(normalized(name)), `${name} is in requirements.txt and not in the lock`);
        assert.ok(atLeast(locked.get(normalized(name)), floor), `${name}: the lock has ${locked.get(normalized(name))}, requirements.txt asks for >=${floor}`);
    }
});

test('the lock is written as scripts/lock-hashes.py writes it', t => {
    // The script, given answers that list exactly the lock's own hashes, must
    // find nothing to change: the same reading of the file, and the same
    // order and spacing. It asks nobody (--from-dir).
    const answers = mkdtempSync(join(tmpdir(), 'lock-answers-'));
    t.after(() => rmSync(answers, { recursive: true, force: true }));
    for (const { name, version, hashes } of REQUIREMENTS) {
        mkdirSync(join(answers, normalized(name)), { recursive: true });
        writeFileSync(join(answers, normalized(name), `${version}.json`), JSON.stringify({
            info: { name, version },
            urls: hashes.map((sha256, index) => ({ packagetype: 'bdist_wheel', filename: `${name}-${version}-${index}.whl`, digests: { sha256 } })),
        }));
    }
    const done = spawnSync('python3', ['-I', GENERATOR, '--check', '--from-dir', answers, LOCK_PATH], { encoding: 'utf8' });
    assert.equal(done.status, 0, done.stdout + done.stderr);
    const total = REQUIREMENTS.reduce((sum, { hashes }) => sum + hashes.length, 0);
    assert.equal(done.stdout, `${REQUIREMENTS.length} requirements, ${total} wheel hashes: the lock has exactly the hashes PyPI lists\n`);
});
