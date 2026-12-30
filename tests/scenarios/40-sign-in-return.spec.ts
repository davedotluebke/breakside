/**
 * What a sign-in link leaves in the address of the page it comes back to
 *
 * A sign-in with Google, and a link from a sign-in mail of the older kind,
 * come back to the landing page or to the app with their result in the
 * address: a session, tagged type=recovery when it is a password reset, or
 * the reason there is none. An address is text that anyone can write into a
 * link, so the pages hold to two rules (utils/signInReturn.js):
 *
 *   - The form that sets a new password WITHOUT asking for the current one
 *     opens for a reset the sign-in service stands behind: a session that
 *     came in the address with the tag and that the service confirmed. The
 *     tag alone, next to whoever is signed in already, opens nothing.
 *   - A failure is told in a sentence of the site's own. The words the
 *     address carries are never shown.
 *
 * tests/unit/signInReturn.test.mjs has the reader of the address, over a
 * table of addresses. This spec is the two pages in a browser. The sign-in
 * service is a stand-in (helpers/authService.ts) that knows which sessions
 * it made; nothing here leaves the machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { AuthServiceOptions, keepToThisMachine, stubAuthService } from '../helpers/authService';
import { signedInAlready } from '../helpers/authPages';

const API = `api=${encodeURIComponent(BACKEND_URL)}`;

/** The session signedInAlready() leaves on the device, and one a reset link carries. */
const SIGNED_IN = 'stub-access-token';
const RESET = 'reset-access-token';
/** The service made these two and no other. */
const KNOWN: AuthServiceOptions = { knownTokens: [SIGNED_IN, RESET] };

const sessionIn = (token: string) => `access_token=${token}&expires_in=3600&refresh_token=some-refresh-token&token_type=bearer`;

/** What an address can say without the service having said it. */
const WORDS = 'words+written+into+the+address';
const LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';
const SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';

async function setUp(page: Page, options: AuthServiceOptions = KNOWN) {
  await keepToThisMachine(page);
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  return stubAuthService(page, options);
}

/** The landing page's own start-up has run: it has looked for a session. */
const settled = (page: Page) => page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));

/** Long enough for anything the page meant to open by itself to have opened. */
const aMoment = (page: Page) => page.waitForTimeout(1200);

