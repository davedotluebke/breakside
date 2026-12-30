/**
 * Shared helpers for specs that drive the controller API directly
 * (multi-coach roles, sleep/wake recovery).
 *
 * These exist to close the timing races that made such specs flaky:
 *
 * 1. Game creation is offline-first. startNewGame() enqueues the game's first
 *    POST /api/games/{id}/sync and shows the game screen immediately; if a
 *    sync-queue pass is already in flight when the item is enqueued, the item
 *    misses that pass's snapshot and waits for the queue's 5s retry timer. So
 *    the server can lag the UI by ~0–5+ seconds, and every controller endpoint
 *    404s (game_exists guard) until the first sync lands. Specs must wait for
 *    server-side existence (waitForGameOnServer) before pinging/claiming.
 *
 * 2. Role staleness is judged by server-side timestamps at request-processing
 *    time. A fixed client-side sleep of STALE_TIMEOUT+buffer can still lose
 *    the race when the single-worker backend processes a queued ping late
 *    (its lastPing lands later than the client believes). Polling the
 *    controller endpoint until the role is actually reported vacant
 *    (waitForRolesVacant) is deterministic: GET /controller applies the
 *    stale-claim cleanup server-side on every read.
 *
 * 3. Ping cadence is server-directed and depends on how many coaches are
 *    connected (POLLING_OPTIMIZATION.md F4). A solo coach backs off, so it can
 *    be a full slow interval behind learning that anyone else arrived. A spec
 *    that drives "coach B" purely through the API never makes B *connected* at
 *    all, so the page under test stays backed off and every assertion about
 *    reacting quickly races that gap. Ping as B like a real second app would,
 *    then waitForMultiCoachSeen before asserting multi-coach timing. Let the
 *    page get its own roles before B arrives (waitForPageRoles), or B may be
 *    forgotten again before the page has asked who is there.
 *
 * 4. A role that changes hands by a release and a claim is held by nobody in
 *    between, and a page that pings just then reports something else.
 *    takeRoleFrom moves it in one step.
 */
import { expect, APIRequestContext, Page } from '@playwright/test';
import { BACKEND_URL } from './constants';

export function coachHeaders(userId: string) {
  return {
    'Content-Type': 'application/json',
    'X-Test-User-Id': userId,
  };
}

/**
 * Poll until the backend knows this game exists (first sync landed).
 * Uses the controller GET endpoint: it 404s until game_exists() is true and
 * is access-allowed for any test coach. Call this after reading the game id
 * from the page and BEFORE any direct ping/claim/release API call.
 */
export async function waitForGameOnServer(
  request: APIRequestContext,
  gameId: string,
  userId: string,
  timeoutMs = 15_000,
) {
  expect(gameId, 'game id should be readable from the page').toBeTruthy();
  await expect
    .poll(
      async () => {
        const resp = await request.get(`${BACKEND_URL}/api/games/${gameId}/controller`, {
          headers: coachHeaders(userId),
        });
        return resp.status();
      },
      {
        message: `game ${gameId} never appeared on the backend — first offline-first sync still queued?`,
        timeout: timeoutMs,
        intervals: [250],
      },
    )
    .toBe(200);
}

/**
 * Poll until the given role holders are reported vacant by the server
 * (stale-claim cleanup has dropped them). Replaces fixed sleeps of
 * STALE_TIMEOUT+buffer, which raced server-side timestamping under load.
 *
 * `roles`: which of activeCoach/lineCoach must be vacant (default both).
 */
