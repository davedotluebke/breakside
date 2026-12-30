/*
 * No script of the site puts an email address into a URL it asks for.
 *
 * A log of requests keeps the URL of each one, query string and all, and
 * never the body. So the one question that is about an email address, the
 * lookup on the Email Lists screen, is asked by POST with the address in the
 * body, and privacy.html (How long it's kept, "The server's own log") says
 * that the app no longer puts a looked-up address there. This scan keeps
 * that true of every script and not only of that one; what the browser
 * really asks for is tests/scenarios/47-held-mail.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { scriptCode } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

/** The places in a script where an email address becomes part of a URL. */
function addressesInUrls(source) {
    const code = scriptCode(source);
    return [
        /[?&](?:e?mail|address)=/gi,                                        // `…?email=${…}`
        /encodeURI(?:Component)?\([^)]*(?:mail|address)/gi,                 // …/${encodeURIComponent(contact.email)}
        /(?:searchParams|params)\.(?:set|append)\(\s*['"`](?:e?mail|address)/gi,
        /new URLSearchParams\(\{[^}]*(?:mail|address)/gi,
    ].flatMap(pattern => code.match(pattern) || []);
}

/** Every script the site serves that the app's own authors wrote. */
function servedScripts() {
    const skip = new Set(['node_modules', 'tests', 'docs', 'data', 'scripts', 'breakside_server', 'breakside_vision', 'mockups', 'vendor']);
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

test('no script puts an email address into a URL', () => {
    const files = servedScripts();
    assert.ok(files.includes('teams/teamMail.js') && files.includes('landing/landing.js'), 'the scan reaches the scripts');
    const found = files.flatMap(file =>
        addressesInUrls(readFileSync(join(repoRoot, file), 'utf8')).map(place => `${file}: ${place}`));
    assert.deepEqual(found, []);
});

test('nothing is added to the path of the lookup, whatever it is called', () => {
    const code = scriptCode(readFileSync(join(repoRoot, 'teams', 'teamMail.js'), 'utf8'));
    const asked = code.match(/api\(\s*[^,)]*lookup[^,)]*/g);
    assert.deepEqual(asked, ["api('/lookup'"]);
});

test('the scan sees the ways it could be done', () => {
    for (const source of [
        'r = await api(`/lookup?email=${encodeURIComponent(q)}`);',
        'fetch(`${API}/people?team=1&mail=${q}`);',
        'fetch(`${API}/people/${encodeURIComponent(contact.email)}`);',
        'url.searchParams.set("email", q);',
        'params.append(\'address\', q);',
        'const query = new URLSearchParams({ team: id, email: q });',
    ]) {
        assert.ok(addressesInUrls(source).length, source);
    }
    for (const source of [
        'r = await api(\'/lookup\', { method: \'POST\', body: JSON.stringify({ email: q }) });',
        '// asked as /lookup?email= until the server took it in the body',
        'location.href = `/?open=mail&team=${encodeURIComponent(team.id)}`;',
        'link.href = `mailto:${esc(contact.email)}`;',
    ]) {
        assert.deepEqual(addressesInUrls(source), [], source);
    }
});
