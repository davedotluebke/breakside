/**
 * The sign-in check
 *
 * A password sign-in, a sign-up and a request for a reset link can each carry
 * a token from a Cloudflare Turnstile widget, for a Supabase project that has
 * its challenge switch on. auth/captcha.js (landing/captcha.js on the landing
 * pages) gets the token; tests/unit/captcha.test.mjs covers that file on its
 * own. This spec is the page side: which requests carry a token, and what the
 * forms do when there is none.
 *
 *   - With no site key configured the check does nothing: the requests are
 *     what they always were and Cloudflare is never contacted. That is how
 *     the app ships before the switch is turned on.
 *   - With a site key, every request the switch covers carries a fresh token.
 *   - The check is never in the way: with no token to be had the request
 *     still goes out, and if the service refuses it the form says so in
 *     plain words.
 *
 * Both states are set by the spec itself (the served config files are
 * rewritten on the way to the page), so it does not depend on which one is
 * committed. The widget and the sign-in service are stand-ins; nothing here
 * leaves the machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { AuthCall, callsTo, keepToThisMachine, sampleUser, stubAuthService, tokenOf } from '../helpers/authService';
import { openAppSignInScreen, openJoinPage, openLandingPage, typeInto } from '../helpers/authPages';

/** Cloudflare's published test key; any non-empty value would do here. */
const SITE_KEY = '1x00000000000000000000AA';
const CHALLENGE_HOST = 'challenges.cloudflare.com';
const CHALLENGE_SCRIPT = `https://${CHALLENGE_HOST}/turnstile/v0/api.js?render=explicit`;

const PLAIN_WORDS = /security check for this form did not go through/i;

/**
 * What a form says after a request for a reset link. The sign-in service
 * answers such a request the same way whether or not the address has an
 * account, so the form cannot say that a mail went out.
 */
const RESET_ASKED = 'If this email is associated with a Breakside account, a password reset email has been sent.';

/**
 * Serve the two config files with this site key ('' for none), whatever the
 * committed value is.
 */
async function configureSiteKey(page: Page, key: string) {
  const files: [string, RegExp, string][] = [
    ['/auth/config.js', /const BREAKSIDE_TURNSTILE_SITE_KEY = '[^']*';/, `const BREAKSIDE_TURNSTILE_SITE_KEY = '${key}';`],
    ['/landing/supabaseInit.js', /const TURNSTILE_SITE_KEY = '[^']*';/, `const TURNSTILE_SITE_KEY = '${key}';`],
  ];
  for (const [path, declared, replacement] of files) {
    const source = await (await page.request.get(path)).text();
    expect(source, `${path} declares the site key`).toMatch(declared);
    await page.route(`**${path}`, route => route.fulfill({
      status: 200,
      contentType: 'text/javascript; charset=utf-8',
      body: source.replace(declared, replacement),
    }));
  }
}

/**
 * A stand-in for Cloudflare's script. It keeps a record on the page
 * (`window.__check`) and answers each run by the mode it was started in:
 * 'pass' hands out stub-token-1, -2, …; 'error' reports a failed challenge;
 * 'interactive' puts a frame on the page, says it wants the person, and
 * hands out a token only when the test "ticks" it (`window.__check.tick()`).
 * In mode 'blocked' the script cannot be fetched at all.
 * Returns the list of requests the page made to Cloudflare's host.
 */
type ChallengeMode = 'pass' | 'error' | 'interactive' | 'blocked';

