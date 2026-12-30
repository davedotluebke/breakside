/**
 * The sync queue: a server that asks it to wait, and a page with no one
 * signed in
 *
 * A queued change that the server answers with 429, 502, 503 or 504 has not
 * failed: the server, or the proxy in front of it, asks the client to wait.
 * The change keeps its place in the queue and its tries, the queue holds off
 * for as long as the answer asks (its Retry-After header, or five seconds
 * doubling to sixty), and nothing that asks for a pass in the meantime sends
 * anything. A 401 is treated the same way: it asks for a sign-in, and says
 * nothing about the change. Every other answer still counts toward the five
 * tries a change has before it is set aside.
 *
 * The queue is sent for whoever is signed in. A page with no session (the
 * app's own sign-in screen) and a share link's guest view send nothing from
 * it, and a session that comes back starts it again: by a sign-in, or by
 * the sign-in library renewing one that had run out. Those tests use the
 * library itself against a stand-in for its service (helpers/authService).
 *
 * The rules are store/syncQueuePolicy.js (tests/unit/syncQueuePolicy.test.mjs);
 * store/sync.js applies them, and this spec watches it do so. See
 * ARCHITECTURE.md § Offline Support.
 *
 * The answers are made up here, on the way back from the test backend: a
 * route answers the sync request in the server's place until the test lets it
 * through. Each is worded as the API words its own: a status, a Retry-After
 * header, and a JSON body whose `detail` is a sentence.
 *
 * The page and the backend are on different ports, as the app and its API
 * are on different hosts. So a made-up answer says which origin may read it,
 * as the server's own answers do; and the page can read its Retry-After
 * header only if the answer also names that header in
 * Access-Control-Expose-Headers. Both cases are here. With the header
 * exposed (READABLE below) the queue waits as long as it says. With the
 * header there but not exposed (CORS alone) the page sees none, and the
 * queue waits five seconds, doubling to sixty: 'a time the page cannot
 * read…' watches the first two waits in real time, and 'a long run of
 * answers…' watches twelve of them on a clock the test moves.
 *
 * An answer that does not let this page read it at all is a third case, and
 * not a new one: the browser reports a failed request, whatever the status,
 * and the queue does with it what it always did with a request that failed
 * (the last test here).
 */
import { test, expect, Page, Route } from '@playwright/test';
import { BACKEND_URL, TEST_PARAMS } from '../helpers/constants';
import {
  setupTeamWithPlayers, startGame, selectAllPlayers, startPoint, weScoreSkip, expectScore,
} from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';
import { keepToThisMachine, sampleUser, stubAuthService } from '../helpers/authService';
import { openAppSignInScreen } from '../helpers/authPages';

const COACH = 'queue-wait-coach';
const QUEUE_KEY = 'breakside_sync_queue';
const SET_ASIDE_KEY = 'syncDeadLetter';
const SET_ASIDE_TOAST = /it's been set aside/;

/** What every answer from another origin needs before the page may read it. */
const CORS = { 'access-control-allow-origin': '*' };
/** The same, with Retry-After among the headers the page may read. */
const READABLE = { ...CORS, 'access-control-expose-headers': 'Retry-After' };

/** A sentence of the kind the API gives with a request to wait. */
const BUSY = 'Too many requests. Try again shortly.';

/** The note the queue keeps on a change it holds, which the pending-sync dialog shows. */
const waitNote = (status: number, seconds: number, said: string) =>
  `Server returned ${status} and asks to wait; next try in ${seconds} s. The server said: ${said}`;
const signInNote = (seconds: number, said: string) =>
  `Server returned 401 and asks for a sign-in; next try in ${seconds} s. The server said: ${said}`;

test.describe.configure({ timeout: 90_000 });

// ── helpers ─────────────────────────────────────────────────────────────

