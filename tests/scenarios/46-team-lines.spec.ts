/**
 * The team's lines: named groups of players, made on the roster screen from
 * the players who are ticked there (teams/rosterManagement.js addNewLine) and
 * picked for a point in a game.
 */
import { test, expect, Page } from '@playwright/test';
import {
  goToApp, setupTeamWithPlayers, backToStartGame, startGame, selectAllPlayers, DEFAULT_PLAYERS,
} from '../helpers/app';
import {
  teamWithAlice, everythingStored, storeElsewhere, storedTeam, storedNames, storedLines,
} from '../helpers/storedTeam';

/** Make a line of these players on the roster screen of a game. */
async function createLineInGame(page: Page, name: string, players: string[]) {
  await page.click('#gameMenuBtn');
  await page.click('#menuRoster');
  for (const player of players) {
    await page.locator('#rosterList tr', { hasText: player }).locator('input[type="checkbox"]').check();
  }
  await page.fill('.line-name-input', name);
  await page.click('.add-line-button');
}

/** The team's lines are the ones the dialog for deleting one lists. */
async function expectLine(page: Page, name: string, players: string[]) {
  await page.click('.delete-line-button');
  await expect(page.locator('.delete-line-dialog .line-name')).toHaveText([name]);
  await expect(page.locator('.delete-line-dialog .line-players')).toHaveText([players.join(', ')]);
}

// A game's Line tab has boxes of its own, and they stay ticked behind the
// roster screen. A line is made of the players ticked on the roster.
test('a line can be made during a game that has players picked for the point', async ({ page }) => {
  const [first, second] = DEFAULT_PLAYERS.map(p => p.name);
  await goToApp(page);
  await setupTeamWithPlayers(page, 'Lines Test Team');
  await startGame(page, 'offense');
  await selectAllPlayers(page);

  await createLineInGame(page, 'Handlers', [first, second]);
  await expectLine(page, 'Handlers', [first, second]);
});

// During a game the app does not refresh the teams: what the other coach has
// changed is not on this device yet (48-team-upload.spec.ts).
test('a line made during a game is stored at once, next to what another coach has changed', async ({ page }) => {
  const teamId = await teamWithAlice(page);
  await backToStartGame(page);
  await startGame(page, 'offense');
  await storeElsewhere(page, teamId, [{ id: 'Nora-e1d1', name: 'Nora', gender: 'FMP', number: 8 }], {
    lines: [{ name: 'Zone', players: ['Alice', 'Nora'] }],
    teamSymbol: 'RTT',
  });

  await createLineInGame(page, 'Handlers', ['Alice']);
  await everythingStored(page);
  expect(await storedLines(page, teamId)).toEqual(['Zone: Alice, Nora', 'Handlers: Alice']);
  expect(await storedNames(page, teamId)).toEqual(['Alice', 'Nora']);
  expect((await storedTeam(page, teamId)).teamSymbol).toBe('RTT');
});
