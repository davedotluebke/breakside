/**
 * A device that changes hands
 *
 * The app keeps a copy of a coach's teams, rosters and games in the browser,
 * so that it works with no network, and that copy outlives a session. A
 * tablet is also passed from one coach to the next. auth/deviceData.js has
 * the rules that keep the two apart, and tests/unit/deviceData.test.mjs holds
 * each of them over a stand-in for storage. This spec is the pages in a
 * browser:
 *
 *   - An account that opens the app on a device holding another account's
 *     copy is shown none of it and sends none of it. When that copy holds
 *     changes that never reached the server, it is asked first, and may sign
 *     out again and leave them.
 *   - The same account keeps its copy, unsent changes included.
 *   - Only a person answers that question: a page in the background waits
 *     until it is looked at.
 *   - A page that is running for one account does not carry on under
 *     another's session, nor once the device is no longer that account's:
 *     it starts again.
 *   - Signing out clears the device wherever the button is: in the app, on
 *     the landing page, on an invite page. Saved narration clips and the
 *     switch that keeps them go too. It ends the session on the device with
 *     or without a network, and no session but that one.
 *
 * The sign-in service and the API are stand-ins; nothing here leaves the
 * machine.
 */
import { test, expect, Page, Route } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import {
  SECOND_ACCOUNT, callsTo, keepToThisMachine, sampleUser, sessionFor, stubAuthService,
} from '../helpers/authService';
import { openLandingPage, sessionStorageKey, signInInThisTab, typeInto } from '../helpers/authPages';
import { goToApp } from '../helpers/app';

const API = `api=${encodeURIComponent(BACKEND_URL)}`;
const CORS = { 'access-control-allow-origin': '*' };

const SAM = 'sam@example.org';
const TARA = SECOND_ACCOUNT;
const idOf = (email: string) => sampleUser(email).id;
const tokenOf = (email: string) => sessionFor(email).access_token;

const OWNER_KEY = 'breakside_local_data_owner';
const QUEUE_KEY = 'breakside_sync_queue';
const SETTINGS_KEY = 'breakside_advanced_settings';
const KEPT_COPY_KEY = 'breakside_signout_backup';
const CLIPS_DATABASE = 'breakside-narration-clips';

/**
 * One coach's copy, as the app stores it. The names are ones that no page
 * has in its own text (the app's help text names an Alice and a Bob).
 */
const TEAMS = JSON.stringify([{
  id: 'Team-A-1a2b',
  name: 'Team A',
  teamRoster: [
    { id: 'Omar-7f3a', name: 'Omar', number: 7 },
    { id: 'Zoe-3c4d', name: 'Zoe', number: 12 },
  ],
  games: [],
  lines: [],
}]);
/** Anything of that copy, wherever it turns up. */
const THEIRS = /Omar|Zoe|Nora|Team-A|Team A/;
/** A change of theirs that never reached the server. */
const QUEUE = JSON.stringify([{
  type: 'player',
  action: 'create',
  id: 'Nora-5e6f',
  data: { id: 'Nora-5e6f', name: 'Nora', number: 21 },
  timestamp: 1,
  retryCount: 0,
}]);
/** What else on a device is one person's, and the device's own settings beside it. */
const PERSONAL = {
  breakside_team_icons: JSON.stringify({ 'Team-A-1a2b': 'https://example.org/a.png' }),
  breakside_feedback_draft: 'The score went backwards',
  [SETTINGS_KEY]: JSON.stringify({ 'narration.recordClips': true, 'display.showPlayerNumbers': false }),
};

interface Device {
  /** The account the copy is stamped for; 'nobody'; or null for no stamp. */
  owner?: string | null;
  /** The account whose session the sign-in library holds, if any. */
  session?: string | null;
  unsent?: boolean;
  personal?: boolean;
}

/**
 * Put a coach's copy on the device, once, before any page of the app runs.
 * Not an init script: that would put it back at every load, and these tests
 * are about what a load removes.
 */
async function aUsedDevice(page: Page, { owner = idOf(SAM), session = null, unsent = false, personal = false }: Device = {}) {
  const entries: Record<string, string> = { teamsData: TEAMS };
  if (owner) entries[OWNER_KEY] = owner;
  if (unsent) entries[QUEUE_KEY] = QUEUE;
  if (personal) Object.assign(entries, PERSONAL);
  if (session) entries[await sessionStorageKey(page)] = JSON.stringify(sessionFor(session));
  await page.goto('/privacy.html');
  await page.evaluate((seed) => {
    for (const [key, value] of Object.entries(seed)) localStorage.setItem(key, value);
  }, entries);
}

/**
 * A saved narration clip, made by the app's own store, and the mark the
 * recorder leaves with the first one. An old one is past the thirty days the
 * app keeps clips for, so the app starts on deleting it as soon as it loads.
 */
async function aSavedClip(page: Page, { old = false } = {}) {
  await page.evaluate(async (createdAt) => {
    const store = await import('/narration/clipStore.js' as string);
    await store.putClip({ id: 'clip-1', createdAt, transcript: 'Omar to Zoe', bytes: 0 });
    localStorage.setItem('breakside_narration_clips_used', '1');
  }, old ? '2026-01-01T00:00:00.000Z' : new Date().toISOString());
  expect(await clipDatabases(page)).toEqual([CLIPS_DATABASE]);
}

const clipDatabases = (page: Page) => page.evaluate(
  async (name) => (await indexedDB.databases()).map(d => d.name).filter(n => n === name), CLIPS_DATABASE);

const stored = (page: Page, key: string) => page.evaluate(k => localStorage.getItem(k), key);

