/**
 * Event roster edited during an event game (teams/eventRoster.js,
 * game/gameScreenEvents.js openEventRosterFromGame, game/gameScreenSync.js).
 *
 * The weekend bug this pins: players unchecked from an event roster, then
 * re-checked when they turned up on Day 2, never showed on the Line tab —
 * the game fielded whatever copy of the event the device held. Now the
 * in-game menu has Event Roster + Stats for an event game, and what it
 * saves is what the Line tab offers from the next point:
 *   New Event → New Event Game → the Line tab lists the roster → uncheck a
 *   player in-game and save → gone from the Line tab, gone from the server's
 *   event → open again, Back without saving changes nothing → re-check them
 *   and add a pickup → both on the Line tab, both on the server; the game's
 *   snapshot grew to list the pickup (Review lists the snapshot).
 * The menu item stays hidden in a game outside an event.
 *
 * And a new event starts with everyone on the team, however slowly the last
 * player added reaches the server (teams/eventDialogs.js freshPlayerIds).
 */
import { test, expect, Page } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import {
  createTeam, openEditRoster, addPlayer, backToStartGame, startGame,
} from '../helpers/app';
import { coachHeaders, waitForGameOnServer } from '../helpers/controllerApi';

// Own test user, so other specs' teams never show up in this list. "Test" in
// the team name makes the app skip its leave / delete confirms (isTestTeam).
const COACH = 'event-roster-coach';
let TEAM = 'Event Roster Test Team';
const EVENT = 'Fall Test Classic';

const ROSTER = [
  { name: 'Alice', number: '7', gender: 'FMP' as const },
  { name: 'Bob', number: '11', gender: 'MMP' as const },
  { name: 'Charlie', number: '3', gender: 'MMP' as const },
  { name: 'Dana', number: '22', gender: 'FMP' as const },
];

test.describe.configure({ timeout: 120_000 });

/** A team name nobody has used on this backend yet (a retry would find the
 *  previous attempt's team of the same name, and so would another worker's
 *  test that began in the same millisecond). */
function uniqueTeamName(base: string) {
  return `${base} ${Date.now().toString(36)}-${test.info().workerIndex}`;
}

async function goToTeams(page: Page) {
  await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

function card(page: Page) {
  return page.locator('#cloudTeamsList .team-section', {
    has: page.locator('.team-header-name', { hasText: TEAM }),
  });
}

/** The card's games container is collapsible; open it if it is closed. */
async function expandCard(page: Page) {
  await expect(card(page)).toBeVisible({ timeout: 15_000 });
  const container = card(page).locator('.team-games-container');
  if (!(await container.isVisible())) {
    await card(page).locator('.team-header').click();
  }
  await expect(container).toBeVisible();
}

/** The event's group card on the team card, opened if it is collapsed. */
async function eventCard(page: Page) {
  const ev = card(page).locator('.event-container', {
    has: page.locator('.event-name', { hasText: EVENT }),
  });
  await expect(ev).toBeVisible({ timeout: 15_000 });
  if (await ev.evaluate(el => el.classList.contains('collapsed'))) {
    await ev.locator('.event-header-top').click();
  }
  await expect(ev.locator('.group-body')).toBeVisible();
  return ev;
}

/** The names on the Line tab: the players this game can field. */
async function lineTabNames(page: Page): Promise<string[]> {
  const table = page.locator('#panelActivePlayersTable');
  if (!(await table.isVisible())) {
    await page.click('#headerSegControl button[data-tab="line"]');
  }
  await expect(table).toBeVisible({ timeout: 8_000 });
  const boxes = table.locator('tbody input.active-checkbox');
  await expect(boxes.first()).toBeAttached({ timeout: 8_000 });
  const names = await boxes.evaluateAll(els => els.map(e => (e as HTMLElement).dataset.playerName || ''));
  return names.sort();
}

/** Open Event Roster + Stats from the in-game menu. */
async function openEventRosterFromMenu(page: Page) {
  await page.click('#gameMenuBtn');
  await expect(page.locator('#gameMenuDropdown')).toBeVisible();
  await expect(page.locator('#menuEventRoster')).toBeVisible();
  await page.click('#menuEventRoster');
  await expect(page.locator('#eventRosterScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#eventRosterHeader')).toContainText(EVENT);
  // The table is drawn once the event's games have loaded.
  await expect(page.locator('#eventRosterList tr', { hasText: 'Alice' })).toBeVisible({ timeout: 10_000 });
}

function rosterRow(page: Page, name: string) {
  return page.locator('#eventRosterList tr', { hasText: name });
}

/** Save and land back in the game. */
async function saveAndReturn(page: Page) {
  await page.click('#saveEventRosterBtn');
  await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#eventRosterScreen')).toBeHidden();
}

/** Player ids are `{name}-{hash}`: the names, sorted. */
function playerNames(ids: string[]) {
  return ids.map(id => id.replace(/-[^-]*$/, '')).sort();
}

/** Whether an upload of a team is still on this device's queue. */
function teamUploadWaiting(page: Page) {
  return page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]')
    .some((item: { type: string }) => item.type === 'team'));
}

