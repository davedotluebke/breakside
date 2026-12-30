/**
 * Ids spelled like the names every object has
 *
 * A team, game or event id is whatever the server's document says it is. The
 * app files teams, games and events in tables keyed by those ids, and an
 * ordinary JavaScript object used as such a table answers to a handful of
 * names it was never given ("toString", "constructor", "__proto__", …). An id
 * spelled like one of them must be an id like any other: its team is listed,
 * its games are listed under it, and nothing else on the screen changes.
 *
 * The tables are made without a prototype (utils/idTable.js; ARCHITECTURE.md
 * § Markup and text). The pure parts are pinned in
 * tests/unit/idKeyedTables.test.mjs; this drives the screens that file what
 * the server lists under its ids: the Teams screen, on line and from what
 * the device kept, the team sync, and an event's share page.
 *
 * The app's own forms make their ids from a name and a random suffix, and
 * the server takes no id of this kind at any of its doors
 * (breakside_server/validation.py). So the teams and games are put on the
 * test backend under ordinary ids, and renamed on the way to the page and
 * back (`renameInFlight`): the page gets what a server that did hand out
 * such ids would send, in the server's real shapes.
 */
import { test, expect, Page, Route, APIRequestContext } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import { coachHeaders } from '../helpers/controllerApi';

// Own test user, so no other spec's list holds these teams.
const COACH = 'built-in-names-coach';

// Each id is a name an ordinary object answers to. A team with games, a team
// with none, a game that names an event, and a game whose own id is such a
// name.
const TEAMS = [
  { id: 'toString', name: 'Team A Test' },
  { id: 'constructor', name: 'Team B Test' },
  { id: 'hasOwnProperty', name: 'Team C Test' },
  { id: 'valueOf', name: 'Team D Test' },
  // No games: the one lookup that finds nothing filed under the id.
  { id: 'isPrototypeOf', name: 'Team E Test' },
];

const GAMES = [
  { id: 'built-in-names-game-1', teamId: 'toString', opponent: 'Rival One' },
  // Names an event its team does not have, under a name of the same kind:
  // listed with the team's other games, not lost and not grouped.
  { id: 'built-in-names-game-2', teamId: 'toString', opponent: 'Rival Two', eventId: 'constructor' },
  { id: 'built-in-names-game-3', teamId: 'constructor', opponent: 'Rival Three', eventId: 'valueOf' },
  // Game ids of the same kind, too.
  { id: '__proto__', teamId: 'hasOwnProperty', opponent: 'Rival Four', eventId: '__proto__' },
  { id: 'valueOf', teamId: 'valueOf', opponent: 'Rival Five' },
];

// What the test backend stores each of them under: the id the page sees, by
// kind, to an ordinary id. A name can stand for a team, a game and an event
// at once ("valueOf" does), so there is a table for each kind.
type Kind = 'team' | 'game' | 'event';
const STORED: Record<Kind, Map<string, string>> = {
  team: new Map(TEAMS.map((team, n) => [team.id, `built-in-names-team-${n + 1}`])),
  game: new Map([['__proto__', 'built-in-names-game-4'], ['valueOf', 'built-in-names-game-5']]),
  event: new Map([['constructor', 'built-in-names-event-1'], ['valueOf', 'built-in-names-event-2'],
    ['__proto__', 'built-in-names-event-3']]),
};
// And back: each stored id is one string, whatever its kind.
const SHOWN = new Map<string, string>(
  (Object.values(STORED) as Map<string, string>[]).flatMap(table => [...table].map(([shown, stored]) => [stored, shown])),
);

const stored = (kind: Kind, id: string) => STORED[kind].get(id) ?? id;

test.describe.configure({ timeout: 60_000 });

async function seed(request: APIRequestContext) {
  const headers = coachHeaders(COACH);
  for (const team of TEAMS) {
    // The server's own answer to such an id, so that this file says why the
    // renaming is there.
    const refused = await request.post(`${BACKEND_URL}/api/teams`, {
      headers,
      data: { id: team.id, name: team.name, playerIds: [], lines: [] },
    });
    expect(refused.status(), `team ${team.id} under its own name`).toBe(400);

    const resp = await request.post(`${BACKEND_URL}/api/teams`, {
      headers,
      data: { id: stored('team', team.id), name: team.name, playerIds: [], lines: [] },
    });
    expect(resp.status(), `team ${team.id}`).toBe(200);
  }
  for (const game of GAMES) {
    const resp = await request.post(`${BACKEND_URL}/api/games/${stored('game', game.id)}/sync`, {
      headers,
      data: {
        team: TEAMS.find(t => t.id === game.teamId)!.name,
        teamId: stored('team', game.teamId),
        opponent: game.opponent,
        eventId: game.eventId ? stored('event', game.eventId) : null,
        gameStartTimestamp: '2026-11-07T15:00:00.000Z',
        gameEndTimestamp: '2026-11-07T16:30:00.000Z',
        scores: { team: 15, opponent: 12 },
        points: [],
      },
    });
    expect(resp.status(), `game ${game.id}`).toBe(200);
  }
}

