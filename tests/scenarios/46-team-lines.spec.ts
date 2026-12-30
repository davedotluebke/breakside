/**
 * The team's lines: named groups of players, made on the roster screen from
 * the players who are ticked there (teams/rosterManagement.js addNewLine) and
 * picked for a point in a game.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { goToApp, setupTeamWithPlayers, startGame, selectAllPlayers, DEFAULT_PLAYERS } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';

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

// During a game the app does not refresh the teams. What this device has of
// the team can be as old as the game, and an upload stores all of it.
test('a line made during a game does not take off a player whom another coach has added', async ({ page }) => {
  const headers = coachHeaders('test-user');
  const [first] = DEFAULT_PLAYERS.map(p => p.name);
  await goToApp(page);
  const uploaded = page.waitForRequest(r => r.url().endsWith('/api/teams') && r.method() === 'POST');
  await setupTeamWithPlayers(page, 'Lines Test Team');
  const teamId = (await uploaded).postDataJSON().id as string;
  await startGame(page, 'offense');
  const stored = async () => (await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers })).json();
  await expect.poll(async () => (await stored()).playerIds.length).toBe(DEFAULT_PLAYERS.length);

  const team = await stored();
  const playerIds = [...team.playerIds, 'Heidi-e1d1'];
  await page.request.post(`${BACKEND_URL}/api/players`,
    { headers, data: { id: 'Heidi-e1d1', name: 'Heidi', gender: 'FMP', number: 8, teamId } });
  await page.request.post(`${BACKEND_URL}/api/teams`,
    { headers, data: { ...team, playerIds, updatedAt: new Date().toISOString() } });

  await createLineInGame(page, 'Handlers', [first]);
  await expectLine(page, 'Handlers', [first]);
  await expect
    .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]').length))
    .toBe(0);
  expect((await stored()).playerIds).toEqual(playerIds);
});