/** The copy, the stamp and the rest, read back in one go. */
const device = (page: Page) => page.evaluate(([ownerKey, queueKey, settingsKey, keptKey]) => ({
  teams: localStorage.getItem('teamsData'),
  queue: localStorage.getItem(queueKey),
  owner: localStorage.getItem(ownerKey),
  icons: localStorage.getItem('breakside_team_icons'),
  draft: localStorage.getItem('breakside_feedback_draft'),
  settings: JSON.parse(localStorage.getItem(settingsKey) || 'null'),
  clipsMark: localStorage.getItem('breakside_narration_clips_used'),
  keptCopy: JSON.parse(localStorage.getItem(keptKey) || 'null'),
}), [OWNER_KEY, QUEUE_KEY, SETTINGS_KEY, KEPT_COPY_KEY]);

interface ApiCall { method: string; path: string; bearer: string; body: string; }

/**
 * The API: every request is recorded, with the session it was sent under.
 * Reachable, it answers each with an empty object, which the app reads as
 * "no teams"; unreachable, each request fails as it does with no network,
 * which is when the app draws its teams screen from the local copy.
 */
async function stubApi(page: Page, { reachable = true } = {}): Promise<ApiCall[]> {
  const calls: ApiCall[] = [];
  await page.route(`${BACKEND_URL}/**`, (route) => {
    const request = route.request();
    calls.push({
      method: request.method(),
      path: new URL(request.url()).pathname,
      bearer: (request.headers()['authorization'] || '').replace(/^Bearer\s+/i, ''),
      body: request.postData() || '',
    });
    if (!reachable) return route.abort();
    return route.fulfill({ status: 200, contentType: 'application/json', headers: CORS, body: '{}' });
  });
  return calls;
}

const PASSWORD = 'correct horse battery';

async function setUp(page: Page, { reachable = true, google }: { reachable?: boolean, google?: string } = {}) {
  await keepToThisMachine(page);
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  const auth = await stubAuthService(page, { accept: [PASSWORD], google });
  const api = await stubApi(page, { reachable });
  return { auth, api };
}

/** How long a person takes, at the very least, to read a question and press Cancel. */
const A_QUICK_READER_MS = 400;

/**
 * Collect every native dialog; `answers.ok` says what the next one is told.
 * Cancel comes after a moment, as from a person: a "no" that comes back at
 * once is what a browser gives by itself where it shows no dialogs.
 */
function captureDialogs(page: Page, answers = { ok: true }) {
  const seen: string[] = [];
  page.on('dialog', async (d) => {
    seen.push(d.message());
    if (answers.ok) return d.accept();
    await new Promise(resolve => setTimeout(resolve, A_QUICK_READER_MS));
    await d.dismiss();
  });
  return seen;
}

/** The sign-in service cannot be reached from this page, until the returned function is called. */
async function noNetworkToTheService(page: Page) {
  const service = /\/auth\/v1\//;
  const refuse = (route: Route) => route.abort();
  await page.route(service, refuse);
  return () => page.unroute(service, refuse);
}

/** The session on the device runs out, as it does on a page that is left open. */
async function theSessionRunsOut(page: Page) {
  await page.evaluate((key) => {
    const session = JSON.parse(localStorage.getItem(key)!);
    session.expires_at = Math.floor(Date.now() / 1000) - 60;
    localStorage.setItem(key, JSON.stringify(session));
  }, await sessionStorageKey(page));
}

/** The browser refuses to remove the session from its storage. */
async function theSessionWillNotGo(page: Page) {
  await page.evaluate((key) => {
    const remove = Storage.prototype.removeItem;
    Storage.prototype.removeItem = function (name: string) {
      if (name === key) throw new Error('The storage is locked');
      return remove.call(this, name);
    };
  }, await sessionStorageKey(page));
}

/**
 * Let the test say whether the page is being looked at. The last word holds
 * across reloads, as it does for a tab that is behind another one.
 */
async function controlVisibility(page: Page) {
  await page.addInitScript(() => {
    const away = () => { try { return sessionStorage.getItem('test-looked-away') === '1'; } catch { return false; } };
    Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true, get: () => (away() ? 'hidden' : 'visible') });
    Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: away });
  });
}

const seen = (page: Page, looking: boolean) => page.evaluate((isLooking) => {
  if (isLooking) sessionStorage.removeItem('test-looked-away');
  else sessionStorage.setItem('test-looked-away', '1');
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }));
}, looking);
const lookAway = (page: Page) => seen(page, false);
const lookAt = (page: Page) => seen(page, true);

/** The app is up, on its teams screen, and the list has been drawn. */
async function theTeamsScreen(page: Page) {
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#cloudTeamsList')).not.toBeEmpty();
}

/** The landing page's own start-up has run: it has looked for a session. */
const settled = (page: Page) => page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));

/** Long enough for anything the page meant to send by itself to have gone. */
const aMoment = (page: Page) => page.waitForTimeout(1200);

/**
 * Every start of the app in this page since the call. By the request for the
 * page, not by its load event: one that starts again at once never gets there.
 */
function startsOfTheApp(page: Page) {
  const starts: string[] = [];
  page.on('request', (request) => {
    if (request.isNavigationRequest() && request.frame() === page.mainFrame()
        && new URL(request.url()).pathname === '/') starts.push(request.url());
  });
  return starts;
}

/** No request carried anything of the first coach's under this session. */
function expectNothingOfTheirsSentAs(api: ApiCall[], email: string) {
  const theirs = api.filter(c => c.bearer === tokenOf(email) && THEIRS.test(c.body + c.path));
  expect(theirs).toEqual([]);
}

