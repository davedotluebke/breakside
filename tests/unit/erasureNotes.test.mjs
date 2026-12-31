/*
 * teams/erasureNotes.js: what the receipt of a team erase says about the
 * player records it left.
 *
 * The sentence must not send a coach to a button the app does not have.
 * Erase is offered in the edit dialog of a player on a roster and nowhere
 * else, and the second test reads that out of the app's own source, so that
 * a second way in (a screen for players on no team, say) fails here and the
 * sentence gets looked at again.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { survivorNote } from '../../teams/erasureNotes.js';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

test('players kept on purpose: on no team, and the one way is to write in', () => {
    const one = survivorNote(1, false);
    assert.equal(
        one,
        '1 player record survived — it was not erased with the team. ' +
        'It is on no team now, and the app has no button that erases a player ' +
        'who is on no roster. To have it erased, write to us: Give Feedback in ' +
        'the menu reaches us.');

    const three = survivorNote(3, false);
    assert.match(three, /^3 player records survived — they were not erased with the team\. /);
    assert.match(three, /They are on no team now/);
    assert.match(three, /To have one erased, write to us/);

    for (const note of [one, three]) {
        assert.doesNotMatch(note, /individually/i, 'the app cannot erase them one at a time');
    }
});

test('the app offers Erase for a player in one place only', () => {
    // If this fails, a player can be erased from somewhere else as well:
    // read survivorNote() again, it may be saying less than the app can do.
    // main.js lists every module of the app (ARCHITECTURE.md § Module Loading).
    const main = readFileSync(join(repoRoot, 'main.js'), 'utf8');
    const modules = [...main.matchAll(/^import\s[^'"]*['"]\.\/([^'"]+\.js)['"]/gm)].map(m => m[1]);
    assert.ok(modules.length > 50, 'the import block of main.js was not read');
    assert.ok(modules.includes('teams/erasureNotes.js'), 'main.js lists the module under test');
    const callers = modules.filter(path =>
        /showErasePlayerDialog\(/.test(readFileSync(join(repoRoot, path), 'utf8')));
    assert.deepEqual(callers.sort(), ['teams/erasure.js', 'teams/rosterManagement.js']);

    // ...and there it acts on the player whose edit dialog is open, taken
    // from the current team's roster.
    const roster = readFileSync(join(repoRoot, 'teams', 'rosterManagement.js'), 'utf8');
    assert.match(roster, /currentTeam\?\.teamRoster\?\.find\(p => p\.id === editPlayerDialogPlayerId\)/);
});

test('players the coach asked to erase: only one another roster lists is left', () => {
    const one = survivorNote(1, true);
    assert.equal(
        one,
        '1 player record survived — it was not erased with the team. ' +
        'Another team put that player on its roster in the meantime, and ' +
        'erasing a player takes a coach of every team that lists them.');
    assert.match(survivorNote(2, true), /Another team put those players on its roster/);
    // Such a player is on a team: nothing about writing in, or about no team.
    assert.doesNotMatch(one, /write to us|on no team/);
});

test('nobody left, or a count that is not one: no sentence', () => {
    assert.equal(survivorNote(0, false), '');
    assert.equal(survivorNote(0, true), '');
    // The count comes from a server reply; only a number is written as one.
    assert.equal(survivorNote('<b>3</b>', false), '');
    assert.equal(survivorNote(undefined, false), '');
    assert.equal(survivorNote(NaN, true), '');
});
