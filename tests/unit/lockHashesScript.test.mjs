/*
 * scripts/lock-hashes.py, which writes the hashes of the requirements lock
 * from PyPI's list of files, and checks them.
 *
 * Here it asks nobody: --from-dir gives it saved answers in the shape of
 * PyPI's JSON API (<dir>/<name>/<version>.json), written by each test. So
 * these tests say what the script does with an answer. That PyPI's own
 * answers are read the same way is seen by running it:
 * `python3 scripts/lock-hashes.py --check`.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT = join(repoRoot, 'scripts', 'lock-hashes.py');
const SOURCE = readFileSync(SCRIPT, 'utf8');

const digest = letter => letter.repeat(64);
const wheel = (letter, filename = `${letter}.whl`) => ({ packagetype: 'bdist_wheel', filename, digests: { sha256: digest(letter) } });
const sdist = (letter, filename = `${letter}.tar.gz`) => ({ packagetype: 'sdist', filename, digests: { sha256: digest(letter) } });

/** A folder with a lock and the answers about it. `answers` is { 'name/version': [files] }. */
function scratch(t, lock, answers) {
    const base = mkdtempSync(join(tmpdir(), 'lock-hashes-'));
    t.after(() => rmSync(base, { recursive: true, force: true }));
    const path = join(base, 'requirements.lock');
    writeFileSync(path, lock);
    const answer = (key, files, name = key.split('/')[0]) => {
        mkdirSync(join(base, 'answers', dirname(key)), { recursive: true });
        writeFileSync(join(base, 'answers', `${key}.json`), JSON.stringify({ info: { name, version: key.split('/')[1] }, urls: files }));
    };
    for (const [key, files] of Object.entries(answers)) answer(key, files);
    return {
        answer,
        text: () => readFileSync(path, 'utf8'),
        files: () => readdirSync(base).sort(),
        run(...args) {
            const done = spawnSync('python3', ['-I', SCRIPT, ...args, '--from-dir', join(base, 'answers'), path], { encoding: 'utf8' });
            return { code: done.status, out: done.stdout, err: done.stderr };
        },
    };
}

const TWO = '# The set.\nPyYAML==6.0.3\n\n# Added later.\ncertifi==2026.10.19\n';
const TWO_ANSWERS = {
    // In an order that is neither sorted nor sorted backwards.
    'pyyaml/6.0.3': [
        wheel('c', 'pyyaml-6.0.3-cp312-cp312-manylinux_2_28_x86_64.whl'), sdist('e'),
        wheel('a', 'pyyaml-6.0.3-cp312-cp312-macosx_11_0_arm64.whl'), wheel('d', 'pyyaml-6.0.3-cp312-cp312-win_amd64.whl'),
    ],
    'certifi/2026.10.19': [sdist('f'), wheel('b')],
};
const TWO_WRITTEN = `# The set.
PyYAML==6.0.3 \\
    --hash=sha256:${digest('a')} \\
    --hash=sha256:${digest('c')} \\
    --hash=sha256:${digest('d')}

# Added later.
certifi==2026.10.19 \\
    --hash=sha256:${digest('b')}
`;

test('it writes the hash of every wheel and of no source archive, and keeps comments, order and names', t => {
    const lock = scratch(t, TWO, TWO_ANSWERS);
    const done = lock.run();
    assert.equal(done.code, 0, done.err);
    assert.equal(lock.text(), TWO_WRITTEN);
    assert.match(done.out, /2 requirements, 4 wheel hashes: \S+ rewritten \(2 requirement\(s\) changed\)\n$/);
    assert.deepEqual(lock.files(), ['answers', 'requirements.lock'], 'nothing else is left behind');

    const again = lock.run();
    assert.equal(again.code, 0);
    assert.equal(again.out, '2 requirements, 4 wheel hashes: nothing to change\n');
    assert.equal(lock.text(), TWO_WRITTEN);
});

