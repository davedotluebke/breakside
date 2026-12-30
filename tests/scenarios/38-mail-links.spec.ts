/**
 * Links from sign-in mails
 *
 * A mail that asks its reader to confirm something (the address of a new
 * account, a password reset) carries a link to this site with the sign-in
 * service's one-time token in the fragment: …#token_hash=<hash>&type=<kind>
 * (docs/sign-in-mail-templates.md). It comes back to the page that asked for
 * the mail, and every such page sends it on to /landing/confirm.html.
 * tests/unit/mailLink.test.mjs runs the three scripts that do the sending,
 * and what the confirm page reads from an address, over tables of addresses.
 * This spec is the page itself, in a browser:
 *
 *   - Nothing is asked of the sign-in service until the button is pressed.
 *     A mail program that opens the link, and runs the page, uses nothing up.
 *   - The token is off the address by the time the page can be seen, and
 *     goes to one place: the body of the one request that finishes the link.
 *   - After the press the visitor is where they asked for the mail: a new
 *     account in the app, or back on the invite it was joining; a reset at
 *     the form for the new password.
 *   - A link the service refuses gets a plain sentence and a way to ask for
 *     a new mail; a press that never reached the service can be made again.
 *   - The older kind of link (…#access_token=…) is no longer taken: it
 *     signs nobody in and opens no form, and the page says so.
 *
 * The sign-in service is a stand-in (helpers/authService.ts); nothing here
 * leaves the machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL, FRONTEND_URL } from '../helpers/constants';
import { AuthCall, AuthServiceOptions, callsTo, keepToThisMachine, sampleUser, stubAuthService, tokenOf } from '../helpers/authService';
import { typeInto } from '../helpers/authPages';

/** A token hash as the sign-in service makes one: 56 hexadecimal digits. */
const TOKEN = '3f9a1c0b7e2d4a6895c1f0e3b2a7d4c6918e5f0a3b7c2d1e4f6a8b90';
const CONFIRM_PAGE = '/landing/confirm.html';
/** The test backend, as the pages are told of it. */
const API = `api=${encodeURIComponent(BACKEND_URL)}`;

const fragment = (type: string, token = TOKEN) => `#token_hash=${token}&type=${type}`;

/** The page's address as the browser has it: path, query and fragment. */
const addressOf = (page: Page) => page.evaluate(() => location.pathname + location.search + location.hash);

interface Sent {
  /** Method and address, without the fragment (which is never sent). */
  what: string;
  referer: string;
  body: string;
}

async function setUp(page: Page, options: AuthServiceOptions = {}) {
  await keepToThisMachine(page);
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  const calls = await stubAuthService(page, options);

  // Everything the page sends anywhere, and everything it says.
  const sent: Sent[] = [];
  page.on('request', (request) => {
    sent.push({
      what: `${request.method()} ${request.url().split('#')[0]}`,
      referer: request.headers()['referer'] || '',
      body: request.postData() || '',
    });
  });
  const said: string[] = [];
  page.on('console', message => said.push(message.text()));
  page.on('pageerror', error => said.push(String(error)));

  return { calls, sent, said };
}

/**
 * The token went to the request that finishes the link, in its body, and
 * nowhere else: no address, no Referer, no other request, no console line.
 */
function expectTokenKeptToTheVerifyCall({ sent, said }: { sent: Sent[]; said: string[] }) {
  for (const request of sent) {
    expect(request.what, 'an address that carries the token').not.toContain(TOKEN);
    expect(request.referer, `the Referer of ${request.what}`).not.toContain(TOKEN);
    if (request.body.includes(TOKEN)) {
      expect(request.what).toMatch(/^POST https:\/\/[^/]+\/auth\/v1\/verify$/);
    }
  }
  expect(said.filter(line => line.includes(TOKEN)), 'console lines that carry the token').toEqual([]);
}

/** Open a link and wait for the confirm page to hold it, off the address. */
async function openLink(page: Page, address: string) {
  await page.goto(address);
  await page.waitForURL(url => url.pathname === CONFIRM_PAGE && url.search === '' && url.hash === '');
  await expect(page.locator('#readyState')).toBeVisible();
}

/** The one request that finished a link. */
function theVerifyCall(calls: AuthCall[]): AuthCall {
  const verify = callsTo(calls, '/verify');
  expect(verify).toHaveLength(1);
  return verify[0];
}

