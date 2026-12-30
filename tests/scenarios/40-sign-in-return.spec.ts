/**
 * What a sign-in leaves in the address of the page it comes back to
 *
 * A sign-in with Google comes back to a page of this site with its result in
 * the address: a session, or the reason there is none. A link from a sign-in
 * mail of the older kind came back the same way, with its session tagged by
 * the kind of mail. An address is text that anyone can write into a link, so
 * the pages hold to two rules (utils/signInReturn.js):
 *
 *   - A session is taken from an address only as the answer to a sign-in
 *     this browser started. That the sign-in service stands behind a session
 *     says whose it is, not that the person here meant to be signed in as
 *     them. So the button that leaves for Google makes up a value, and the
 *     answer has to bring it back. Any other session changes nothing for a
 *     visitor who is signed in, and signs in nobody who is not. A form for a
 *     new password that does not ask for the current one never opens for an
 *     address.
 *   - A failure is told in a sentence of the site's own. The words the
 *     address carries are never shown.
 *
 * tests/unit/signInReturn.test.mjs has the reader of the address, over a
 * table of addresses. This spec is the pages in a browser. The sign-in
 * service is a stand-in (helpers/authService.ts) that knows which sessions
 * it made; nothing here leaves the machine. 39-invite-page.spec.ts has the
 * way back from Google to an invite, and 38-mail-links.spec.ts the links in
 * sign-in mails, of both kinds.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { AuthServiceOptions, SECOND_ACCOUNT, keepToThisMachine, sessionFor, stubAuthService } from '../helpers/authService';
import { openAppSignInScreen, openLandingPage, sessionStorageKey, signInInThisTab, signedInAlready } from '../helpers/authPages';

const API = `api=${encodeURIComponent(BACKEND_URL)}`;

/** The account signedInAlready() leaves on the device, and another one. */
const SAM = 'sam@example.org';
const TARA = SECOND_ACCOUNT;
const tokenOf = (email: string) => sessionFor(email).access_token;
/** The service made these two sessions and no other. */
const KNOWN: AuthServiceOptions = { knownTokens: [tokenOf(SAM), tokenOf(TARA)] };

const sessionIn = (token: string) => `access_token=${token}&expires_in=3600&refresh_token=some-refresh-token&token_type=bearer`;
/** A session the service stands behind, and that nobody at this browser asked for. */
const THEIRS = sessionIn(tokenOf(TARA));
const NEVER_MADE = sessionIn('no-session-of-the-service');

/** What an address can say without the service having said it. */
const WORDS = 'words+written+into+the+address';
const LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';
const SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';
const NOT_ASKED_HERE = 'That sign-in took too long, or was not started in this browser. Please try again.';
const OLDER_KIND = 'That link is of a kind this site no longer takes. Sign in, or ask for a new mail.';

async function setUp(page: Page, options: AuthServiceOptions = KNOWN) {
  await keepToThisMachine(page);
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  return stubAuthService(page, options);
}

/** The landing pages' own start-up has run: it has looked for a session. */
const settled = (page: Page) => page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));

/** Long enough for anything the page meant to do by itself to have been done. */
const aMoment = (page: Page) => page.waitForTimeout(1200);

/** Whose session the sign-in library holds on this device, or null. */
async function signedInAs(page: Page): Promise<string | null> {
  return page.evaluate(
    key => JSON.parse(localStorage.getItem(key) || 'null')?.user?.email ?? null,
    await sessionStorageKey(page));
}

/** Nothing of a sign-in is left on the address, nor the value an answer brings back. */
function expectACleanAddress(page: Page) {
  const here = new URL(page.url());
  expect(here.hash).toBe('');
  expect([...here.searchParams.keys()].filter(name => /token|error|expires|signin/.test(name))).toEqual([]);
}

/**
 * Addresses that change nothing for a visitor who is signed in. Each is what
 * follows the page's own address and query.
 */
const CHANGE_NOTHING: [string, string, string][] = [
  ['carries another account\'s session', '#', THEIRS],
  ['carries another account\'s session in its query', '&', THEIRS],
  ['carries another account\'s session as a password reset', '#', `${THEIRS}&type=recovery`],
  ['carries a session the service never made, as a password reset', '#', `${NEVER_MADE}&type=recovery`],
  ['only says it is a password reset', '#', 'type=recovery'],
  ['says it is a reset that failed', '#', `error_description=${WORDS}&type=recovery`],
];

