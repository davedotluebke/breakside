/*
 * How the backend deploy (scripts/deploy-backend.sh) starts Python.
 *
 * The script runs as root with the checkout as its working directory, and
 * every interpreter it starts is started in isolated mode (-I): modules come
 * from the interpreter's own library and the venv, not from the working
 * directory, and no PYTHON* setting is read. pip is held to the same, which
 * means it is run as `python -I -m pip`: its own command has no such option.
 *
 * The script is read here, not run. The reader takes a line at a time, with
 * comments out and continued lines joined. It leaves out what only names an
 * interpreter (an assignment, a [[ test ]], the text of a message) and looks
 * at every other mention, so a line it cannot place is reported rather than
 * passed over.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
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
