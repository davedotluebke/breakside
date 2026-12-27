/**
 * A new password needs eight characters
 *
 * Every form that sets a password refuses a shorter one before anything is
 * sent, and says how long it has to be: sign-up in the app, on the landing
 * page and on the join page; the form a reset link opens; and both
 * change-password forms. A form that only asks for a password that already
 * exists (sign-in, "current password") has no minimum, so an account made
 * under an older rule still signs in.
 *
 * auth/passwordRules.js has the number. tests/unit/passwordRules.test.mjs
 * holds the markup and the landing pages' own copy of it to that number.
 *
 * The sign-in service is a stand-in (helpers/authService.ts); nothing here
 * leaves the machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { goToApp } from '../helpers/app';
import { AuthCall, callsTo, keepToThisMachine, stubAuthService } from '../helpers/authService';

const SEVEN = 'seven-7';
const EIGHT = 'eight-88';
/** A password from before the rule. */
const OLD_SHORT = 'old-1';

const HINT = 'At least 8 characters';
const TOO_SHORT = /at least 8 characters/i;

/** Type into a password field the way a person does, replacing what is there. */
async function typeInto(page: Page, selector: string, text: string) {
  const field = page.locator(selector);
  await field.fill('');
  await field.pressSequentially(text);
}

/** The app's own sign-in screen, which a failed sign-in link lands on. */
async function openAppSignInScreen(page: Page) {
  // Without an override a localhost page talks to port 8000; nothing from
  // this test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  await page.goto(`/?api=${encodeURIComponent(BACKEND_URL)}#error_description=Email+link+is+invalid+or+has+expired`);
  await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

/** The landing page, once its own start-up has settled the signed-out view. */
async function openLandingPage(page: Page) {
  const settled = page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));
  await page.goto('/landing/');
  await settled;
}

/**
 * One sign-up form, start to finish: a seven-character password sends
 * nothing, with the browser's own check and without it; eight characters go
 * through.
 */
async function expectSignUpMinimum(page: Page, calls: AuthCall[], form: {
  submit: string;
  password: string;
  confirm: string;
  message: string;
}) {
  const password = page.locator(form.password);
  await expect(password).toHaveAttribute('placeholder', HINT);

  await typeInto(page, form.password, SEVEN);
  await typeInto(page, form.confirm, SEVEN);
  await page.click(form.submit);
  // The browser stops the form itself.
  expect(await password.evaluate((el: HTMLInputElement) => el.validity.tooShort)).toBe(true);

  // A value the browser's check does not see (one a script filled in, say)
  // is stopped by the form's own script, which says why.
  await password.evaluate((el: HTMLInputElement) => el.removeAttribute('minlength'));
  await page.click(form.submit);
  await expect(page.locator(form.message)).toHaveText(TOO_SHORT);
  expect(callsTo(calls, '/signup')).toEqual([]);

  await typeInto(page, form.password, EIGHT);
  await typeInto(page, form.confirm, EIGHT);
  await page.click(form.submit);
  await expect.poll(() => callsTo(calls, '/signup').length).toBe(1);
  expect(callsTo(calls, '/signup')[0].body.password).toBe(EIGHT);
  await expect(page.locator(form.message)).not.toHaveText(TOO_SHORT);
}

