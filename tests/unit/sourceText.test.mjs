/*
 * The readers the source scans use to leave comments out (./sourceText.mjs).
 *
 * A scan that passes because it never read the code is worse than no scan,
 * so the readers are tested for the one thing they must not do: leave code
 * out. The script reader would in three shapes (its header names them);
 * each is looked for here in every served script, by a reading that goes a
 * character at a time (readScript() in the same file) and so does not
 * share the reader's blind spots. That reading has to tell a slash that
 * divides from one that opens a pattern; the rule it goes by is tested
 * here too.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { pageCode, readScript, scriptCode, scriptLines, statementLines, stylesheetCode, stylesheetLines } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

/**
 * Every script the site serves that the app's own authors wrote; with
 * `vendored`, the libraries under vendor/ as well, which one scan (the
 * stacking orders, in ./captcha.test.mjs) reads through the same reader.
 * The design mockups have no script file.
 */
function servedScripts({ vendored = false } = {}) {
    const skip = new Set(['node_modules', 'tests', 'docs', 'data', 'scripts', 'breakside_server', 'breakside_vision', 'mockups']);
    if (!vendored) skip.add('vendor');
    const files = [];
    const walk = (dir) => {
        for (const entry of readdirSync(join(repoRoot, dir), { withFileTypes: true })) {
            const path = dir ? `${dir}/${entry.name}` : entry.name;
            if (entry.name.startsWith('.') || skip.has(path)) continue;
            if (entry.isDirectory()) walk(path);
            else if (entry.name.endsWith('.js')) files.push(path);
        }
    };
    walk('');
    return files.sort();
}

/** For each line of a script, whether it begins inside a template or a string. */
function linesBeginningInText(source) {
    return readScript(source).inText;
}

/** The line ends a script has that are not a line feed: [what, line number]. */
function oddLineEnds(source) {
    const found = [];
    const names = { '\r': 'a carriage return on its own', '\u2028': 'U+2028', '\u2029': 'U+2029' };
    for (const m of String(source).matchAll(/\r(?!\n)|\u2028|\u2029/g)) {
        found.push([names[m[0]], source.slice(0, m.index).split('\n').length]);
    }
    return found;
}

test('comment lines are emptied and every line keeps its number', () => {
    const source = [
        '// a line comment',                 // 1
        'const a = 1;',                      // 2
        '    // an indented one',            // 3
        '/* a block on one line */',         // 4
        '/**',                               // 5
        ' * with stars',                     // 6
        ' */',                               // 7
        'const b = 2;',                      // 8
        '/*',                                // 9
        '   without stars',                  // 10
        '*/ const c = 3;',                   // 11
        '/* one */ /* two */ const d = 4;',  // 12
        '',                                  // 13
    ].join('\n');
    assert.deepEqual(scriptLines(source), [
        '', 'const a = 1;', '', '', '', '', '', 'const b = 2;', '', '', ' const c = 3;', ' const d = 4;', '',
    ]);
    assert.equal(scriptCode(source).split('\n').length, source.split('\n').length);
});

test('a slash-star inside a line comment opens nothing', () => {
    const source = [
        "// Don't cache API calls: covers same-origin /api/* and the rest",
        "location.href = '/somewhere/';",
        'const kept = true;',
        '/* a real comment */',
    ].join('\n');
    assert.deepEqual(scriptLines(source), ['', "location.href = '/somewhere/';", 'const kept = true;', '']);
});

test('what it cannot tell from code, it keeps', () => {
    // A comment at the end of a line of code stays with the line.
    assert.deepEqual(scriptLines('run(); // and why'), ['run(); // and why']);
    // A block comment that opens after code: the lines after it are read
    // as code until a comment begins a line again.
    assert.deepEqual(
        scriptLines('run(); /* opens here\n   and goes on\n   to here */\nnext();'),
        ['run(); /* opens here', '   and goes on', '   to here */', 'next();']);
    // A slash-star inside a string or a pattern opens nothing either, since
    // only the start of a line is looked at.
    assert.deepEqual(
        scriptLines("const glob = 'src/*.js';\nconst after = 1;\nconst re = /\\/*$/;\nconst last = 2;"),
        ["const glob = 'src/*.js';", 'const after = 1;', 'const re = /\\/*$/;', 'const last = 2;']);
    // A line of code that begins with a star is code.
    assert.deepEqual(scriptLines('const area = width\n    * height;'), ['const area = width', '    * height;']);
});

