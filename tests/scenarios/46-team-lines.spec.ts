/**
 * The team's lines: named groups of players, made on the roster screen from
 * the players who are ticked there (teams/rosterManagement.js addNewLine) and
 * picked for a point in a game.
 */
import { test, expect } from '@playwright/test';
import { goToApp, setupTeamWithPlayers, startGame, selectAllPlayers, DEFAULT_PLAYERS } from '../helpers/app';

// A game's Line tab has boxes of its own, and they stay ticked behind the
// roster screen. A line is made of the players ticked on the roster.
test('a line can be made during a game that has players picked for the point', async ({ page }) => {
  const [first, second] = DEFAULT_PLAYERS.map(p => p.name);
  await goToApp(page);
  await setupTeamWithPlayers(page, 'Lines Test Team');
  await startGame(page, 'offense');
  await selectAllPlayers(page);

  await page.click('#gameMenuBtn');
  await page.click('#menuRoster');
  for (const name of [first, second]) {
    await page.locator('#rosterList tr', { hasText: name }).locator('input[type="checkbox"]').check();
  }
  await page.fill('.line-name-input', 'Handlers');
  await page.click('.add-line-button');

  await page.click('.delete-line-button');
  await expect(page.locator('.delete-line-dialog .line-name')).toHaveText(['Handlers']);
  await expect(page.locator('.delete-line-dialog .line-players')).toHaveText([`${first}, ${second}`]);
});