test.describe('The app, opened by another account than the one whose copy the device holds', () => {
  test('shows and keeps none of it when everything in it had been sent, and asks nothing', async ({ page }) => {
    // The server out of reach: this is when the teams screen is drawn from
    // whatever the device holds.
    const { api } = await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, personal: true });
    // An old clip: the app's own tidying of old clips is under way when the
    // account arrives, and must not leave a database behind either.
    await aSavedClip(page, { old: true });

    const starts = startsOfTheApp(page);
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await aMoment(page);
    // The page that took the device over is the one that goes on.
    expect(starts).toHaveLength(1);

    await expect(page.locator('#cloudTeamsList')).not.toContainText('Team A');
    await expect(page.locator('body')).not.toContainText(THEIRS);
    expect(dialogs).toEqual([]);

    const now = await device(page);
    expect(now.teams || '').not.toMatch(THEIRS);
    expect(now.owner).toBe(idOf(TARA));
    expect(now.icons).toBeNull();
    expect(now.draft).toBeNull();
    // The next coach has not agreed to keep clips; the device's other
    // settings are nobody's and stay.
    expect(now.settings).toEqual({ 'display.showPlayerNumbers': false });
    await expect.poll(() => clipDatabases(page)).toEqual([]);
    expect(await stored(page, 'breakside_narration_clips_used')).toBeNull();
    // No copy of another account's data is kept for anyone.
    expect(now.keptCopy).toBeNull();
    expectNothingOfTheirsSentAs(api, TARA);
  });

  test('is asked first when it holds changes that were never sent; OK erases them, and none is sent', async ({ page }) => {
    const { api } = await setUp(page);
    const dialogs = captureDialogs(page, { ok: true });
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, unsent: true });

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);

    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toContain('This device holds 1 change that another account never synced to the cloud.');
    expect(dialogs[0]).toContain(`If you continue as ${TARA}, it is erased from this device.`);
    expect(dialogs[0]).toContain('cannot be undone');

    // The network coming back is what sends a waiting queue.
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await aMoment(page);

    const now = await device(page);
    expect(now.queue).toBeNull();
    expect(now.teams || '').not.toMatch(THEIRS);
    expect(now.owner).toBe(idOf(TARA));
    expect(now.keptCopy).toBeNull();
    await expect(page.locator('body')).not.toContainText(THEIRS);
    expect(api.filter(c => c.method !== 'GET')).toEqual([]);
    expectNothingOfTheirsSentAs(api, TARA);
    expect(dialogs).toHaveLength(1);
  });

  test('…and Cancel signs out again and leaves the copy as it was, for the account it belongs to', async ({ page }) => {
    const { auth, api } = await setUp(page);
    const dialogs = captureDialogs(page, { ok: false });
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, unsent: true });

    await page.goto(`/?${API}`);
    // Signed out, the app hands over to the landing page.
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);

    expect(dialogs).toHaveLength(1);
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));
    // This device's session only: the account's other devices stay signed in.
    expect(callsTo(auth, '/logout').map(c => c.query)).toEqual(['scope=local']);
    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
    // Nothing at all went to the API under the session that was turned away.
    expect(api.filter(c => c.bearer === tokenOf(TARA))).toEqual([]);
  });

  test('back from Google, is asked the same; and after Cancel is not told that the sign-in failed', async ({ page }) => {
    // It did not fail: the visitor chose to sign out again, and knows why.
    await setUp(page, { google: TARA });
    const dialogs = captureDialogs(page, { ok: false });
    await aUsedDevice(page, { owner: idOf(SAM), unsent: true });
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');

    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toContain(`If you continue as ${TARA}, it is erased from this device.`);
    await aMoment(page);
    await expect(page.locator('#authError')).toBeHidden();
    await expect(page.locator('#authError')).toHaveText('');
    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));
  });

  test('a device left as nobody\'s is cleared for whoever signs in next', async ({ page }) => {
    // As a second tab leaves it when it writes its copy back after a sign-out.
    const { api } = await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: 'nobody', session: SAM });

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await aMoment(page);

    await expect(page.locator('#cloudTeamsList')).not.toContainText('Team A');
    const now = await device(page);
    expect(now.teams || '').not.toMatch(THEIRS);
    expect(now.owner).toBe(idOf(SAM));
    expect(dialogs).toEqual([]);
    expectNothingOfTheirsSentAs(api, SAM);

    // From here on it is Sam's, and what Sam records is kept.
    await page.evaluate(async () => {
      const { teams, saveAllTeamsData } = await import('/store/storage.js' as string);
      const { Team } = await import('/store/models.js' as string);
      teams.push(new Team('Team B', []));
      saveAllTeamsData();
    });
    expect((await device(page)).teams).toContain('Team B');
  });
});

