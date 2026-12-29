/**
 * Getting to the pages that hold sign-in forms, for specs that drive them
 * against the stand-in sign-in service (helpers/authService.ts).
 */
import { expect, Page } from '@playwright/test';
import { BACKEND_URL } from './constants';
import { sampleUser } from './authService';

/** Type into a field the way a person does, replacing what is there. */
export async function typeInto(page: Page, selector: string, text: string) {
  const field = page.locator(selector);
  await field.fill('');
  await field.pressSequentially(text);
}

/**
 * The app's own sign-in screen. The app shows it when a sign-in link comes
 * back with an error, which is the one way to reach it without an account.
 */
export async function openAppSignInScreen(page: Page) {
  // Without an override a localhost page talks to port 8000; nothing from a
  // test should reach whatever may be listening there.
  await page.route('http://localhost:8000/**', route => route.abort());
  await page.goto(`/?api=${encodeURIComponent(BACKEND_URL)}#error_description=Email+link+is+invalid+or+has+expired`);
  await expect(page.locator('#authScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

/** The landing page, once its own start-up has settled the signed-out view. */
export async function openLandingPage(page: Page) {
  const settled = page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));
  await page.goto('/landing/');
  await settled;
}

/**
 * A session the stand-in sign-in service knows, on this device before the
 * page loads: the visitor signed in here earlier.
 */
export async function signedInAlready(page: Page, email = 'sam@example.org') {
  const config = await (await page.request.get('/auth/config.js')).text();
  const project = /https:\/\/([a-z0-9]+)\.supabase\.co/.exec(config)![1];
  await page.addInitScript(({ key, session }) => {
    try {
      // Once: a script like this runs again on every load of the page, and
      // must not sign back in a visitor the page has signed out since.
      if (sessionStorage.getItem('test-signed-in-already')) return;
      sessionStorage.setItem('test-signed-in-already', '1');
      localStorage.setItem(key, JSON.stringify(session));
    } catch { /* about:blank */ }
  }, {
    key: `sb-${project}-auth-token`,
    session: {
      access_token: 'stub-access-token',
      refresh_token: 'stub-refresh-token',
      token_type: 'bearer',
      expires_in: 3600,
      expires_at: Math.floor(Date.now() / 1000) + 3600,
      user: sampleUser(email),
    },
  });
}

/** The join page for an invite that exists only in this test. */
export async function openJoinPage(page: Page) {
  await page.route('**/api/invites/ABCD1234/info', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': '*' },
    body: JSON.stringify({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
  }));
  await page.goto(`/landing/join.html?code=ABCD1234&api=${encodeURIComponent(BACKEND_URL)}`);
  await expect(page.locator('#invitePreview')).toBeVisible();
}