test('--check says the lock is as PyPI lists it, and changes nothing either way', t => {
    const lock = scratch(t, TWO_WRITTEN, TWO_ANSWERS);
    const same = lock.run('--check');
    assert.equal(same.code, 0, same.err);
    assert.equal(same.out, '2 requirements, 4 wheel hashes: the lock has exactly the hashes PyPI lists\n');

    // A wheel for another platform is added to a version that is pinned.
    lock.answer('certifi/2026.10.19', [wheel('b'), wheel('d', 'certifi-2026.10.19-new-platform.whl')]);
    const added = lock.run('--check');
    assert.equal(added.code, 1);
    assert.match(added.out, new RegExp(`certifi==2026\\.10\\.19\\n {4}listed by PyPI, not in the lock: ${digest('d')}  certifi-2026\\.10\\.19-new-platform\\.whl\\n`));
    assert.match(added.out, /the lock DIFFERS from PyPI's list \(nothing was changed\)\n$/);
    assert.equal(lock.text(), TWO_WRITTEN);
});

test('--check reports a hash that PyPI does not list, such as one changed by hand', t => {
    const changed = TWO_WRITTEN.replace(digest('b'), `${digest('b').slice(0, 63)}0`);
    const lock = scratch(t, changed, TWO_ANSWERS);
    const done = lock.run('--check');
    assert.equal(done.code, 1);
    assert.match(done.out, new RegExp(`in the lock, not listed by PyPI: ${digest('b').slice(0, 63)}0\\n`));
    assert.match(done.out, new RegExp(`listed by PyPI, not in the lock: ${digest('b')}  b\\.whl\\n`));
    assert.equal(lock.text(), changed);
});

test('--check reports hashes that are right and not written as the script writes them', t => {
    const swapped = TWO_WRITTEN.replace(`${digest('a')} \\\n    --hash=sha256:${digest('c')}`, `${digest('c')} \\\n    --hash=sha256:${digest('a')}`);
    assert.notEqual(swapped, TWO_WRITTEN);
    const lock = scratch(t, swapped, TWO_ANSWERS);
    const done = lock.run('--check');
    assert.equal(done.code, 1);
    assert.match(done.out, /not written as this script writes them/);
});

test('a changed pin gets the hashes of its new version, and the old ones go', t => {
    const moved = TWO_WRITTEN.replace('certifi==2026.10.19', 'certifi==2027.1.1');
    const lock = scratch(t, moved, { ...TWO_ANSWERS, 'certifi/2027.1.1': [wheel('9')] });
    const done = lock.run();
    assert.equal(done.code, 0, done.err);
    assert.match(done.out, /^certifi==2027\.1\.1: 1 hash\(es\) added, 1 taken out\n/);
    assert.equal(lock.text(), moved.replace(digest('b'), digest('9')));
});

test('a version without a wheel is refused, and nothing is written', t => {
    const lock = scratch(t, TWO, { ...TWO_ANSWERS, 'certifi/2026.10.19': [sdist('f', 'certifi-2026.10.19.tar.gz')] });
    for (const args of [[], ['--check']]) {
        const done = lock.run(...args);
        assert.equal(done.code, 2);
        assert.match(done.err, /certifi==2026\.10\.19 has no wheel on PyPI \(certifi-2026\.10\.19\.tar\.gz\)\. A source archive is not listed/);
        assert.equal(lock.text(), TWO);
    }
});

test('a version PyPI does not have is refused', t => {
    const lock = scratch(t, TWO, { 'pyyaml/6.0.3': TWO_ANSWERS['pyyaml/6.0.3'] });
    const done = lock.run();
    assert.equal(done.code, 2);
    assert.match(done.err, /certifi==2026\.10\.19: PyPI has no such version/);
    assert.equal(lock.text(), TWO);
});

test('an answer about another package is refused', t => {
    const lock = scratch(t, TWO, TWO_ANSWERS);
    lock.answer('certifi/2026.10.19', [wheel('b')], 'certifi-win32');
    const done = lock.run();
    assert.equal(done.code, 2);
    assert.match(done.err, /the answer is about 'certifi-win32'/);
});

test('a line that is not one exact version is refused, with its number', t => {
    const good = `certifi==2026.10.19 \\\n    --hash=sha256:${digest('b')}\n`;
    for (const [line, text] of Object.entries({
        'certifi>=2026.10.19': '# The set.\ncertifi>=2026.10.19\n',
        'certifi': '# The set.\ncertifi\n',
        'certifi~=2026.10': '# The set.\ncertifi~=2026.10\n',
        'certifi==2026.*': '# The set.\ncertifi==2026.*\n',
        'uvicorn[standard]==0.33.0': '# The set.\nuvicorn[standard]==0.33.0\n',
        'certifi==2026.10.19 ; python_version < "3.13"': '# The set.\ncertifi==2026.10.19 ; python_version < "3.13"\n',
        'certifi==2026.10.19 # the newest': '# The set.\ncertifi==2026.10.19 # the newest\n',
        'certifi @ https://example.com/certifi.whl': '# The set.\ncertifi @ https://example.com/certifi.whl\n',
        'https://example.com/certifi.whl': '# The set.\nhttps://example.com/certifi.whl\n',
        '--extra-index-url https://example.com/simple': `# The set.\n--extra-index-url https://example.com/simple\n${good}`,
        '--index-url https://example.com/simple': `# The set.\n--index-url https://example.com/simple\n${good}`,
        '--find-links /tmp/wheels': `# The set.\n--find-links /tmp/wheels\n${good}`,
        '--no-binary :all:': `# The set.\n--no-binary :all:\n${good}`,
        '-r other.txt': `# The set.\n-r other.txt\n${good}`,
        '-e .': `# The set.\n-e .\n${good}`,
        [`--hash=sha256:${digest('a')}`]: `# The set.\n    --hash=sha256:${digest('a')}\n${good}`,
    })) {
        const lock = scratch(t, text, TWO_ANSWERS);
        for (const args of [[], ['--check']]) {
            const done = lock.run(...args);
            assert.equal(done.code, 2, line);
            assert.ok(done.err.includes(`line 2 is not \`name==version\`: ${line}`), `${line}: ${done.err}`);
            assert.equal(lock.text(), text, line);
        }
    }
});

test('what follows a requirement must be its hashes', t => {
    for (const [why, text, message] of [
        ['a weaker hash', `certifi==2026.10.19 \\\n    --hash=md5:${'a'.repeat(32)}\n`, /line 2: expected a `--hash=sha256:` line for certifi/],
        ['an option among the hashes', `certifi==2026.10.19 \\\n    --extra-index-url https://example.com/simple\n`, /line 2: expected a `--hash=sha256:` line for certifi/],
        ['a comment among the hashes', `certifi==2026.10.19 \\\n# one of two\n    --hash=sha256:${digest('b')}\n`, /line 2: expected a `--hash=sha256:` line for certifi/],
        ['an end inside a requirement', `certifi==2026.10.19 \\\n    --hash=sha256:${digest('b')} \\\n`, /certifi ends with a backslash and nothing follows/],
        ['a package listed twice', `certifi==2026.10.19\nPyYAML==6.0.3\nCertifi==2026.10.19\n`, /line 3: Certifi is already on line 1/],
        ['two spellings of one name', `pydantic_core==2.27.2\npydantic-core==2.27.2\n`, /line 2: pydantic-core is already on line 1/],
        ['carriage returns', 'certifi==2026.10.19\r\n', /carriage returns/],
        ['no requirement at all', '# Nothing yet.\n', /no requirement in the file/],
    ]) {
        const lock = scratch(t, text, TWO_ANSWERS);
        const done = lock.run();
        assert.equal(done.code, 2, why);
        assert.match(done.err, message, why);
        assert.equal(lock.text(), text, why);
    }
});

test('an entry called a wheel that has no SHA-256, or is not a .whl file, is refused', t => {
    for (const entry of [
        { packagetype: 'bdist_wheel', filename: 'b.whl', digests: { md5: 'a'.repeat(32) } },
        { packagetype: 'bdist_wheel', filename: 'certifi-2026.10.19.tar.gz', digests: { sha256: digest('b') } },
    ]) {
        const lock = scratch(t, TWO, { ...TWO_ANSWERS, 'certifi/2026.10.19': [entry] });
        const done = lock.run();
        assert.equal(done.code, 2, entry.filename);
        assert.match(done.err, /a wheel entry without a sha256 or a \.whl name/);
        assert.equal(lock.text(), TWO);
    }
});

test('the script uses the standard library alone, and asks PyPI alone', () => {
    const imported = [...SOURCE.matchAll(/^(?:import\s+([\w.]+)$|from\s+([\w.]+)\s+import\b)/gm)].map(found => found[1] ?? found[2]).sort();
    assert.deepEqual(imported, ['argparse', 'json', 'os', 're', 'ssl', 'stat', 'sys', 'tempfile', 'urllib.error', 'urllib.parse', 'urllib.request']);
    assert.doesNotMatch(SOURCE, /__import__|importlib|subprocess|os\.system/);
    // Every address in the file is PyPI's, and certificates are checked.
    const addresses = [...SOURCE.matchAll(/\bhttps?:\/\/[^\s"'<>]+/g)].map(found => found[0]);
    assert.ok(addresses.length >= 2);
    for (const address of addresses) assert.ok(address.startsWith('https://pypi.org/pypi'), address);
    assert.match(SOURCE, /^API = "https:\/\/pypi\.org\/pypi"$/m);
    assert.doesNotMatch(SOURCE, /CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context/);
});