test.describe('The question about unsent changes', () => {
  test('waits, in a page that starts in the background, until the page is looked at', async ({ page }) => {
    const { auth, api } = await setUp(page);
    const dialogs = captureDialogs(page, { ok: true });
    await controlVisibility(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, unsent: true });
    await lookAway(page);

    await page.goto(`/?${API}`);
    await aMoment(page);

    // Nobody was asked, so nothing was decided: not the copy, not the session.
    expect(dialogs).toEqual([]);
    let now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));
    expect(callsTo(auth, '/logout')).toEqual([]);
    expect(await stored(page, await sessionStorageKey(page))).not.toBeNull();
    expect(api).toEqual([]);

    await lookAt(page);
    await theTeamsScreen(page);
    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toContain('This device holds 1 change that another account never synced to the cloud.');
    now = await device(page);
    expect(now.queue).toBeNull();
    expect(now.owner).toBe(idOf(TARA));
    expectNothingOfTheirsSentAs(api, TARA);
  });

  test('is not answered for the second coach by a page of the first one\'s that is open behind', async ({ page, context }) => {
    // Sam's app, with a change that could not be sent, in a tab behind.
    const { auth } = await setUp(page, { reachable: false });
    // What a browser says to a dialog from a tab that is not in front.
    const behind = captureDialogs(page, { ok: false });
    await controlVisibility(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, unsent: true });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await lookAway(page);

    // Tara signs in, in the tab in front, and opens the app there.
    const front = await context.newPage();
    const { auth: frontAuth } = await setUp(front);
    const inFront = captureDialogs(front, { ok: true });
    const startedAgain = page.waitForEvent('load');
    await signInInThisTab(front, TARA, PASSWORD);
    // The page behind hears of it and starts again, for whoever it is.
    await startedAgain;
    await aMoment(page);
    await front.goto(`/?${API}`);
    await theTeamsScreen(front);
    await aMoment(front);

    expect(inFront).toHaveLength(1);
    expect(behind).toEqual([]);
    expect(callsTo(auth, '/logout')).toEqual([]);
    expect(callsTo(frontAuth, '/logout')).toEqual([]);
    expect(await stored(front, await sessionStorageKey(front))).toContain(tokenOf(TARA));
    expect((await device(front)).owner).toBe(idOf(TARA));

    // By the time somebody looks at the page behind, there is nothing left
    // to ask: the device is Tara's.
    await lookAt(page);
    await theTeamsScreen(page);
    expect(behind).toEqual([]);
    await expect(page.locator('body')).not.toContainText(THEIRS);
  });

  test('is put again when the browser answered it by itself, once somebody is at the page', async ({ page }) => {
    // A browser refuses dialogs in a window that is visible but not in front
    // of the others, too: confirm() comes back at once, with a no.
    await page.addInitScript(() => {
      const show = window.confirm.bind(window);
      const state = { inFront: false, refused: 0 };
      (window as any).testDialogs = state;
      window.confirm = (text?: string) => {
        if (state.inFront) return show(text);
        state.refused += 1;
        return false;
      };
    });
    const { auth } = await setUp(page);
    const dialogs = captureDialogs(page, { ok: true });
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, unsent: true });

    await page.goto(`/?${API}`);
    await expect.poll(() => page.evaluate(() => (window as any).testDialogs.refused)).toBe(1);
    await aMoment(page);
    expect(callsTo(auth, '/logout')).toEqual([]);
    expect((await device(page)).queue).toBe(QUEUE);

    await page.evaluate(() => { (window as any).testDialogs.inFront = true; });
    await page.mouse.click(5, 5);
    await theTeamsScreen(page);
    expect(dialogs).toHaveLength(1);
    expect((await device(page)).owner).toBe(idOf(TARA));
  });

  test('ends with a no where the browser never shows a dialog: signed out, and nothing erased', async ({ page }) => {
    await page.addInitScript(() => { window.confirm = () => false; });
    const { auth, api } = await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: TARA, unsent: true });

    await page.goto(`/?${API}`);
    await aMoment(page);
    await page.mouse.click(5, 5);
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });

    expect(callsTo(auth, '/logout').map(c => c.query)).toEqual(['scope=local']);
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));
    expect(api.filter(c => c.bearer === tokenOf(TARA))).toEqual([]);
  });
});

test.describe('The app, opened on a device that a sign-out left as nobody\'s', () => {
  test('asks before erasing changes a still-open page wrote back, in words that fit, and Cancel leaves them', async ({ page }) => {
    const { api } = await setUp(page);
    const dialogs = captureDialogs(page, { ok: false });
    await aUsedDevice(page, { owner: 'nobody', session: SAM, unsent: true });

    await page.goto(`/?${API}`);
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);

    expect(dialogs).toHaveLength(1);
    expect(dialogs[0]).toContain('This device holds 1 change that never synced to the cloud.');
    expect(dialogs[0]).toContain('written after the last sign-out here');
    expect(dialogs[0]).not.toContain('another account');
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe('nobody');
    expect(api.filter(c => c.bearer === tokenOf(SAM))).toEqual([]);
  });
});

test.describe('The app, opened by the account whose copy the device holds', () => {
  test('keeps the copy, unsent changes included, and asks nothing', async ({ page }) => {
    await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, unsent: true, personal: true });

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    // With the server out of reach, the list is the local copy.
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
    await aMoment(page);

    expect(dialogs).toEqual([]);
    const now = await device(page);
    expect(now.teams).toContain('Omar');
    expect(JSON.parse(now.queue!).map((item: any) => item.id)).toEqual(['Nora-5e6f']);
    expect(now.owner).toBe(idOf(SAM));
    expect(now.draft).toBe(PERSONAL.breakside_feedback_draft);
    expect(now.settings).toEqual({ 'narration.recordClips': true, 'display.showPlayerNumbers': false });
  });

  test('keeps it when the address carries another account\'s session, and is not asked about it', async ({ page }) => {
    // Such an address signs nobody in (40-sign-in-return.spec.ts), so the
    // device has not changed hands. The server is out of reach: with it there
    // the app sends the unsent change, as it should, and nothing is left to
    // find on the device.
    const { api } = await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, unsent: true, personal: true });

    const { access_token, refresh_token } = sessionFor(TARA);
    await page.goto(`/?${API}#access_token=${access_token}&expires_in=3600&refresh_token=${refresh_token}&token_type=bearer`);
    await theTeamsScreen(page);
    await aMoment(page);

    expect(dialogs).toEqual([]);
    const now = await device(page);
    expect(now.teams).toContain('Omar');
    expect(now.queue).toContain('Nora');
    expect(now.draft).toBe(PERSONAL.breakside_feedback_draft);
    expect(now.owner).toBe(idOf(SAM));
    expect(api.filter(c => c.bearer === access_token)).toEqual([]);
  });

  test('a copy from before copies were stamped becomes the account\'s that finds it', async ({ page }) => {
    await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: null, session: TARA, unsent: true });

    const starts = startsOfTheApp(page);
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
    await aMoment(page);

    expect(starts).toHaveLength(1);
    expect(dialogs).toEqual([]);
    const now = await device(page);
    expect(now.teams).toContain('Omar');
    expect(now.queue).not.toBeNull();
    expect(now.owner).toBe(idOf(TARA));
  });
});