/** Every stored id in a JSON answer, as a value or as a key, by the name the page is to see. */
function toPage(value: unknown): unknown {
  if (typeof value === 'string') return SHOWN.get(value) ?? value;
  if (Array.isArray(value)) return value.map(toPage);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, inner]) => [SHOWN.get(key) ?? key, toPage(inner)]));
  }
  return value;
}

/** The page's request as the test backend knows it: ids in the path, and in a JSON body's id fields. */
function toServer(url: string, body: string | null): { url: string; body: string | null } {
  const parsed = new URL(url);
  const kinds: Record<string, Kind> = { teams: 'team', games: 'game', events: 'event' };
  const parts = parsed.pathname.split('/');            // '', 'api', 'teams', '<id>', ...
  const kind = kinds[parts[2]];
  if (kind && parts[3]) parts[3] = encodeURIComponent(stored(kind, decodeURIComponent(parts[3])));
  parsed.pathname = parts.join('/');
  let sent = body;
  if (body) {
    try {
      const document = JSON.parse(body);
      if (document && typeof document === 'object' && !Array.isArray(document)) {
        if (kind && typeof document.id === 'string') document.id = stored(kind, document.id);
        if (typeof document.teamId === 'string') document.teamId = stored('team', document.teamId);
        if (typeof document.eventId === 'string') document.eventId = stored('event', document.eventId);
        sent = JSON.stringify(document);
      }
    } catch {
      // Not JSON: sent as it is.
    }
  }
  return { url: parsed.toString(), body: sent };
}

/** Ask the test backend what the page asked, and give back its answer with the ids renamed. */
async function askRenamed(route: Route) {
  const request = route.request();
  const { url, body } = toServer(request.url(), request.postData());
  const response = await route.fetch({ url, ...(body === null ? {} : { postData: body }) });
  const type = response.headers()['content-type'] ?? '';
  if (!type.includes('application/json')) return { response, json: undefined as unknown };
  return { response, json: toPage(await response.json()) };
}

/** From here on, the page talks to the test backend through the renaming. */
async function renameInFlight(page: Page) {
  await page.route(`${BACKEND_URL}/api/**`, async (route) => {
    const { response, json } = await askRenamed(route);
    await route.fulfill(json === undefined ? { response } : { response, json });
  });
}

function card(page: Page, teamName: string) {
  return page.locator('#cloudTeamsList .team-section', {
    has: page.locator('.team-header-name', { hasText: teamName }),
  });
}

/**
 * The names an ordinary object answers to that it was never given: none,
 * unless a write meant for one entry of a table landed on what every object
 * inherits from. A page load starts afresh, so this is asked before each.
 */
function strayNames(page: Page) {
  return page.evaluate(() => {
    const probe: Record<string, unknown> = {};
    return ['id', 'name', 'teamId', 'opponent', 'eventId', 'scores', 'iconUrl', 'phase', 'basePlay', '0']
      .filter(key => key in probe);
  });
}

/** Every team is listed once, with exactly its own games under it. */
async function expectTeamsAndGames(page: Page) {
  const list = page.locator('#cloudTeamsList');
  await expect(list.locator('.team-section')).toHaveCount(TEAMS.length, { timeout: 15_000 });
  await expect(list).not.toContainText('Error loading teams');

  for (const team of TEAMS) {
    const section = card(page, team.name);
    await expect(section, team.id).toHaveCount(1);

    const games = GAMES.filter(g => g.teamId === team.id);
    const container = section.locator('.team-games-container');
    if (!(await container.isVisible())) {
      await section.locator('.team-header').click();
    }
    await expect(container).toBeVisible();
    // Each game once, as a game of its own: none of them is in an event.
    await expect(container.locator('.game-item'), team.id).toHaveCount(games.length);
    await expect(container.locator('.event-container'), team.id).toHaveCount(0);
    for (const game of games) {
      await expect(container.locator('.game-item', { hasText: `vs ${game.opponent}` })).toHaveCount(1);
      await expect(container.locator('.game-item', { hasText: `vs ${game.opponent}` })).toContainText('15-12');
    }
  }
}

