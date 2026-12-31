/**
 * An upload of a team stores what was changed on this device, and leaves alone
 * what other coaches have stored since the device last saw the team
 * (store/sync.js withStoredTeam, store/teamMerge.js).
 *
 * The server replaces the stored team with the one it is sent, and the copy on
 * a device can be old: while a game is on the app does not refresh the teams,
 * and a change made without a connection is sent before anything is refreshed.
 * Sent as it was, that copy took off the team whoever another coach had added
 * meanwhile. So the app asks for the stored team first, and adds to it.
 *
 * In most of these tests another coach changes the team while a game is on
 * here, and then this device does. Dana is always the other coach's player.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { createTeam, addPlayer, backToStartGame, startGame, lineTabNames } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';
import {
  TEAM_UPLOADS, PLAYER_UPLOADS, PLAYERS_LIST, coach, holdUploads, holdAnswers, everythingStored,
  openApp, teamWithAlice, tickBox, takeOff, erasePlayer, confirmErase, createLine,
  rosterHere, keptHere, storedTeam, storedNames, storedLines, storeElsewhere,
} from '../helpers/storedTeam';

const DANA = { id: 'Dana-d0d0', name: 'Dana', gender: 'FMP', number: '22' };

/** What the app asks before it uploads a team. */
const STORED_TEAM = /\/api\/teams\/[^/]+$/;

/** From the game to the team's roster. */
async function openRoster(page: Page) {
  await page.click('#gameMenuBtn');
  await page.click('#menuRoster');
  await expect(page.locator('#rosterList')).toBeVisible();
}

/** The names that can be picked for the next point, in the game the roster was opened from. */
async function pickable(page: Page) {
  await page.click('#backToStartGameBtn');
  await expect(page.locator('.game-screen-container')).toBeVisible();
  return lineTabNames(page);
}

/** A game of a team with Alice is on; the coach is on the team's roster. */
async function gameOn(page: Page) {
  const teamId = await teamWithAlice(page);
  await backToStartGame(page);
  await startGame(page, 'offense');
  await openRoster(page);
  await everythingStored(page);
  return teamId;
}

/** On the first screen. A team with a game that is on can be open already. */
async function openTeamCard(page: Page) {
  await expect(page.locator('.team-header')).toBeVisible();
  if (!await page.locator('.team-games-container').isVisible()) await page.locator('.team-header').click();
}

/** From the roster to the card of the team on the first screen. */
async function backToTeamCard(page: Page) {
  await backToStartGame(page);
  await page.click('#backFromStartGameBtn');
  await openTeamCard(page);
}

/** As gameOn, with a game of an event. */
async function eventGameOn(page: Page) {
  const teamId = await teamWithAlice(page);
  await backToTeamCard(page);
  await page.click('.new-event-btn');
  await page.fill('#newEventName', 'Fall Test Classic');
  await page.click('#createEventBtn');
  await page.click('.event-new-game-btn');
  await startGame(page, 'offense');
  await openRoster(page);
  await everythingStored(page);
  return teamId;
}

/** Everybody called Dana: on the stored team, on the roster here, and in the game's event. */
async function danas(page: Page, teamId: string) {
  const eventId = await page.evaluate(() => (window as any).currentGame()?.eventId);
  const isDana = (idOrName: string) => idOrName.startsWith('Dana');
  const event = eventId
    ? await (await page.request.get(`${BACKEND_URL}/api/events/${eventId}`, { headers: coachHeaders(coach()) })).json()
    : null;
  return {
    stored: (await storedTeam(page, teamId)).playerIds.filter(isDana),
    here: (await rosterHere(page, teamId)).filter(isDana),
    ...(event ? { inEvent: event.roster.playerIds.filter(isDana) } : {}),
  };
}

/** From the game to the settings of its team. */
async function openTeamSettings(page: Page) {
  await page.click('#appMenuBtn');
  await page.click('#menuAppTeamSettings');
  await expect(page.locator('#teamSettingsScreen')).toBeVisible();
}

const addOmar = (page: Page) => addPlayer(page, 'Omar', '4', 'MMP');

