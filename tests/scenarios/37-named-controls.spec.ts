/**
 * Controls wired by name
 *
 * A control inside generated markup carries data-app-action="<name>" and the
 * module that owns the behaviour registers a function under that name
 * (utils/actions.js; ARCHITECTURE.md § Markup and text). One click listener
 * on the document runs it. tests/unit/actions.test.mjs pins the dispatch and
 * holds the names in markup and the registered ones to each other; this
 * presses the controls in a browser, including the ones a toast draws, where
 * the markup is built long after the page loaded.
 *
 * Pressed elsewhere: change-password (33, 34), sign-out (12), the connection
 * line (30, 35), the pending badge (31), Create a team (every spec that makes
 * a team).
 */
import { test, expect, Page } from '@playwright/test';
import { goToApp } from '../helpers/app';

const toasts = (page: Page) => page.locator('#toastContainer .toast');

test.describe('controls wired by name', () => {
  test('the Teams screen: Join a team and Delete account open their dialogs', async ({ page }) => {
    await goToApp(page);

    await page.click('[data-app-action="open-join-team"]');
    await expect(page.locator('#joinTeamCodeModal')).toBeVisible();
    await expect(page.locator('#teamsJoinCodeInput')).toBeFocused();
    await page.click('#closeJoinTeamCodeModal');
    await expect(page.locator('#joinTeamCodeModal')).toBeHidden();

    await page.click('[data-app-action="delete-account"]');
    await expect(page.locator('#deleteAccountDialog')).toBeVisible();
  });

  test('buttons inside a toast: the battery report opens from the connection toast and copies', async ({ page, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    await goToApp(page);

    await page.locator('#syncStatusContainer .sync-status-info').click();
    const info = toasts(page).filter({ hasText: 'Version:' });
    await expect(info).toBeVisible();

    // The report is offered on a developer surface only (localhost is one).
    await info.locator('[data-app-action="show-power-report"]').click();
    const report = toasts(page).filter({ has: page.locator('[data-app-action="copy-power-report"]') });
    await expect(report).toBeVisible();
    await expect(report.locator('.toast-message b').first()).toHaveText('Battery report');

    await report.locator('[data-app-action="copy-power-report"]').click();
    await expect(toasts(page).filter({ hasText: 'Battery report copied' })).toBeVisible();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied.length).toBeGreaterThan(20);
  });

  test('Update Now is in the connection toast once a newer build is out, and pressing it reaches the updater', async ({ page }) => {
    // From here on the server's copy is a build the page is not.
    let newerIsOut = false;
    await page.route('**/version.json*', async (route) => {
      if (!newerIsOut) return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      await route.fulfill({ response, json: { ...body, build: 'a-newer-build' } });
    });
    await goToApp(page);
    // While the server's copy is the build the page is, the toast gives the
    // version and offers nothing to press. (The toast is put up after the
    // check for a newer build has come back.)
    await page.locator('#syncStatusContainer .sync-status-info').click();
    const current = toasts(page).filter({ hasText: 'Version:' });
    await expect(current).toBeVisible();
    await expect(current).not.toContainText('available');
    await expect(page.locator('[data-app-action="update-app"]')).toHaveCount(0);

    await goToApp(page);   // the toast goes with the page
    newerIsOut = true;

    await page.locator('#syncStatusContainer .sync-status-info').click();
    const info = toasts(page).filter({ hasText: 'Version:' });
    await expect(info).toContainText('a-newer-build available');
    const button = info.locator('[data-app-action="update-app"]');
    await expect(button).toHaveText('Update Now');

    // A development host registers no service worker, so the updater says so
    // and stops there. That it says anything is the control reaching it,
    // which is all this half shows: what the updater does where there is a
    // worker (asks first during a game, has the worker look for a newer
    // copy of itself, deletes every cache, then reloads) is not run here.
    const said = new Promise<string>((resolve) => {
      page.once('dialog', async (dialog) => {
        const message = dialog.message();
        await dialog.dismiss();
        resolve(message);
      });
    });
    await button.click();
    expect(await said).toMatch(/Service worker not available/);
  });

  test('a control that is not a button looks pressable, which is what makes it tappable on an iPhone', async ({ page }) => {
    await goToApp(page);
    // iOS Safari passes a tap on a <div> or <span> up to the document, where
    // the one listener is, only if the element has cursor: pointer. The rule
    // is in css/base.css, for every [data-app-action] element; no control
    // carries it as an inline style.
    const line = page.locator('#syncStatusContainer .sync-status-info');
    await expect(line).toHaveAttribute('data-app-action', 'show-connection-info');
    expect(await line.evaluate(el => getComputedStyle(el).cursor)).toBe('pointer');
    expect(await line.evaluate(el => (el as HTMLElement).style.cursor)).toBe('');
    // And a probe element of no particular kind gets it from the rule alone.
    const cursor = await page.evaluate(() => {
      const probe = document.createElement('span');
      probe.setAttribute('data-app-action', 'probe-only');
      document.body.appendChild(probe);
      const value = getComputedStyle(probe).cursor;
      probe.remove();
      return value;
    });
    expect(cursor).toBe('pointer');
    // The rule weighs less than the app's own looks: a button marked as
    // inactive keeps the cursor that says so.
    const inactive = await page.evaluate(() => {
      const probe = document.createElement('button');
      probe.className = 'inactive';
      probe.setAttribute('data-app-action', 'probe-only');
      document.body.appendChild(probe);
      const value = getComputedStyle(probe).cursor;
      probe.remove();
      return value;
    });
    expect(inactive).toBe('not-allowed');
  });
});