/** A session the stand-in service knows, already on this device. */
async function signedInAlready(page: Page) {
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
}

/** An invite that exists only in this test (as helpers/authPages.ts has it). */
async function stubInvite(page: Page) {
  await page.route('**/api/invites/ABCD1234/info', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': '*' },
    body: JSON.stringify({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
  }));
}

// ── opened, and left alone ──────────────────────────────────────────────

test.describe('A link that is opened and not pressed', () => {
  test('asks nothing of the sign-in service, and is gone from the address', async ({ page }) => {
    const watched = await setUp(page, { mailLinks: { [TOKEN]: 'signup' } });
    await openLink(page, `/?${API}${fragment('signup')}`);

    await expect(page.locator('#readyTitle')).toHaveText('Confirm your email address');
    await expect(page.locator('#confirmBtn')).toHaveText('Confirm and sign in');
    await expect(page.locator('#confirmBtn')).toBeFocused();
    expect(await addressOf(page)).toBe(CONFIRM_PAGE);

    // As long as a mail scanner cares to wait: the page has run, and has
    // sent the sign-in service nothing.
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(750);
    expect(watched.calls.filter(call => call.method !== 'GET')).toEqual([]);
    expect(callsTo(watched.calls, '/verify')).toEqual([]);
    expectTokenKeptToTheVerifyCall(watched);

    // Nothing on the page keeps it either: not storage, not a global.
    const kept = await page.evaluate((token) => {
      const stores = [JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage }), document.cookie];
      const globals = Object.keys(window).filter((name) => {
        try { return JSON.stringify((window as any)[name])?.includes(token); } catch { return false; }
      });
      return { stored: stores.some(text => text.includes(token)), globals, markup: document.documentElement.outerHTML.includes(token) };
    }, TOKEN);
    expect(kept).toEqual({ stored: false, globals: [], markup: false });

    // So a reload finds nothing to finish, and the link in the mail is
    // still good for the reader who comes after the scanner.
    await page.reload();
    await expect(page.locator('#nothingState')).toBeVisible();
    await expect(page.locator('#nothingState h1')).toHaveText('Nothing to finish here');
    expect(callsTo(watched.calls, '/verify')).toEqual([]);

    await openLink(page, `/?${API}${fragment('signup')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    expect(theVerifyCall(watched.calls).body.token_hash).toBe(TOKEN);
  });

  test('the page opened with no link, or half of one, says so', async ({ page }) => {
    const { calls } = await setUp(page);
    for (const rest of ['', '?next=%2F', `#token_hash=${TOKEN}`, '#token_hash=abc&type=signup', `#token_hash=${TOKEN}&type=sms`]) {
      await page.goto('about:blank');
      await page.goto(`${CONFIRM_PAGE}${rest}`);
      await expect(page.locator('#nothingState'), rest || '(bare)').toBeVisible();
      await expect(page.locator('#readyState')).toBeHidden();
      // What was on the address is taken off all the same.
      expect(await addressOf(page), rest || '(bare)').toBe(CONFIRM_PAGE);
    }
    await expect(page.locator('#nothingState a')).toHaveAttribute('href', '/landing/');
    expect(calls.filter(call => call.method !== 'GET')).toEqual([]);
  });
});

// ── pressed ─────────────────────────────────────────────────────────────

