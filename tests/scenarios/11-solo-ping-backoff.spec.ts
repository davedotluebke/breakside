/**
 * Solo-coach ping backoff (POLLING_OPTIMIZATION.md F4)
 *
 * After F1 the controller ping is the ONLY in-game network loop — everything
 * else was either removed or gated. It runs at 2s because the coach holds a
 * role. But a coach alone in a game is pinging 30x/minute to keep a role
 * nobody is contesting and, since F1 put the change stamp on that same ping,
 * to detect changes nobody is making. So the server names the cadence: slow
 * while solo, fast the moment a second coach connects.
 *
 * Three things have to hold together, and each one alone is trivially
 * satisfiable by breaking another:
 *
 *   1. A solo coach really does back off.        ("a solo coach's ping...")
 *   2. A second coach's arrival is noticed, and  ("a second coach's arrival...")
 *      bounded — this is the cost the backoff buys, so it gets pinned, not
 *      hidden. Other specs synchronize past it with waitForMultiCoachSeen.
 *   3. Roles survive the slow cadence.           ("a backed-off coach keeps...")
 *
 * (3) is the one that would fail silently and matter most: ping too slowly and
 * the server frees your role mid-game. The margin is large (120s expiry vs a
 * 10s cadence) but the whole point of backing off is to spend some of it.
 */
import { test, expect, Page, APIRequestContext } from '@playwright/test';
import {
  BACKEND_URL,
  TEST_PARAMS,
  PING_INTERVAL_SOLO_MS,
  PING_INTERVAL_MULTI_MS,
} from '../helpers/constants';
import { setupTeamWithPlayers, startGame } from '../helpers/app';
import {
  waitForGameOnServer,
  coachHeaders,
  waitForMultiCoachSeen,
} from '../helpers/controllerApi';

const COACH_A = 'backoff-coach-a';
const COACH_B = 'backoff-coach-b';

// Cadences come from the harness (playwright.config.ts sets the backend's
// BREAKSIDE_PING_INTERVAL_*), scaled down from production's 10s/2s so these
// measurements take seconds. The *ratio* is what the assertions below rely on;
// the production values themselves are pinned in the backend unit tests.

// These specs measure elapsed cadence, so they need longer than the 30s
// default. The measurements themselves are only a few seconds; the headroom is
// for setup, because game creation is offline-first and the first sync can lag
// the UI by 5s+ (see helpers/controllerApi.ts) — considerably more when four
// workers are competing. A 90s ceiling still lost that race once.
test.describe.configure({ timeout: 120_000 });

async function getGameId(page: Page): Promise<string> {
  return page.evaluate(() => {
    const w = window as any;
    const game = typeof w.currentGame === 'function' ? w.currentGame() : w.currentGame;
    return game?.id;
  });
}

/** Count controller pings issued by the page. */
function countPings(page: Page, gameId: string) {
  const state = { count: 0 };
  const target = `${BACKEND_URL}/api/games/${gameId}/ping`;
  page.on('request', (req) => {
    if (req.url().split('?')[0] === target) state.count++;
  });
  return state;
}

/**
 * A coach sitting alone in a live game, already settled onto the slow cadence.
 *
 * The first ping goes out at the role-based 2s rate — the client can't know it
 * is solo until the server has told it — so measurements have to start after
 * that response has been applied, not at game start.
 */
async function soloCoachInSettledGame(
  page: Page,
  request: APIRequestContext,
  teamName: string,
) {
  // Team ids hash from the team NAME, so two runs of one test share a team —
  // and the second then resumes the first's in-progress game. Both pages are
  // the same account with different instance ids, which correctly trips the
  // duplicate-instance guard and hands them the FAST cadence, so a spec about
  // being solo fails in a thoroughly confusing way. Unique per worker and
  // repeat so `--repeat-each` stress runs stay isolated.
  const info = test.info();
  const unique = `${teamName} ${info.workerIndex}-${info.repeatEachIndex}`;

  await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
  await setupTeamWithPlayers(page, unique);
  await startGame(page, 'offense');

  const gameId = await getGameId(page);
  await waitForGameOnServer(request, gameId, COACH_A);

  const pingResponse = await page.waitForResponse(
    (r) => r.url().split('?')[0] === `${BACKEND_URL}/api/games/${gameId}/ping` && r.ok(),
    { timeout: 15_000 },
  );
  const ping = await pingResponse.json();

  // The contract the client depends on. If the server stops naming a cadence,
  // the client silently falls back to 2s and the rest of this spec is vacuous.
  expect(
    ping.pingInterval,
    'a solo coach should be told to back off',
  ).toBe(PING_INTERVAL_SOLO_MS);

  return gameId;
}

