/**
 * Multi-coach role management
 *
 * Tests the controller state system with two coaches:
 *   - Coach A drives the UI (creates team, starts game)
 *   - Coach B interacts via API (claims roles, triggers handoffs)
 *
 * Uses X-Test-User-Id header to distinguish coaches on the backend.
 */
import { test, expect, Page, APIRequestContext } from '@playwright/test';
import { BACKEND_URL, TEST_PARAMS, PING_INTERVAL_MULTI_MS, PING_INTERVAL_SOLO_MS } from '../helpers/constants';
import {
  setupTeamWithPlayers, startGame, selectAllPlayers, startPoint, weScoreSkip, expectScore,
} from '../helpers/app';
import { waitForGameOnServer, waitForMultiCoachSeen } from '../helpers/controllerApi';

// ─── API helpers for Coach B ────────────────────────────────────────────────

function coachHeaders(userId: string) {
  return {
    'Content-Type': 'application/json',
    'X-Test-User-Id': userId,
  };
}

async function pingAsCoach(request: APIRequestContext, gameId: string, userId: string) {
  return request.post(`${BACKEND_URL}/api/games/${gameId}/ping`, {
    headers: coachHeaders(userId),
  });
}

async function claimRole(
  request: APIRequestContext, gameId: string, userId: string,
  role: 'active' | 'line',
) {
  const endpoint = role === 'active' ? 'claim-active' : 'claim-line';
  return request.post(`${BACKEND_URL}/api/games/${gameId}/${endpoint}`, {
    headers: coachHeaders(userId),
  });
}

async function getControllerState(request: APIRequestContext, gameId: string, userId: string) {
  const resp = await request.get(`${BACKEND_URL}/api/games/${gameId}/controller`, {
    headers: coachHeaders(userId),
  });
  return resp.json();
}

async function respondHandoff(
  request: APIRequestContext, gameId: string, userId: string,
  accept: boolean,
) {
  return request.post(`${BACKEND_URL}/api/games/${gameId}/handoff-response`, {
    headers: coachHeaders(userId),
    data: { accept },
  });
}

// ─── Helpers ────────────────────────────────────────────────────────────────

/** Extract the current game ID from the page's JS context. */
async function getGameId(page: Page): Promise<string> {
  return page.evaluate(() => {
    const game = (window as any).currentGame?.() || (window as any).currentGame;
    return typeof game === 'function' ? game()?.id : game?.id;
  });
}

// ─── Tests ──────────────────────────────────────────────────────────────────

