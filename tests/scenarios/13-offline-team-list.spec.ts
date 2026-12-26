/**
 * The team list has to survive losing the network (audit §2).
 *
 * `populateCloudTeamsAndGames()` fetching /api/auth/teams was the only path to
 * a rendered list, and the service worker deliberately never caches /api/*, so
 * a coach who recorded a tournament with no signal saw "Error loading teams.
 * Check connection and try again." — their work was on the device the whole
 * time, just unreachable through the UI.
 *
 * Real offline, not a mocked failure: the point is the path a coach on a field
 * actually takes.
 */
import { test, expect, Page, APIRequestContext } from '@playwright/test';
import fs from 'fs';
import path from 'path';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import { coachHeaders } from '../helpers/controllerApi';
import {
  setupTeamWithPlayers, startGame, selectAllPlayers, startPoint, weScoreSkip, endGame,
  expectScore, expectFinalScore, completePullDialog,
} from '../helpers/app';

const COACH = 'offline-list-coach';
const TEAM = 'Offline List Team';

test.describe.configure({ timeout: 90_000 });

/** Leave the game screen and re-render the teams screen from scratch. */
async function showTeamsScreen(page: Page) {
  await page.evaluate(() => {
    const w = window as any;
    w.exitGameScreen?.();
    w.showSelectTeamScreen?.();
  });
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
}

/**
 * Wait until every change has reached the server. That empties the pending
 * cache (store/sync.js localGames) too, which is the case that matters below:
 * the device's only copy of the game is then the one in its saved teams.
 */
async function waitForEverythingSynced(page: Page) {
  await expect
    .poll(
      () => page.evaluate(() => {
        const queue = JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]');
        const pending = JSON.parse(localStorage.getItem('breakside_local_games') || '{}');
        return queue.length + Object.keys(pending).length;
      }),
      { message: 'the sync queue never drained', timeout: 15_000, intervals: [250] },
    )
    .toBe(0);
}

/** This team's card on the teams screen, with its games list open. */
async function openTeamCard(page: Page, teamName: string) {
  const section = page.locator('.team-section', {
    has: page.locator('.team-header-name', { hasText: teamName }),
  });
  await expect(section).toBeVisible({ timeout: 15_000 });
  const games = section.locator('.team-games-container');
  if (!(await games.isVisible())) await section.locator('.team-header-name').click();
  await expect(games).toBeVisible();
  return section;
}