test.describe('A link that is pressed', () => {
  test('for a new account asked for in the app: signed in, and into the app', async ({ page }) => {
    const watched = await setUp(page, { mailLinks: { [TOKEN]: 'signup' } });
    await openLink(page, `/?${API}${fragment('signup')}`);
    // Two presses in a row are one request.
    await page.locator('#confirmBtn').dblclick();

    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
    const landed = new URL(page.url());
    expect(landed.origin).toBe(FRONTEND_URL);
    expect(landed.pathname).toBe('/');
    expect(landed.hash).toBe('');

    // The token and its kind, and nothing else: no address, no redirect.
    const verify = theVerifyCall(watched.calls);
    expect(verify.body.token_hash).toBe(TOKEN);
    expect(verify.body.type).toBe('signup');
    expect(Object.keys(verify.body).sort()).toEqual(['gotrue_meta_security', 'token_hash', 'type']);
    expect(tokenOf(verify)).toBeUndefined();
    expect(verify.query).toBe('');
    expectTokenKeptToTheVerifyCall(watched);

    // The app shows a visitor who has just signed in how to install it, once.
    await expect(page.locator('#pwaInstallModal')).toBeVisible();
    expect(await page.evaluate(() => sessionStorage.getItem('breakside_just_signed_in'))).toBeNull();
  });

  test('for a reset asked for on the landing page: the new password, on the confirm page', async ({ page }) => {
    const watched = await setUp(page, { mailLinks: { [TOKEN]: 'recovery' } });
    await openLink(page, `/landing/?reset=true${fragment('recovery')}`);
    await expect(page.locator('#readyTitle')).toHaveText('Reset your password');
    await expect(page.locator('#confirmBtn')).toHaveText('Continue');

    await page.click('#confirmBtn');
    await expect(page.locator('#passwordState')).toBeVisible();
    await expect(page.locator('#passwordTitle')).toHaveText('Set a new password');
    await expect(page.locator('#accountEmail')).toHaveValue('sam@example.org');
    await expect(page.locator('#signOutOthersRow')).toBeVisible();
    expect(theVerifyCall(watched.calls).body.type).toBe('recovery');
    expect(await addressOf(page)).toBe(CONFIRM_PAGE);

    const saves = () => watched.calls.filter(call => call.method === 'PUT' && call.path === '/user');

    // Too short, then two that differ: said in words, and nothing is sent.
    await typeInto(page, '#newPassword', 'seven-7');
    await typeInto(page, '#newPasswordConfirm', 'seven-7');
    await page.click('#passwordBtn');
    await expect(page.locator('#passwordMessage')).toHaveText('Your new password needs at least 8 characters.');
    await typeInto(page, '#newPassword', 'eight-88');
    await typeInto(page, '#newPasswordConfirm', 'eight-89');
    await page.click('#passwordBtn');
    await expect(page.locator('#passwordMessage')).toHaveText("The two passwords don't match.");
    expect(saves()).toEqual([]);

    await typeInto(page, '#newPasswordConfirm', 'eight-88');
    await page.check('#signOutOthers');
    await page.click('#passwordBtn');
    await expect(page.locator('#doneState')).toBeVisible();
    await expect(page.locator('#doneTitle')).toHaveText('Your new password is set');
    // What happened is where the focus is; the way onward is the next Tab.
    await expect(page.locator('#doneTitle')).toBeFocused();
    await expect(page.locator('#doneText')).toHaveText("You're signed in. Your other devices have been signed out.");
    await expect(page.locator('#doneLink')).toHaveAttribute('href', '/');

    expect(saves()).toHaveLength(1);
    expect(saves()[0].body.password).toBe('eight-88');
    const signOuts = callsTo(watched.calls, '/logout');
    expect(signOuts).toHaveLength(1);
    expect(signOuts[0].query).toContain('scope=others');
    // The link was finished once, and the form is gone with its passwords.
    expect(callsTo(watched.calls, '/verify')).toHaveLength(1);
    expect(await page.locator('#newPassword').inputValue()).toBe('');
    expectTokenKeptToTheVerifyCall(watched);
  });

  test('for a new account that began on an invite: back on that invite, signed in', async ({ page }) => {
    const watched = await setUp(page, { mailLinks: { [TOKEN]: 'signup' } });
    await stubInvite(page);
    await openLink(page, `/landing/join.html?code=ABCD1234&${API}${fragment('signup')}`);
    await page.click('#confirmBtn');

    await page.waitForURL(url => url.pathname === '/landing/join.html');
    const back = new URL(page.url());
    expect(back.origin).toBe(FRONTEND_URL);
    expect(back.searchParams.get('code')).toBe('ABCD1234');
    expect(back.searchParams.get('api')).toBe(BACKEND_URL);
    expect(back.hash).toBe('');
    await expect(page.locator('#invitePreview')).toBeVisible();
    await expect(page.locator('#joinSection')).toBeVisible();
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();
    expect(theVerifyCall(watched.calls).body.type).toBe('signup');
    expectTokenKeptToTheVerifyCall(watched);
  });

  test('goes on to this site only, whatever the address says comes next', async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'magiclink' } });
    const elsewhere: string[] = [];
    page.on('request', (request) => {
      if (request.isNavigationRequest() && !request.url().startsWith(FRONTEND_URL)) elsewhere.push(request.url());
    });

    await page.goto(`${CONFIRM_PAGE}?next=${encodeURIComponent('https://example.org/landing/')}${fragment('magiclink')}`);
    await expect(page.locator('#readyTitle')).toHaveText('Sign in to Breakside');
    expect(await addressOf(page)).toBe(CONFIRM_PAGE);
    await page.click('#confirmBtn');

    // The app, at its one address.
    await page.waitForURL(url => url.pathname === '/');
    expect(new URL(page.url()).origin).toBe(FRONTEND_URL);
    expect(elsewhere).toEqual([]);
    expect(theVerifyCall(calls).body.type).toBe('magiclink');
  });

  test('for an invitation from the service: a password to choose, and no other device to sign out', async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'invite' } });
    await openLink(page, `/${fragment('invite')}`);
    await expect(page.locator('#readyTitle')).toHaveText('Accept your invitation');
    await page.click('#confirmBtn');

    await expect(page.locator('#passwordTitle')).toHaveText('Choose a password');
    await expect(page.locator('#signOutOthersRow')).toBeHidden();
    await typeInto(page, '#newPassword', 'eight-88');
    await typeInto(page, '#newPasswordConfirm', 'eight-88');
    await page.click('#passwordBtn');
    await expect(page.locator('#doneText')).toHaveText("You're signed in.");
    expect(callsTo(calls, '/logout')).toEqual([]);
  });

  test('for the first of the two links of a change of address: says there is one more', async ({ page }) => {
    const { calls } = await setUp(page);
    // The service's answer to the first of the two: accepted, and no sign-in.
    await page.route(/\/auth\/v1\/verify/, route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: { 'access-control-allow-origin': '*' },
      body: JSON.stringify({ msg: 'Confirmation link accepted. Please proceed to confirm link sent to the other email', code: '200' }),
    }));
    await openLink(page, `/${fragment('email_change')}`);
    await expect(page.locator('#readyTitle')).toHaveText('Confirm your new email address');
    await page.click('#confirmBtn');

    await expect(page.locator('#doneTitle')).toHaveText('One more step');
    await expect(page.locator('#doneText')).toContainText('open the link in the mail sent to your other address');
    expect(calls.filter(call => call.path !== '/verify' && call.method !== 'GET')).toEqual([]);
  });
});