async function stubChallenge(page: Page, mode: ChallengeMode = 'pass'): Promise<string[]> {
  const requested: string[] = [];
  page.on('request', (request) => {
    if (new URL(request.url()).hostname === CHALLENGE_HOST) requested.push(request.url());
  });
  await page.addInitScript((startMode) => {
    (window as any).__check = { mode: startMode, loads: 0, calls: [], issued: 0 };
  }, mode);
  const script = `(() => {
    const state = window.__check;
    state.loads += 1;
    window.turnstile = {
      render(element, params) {
        state.calls.push('render');
        state.params = params;
        state.sitekey = params.sitekey;
        if (state.mode === 'interactive') {
          // As the real widget is built: an element of its own inside the
          // one it is given, with its frame in a closed shadow tree, where
          // the page's script cannot reach it.
          const host = document.createElement('div');
          host.id = 'stand-in-widget';
          const frame = document.createElement('iframe');
          frame.title = 'stand-in challenge';
          frame.style.cssText = 'display: block; width: 300px; height: 65px; border: 0;';
          host.attachShadow({ mode: 'closed' }).appendChild(frame);
          element.appendChild(host);
          state.tick = () => params.callback('stub-token-' + (++state.issued));
        }
        return 'stub-widget';
      },
      reset() { state.calls.push('reset'); },
      execute() {
        state.calls.push('execute');
        setTimeout(() => {
          if (state.mode === 'pass') state.params.callback('stub-token-' + (++state.issued));
          if (state.mode === 'error') state.params['error-callback']('300030');
          if (state.mode === 'interactive') state.params['before-interactive-callback']();
        }, 0);
      },
    };
  })();`;
  await page.route(`https://${CHALLENGE_HOST}/**`, route => (mode === 'blocked'
    ? route.abort()
    : route.fulfill({ status: 200, contentType: 'text/javascript', body: script })));
  return requested;
}

const checkState = (page: Page) => page.evaluate(() => {
  const state = (window as any).__check || {};
  return {
    loads: state.loads || 0,
    calls: (state.calls || []) as string[],
    sitekey: state.sitekey as string | undefined,
  };
});

/** Wait for the next call to an endpoint and hand it back. */
async function nextCall(calls: AuthCall[], path: string, count: number): Promise<AuthCall> {
  await expect.poll(() => callsTo(calls, path).length, { message: `call ${count} to ${path}` }).toBe(count);
  return callsTo(calls, path)[count - 1];
}