test.describe('multi-coach roles', () => {
  const COACH_A = 'coach-a';
  const COACH_B = 'coach-b';

  test('first coach auto-assigned both roles via ping', async ({ page, request }) => {
    // Coach A creates team and starts game
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Multi-Coach Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    expect(gameId).toBeTruthy();

    // Game creation is offline-first: the server 404s controller calls until
    // the app's queued first sync lands (can lag the UI by ~5s).
    await waitForGameOnServer(request, gameId, COACH_A);

    // Coach A pings — should auto-assign both roles
    const pingResp = await pingAsCoach(request, gameId, COACH_A);
    expect(pingResp.ok()).toBeTruthy();

    // Verify Coach A holds both roles
    const state = await getControllerState(request, gameId, COACH_A);
    expect(state.myRole).toBe('activeCoach');
    expect(state.state.activeCoach.userId).toBe(COACH_A);
    expect(state.state.lineCoach.userId).toBe(COACH_A);
  });

  test('second coach can claim vacant role after first releases', async ({ page, request }) => {
    // Coach A creates game
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Handoff Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);

    // Coach A pings → gets both roles
    const pingResp = await pingAsCoach(request, gameId, COACH_A);
    expect(pingResp.ok()).toBeTruthy();

    // Coach A releases Line Coach role
    const releaseResp = await request.post(`${BACKEND_URL}/api/games/${gameId}/release`, {
      headers: coachHeaders(COACH_A),
      data: { role: 'lineCoach' },
    });
    expect(releaseResp.ok()).toBeTruthy();

    // Coach B claims Line Coach (now vacant)
    const claimResp = await claimRole(request, gameId, COACH_B, 'line');
    expect(claimResp.ok()).toBeTruthy();
    const claimData = await claimResp.json();
    expect(claimData.status).toBe('claimed');

    // Verify split roles
    const state = await getControllerState(request, gameId, COACH_A);
    expect(state.state.activeCoach.userId).toBe(COACH_A);
    expect(state.state.lineCoach.userId).toBe(COACH_B);
  });

  test('handoff request created when claiming occupied role', async ({ page, request }) => {
    // Coach A creates game and holds both roles
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Handoff Request Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);
    const pingResp = await pingAsCoach(request, gameId, COACH_A);
    expect(pingResp.ok()).toBeTruthy();

    // Coach B tries to claim Active Coach (held by Coach A)
    const claimResp = await claimRole(request, gameId, COACH_B, 'active');
    expect(claimResp.ok()).toBeTruthy();
    const claimData = await claimResp.json();
    expect(claimData.status).toBe('handoff_requested');

    // Verify pending handoff exists
    const state = await getControllerState(request, gameId, COACH_A);
    expect(state.hasPendingHandoffForMe).toBe(true);
    expect(state.state.pendingHandoff).toBeTruthy();
    expect(state.state.pendingHandoff.requesterId).toBe(COACH_B);
    expect(state.state.pendingHandoff.role).toBe('activeCoach');
  });

  test('handoff accept transfers role', async ({ page, request }) => {
    // Coach A creates game and holds both roles
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Accept Handoff Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);
    const pingResp = await pingAsCoach(request, gameId, COACH_A);
    expect(pingResp.ok()).toBeTruthy();

    // Coach B requests Active Coach — must land as a handoff request
    // (fail fast here rather than at the downstream state assertions)
    const claimResp = await claimRole(request, gameId, COACH_B, 'active');
    expect(claimResp.ok()).toBeTruthy();
    expect((await claimResp.json()).status).toBe('handoff_requested');

    // Coach A accepts the handoff
    const acceptResp = await respondHandoff(request, gameId, COACH_A, true);
    expect(acceptResp.ok()).toBeTruthy();

    // Verify role transferred
    const state = await getControllerState(request, gameId, COACH_B);
    expect(state.state.activeCoach.userId).toBe(COACH_B);
    expect(state.state.lineCoach.userId).toBe(COACH_A);
    expect(state.myRole).toBe('activeCoach');
  });

  test('holder page prompts on handoff; re-prompts after deny; silent takeover toasts', async ({ page, request }) => {
    // Pins the three G11.1 handoff-toast fixes (branch fix-handoff-toast):
    //  1. the holder's page shows the accept/deny prompt at all;
    //  2. a second request after a deny prompts again (the old boolean
    //     `handoffResolved` latch could suppress it entirely);
    //  3. losing a role WITHOUT having asked (external takeover — what a
    //     stale-expiry grab looks like to the holder's client) shows a
    //     "took over" toast instead of silently greying out.
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Handoff Prompt Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);
    expect((await pingAsCoach(request, gameId, COACH_A)).ok()).toBeTruthy();

    // Coach B arrives. A real second coach's app pings on entry, and that ping
    // is what tells A's client to come off the solo backoff — without it A
    // stays at the slow cadence and every timing below is really measuring
    // discovery latency (pinned separately in 11-solo-ping-backoff.spec.ts).
    expect((await pingAsCoach(request, gameId, COACH_B)).ok()).toBeTruthy();
    await waitForMultiCoachSeen(page);

    // ── 1. Holder prompt appears ──
    const claim1 = await claimRole(request, gameId, COACH_B, 'active');
    expect((await claim1.json()).status).toBe('handoff_requested');
    const toast = page.locator('#handoffToast');
    await expect(toast).toBeVisible({ timeout: 6_000 }); // holder pings every 2s
    await expect(toast).toContainText('wants to take over');

    // Deny via the UI; server keeps the role with A and clears the handoff.
    await toast.locator('.deny-btn').click();
    await expect(toast).toBeHidden({ timeout: 3_000 });
    const afterDeny = await getControllerState(request, gameId, COACH_A);
    expect(afterDeny.state.activeCoach.userId).toBe(COACH_A);
    expect(afterDeny.state.pendingHandoff).toBeNull();

    // ── 2. A second request must prompt again (latch-deadlock regression) ──
    const claim2 = await claimRole(request, gameId, COACH_B, 'active');
    expect((await claim2.json()).status).toBe('handoff_requested');
    await expect(toast).toBeVisible({ timeout: 6_000 });
    // Accept this one via the UI: role transfers, and the DELIBERATE loss
    // must NOT fire the "took over" toast (suppression check below).
    await toast.locator('.accept-btn').click();
    await expect(toast).toBeHidden({ timeout: 3_000 });
    const afterAccept = await getControllerState(request, gameId, COACH_B);
    expect(afterAccept.state.activeCoach.userId).toBe(COACH_B);
    await page.waitForTimeout(2_500); // window in which a wrong loss toast would appear
    await expect(page.locator('.toast', { hasText: 'took over' })).toHaveCount(0);

    // ── 3. External takeover of A's remaining role (line) toasts the loss ──
    // Release-as-A + claim-as-B via API: A's client never initiated anything,
    // which is exactly how a stale-expiry takeover presents to it.
    const rel = await request.post(`${BACKEND_URL}/api/games/${gameId}/release`, {
      headers: coachHeaders(COACH_A),
      data: { role: 'lineCoach' },
    });
    expect(rel.ok()).toBeTruthy();
    expect((await claimRole(request, gameId, COACH_B, 'line')).ok()).toBeTruthy();
    await expect(page.locator('.toast', { hasText: 'took over Next Line' }))
      .toBeVisible({ timeout: 8_000 });
  });

  test('handoff deny keeps role with original holder', async ({ page, request }) => {
    // Coach A creates game and holds both roles
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Deny Handoff Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);
    const pingResp = await pingAsCoach(request, gameId, COACH_A);
    expect(pingResp.ok()).toBeTruthy();

    // Coach B requests Active Coach — must land as a handoff request
    // (fail fast here rather than at the downstream state assertions)
    const claimResp = await claimRole(request, gameId, COACH_B, 'active');
    expect(claimResp.ok()).toBeTruthy();
    expect((await claimResp.json()).status).toBe('handoff_requested');

    // Coach A denies the handoff
    const denyResp = await respondHandoff(request, gameId, COACH_A, false);
    expect(denyResp.ok()).toBeTruthy();

    // Verify Coach A still holds both roles
    const state = await getControllerState(request, gameId, COACH_A);
    expect(state.state.activeCoach.userId).toBe(COACH_A);
    expect(state.state.lineCoach.userId).toBe(COACH_A);
    expect(state.state.pendingHandoff).toBeNull();
  });
});