/** The app in test mode, signed in as this spec's own coach. */
async function openApp(page: Page) {
  await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

/**
 * Put values into localStorage before the app loads. store/sync.js reads the
 * queue once, when the module is evaluated, so a change "left from earlier"
 * has to be there first. Once for the tab: a later load of the page finds
 * what the app made of them.
 */
async function seedStorage(page: Page, entries: Record<string, unknown>) {
  await page.addInitScript((seed) => {
    try {
      if (sessionStorage.getItem('seeded-by-the-test')) return;
      for (const [key, value] of Object.entries(seed)) localStorage.setItem(key, JSON.stringify(value));
      sessionStorage.setItem('seeded-by-the-test', 'yes');
    } catch { /* about:blank */ }
  }, entries);
}

/** Everything the page sends that would change something on the server, as "METHOD /path". */
function watchWrites(page: Page): string[] {
  const writes: string[] = [];
  page.on('request', (request) => {
    if (request.url().startsWith(`${BACKEND_URL}/api/`) && !['GET', 'OPTIONS'].includes(request.method())) {
      writes.push(`${request.method()} ${new URL(request.url()).pathname}`);
    }
  });
  return writes;
}

/** Where the sign-in library keeps its session on the device. */
async function sessionKey(page: Page): Promise<string> {
  const config = await (await page.request.get('/auth/config.js')).text();
  return `sb-${/https:\/\/([a-z0-9]+)\.supabase\.co/.exec(config)![1]}-auth-token`;
}

/** A session as the library stores one, good for so many seconds more (or run out that long ago). */
const storedSession = (goodFor: number) => ({
  access_token: 'stub-access-token',
  refresh_token: 'stub-refresh-token',
  token_type: 'bearer',
  expires_in: 3600,
  expires_at: Math.floor(Date.now() / 1000) + goodFor,
  user: sampleUser('sam@example.org'),
});

/** A team made on this device and never synced, as the queue holds it. */
const queuedTeam = (id: string, name: string) => {
  const made = '2026-01-01T00:00:00.000Z';
  return {
    type: 'team', action: 'create', id,
    data: { id, name, playerIds: [], lines: [], createdAt: made, updatedAt: made },
    timestamp: Date.now(), retryCount: 0,
  };
};

/** The Authorization header of each POST /api/teams the page sends. */
function watchTeamsSentAs(page: Page): (string | undefined)[] {
  const sentAs: (string | undefined)[] = [];
  page.on('request', (sent) => {
    if (sent.method() === 'POST' && sent.url() === `${BACKEND_URL}/api/teams`) sentAs.push(sent.headers()['authorization']);
  });
  return sentAs;
}

/**
 * The teams screen asks the queue for a pass at every refresh tick. Keep the
 * ticks from the app, so that whatever sends a change afterwards can only be
 * what the test is about.
 */
const stopRefreshTicks = (page: Page) => page.evaluate(() => {
  document.addEventListener('breakside:power-tick', event => event.stopImmediatePropagation(), true);
});

/** A change to a game, as the queue holds one. */
const queuedGame = (id: string) => ({
  type: 'game', action: 'update', id,
  data: { team: 'Team A', opponent: 'Rival City' },
  timestamp: Date.now(), retryCount: 0,
});

const storedList = (page: Page, key: string): Promise<any[]> =>
  page.evaluate((k) => JSON.parse(localStorage.getItem(k) || '[]'), key);
const getQueue = (page: Page) => storedList(page, QUEUE_KEY);
const getSetAside = (page: Page) => storedList(page, SET_ASIDE_KEY);

/** The queued change for one entity, or undefined. */
async function queued(page: Page, type: string, id: string) {
  return (await getQueue(page)).find(item => item.type === type && item.id === id);
}

/** Wait until every change has reached the server (as in 13-offline-team-list). */
async function waitForEverythingSynced(page: Page) {
  await expect
    .poll(
      () => page.evaluate(() => {
        const queue = JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]');
        const pending = JSON.parse(localStorage.getItem('breakside_local_games') || '{}');
        return queue.length + Object.keys(pending).length;
      }),
      { message: 'the sync queue never drained', timeout: 20_000, intervals: [250] },
    )
    .toBe(0);
}

/**
 * Keep every toast the page shows from here on. A toast goes away by itself,
 * so "none appeared" cannot be read off the page afterwards.
 */
async function recordToasts(page: Page) {
  await page.evaluate(() => {
    const seen: Element[] = [];
    (window as any).__toastsSeen = seen;
    new MutationObserver((records) => {
      for (const record of records) {
        record.addedNodes.forEach((node) => { if (node instanceof Element) seen.push(node); });
      }
    }).observe(document.getElementById('toastContainer')!, { childList: true });
  });
}
const toastsSeen = (page: Page): Promise<string[]> =>
  page.evaluate(() => ((window as any).__toastsSeen as Element[]).map(t => (t.textContent || '').trim()));

/** Ask the queue for a pass the way the browser does when the network returns. */
const networkIsBack = (page: Page) => page.evaluate(() => { window.dispatchEvent(new Event('online')); });

/** Ask the queue for a pass directly, and wait for the call to come back. */
const askForAPass = (page: Page) => page.evaluate(async () => {
  const { processSyncQueue } = await import('/store/sync.js');
  await processSyncQueue();
});

const isOnline = (page: Page): Promise<boolean> => page.evaluate(async () => {
  const { getSyncStatus } = await import('/store/sync.js');
  return getSyncStatus().isOnline;
});

const answer = (route: Route, status: number, headers: Record<string, string>, detail: string) =>
  route.fulfill({ status, headers, contentType: 'application/json', body: JSON.stringify({ detail }) });

async function getGameId(page: Page): Promise<string> {
  return page.evaluate(() => (window as any).currentGame()?.id);
}

// ── a server that asks to wait ──────────────────────────────────────────

