/*
 * Finding every start of Python or pip in a shell script, and whether each
 * is started in isolated mode (-I).
 *
 * The scripts that root runs on the server (scripts/deploy-backend.sh,
 * scripts/install-server-packages.sh) start every interpreter with -I:
 * modules then come from the interpreter's own library and the venv, not
 * from the working directory, and no PYTHON* setting is read. pip is held to
 * the same, which means it is run as `python -I -m pip`: its own command has
 * no such option.
 *
 * The script is read, not run. The reader takes a line at a time, with
 * comments out and continued lines joined. It leaves out what only names an
 * interpreter (an assignment, a [[ test ]], the text of a message) and looks
 * at every other mention, so a line it cannot place is reported rather than
 * passed over.
 *
 * The tests of the reader itself are in ./deployBackendScript.test.mjs.
 */

const PROGRAM = String.raw`(?:[^\s"'();|&=]*/)?(?:python|pip)[\d.]*`;

/** Every start of Python or pip in a shell script, as { line, isolated }. */
export function pythonStarts(script) {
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
