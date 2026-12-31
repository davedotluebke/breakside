/**
 * What the receipt of a team erase says about the player records it did not
 * erase.
 *
 * Pure: no DOM, unit-tested directly (tests/unit/erasureNotes.test.mjs). The
 * erase dialog (erasure.js) shows the sentence as text.
 *
 * The sentence promises nothing the app cannot do. Erase is offered in the
 * edit dialog of a player who is on a roster and nowhere else
 * (rosterManagement.js), and no screen lists a player who is on no roster.
 * So for a record left on no team the one way is to write in, and the note
 * says so. The server's preview says the same before the coach confirms
 * (breakside_server/storage/erasure.py, erase_team), and so does the privacy
 * page (Deleting things, "Erasing a team").
 */
import { safeNumber } from '../utils/escapeHtml.js';

/**
 * @param {number} survivors - how many players the erase left
 *     (`orphanedPlayerIds` of the receipt).
 * @param {boolean} askedToErase - whether the coach asked for the players on
 *     no other team to be erased with it. Then the server leaves only a
 *     player whom another team put on its roster in the meantime: that one
 *     is on a team, and erasing them takes a coach of every team that lists
 *     them. Not asked, every survivor is on no roster now.
 * @returns {string} plain text, or '' when nobody was left.
 */
export function survivorNote(survivors, askedToErase) {
    const count = safeNumber(survivors);
    if (count < 1) return '';
    const one = count === 1;
    const lead = `${count} player record${one ? '' : 's'} survived — ` +
        `${one ? 'it was' : 'they were'} not erased with the team. `;
    if (askedToErase) {
        return lead +
            `Another team put ${one ? 'that player' : 'those players'} on its roster in the ` +
            'meantime, and erasing a player takes a coach of every team that lists them.';
    }
    return lead +
        `${one ? 'It is' : 'They are'} on no team now, and the app has no button that ` +
        `erases a player who is on no roster. To have ${one ? 'it' : 'one'} erased, ` +
        'write to us: Give Feedback in the menu reaches us.';
}