test.describe('The landing page, with somebody signed in already', () => {
  /** The ordinary signed-in page: no form for a new password, and nothing opened. */
  async function expectTheOrdinaryPage(page: Page) {
    await expect(page.locator('#loginBtn')).toHaveText('My Account');
    await aMoment(page);
    await expect(page.locator('#newPasswordForm')).toBeHidden();
    await expect(page.locator('#authModal')).toBeHidden();
    await expect(page.locator('#loginBtn')).toHaveText('My Account');
  }

  for (const [what, fragment] of [
    ['only says it is a password reset', '#type=recovery'],
    ['says it is a reset that failed', `#error_description=${WORDS}&type=recovery`],
    ['says it is a reset, with a session the service never made', `#${sessionIn('no-session-of-the-service')}&type=recovery`],
    ['says it is a reset, with half a session', '#access_token=no-session-of-the-service&type=recovery'],
  ]) {
    test(`an address that ${what} does not open the form for a new password`, async ({ page }) => {
      await setUp(page);
      await signedInAlready(page);
      const ready = settled(page);
      await page.goto(`/landing/?reset=true${fragment}`);
      await ready;
      await expectTheOrdinaryPage(page);
      // And the account's own way to a new password still asks for the current one.
      await page.click('#loginBtn');
      await expect(page.locator('#loggedInContainer')).toBeVisible();
      await expect(page.locator('#newPasswordForm')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
    });
  }

  test('a reset the service stands behind does open it, whoever was signed in', async ({ page }) => {
    await setUp(page);
    await signedInAlready(page);
    await page.goto(`/landing/?reset=true#${sessionIn(RESET)}&type=recovery`);
    await expect(page.locator('#newPasswordForm')).toBeVisible();
    await expect(page.locator('#authModal')).toBeVisible();
  });
});

test.describe('The landing page, with nobody signed in', () => {
  test('a reset the service stands behind opens the form for a new password', async ({ page }) => {
    await setUp(page);
    await page.goto(`/landing/?reset=true#${sessionIn(RESET)}&type=recovery`);
    await expect(page.locator('#newPasswordForm')).toBeVisible();
  });

  test('a session the service never made opens nothing, and signs nobody in', async ({ page }) => {
    await setUp(page);
    const ready = settled(page);
    await page.goto(`/landing/?reset=true#${sessionIn('no-session-of-the-service')}&type=recovery`);
    await ready;
    await aMoment(page);
    await expect(page.locator('#newPasswordForm')).toBeHidden();
    await expect(page.locator('#loginBtn')).not.toHaveText('My Account');
  });

  test('a link that has run out is told in the site\'s own sentence', async ({ page }) => {
    await setUp(page);
    await page.goto(`/landing/?reset=true#error=access_denied&error_code=otp_expired&error_description=${WORDS}`);
    await expect(page.locator('#authModal')).toBeVisible();
    await expect(page.locator('#authMessage')).toHaveText(LINK_RAN_OUT);
    await expect(page.locator('body')).not.toContainText('written into the address');
    // The failure is off the address, so a reload does not say it again.
    expect(new URL(page.url()).hash).toBe('');
  });

  test('any other failure gets the one sentence for the rest, whatever the address says', async ({ page }) => {
    await setUp(page);
    await page.goto(`/landing/#error=${WORDS}&error_description=${WORDS}`);
    await expect(page.locator('#authModal')).toBeVisible();
    await expect(page.locator('#authMessage')).toHaveText(SIGN_IN_NOT_FINISHED);
    await expect(page.locator('body')).not.toContainText('written into the address');
  });
});

test.describe('The app, with somebody signed in already', () => {
  for (const [what, fragment] of [
    ['says it is a reset that failed', `#error_description=${WORDS}&type=recovery`],
    ['says it is a reset, with a session the service never made', `#${sessionIn('no-session-of-the-service')}&type=recovery`],
    ['says it is a reset, with half a session', '#access_token=no-session-of-the-service&type=recovery'],
  ]) {
    test(`an address that ${what} does not open the dialog for a new password`, async ({ page }) => {
      await setUp(page);
      await signedInAlready(page);
      await page.goto(`/?${API}${fragment}`);
      await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
      await aMoment(page);
      await expect(page.locator('#changePasswordDialog')).toBeHidden();
      await expect(page.locator('body')).not.toContainText('written into the address');
    });
  }

  test('a reset the service stands behind does open it', async ({ page }) => {
    await setUp(page);
    await signedInAlready(page);
    await page.goto(`/?${API}#${sessionIn(RESET)}&type=recovery`);
    await expect(page.locator('#changePasswordDialog')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#changePasswordTitle')).toHaveText('Set a new password');
    // That dialog is the one that does not ask for the current password.
    await expect(page.locator('#changePasswordCurrent')).toBeHidden();
  });
});

test.describe('The app, with nobody signed in', () => {
  test('a link that has run out is told in the site\'s own sentence, on the app\'s sign-in screen', async ({ page }) => {
    await setUp(page);
    await page.goto(`/?${API}#error=access_denied&error_code=otp_expired&error_description=${WORDS}`);
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#authError')).toHaveText(LINK_RAN_OUT);
    await expect(page.locator('body')).not.toContainText('written into the address');
  });

  test('any other failure gets the one sentence for the rest', async ({ page }) => {
    await setUp(page);
    await page.goto(`/?${API}#error_description=${WORDS}`);
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#authError')).toHaveText(SIGN_IN_NOT_FINISHED);
    await expect(page.locator('body')).not.toContainText('written into the address');
  });
});