test.describe('the sync queue, when the server asks it to wait', () => {
  test('answers of 429, however many, leave a change queued; it syncs when the server takes it', async ({ page, request }) => {
    await openApp(page);
    await setupTeamWithPlayers(page, 'Team A');
    await startGame(page, 'offense', 'Rival City');
    const gameId = await getGameId(page);
    // The team, its players and the game as it started are on the server.
    await waitForEverythingSynced(page);
    await recordToasts(page);

    // From here the server asks every game sync to wait a second.
    let asked = 0;
    let letThrough = false;
    await page.route('**/api/games/*/sync', (route) => {
      if (letThrough) return route.continue();
      asked += 1;
      return answer(route, 429, { ...READABLE, 'retry-after': '1' }, BUSY);
    });

    // A change: a point played and scored.
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await expectScore(page, 1, 0);

    // More such answers in a row than a change has tries.
    await expect.poll(() => asked, { message: 'the queue kept asking', timeout: 30_000 }).toBeGreaterThan(5);

    const waiting = await queued(page, 'game', gameId);
    expect(waiting, 'the change is still in the queue').toBeTruthy();
    expect(waiting.retryCount, 'and has used none of its tries').toBe(0);
    expect(waiting.lastError).toBe(waitNote(429, 1, BUSY));
    expect(typeof waiting.lastAttemptAt).toBe('number');
    expect(await getSetAside(page), 'nothing was set aside').toEqual([]);
    expect((await toastsSeen(page)).filter(text => SET_ASIDE_TOAST.test(text))).toEqual([]);
    expect(await isOnline(page), 'the app does not take the answer for a lost network').toBe(true);

    // The server takes changes again.
    letThrough = true;
    await waitForEverythingSynced(page);
    expect(await getSetAside(page)).toEqual([]);

    const stored = await request.get(`${BACKEND_URL}/api/games/${gameId}`, { headers: coachHeaders(COACH) });
    expect(stored.ok()).toBeTruthy();
    expect((await stored.json()).scores).toMatchObject({ team: 1, opponent: 0 });
  });

  test('while the wait is on nothing is sent, whoever asks for a pass', async ({ page }) => {
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('wait-g1')] });
    const writes = watchWrites(page);
    await page.route('**/api/games/*/sync', route =>
      answer(route, 503, { ...READABLE, 'retry-after': '60' }, 'The server is starting. Try again in a minute.'));

    await openApp(page);
    await networkIsBack(page);
    await expect.poll(async () => (await queued(page, 'game', 'wait-g1'))?.lastError)
      .toBe(waitNote(503, 60, 'The server is starting. Try again in a minute.'));
    expect(writes).toEqual(['POST /api/games/wait-g1/sync']);

    // The wait has a minute to run. Each of these asks for a pass: a direct
    // call, the network coming back, and a new change (to a player).
    await askForAPass(page);
    await networkIsBack(page);
    await page.evaluate(async () => {
      const { syncPlayerToCloud } = await import('/store/sync.js');
      await syncPlayerToCloud({ id: 'Kris-w8t1', name: 'Kris', createdAt: new Date().toISOString() });
    });
    await askForAPass(page);

    expect(await getQueue(page)).toHaveLength(2);
    expect(writes, 'nothing more was sent').toEqual(['POST /api/games/wait-g1/sync']);
    expect((await queued(page, 'game', 'wait-g1')).retryCount).toBe(0);
    expect(await isOnline(page)).toBe(true);

    // A send that tries the server first is not held by the queue's wait, and
    // is asked to wait two seconds itself. The longer wait stands: its change
    // joins the queue, and its note gives the time that is really left.
    await page.route('**/api/games/*/end', route =>
      answer(route, 429, { ...READABLE, 'retry-after': '2' }, BUSY));
    const ended = await page.evaluate(async () => {
      const { endGameOnCloud } = await import('/store/sync.js');
      return endGameOnCloud('wait-g1', '2026-01-01T00:00:00.000Z');
    });
    expect(ended, 'queued').toBeNull();
    expect((await queued(page, 'end', 'wait-g1')).lastError)
      .toMatch(/^Server returned 429 and asks to wait; next try in (5\d|60) s\. The server said: Too many requests\. Try again shortly\.$/);
    await askForAPass(page);
    expect(writes).toEqual(['POST /api/games/wait-g1/sync', 'PATCH /api/games/wait-g1/end']);
    expect(await getQueue(page)).toHaveLength(3);
  });

  test('a time the page cannot read is five seconds, and ten after the next such answer', async ({ page }) => {
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('wait-g2')] });

    // Retry-After is on the answer, but not among the headers a page on
    // another origin may read: the page waits as if there were none.
    const askedAt: number[] = [];
    await page.route('**/api/games/*/sync', (route) => {
      askedAt.push(Date.now());
      return answer(route, 429, { ...CORS, 'retry-after': '1' }, BUSY);
    });

    await openApp(page);

    // The premise, asked of the browser itself. Two answers that both carry
    // Retry-After: the page reads it from the one that exposes it, and
    // nothing from the one that does not.
    await page.route('**/api/retry-after/hidden', route => answer(route, 429, { ...CORS, 'retry-after': '1' }, BUSY));
    await page.route('**/api/retry-after/exposed', route => answer(route, 429, { ...READABLE, 'retry-after': '1' }, BUSY));
    const read = await page.evaluate(async (api) => {
      const header = async (path: string) => (await fetch(`${api}${path}`, { method: 'POST' })).headers.get('Retry-After');
      return { hidden: await header('/api/retry-after/hidden'), exposed: await header('/api/retry-after/exposed') };
    }, BACKEND_URL);
    expect(read).toEqual({ hidden: null, exposed: '1' });

    await networkIsBack(page);
    await expect.poll(async () => (await queued(page, 'game', 'wait-g2'))?.lastError)
      .toBe(waitNote(429, 5, BUSY));

    // Asking early changes nothing.
    await askForAPass(page);
    await networkIsBack(page);

    await expect.poll(() => askedAt.length, { timeout: 20_000 }).toBeGreaterThanOrEqual(2);
    expect(askedAt[1] - askedAt[0], 'the second try came no sooner than the wait').toBeGreaterThanOrEqual(4900);
    await expect.poll(async () => (await queued(page, 'game', 'wait-g2'))?.lastError)
      .toBe(waitNote(429, 10, BUSY));
    expect((await queued(page, 'game', 'wait-g2')).retryCount).toBe(0);
  });

  // A long run of such answers, twice: as the API's answers reach the page
  // today (a Retry-After header the page may not read), and with a readable
  // header that names a whole day, which is waited out two minutes at a time.
  // Either way the change is never set aside, the coach is shown no toast,
  // and the sync bar reads "Online" with the change pending throughout.
  //
  // The minutes pass on Playwright's clock, which stands in for the page's
  // timers and its performance.now() and moves when the test moves it.
  for (const run of [
    {
      name: 'a long run of answers whose time the page cannot read: five seconds doubling to sixty, and nothing else',
      headers: { ...CORS, 'retry-after': '37' },
      waits: [5, 10, 20, 40, 60, 60, 60, 60, 60, 60, 60, 60],
    },
    {
      name: 'a long run of answers that name a day: asked again every two minutes, and nothing else',
      headers: { ...READABLE, 'retry-after': '86400' },
      waits: [120, 120, 120, 120, 120, 120, 120, 120],
    },
  ]) {
    test(run.name, async ({ page }) => {
      await page.clock.install();
      let asked = 0;
      let letThrough = false;
      await page.route('**/api/games/*/sync', (route) => {
        if (letThrough) {
          return route.fulfill({ status: 200, headers: CORS, contentType: 'application/json', body: JSON.stringify({ status: 'ok' }) });
        }
        asked += 1;
        return answer(route, 429, run.headers, BUSY);
      });

      await openApp(page);
      await recordToasts(page);
      // The page loaded with time running. From here it stands still until
      // the test moves it. (Paused a minute on from the page's own time: a
      // moment already past, on a busy machine, could not be paused at.)
      await page.clock.pauseAt(await page.evaluate(() => Date.now()) + 60_000);

      // A change, and the first answer to it.
      await page.evaluate(async (change) => {
        const { addToSyncQueue, processSyncQueue } = await import('/store/sync.js');
        addToSyncQueue(change.type, change.action, change.id, change.data);
        await processSyncQueue();
      }, queuedGame('wait-g4'));
      expect(asked).toBe(1);

      for (let n = 0; n < run.waits.length; n++) {
        const seconds = run.waits[n];
        await expect
          .poll(async () => (await queued(page, 'game', 'wait-g4'))?.lastError, { message: `the note after answer ${n + 1}` })
          .toBe(waitNote(429, seconds, BUSY));

        // A second short of the wait. The app's own timers have run (the
        // team list's refresh asks for a pass each time), and two more
        // callers ask here: nothing has been sent.
        await page.clock.runFor((seconds - 1) * 1000);
        await networkIsBack(page);
        await askForAPass(page);
        expect(asked, `nothing is sent during wait ${n + 1}`).toBe(n + 1);

        // The wait is over: one try, and one more such answer.
        await page.clock.runFor(1100);
        await expect.poll(() => asked, { message: `the try after wait ${n + 1}` }).toBe(n + 2);
      }

      const waiting = await queued(page, 'game', 'wait-g4');
      expect(waiting, 'the change is still in the queue').toBeTruthy();
      expect(waiting.retryCount, 'with none of its tries used').toBe(0);
      expect(waiting.onlineTypeErrorCount, 'and no failed request counted').toBeUndefined();
      expect(await getSetAside(page), 'nothing was set aside').toEqual([]);
      expect(await toastsSeen(page), 'the coach was shown no toast').toEqual([]);
      expect(await isOnline(page)).toBe(true);
      // What the coach has in front of them while the queue waits.
      await expect(page.locator('#syncStatusContainer .sync-status-text')).toHaveText('Online');
      await expect(page.locator('#syncStatusContainer .pending-badge')).toHaveText('1 pending');

      // The server takes changes again: the next try stores this one.
      letThrough = true;
      await page.clock.runFor(121_000);
      await expect.poll(() => getQueue(page)).toEqual([]);
      expect(await getSetAside(page)).toEqual([]);
    });
  }

  test('the pending-sync dialog says why a waiting change waits, and counts no failed attempt', async ({ page }) => {
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('wait-g3')] });
    await page.route('**/api/games/*/sync', route =>
      answer(route, 504, { ...READABLE, 'retry-after': '30' }, 'The server took too long to answer.'));

    await openApp(page);
    await networkIsBack(page);
    await expect.poll(async () => (await queued(page, 'game', 'wait-g3'))?.lastError).toBeTruthy();

    const badge = page.locator('#syncStatusContainer .pending-badge');
    await expect(badge).toHaveText('1 pending');
    await badge.click();

    const item = page.locator('#pendingSyncDialog #pendingSyncList .pending-sync-item');
    await expect(item).toHaveCount(1);
    await expect(item).toContainText('game: Team A vs Rival City');
    await expect(item.locator('.pending-sync-error'))
      .toHaveText(`last error: ${waitNote(504, 30, 'The server took too long to answer.')}`);
    await expect(item.locator('.pending-sync-retry')).toHaveCount(0);
  });
});

