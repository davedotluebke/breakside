/**
 * Getting to the pages that hold sign-in forms, for specs that drive them
 * against the stand-in sign-in service (helpers/authService.ts).
 */
import { expect, Page } from '@playwright/test';
import { BACKEND_URL } from './constants';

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