test.describe('ids spelled like built-in names', () => {
  test('the Teams screen lists each team and its games', async ({ page, request }) => {
    await seed(request);
    await renameInFlight(page);

    const errors: string[] = [];
    page.on('pageerror', error => errors.push(String(error)));

    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await expectTeamsAndGames(page);

    // The team sync files the same teams in the device's own tables, and
    // goes through all of them whatever one of them holds: here, a team whose
    // icon is not an address at all.
    await page.route(`${BACKEND_URL}/api/auth/teams`, async (route) => {
      const { response, json } = await askRenamed(route);
      const body = json as any;
      body.teams.find((entry: any) => entry.team.id === 'constructor').team.iconUrl = { not: 'an address' };
      await route.fulfill({ response, json: body });
    });
    const synced = await page.evaluate(() => (window as any).syncUserTeams());
    expect(synced, 'the team sync ran to its end').toMatchObject({ success: true });
    await page.unroute(`${BACKEND_URL}/api/auth/teams`);
    const kept = await page.evaluate(async () => {
      const { teams } = await import('/store/storage.js');
      return teams.map((team: any) => team.id).sort();
    });
    expect(kept).toEqual(expect.arrayContaining(TEAMS.map(team => team.id)));
    expect(await strayNames(page), 'after the first list and the team sync').toEqual([]);

    // Again after a reload, where what the app kept is read back from
    // storage first.
    await page.reload();
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expectTeamsAndGames(page);

    // A change to a game the device keeps no copy of goes to the server and
    // changes nothing on the device: here the phase of the game whose id is
    // "__proto__", through the tables the sync layer has just read back from
    // storage.
    const relabelled = await page.evaluate(async () => {
      const { updateGamePhase } = await import('/store/sync.js');
      return updateGamePhase('__proto__', 'Pool A');
    });
    expect(relabelled).toMatchObject({ status: 'updated', phase: 'Pool A' });
    expect(await strayNames(page), 'after the change of phase').toEqual([]);

    // And with the server out of reach, where the list is drawn from the
    // device's copies alone.
    await page.route(`${BACKEND_URL}/**`, route => route.abort());
    await page.reload();
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#selectTeamScreen')).toContainText('showing games saved on this device', { timeout: 15_000 });
    for (const team of TEAMS) {
      await expect(page.locator('#selectTeamScreen .team-header-name', { hasText: team.name }), team.id).toHaveCount(1);
    }

    expect(await strayNames(page), 'after the list drawn from the device').toEqual([]);
    expect(errors, 'no script error on the way').toEqual([]);
  });

  test('an event\'s share page opened at a game it does not have shows the event', async ({ page }) => {
    // The address may name one of the event's games (&game=<id>). A name the
    // event has no game for is no game, whatever the name: the guest gets
    // the event's page.
    const asked: string[] = [];
    await page.route(`${BACKEND_URL}/api/share/**`, (route) => {
      const url = new URL(route.request().url());
      asked.push(url.pathname);
      const headers = { 'access-control-allow-origin': '*' };
      if (url.pathname === '/api/share/abc123') {
        return route.fulfill({
          status: 200, contentType: 'application/json', headers,
          body: JSON.stringify({ event: { name: 'Autumn Cup', phases: [], status: 'open' }, games: [], version: 'v1' }),
        });
      }
      return route.fulfill({ status: 404, contentType: 'application/json', headers, body: '{"detail":"Not found"}' });
    });
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(String(error)));

    for (const game of ['no-such-game', 'constructor', 'toString', '__proto__', 'hasOwnProperty']) {
      asked.length = 0;
      await page.goto(`/?share=abc123&game=${game}&api=${encodeURIComponent(BACKEND_URL)}`);
      await expect(page.locator('#shareEventScreen'), game).toBeVisible({ timeout: 10_000 });
      await expect(page.locator('#shareEventScreen'), game).toContainText('Autumn Cup');
      await expect(page, game).toHaveURL(url => !new URL(url).searchParams.has('game'));
      expect(asked.filter(path => path.includes('/games/')), `${game}: no game was asked for`).toEqual([]);
    }
    expect(errors, 'no script error on the way').toEqual([]);
  });
});