// ── the two sends that try the server first ─────────────────────────────

test.describe('ending a game and editing squads from the team card, when the server asks to wait', () => {
  test('a 429 queues the change, which goes when the wait is over; a refusal is still reported', async ({ page }) => {
    const sent: string[] = [];
    const answers: Record<string, number[]> = {
      // By path: the statuses to answer with, in order; 200 once they run out.
      '/api/games/end-g1/end': [429],
      '/api/games/squad-g1/scrimmage': [429],
      '/api/games/end-g2/end': [403],
      '/api/games/squad-g2/scrimmage': [403],
      '/api/games/end-g3/end': [401],
    };
    await page.route(/\/api\/games\/[^/]+\/(end|scrimmage)$/, (route) => {
      const path = new URL(route.request().url()).pathname;
      sent.push(path);
      const status = (answers[path] || []).shift() ?? 200;
      if (status === 429) return answer(route, 429, { ...READABLE, 'retry-after': '2' }, BUSY);
      if (status === 403) return answer(route, 403, CORS, 'Not a coach of this team');
      if (status === 401) return answer(route, 401, CORS, 'Authentication required');
      return route.fulfill({
        status: 200, headers: CORS, contentType: 'application/json',
        body: JSON.stringify({ gameEndTimestamp: '2026-01-01T00:00:00.000Z' }),
      });
    });

    await openApp(page);

    // Asked to wait: neither call throws, both say "queued", and the queue
    // holds both with a note of why.
    const results = await page.evaluate(async () => {
      const { endGameOnCloud, patchScrimmageGame, getSyncQueueItems } = await import('/store/sync.js');
      const ended = await endGameOnCloud('end-g1', '2026-01-01T00:00:00.000Z');
      const squads = await patchScrimmageGame('squad-g1', {
        rosterSnapshot: { players: [] }, team: 'Team A', opponent: 'Team B', scrimmageName: null,
      });
      const queue = getSyncQueueItems().map((item: any) => `${item.type} ${item.id}: ${item.lastError} (${item.retryCount})`);
      return { ended, squads, queue };
    });
    expect(results).toEqual({
      ended: null,
      squads: null,
      queue: [
        `end end-g1: ${waitNote(429, 2, BUSY)} (0)`,
        `squad squad-g1: ${waitNote(429, 2, BUSY)} (0)`,
      ],
    });

    // One request each so far: queueing did not send them again at once.
    expect(sent).toEqual(['/api/games/end-g1/end', '/api/games/squad-g1/scrimmage']);

    // When the wait is over the queue sends both, and the server takes them.
    await expect.poll(() => getQueue(page), { timeout: 15_000 }).toEqual([]);
    expect(sent.slice().sort()).toEqual([
      '/api/games/end-g1/end', '/api/games/end-g1/end',
      '/api/games/squad-g1/scrimmage', '/api/games/squad-g1/scrimmage',
    ]);
    expect(await getSetAside(page)).toEqual([]);

    // A refusal is about the change: thrown for the caller to report, not queued.
    const refused = await page.evaluate(async () => {
      const { endGameOnCloud, patchScrimmageGame } = await import('/store/sync.js');
      const messages: string[] = [];
      try { await endGameOnCloud('end-g2', '2026-01-01T00:00:00.000Z'); } catch (e) { messages.push((e as Error).message); }
      try {
        await patchScrimmageGame('squad-g2', {
          rosterSnapshot: { players: [] }, team: 'Team A', opponent: 'Team B', scrimmageName: null,
        });
      } catch (e) { messages.push((e as Error).message); }
      // So is a request for a sign-in, here: the caller is told.
      try { await endGameOnCloud('end-g3', '2026-01-01T00:00:00.000Z'); } catch (e) { messages.push((e as Error).message); }
      return messages;
    });
    expect(refused).toHaveLength(3);
    expect(refused[0]).toMatch(/^Server returned 403/);
    expect(refused[1]).toMatch(/^Server returned 403/);
    expect(refused[2]).toMatch(/^Server returned 401/);
    expect(await getQueue(page)).toEqual([]);
  });
});