test.describe('The landing page, with somebody signed in already', () => {
  for (const [what, sign, rest] of CHANGE_NOTHING) {
    test(`an address that ${what} changes nothing`, async ({ page }) => {
      await setUp(page);
      await signedInAlready(page, SAM);
      const ready = settled(page);
      await page.goto(`/landing/?reset=true${sign}${rest}`);
      await ready;
      // The ordinary signed-in page: no form for a new password, and nothing opened.
      await expect(page.locator('#loginBtn')).toHaveText('My Account');
      await aMoment(page);
      await expect(page.locator('#newPasswordForm')).toBeHidden();
      await expect(page.locator('#authModal')).toBeHidden();
      expect(await signedInAs(page)).toBe(SAM);
      // The account on screen is theirs as well, and its own way to a new
      // password still asks for the current one.
      await page.click('#loginBtn');
      await expect(page.locator('#loggedInContainer')).toBeVisible();
      await expect(page.locator('#userEmail')).toHaveText(SAM);
      await expect(page.locator('#newPasswordForm')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
      if (rest !== 'type=recovery') expectACleanAddress(page);
    });
  }
});

test.describe('The landing page, with nobody signed in', () => {
  for (const [what, fragment, sentence] of [
    ['a session nobody here asked for', THEIRS, NOT_ASKED_HERE],
    ['a session the service never made', NEVER_MADE, NOT_ASKED_HERE],
    ['a password reset of the older kind', `${THEIRS}&type=recovery`, OLDER_KIND],
    ['a link that has run out', `error=access_denied&error_code=otp_expired&error_description=${WORDS}`, LINK_RAN_OUT],
    ['any other failure', `error=${WORDS}&error_description=${WORDS}`, SIGN_IN_NOT_FINISHED],
  ]) {
    test(`${what} signs nobody in and is told in the site's own sentence`, async ({ page }) => {
      await setUp(page);
      await page.goto(`/landing/?reset=true#${fragment}`);
      await expect(page.locator('#authModal')).toBeVisible();
      await expect(page.locator('#authMessage')).toHaveText(sentence);
      await aMoment(page);
      await expect(page.locator('#signinForm')).toBeVisible();
      await expect(page.locator('#newPasswordForm')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
      expect(await signedInAs(page)).toBeNull();
      // Off the address, so a reload does not say it again.
      expectACleanAddress(page);
    });
  }
});

test.describe('The app, with somebody signed in already', () => {
  for (const [what, sign, rest] of CHANGE_NOTHING) {
    test(`an address that ${what} changes nothing`, async ({ page }) => {
      await setUp(page);
      await signedInAlready(page, SAM);
      await page.goto(`/?${API}${sign}${rest}`);
      await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
      await aMoment(page);
      expect(await signedInAs(page)).toBe(SAM);
      expect(await page.evaluate(() => (window as any).breakside.auth.getCurrentUser()?.email)).toBe(SAM);
      await expect(page.locator('#changePasswordDialog')).toBeHidden();
      // Nobody has just signed in, so there is nothing to greet them with.
      await expect(page.locator('#pwaInstallModal')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
      if (rest !== 'type=recovery') expectACleanAddress(page);
    });
  }
});

test.describe('The app, with nobody signed in', () => {
  for (const [what, sign, rest, sentence] of [
    ['a session nobody here asked for', '#', THEIRS, NOT_ASKED_HERE],
    ['a session nobody here asked for, in the query', '&', THEIRS, NOT_ASKED_HERE],
    ['a password reset of the older kind', '#', `${THEIRS}&type=recovery`, OLDER_KIND],
    ['a link that has run out', '#', `error=access_denied&error_code=otp_expired&error_description=${WORDS}`, LINK_RAN_OUT],
    ['any other failure', '#', `error_description=${WORDS}`, SIGN_IN_NOT_FINISHED],
  ]) {
    test(`${what} signs nobody in and is told in the site's own sentence`, async ({ page }) => {
      await setUp(page);
      await page.goto(`/?${API}${sign}${rest}`);
      await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
      await expect(page.locator('#authError')).toHaveText(sentence);
      await aMoment(page);
      await expect(page.locator('#authScreen')).toBeVisible();
      await expect(page.locator('#changePasswordDialog')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
      expect(await signedInAs(page)).toBeNull();
      expectACleanAddress(page);
    });
  }
});

test.describe('The invite page and the confirm page', () => {
  /** The API's two answers for an invite, and a record of every request to join. */
  async function stubInvite(page: Page) {
    const joined: string[] = [];
    const answer = (body: unknown) => ({
      status: 200,
      contentType: 'application/json',
      headers: { 'access-control-allow-origin': '*' },
      body: JSON.stringify(body),
    });
    await page.route('**/api/invites/*/info', route => route.fulfill(
      answer({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null })));
    await page.route('**/api/invites/*/redeem', (route) => {
      joined.push(route.request().headers()['authorization'] || '');
      return route.fulfill(answer({ team: { name: 'Sample Team' }, membership: { role: 'viewer' } }));
    });
    return joined;
  }

  test('an invite whose address carries another account\'s session joins, if at all, as the one who is signed in', async ({ page }) => {
    await setUp(page);
    const joined = await stubInvite(page);
    await signedInAlready(page, SAM);
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}#${THEIRS}`);
    await ready;
    await expect(page.locator('#joinSection')).toBeVisible();
    await expect(page.locator('#userEmailDisplay')).toHaveText(SAM);
    await aMoment(page);
    expect(await signedInAs(page)).toBe(SAM);
    expect(joined).toEqual([]);
    expectACleanAddress(page);

    await page.click('#joinTeamBtn');
    await expect(page.locator('#successState')).toBeVisible();
    expect(joined).toEqual([`Bearer ${tokenOf(SAM)}`]);
  });

  test('the same with nobody signed in: the forms, the reason in view, and the invite kept', async ({ page }) => {
    // A phone: the reason stands below the forms, and those below the invite.
    await page.setViewportSize({ width: 375, height: 667 });
    await setUp(page);
    const joined = await stubInvite(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}#${THEIRS}`);
    await expect(page.locator('#authMessage')).toHaveText(NOT_ASKED_HERE);
    await expect(page.locator('#authMessage')).toBeInViewport({ ratio: 1 });
    await expect(page.locator('#invitePreview')).toBeVisible();
    await expect(page.locator('#joinSection')).toBeHidden();
    await aMoment(page);
    expect(await signedInAs(page)).toBeNull();
    expect(joined).toEqual([]);
    expectACleanAddress(page);
    expect(new URL(page.url()).searchParams.get('code')).toBe('ABCD1234');
  });

  test('the confirm page takes no session from its address', async ({ page }) => {
    await setUp(page);
    await signedInAlready(page, SAM);
    await page.goto(`/landing/confirm.html#${THEIRS}`);
    await expect(page.locator('#nothingState')).toBeVisible();
    await aMoment(page);
    expect(await signedInAs(page)).toBe(SAM);
  });
});

test.describe('A sign-in with Google that was started here', () => {
  /** The note the button leaves for the load that comes back. */
  const note = (page: Page) => page.evaluate(() => localStorage.getItem('breakside_signin_started'));

  async function backInTheAppAsSam(page: Page) {
    await page.waitForURL(url => url.pathname === '/', { timeout: 10_000 });
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    expect(await signedInAs(page)).toBe(SAM);
    // Someone who has just signed in is shown how to install the app.
    await expect(page.locator('#pwaInstallModal')).toBeVisible();
    expectACleanAddress(page);
    expect(await note(page)).toBeNull();
  }

  test('from the landing page: back in the app, signed in; and the next address with a session is not taken', async ({ page }) => {
    await setUp(page, { ...KNOWN, google: SAM });
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');
    await backInTheAppAsSam(page);

    // One press, one answer.
    await page.goto(`/?${API}#${THEIRS}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await aMoment(page);
    expect(await signedInAs(page)).toBe(SAM);
  });

  test('from the app\'s own sign-in screen: back in the app, signed in', async ({ page }) => {
    await setUp(page, { ...KNOWN, google: SAM });
    await openAppSignInScreen(page);
    await page.click('#googleSignInBtn');
    await backInTheAppAsSam(page);
  });

  test('comes off the address before the sign-in service has said whose session it is', async ({ page }) => {
    // That answer can take long on a bad connection, and may never come.
    await setUp(page, { ...KNOWN, google: SAM });
    let answer = () => {};
    const answered = new Promise<void>((resolve) => { answer = resolve; });
    await page.route(/\/auth\/v1\/user$/, async (route) => { await answered; await route.fallback(); });
    await openLandingPage(page);
    await page.click('#loginBtn');
    const asked = page.waitForRequest(/\/auth\/v1\/user$/);
    await page.click('#googleSignInBtn');
    await asked;
    const address = new URL(await page.evaluate(() => window.location.href));
    expect(address.pathname + address.search + address.hash).toBe('/');

    answer();
    await backInTheAppAsSam(page);
  });

  test('and given up there: another account\'s session in an address is still not taken', async ({ page }) => {
    await setUp(page);
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');
    await page.waitForURL(/\/auth\/v1\/authorize/);
    await page.goBack();
    // The sign-in is still open, for the answer that names its value and for no other.
    expect(await note(page)).not.toBeNull();
    for (const value of ['', '&signin=', '&signin=0123456789abcdef0123456789abcdef']) {
      await page.goto(`/?${API}${value}#${THEIRS}`);
      await expect(page.locator('#authError')).toHaveText(NOT_ASKED_HERE, { timeout: 10_000 });
      expect(await signedInAs(page)).toBeNull();
      expectACleanAddress(page);
      expect(await note(page)).not.toBeNull();
    }
  });

  test('and given up for a password: the account stays the one that signed in', async ({ page }) => {
    await setUp(page, { ...KNOWN, accept: ['correct horse battery'] });
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');
    await page.waitForURL(/\/auth\/v1\/authorize/);
    await signInInThisTab(page, SAM, 'correct horse battery');

    await page.goto(`/?${API}#${THEIRS}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await aMoment(page);
    expect(await signedInAs(page)).toBe(SAM);
    expect(await page.evaluate(() => (window as any).breakside.auth.getCurrentUser()?.email)).toBe(SAM);
    expectACleanAddress(page);
  });

  test('and left with the Back button: the app\'s own sign-in screen works again', async ({ page }) => {
    await setUp(page);
    await openAppSignInScreen(page);
    // The browser has been told to leave for Google and has not left yet: the
    // page is still there, waiting.
    await page.evaluate(() => { (window as any).breakside.auth.signInWithGoogle = async () => ({ error: null }); });
    const google = page.locator('#googleSignInBtn');
    await google.click();
    await expect(google).toHaveText('Loading...');
    await expect(google).toBeDisabled();
    // A browser may bring the page back as it was left, buttons and all. The
    // one these tests run in always loads it anew, so it is told so.
    await page.evaluate(() => { window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); });
    await expect(google).toHaveText('Continue with Google');
    await expect(google.locator('svg')).toBeVisible();
    await expect(google).toBeEnabled();
    await expect(page.locator('#loginForm button[type="submit"]')).toBeEnabled();
  });

  test('that the visitor did not go through with is told so, and ends there', async ({ page }) => {
    await setUp(page, { ...KNOWN, googleSaysNo: true });
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');
    await page.waitForURL(url => url.pathname === '/', { timeout: 10_000 });
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#authError')).toHaveText(SIGN_IN_NOT_FINISHED);
    await expect(page.locator('body')).not.toContainText('written into the address');
    expectACleanAddress(page);
    expect(await note(page)).toBeNull();

    // It is over: an address that brings a session a moment later is not its answer.
    await page.goto(`/?${API}#${THEIRS}`);
    await expect(page.locator('#authError')).toHaveText(NOT_ASKED_HERE, { timeout: 10_000 });
    expect(await signedInAs(page)).toBeNull();
  });

  test('whose session the service does not stand behind is told so', async ({ page }) => {
    await setUp(page, { knownTokens: [], google: SAM });
    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.click('#googleSignInBtn');
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#authError')).toHaveText(SIGN_IN_NOT_FINISHED);
    expect(await signedInAs(page)).toBeNull();
    expectACleanAddress(page);
  });
});