test.describe('an upload of a team', () => {
  // The app may have asked for something just before a test ends.
  test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

  test('two coaches each add a player during a game, and both players are on the team', async ({ page, browser }) => {
    const teamId = await gameOn(page);
    const other = await (await browser.newContext()).newPage();
    await openApp(other);
    await openTeamCard(other);
    await other.locator('.game-item .game-join-btn', { hasText: 'Join' }).click();
    await openRoster(other);

    await addPlayer(other, 'Dana', '22', 'FMP');
    await everythingStored(other);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana']);
    await addOmar(page);
    await everythingStored(page);

    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana', 'Omar']);
    await other.context().close();
  });

  test('a change made without a connection keeps a player whom another coach has added', async ({ page }) => {
    const teamId = await gameOn(page);
    await page.context().setOffline(true);
    await addOmar(page);
    await storeElsewhere(page, teamId, [DANA]);

    await page.context().setOffline(false);
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana', 'Omar']);
  });

  test('that player appears on the roster here', async ({ page }) => {
    const teamId = await gameOn(page);
    await storeElsewhere(page, teamId, [DANA]);
    await addOmar(page);
    await expect(page.locator('#rosterList').getByText('Dana (22)')).toBeVisible();
  });

  test('that player can be picked for the next point at once', async ({ page }) => {
    await page.clock.install();
    const teamId = await gameOn(page);
    await storeElsewhere(page, teamId, [DANA]);
    const answers = await holdAnswers(page, STORED_TEAM);
    await addOmar(page);
    expect(await pickable(page)).toEqual(['Alice', 'Omar']);

    // The game's own polls draw the Line tab as well, and stand still now.
    await page.clock.pauseAt(await page.evaluate(() => Date.now()) + 1000);
    answers.release();
    await expect.poll(() => lineTabNames(page)).toEqual(['Alice', 'Dana', 'Omar']);
  });

  test.describe('does not bring back', () => {
    test('a player who was taken off here', async ({ page }) => {
      const teamId = await gameOn(page);
      await addPlayer(page, 'Bob', '11', 'MMP');
      await everythingStored(page);
      await storeElsewhere(page, teamId, [DANA]);

      await takeOff(page, 'Bob');
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana']);
      expect(await rosterHere(page, teamId)).toEqual(['Alice 7', 'Dana 22']);
    });

    test('a player who was taken off just before the app was closed', async ({ page }) => {
      const teamId = await gameOn(page);
      await addPlayer(page, 'Bob', '11', 'MMP');
      await everythingStored(page);
      await storeElsewhere(page, teamId, [DANA]);

      await page.route(`${BACKEND_URL}/**`, route => route.abort());
      await takeOff(page, 'Bob');
      await page.reload();
      await page.unroute(`${BACKEND_URL}/**`);
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana']);
      expect(await keptHere(page, teamId)).not.toContain('Bob');
    });

    // The answer still names him, in a line as well.
    test('a player who was erased while the app asked for the team', async ({ page }) => {
      const teamId = await gameOn(page);
      await addPlayer(page, 'Bob', '11', 'MMP');
      await tickBox(page, 'Alice').check();
      await tickBox(page, 'Bob').check();
      await createLine(page, 'Handlers');
      await everythingStored(page);
      const answers = await holdAnswers(page, STORED_TEAM);
      await addOmar(page);
      await answers.answered;
      await erasePlayer(page, 'Bob');

      answers.release();
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Omar']);
      expect(await storedLines(page, teamId)).toEqual(['Handlers: Alice']);
      expect(await keptHere(page, teamId)).not.toContain('Bob');
    });

    test('a team that was erased while the app asked for it', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const answers = await holdAnswers(page, STORED_TEAM);
      await addOmar(page);
      await answers.answered;
      await backToTeamCard(page);
      await page.getByTitle('Erase team permanently').click();
      await confirmErase(page);
      const sent: string[] = [];
      page.on('request', r => {
        if (r.method() === 'POST' && TEAM_UPLOADS.test(r.url())) sent.push(r.postDataJSON().name);
      });

      answers.release();
      // The next upload goes when the app is done with the one before.
      await createTeam(page, 'Another Test Team');
      await everythingStored(page);
      expect(sent).toEqual(['Another Test Team']);
      expect(await keptHere(page, teamId)).toBe('[]');
      const stored = await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(coach()) });
      expect(stored.ok()).toBe(false);
    });
  });

  // Two coaches add the same latecomer, and each device gives them an id. They
  // are one person: a coach sees one entry, and the stats go to it.
  test.describe('a late player whom both coaches add is on the team once', () => {
    test('in a game', async ({ page }) => {
      const teamId = await gameOn(page);
      await storeElsewhere(page, teamId, [DANA]);
      await addPlayer(page, 'Dana', '22', 'FMP');
      await everythingStored(page);

      expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'] });
      expect(await pickable(page)).toEqual(['Alice', 'Dana']);
    });

    // An event lists its players by id, and so does a scrimmage: with the id
    // from this device, she could not be picked, or would count as two.
    test('in a game of an event', async ({ page }) => {
      const teamId = await eventGameOn(page);
      await storeElsewhere(page, teamId, [DANA]);
      await addPlayer(page, 'Dana', '22', 'FMP');
      await everythingStored(page);

      expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'], inEvent: [DANA.id] });
      expect(await pickable(page)).toEqual(['Alice', 'Dana']);
    });

    test('in an event, when the coach has left the game by then', async ({ page }) => {
      const teamId = await eventGameOn(page);
      await page.context().setOffline(true);
      await addPlayer(page, 'Dana', '22', 'FMP');
      await page.click('#backToStartGameBtn');
      await page.click('#gameMenuBtn');
      await page.click('#menuLeaveGame');
      await expect(page.locator('#selectTeamScreen')).toBeVisible();
      await storeElsewhere(page, teamId, [DANA]);

      await page.context().setOffline(false);
      await everythingStored(page);
      expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'], inEvent: [DANA.id] });
    });

    test('in a scrimmage', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await addPlayer(page, 'Bob', '11', 'MMP');
      await backToTeamCard(page);
      await page.click('.new-scrimmage-btn');
      await page.click('#scrimmageStartX');
      await expect(page.locator('.game-screen-container')).toBeVisible();
      await openRoster(page);

      await storeElsewhere(page, teamId, [DANA]);
      await addPlayer(page, 'Dana', '22', 'FMP');
      await everythingStored(page);

      expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'] });
      expect(await pickable(page)).toContain('Dana');
      const squad = await page.evaluate(() => (window as any).currentGame().rosterSnapshot.players.map((p: any) => p.id));
      expect(squad.filter((id: string) => id.startsWith('Dana'))).toEqual([DANA.id]);
    });

    test('when a refresh has found out before the upload', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const upload = await holdUploads(page, PLAYER_UPLOADS);
      await addPlayer(page, 'Dana', '22', 'FMP');
      await storeElsewhere(page, teamId, [DANA]);
      await page.evaluate(() => (window as any).syncUserTeams());

      upload.open();
      await everythingStored(page);
      expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'] });
    });
  });

  test('a line deleted here is deleted, and no other', async ({ page }) => {
    const teamId = await gameOn(page);
    await tickBox(page, 'Alice').check();
    await createLine(page, 'Handlers');
    await everythingStored(page);
    await storeElsewhere(page, teamId, [], {
      lines: [{ name: 'Handlers', players: ['Alice'] }, { name: 'Zone', players: ['Alice'] }],
    });

    await page.click('.delete-line-button');
    await page.check('#line-0');
    await page.click('.delete-line-dialog .delete');
    await everythingStored(page);
    expect(await storedLines(page, teamId)).toEqual(['Zone: Alice']);
  });

  test('every setting that is changed here is stored, and no other is undone', async ({ page }) => {
    const teamId = await gameOn(page);
    await storeElsewhere(page, teamId, [DANA], { teamSymbol: 'RTT' });
    await openTeamSettings(page);
    await page.check('#setsEnabledToggle');
    await page.fill('#offensiveSetsInput', 'Vert, Ho');
    await page.click('#saveSetsBtn');
    await page.check('#viewerFunStatsToggle');
    await page.fill('#squadNameXInput', 'Owls');
    await page.click('#saveSquadNamesBtn');
    await everythingStored(page);

    expect(await storedTeam(page, teamId)).toMatchObject({
      setsEnabled: true, sets: { offensive: ['Vert', 'Ho'], defensive: [] },
      viewerStatsLevel: 'fun', squadNames: { X: 'Owls', Y: 'Light' }, teamSymbol: 'RTT',
    });
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana']);
  });

  test('the squad names of a new scrimmage are stored', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await backToTeamCard(page);
    await page.click('.new-scrimmage-btn');
    await page.fill('#scrimmageSquadNameX', 'Owls');
    await page.click('#scrimmageStartX');
    await expect(page.locator('.game-screen-container')).toBeVisible();
    await everythingStored(page);
    expect((await storedTeam(page, teamId)).squadNames).toEqual({ X: 'Owls', Y: 'Light' });
  });
});