// ── a server that asks for a sign-in ────────────────────────────────────

test.describe('the sync queue, when the server asks for a sign-in', () => {
  test('answers of 401, however many, leave a change queued; it goes when the server takes it', async ({ page }) => {
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('signin-g1')] });

    // The answers name a second to wait, to keep this short. Without the
    // header the waits are the five seconds doubling to sixty, as above.
    let asked = 0;
    let letThrough = false;
    await page.route('**/api/games/*/sync', (route) => {
      if (letThrough) {
        return route.fulfill({ status: 200, headers: CORS, contentType: 'application/json', body: JSON.stringify({ status: 'ok' }) });
      }
      asked += 1;
      return answer(route, 401, { ...READABLE, 'retry-after': '1' }, 'Authentication required');
    });

    await openApp(page);
    await recordToasts(page);
    await networkIsBack(page);
    await expect.poll(() => asked, { message: 'the queue kept asking', timeout: 30_000 }).toBeGreaterThan(5);

    const waiting = await queued(page, 'game', 'signin-g1');
    expect(waiting, 'the change is still in the queue').toBeTruthy();
    expect(waiting.retryCount, 'and has used none of its tries').toBe(0);
    expect(waiting.lastError).toBe(signInNote(1, 'Authentication required'));
    expect(await getSetAside(page), 'nothing was set aside').toEqual([]);
    expect((await toastsSeen(page)).filter(text => SET_ASIDE_TOAST.test(text))).toEqual([]);
    expect(await isOnline(page)).toBe(true);

    letThrough = true;
    await expect.poll(() => getQueue(page), { timeout: 15_000 }).toEqual([]);
    expect(await getSetAside(page)).toEqual([]);

    // A stored change ends the run of such answers. The next one, naming no
    // time the page can read, is the first of a new run: five seconds, where
    // the seventh in a row would have been sixty.
    await page.route('**/api/players', route => answer(route, 429, CORS, BUSY));
    await page.evaluate(async () => {
      const { syncPlayerToCloud } = await import('/store/sync.js');
      await syncPlayerToCloud({ id: 'Kris-w8t2', name: 'Kris', createdAt: new Date().toISOString() });
    });
    await expect.poll(async () => (await queued(page, 'player', 'Kris-w8t2'))?.lastError)
      .toBe(waitNote(429, 5, BUSY));
  });
});