/** A signed-in app without an account: a session the stand-in service knows. */
async function openAppSignedIn(page: Page) {
  const config = await (await page.request.get('/auth/config.js')).text();
  const project = /https:\/\/([a-z0-9]+)\.supabase\.co/.exec(config)![1];
  await page.addInitScript(({ key, session }) => {
    try { localStorage.setItem(key, JSON.stringify(session)); } catch { /* about:blank */ }
  }, {
    key: `sb-${project}-auth-token`,
    session: {
      access_token: 'stub-access-token',
      refresh_token: 'stub-refresh-token',
      token_type: 'bearer',
      expires_in: 3600,
      expires_at: Math.floor(Date.now() / 1000) + 3600,
      user: sampleUser('sam@example.org'),
    },
  });
  await page.route('http://localhost:8000/**', route => route.abort());
  await page.goto(`/?api=${encodeURIComponent(BACKEND_URL)}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

/** The landing page showing its signed-in view, with the save stood in for. */
async function openLandingSignedIn(page: Page) {
  await openLandingPage(page);
  await page.evaluate(`
    supabaseClient.auth.updateUser = async () => ({ data: { user: { email: 'sam@example.org' } }, error: null });
    updateUIForUser({ email: 'sam@example.org', identities: [{ provider: 'email' }] });
    openAuthModal();
  `);
}

async function setUp(page: Page, options: {
  key: string;
  mode?: ChallengeMode;
  accept?: string[];
  requireToken?: boolean;
}) {
  await keepToThisMachine(page);
  const calls = await stubAuthService(page, { accept: options.accept, requireToken: options.requireToken });
  await configureSiteKey(page, options.key);
  const cloudflare = await stubChallenge(page, options.mode || 'pass');
  return { calls, cloudflare };
}

// ── the forms, one action each ──────────────────────────────────────────

const app = {
  async signIn(page: Page) {
    await page.fill('#loginEmail', 'sam@example.org');
    await page.fill('#loginPassword', 'a-password');
    await page.click('#loginForm button[type="submit"]');
  },
  async signUp(page: Page) {
    await page.click('#showSignupBtn');
    await page.fill('#signupName', 'Sam Sample');
    await page.fill('#signupEmail', 'sam@example.org');
    await typeInto(page, '#signupPassword', 'eight-88');
    await typeInto(page, '#signupConfirmPassword', 'eight-88');
    await page.click('#signupForm button[type="submit"]');
  },
  async askForResetLink(page: Page) {
    await page.click('#showLoginBtn');
    await page.click('#showResetBtn');
    await page.fill('#resetEmail', 'sam@example.org');
    await page.click('#resetPasswordForm button[type="submit"]');
  },
};

const landing = {
  async signIn(page: Page) {
    await page.click('#loginBtn');
    await page.fill('#signinEmail', 'sam@example.org');
    await page.fill('#signinPassword', 'a-password');
    await page.click('#signinForm button[type="submit"]');
  },
  async signUp(page: Page) {
    await page.click('.auth-tab[data-tab="signup"]');
    await page.fill('#signupName', 'Sam Sample');
    await page.fill('#signupEmail', 'sam@example.org');
    await typeInto(page, '#signupPassword', 'eight-88');
    await typeInto(page, '#signupPasswordConfirm', 'eight-88');
    await page.click('#signupForm button[type="submit"]');
  },
  async askForResetLink(page: Page) {
    await page.click('.auth-tab[data-tab="signin"]');
    await page.click('#forgotPasswordBtn');
    await page.fill('#resetEmail', 'sam@example.org');
    await page.click('#resetForm button[type="submit"]');
  },
  async changePassword(page: Page) {
    await page.click('#changePasswordLink');
    await typeInto(page, '#currentPassword', 'old-1');
    await typeInto(page, '#changeNewPassword', 'eight-88');
    await typeInto(page, '#changeNewPasswordConfirm', 'eight-88');
    await page.click('#changePasswordForm button[type="submit"]');
  },
};

const joinPage = {
  async signIn(page: Page) {
    await page.fill('#signinEmail', 'sam@example.org');
    await page.fill('#signinPassword', 'a-password');
    await page.click('#signinForm button[type="submit"]');
  },
  async signUp(page: Page) {
    await page.click('.auth-tab[data-tab="signup"]');
    await page.fill('#signupEmail', 'sam@example.org');
    await typeInto(page, '#signupPassword', 'eight-88');
    await typeInto(page, '#signupPasswordConfirm', 'eight-88');
    await page.click('#signupForm button[type="submit"]');
  },
};

// ── with no site key ────────────────────────────────────────────────────

test.describe('sign-in check, with no site key', () => {
  test('the app sends what it always sent and never contacts Cloudflare', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: '' });
    await openAppSignInScreen(page);

    await app.signIn(page);
    const signIn = await nextCall(calls, '/token', 1);
    expect(signIn.body).toEqual({ email: 'sam@example.org', password: 'a-password', gotrue_meta_security: {} });
    await expect(page.locator('#authError')).toHaveText('Invalid login credentials');

    await app.signUp(page);
    const signUp = await nextCall(calls, '/signup', 1);
    expect(signUp.body).toEqual({
      email: 'sam@example.org',
      password: 'eight-88',
      data: { full_name: 'Sam Sample' },
      gotrue_meta_security: {},
      code_challenge: null,
      code_challenge_method: null,
    });

    await app.askForResetLink(page);
    const reset = await nextCall(calls, '/recover', 1);
    expect(reset.body.email).toBe('sam@example.org');
    expect(reset.body.gotrue_meta_security).toEqual({});
    await expect(page.locator('#authSuccess')).toHaveText(RESET_ASKED);

    expect(cloudflare).toEqual([]);
    expect(await checkState(page)).toEqual({ loads: 0, calls: [], sitekey: undefined });
    await expect(page.locator('#signInCheck')).toHaveCount(0);
  });

  test('a page with no site key, refused for want of a token, says it is out of date', async ({ page }) => {
    // The check has been switched on at the sign-in service, and this page
    // is one from before the key was configured (an open tab, an installed
    // app that has not updated yet). No check of connections or content
    // blockers will help; a reload brings the page that has the key.
    const OUT_OF_DATE = /This page is out of date and cannot run the security check for this form\. Reload it and try again\./;
    const { calls, cloudflare } = await setUp(page, { key: '', requireToken: true });

    await openAppSignInScreen(page);
    await app.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    await expect(page.locator('#authError')).toHaveText(OUT_OF_DATE);

    await openLandingPage(page);
    await landing.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 2))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(OUT_OF_DATE);

    await openJoinPage(page);
    await joinPage.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 3))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(OUT_OF_DATE);

    expect(cloudflare).toEqual([]);
  });

  test('the app\'s change-password dialog sends what it always sent', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: '', accept: ['old-1'] });
    await openAppSignedIn(page);

    await page.click('[data-app-action="change-password"]');
    await typeInto(page, '#changePasswordCurrent', 'old-1');
    await typeInto(page, '#changePasswordNew', 'eight-88');
    await typeInto(page, '#changePasswordConfirm', 'eight-88');
    await page.click('#changePasswordSubmitBtn');
    const check = await nextCall(calls, '/token', 1);
    expect(check.body).toEqual({ email: 'sam@example.org', password: 'old-1' });
    await expect(page.locator('#changePasswordDone')).toContainText('Your password has been changed');

    expect(cloudflare).toEqual([]);
    await expect(page.locator('#signInCheck')).toHaveCount(0);
  });

  test('the landing page sends what it always sent and never contacts Cloudflare', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: '', accept: ['old-1'] });
    await openLandingPage(page);

    await landing.signIn(page);
    const signIn = await nextCall(calls, '/token', 1);
    expect(signIn.body).toEqual({ email: 'sam@example.org', password: 'a-password', gotrue_meta_security: {} });

    await landing.signUp(page);
    const signUp = await nextCall(calls, '/signup', 1);
    expect(signUp.body.gotrue_meta_security).toEqual({});
    expect(signUp.body.data).toEqual({ full_name: 'Sam Sample' });

    await landing.askForResetLink(page);
    const reset = await nextCall(calls, '/recover', 1);
    expect(reset.body.gotrue_meta_security).toEqual({});
    await expect(page.locator('#authMessage')).toHaveText(RESET_ASKED);

    await openLandingSignedIn(page);
    await landing.changePassword(page);
    const check = await nextCall(calls, '/token', 2);
    expect(check.body).toEqual({ email: 'sam@example.org', password: 'old-1' });
    await expect(page.locator('#accountMessage')).toContainText('Your password has been changed');

    expect(cloudflare).toEqual([]);
    expect((await checkState(page)).loads).toBe(0);
    await expect(page.locator('#signInCheck')).toHaveCount(0);
  });

  test('the join page sends what it always sent and never contacts Cloudflare', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: '' });
    await openJoinPage(page);

    await joinPage.signIn(page);
    const signIn = await nextCall(calls, '/token', 1);
    expect(signIn.body).toEqual({ email: 'sam@example.org', password: 'a-password', gotrue_meta_security: {} });

    await joinPage.signUp(page);
    const signUp = await nextCall(calls, '/signup', 1);
    expect(signUp.body.gotrue_meta_security).toEqual({});

    expect(cloudflare).toEqual([]);
    expect((await checkState(page)).loads).toBe(0);
    await expect(page.locator('#signInCheck')).toHaveCount(0);
  });
});

// ── with a site key ─────────────────────────────────────────────────────

test.describe('sign-in check, with a site key', () => {
  test('in the app, sign-in, sign-up and a reset request each carry a fresh token', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: SITE_KEY });
    await openAppSignInScreen(page);

    // The screen coming up gets the widget ready; nothing has run yet.
    await expect.poll(async () => (await checkState(page)).calls).toEqual(['render']);

    await app.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBe('stub-token-1');
    // The service's own answer is shown as before.
    await expect(page.locator('#authError')).toHaveText('Invalid login credentials');

    await app.signUp(page);
    const signUp = await nextCall(calls, '/signup', 1);
    expect(tokenOf(signUp)).toBe('stub-token-2');
    expect(signUp.body.data).toEqual({ full_name: 'Sam Sample' });

    await app.askForResetLink(page);
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBe('stub-token-3');

    // One script from the one address, one widget, a new run per request,
    // and the widget put away again after each.
    expect(cloudflare).toEqual([CHALLENGE_SCRIPT]);
    await expect.poll(() => checkState(page)).toEqual({
      loads: 1,
      calls: ['render', 'execute', 'reset', 'execute', 'reset', 'execute', 'reset'],
      sitekey: SITE_KEY,
    });
  });

  test('when the check wants a tick, the form says so, the focus goes to the panel, and the tick lets the request go', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, mode: 'interactive' });
    await openAppSignInScreen(page);
    await expect.poll(async () => (await checkState(page)).calls).toEqual(['render']);

    // At rest the caption is in the page and empty: a live region with
    // nothing to read out. (Text put into it later is what gets announced.)
    const caption = page.locator('#signInCheck [role="status"]');
    await expect(caption).toHaveAttribute('aria-live', 'polite');
    await expect(caption).toHaveText('');

    await page.fill('#loginEmail', 'sam@example.org');
    await page.fill('#loginPassword', 'a-password');
    // Sent from the password field, as on a phone: the field still has the
    // focus, and on a phone that means the keyboard is still up.
    await page.press('#loginPassword', 'Enter');

    await expect(caption).toHaveText('One more step: tick the box below to continue.');
    await expect(page.locator('#stand-in-widget')).toBeVisible();
    // The focus left the field (which closes the keyboard) for the panel:
    // a labelled group that holds the caption and the widget.
    const focus = () => page.evaluate(() => {
      const active = document.activeElement as HTMLElement | null;
      if (!active) return 'nothing';
      if (active.id) return `#${active.id}`;
      return `${active.getAttribute('role')} "${active.getAttribute('aria-label')}"${active.closest('#signInCheck') ? ' in the check' : ''}`;
    });
    expect(await focus()).toBe('group "Security check" in the check');
    // One Tab from there is the widget: its frame, which the page sees as
    // the element the widget drew.
    await page.keyboard.press('Tab');
    expect(await focus()).toBe('#stand-in-widget');
    // The request waits for the tick.
    expect(callsTo(calls, '/token')).toEqual([]);

    await page.evaluate(() => (window as any).__check.tick());
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBe('stub-token-1');
    await expect(caption).toHaveText('');
    // The focus is back in the field it was taken from.
    expect(await focus()).toBe('#loginPassword');
    await expect(page.locator('#authError')).toHaveText('Invalid login credentials');
  });

  test('in the app, the current-password check and the dialog\'s reset link carry one', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, accept: ['old-1'] });
    await openAppSignedIn(page);

    await page.click('[data-app-action="change-password"]');
    // Opening the dialog gets the widget ready.
    await expect.poll(async () => (await checkState(page)).calls).toEqual(['render']);

    await typeInto(page, '#changePasswordCurrent', 'old-1');
    await typeInto(page, '#changePasswordNew', 'eight-88');
    await typeInto(page, '#changePasswordConfirm', 'eight-88');
    await page.click('#changePasswordSubmitBtn');
    const check = await nextCall(calls, '/token', 1);
    expect(check.body).toEqual({
      email: 'sam@example.org',
      password: 'old-1',
      gotrue_meta_security: { captcha_token: 'stub-token-1' },
    });
    await expect(page.locator('#changePasswordDone')).toContainText('Your password has been changed');

    await page.click('#changePasswordDoneBtn');
    await page.click('[data-app-action="change-password"]');
    await page.click('#changePasswordForgotBtn');
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBe('stub-token-2');
    await expect(page.locator('#changePasswordForgotText')).toContainText('Reset link sent');
  });

  test('on the landing page, every such request carries a fresh token', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: SITE_KEY, accept: ['old-1'] });
    await openLandingPage(page);

    // Just reading the page contacts nobody.
    expect(cloudflare).toEqual([]);
    await page.click('#loginBtn');
    // The sign-in form coming up gets the widget ready.
    await expect.poll(async () => (await checkState(page)).calls).toEqual(['render']);
    await page.click('#closeAuthModal');

    await landing.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBe('stub-token-1');
    await expect(page.locator('#authMessage')).toHaveText('Invalid login credentials');

    await landing.signUp(page);
    expect(tokenOf(await nextCall(calls, '/signup', 1))).toBe('stub-token-2');

    await landing.askForResetLink(page);
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBe('stub-token-3');

    expect(cloudflare).toEqual([CHALLENGE_SCRIPT]);
    expect((await checkState(page)).sitekey).toBe(SITE_KEY);
  });

  test('on the landing page, the current-password check and its reset link carry one', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, accept: ['old-1'] });
    await openLandingSignedIn(page);

    await landing.changePassword(page);
    const check = await nextCall(calls, '/token', 1);
    expect(check.body).toEqual({
      email: 'sam@example.org',
      password: 'old-1',
      gotrue_meta_security: { captcha_token: 'stub-token-1' },
    });
    await expect(page.locator('#accountMessage')).toContainText('Your password has been changed');

    await page.click('#changePasswordLink');
    await page.click('#changePasswordForgotBtn');
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBe('stub-token-2');
    await expect(page.locator('#accountMessage')).toContainText('Reset link sent');
  });

  test('on the join page, sign-in and sign-up each carry a fresh token', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: SITE_KEY });
    await openJoinPage(page);

    // The invite showing its sign-in form gets the widget ready.
    await expect.poll(async () => (await checkState(page)).calls).toEqual(['render']);

    await joinPage.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBe('stub-token-1');

    await joinPage.signUp(page);
    expect(tokenOf(await nextCall(calls, '/signup', 1))).toBe('stub-token-2');

    expect(cloudflare).toEqual([CHALLENGE_SCRIPT]);
  });
});