test.describe('offline team list', () => {
  test('a coach offline sees their teams and games, not an error', async ({ page, context }) => {
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, TEAM);
    await startGame(page, 'offense');

    // Cut the network the way a field does — after everything is local.
    await context.setOffline(true);
    try {
      await showTeamsScreen(page);

      const list = page.locator('#cloudTeamsList');
      await expect(list).toContainText(TEAM, { timeout: 15_000 });
      await expect(
        list,
        'the offline list must not report the failure it just recovered from',
      ).not.toContainText('Error loading teams');

      // Say it is local, rather than passing stale data off as synced.
      await expect(list).toContainText('Offline');

      // The game recorded above is the thing the coach is afraid of losing.
      await expect(
        list.locator('.game-item, [class*="game"]').first(),
        'the locally recorded game should be listed',
      ).toBeVisible({ timeout: 10_000 });
    } finally {
      await context.setOffline(false);
    }
  });

  test('coming back online replaces the local list with the synced one', async ({
    page,
    context,
  }) => {
    // The fallback must not latch: once the server answers, its list (which
    // includes other coaches' games) is authoritative again.
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, `${TEAM} Two`);
    await startGame(page, 'offense');

    await context.setOffline(true);
    await showTeamsScreen(page);
    await expect(page.locator('#cloudTeamsList')).toContainText('Offline', { timeout: 15_000 });

    await context.setOffline(false);
    await showTeamsScreen(page);

    const list = page.locator('#cloudTeamsList');
    await expect(list).toContainText(`${TEAM} Two`, { timeout: 15_000 });
    await expect(
      list,
      'the offline notice should be gone once the server answered',
    ).not.toContainText('showing games saved on this device');
  });

  /*
   * Listing a game offline was not enough: tapping it went to the server
   * first, so every game the offline list showed answered "Failed to resume
   * game: Cannot load game: Offline" (field report, 2026-12-03). The two
   * tests below are that report: a game recorded online, fully synced, then
   * opened from the list with no network.
   */
  test('a synced game in progress can be rejoined offline', async ({ page, context }) => {
    const team = `${TEAM} Rejoin`;
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, team);
    await startGame(page, 'offense');
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await expectScore(page, 1, 0);
    await waitForEverythingSynced(page);

    const alerts: string[] = [];
    page.on('dialog', d => { alerts.push(d.message()); d.dismiss(); });

    await context.setOffline(true);
    try {
      await showTeamsScreen(page);
      await expect(page.locator('#cloudTeamsList')).toContainText('Offline', { timeout: 15_000 });
      const card = await openTeamCard(page, team);
      await card.locator('.game-item button', { hasText: 'Join' }).click();

      await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 8_000 });
      await expectScore(page, 1, 0);
      expect(alerts, 'opening a game saved on this device must not raise an alert').toEqual([]);

      // And keep recording, as a coach on a field would. After a score the
      // next point starts on defense, so it opens with the pull.
      await selectAllPlayers(page);
      await startPoint(page);
      await completePullDialog(page, 'Alice', 'Good Pull');
      await weScoreSkip(page);
      await expectScore(page, 2, 0);
    } finally {
      await context.setOffline(false);
    }

    // Back online, the point recorded offline reaches the server: the list
    // below is the server's (no offline notice), and it has the new score.
    await waitForEverythingSynced(page);
    await showTeamsScreen(page);
    const list = page.locator('#cloudTeamsList');
    await expect(list).not.toContainText('showing games saved on this device', { timeout: 15_000 });
    const card = await openTeamCard(page, team);
    await expect(card.locator('.game-item').first()).toContainText('2-0');
  });

  test('a synced finished game can be reviewed offline', async ({ page, context }) => {
    const team = `${TEAM} Review`;
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, team);
    await startGame(page, 'offense');
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await endGame(page);
    await expectFinalScore(page, 1, 0);
    await waitForEverythingSynced(page);

    const alerts: string[] = [];
    page.on('dialog', d => { alerts.push(d.message()); d.dismiss(); });

    await context.setOffline(true);
    try {
      await showTeamsScreen(page);
      await expect(page.locator('#cloudTeamsList')).toContainText('Offline', { timeout: 15_000 });
      const card = await openTeamCard(page, team);
      await card.locator('.game-item button', { hasText: 'Review' }).click();

      await expect(page.locator('#gameSummaryScreen')).toBeVisible({ timeout: 8_000 });
      await expectFinalScore(page, 1, 0);
      expect(alerts, 'reviewing a game saved on this device must not raise an alert').toEqual([]);
    } finally {
      await context.setOffline(false);
    }
  });
});

/**
 * Two devices recorded into the same game without seeing each other: this one
 * offline (the field case), another online. On reconnect the server keeps the
 * copy with the most recent recorded play, backs the other up to the game's
 * conflicts/ folder and says so (breakside_server/storage/game_conflict.py,
 * store/sync.js afterGameSync). Before 2026-12 the last sync silently won.
 *
 * The other device is played by direct API syncs: it takes the server's copy
 * and appends a point recorded at a chosen time, sending the play token it
 * grew from as a device would.
 */