// ── a page with no one signed in ────────────────────────────────────────

test.describe('the sync queue, with no one signed in', () => {
  // Twice: with passes asked for while no one is signed in (none sends
  // anything), and with nothing asking at all before the sign-in. In the
  // second the queue has only its own watch on the sign-in module to go by.
  for (const askedBefore of [true, false]) {
    const name = askedBefore
      ? 'the sign-in screen sends nothing from the queue; signing in sends it'
      : 'signing in sends the queue even when nothing had asked for a pass before';
    test(name, async ({ page, request }) => {
      await keepToThisMachine(page);
      await stubAuthService(page, { accept: ['a-password'] });

      // A team made on this device earlier and never synced.
      const team = queuedTeam(askedBefore ? 'Team-C-q42c' : 'Team-D-q42d', askedBefore ? 'Team C' : 'Team D');
      await seedStorage(page, { [QUEUE_KEY]: [team] });
      const writes = watchWrites(page);
      const sentAs = watchTeamsSentAs(page);

      await openAppSignInScreen(page);
      await stopRefreshTicks(page);

      if (askedBefore) {
        // No one is signed in: asking for a pass sends nothing.
        await networkIsBack(page);
        await askForAPass(page);
      }
      expect(writes).toEqual([]);
      const held = await queued(page, 'team', team.id);
      expect(held, 'the change is still in the queue').toBeTruthy();
      expect(held.retryCount, 'untried').toBe(0);
      expect(held.lastError).toBeUndefined();
      expect(await getSetAside(page)).toEqual([]);

      // Someone signs in, and the queue goes by itself.
      await page.fill('#loginEmail', 'sam@example.org');
      await page.fill('#loginPassword', 'a-password');
      await page.click('#loginForm button[type="submit"]');

      await expect.poll(() => getQueue(page), { message: 'the queue went', timeout: 15_000 }).toEqual([]);
      expect(sentAs, 'once, as the person who signed in').toEqual(['Bearer stub-access-token']);
      expect(await getSetAside(page)).toEqual([]);

      // With sign-in switched off the test backend files every request without
      // a test header under its default user.
      const stored = await request.get(`${BACKEND_URL}/api/teams/${team.id}`, { headers: coachHeaders('test-user') });
      expect(stored.ok()).toBeTruthy();
      expect((await stored.json()).name).toBe(team.data.name);
    });
  }

  test('a session that ran out while the device was off line is renewed later, and the queue goes by itself', async ({ page }) => {
    // The sign-in library takes its time over a session it cannot renew: it
    // tries for half a minute, then leaves the matter alone for a minute, and
    // looks again every half minute. Those minutes pass on the test's clock.
    await page.clock.install();
    await keepToThisMachine(page);
    await stubAuthService(page);
    // The sign-in service cannot be reached until the test says so. Then it
    // renews the session it is asked to renew.
    let reachable = false;
    await page.route(/\/auth\/v1\/token\?.*grant_type=refresh_token/, (route) => {
      if (!reachable) return route.abort('internetdisconnected');
      return route.fulfill({
        status: 200, headers: CORS, contentType: 'application/json',
        body: JSON.stringify({ ...storedSession(3600), access_token: 'renewed-access-token', refresh_token: 'renewed-refresh-token' }),
      });
    });

    // The device holds a session that ran out an hour ago, and a team made
    // since.
    const team = queuedTeam('Team-E-q42e', 'Team E');
    await seedStorage(page, { [QUEUE_KEY]: [team], [await sessionKey(page)]: storedSession(-3600) });
    const writes = watchWrites(page);
    const sentAs = watchTeamsSentAs(page);

    // The app is opened. The session cannot be renewed, and the landing page
    // could not be had either, so the app stays on its own sign-in screen.
    await page.route('http://localhost:8000/**', route => route.abort());
    await page.goto(`/?api=${encodeURIComponent(BACKEND_URL)}#from-app`);
    await expect.poll(async () => {
      await page.clock.runFor(13_000);
      return page.locator('#authScreen').isVisible();
    }, { message: 'the sign-in screen came up', timeout: 30_000, intervals: [250] }).toBe(true);
    await stopRefreshTicks(page);

    // No one is signed in as far as the app can tell, and nothing is sent.
    expect(await page.evaluate(() => (window as any).breakside.auth.isAuthenticated())).toBe(false);
    await networkIsBack(page);
    await askForAPass(page);
    expect(writes).toEqual([]);
    expect((await queued(page, 'team', team.id)).retryCount).toBe(0);

    // The service can be reached again. The library renews the session at
    // its next look, and the queue goes by itself, as the renewed session.
    reachable = true;
    await expect.poll(async () => {
      await page.clock.runFor(31_000);
      return getQueue(page);
    }, { message: 'the queue went', timeout: 30_000, intervals: [500] }).toEqual([]);
    expect(sentAs, 'once, with the renewed session').toEqual(['Bearer renewed-access-token']);
    expect(await getSetAside(page)).toEqual([]);
  });

  test("a share link's guest view sends nothing from the queue, even in a browser a coach is signed in on", async ({ page }) => {
    // A coach's browser: their session, and a change that has not synced yet.
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('guest-g1')], [await sessionKey(page)]: storedSession(3600) });
    await keepToThisMachine(page);
    await stubAuthService(page);
    const writes = watchWrites(page);
    await page.route(`${BACKEND_URL}/api/share/**`, route => route.fulfill({
      status: 200, headers: CORS, contentType: 'application/json',
      body: JSON.stringify({ event: { name: 'Autumn Cup', phases: [], status: 'open' }, games: [], version: 'v1' }),
    }));

    // The link is opened in that browser.
    await page.goto(`/?share=abc123&api=${encodeURIComponent(BACKEND_URL)}`);
    await expect(page.locator('#shareEventScreen')).toBeVisible({ timeout: 10_000 });

    await networkIsBack(page);
    await askForAPass(page);
    expect(writes).toEqual([]);

    // The guest view does not sign anyone in, so there is no session on it.
    // That is one reason it sends nothing; being a guest view is another, and
    // holds by itself: with a session put on the page, still nothing goes.
    await page.evaluate(() => (window as any).breakside.auth.enableTestMode('queue-wait-coach'));
    expect(await page.evaluate(() => (window as any).breakside.auth.isAuthenticated())).toBe(true);
    await networkIsBack(page);
    await askForAPass(page);
    expect(writes).toEqual([]);

    const held = await queued(page, 'game', 'guest-g1');
    expect(held, 'the change is still in the queue').toBeTruthy();
    expect(held.retryCount, 'untried').toBe(0);
    expect(held.lastError).toBeUndefined();
    expect(await getSetAside(page)).toEqual([]);
  });
});