async function serverEvent(page: Page, eventId: string) {
  const resp = await page.request.get(`${BACKEND_URL}/api/events/${eventId}`, { headers: coachHeaders(COACH) });
  expect(resp.ok(), `GET event ${eventId}`).toBeTruthy();
  return resp.json();
}

async function serverGame(page: Page, gameId: string) {
  const resp = await page.request.get(`${BACKEND_URL}/api/games/${gameId}`, { headers: coachHeaders(COACH) });
  return resp.ok() ? resp.json() : null;
}

test.describe('the players a new event starts with', () => {
  // The team list hands the New Event dialog the team as it was last drawn.
  // The upload that carries Dana is held back until the dialog is open, so
  // that copy is without her in every case. `read` is what becomes of the
  // question for the stored team when the event is made.
  const FIRST_THREE = ['Alice', 'Bob', 'Charlie'];
  const EVERYONE = [...FIRST_THREE, 'Dana'];
  const cases = [
    { name: 'her upload is still waiting', landed: false, read: 'answered' },
    { name: 'her upload arrived while the dialog was open', landed: true, read: 'answered' },
    { name: 'it arrived, but the team cannot be read', landed: true, read: 'refused' },
    { name: 'it arrived, but the answer takes too long', landed: true, read: 'left open' },
  ];
  for (const { name, landed, read } of cases) {
    test(`everyone on the team: ${name}`, async ({ page }) => {
      TEAM = uniqueTeamName('New Event Test Team');
      let teamId = '';
      let letDanaThrough = () => {};
      const danaMayGo = new Promise<void>(resolve => { letDanaThrough = resolve; });
      await page.route(/\/api\/teams$/, async route => {
        if (route.request().method() === 'POST') {
          const team = route.request().postDataJSON();
          teamId = team.id;
          if (playerNames(team.playerIds).includes('Dana')) await danaMayGo;
        }
        await route.continue();
      });

      const storedNames = async () => {
        const resp = await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(COACH) });
        return resp.ok() ? playerNames((await resp.json()).playerIds) : [];
      };

      await goToTeams(page);
      await createTeam(page, TEAM);
      await openEditRoster(page);
      for (const p of ROSTER.slice(0, 3)) await addPlayer(page, p.name, p.number, p.gender);
      await expect.poll(storedNames, { message: 'the first three never arrived', timeout: 15_000 }).toEqual(FIRST_THREE);
      await addPlayer(page, ROSTER[3].name, ROSTER[3].number, ROSTER[3].gender);
      await backToStartGame(page);
      await page.click('#backFromStartGameBtn');
      await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
      await expandCard(page);
      await card(page).locator('.new-event-btn').click();
      await expect(page.locator('#createEventModal')).toBeVisible();
      await page.fill('#newEventName', EVENT);

      if (landed) {
        letDanaThrough();
        await expect.poll(() => teamUploadWaiting(page), { message: 'the team upload never finished', timeout: 15_000 }).toBe(false);
        expect(await storedNames()).toEqual(EVERYONE);
      } else {
        expect(await teamUploadWaiting(page)).toBe(true);
        expect(await storedNames()).toEqual(FIRST_THREE);
      }
      await page.route(new RegExp(`/api/teams/${teamId}$`), async route => {
        if (read === 'answered') await route.continue();
        if (read === 'refused') await route.fulfill({ status: 503, body: '' });
      });

      const [created] = await Promise.all([
        page.waitForResponse(r => /\/api\/events$/.test(r.url()) && r.request().method() === 'POST'),
        page.click('#createEventBtn'),
      ]);
      expect(created.ok()).toBeTruthy();
      const { event } = await created.json();
      expect(playerNames(event.roster.playerIds)).toEqual(EVERYONE);
      await expect(page.locator('#createEventModal')).toHaveCount(0, { timeout: 10_000 });
      letDanaThrough();
    });
  }
});