test.describe('diverged copies of a game', () => {
  const DATA_DIR = path.resolve(__dirname, '..', 'test-data-dir');

  async function startSyncedGame(page: Page, team: string, opponent?: string) {
    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await setupTeamWithPlayers(page, team);
    await startGame(page, 'offense', opponent);
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await expectScore(page, 1, 0);
    await waitForEverythingSynced(page);
    // The first ping that finds the game on the server gives this coach the
    // roles; until then the page is nobody's recorder. A real device has been
    // in its game far longer than that before another one acts.
    await expect
      .poll(() => page.evaluate(() => (window as any).getControllerState?.()?.isActiveCoach === true), {
        message: 'the page never became the Active Coach', timeout: 15_000, intervals: [250],
      })
      .toBe(true);
    return page.evaluate(() => (window as any).currentGame().id as string);
  }

  /** The other device: the server's copy plus one point we score, recorded at `atMs`. */
  async function otherDeviceScores(request: APIRequestContext, gameId: string, atMs: number) {
    const got = await request.get(`${BACKEND_URL}/api/games/${gameId}`, { headers: coachHeaders(COACH) });
    expect(got.ok()).toBeTruthy();
    const base = got.headers()['x-game-play'];
    expect(base, 'GET carries the play token').toBeTruthy();
    const doc = await got.json();
    const point = JSON.parse(JSON.stringify(doc.points[0]));
    point.startTimestamp = new Date(atMs - 30_000).toISOString();
    point.endTimestamp = new Date(atMs).toISOString();
    point.possessions.forEach((p: any) => p.events.forEach((e: any) => { e.at = atMs; }));
    doc.points.push(point);
    doc.scores = { ...doc.scores, team: (doc.scores.team || 0) + 1 };
    const res = await request.post(`${BACKEND_URL}/api/games/${gameId}/sync`, {
      headers: { ...coachHeaders(COACH), 'X-Base-Play': base }, data: doc,
    });
    expect(res.ok()).toBeTruthy();
    expect((await res.json()).kept, 'the other device continued from the current state').toBeUndefined();
  }

  async function serverGame(request: APIRequestContext, gameId: string) {
    const r = await request.get(`${BACKEND_URL}/api/games/${gameId}`, { headers: coachHeaders(COACH) });
    return r.json();
  }

  function conflictFiles(gameId: string) {
    const dir = path.join(DATA_DIR, 'games', gameId, 'conflicts');
    return fs.existsSync(dir) ? fs.readdirSync(dir) : [];
  }

  async function lastConflict(page: Page) {
    return page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_conflicts') || '[]')[0] || null);
  }

  test('the offline copy recorded last is kept; the other is backed up and reported', async ({
    page, context, request,
  }) => {
    // An opponent name is whatever a coach typed. The report names the game,
    // and must show the name as typed, not read it as markup.
    const opponent = 'Bad <b>Guys</b> & Co';
    const gameId = await startSyncedGame(page, `${TEAM} Diverge Kept`, opponent);

    await context.setOffline(true);
    try {
      // Elsewhere, a point is recorded (a minute ago)...
      await otherDeviceScores(request, gameId, Date.now() - 60_000);
      // ...while this phone, offline, records one of its own now.
      await selectAllPlayers(page);
      await startPoint(page);
      await completePullDialog(page, 'Alice', 'Good Pull');
      await weScoreSkip(page);
      await expectScore(page, 2, 0);
    } finally {
      await context.setOffline(false);
    }

    await waitForEverythingSynced(page);
    const report = page.locator('#toastContainer .toast', { hasText: 'also recorded on another device' });
    await expect(report).toBeVisible({ timeout: 10_000 });
    await expect(report).toContainText(`vs ${opponent} was also recorded`);
    expect(await report.locator('.toast-message b').count(), 'a name is text, never an element').toBe(0);
    const record = await lastConflict(page);
    expect(record).toMatchObject({ gameId, kept: 'incoming' });
    expect(record.backup).toMatch(/-server\.json$/);

    // The phone's play is the server's now; the other device's point is in the backup.
    const stored = await serverGame(request, gameId);
    expect(stored.points).toHaveLength(2);
    expect(stored.scores.team).toBe(2);
    expect(conflictFiles(gameId)).toEqual([record.backup]);
    const backup = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'games', gameId, 'conflicts', record.backup), 'utf8'));
    expect(backup.points).toHaveLength(2);
    expect(new Date(backup.points[1].endTimestamp).getTime()).toBeLessThan(new Date(stored.points[1].endTimestamp).getTime());
    await expectScore(page, 2, 0);
  });

  test('a copy recorded more recently elsewhere wins; this phone takes it over', async ({
    page, context, request,
  }) => {
    const gameId = await startSyncedGame(page, `${TEAM} Diverge Lost`);

    await context.setOffline(true);
    try {
      // This phone, offline, records a point now (a theyScore would do as
      // well; any play of its own)...
      await selectAllPlayers(page);
      await startPoint(page);
      await completePullDialog(page, 'Alice', 'Good Pull');
      await weScoreSkip(page);
      await expectScore(page, 2, 0);
      // ...and the other device records twice, the last a minute from now.
      await otherDeviceScores(request, gameId, Date.now() + 30_000);
      await otherDeviceScores(request, gameId, Date.now() + 60_000);
    } finally {
      await context.setOffline(false);
    }

    await waitForEverythingSynced(page);
    await expect(page.locator('#toastContainer')).toContainText('recorded more recently on another device', { timeout: 10_000 });
    const record = await lastConflict(page);
    expect(record).toMatchObject({ gameId, kept: 'server' });
    expect(record.backup).toMatch(/-incoming\.json$/);

    // The server kept the other device's three points; the phone shows them.
    const stored = await serverGame(request, gameId);
    expect(stored.points).toHaveLength(3);
    expect(stored.scores.team).toBe(3);
    await expectScore(page, 3, 0);
    const backup = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'games', gameId, 'conflicts', record.backup), 'utf8'));
    expect(backup.points).toHaveLength(2);

    // And the phone carries on from the server's copy: its next point is a
    // plain continuation, no second conflict.
    await selectAllPlayers(page);
    await startPoint(page);
    await completePullDialog(page, 'Alice', 'Good Pull');
    await weScoreSkip(page);
    await expectScore(page, 4, 0);
    await waitForEverythingSynced(page);
    expect((await serverGame(request, gameId)).points).toHaveLength(4);
    expect(conflictFiles(gameId)).toHaveLength(1);
  });

  /**
   * Both copies online. Two copies of one account both hold the Active Coach
   * role (it is keyed by user), and the Active Coach pushes play and never
   * pulled it: each copy showed the other's play only when it next recorded
   * something itself, by which time the two had diverged and one side's play
   * was set aside. Now a copy with nothing unsynced takes the other's play as
   * it lands, says so, and builds on it.
   */
  // Not one that is fading out: a newer toast replaces the one before it.
  const updatedToast = (page: Page) =>
    page.locator('#toastContainer .toast:not(.toast-hiding)', { hasText: 'updated on another device' });

  /** The other device records one more event in the last point: no score, no new point. */
  async function otherDeviceAddsEvent(request: APIRequestContext, gameId: string) {
    const got = await request.get(`${BACKEND_URL}/api/games/${gameId}`, { headers: coachHeaders(COACH) });
    const base = got.headers()['x-game-play'];
    const doc = await got.json();
    const events = doc.points.at(-1).possessions.at(-1).events;
    events.push({ ...JSON.parse(JSON.stringify(events.at(-1))), at: Date.now() });
    const res = await request.post(`${BACKEND_URL}/api/games/${gameId}/sync`, {
      headers: { ...coachHeaders(COACH), 'X-Base-Play': base }, data: doc,
    });
    expect(res.ok()).toBeTruthy();
  }

  const eventsHeld = (page: Page) => page.evaluate(() =>
    (window as any).currentGame().points.reduce((n: number, pt: any) =>
      n + pt.possessions.reduce((m: number, ps: any) => m + ps.events.length, 0), 0));

  test('play recorded on another device shows here at once, on any tab, and is built on', async ({
    page, request,
  }) => {
    const gameId = await startSyncedGame(page, `${TEAM} Follow`);

    // On the Line tab (where a game sits between points), having recorded
    // nothing since: the other device scores.
    await expect(page.locator('#headerSegControl button[data-tab="line"]')).toHaveClass(/\bactive\b/);
    await otherDeviceScores(request, gameId, Date.now());
    await expect(updatedToast(page)).toContainText('The score is now 2\u20130.', { timeout: 10_000 });
    await expectScore(page, 2, 0);

    // On the Log tab too.
    await page.click('#headerSegControl button[data-tab="log"]');
    await otherDeviceScores(request, gameId, Date.now());
    await expect(updatedToast(page)).toContainText('The score is now 3\u20130.', { timeout: 10_000 });
    await expectScore(page, 3, 0);
    // One toast, not a stack of them.
    await expect(updatedToast(page)).toHaveCount(1);

    // Nothing was set aside: this is not a conflict.
    expect(await lastConflict(page)).toBeNull();
    expect(conflictFiles(gameId)).toEqual([]);

    // What this device records next builds on the other device's play.
    await selectAllPlayers(page);
    await startPoint(page);
    await completePullDialog(page, 'Alice', 'Good Pull');
    await weScoreSkip(page);
    await expectScore(page, 4, 0);
    await waitForEverythingSynced(page);
    const stored = await serverGame(request, gameId);
    expect(stored.points).toHaveLength(4);
    expect(stored.scores.team).toBe(4);
    expect(await lastConflict(page)).toBeNull();
    expect(conflictFiles(gameId)).toEqual([]);
  });

  test('the first play from another device is announced; what follows in the same run is not', async ({
    page, request,
  }) => {
    const gameId = await startSyncedGame(page, `${TEAM} Follow Quietly`);
    const before = await eventsHeld(page);

    // An event, not a score: announced because it is the first play taken
    // since this device recorded.
    await otherDeviceAddsEvent(request, gameId);
    await expect(updatedToast(page)).toContainText('now shows the latest play', { timeout: 10_000 });
    await expect.poll(() => eventsHeld(page)).toBe(before + 1);
    await updatedToast(page).locator('.toast-close').click();
    await expect(updatedToast(page)).toHaveCount(0);

    // The other device keeps recording: this one follows, quietly.
    await otherDeviceAddsEvent(request, gameId);
    await expect.poll(() => eventsHeld(page), { timeout: 10_000 }).toBe(before + 2);
    // Counted now, not awaited: a toast that did fire would be waited out.
    expect(await updatedToast(page).count()).toBe(0);

    // A score is always announced.
    await otherDeviceScores(request, gameId, Date.now());
    await expect(updatedToast(page)).toContainText('The score is now 2\u20130.', { timeout: 10_000 });
  });

  test('a device holding play the server lacks does not take the other copy; the sync decides', async ({
    page, request,
  }) => {
    const gameId = await startSyncedGame(page, `${TEAM} Follow Held`);

    // This device's syncs hang (a dead-zone uplink): it records a point the
    // server does not have yet.
    const held: Array<() => Promise<void>> = [];
    await page.route('**/api/games/*/sync', (route) => { held.push(() => route.continue()); });
    await selectAllPlayers(page);
    await startPoint(page);
    await completePullDialog(page, 'Alice', 'Good Pull');
    await weScoreSkip(page);
    await expectScore(page, 2, 0);

    // The other device recorded a minute earlier. This device sees the
    // server move, and must not replace its own unsynced point with it.
    await otherDeviceScores(request, gameId, Date.now() - 60_000);
    await page.waitForTimeout(4_000);   // several pings and refresh ticks
    expect(await updatedToast(page).count()).toBe(0);   // 6s toast: one that fired is still up
    await expectScore(page, 2, 0);
    expect(await page.evaluate(() => (window as any).currentGame().points.length)).toBe(2);

    // The uplink returns: the sync is judged, this device's newer play is
    // kept and the other copy is backed up and reported.
    await page.unroute('**/api/games/*/sync');
    for (const release of held) await release().catch(() => {});
    await waitForEverythingSynced(page);
    await expect(page.locator('#toastContainer')).toContainText('also recorded on another device', { timeout: 10_000 });
    expect(await lastConflict(page)).toMatchObject({ gameId, kept: 'incoming' });
    expect((await serverGame(request, gameId)).scores.team).toBe(2);
    await expectScore(page, 2, 0);
  });

  /** Override visibilityState and fire the event the way a real device does
   *  (as tests/scenarios/04-sleep-wake-recovery.spec.ts). */
  async function setVisibility(page: Page, state: 'visible' | 'hidden') {
    await page.evaluate((s) => {
      const w = window as any;
      if (!w.__visibilityOverridden) {
        Object.defineProperty(document, 'visibilityState', {
          configurable: true,
          get: () => w.__fakeVisibility ?? 'visible',
        });
        w.__visibilityOverridden = true;
      }
      w.__fakeVisibility = s;
      document.dispatchEvent(new Event('visibilitychange'));
    }, state);
  }

  test('waking the phone shows what another device recorded meanwhile, and says so', async ({
    page, request,
  }) => {
    const gameId = await startSyncedGame(page, `${TEAM} Follow Wake`);

    await setVisibility(page, 'hidden');
    await otherDeviceScores(request, gameId, Date.now());
    await page.waitForTimeout(1_500);
    await expectScore(page, 1, 0);   // asleep: nothing is pulled

    await setVisibility(page, 'visible');
    await expect(updatedToast(page)).toContainText('The score is now 2\u20130.', { timeout: 10_000 });
    await expectScore(page, 2, 0);
    expect(await lastConflict(page)).toBeNull();
  });

  test('waking the phone never replaces play it has not synced yet', async ({ page, request }) => {
    /**
     * A phone woken with its own play still on its way up used to pull the
     * server's older copy over it. The queued snapshot then synced, but the
     * screen went on from the old copy, and the next save wrote that back
     * over the play on the server.
     */
    const gameId = await startSyncedGame(page, `${TEAM} Wake Keeps`);

    const held: Array<() => Promise<void>> = [];
    await page.route('**/api/games/*/sync', (route) => { held.push(() => route.continue()); });
    await selectAllPlayers(page);
    await startPoint(page);
    await completePullDialog(page, 'Alice', 'Good Pull');
    await weScoreSkip(page);
    await expectScore(page, 2, 0);

    // Pocketed and taken out again while that sync is still in flight.
    await setVisibility(page, 'hidden');
    await page.waitForTimeout(500);
    const pulled = page.waitForResponse((r) =>
      r.request().method() === 'GET' && r.url().endsWith(`/api/games/${gameId}`) && r.ok());
    await setVisibility(page, 'visible');
    await pulled;                       // the wake pull came back with the server's 1-0 copy
    await page.waitForTimeout(500);
    expect(await page.evaluate(() => (window as any).currentGame().points.length)).toBe(2);
    await expectScore(page, 2, 0);

    // The sync lands; the next point builds on both.
    await page.unroute('**/api/games/*/sync');
    for (const release of held) await release().catch(() => {});
    await waitForEverythingSynced(page);
    expect((await serverGame(request, gameId)).points).toHaveLength(2);
    await selectAllPlayers(page);
    await startPoint(page);
    await completePullDialog(page, 'Alice', 'Good Pull');
    await weScoreSkip(page);
    await expectScore(page, 3, 0);
    await waitForEverythingSynced(page);
    expect((await serverGame(request, gameId)).points).toHaveLength(3);
    expect(conflictFiles(gameId)).toEqual([]);
  });
});