// ── every other answer ──────────────────────────────────────────────────

test.describe('the sync queue, when the server refuses a change', () => {
  test('five answers of 400, 403, 404, 409, 413, 422 or 500 set a change aside, as before', async ({ page }) => {
    const statuses = [400, 403, 404, 409, 413, 422, 500];
    await seedStorage(page, { [QUEUE_KEY]: statuses.map(status => queuedGame(`refused-${status}`)) });

    // Each game is refused with the status in its id.
    const asked: Record<string, number> = {};
    await page.route('**/api/games/*/sync', (route) => {
      const id = new URL(route.request().url()).pathname.split('/')[3];
      asked[id] = (asked[id] || 0) + 1;
      return answer(route, Number(id.replace('refused-', '')), CORS, `Refused (${id})`);
    });

    await openApp(page);
    await recordToasts(page);
    await networkIsBack(page);

    // Five tries each, five seconds apart: the queue's own timer does the asking.
    await expect.poll(async () => (await getSetAside(page)).length, {
      message: 'every refused change was set aside', timeout: 60_000, intervals: [500],
    }).toBe(statuses.length);

    expect(await getQueue(page), 'and has left the queue').toEqual([]);
    const setAside = await getSetAside(page);
    for (const status of statuses) {
      const id = `refused-${status}`;
      const entry = setAside.find(item => item.id === id);
      expect(entry, `${id} is in the set-aside list`).toBeTruthy();
      expect(entry.retryCount, `${id} had five tries`).toBe(5);
      expect(entry.lastError).toBe(`Server returned ${status}: {"detail":"Refused (${id})"}`);
      expect(asked[id], `${id} was sent five times`).toBe(5);
    }
    // One toast for each.
    expect((await toastsSeen(page)).filter(text => SET_ASIDE_TOAST.test(text))).toHaveLength(statuses.length);

    // Nothing is left to send.
    await askForAPass(page);
    await networkIsBack(page);
    expect(Object.values(asked)).toEqual(statuses.map(() => 5));
  });
});