// Without the stored team there is no telling whom another coach has added.
test.describe('while the stored team cannot be read', () => {
  test.beforeEach(({ page }) => page.clock.install());
  test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

  /** What waits on this device, and why. */
  const waiting = (page: Page): Promise<any[]> => page.evaluate(() =>
    JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]')
      .map(({ type, retryCount, lastError }: any) => ({ type, retryCount, lastError })));

  for (const [what, address] of [['the team', STORED_TEAM], ['the records of its players', PLAYERS_LIST]] as const) {
    test(`an upload waits for ${what}, and the game goes on without it`, async ({ page }) => {
      const teamId = await gameOn(page);
      await storeElsewhere(page, teamId, [DANA]);
      await page.route(address, () => { /* no answer */ });
      const asked = page.waitForRequest(address);
      await addOmar(page);
      await asked;
      await page.clock.runFor(10_000);

      await expect.poll(() => waiting(page)).toEqual([
        { type: 'team', retryCount: 0, lastError: 'The stored team could not be read within 10 s' },
      ]);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana']);

      await page.unroute(address);
      await page.clock.runFor(5_000);
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Dana', 'Omar']);
    });
  }

  // The event has gone without the team, with the id from this device.
  test('a late player whom both coaches add is put right in the event as well', async ({ page }) => {
    const teamId = await eventGameOn(page);
    await storeElsewhere(page, teamId, [DANA]);
    await page.route(STORED_TEAM, () => { /* no answer */ });
    const asked = page.waitForRequest(STORED_TEAM);
    await addPlayer(page, 'Dana', '22', 'FMP');
    await asked;
    await page.clock.runFor(10_000);
    await expect.poll(async () => (await waiting(page)).map(item => item.type)).toEqual(['team']);

    await page.unroute(STORED_TEAM);
    await page.clock.runFor(5_000);
    await everythingStored(page);
    expect(await danas(page, teamId)).toEqual({ stored: [DANA.id], here: ['Dana 22'], inEvent: [DANA.id] });
    expect(await pickable(page)).toEqual(['Alice', 'Dana']);
  });

  test('a server that asks to wait gets the time', async ({ page }) => {
    const teamId = await gameOn(page);
    await page.route(STORED_TEAM, route => route.fulfill({
      status: 503, headers: { 'access-control-allow-origin': '*' }, json: { detail: 'Back in a moment.' },
    }));
    await addOmar(page);
    await expect.poll(async () => (await waiting(page))[0]?.lastError)
      .toBe('Server returned 503 and asks to wait; next try in 5 s. The server said: Back in a moment.');
    expect((await waiting(page)).map(item => item.type)).toEqual(['team', 'game']);

    await page.unroute(STORED_TEAM);
    await page.clock.runFor(5_000);
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Omar']);
  });

  // The upload may be the one that makes the team; if not, its answer says so.
  test('a team that is not stored, for all this coach may know, is uploaded as it is', async ({ page }) => {
    const teamId = await gameOn(page);
    await page.route(STORED_TEAM, route => route.fulfill({
      status: 403, headers: { 'access-control-allow-origin': '*' }, json: { detail: 'Access denied.' },
    }));
    await addOmar(page);
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Omar']);
  });
});