test.describe('A page that is running for one account', () => {
  test('starts again when the session becomes another account\'s, and hands out no token for it', async ({ page }) => {
    const { api } = await setUp(page);
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);

    // As a sign-in in another tab of this browser leaves it: the sign-in
    // library keeps one session for all of them.
    const startedAgain = page.waitForEvent('load');
    const headers = await page.evaluate(async ([key, session]) => {
      localStorage.setItem(key, session);
      return JSON.stringify(await (window as any).breakside.auth.getAuthHeaders());
    }, [await sessionStorageKey(page), JSON.stringify(sessionFor(TARA))]).catch(() => 'the page had gone');
    expect(headers).not.toContain(tokenOf(TARA));

    await startedAgain;
    await theTeamsScreen(page);
    await aMoment(page);

    // The new page settled whose the device is before it loaded anything.
    const now = await device(page);
    expect(now.owner).toBe(idOf(TARA));
    expect(now.teams || '').not.toMatch(THEIRS);
    await expect(page.locator('body')).not.toContainText(THEIRS);
    expect(dialogs).toEqual([]);
    expectNothingOfTheirsSentAs(api, TARA);
  });

  test('…and when it hears of the other account from another tab', async ({ page, context }) => {
    const { api } = await setUp(page);
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);

    const front = await context.newPage();
    await setUp(front);
    const startedAgain = page.waitForEvent('load');
    await signInInThisTab(front, TARA, PASSWORD);

    await startedAgain;
    await theTeamsScreen(page);
    await aMoment(page);
    const now = await device(page);
    expect(now.owner).toBe(idOf(TARA));
    expect(now.teams || '').not.toMatch(THEIRS);
    await expect(page.locator('body')).not.toContainText(THEIRS);
    expect(dialogs).toEqual([]);
    expectNothingOfTheirsSentAs(api, TARA);
  });

  test('is handed nothing when the renewal it asks for brings the other account\'s session', async ({ page }) => {
    // The sync module asks for a renewed session when the server refuses
    // the one a request was sent with, and sends that request again.
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);

    const startedAgain = page.waitForEvent('load');
    const renewed = await page.evaluate(async ([key, session]) => {
      localStorage.setItem(key, session);
      return JSON.stringify(await (window as any).breakside.auth.forceRefreshSession());
    }, [await sessionStorageKey(page), JSON.stringify(sessionFor(TARA))]).catch(() => 'null');
    expect(renewed).toBe('null');
    await startedAgain;
  });

  test('does not set its new password on the other account', async ({ page }) => {
    const { auth } = await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);

    const startedAgain = page.waitForEvent('load');
    const answer = await page.evaluate(async ([key, session, password]) => {
      localStorage.setItem(key, session);
      const { error } = await (window as any).breakside.auth.updatePassword(password);
      return error?.message || 'the password was set';
    }, [await sessionStorageKey(page), JSON.stringify(sessionFor(TARA)), PASSWORD]).catch(() => 'the page had gone');
    expect(['Not signed in', 'the page had gone']).toContain(answer);
    await startedAgain;
    expect(callsTo(auth, '/user').filter(c => c.method === 'PUT')).toEqual([]);
  });
});

test.describe('A page that did not hear that the device changed hands', () => {
  /** As a sign-out in another page leaves the device, with this page none the wiser. */
  const signedOutElsewhere = async (page: Page) => page.evaluate(([ownerKey, sessionKey]) => {
    localStorage.removeItem('teamsData');
    localStorage.removeItem(sessionKey);
    localStorage.setItem(ownerKey, 'nobody');
  }, [OWNER_KEY, await sessionStorageKey(page)]);

  async function samsApp(page: Page) {
    const { api } = await setUp(page, { reachable: false });
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    // With the server out of reach, the list is the local copy.
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
    return api;
  }

  /** The page has started again, found nobody signed in, and handed over to the landing page. */
  async function expectNothingOfTheirs(page: Page) {
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.queue).toBeNull();
    expect(now.owner).toBe('nobody');
  }

  test('starts again when the Back button brings it back from memory', async ({ page }) => {
    await samsApp(page);
    await signedOutElsewhere(page);
    await page.evaluate(() => { window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); });
    await expectNothingOfTheirs(page);
  });

  /**
   * The page hears that its account signed out in another tab and leaves for
   * the landing page; the browser keeps it, as it was, for the Back button.
   * The one these tests run in keeps no pages, so the way to the landing page
   * is closed instead, and the page stays where it is. Returns what opens it.
   */
  async function heardAndLeft(page: Page) {
    const landing = /\/landing\//;
    const closed = (route: Route) => route.abort('aborted');
    await page.route(landing, closed);
    const leaving = page.waitForRequest(landing);
    const other = await page.context().newPage();
    await setUp(other);
    await openLandingPage(other);
    await other.evaluate(async () => {
      // The landing page's own client, a top-level const of a classic script.
      // @ts-ignore
      await supabaseClient.auth.signOut({ scope: 'local' });
    });
    await leaving;
    await other.close();
    await signedOutElsewhere(page);
    expect(await page.evaluate(() => (window as any).breakside.auth.isAuthenticated())).toBe(false);
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
    return () => page.unroute(landing, closed);
  }

  test('starts again when the Back button brings it back, also when it had heard and left', async ({ page }) => {
    await samsApp(page);
    const open = await heardAndLeft(page);
    await open();
    await page.evaluate(() => { window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); });
    await expectNothingOfTheirs(page);
  });

  test('takes no session again once it has heard and left', async ({ page }) => {
    await samsApp(page);
    await heardAndLeft(page);
    // The next coach signs in, in another tab, and this page asks the
    // sign-in library for a session while it is still about.
    const renewed = await page.evaluate(async ([key, session]) => {
      localStorage.setItem(key, session);
      return JSON.stringify(await (window as any).breakside.auth.forceRefreshSession());
    }, [await sessionStorageKey(page), JSON.stringify(sessionFor(TARA))]).catch(() => 'null');
    expect(renewed).toBe('null');
    expect(await page.evaluate(() => (window as any).breakside.auth.isAuthenticated()).catch(() => false)).toBe(false);
  });

  test('starts again when it is looked at', async ({ page }) => {
    await controlVisibility(page);
    await samsApp(page);
    await lookAway(page);
    await signedOutElsewhere(page);
    await lookAt(page);
    await expectNothingOfTheirs(page);
  });

  test('starts again as soon as another page puts a new stamp on the device', async ({ page, context }) => {
    await samsApp(page);
    const other = await context.newPage();
    await keepToThisMachine(other);
    await other.goto('/privacy.html');
    await signedOutElsewhere(other);
    await expectNothingOfTheirs(page);
  });

  test('hands out no session for what it still holds', async ({ page }) => {
    const api = await samsApp(page);
    api.length = 0;
    // Another account's stamp, and still the first one's session: whatever
    // this page would send or save now is not that account's.
    const headers = await page.evaluate(async ([ownerKey, taras]) => {
      localStorage.setItem(ownerKey, taras);
      return JSON.stringify(await (window as any).breakside.auth.getAuthHeaders());
    }, [OWNER_KEY, idOf(TARA)]).catch(() => 'the page had gone');
    expect(headers).not.toContain(tokenOf(SAM));
  });

  test('stays as it is while the device is still its account\'s', async ({ page }) => {
    await controlVisibility(page);
    await samsApp(page);
    await page.evaluate(() => { (window as any).stillThisPage = true; });
    await lookAway(page);
    await lookAt(page);
    await page.evaluate(() => { window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); });
    await aMoment(page);
    expect(await page.evaluate(() => (window as any).stillThisPage)).toBe(true);
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
  });
});

