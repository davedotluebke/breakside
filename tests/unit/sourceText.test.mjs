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
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { scriptCode, scriptLines } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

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