// ── refused, or not reached ─────────────────────────────────────────────

test.describe('A link the sign-in service refuses', () => {
  test('a reset link used already: a plain sentence, and a new one to ask for', async ({ page }) => {
    // No link listed: the service knows none, as with one that was used.
    const watched = await setUp(page);
    await openLink(page, `/landing/?reset=true${fragment('recovery')}`);
    await page.click('#confirmBtn');

    await expect(page.locator('#spentState')).toBeVisible();
    await expect(page.locator('#spentState h1')).toHaveText("This link can't be used any more");
    await expect(page.locator('#spentTitle')).toBeFocused();
    await expect(page.locator('#spentSignedIn')).toBeHidden();
    await expect(page.locator('#resendLede')).toHaveText('Enter your email address and we will send a new reset link.');
    await expect(page.locator('#resendBtn')).toHaveText('Send a new reset link');
    // Refused for good: the button that would try it again is gone.
    await expect(page.locator('#readyState')).toBeHidden();

    // No address: said in words, nothing sent.
    await page.click('#resendBtn');
    await expect(page.locator('#spentMessage')).toHaveText('Enter your email address.');
    expect(callsTo(watched.calls, '/recover')).toEqual([]);

    await page.fill('#resendEmail', 'sam@example.org');
    await page.click('#resendBtn');
    // Not "a mail went out": the service answers the same way for an
    // address that has no account.
    await expect(page.locator('#spentMessage'))
      .toHaveText('If this email is associated with a Breakside account, a password reset email has been sent.');
    const asked = callsTo(watched.calls, '/recover');
    expect(asked).toHaveLength(1);
    expect(asked[0].body.email).toBe('sam@example.org');
    // The new mail's link comes back where the first one did, on this site.
    expect(new URLSearchParams(asked[0].query).get('redirect_to')).toBe(`${FRONTEND_URL}/landing/?reset=true`);
    expect(callsTo(watched.calls, '/verify')).toHaveLength(1);
    expectTokenKeptToTheVerifyCall(watched);
  });

  test('a confirmation link used already: the mail can be sent again, back to the same invite', async ({ page }) => {
    const { calls } = await setUp(page);
    await openLink(page, `/landing/join.html?code=ABCD1234${fragment('signup')}`);
    await page.click('#confirmBtn');

    await expect(page.locator('#spentState')).toBeVisible();
    await expect(page.locator('#resendBtn')).toHaveText('Send the mail again');
    await page.fill('#resendEmail', 'sam@example.org');
    await page.click('#resendBtn');
    await expect(page.locator('#spentMessage')).toContainText('a new mail from "Breakside" is on its way');

    const again = callsTo(calls, '/resend');
    expect(again).toHaveLength(1);
    expect(again[0].body.type).toBe('signup');
    expect(again[0].body.email).toBe('sam@example.org');
    expect(new URLSearchParams(again[0].query).get('redirect_to')).toBe(`${FRONTEND_URL}/landing/join.html?code=ABCD1234`);
  });

  test('used on this very device a moment ago: says who is signed in, and where to go', async ({ page }) => {
    await setUp(page);
    await stubInvite(page);
    await signedInAlready(page);
    await openLink(page, `/landing/join.html?code=ABCD1234&${API}${fragment('signup')}`);
    await page.click('#confirmBtn');

    await expect(page.locator('#spentState')).toBeVisible();
    await expect(page.locator('#spentSignedIn')).toBeVisible();
    await expect(page.locator('#spentEmail')).toHaveText('sam@example.org');
    await expect(page.locator('#spentOpenLink')).toHaveAttribute('href', `/landing/join.html?code=ABCD1234&${API}`);
    await expect(page.locator('#resendEmail')).toHaveValue('sam@example.org');
    // The refused link took nothing away: the sign-in is still there.
    await page.click('#spentOpenLink');
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
  });

  test('a kind of link with no mail to ask for again says how to get another', async ({ page }) => {
    await setUp(page);
    await openLink(page, `/${fragment('magiclink')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#spentState')).toBeVisible();
    await expect(page.locator('#resendForm')).toBeHidden();
    await expect(page.locator('#spentOther')).toHaveText('Ask for a new one the same way you asked for this one.');
  });

  test('a link sent as another kind than it was made for is refused like a used one', async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'recovery' } });
    await openLink(page, `/${fragment('signup')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#spentState')).toBeVisible();
    expect(theVerifyCall(calls).body.type).toBe('signup');
  });
});

test.describe('A press that does not reach the sign-in service', () => {
  test('keeps the link for another press', async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'signup' } });
    // No connection the first time; too many requests the second.
    let attempt = 0;
    await page.route(/\/auth\/v1\/verify/, (route) => {
      attempt += 1;
      if (attempt === 1) return route.abort('internetdisconnected');
      if (attempt === 2) {
        return route.fulfill({
          status: 429,
          contentType: 'application/json',
          headers: { 'access-control-allow-origin': '*' },
          body: JSON.stringify({ code: 429, error_code: 'over_request_rate_limit', msg: 'Request rate limit reached' }),
        });
      }
      return route.fallback();
    });
    await openLink(page, `/?${API}${fragment('signup')}`);

    await page.click('#confirmBtn');
    await expect(page.locator('#readyMessage'))
      .toHaveText("Couldn't reach the sign-in service. Check your connection and try again.");
    await expect(page.locator('#confirmBtn')).toBeEnabled();
    await expect(page.locator('#confirmBtn')).toHaveText('Confirm and sign in');
    await expect(page.locator('#spentState')).toBeHidden();

    await page.click('#confirmBtn');
    await expect(page.locator('#readyMessage')).toHaveText('Too many attempts. Wait a minute and try again.');
    await expect(page.locator('#confirmBtn')).toBeEnabled();

    await page.click('#confirmBtn');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    // Only the third press reached the stand-in service.
    expect(attempt).toBe(3);
    expect(theVerifyCall(calls).body.token_hash).toBe(TOKEN);
  });
});