// ─── One account on two devices ──────────────────────────────────────────────

/**
 * Roles are held by the account (keyed by user id), so two copies of one
 * account are one coach to the server: what one claims or releases, both do.
 * These cover what that means for the copy the coach is looking at.
 *
 * The other copy is simulated over the API with the same test user and a
 * different X-Breakside-Instance, which is what a second copy of the app sends.
 */
test.describe('one account on two devices', () => {
  test.describe.configure({ timeout: 120_000 });

  const COACH = 'twice-coach';
  const OTHER_COACH = 'twice-other-coach';
  // The warning waits this long after entering the game (gameScreenSync.js
  // NO_ROLES_WARNING_DELAY_MS) and is then raised on the next ping.
  const WARNING_SETTLE_MS = 3000 + PING_INTERVAL_SOLO_MS * 2;

  const noRolesWarning = (page: Page) =>
    page.locator('#toastContainer .toast', { hasText: 'No coach has claimed a role' });
  const openTwiceToast = (page: Page) =>
    page.locator('#toastContainer .toast:not(.toast-hiding)', { hasText: 'open on another device' });

  /** Team ids hash from the name: keep runs and repeats apart. */
  const uniqueTeam = (name: string) => {
    const info = test.info();
    return `${name} ${info.workerIndex}-${info.repeatEachIndex}`;
  };

  /** The coach in a game on the server, holding both roles. */
  async function coachInGame(page: Page, request: APIRequestContext, team: string) {
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, team);
    await startGame(page, 'offense');
    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH);
    await expect
      .poll(() => page.evaluate(() => (window as any).getControllerState?.()?.isActiveCoach === true), {
        message: 'the page never got its roles', timeout: 15_000, intervals: [250],
      })
      .toBe(true);
    return gameId;
  }

  /** Another copy of the app on this account, pinging until stopped. */
  function runCopy(request: APIRequestContext, gameId: string, user: string, instance: string) {
    let running = true;
    const loop = (async () => {
      while (running) {
        await request
          .post(`${BACKEND_URL}/api/games/${gameId}/ping`, {
            headers: { ...coachHeaders(user), 'X-Breakside-Instance': instance },
          })
          .catch(() => {});
        await new Promise((r) => setTimeout(r, PING_INTERVAL_MULTI_MS));
      }
    })();
    return async () => { running = false; await loop; };
  }

  /** The page's next ping whose answer satisfies `wanted`. */
  const pagePing = (page: Page, gameId: string, wanted: (body: any) => boolean) =>
    page.waitForResponse(
      async (r) =>
        r.request().method() === 'POST' &&
        r.url().endsWith(`/api/games/${gameId}/ping`) &&
        r.ok() &&
        wanted(await r.json().catch(() => ({}))),
      { timeout: 15_000 },
    );
  const rolesVacant = (b: any) => !b.controllerState?.activeCoach && !b.controllerState?.lineCoach;

  async function leaveGameFromMenu(page: Page) {
    page.on('dialog', (d) => d.accept());   // "Leave this game?" (skipped for test teams)
    await page.click('#gameMenuBtn');
    await page.click('#menuLeaveGame');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  }

  const release = (request: APIRequestContext, gameId: string, role: 'activeCoach' | 'lineCoach') =>
    request.post(`${BACKEND_URL}/api/games/${gameId}/release`, {
      headers: coachHeaders(COACH), data: { role },
    });

  async function recordAPoint(page: Page) {
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await expectScore(page, 1, 0);
  }

  test('a coach alone who leaves and comes straight back is not told to claim a role', async ({
    page, request,
  }) => {
    /**
     * Leaving releases the roles, and the server holds off re-assigning them
     * to that coach for a minute. Back in the game inside that minute, both
     * roles read unclaimed. Alone, that blocks nothing and there are no role
     * buttons on screen, so "Tap a role to claim it" has nothing to tap.
     */
    const team = uniqueTeam('Twice Rejoin Team');
    const gameId = await coachInGame(page, request, team);
    await leaveGameFromMenu(page);

    const section = page.locator('.team-section', {
      has: page.locator('.team-header-name', { hasText: team }),
    });
    await expect(section).toBeVisible({ timeout: 15_000 });
    const games = section.locator('.team-games-container');
    if (!(await games.isVisible())) await section.locator('.team-header-name').click();
    const vacantSeen = pagePing(page, gameId, rolesVacant);
    await section.locator('.game-item button', { hasText: 'Join' }).click();
    await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 8_000 });
    await vacantSeen;

    await page.waitForTimeout(WARNING_SETTLE_MS);
    // The warning never times out, so one that was raised is still up.
    expect(await noRolesWarning(page).count()).toBe(0);
    await recordAPoint(page);
  });

  test('roles released by the other copy: no "claim a role" warning here, and this copy still records', async ({
    page, request,
  }) => {
    /**
     * What a coach saw with one account on two phones: the other phone left
     * the game (or an older build of it did), which released the account's
     * roles on both, and both then showed the warning. Nothing is blocked:
     * with one account in the game there is no one to arbitrate between.
     */
    const gameId = await coachInGame(page, request, uniqueTeam('Twice Released Team'));
    const stop = runCopy(request, gameId, COACH, 'the-phone');
    try {
      await pagePing(page, gameId, (b) => b.duplicateInstance === true);
      const vacantSeen = pagePing(page, gameId, rolesVacant);
      expect((await release(request, gameId, 'activeCoach')).ok()).toBeTruthy();
      expect((await release(request, gameId, 'lineCoach')).ok()).toBeTruthy();
      await vacantSeen;

      await page.waitForTimeout(WARNING_SETTLE_MS);
      expect(await noRolesWarning(page).count()).toBe(0);
      await recordAPoint(page);
    } finally {
      await stop();
    }
  });

  test('one copy leaving the game leaves the roles with the copy still in it', async ({
    page, request,
  }) => {
    const gameId = await coachInGame(page, request, uniqueTeam('Twice Leaving Team'));
    const stop = runCopy(request, gameId, COACH, 'the-phone');
    try {
      await pagePing(page, gameId, (b) => b.duplicateInstance === true);
      // Handled by the time the next one answers.
      await pagePing(page, gameId, (b) => b.duplicateInstance === true);
      await leaveGameFromMenu(page);

      await page.waitForTimeout(PING_INTERVAL_MULTI_MS * 3);   // a release would have landed
      const state = await getControllerState(request, gameId, COACH);
      expect(state.state.activeCoach?.userId, 'the copy still in the game keeps Play-by-Play').toBe(COACH);
      expect(state.state.lineCoach?.userId, 'the copy still in the game keeps Next Line').toBe(COACH);
      expect(await page.locator('#toastContainer .toast', { hasText: 'Released' }).count()).toBe(0);
    } finally {
      await stop();
    }
  });

  test('a coach alone who leaves still gives the roles up at once', async ({ page, request }) => {
    const gameId = await coachInGame(page, request, uniqueTeam('Twice Solo Leave Team'));
    await leaveGameFromMenu(page);
    // Well inside the stale timeout, which would vacate them anyway.
    await expect
      .poll(async () => {
        const s = await getControllerState(request, gameId, COACH);
        return !s.state.activeCoach && !s.state.lineCoach;
      }, { timeout: 2_000, intervals: [100] })
      .toBe(true);
  });

  test('a role tap from one of two copies explains itself and gives nothing up', async ({
    page, request,
  }) => {
    /**
     * The role is the account's: it cannot go to this device and not that
     * one. Tapping "You" used to release it for both, with nobody else in
     * the game to take it.
     */
    const gameId = await coachInGame(page, request, uniqueTeam('Twice Role Tap Team'));
    const stop = runCopy(request, gameId, COACH, 'the-phone');
    try {
      const toast = openTwiceToast(page);
      await expect(toast).toBeVisible({ timeout: PING_INTERVAL_SOLO_MS * 3 });
      await expect(toast).toContainText('create a separate coach account at breakside.pro');
      await toast.locator('.toast-close').click();
      await expect(toast).toHaveCount(0);

      // Alone on the account, the role buttons are hidden: turn them on.
      await page.click('#gameMenuBtn');
      await page.click('#menuToggleRoleButtons');
      await expect(page.locator('#gameActiveCoachBtn')).toBeVisible();
      await expect(page.locator('#gameActiveCoachHolder')).toHaveText('You');

      await page.click('#gameActiveCoachBtn');
      await expect(toast).toBeVisible();
      await expect(toast).toContainText('create a separate coach account at breakside.pro');

      await page.waitForTimeout(PING_INTERVAL_MULTI_MS * 4);
      const state = await getControllerState(request, gameId, COACH);
      expect(state.state.activeCoach?.userId, 'the tap must not release the role').toBe(COACH);
      await expect(page.locator('#gameActiveCoachHolder')).toHaveText('You');
    } finally {
      await stop();
    }
  });

  test('with a second coach in the game, unclaimed roles are still warned about', async ({
    page, request,
  }) => {
    /** The warning's real job: roles are enforced, the buttons are on screen. */
    const gameId = await coachInGame(page, request, uniqueTeam('Twice Second Coach Team'));
    const stop = runCopy(request, gameId, OTHER_COACH, 'another-coach');
    try {
      await waitForMultiCoachSeen(page);
      await expect(page.locator('#gameActiveCoachBtn')).toBeVisible();
    } finally {
      await stop();   // gone again, so nothing re-assigns the roles to them
    }
    expect((await release(request, gameId, 'activeCoach')).ok()).toBeTruthy();
    expect((await release(request, gameId, 'lineCoach')).ok()).toBeTruthy();
    await expect(noRolesWarning(page)).toBeVisible({ timeout: 10_000 });
  });
});