test.describe('new passwords need eight characters', () => {
  test('sign-up in the app', async ({ page }) => {
    await keepToThisMachine(page);
    const calls = await stubAuthService(page);
    await openAppSignInScreen(page);

    await page.click('#showSignupBtn');
    await page.fill('#signupName', 'Sam Sample');
    await page.fill('#signupEmail', 'sam@example.org');
    await expectSignUpMinimum(page, calls, {
      submit: '#signupForm button[type="submit"]',
      password: '#signupPassword',
      confirm: '#signupConfirmPassword',
      message: '#authError',
    });
    await expect(page.locator('#authSuccess')).toContainText('Account created');
  });

  test('sign-up on the landing page', async ({ page }) => {
    await keepToThisMachine(page);
    const calls = await stubAuthService(page);
    await openLandingPage(page);

    await page.click('#getStartedBtn');
    await page.click('.auth-tab[data-tab="signup"]');
    await page.fill('#signupName', 'Sam Sample');
    await page.fill('#signupEmail', 'sam@example.org');
    await expectSignUpMinimum(page, calls, {
      submit: '#signupForm button[type="submit"]',
      password: '#signupPassword',
      confirm: '#signupPasswordConfirm',
      message: '#authMessage',
    });
    await expect(page.locator('#authMessage')).toContainText('Check your email');
  });

  test('sign-up on the join page', async ({ page }) => {
    await keepToThisMachine(page);
    const calls = await stubAuthService(page);
    await page.route('**/api/invites/ABCD1234/info', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: { 'access-control-allow-origin': '*' },
      body: JSON.stringify({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
    }));
    await page.goto(`/landing/join.html?code=ABCD1234&api=${encodeURIComponent(BACKEND_URL)}`);
    await expect(page.locator('#invitePreview')).toBeVisible();

    await page.click('.auth-tab[data-tab="signup"]');
    await page.fill('#signupEmail', 'sam@example.org');
    await expectSignUpMinimum(page, calls, {
      submit: '#signupForm button[type="submit"]',
      password: '#signupPassword',
      confirm: '#signupPasswordConfirm',
      message: '#authMessage',
    });
    await expect(page.locator('#authMessage')).toContainText('Check your email');
  });

  test('the form a reset link opens on the landing page', async ({ page }) => {
    await keepToThisMachine(page);
    await stubAuthService(page);
    await openLandingPage(page);

    // The link's session is what lets this form save; stand in for the save
    // itself and record what it is asked to store.
    await page.evaluate(`
      window.__saved = [];
      supabaseClient.auth.updateUser = async (attrs) => {
        window.__saved.push(attrs.password);
        return { data: { user: { email: 'sam@example.org' } }, error: null };
      };
      showNewPasswordForm();
    `);
    await expect(page.locator('#newPassword')).toHaveAttribute('placeholder', HINT);

    await typeInto(page, '#newPassword', SEVEN);
    await typeInto(page, '#newPasswordConfirm', SEVEN);
    await page.click('#newPasswordForm button[type="submit"]');
    await expect(page.locator('#authMessage')).toHaveText(TOO_SHORT);
    expect(await page.evaluate('window.__saved')).toEqual([]);

    await typeInto(page, '#newPassword', EIGHT);
    await typeInto(page, '#newPasswordConfirm', EIGHT);
    await page.click('#newPasswordForm button[type="submit"]');
    await expect(page.locator('#authMessage')).toContainText('Your new password is set');
    expect(await page.evaluate('window.__saved')).toEqual([EIGHT]);
  });

  test('change password on the landing page', async ({ page }) => {
    await keepToThisMachine(page);
    const calls = await stubAuthService(page, { accept: [OLD_SHORT] });
    await openLandingPage(page);

    await page.evaluate(`
      window.__saved = [];
      supabaseClient.auth.updateUser = async (attrs) => {
        window.__saved.push(attrs.password);
        return { data: { user: { email: 'sam@example.org' } }, error: null };
      };
      updateUIForUser({ email: 'sam@example.org', identities: [{ provider: 'email' }] });
      openAuthModal();
    `);
    await page.click('#changePasswordLink');
    await expect(page.locator('#changeNewPassword')).toHaveAttribute('placeholder', HINT);

    // The current password is whatever it is: it has no minimum.
    await typeInto(page, '#currentPassword', OLD_SHORT);
    await typeInto(page, '#changeNewPassword', SEVEN);
    await typeInto(page, '#changeNewPasswordConfirm', SEVEN);
    await page.click('#changePasswordForm button[type="submit"]');
    await expect(page.locator('#accountMessage')).toHaveText(TOO_SHORT);
    expect(callsTo(calls, '/token')).toEqual([]);
    expect(await page.evaluate('window.__saved')).toEqual([]);

    await typeInto(page, '#changeNewPassword', EIGHT);
    await typeInto(page, '#changeNewPasswordConfirm', EIGHT);
    await page.click('#changePasswordForm button[type="submit"]');
    await expect(page.locator('#accountMessage')).toContainText('Your password has been changed');
    expect(callsTo(calls, '/token').map(c => c.body.password)).toEqual([OLD_SHORT]);
    expect(await page.evaluate('window.__saved')).toEqual([EIGHT]);
  });

  test('change password in the app', async ({ page }) => {
    await goToApp(page);
    await page.evaluate(() => {
      const auth = (window as any).breakside.auth;
      (window as any).__checked = [];
      (window as any).__saved = [];
      auth.verifyCurrentPassword = async (password: string) => {
        (window as any).__checked.push(password);
        return { ok: true, error: null };
      };
      auth.updatePassword = async (password: string) => {
        (window as any).__saved.push(password);
        return { error: null, othersSignedOut: false };
      };
    });

    await page.click('[data-app-action="change-password"]');
    await expect(page.locator('#changePasswordDialog')).toBeVisible();
    await expect(page.locator('#changePasswordHint')).toHaveText(`${HINT}.`);

    await typeInto(page, '#changePasswordCurrent', OLD_SHORT);
    await typeInto(page, '#changePasswordNew', SEVEN);
    await typeInto(page, '#changePasswordConfirm', SEVEN);
    await page.click('#changePasswordSubmitBtn');
    await expect(page.locator('#changePasswordError')).toHaveText(TOO_SHORT);
    expect(await page.evaluate(() => (window as any).__checked)).toEqual([]);

    await typeInto(page, '#changePasswordNew', EIGHT);
    await typeInto(page, '#changePasswordConfirm', EIGHT);
    await page.click('#changePasswordSubmitBtn');
    await expect(page.locator('#changePasswordDone')).toContainText('Your password has been changed');
    expect(await page.evaluate(() => (window as any).__checked)).toEqual([OLD_SHORT]);
    expect(await page.evaluate(() => (window as any).__saved)).toEqual([EIGHT]);
  });

  test('signing in has no minimum', async ({ page }) => {
    await keepToThisMachine(page);
    const calls = await stubAuthService(page);

    await openLandingPage(page);
    await page.click('#loginBtn');
    await page.fill('#signinEmail', 'sam@example.org');
    await typeInto(page, '#signinPassword', OLD_SHORT);
    await page.click('#signinForm button[type="submit"]');
    await expect.poll(() => callsTo(calls, '/token').length).toBe(1);

    await openAppSignInScreen(page);
    await page.fill('#loginEmail', 'sam@example.org');
    await typeInto(page, '#loginPassword', OLD_SHORT);
    await page.click('#loginForm button[type="submit"]');
    await expect.poll(() => callsTo(calls, '/token').length).toBe(2);

    expect(callsTo(calls, '/token').map(c => c.body.password)).toEqual([OLD_SHORT, OLD_SHORT]);
  });
});