test('no served script has a line of a template or a string that the reader would take for a comment', () => {
    // The reading used for this check can tell such a line.
    const sample = [
        "const quotes = /[`'\"]/g;   // a pattern with quotes in it",       // 1
        'const html = `',                                                   // 2
        "    <div>${items.map(i => `<b>${i}</b>`).join('')}</div>",        // 3
        '    // reads like a comment and is text',                          // 4
        '    /* so does this */',                                           // 5
        '`;',                                                               // 6
        '// a comment',                                                     // 7
        "const after = 'it\\'s'; /* at the end of a line */",              // 8
        'const last = 1;',                                                  // 9
    ].join('\n');
    assert.deepEqual(linesBeginningInText(sample), [false, false, true, true, true, true, false, false, false]);
    // And the reader cannot: it empties lines 4 and 5 with the comment on 7.
    assert.deepEqual(scriptLines(sample).map((line, i) => (line.trim() ? 0 : i + 1)).filter(Boolean), [4, 5, 7]);
    // It also takes the front off a line of a template that begins with a
    // block comment and goes on after it: the line is not emptied, and what
    // stood between the marks is gone all the same.
    const front = 'host.innerHTML = `\n    /* <b onclick="x()">old</b> */ <i>new</i>`;';
    assert.deepEqual(scriptLines(front), ['host.innerHTML = `', ' <i>new</i>`;']);
    assert.deepEqual(linesBeginningInText(front), [false, true]);

    const scripts = servedScripts({ vendored: true });
    assert.ok(scripts.length > 100 && scripts.includes('main.js') && scripts.includes('landing/join.js'), 'the check sees the app');
    assert.ok(scripts.some(path => path.startsWith('vendor/')), 'and the vendored libraries');
    const found = [];
    let emptied = 0;
    for (const path of scripts) {
        const source = read(path);
        const kept = scriptLines(source);
        const inText = linesBeginningInText(source);
        source.split('\n').forEach((line, i) => {
            if (kept[i] === line) return;                 // the reader left the line as it is
            if (!kept[i].trim()) emptied += 1;
            if (inText[i]) found.push(`${path}:${i + 1}: ${line.trim()}`);
        });
    }
    assert.ok(emptied > 5000, 'the reader left comment lines out');
    assert.deepEqual(found, [], 'a line of a template or a string that begins like a comment');
});