// ── the sign-in check ───────────────────────────────────────────────────

test.describe('With the sign-in check switched on', () => {
  /** Cloudflare's published test key; any non-empty value would do here. */
  const SITE_KEY = '1x00000000000000000000AA';

  /**
   * The landing pages' config with a site key, and a stand-in for
   * Cloudflare's script that hands out stub-token-1, -2, … The check itself
   * is tests/scenarios/34-sign-in-check.spec.ts; this is the least of its
   * set-up that lets a form here get a token.
   */
  async function switchCheckOn(page: Page) {
    const declared = /const TURNSTILE_SITE_KEY = '[^']*';/;
    const source = await (await page.request.get('/landing/supabaseInit.js')).text();
    expect(source, 'landing/supabaseInit.js declares the site key').toMatch(declared);
    await page.route('**/landing/supabaseInit.js', route => route.fulfill({
      status: 200,
      contentType: 'text/javascript; charset=utf-8',
      body: source.replace(declared, `const TURNSTILE_SITE_KEY = '${SITE_KEY}';`),
    }));
    await page.route('https://challenges.cloudflare.com/**', route => route.fulfill({
      status: 200,
      contentType: 'text/javascript',
      body: `(() => {
        let issued = 0;
        let params = null;
        window.turnstile = {
          render(element, given) { params = given; return 'stub-widget'; },
          reset() {},
          execute() { setTimeout(() => params.callback('stub-token-' + (++issued)), 0); },
        };
      })();`,
    }));
  }

  test('finishing a link needs no token; asking for a new mail carries one', async ({ page }) => {
    const { calls } = await setUp(page, { requireToken: true });
    await switchCheckOn(page);

    // A reset link the service refuses, then a new one asked for.
    await openLink(page, `/landing/?reset=true${fragment('recovery')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#spentState')).toBeVisible();
    expect(tokenOf(theVerifyCall(calls))).toBeUndefined();
    await page.fill('#resendEmail', 'sam@example.org');
    await page.click('#resendBtn');
    await expect(page.locator('#spentMessage')).toContainText('a password reset email has been sent');
    expect(tokenOf(callsTo(calls, '/recover')[0])).toBe('stub-token-1');

    // And the same for the mail that confirms a new account.
    await page.goto('about:blank');
    await openLink(page, `/${fragment('signup')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#spentState')).toBeVisible();
    await page.fill('#resendEmail', 'sam@example.org');
    await page.click('#resendBtn');
    await expect(page.locator('#spentMessage')).toContainText('is on its way');
    expect(tokenOf(callsTo(calls, '/resend')[0])).toBe('stub-token-1');
  });

  test('a link is finished, and a password saved, with the check on and no token at all', async ({ page }) => {
    const { calls } = await setUp(page, { requireToken: true, mailLinks: { [TOKEN]: 'recovery' } });
    await switchCheckOn(page);
    const cloudflare: string[] = [];
    page.on('request', (request) => {
      if (new URL(request.url()).hostname === 'challenges.cloudflare.com') cloudflare.push(request.url());
    });

    await openLink(page, `/${fragment('recovery')}`);
    await page.click('#confirmBtn');
    await expect(page.locator('#passwordState')).toBeVisible();
    await typeInto(page, '#newPassword', 'eight-88');
    await typeInto(page, '#newPasswordConfirm', 'eight-88');
    await page.click('#passwordBtn');
    await expect(page.locator('#doneTitle')).toHaveText('Your new password is set');

    expect(tokenOf(theVerifyCall(calls))).toBeUndefined();
    // The page never needed the check, so it never fetched it.
    expect(cloudflare).toEqual([]);
  });
});

// ── the older kind of link ──────────────────────────────────────────────

test.describe('The older kind of link, from a mail sent before', () => {
  // It went to the sign-in service first and came back with the sign-in
  // itself in the fragment, tagged by the kind of mail. A page takes a
  // sign-in from its address only when this browser started one, and a mail
  // link is not that (utils/signInReturn.js; 40-sign-in-return.spec.ts has
  // the rest of the rule). The service has done its part by then: the address
  // of a new account is confirmed, so signing in works.
  const OLDER = '#access_token=stub-access-token&expires_in=3600&refresh_token=stub-refresh-token&token_type=bearer';
  const NO_LONGER_TAKEN = 'That link is of a kind this site no longer takes. Sign in, or ask for a new mail.';

  const nobodyIsSignedIn = async (page: Page) =>
    expect(await page.evaluate(() => Object.keys(localStorage).filter(key => key.endsWith('-auth-token')))).toEqual([]);

  for (const [what, type] of [['a reset', 'recovery'], ['a new account', 'signup']]) {
    test(`${what} that comes back to the app is told so on its sign-in screen, and signs nobody in`, async ({ page }) => {
      const { calls } = await setUp(page);
      await page.goto(`/?${API}${OLDER}&type=${type}`);
      await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
      await expect(page.locator('#authError')).toHaveText(NO_LONGER_TAKEN);
      await expect(page.locator('#changePasswordDialog')).toBeHidden();
      await nobodyIsSignedIn(page);
      const here = new URL(page.url());
      expect(here.pathname).toBe('/');
      expect(here.hash).toBe('');
      expect(calls).toEqual([]);
    });
  }

  test('a reset that comes back to the landing page is told so, over the forms to sign in or ask again', async ({ page }) => {
    const { calls } = await setUp(page);
    await page.goto(`/landing/?reset=true${OLDER}&type=recovery`);
    await expect(page.locator('#authModal')).toBeVisible();
    await expect(page.locator('#authMessage')).toHaveText(NO_LONGER_TAKEN);
    await expect(page.locator('#signinForm')).toBeVisible();
    await expect(page.locator('#newPasswordForm')).toBeHidden();
    await nobodyIsSignedIn(page);
    const here = new URL(page.url());
    expect(here.pathname).toBe('/landing/');
    expect(here.hash).toBe('');
    expect(calls).toEqual([]);
  });

  test('a new account that comes back to its invite is told so there, with the invite kept', async ({ page }) => {
    const { calls } = await setUp(page);
    await stubInvite(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}${OLDER}&type=signup`);
    await expect(page.locator('#invitePreview')).toBeVisible();
    await expect(page.locator('#authMessage')).toHaveText(NO_LONGER_TAKEN);
    await expect(page.locator('#joinSection')).toBeHidden();
    await nobodyIsSignedIn(page);
    // The invite is still the one the address names.
    const here = new URL(page.url());
    expect(here.pathname).toBe('/landing/join.html');
    expect(here.searchParams.get('code')).toBe('ABCD1234');
    expect(here.hash).toBe('');
    expect(calls).toEqual([]);
  });

  test('one that has run out is told in place on the landing page, and is not taken for the new kind', async ({ page }) => {
    await setUp(page);
    await page.goto('/landing/?reset=true#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired');
    await expect(page.locator('#authModal')).toBeVisible();
    await expect(page.locator('#authMessage')).toBeVisible();
    expect(new URL(page.url()).pathname).toBe('/landing/');
  });
});

// ── a pasted address ────────────────────────────────────────────────────

test.describe('An address pasted into a tab that already shows its page', () => {
  // A mail program that switches links off leaves the address written out
  // under the link to copy. Pasted into the tab the mail was asked from, it
  // changes that tab's fragment and nothing is loaded.
  test('on the join page: sent on to the confirm page all the same', async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'signup' } });
    await stubInvite(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await expect(page.locator('#invitePreview')).toBeVisible();

    await page.evaluate((hash) => { location.hash = hash; }, fragment('signup'));
    await page.waitForURL(url => url.pathname === CONFIRM_PAGE && url.search === '' && url.hash === '');
    await expect(page.locator('#readyTitle')).toHaveText('Confirm your email address');
    expect(callsTo(calls, '/verify')).toEqual([]);

    await page.click('#confirmBtn');
    await page.waitForURL(url => url.pathname === '/landing/join.html');
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
  });

  test("on the app's own sign-in screen: the same", async ({ page }) => {
    const { calls } = await setUp(page, { mailLinks: { [TOKEN]: 'recovery' } });
    // The one way to that screen without an account: a link that ran out.
    await page.goto(`/?${API}#error_description=Email+link+is+invalid+or+has+expired`);
    await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });

    await page.evaluate((hash) => { location.hash = hash; }, fragment('recovery'));
    await page.waitForURL(url => url.pathname === CONFIRM_PAGE && url.search === '' && url.hash === '');
    await expect(page.locator('#readyTitle')).toHaveText('Reset your password');
    expect(callsTo(calls, '/verify')).toEqual([]);
  });
});
