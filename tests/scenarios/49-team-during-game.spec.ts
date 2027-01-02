/**
 * What another coach adds to the team while a game is on appears here, without
 * this coach doing anything about it (store/sync.js followStoredTeam).
 *
 * The app does not refresh the teams during a game. So a player whom another
 * coach added was missing on this phone until it uploaded the team itself, or
 * its coach left the game. Now the controller ping says when the stored team
 * has changed, and on the roster screen, where the ping rests, a small request
 * at every refresh interval does.
 *
 * What an upload of the team does about it: 48-team-upload.spec.ts. That a
 * game in which nobody changes the team asks for nothing:
 * 09-in-game-change-gate.spec.ts.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { addPlayer, lineTabNames } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';
import {
  DANA, PLAYER_UPLOADS, PLAYERS_LIST, STORED_TEAM, REFRESH_INTERVAL_MS, coach, holdAnswers, everythingStored,
  rosterRow, tickBox, createLine, deleteFirstLine, openRoster, backToGame, gameOn, eventGameOn, joinGame,
  linesHere, storedNames, storedLines, storeElsewhere,
} from '../helpers/storedTeam';

const PING = /\/api\/games\/[^/]+\/ping$/;

const nextPing = (page: Page) => page.waitForResponse(r => PING.test(r.url()) && r.ok());

/** The phone is locked, or taken out again. */
const setVisibility = (page: Page, state: 'visible' | 'hidden') => page.evaluate(value => {
  Object.defineProperty(document, 'visibilityState', { value, configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
}, state);

/** Another coach puts a player on the roster of the event that is on. */
async function addToEvent(page: Page, playerId: string) {
  const eventId = await page.evaluate(() => (window as any).currentGame().eventId);
  const address = `${BACKEND_URL}/api/events/${eventId}`;
  const headers = coachHeaders(coach());
  const event = await (await page.request.get(address, { headers })).json();
  event.roster.playerIds.push(playerId);
  expect((await page.request.put(address, { headers, data: event })).ok()).toBe(true);
}

// The app may have asked for something just before a test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

test.describe('what another coach adds to the team during a game', () => {
  test('a player can be picked for the next point', async ({ page, browser }) => {
    await gameOn(page);
    await backToGame(page);
    const alice = page.locator('#panelActivePlayersTable tr', { hasText: 'Alice' }).locator('input');
    await alice.check();
    const other = await joinGame(browser);
    await openRoster(other);
    await everythingStored(page);
    const sent: string[] = [];
    page.on('request', r => {
      if (r.method() === 'POST' && !PING.test(r.url())) sent.push(new URL(r.url()).pathname);
    });

    await addPlayer(other, 'Dana', '22', 'FMP');
    await expect.poll(() => lineTabNames(page)).toEqual(['Alice', 'Dana']);
    await expect(alice).toBeChecked();
    // Every phone in the game gets here at about the same time. If each of
    // them uploaded its game now, all of them would read it again.
    await everythingStored(page);
    expect(sent).toEqual([]);
    await other.context().close();
  });

  test('a player appears on the roster that was opened from the game', async ({ page }) => {
    await page.clock.install();
    const teamId = await gameOn(page);
    await storeElsewhere(page, teamId, [DANA]);
    await page.clock.runFor(REFRESH_INTERVAL_MS);
    await expect(rosterRow(page, 'Dana')).toContainText('Dana (22)');
  });

  test('a player appears there after the phone was locked, too', async ({ page }) => {
    await page.clock.install();
    const teamId = await gameOn(page);
    await setVisibility(page, 'hidden');
    await storeElsewhere(page, teamId, [DANA]);
    await setVisibility(page, 'visible');
    await page.clock.runFor(REFRESH_INTERVAL_MS);
    await expect(rosterRow(page, 'Dana')).toContainText('Dana (22)');
  });

  test('a line can be picked for the next point', async ({ page }) => {
    const teamId = await gameOn(page);
    await backToGame(page);
    await storeElsewhere(page, teamId, [DANA], { lines: [{ name: 'Zone', players: ['Alice', 'Dana'] }] });
    await expect.poll(() => linesHere(page, teamId)).toEqual(['Zone: Alice, Dana']);
  });

  // An event lists its players by id. Read before the team, it would have one
  // who is not known here, and the message would give the id.
  test('a player who is on the event as well is named in the message about it', async ({ page }) => {
    const teamId = await eventGameOn(page);
    await backToGame(page);
    const answers = await holdAnswers(page, PLAYERS_LIST);
    await storeElsewhere(page, teamId, [DANA]);
    await answers.answered;
    await addToEvent(page, DANA.id);
    for (let i = 0; i < 2; i++) await nextPing(page);

    answers.release();
    await expect(page.locator('#toastContainer')).toContainText('Event roster updated: Dana added');
    expect(await lineTabNames(page)).toEqual(['Alice', 'Dana']);
  });
});

test('a line that is deleted here while the app asks for the team stays deleted', async ({ page }) => {
  await page.clock.install();
  const teamId = await gameOn(page);
  await tickBox(page, 'Alice').check();
  await createLine(page, 'Handlers');
  await everythingStored(page);
  const answers = await holdAnswers(page, STORED_TEAM);
  await page.clock.runFor(REFRESH_INTERVAL_MS);
  await answers.answered;
  await deleteFirstLine(page);

  answers.release();
  await everythingStored(page);
  expect(await linesHere(page, teamId)).toEqual([]);
  expect(await storedLines(page, teamId)).toEqual([]);
});

test('the app asks for the team again when there was no answer', async ({ page }) => {
  const teamId = await gameOn(page);
  await storeElsewhere(page, teamId, [DANA]);
  await page.route(STORED_TEAM, route => route.abort(), { times: 1 });
  const failed = page.waitForEvent('requestfailed', r => STORED_TEAM.test(r.url()));
  await backToGame(page);
  await failed;
  await expect.poll(() => lineTabNames(page)).toEqual(['Alice', 'Dana']);
});

test('a server that does not say whether the team has changed is not asked for it at every ping', async ({ page }) => {
  await page.route(PING, async route => {
    const response = await route.fetch();
    const { teamStamp, ...answer } = await response.json();
    await route.fulfill({ response, json: answer });
  });
  await gameOn(page);
  const asked: string[] = [];
  page.on('request', r => { if (STORED_TEAM.test(r.url())) asked.push(r.url()); });
  await backToGame(page);
  for (let i = 0; i < 3; i++) await nextPing(page);
  expect(asked).toEqual([]);
});

// After a request has failed the app sends nothing until another one succeeds,
// and on this screen the next one was the list of games, every 30 s.
test('a change on the roster that did not get through goes with the next look at the team', async ({ page }) => {
  await page.clock.install();
  const teamId = await gameOn(page);
  await page.route(/\/api\/games$/, route => route.abort());
  await page.route(PLAYER_UPLOADS, route => route.abort(), { times: 1 });
  const failed = page.waitForEvent('requestfailed', r => PLAYER_UPLOADS.test(r.url()));
  await addPlayer(page, 'Omar', '4', 'MMP');
  await failed;

  await page.clock.runFor(REFRESH_INTERVAL_MS);
  await everythingStored(page);
  expect(await storedNames(page, teamId)).toEqual(['Alice', 'Omar']);
});