test.describe('event roster from the in-game menu', () => {
  test('uncheck, re-check and add a pickup without leaving the game', async ({ page }) => {
    TEAM = uniqueTeamName('Event Roster Test Team');
    await goToTeams(page);
    await createTeam(page, TEAM);
    await openEditRoster(page);
    for (const p of ROSTER) await addPlayer(page, p.name, p.number, p.gender);
    await backToStartGame(page);
    await page.click('#backFromStartGameBtn');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });

    // ── New Event, then a game inside it ──
    await expandCard(page);
    await card(page).locator('.new-event-btn').click();
    await expect(page.locator('#createEventModal')).toBeVisible();
    await page.fill('#newEventName', EVENT);
    await page.click('#createEventBtn');
    await expect(page.locator('#createEventModal')).toHaveCount(0, { timeout: 10_000 });

    const ev = await eventCard(page);
    await ev.locator('.event-new-game-btn').click();
    await expect(page.locator('#startGameSubscreen')).toBeVisible({ timeout: 10_000 });
    await startGame(page, 'offense');

    // The whole event roster (everyone, on a fresh event) is on the Line tab.
    expect(await lineTabNames(page)).toEqual(['Alice', 'Bob', 'Charlie', 'Dana']);
    const ids = await page.evaluate(() => {
      const g = (window as any).currentGame();
      return { gameId: g.id as string, eventId: g.eventId as string };
    });
    expect(ids.eventId).toBeTruthy();

    // ── Dana didn't make it: uncheck her from the game ──
    await openEventRosterFromMenu(page);
    await expect(rosterRow(page, 'Dana').locator('input[type="checkbox"]')).toBeChecked();
    await rosterRow(page, 'Dana').locator('input[type="checkbox"]').uncheck();
    await saveAndReturn(page);
    expect(await lineTabNames(page)).toEqual(['Alice', 'Bob', 'Charlie']);

    // The save reached the server before the game came back.
    let stored = await serverEvent(page, ids.eventId);
    const danaId = (stored.roster.playerIds as string[]).find(id => id.startsWith('Dana'));
    expect(danaId).toBeUndefined();
    expect((stored.roster.playerIds as string[]).length).toBe(3);

    // ── Back without saving changes nothing ──
    await openEventRosterFromMenu(page);
    await expect(rosterRow(page, 'Dana').locator('input[type="checkbox"]')).not.toBeChecked();
    await rosterRow(page, 'Dana').locator('input[type="checkbox"]').check();
    await page.click('#backFromEventRosterBtn');
    await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 10_000 });
    expect(await lineTabNames(page)).toEqual(['Alice', 'Bob', 'Charlie']);

    // ── Dana turned up after all, and Zed is playing with us today ──
    await openEventRosterFromMenu(page);
    await rosterRow(page, 'Dana').locator('input[type="checkbox"]').check();
    await page.fill('#eventNewPlayerInput', 'Zed');
    await page.fill('#eventNewPlayerNumberInput', '99');
    await page.click('#eventAddFMPBtn');
    await expect(page.locator('#eventRosterList tr', { hasText: /Zed \(99\) \(pickup\)/ })).toBeVisible();
    await saveAndReturn(page);
    expect(await lineTabNames(page)).toEqual(['Alice', 'Bob', 'Charlie', 'Dana', 'Zed']);

    stored = await serverEvent(page, ids.eventId);
    expect((stored.roster.playerIds as string[]).some(id => id.startsWith('Dana'))).toBeTruthy();
    expect((stored.roster.pickupPlayers as any[]).map(p => p.name)).toEqual(['Zed']);

    // The game's snapshot grew to list the pickup, and that reached the
    // server on the game's next sync (Review lists the snapshot).
    await expect
      .poll(
        async () => {
          const doc = await serverGame(page, ids.gameId);
          return (doc?.rosterSnapshot?.players || []).map((p: any) => p.name).sort();
        },
        { message: 'the grown snapshot never reached the server', timeout: 20_000, intervals: [250] },
      )
      .toEqual(['Alice', 'Bob', 'Charlie', 'Dana', 'Zed']);
  });

  // The table is drawn once the event's games have loaded, which takes a while
  // on a slow connection. Until then the one from last time must not stand
  // there: a box in it can show a tick that was never saved.
  test('opened again, it does not show what was changed and not saved last time', async ({ page }) => {
    TEAM = uniqueTeamName('Event Roster Test Team');
    await goToTeams(page);
    await createTeam(page, TEAM);
    await openEditRoster(page);
    await addPlayer(page, 'Alice', '7', 'FMP');
    await addPlayer(page, 'Bob', '11', 'MMP');
    await backToStartGame(page);
    await page.click('#backFromStartGameBtn');
    await expandCard(page);
    await card(page).locator('.new-event-btn').click();
    await page.fill('#newEventName', EVENT);
    await page.click('#createEventBtn');
    await expect(page.locator('#createEventModal')).toHaveCount(0, { timeout: 10_000 });
    await (await eventCard(page)).locator('.event-new-game-btn').click();
    await expect(page.locator('#startGameSubscreen')).toBeVisible({ timeout: 10_000 });
    await startGame(page, 'offense');
    const gameId = await page.evaluate(() => (window as any).currentGame().id as string);
    await waitForGameOnServer(page.request, gameId, COACH);

    await openEventRosterFromMenu(page);
    await rosterRow(page, 'Bob').locator('input[type="checkbox"]').uncheck();
    await page.click('#backFromEventRosterBtn');
    await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 10_000 });

    let gamesArrive = () => {};
    const arrived = new Promise<void>(resolve => { gamesArrive = resolve; });
    await page.route(`${BACKEND_URL}/api/games/${gameId}`, async (route) => {
      if (route.request().method() === 'GET') await arrived;
      await route.continue();
    });
    await page.click('#gameMenuBtn');
    await page.click('#menuEventRoster');
    await expect(page.locator('#eventRosterHeader')).toContainText('Loading');
    await expect(rosterRow(page, 'Bob')).toHaveCount(0);

    gamesArrive();
    await expect(rosterRow(page, 'Bob').locator('input[type="checkbox"]')).toBeChecked();
  });

  test('the menu item is only offered in an event game', async ({ page }) => {
    TEAM = uniqueTeamName('Event Roster Test Team');
    await goToTeams(page);
    await createTeam(page, TEAM);
    await openEditRoster(page);
    await addPlayer(page, 'Alice', '7', 'FMP');
    await backToStartGame(page);
    await startGame(page, 'offense');

    await page.click('#gameMenuBtn');
    await expect(page.locator('#gameMenuDropdown')).toBeVisible();
    await expect(page.locator('#menuRoster')).toBeVisible();
    await expect(page.locator('#menuEventRoster')).toBeHidden();
  });

  test("another coach's roster edit reaches a coach already in the game", async ({ page }) => {
    TEAM = uniqueTeamName('Event Roster Test Team');
    await goToTeams(page);
    await createTeam(page, TEAM);
    await openEditRoster(page);
    await addPlayer(page, 'Alice', '7', 'FMP');
    await addPlayer(page, 'Bob', '11', 'MMP');
    await backToStartGame(page);
    await page.click('#backFromStartGameBtn');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });

    await expandCard(page);
    await card(page).locator('.new-event-btn').click();
    await expect(page.locator('#createEventModal')).toBeVisible();
    await page.fill('#newEventName', EVENT);
    await page.click('#createEventBtn');
    await expect(page.locator('#createEventModal')).toHaveCount(0, { timeout: 10_000 });
    const ev = await eventCard(page);
    await ev.locator('.event-new-game-btn').click();
    await expect(page.locator('#startGameSubscreen')).toBeVisible({ timeout: 10_000 });
    await startGame(page, 'offense');
    expect(await lineTabNames(page)).toEqual(['Alice', 'Bob']);
    const ids = await page.evaluate(() => {
      const g = (window as any).currentGame();
      return { gameId: g.id as string, eventId: g.eventId as string };
    });

    // The edit must come after this phone is settled in the game: the game's
    // first sync has landed (it rewrites the event's gameIds, moving the
    // stamp) and a ping has recorded the event's stamp as the baseline. Game
    // creation is offline-first, so the server can lag the screen by seconds.
    await waitForGameOnServer(page.request, ids.gameId, COACH);
    await page.waitForResponse(r => r.url().includes('/ping') && r.status() === 200, { timeout: 15_000 });

    // A second coach, on their own phone, takes Bob off the event roster and
    // adds Zed as a pickup — the same PUT the app's save makes.
    const stored = await serverEvent(page, ids.eventId);
    const edited = {
      ...stored,
      roster: {
        playerIds: (stored.roster.playerIds as string[]).filter(id => !id.startsWith('Bob')),
        pickupPlayers: [{ id: 'Zed-9999', name: 'Zed', gender: 'FMP', number: '99' }],
        overrides: {},
      },
    };
    const put = await page.request.put(`${BACKEND_URL}/api/events/${ids.eventId}`, {
      headers: coachHeaders('event-roster-coach-b'), data: edited,
    });
    expect(put.ok(), 'coach B saves the event').toBeTruthy();

    // The ping carries the event's stamp; the first one after the write has
    // this phone refetch the event and redraw the Line tab, no leaving the
    // game — and say what changed.
    await expect
      .poll(() => lineTabNames(page), { message: 'the Line tab never followed the edit', timeout: 20_000, intervals: [500] })
      .toEqual(['Alice', 'Zed']);
    await expect(page.locator('#toastContainer')).toContainText('Event roster updated: Zed added; Bob removed', { timeout: 5_000 });
  });
});
