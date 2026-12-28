/*
 * The reader the source scans use to leave comments out (./sourceText.mjs).
 *
 * A scan that passes because it never read the code is worse than no scan,
 * so the reader is tested for the one thing it must not do: leave code out.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { scriptCode, scriptLines } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

/** Every script the site serves that the app's own authors wrote. */
function servedScripts() {
    const skip = new Set(['node_modules', 'tests', 'docs', 'data', 'scripts', 'breakside_server', 'breakside_vision', 'vendor', 'mockups']);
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

/**
 * For each line of a script, whether it begins inside a template or a
 * string. A reading of its own, a character at a time: quoted strings,
 * templates with their ${ } parts, both kinds of comment, and a pattern
 * between slashes where one can stand (after an operator, an opening
 * bracket or a word such as return).
 */
function linesBeginningInText(source) {
    const before = /(^|[(,=:[!&|?{};+\-*%<>~^]|\b(return|typeof|case|in|of|delete|void|throw|new|else|do|instanceof|yield|await))\s*$/;
    const inText = [];
    const open = [];           // for each template being read, the braces open in its ${ } part
    let state = 'code', quote = '', braces = 0;
    for (let i = 0, lineStart = true; i <= source.length; i++) {
        if (lineStart) { inText.push(state === 'template' || state === 'string'); lineStart = false; }
        if (i === source.length) break;
        const c = source[i], d = source[i + 1];
        if (c === '\n') lineStart = true;
        if (state === 'line') { if (c === '\n') state = 'code'; continue; }
        if (state === 'block') { if (c === '*' && d === '/') { state = 'code'; i++; } continue; }
        if (state === 'string') {
            if (c === '\\') { i++; if (d === '\n') lineStart = true; continue; }
            if (c === quote || c === '\n') state = 'code';
            continue;
        }
        if (state === 'pattern') {
            if (c === '\\') { i++; continue; }
            if (c === '[') { while (i < source.length && source[i] !== ']' && source[i] !== '\n') { if (source[i] === '\\') i++; i++; } continue; }
            if (c === '/' || c === '\n') state = 'code';
            continue;
        }
        if (state === 'template') {
            if (c === '\\') { i++; if (d === '\n') lineStart = true; continue; }
            if (c === '`') { state = 'code'; continue; }
            if (c === '$' && d === '{') { open.push(braces); braces = 0; state = 'code'; i++; }
            continue;
        }
        if (c === '/' && d === '/') { state = 'line'; i++; continue; }
        if (c === '/' && d === '*') { state = 'block'; i++; continue; }
        if (c === '"' || c === "'") { state = 'string'; quote = c; continue; }
        if (c === '`') { state = 'template'; continue; }
        if (c === '{') { braces++; continue; }
        if (c === '}') {
            if (braces === 0 && open.length) { braces = open.pop(); state = 'template'; } else braces--;
            continue;
        }
        if (c === '/' && before.test(source.slice(Math.max(0, i - 40), i))) state = 'pattern';
    }
    return inText;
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

    const scripts = servedScripts();
    assert.ok(scripts.length > 100 && scripts.includes('main.js') && scripts.includes('landing/join.js'), 'the check sees the app');
    const found = [];
    let emptied = 0;
    for (const path of scripts) {
        const source = read(path);
        const kept = scriptLines(source);
        const inText = linesBeginningInText(source);
        source.split('\n').forEach((line, i) => {
            if (!line.trim() || kept[i].trim()) return;
            emptied += 1;
            if (inText[i]) found.push(`${path}:${i + 1}: ${line.trim()}`);
        });
    }
    assert.ok(emptied > 5000, 'the reader left comment lines out');
    assert.deepEqual(found, [], 'a line of a template or a string that begins like a comment');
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