test.describe('solo ping backoff', () => {
  test("a solo coach's ping drops to the backed-off cadence", async ({ page, request }) => {
    const gameId = await soloCoachInSettledGame(page, request, 'Backoff Solo Team');

    // Let the client apply the cadence it was just handed before counting.
    await page.waitForTimeout(PING_INTERVAL_SOLO_MS);

    const pings = countPings(page, gameId);
    const windowMs = PING_INTERVAL_SOLO_MS * 4;
    await page.waitForTimeout(windowMs);

    // Assert against the midpoint of the two rates, so the test fails on a
    // real regression to the fast cadence rather than on scheduling jitter.
    const atFastRate = windowMs / PING_INTERVAL_MULTI_MS;
    expect(
      pings.count,
      `expected roughly ${windowMs / PING_INTERVAL_SOLO_MS} pings at the solo cadence, got ${pings.count}`,
    ).toBeLessThan(atFastRate / 2);

    // ...and the reason must be "slowed down", not "stopped".
    expect(pings.count, 'the ping loop must still be running').toBeGreaterThan(0);
  });

  test("a second coach's arrival brings the cadence back within one slow interval", async ({
    page,
    request,
  }) => {
    const gameId = await soloCoachInSettledGame(page, request, 'Backoff Snapback Team');
    await page.waitForTimeout(PING_INTERVAL_SOLO_MS);

    // Coach B's app enters the game and pings, exactly as a real one does.
    const t0 = Date.now();
    await request.post(`${BACKEND_URL}/api/games/${gameId}/ping`, {
      headers: coachHeaders(COACH_B),
    });

    // Discovery is bounded by the backed-off interval: A finds out on its next
    // ping. This is the latency the backoff costs, stated as a number.
    await waitForMultiCoachSeen(page, PING_INTERVAL_SOLO_MS * 4);
    const discoveryMs = Date.now() - t0;
    // Bounded by roughly one interval — the claim is "one ping late", not "some
    // unbounded time". Slack covers the poll granularity above, not a second
    // interval, so a regression to two-intervals-late still fails.
    expect(
      discoveryMs,
      `a solo coach should notice an arrival within about one slow interval; took ${discoveryMs}ms`,
    ).toBeLessThan(PING_INTERVAL_SOLO_MS * 2);

    // Having noticed, the client must actually speed back up.
    const pings = countPings(page, gameId);
    const windowMs = PING_INTERVAL_SOLO_MS * 2;
    await page.waitForTimeout(windowMs);

    const atSoloRate = windowMs / PING_INTERVAL_SOLO_MS;
    expect(
      pings.count,
      `expected roughly ${windowMs / PING_INTERVAL_MULTI_MS} pings at the fast cadence, got ${pings.count}`,
    ).toBeGreaterThan(atSoloRate * 2);
  });

  test('one account open twice is warned about, not silently backed off', async ({
    page,
    request,
  }) => {
    /**
     * Connected coaches are keyed by user id, so a second instance of the SAME
     * account is invisible as a coach — the game still looks solo. Both copies
     * would back off while each was in fact a remote writer for the other,
     * which is the one case where the backoff is actively wrong.
     *
     * The second instance is simulated with a ping carrying a different
     * instance header, which is exactly what a second copy of the app sends.
     */
    const gameId = await soloCoachInSettledGame(page, request, 'Backoff Duplicate Team');

    const pingAsSecondCopy = () =>
      request.post(`${BACKEND_URL}/api/games/${gameId}/ping`, {
        headers: {
          ...coachHeaders(COACH_A),
          'X-Breakside-Instance': 'a-second-copy-of-the-app',
        },
      });

    const first = await pingAsSecondCopy();
    expect(first.ok()).toBe(true);
    expect((await first.json()).duplicateInstance).toBe(true);

    // Keep the second copy alive the way a real one is: it gets told the fast
    // cadence too, and instance liveness is a multiple of the *current*
    // cadence — so a copy that pings once and stops correctly ages out within
    // a fraction of a second once both sides have sped up.
    let running = true;
    const secondCopy = (async () => {
      while (running) {
        await pingAsSecondCopy().catch(() => {});
        await new Promise((r) => setTimeout(r, PING_INTERVAL_MULTI_MS));
      }
    })();

    try {
      await expect(
        page.locator('.toast', { hasText: 'open on another device' }),
      ).toBeVisible({ timeout: PING_INTERVAL_SOLO_MS * 2 });

      // The guard that matters more than the warning: neither copy is left
      // backed off, so they can still see each other's writes.
      const pings = countPings(page, gameId);
      const windowMs = PING_INTERVAL_SOLO_MS * 2;
      await page.waitForTimeout(windowMs);
      expect(
        pings.count,
        `a duplicated account must stay on the fast cadence; got ${pings.count} pings`,
      ).toBeGreaterThan((windowMs / PING_INTERVAL_SOLO_MS) * 2);
    } finally {
      running = false;
      await secondCopy;
    }
  });

  test('the open-twice warning is given once per other copy, not each time it returns', async ({
    page,
    request,
  }) => {
    /**
     * The server ages a copy out after a few missed pings, so the duplicate
     * state flaps whenever the other device is put down: a tab in the
     * background, a phone in a dead zone or in airplane mode. The warning
     * used to re-arm on each clear and fire again on each return, which on a
     * sideline is over and over. It is about a copy, not a moment: a copy
     * that comes back is the same copy.
     */
    const gameId = await soloCoachInSettledGame(page, request, 'Backoff Returning Copy Team');
    const warning = page.locator('.toast:not(.toast-hiding)', { hasText: 'open on another device' });

    /** A second copy of the app, pinging until stopped. */
    const runCopy = (instance: string) => {
      let running = true;
      const loop = (async () => {
        while (running) {
          await request
            .post(`${BACKEND_URL}/api/games/${gameId}/ping`, {
              headers: { ...coachHeaders(COACH_A), 'X-Breakside-Instance': instance },
            })
            .catch(() => {});
          await new Promise((r) => setTimeout(r, PING_INTERVAL_MULTI_MS));
        }
      })();
      return async () => { running = false; await loop; };
    };

    /** The page's own next ping that reports the duplicate state as `wanted`. */
    const pageSeesDuplicate = (wanted: boolean) =>
      page.waitForResponse(
        async (r) =>
          r.request().method() === 'POST' &&
          r.url().endsWith(`/api/games/${gameId}/ping`) &&
          r.ok() &&
          (await r.json().catch(() => ({}))).duplicateInstance === wanted,
        { timeout: PING_INTERVAL_SOLO_MS * 6 },
      );

    // The other copy arrives: warned, once, and told how two devices can
    // hold different roles (two copies of one account cannot).
    let stop = runCopy('the-phone');
    try {
      await expect(warning).toBeVisible({ timeout: PING_INTERVAL_SOLO_MS * 2 });
      await expect(warning).toContainText(
        'To assign play-by-play and line-calling roles, create a separate coach account at breakside.pro.',
      );
    } finally {
      await stop();
    }
    await warning.locator('.toast-close').click();
    await expect(warning).toHaveCount(0);

    // It drops off (the page is told it is alone again) and comes back, twice.
    for (let visit = 0; visit < 2; visit++) {
      await pageSeesDuplicate(false);
      const seenAgain = pageSeesDuplicate(true);
      stop = runCopy('the-phone');
      try {
        await seenAgain;
        // The response has been handled by the time the next ping answers.
        await pageSeesDuplicate(true);
        // Counted now, not awaited: toHaveCount(0) would wait out a warning
        // that did fire (it dismisses itself after 8s) and then pass.
        expect(await warning.count(), 'the same copy returning must not warn again').toBe(0);
      } finally {
        await stop();
      }
    }

    // A different copy is news.
    await pageSeesDuplicate(false);
    stop = runCopy('a-tablet');
    try {
      await expect(warning).toBeVisible({ timeout: PING_INTERVAL_SOLO_MS * 2 });
    } finally {
      await stop();
    }
  });

  test('a backed-off coach keeps its roles', async ({ page, request }) => {
    /**
     * The failure this guards is silent and severe: ping slower than the
     * server's stale timeout and it frees your roles underneath you, so the
     * coach's own taps start being rejected mid-game.
     */
    const gameId = await soloCoachInSettledGame(page, request, 'Backoff Roles Team');

    // Several backed-off intervals of doing nothing at all.
    await page.waitForTimeout(PING_INTERVAL_SOLO_MS * 4);

    const state = await request.get(`${BACKEND_URL}/api/games/${gameId}/controller`, {
      headers: coachHeaders(COACH_A),
    });
    expect(state.ok()).toBe(true);
    const body = await state.json();

    expect(
      body.state.activeCoach?.userId,
      'the backed-off coach should still hold Active Coach',
    ).toBe(COACH_A);
    expect(
      body.state.lineCoach?.userId,
      'the backed-off coach should still hold Line Coach',
    ).toBe(COACH_A);
  });
});
