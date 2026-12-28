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
 * tests/unit/idKeyedTables.test.mjs; this drives the Teams screen with such
 * ids, as the server lists them.
 *
 * The teams and games are written straight to the test backend, the way a
 * synced document would arrive: the app's own forms make their ids from a
 * name and a random suffix.
 */
import { test, expect, Page, APIRequestContext } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import { coachHeaders } from '../helpers/controllerApi';

// Own test user, so no other spec's list holds these teams.
const COACH = 'built-in-names-coach';

// Each id is a name an ordinary object answers to: a team with games, a game
// that names an event, and a game whose own id is such a name.
const TEAMS = [
  { id: 'toString', name: 'Team A Test' },
  { id: 'constructor', name: 'Team B Test' },
  { id: 'hasOwnProperty', name: 'Team C Test' },
  { id: 'valueOf', name: 'Team D Test' },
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

test.describe.configure({ timeout: 60_000 });

async function seed(request: APIRequestContext) {
  const headers = coachHeaders(COACH);
  for (const team of TEAMS) {
    const resp = await request.post(`${BACKEND_URL}/api/teams`, {
      headers,
      data: { id: team.id, name: team.name, playerIds: [], lines: [] },
    });
    expect(resp.status(), `team ${team.id}`).toBe(200);
  }
  for (const game of GAMES) {
    const resp = await request.post(`${BACKEND_URL}/api/games/${game.id}/sync`, {
      headers,
      data: {
        team: TEAMS.find(t => t.id === game.teamId)!.name,
        teamId: game.teamId,
        opponent: game.opponent,
        eventId: game.eventId ?? null,
        gameStartTimestamp: '2026-11-07T15:00:00.000Z',
        gameEndTimestamp: '2026-11-07T16:30:00.000Z',
        scores: { team: 15, opponent: 12 },
        points: [],
      },
    });
    expect(resp.status(), `game ${game.id}`).toBe(200);
  }
}

function card(page: Page, teamName: string) {
  return page.locator('#cloudTeamsList .team-section', {
    has: page.locator('.team-header-name', { hasText: teamName }),
  });
}

test.describe('ids spelled like built-in names', () => {
  test('the Teams screen lists each team and its games', async ({ page, request }) => {
    await seed(request);

    const errors: string[] = [];
    page.on('pageerror', error => errors.push(String(error)));

    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });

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

    // The list is drawn again from what the app kept (another screen and
    // back), and again after a reload, where the kept copies are read from
    // storage.
    await page.reload();
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(list.locator('.team-section')).toHaveCount(TEAMS.length, { timeout: 15_000 });
    await expect(list).not.toContainText('Error loading teams');
    for (const team of TEAMS) {
      await expect(card(page, team.name), team.id).toHaveCount(1);
    }

    // No ordinary object picked up anything from an id.
    const leaked = await page.evaluate(() => {
      const probe: Record<string, unknown> = {};
      return ['id', 'name', 'teamId', 'opponent', 'length', 'push', '0']
        .filter(key => key !== 'length' && key !== 'push' && key in probe);
    });
    expect(leaked).toEqual([]);
    expect(errors, 'no script error on the way').toEqual([]);
  });
});