export async function waitForRolesVacant(
  request: APIRequestContext,
  gameId: string,
  userId: string,
  roles: Array<'activeCoach' | 'lineCoach'> = ['activeCoach', 'lineCoach'],
  timeoutMs = 15_000,
) {
  await expect
    .poll(
      async () => {
        const resp = await request.get(`${BACKEND_URL}/api/games/${gameId}/controller`, {
          headers: coachHeaders(userId),
        });
        if (!resp.ok()) return `http ${resp.status()}`;
        const data = await resp.json();
        const held = roles.filter((r) => data.state?.[r] != null);
        return held.length === 0 ? 'vacant' : `held: ${held.join('+')}`;
      },
      {
        message: `roles [${roles.join(', ')}] never went vacant on the server`,
        timeout: timeoutMs,
        intervals: [250],
      },
    )
    .toBe('vacant');
}

/**
 * Wait until the page's own coach holds both roles, which the page learns from
 * the answer to its first ping.
 *
 * Wait for this before another coach arrives. The page sends that ping 5 s
 * after the game opens, and the backend under test forgets a coach after
 * STALE_TIMEOUT_S, which is 5 s too. A coach B who has pinged just once by
 * then is about to be forgotten, or already is, when the page asks who is
 * there, and waitForMultiCoachSeen waits for somebody who is gone. Once it has
 * its roles the page pings at least every two seconds, and one ping from B is
 * enough.
 */
export async function waitForPageRoles(page: Page, timeout = 15_000) {
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          const state = (window as any).getControllerState?.();
          return state?.isActiveCoach === true && state?.isLineCoach === true;
        }),
      {
        message: 'the page never got its roles',
        timeout,
        intervals: [250],
      },
    )
    .toBe(true);
}

/**
 * Answer the question on the page whether another coach may have the role, and
 * wait until the server has the answer. The page takes the question away first
 * and sends the answer then. Until it arrives the hand-off is still pending,
 * and the server refuses the next request (409).
 */
export async function answerHandoff(page: Page, answer: 'accept' | 'deny') {
  const question = page.locator('#handoffToast');
  const arrived = page.waitForResponse(r => r.url().endsWith('/handoff-response'));
  await question.locator(`.${answer}-btn`).click();
  await expect(question).toBeHidden({ timeout: 3_000 });
  expect((await arrived).ok(), 'the server should take the answer').toBeTruthy();
}

/**
 * Move a role from the page's coach to another one, in one step and without
 * the page having asked or agreed: the other coach asks for the role, and the
 * holder's yes is given over the API.
 *
 * Not by a release and a claim. In between nobody holds the role; a page that
 * pings just then says "You no longer hold …", has nothing left to lose when
 * the claim lands, and never says who took over.
 */
export async function takeRoleFrom(
  request: APIRequestContext,
  gameId: string,
  holder: string,
  taker: string,
  role: 'active' | 'line',
) {
  const asked = await request.post(`${BACKEND_URL}/api/games/${gameId}/claim-${role}`, {
    headers: coachHeaders(taker),
  });
  expect((await asked.json()).status, `${holder} should hold the role`).toBe('handoff_requested');
  const agreed = await request.post(`${BACKEND_URL}/api/games/${gameId}/handoff-response`, {
    headers: coachHeaders(holder),
    data: { accept: true },
  });
  expect(agreed.ok(), 'the role should change hands').toBeTruthy();
}

/**
 * Wait until the page's client has actually *observed* a second connected coach.
 *
 * Synchronization point for any assertion about how fast a multi-coach client
 * reacts. A backed-off solo coach learns about an arrival on its next ping, so
 * without this the spec is really measuring discovery latency and will fail
 * whenever it lands early in the interval.
 *
 * This deliberately does NOT hide the discovery cost — that bound is pinned on
 * purpose in scenarios/11-solo-ping-backoff.spec.ts. It just keeps specs about
 * *other* behavior from re-measuring it by accident.
 */
export async function waitForMultiCoachSeen(page: Page, timeout = 20_000) {
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          const w = window as any;
          return w.getControllerState?.()?.connectedCoaches?.length ?? 0;
        }),
      {
        message: 'the page never observed a second connected coach',
        timeout,
        intervals: [250],
      },
    )
    .toBeGreaterThan(1);
}
