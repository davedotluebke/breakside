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
 *   - A page that is running for one account does not carry on under
 *     another's session: it starts again.
 *   - Signing out clears the device wherever the button is: in the app, on
 *     the landing page, on an invite page. Saved narration clips and the
 *     switch that keeps them go too.
 *
 * The sign-in service and the API are stand-ins; nothing here leaves the
 * machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import {
  SECOND_ACCOUNT, callsTo, keepToThisMachine, sampleUser, sessionFor, stubAuthService,
} from '../helpers/authService';
import { sessionStorageKey } from '../helpers/authPages';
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

async function setUp(page: Page, { reachable = true } = {}) {
  await keepToThisMachine(page);
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  const auth = await stubAuthService(page);
  const api = await stubApi(page, { reachable });
  return { auth, api };
}

/** Collect every native dialog; `answers.ok` says what the next one is told. */
function captureDialogs(page: Page, answers = { ok: true }) {
  const seen: string[] = [];
  page.on('dialog', async (d) => {
    seen.push(d.message());
    await (answers.ok ? d.accept() : d.dismiss());
  });
  return seen;
}

/** The app is up, on its teams screen, and the list has been drawn. */
async function theTeamsScreen(page: Page) {
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#cloudTeamsList')).not.toBeEmpty();
}

/** The landing page's own start-up has run: it has looked for a session. */
const settled = (page: Page) => page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));

/** Long enough for anything the page meant to send by itself to have gone. */
const aMoment = (page: Page) => page.waitForTimeout(1200);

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

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await aMoment(page);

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

  test('a copy from before copies were stamped becomes the account\'s that finds it', async ({ page }) => {
    await setUp(page, { reachable: false });
    const dialogs = captureDialogs(page);
    await aUsedDevice(page, { owner: null, session: TARA, unsent: true });

    await page.goto(`/?${API}`);
    await theTeamsScreen(page);
    await expect(page.locator('#cloudTeamsList')).toContainText('Team A');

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
    expect(dialogs[0]).toContain('Opening the app while online first would let them sync.');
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
  test('signs out and clears the device', async ({ page }) => {
    const { auth } = await setUp(page);
    await page.route('**/api/invites/*/info', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: CORS,
      body: JSON.stringify({ teamName: 'Team B', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
    }));
    await aUsedDevice(page, { owner: idOf(SAM), session: SAM, personal: true });

    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await expect(page.locator('#userEmailDisplay')).toHaveText(SAM);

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