// ── an answer the page never sees ───────────────────────────────────────

test.describe('the sync queue, when the browser keeps the answer from the page', () => {
  test('a 429 the page may not read is a failed request, as before: the tenth sets the change aside', async ({ page }) => {
    // An answer from another origin that does not say this page may read it
    // never reaches the page's code, whatever its status: the browser reports
    // a failed request. An answer made by a proxy in front of the API, with
    // no CORS headers of its own, is like that. (Playwright gives a made-up
    // answer that has no access-control-allow-origin one that fits, so this
    // answer names another origin instead.)
    const NOT_FOR_THIS_PAGE = { 'access-control-allow-origin': 'https://elsewhere.example', 'retry-after': '1' };
    await seedStorage(page, { [QUEUE_KEY]: [queuedGame('unread-g1')] });
    let sent = 0;
    await page.route('**/api/games/unread-g1/sync', (route) => {
      sent += 1;
      return answer(route, 429, NOT_FOR_THIS_PAGE, BUSY);
    });

    await openApp(page);
    await recordToasts(page);

    // The change, in the queue or in the set-aside list, and the failed
    // requests counted on it.
    const change = async () => (await queued(page, 'game', 'unread-g1'))
      ?? (await getSetAside(page)).find(item => item.id === 'unread-g1');
    const failedRequests = async () => (await change()).onlineTypeErrorCount ?? 0;

    // The queue takes the device to be off line. It asks for no wait and
    // uses none of the change's five tries.
    await networkIsBack(page);
    await expect.poll(failedRequests, { message: 'the request failed' }).toBeGreaterThanOrEqual(1);
    const afterOne = await change();
    expect(afterOne.lastError).toContain('classified offline');
    expect(afterOne.lastError).not.toContain('asks to wait');
    expect(afterOne.retryCount).toBe(0);

    // The change is sent again each time the device is found to be online:
    // by the browser's `online` event, as here, and in the app by any other
    // request that completes. Each failure is counted on the change.
    for (let n = 2; n <= 10; n++) {
      await networkIsBack(page);
      await expect.poll(failedRequests, { message: `${n} failed requests` }).toBeGreaterThanOrEqual(n);
    }

    // The tenth sets it aside, with the one toast. It was sent ten times.
    await expect.poll(() => getQueue(page), { message: 'the change left the queue' }).toEqual([]);
    const setAside = await getSetAside(page);
    expect(setAside).toHaveLength(1);
    expect(setAside[0]).toMatchObject({ type: 'game', id: 'unread-g1', retryCount: 0, onlineTypeErrorCount: 10 });
    expect(setAside[0].lastError).toContain('classified offline');
    await expect.poll(async () => (await toastsSeen(page)).filter(text => SET_ASIDE_TOAST.test(text)).length).toBe(1);

    // Nothing is left to send.
    await networkIsBack(page);
    await askForAPass(page);
    expect(sent, 'sent ten times, and no more').toBe(10);
  });
});