test('the closer reading tells a division from a pattern by what stands before the slash', () => {
    // Each of these ends with a template of three lines whose middle line
    // begins like a comment. Before it stands a slash that would throw a
    // cruder reading off: taken the wrong way, a backtick or a quote behind
    // it opens or closes text that is not there.
    const template = 'const text = `\n// text\n`;\nend();';
    const inText = source => readScript(source).inText;
    const afterOneLine = [false, false, true, true, false];
    for (const pattern of [
        'if (ready) /`/.test(name);',                    // the closing bracket of an if
        'while (more) /`/.test(name);',
        'for (const a of all) /`/.test(a);',
        'for await (const a of all) /`/.test(a);',
        'function f(s) { return /`/.test(s); }',         // a word such as return
        'const found = all.filter(a => /`/.test(a));',   // an operator
        'call(1, /`/);',
    ]) {
        assert.deepEqual(inText(`${pattern}\n${template}`), afterOneLine, pattern);
    }
    // After a block, and after a comment that follows an opening bracket.
    assert.deepEqual(inText(`if (a) { b(); }\n/\`/.test(name);\n${template}`), [false, ...afterOneLine]);
    assert.deepEqual(inText(`call( // why\n    /\`/, 1);\n${template}`), [false, ...afterOneLine]);
    // A division: the template opens on the same line, after it.
    for (const division of [
        'const half = (a + b) / 2;',                     // any other closing bracket
        "const n = Symbol.for('a') / 2;",                // for, as the name of a method
        'const n = list.if(1) / 2;',
        'const n = count++ / 2;',
        'const n = count-- / 2;',
        'const n = list[0] / 2;',
        'const n = { a: 1 }.a / 2;',
        'const n = {} / 2;',                             // the closing brace of a value
        'const n = `a` / 2;',
        "const n = 'a' / 2;",
        'const n = /a/ / 2;',
    ]) {
        assert.deepEqual(inText(`${division} const text = \`\n// text\n\`;\nend();`), [false, true, true, false], division);
    }
    // Inside the ${ } of a template, the same.
    assert.deepEqual(
        inText('const t = `${all.map(i => `<b>${(i + 1) / 2}</b>`).join("")}\n// text\n`;\nend();'),
        [false, true, true, false]);

    // The served scripts have both kinds, so the rule is at work in the
    // checks above and below.
    let divisions = 0, patterns = 0;
    for (const path of servedScripts()) {
        const source = read(path);
        divisions += (source.match(/\)\s*\/\s*[\w(]/g) || []).length;
        patterns += (source.match(/[(,=]\s*\/[^/*\s][^\n]*\/[gimsuy]*[.,)]/g) || []).length;
    }
    assert.ok(divisions > 20 && patterns > 20, `${divisions} divisions after a bracket, ${patterns} patterns`);
});

test('the lines that can hold a statement leave out a line of a template', () => {
    const source = [
        'const help = `',                              // 1
        'leaveForLanding(window.location);',           // 2: text
        '`;',                                          // 3
        'function go() {',                             // 4
        '    leaveForLanding(window.location);',       // 5: a statement
        '}',                                           // 6
        '// leaveForLanding(window.location);',        // 7: a comment
        "const s = 'one \\",                           // 8
        "leaveForLanding(window.location);';",         // 9: text
    ].join('\n');
    assert.deepEqual(
        statementLines(source).map((line, i) => (line.includes('leaveForLanding(') ? i + 1 : 0)).filter(Boolean),
        [5]);
    assert.equal(statementLines(source).length, source.split('\n').length, 'every line keeps its number');
});

test('no served script has a block comment that opens after code and runs past its line', () => {
    // The reader looks only at how a line begins, so it reads the later
    // lines of such a comment as code. Where one of them begins like a
    // comment itself, the reader drops it whole, and with it whatever code
    // follows the comment's end on that line.
    const hidden = [
        'run(); /* opens after code',                    // 1
        '// and ends on a line that begins like this */ hidden();',   // 2
        'after();',                                      // 3
    ].join('\n');
    assert.deepEqual(readScript(hidden).pastCode, [2]);
    assert.ok(!scriptCode(hidden).includes('hidden()'), 'the reader loses the call: this is the shape');
    const longer = [
        'run(); /* opens after code',                    // 1
        '/*/ hidden();',                                 // 2: the comment ends at the second and third character
        'alsoHidden();',                                 // 3
        '/* a comment of its own */',                    // 4
        'after();',                                      // 5
    ].join('\n');
    assert.deepEqual(readScript(longer).pastCode, [2]);
    assert.ok(!scriptCode(longer).includes('idden();'), 'and here it loses every line to the next star-slash');
    // A comment that opens after code and ends on its own line is fine, and
    // so is one that opens a line after another has closed on it.
    for (const fine of [
        'run(); /* a note */ more();\nnext();',
        '/* one */ /* two\n   goes on */ code();\nnext();',
        "const glob = 'a/*';\nconst other = 'b*/';",
        'const re = /a\\/*b/;\nnext();',
        'const t = `${a /* inside */ }`;\nnext();',
    ]) {
        assert.deepEqual(readScript(fine).pastCode, [], fine);
    }

    const found = [];
    let opened = 0;
    for (const path of servedScripts({ vendored: true })) {
        const source = read(path);
        opened += (source.match(/\S.*\/\*/g) || []).length;
        for (const line of readScript(source).pastCode) found.push(`${path}:${line}`);
    }
    assert.ok(opened > 20, 'the check sees block comments that open after something on their line');
    assert.deepEqual(found, [], 'a line that begins inside a block comment which opened after code');
});

test('no served script has a line end other than a line feed', () => {
    // A carriage return on its own, U+2028 and U+2029 end a line for the
    // engine, and with it a // comment. The reader splits at line feeds
    // only, and would drop what follows on what it takes for one line.
    const hidden = '// a comment\u2028hidden();\nafter();';
    assert.deepEqual(oddLineEnds(hidden), [['U+2028', 1]]);
    assert.ok(!scriptCode(hidden).includes('hidden()'), 'the reader loses the call: this is the shape');
    assert.deepEqual(oddLineEnds('// a comment\rhidden();\n// b\u2029c();'), [['a carriage return on its own', 1], ['U+2029', 2]]);
    assert.deepEqual(oddLineEnds('one();\r\ntwo();\n'), [], 'a carriage return before a line feed is an ordinary line end');

    const found = servedScripts({ vendored: true }).flatMap(path => oddLineEnds(read(path)).map(([what, line]) => `${path}:${line}: ${what}`));
    assert.deepEqual(found, []);
});

test('a stylesheet is read with its one kind of comment', () => {
    const sheet = [
        '/* a comment */',                                       // 1
        '.a { color: red; } /* after a rule */',                 // 2
        '.b { position: fixed;',                                 // 3
        '// not a comment in a stylesheet; z-index: 7; }',       // 4
        '/*',                                                    // 5
        ' * z-index: 99;',                                       // 6
        ' */ .c { top: 0; }',                                    // 7
        '.d::after { content: "/* text */"; }',                  // 8
        ".e { background: url(//example.com/*.png); content: '*/'; }",   // 9
        '.f { top: 1px; /* one */ left: 2px; /* two */ }',       // 10
    ].join('\n');
    assert.deepEqual(stylesheetLines(sheet), [
        '',
        '.a { color: red; } ',
        '.b { position: fixed;',
        '// not a comment in a stylesheet; z-index: 7; }',
        '',
        '',
        ' .c { top: 0; }',
        '.d::after { content: "/* text */"; }',
        ".e { background: url(//example.com/*.png); content: '*/'; }",
        '.f { top: 1px;  left: 2px;  }',
    ]);
    assert.equal(stylesheetCode(sheet).split('\n').length, sheet.split('\n').length, 'every line keeps its number');
    // A comment left open takes the rest, as it does in the browser.
    assert.equal(stylesheetCode('.a { top: 0; }\n/* never closed\n.b { z-index: 5; }'), '.a { top: 0; }\n\n');
    // A string left open ends with its line, as it does in the browser.
    assert.equal(stylesheetCode('.a { content: "open; }\n/* a comment */.b { top: 0; }'), '.a { content: "open; }\n.b { top: 0; }');
    // An unquoted address is one however much space follows its bracket,
    assert.equal(
        stylesheetCode('.a { background: url(            //example.com/*.png); }\n.b { z-index: 7; }\n/* end */'),
        '.a { background: url(            //example.com/*.png); }\n.b { z-index: 7; }\n');
    // and a backslash takes the next character with it: this opens nothing.
    assert.equal(
        stylesheetCode('.a { --note: \\/*; z-index: 7; }\n/* end */'),
        '.a { --note: \\/*; z-index: 7; }\n');
    // A word that only ends in url is not an address.
    assert.equal(stylesheetCode('.a { --curl(x: 1; } /* c */.b { top: 0; }'), '.a { --curl(x: 1; } .b { top: 0; }');
});

test('a page is read without its comments, as a browser takes them', () => {
    assert.equal(pageCode('<!-- <b onclick="x()"></b> --><i></i>'), '<i></i>');
    assert.equal(pageCode('<p>one</p>\n<!--\n<b></b>\n-->\n<i></i>'), '<p>one</p>\n\n\n\n<i></i>', 'every line keeps its number');
    // An empty comment opens nothing: what follows it is on the page.
    assert.equal(pageCode('<!--> <b onclick="x()"></b> <!-- the end -->'), ' <b onclick="x()"></b> ');
    assert.equal(pageCode('<!---> <b onclick="x()"></b> <!-- the end -->'), ' <b onclick="x()"></b> ');
    assert.equal(pageCode('<!----><b></b>'), '<b></b>');
    // The other way a comment ends, and one that never does.
    assert.equal(pageCode('<!-- x --!><b></b>'), '<b></b>');
    assert.equal(pageCode('<i></i><!-- <b></b>'), '<i></i>');
    // Inside these elements nothing is a comment, so nothing after them is hidden.
    assert.equal(
        pageCode('<style>/* <!-- */</style><b onclick="x()"></b><!-- end -->'),
        '<style>/* <!-- */</style><b onclick="x()"></b>');
    assert.equal(
        pageCode('<script>const s = "<!--";</script><b onclick="x()"></b><!-- end -->'),
        '<script>const s = "<!--";</script><b onclick="x()"></b>');
    assert.equal(pageCode('<textarea><!-- kept --></textarea><!-- gone -->'), '<textarea><!-- kept --></textarea>');
    // A comment may hold what looks like one of those elements.
    assert.equal(pageCode('<!-- <script src="old.js"></script> --><i></i>'), '<i></i>');
});

test('the four served scripts an earlier remover cut into are read through', () => {
    // Each has a line comment with a slash-star in it. The lines named
    // here are from well inside the stretch that used to go missing after it.
    const landmarks = {
        'landing/join.js': ['const API_BASE = (() => {', 'function showState(state) {'],
        'landing/publicGames.js': ['function gameDateLabel(iso) {'],
        'service-worker.js': ['networkFirst.catch(() => matchFirst(navigationFallbacks(e.request, requestUrl))'],
        'store/sync.js': ["if (document.getElementById('selectTeamScreen')?.style.display !== 'none') {"],
    };
    for (const [path, lines] of Object.entries(landmarks)) {
        const source = read(path);
        assert.match(source, /^\s*\/\/.*\/\*/m, `${path} still has a line comment with a slash-star`);
        const code = scriptCode(source);
        for (const line of lines) {
            assert.ok(source.includes(line), `${path} still has: ${line}`);
            assert.ok(code.includes(line), `${path}: the reader kept: ${line}`);
        }
        // Nothing but comment lines went: every line left out begins, after
        // its indentation, as a comment does, or lies inside a block comment
        // that began at the start of a line.
        const kept = scriptLines(source);
        let inBlock = false;
        source.split('\n').forEach((line, i) => {
            const text = line.trim();
            const startsBlock = !inBlock && text.startsWith('/*');
            const comment = inBlock || startsBlock || text.startsWith('//') || text === '';
            if (startsBlock || inBlock) inBlock = !text.includes('*/', startsBlock ? 2 : 0);
            if (!kept[i].trim() && !comment) assert.fail(`${path}:${i + 1} was left out and is not a comment: ${text}`);
        });
    }
});