test.describe('Sign Out on the landing page', () => {
  async function openAccountPanel(page: Page) {
    const ready = settled(page);
    await page.goto('/landing/');
    await ready;
    await expect(page.locator('#loginBtn')).toHaveText('My Account');
    await page.click('#loginBtn');
    await expect(page.locator('#signOutBtn')).toBeVisible();
  }

  test('clears the device as the app\'s own Sign Out does', async ({ page }) => {
    const { auth } = await setUp(page);
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });
    await aSavedClip(page);
    await page.evaluate(() => localStorage.setItem('breakside_debug', 'true'));

    await openAccountPanel(page);
    await page.click('#signOutBtn');
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);

    expect(dialogs).toEqual([]);
    expect(callsTo(auth, '/logout')).toHaveLength(1);
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.icons).toBeNull();
    expect(now.draft).toBeNull();
    expect(now.settings).toEqual({ 'display.showPlayerNumbers': false });
    expect(now.clipsMark).toBeNull();
    await expect.poll(() => clipDatabases(page)).toEqual([]);
    // Nobody's, until someone signs in: what another tab writes back now is
    // not taken for anyone's.
    expect(now.owner).toBe('nobody');
    expect(now.keptCopy).toBeNull();
    // The device's own preferences are not a coach's data.
    expect(await stored(page, 'breakside_debug')).toBe('true');
  });

  test('says how many changes were never sent, and Cancel neither signs out nor clears', async ({ page }) => {
    const { auth } = await setUp(page);
    const answers = { ok: false };
    const dialogs = captureDialogs(page, answers);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, unsent: true });

    await openAccountPanel(page);
    await page.click('#signOutBtn');
    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain('1 change on this device has not synced to the cloud yet.');
    expect(dialogs[0]).toContain('Opening the app while online first would let it sync.');
    expect(dialogs[0]).toContain('cannot be undone');

    await aMoment(page);
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    expect(callsTo(auth, '/logout')).toEqual([]);
    let now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));

    // "Sign out anyway": cleared, with the copy the app keeps for a day for
    // the account that left unsent work behind.
    answers.ok = true;
    await page.click('#signOutBtn');
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);
    expect(dialogs).toHaveLength(2);
    now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.queue).toBeNull();
    expect(now.owner).toBe('nobody');
    expect(now.keptCopy.userId).toBe(idOf(SAM));
    expect(Object.keys(now.keptCopy.data).sort()).toEqual([QUEUE_KEY, 'teamsData']);
  });

  test('signs out and clears with the sign-in service out of reach', async ({ page }) => {
    // The sign-in library takes its session off the device whether or not
    // its request got through. The page goes by that, and clears.
    await setUp(page);
    await page.route(/\/auth\/v1\/logout/, route => route.abort());
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });

    await openAccountPanel(page);
    await page.click('#signOutBtn');
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);

    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.draft).toBeNull();
    expect(now.owner).toBe('nobody');
  });

  test('signs out for good when the session has run out and there is no network to renew it', async ({ page }) => {
    // The one case the sign-in library leaves the session on the device: it
    // tries to renew it before anything else, and gives up there.
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });
    await openAccountPanel(page);
    await theSessionRunsOut(page);
    const backInReach = await noNetworkToTheService(page);

    await page.click('#signOutBtn');
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.draft).toBeNull();
    expect(now.owner).toBe('nobody');

    // With a network again, whoever holds the device now is nobody.
    await backInReach();
    const ready = settled(page);
    await page.goto('/landing/');
    await ready;
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);
    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
  });

  test('clears nothing while the session cannot be taken off the device, and says that it failed', async ({ page }) => {
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await openAccountPanel(page);
    await theSessionWillNotGo(page);

    await page.click('#signOutBtn');
    await expect(page.locator('#accountMessage')).toContainText('did not let the page take the sign-in off this device');
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    await expect(page.locator('#loginBtn')).toHaveText('My Account');
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.owner).toBe(idOf(SAM));
  });

  test('does not sign out when the page cannot load what clears the device, and says so', async ({ page }) => {
    const { auth } = await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.route('**/auth/deviceData.js', route => route.abort());

    await openAccountPanel(page);
    await page.click('#signOutBtn');

    await expect(page.locator('#accountMessage')).toContainText('could not load what it needs to clear this device');
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    expect(callsTo(auth, '/logout')).toEqual([]);
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.owner).toBe(idOf(SAM));
    expect(await stored(page, await sessionStorageKey(page))).not.toBeNull();
  });
});