test.describe('the sign-in screen', () => {
  test('offers no account-free path while it would dead-end', async ({ page }) => {
    /**
     * "Continue without an account" is hidden until audit §1 ships. Tapping it
     * calls showSelectTeamScreen(), which is hard-gated on a session and
     * answers "Please sign in" — so the app promised local-only use and then
     * refused it, two taps apart.
     *
     * Checked as *rendered*, not as markup: the block is hidden by the
     * `hidden` attribute, which only works while nothing gives .auth-skip a
     * `display` of its own. A CSS change is exactly how this would come back.
     */
    await page.goto(`/?${TEST_PARAMS}&testUserId=auth-screen-coach`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });

    // The real route to this screen is signing out.
    await page.evaluate(async () => {
      const w = window as any;
      try { await w.breakside?.auth?.signOut?.(); } catch { /* fake session */ }
      w.breakside?.loginScreen?.showAuthScreen?.();
    });
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });

    await expect(
      page.locator('#continueWithoutAccountBtn'),
      'the button must not be visible while it dead-ends at "Please sign in"',
    ).toBeHidden();
    await expect(
      page.locator('.auth-skip-note'),
      '"Data will only be stored locally on this device" is not true yet',
    ).toBeHidden();

    // Kept, not deleted — unhiding should be the last step of §1, not a rebuild.
    expect(
      await page.locator('#continueWithoutAccountBtn').count(),
      'the markup should still be there for §1 to switch on',
    ).toBe(1);
  });
});