// ── never in the way ────────────────────────────────────────────────────

test.describe('sign-in check, when no token can be had', () => {
  test('a failed challenge does not hold the app\'s request back, and a refusal is put in plain words', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, mode: 'error', requireToken: true });
    await openAppSignInScreen(page);

    await app.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    await expect(page.locator('#authError')).toHaveText(PLAIN_WORDS);

    await app.signUp(page);
    expect(tokenOf(await nextCall(calls, '/signup', 1))).toBeUndefined();
    await expect(page.locator('#authError')).toHaveText(PLAIN_WORDS);

    await app.askForResetLink(page);
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBeUndefined();
    await expect(page.locator('#authError')).toHaveText(PLAIN_WORDS);
  });

  test('the same in the app\'s change-password dialog', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, mode: 'error', accept: ['old-1'], requireToken: true });
    await openAppSignedIn(page);

    await page.click('[data-app-action="change-password"]');
    await typeInto(page, '#changePasswordCurrent', 'old-1');
    await typeInto(page, '#changePasswordNew', 'eight-88');
    await typeInto(page, '#changePasswordConfirm', 'eight-88');
    await page.click('#changePasswordSubmitBtn');
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    // Not "that current password is incorrect": the password was never looked at.
    await expect(page.locator('#changePasswordError')).toHaveText(PLAIN_WORDS);

    await page.click('#changePasswordForgotBtn');
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBeUndefined();
    await expect(page.locator('#changePasswordError')).toHaveText(PLAIN_WORDS);
  });

  test('the same on the landing page', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, mode: 'error', accept: ['old-1'], requireToken: true });
    await openLandingPage(page);

    await landing.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(PLAIN_WORDS);

    await landing.signUp(page);
    expect(tokenOf(await nextCall(calls, '/signup', 1))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(PLAIN_WORDS);

    await landing.askForResetLink(page);
    expect(tokenOf(await nextCall(calls, '/recover', 1))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(PLAIN_WORDS);

    await openLandingSignedIn(page);
    await landing.changePassword(page);
    expect(tokenOf(await nextCall(calls, '/token', 2))).toBeUndefined();
    // Not "that current password is incorrect": the password was never looked at.
    await expect(page.locator('#accountMessage')).toHaveText(PLAIN_WORDS);

    await page.click('#changePasswordForgotBtn');
    expect(tokenOf(await nextCall(calls, '/recover', 2))).toBeUndefined();
    await expect(page.locator('#accountMessage')).toHaveText(PLAIN_WORDS);
  });

  test('the same on the join page', async ({ page }) => {
    const { calls } = await setUp(page, { key: SITE_KEY, mode: 'error', requireToken: true });
    await openJoinPage(page);

    await joinPage.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(PLAIN_WORDS);

    await joinPage.signUp(page);
    expect(tokenOf(await nextCall(calls, '/signup', 1))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText(PLAIN_WORDS);
  });

  test('a script that cannot be fetched does not hold a request back', async ({ page }) => {
    const { calls, cloudflare } = await setUp(page, { key: SITE_KEY, mode: 'blocked' });

    await openAppSignInScreen(page);
    await app.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 1))).toBeUndefined();
    await expect(page.locator('#authError')).toHaveText('Invalid login credentials');

    await openLandingPage(page);
    await landing.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 2))).toBeUndefined();
    await expect(page.locator('#authMessage')).toHaveText('Invalid login credentials');

    await openJoinPage(page);
    await joinPage.signIn(page);
    expect(tokenOf(await nextCall(calls, '/token', 3))).toBeUndefined();

    // It was asked for, and only from the one address.
    expect(cloudflare.length).toBeGreaterThan(0);
    expect(new Set(cloudflare)).toEqual(new Set([CHALLENGE_SCRIPT]));
  });
});