test.describe('"Use a different account" on an invite page', () => {
  async function openTheInvite(page: Page) {
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
  }

  async function anInvite(page: Page) {
    const { auth } = await setUp(page);
    await page.route('**/api/invites/*/info', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: CORS,
      body: JSON.stringify({ teamName: 'Team B', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
    }));
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });
    await openTheInvite(page);
    await expect(page.locator('#userEmailDisplay')).toHaveText(SAM);
    return auth;
  }

  test('signs out and clears the device', async ({ page }) => {
    const auth = await anInvite(page);

    await page.click('#switchAccountBtn');
    await expect(page.locator('#authSection')).toBeVisible();
    await expect(page.locator('#joinSection')).toBeHidden();

    expect(callsTo(auth, '/logout')).toHaveLength(1);
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.draft).toBeNull();
    expect(now.settings).toEqual({ 'display.showPlayerNumbers': false });
    expect(now.owner).toBe('nobody');
  });

  test('and the account that signs in next stays signed in, however late the service answers', async ({ page }) => {
    await anInvite(page);
    const joinedAs: string[] = [];
    await page.route('**/api/invites/*/redeem', (route) => {
      joinedAs.push((route.request().headers()['authorization'] || '').replace(/^Bearer\s+/i, ''));
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        headers: CORS,
        body: JSON.stringify({ team: { name: 'Team B' }, membership: { role: 'viewer' } }),
      });
    });
    // The service takes longer over the sign-out than the page waits for it.
    let answer = () => {};
    const itAnswers = new Promise<void>((resolve) => { answer = resolve; });
    await page.route(/\/auth\/v1\/logout/, async (route) => {
      await itAnswers;
      return route.fulfill({ status: 204, headers: CORS });
    });

    await page.click('#switchAccountBtn');
    await expect(page.locator('#authSection')).toBeVisible({ timeout: 10_000 });
    await typeInto(page, '#signinEmail', TARA);
    await typeInto(page, '#signinPassword', PASSWORD);
    await page.click('#signinForm button[type="submit"]');
    await expect(page.locator('#successState')).toBeVisible();
    expect(joinedAs).toEqual([tokenOf(TARA)]);

    const answered = page.waitForResponse(/\/auth\/v1\/logout/);
    answer();
    await answered;
    await aMoment(page);
    expect(await stored(page, await sessionStorageKey(page))).toContain(tokenOf(TARA));
  });

  test('signs out for good when the session has run out and there is no network to renew it', async ({ page }) => {
    await anInvite(page);
    await theSessionRunsOut(page);
    const backInReach = await noNetworkToTheService(page);
    await page.click('#switchAccountBtn');
    await expect(page.locator('#authSection')).toBeVisible();
    expect((await device(page)).owner).toBe('nobody');

    await backInReach();
    await openTheInvite(page);
    await expect(page.locator('#authSection')).toBeVisible();
    await expect(page.locator('#joinSection')).toBeHidden();
    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
  });
});

test.describe('Sign Out in the app', () => {
  test('ends the session on this device and clears it, with the sign-in service out of reach too', async ({ page }) => {
    await setUp(page);
    await page.route(/\/auth\/v1\/logout/, route => route.abort());
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await page.click('#signOutBtn');
    // Signed out, the app hands over to the landing page.
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);

    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
    const now = await device(page);
    expect(now.teams).toBeNull();
    expect(now.icons).toBeNull();
    expect(now.settings).toEqual({ 'display.showPlayerNumbers': false });
    expect(now.owner).toBe('nobody');
    expect(dialogs).toEqual([]);
  });

  test('ends it for good when the session has run out and there is no network to renew it', async ({ page }) => {
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await theSessionRunsOut(page);
    const backInReach = await noNetworkToTheService(page);
    await page.click('#signOutBtn');
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });

    // With a network again, opening the app finds nobody signed in.
    await backInReach();
    await page.goto(`/?${API}`);
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await expect(page.locator('#loginBtn')).toHaveText(/Sign In/);
    expect(await stored(page, await sessionStorageKey(page))).toBeNull();
    expect((await device(page)).owner).toBe('nobody');
  });

  test('clears nothing while the session cannot be taken off the device, and says that it failed', async ({ page }) => {
    await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await theSessionWillNotGo(page);

    await page.click('#signOutBtn');
    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain('Sign out failed: this browser did not let the app take the sign-in off this device.');
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');
    const now = await device(page);
    expect(now.teams).toBe(TEAMS);
    expect(now.owner).toBe(idOf(SAM));
  });

  test('tells the rest of the app once, when the device is clear', async ({ page }) => {
    // What hears of it leaves for the landing page, which would cut short
    // whatever is still to be cleared.
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await page.evaluate(([ownerKey, sessionKey]) => {
      const heard: unknown[] = [];
      (window as any).breakside.auth.onAuthStateChange((event: string) => {
        heard.push({
          event,
          teams: localStorage.getItem('teamsData'),
          owner: localStorage.getItem(ownerKey),
          session: localStorage.getItem(sessionKey),
        });
        sessionStorage.setItem('test-heard', JSON.stringify(heard));
      });
    }, [OWNER_KEY, await sessionStorageKey(page)]);

    await page.click('#signOutBtn');
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    const heard = await page.evaluate(() => JSON.parse(sessionStorage.getItem('test-heard') || '[]'));
    expect(heard).toEqual([{ event: 'SIGNED_OUT', teams: null, owner: 'nobody', session: null }]);
  });

  test('is not undone by an answer that was still on its way', async ({ page, context }) => {
    await setUp(page);
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });

    // On a slow network, both the answer to a refresh and the landing page
    // take their time. Sam signs out in between.
    const teamsList = `${BACKEND_URL}/api/auth/teams`;
    let answer = () => {};
    const answered = new Promise<void>(resolve => { answer = resolve; });
    await page.route(teamsList, async (route) => {
      await answered;
      const body = JSON.stringify({ teams: [{ role: 'coach', team: JSON.parse(TEAMS)[0] }] });
      await route.fulfill({ status: 200, contentType: 'application/json', headers: CORS, body });
    });
    let land = () => {};
    const landed = new Promise<void>(resolve => { land = resolve; });
    await page.route(/\/landing\/(\?.*)?$/, async (route) => { await landed; await route.continue(); });
    const asked = page.waitForRequest(teamsList);
    await page.evaluate(() => { (window as any).syncUserTeams(); });
    await asked;

    // A page that is leaving cannot be asked what is stored. Another one can.
    const witness = await context.newPage();
    await keepToThisMachine(witness);
    await witness.goto('/privacy.html');
    await page.click('#signOutBtn', { noWaitAfter: true });
    await expect.poll(async () => (await device(witness)).owner).toBe('nobody');
    const arrived = page.waitForResponse(teamsList);
    answer();
    await arrived;
    await aMoment(witness);
    expect((await device(witness)).teams).toBeNull();

    land();
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    expect((await device(page)).teams).toBeNull();
  });

  /**
   * Sam's app is open, and a second tab of it has recorded a change. Each tab
   * reads the queue when it starts and writes its own whole list, so that
   * change is on the device and not in this page's memory. `own` gives this
   * page one of its own to send as well.
   */
  async function withAnotherTabsChange(page: Page, { own = false } = {}): Promise<void> {
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    await page.evaluate(async ({ key, queue, own }) => {
      const sync = await import('/store/sync.js' as string);
      if (own) sync.addToSyncQueue('player', 'create', 'Wes-7a8b', { id: 'Wes-7a8b', name: 'Wes', number: 9 });
      localStorage.setItem(key, queue);
    }, { key: QUEUE_KEY, queue: QUEUE, own });
  }

  test('asks about changes that another tab of the app left on the device, and Cancel keeps them', async ({ page }) => {
    await setUp(page);
    const answers = { ok: false };
    const dialogs = captureDialogs(page, answers);
    await withAnotherTabsChange(page);

    await page.click('#signOutBtn');
    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain('1 change has not synced to the cloud yet.');
    expect(dialogs[0]).toContain('It is from another tab of the app. Opening the app in a new tab first would let it sync.');
    expect(dialogs[0]).toContain('cannot be undone');
    // This page has no list with it in, and has not tried to send it.
    expect(dialogs[0]).not.toContain('View / Clear');
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    let now = await device(page);
    expect(now.queue).toBe(QUEUE);
    expect(now.owner).toBe(idOf(SAM));

    // "Sign out anyway" keeps the day's copy of it, as of this page's own.
    answers.ok = true;
    await page.click('#signOutBtn');
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    now = await device(page);
    expect(now.queue).toBeNull();
    expect(now.keptCopy.userId).toBe(idOf(SAM));
    expect(now.keptCopy.data[QUEUE_KEY]).toBe(QUEUE);
  });

  test('…and does not send its own first, which would write its own list over theirs', async ({ page }) => {
    await setUp(page);
    const dialogs = captureDialogs(page, { ok: false });
    await withAnotherTabsChange(page, { own: true });

    await page.click('#signOutBtn');
    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain('2 changes have not synced to the cloud yet.');
    expect(dialogs[0]).toContain('1 of them is from another tab of the app. Opening the app in a new tab first would let it sync.');
    await expect(page.locator('#signOutBtn')).toBeEnabled();
    expect((await device(page)).queue).toBe(QUEUE);
  });

  test('…and off line says to open a new tab before reconnecting, not to reconnect first', async ({ page }) => {
    // Back on line this page sends its own at once, and then writes its list,
    // by then empty, over what the other tab left.
    await setUp(page);
    const dialogs = captureDialogs(page, { ok: false });
    await withAnotherTabsChange(page, { own: true });
    await page.context().setOffline(true);

    await page.click('#signOutBtn');
    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain("You're offline, and 1 of them is from another tab of the app.");
    expect(dialogs[0]).toContain('Opening the app in a new tab first, and then reconnecting, would let them sync.');
    expect(dialogs[0]).not.toContain('Reconnecting first');
    expect((await device(page)).queue).toBe(QUEUE);
    await page.context().setOffline(false);
  });

  test('takes a second tab of the app along, and that one brings nothing back', async ({ page, context }) => {
    await setUp(page, { reachable: false });
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM });
    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });

    const second = await context.newPage();
    await setUp(second, { reachable: false });
    await second.goto(`/?${API}`);
    await theTeamsScreen(second);
    await expect(second.locator('#cloudTeamsList')).toContainText('Team A');

    await page.click('#signOutBtn');
    await page.waitForURL(/\/landing\//, { timeout: 10_000 });
    await second.waitForURL(/\/landing\//, { timeout: 10_000 });
    await aMoment(second);
    const now = await device(second);
    expect(now.teams).toBeNull();
    expect(now.owner).toBe('nobody');
    expect(await stored(second, await sessionStorageKey(second))).toBeNull();
  });

  test('also deletes saved clips, turns clip keeping off, and removes the icons and the feedback draft', async ({ page }) => {
    await aUsedDevice(page, { owner: null, personal: true });
    await aSavedClip(page);
    await page.evaluate(() => localStorage.setItem('breakside_debug', 'true'));
    const dialogs = captureDialogs(page);

    await goToApp(page);
    await page.click('#signOutBtn');
    await expect.poll(() => stored(page, 'teamsData'), { timeout: 8_000 }).toBeNull();
    await expect.poll(() => clipDatabases(page)).toEqual([]);

    const now = await device(page);
    expect(now.icons).toBeNull();
    expect(now.draft).toBeNull();
    expect(now.settings).toEqual({ 'display.showPlayerNumbers': false });
    expect(now.clipsMark).toBeNull();
    expect(now.owner).toBe('nobody');
    expect(await stored(page, 'breakside_debug')).toBe('true');
    expect(dialogs).toEqual([]);
  });
});
