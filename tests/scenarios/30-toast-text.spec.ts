/**
 * Toast text
 *
 * A toast shows its message as text (showControllerToast,
 * game/controllerState.js): a team, opponent, player or coach name is
 * whatever somebody typed, and it appears as typed. A toast that needs
 * markup (a line break, a bold counter, a button) asks for it with
 * `{ html: true }` and escapes each value it interpolates.
 * See ARCHITECTURE.md § Toasts.
 *
 * The other toasts that ask for markup are pinned where they live: the
 * standby countdown in 17-standby-timer, the stopped clock in
 * 23-clock-stoppage. The sync-conflict toast (default text, with a team and
 * an opponent name) is in 13-offline-team-list.
 */
import { test, expect, Page, APIRequestContext } from '@playwright/test';
import { BACKEND_URL, TEST_PARAMS } from '../helpers/constants';
import { goToApp, setupTeamWithPlayers, startGame } from '../helpers/app';
import { coachHeaders, waitForGameOnServer, waitForMultiCoachSeen } from '../helpers/controllerApi';

const toasts = (page: Page) => page.locator('#toastContainer .toast');

async function getGameId(page: Page): Promise<string> {
  return page.evaluate(() => (window as any).currentGame()?.id);
}

function pingAsCoach(request: APIRequestContext, gameId: string, userId: string) {
  return request.post(`${BACKEND_URL}/api/games/${gameId}/ping`, { headers: coachHeaders(userId) });
}

function claimRole(request: APIRequestContext, gameId: string, userId: string, role: 'active' | 'line') {
  return request.post(`${BACKEND_URL}/api/games/${gameId}/claim-${role}`, { headers: coachHeaders(userId) });
}

test.describe('toast text', () => {
  test('a message is shown as typed; markup is rendered only when asked for', async ({ page }) => {
    await goToApp(page);

    // Default: text. (Duration 0 keeps each toast up for the assertions.)
    await page.evaluate(() => {
      (window as any).showControllerToast('Bad <b>Guys</b> & Co joined the game', 'info', 0);
    });
    const plain = toasts(page).filter({ hasText: 'joined the game' });
    await expect(plain.locator('.toast-message')).toHaveText('Bad <b>Guys</b> & Co joined the game');
    await expect(plain.locator('.toast-message *'), 'a text message has no elements in it').toHaveCount(0);

    // Text with action buttons: the message is still text, the buttons are
    // still buttons, and a label is text too.
    await page.evaluate(() => {
      (window as any).showControllerToast('Undid <i>2</i> events', 'info', 0, {
        actions: [{ label: 'Redo <b>events</b>', onClick: () => { (window as any).__toastActionRan = true; } }],
      });
    });
    const withAction = toasts(page).filter({ hasText: 'Undid' });
    await expect(withAction.locator('.toast-message')).toContainText('Undid <i>2</i> events');
    await expect(withAction.locator('.toast-message i, .toast-message b')).toHaveCount(0);
    const action = withAction.locator('.toast-action-btn');
    await expect(action).toHaveText('Redo <b>events</b>');
    await action.click();
    await expect(withAction).toHaveCount(0);
    expect(await page.evaluate(() => (window as any).__toastActionRan)).toBe(true);

    // Asked for: the markup is rendered, and a value escaped where it was
    // interpolated still shows as typed.
    await page.evaluate(async () => {
      const { showControllerToast, escapeToastText } = await import('/game/controllerState.js');
      const name = 'Bad <b>Guys</b> & Co';
      showControllerToast(`<strong>Clock stopped</strong><br>${escapeToastText(name)} called it`, 'info', 0, { html: true });
    });
    const markup = toasts(page).filter({ hasText: 'Clock stopped' });
    await expect(markup.locator('.toast-message strong')).toHaveText('Clock stopped');
    await expect(markup.locator('.toast-message br')).toHaveCount(1);
    await expect(markup.locator('.toast-message')).toContainText('Bad <b>Guys</b> & Co called it');
    await expect(markup.locator('.toast-message b')).toHaveCount(0);
  });

  test('a coach name appears as typed in the handoff prompt and the take-over toast', async ({ page, request }) => {
    const COACH_A = 'toast-coach-a';
    // With auth off the server names a coach after the test user id, so this
    // is the display name the other coach's phone is sent.
    const COACH_B = 'Coach <b>Bee & <i>Co';
    const COACH_B_NAME = `${COACH_B}@breakside.test`;

    await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH_A}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await setupTeamWithPlayers(page, 'Toast Text Team');
    await startGame(page, 'offense');

    const gameId = await getGameId(page);
    await waitForGameOnServer(request, gameId, COACH_A);
    expect((await pingAsCoach(request, gameId, COACH_A)).ok()).toBeTruthy();
    expect((await pingAsCoach(request, gameId, COACH_B)).ok()).toBeTruthy();
    await waitForMultiCoachSeen(page);

    // The handoff prompt: built by hand, with the requester's name in bold.
    const claim = await claimRole(request, gameId, COACH_B, 'active');
    expect((await claim.json()).status).toBe('handoff_requested');
    const prompt = page.locator('#handoffToast');
    await expect(prompt).toBeVisible({ timeout: 6_000 });
    await expect(prompt.locator('.toast-message')).toHaveText(`${COACH_B_NAME} wants to take over Play-by-Play`);
    await expect(prompt.locator('.toast-message strong').first()).toHaveText(COACH_B_NAME);
    await expect(prompt.locator('.toast-message b, .toast-message i'), 'a name is text, never an element').toHaveCount(0);
    await prompt.locator('.accept-btn').click();
    await expect(prompt).toBeHidden({ timeout: 3_000 });

    // A role taken without this coach asking: a plain toast naming who took it.
    const release = await request.post(`${BACKEND_URL}/api/games/${gameId}/release`, {
      headers: coachHeaders(COACH_A),
      data: { role: 'lineCoach' },
    });
    expect(release.ok()).toBeTruthy();
    expect((await claimRole(request, gameId, COACH_B, 'line')).ok()).toBeTruthy();
    const tookOver = toasts(page).filter({ hasText: 'took over Next Line' });
    await expect(tookOver).toBeVisible({ timeout: 8_000 });
    await expect(tookOver.locator('.toast-message')).toHaveText(`${COACH_B_NAME} took over Next Line`);
    await expect(tookOver.locator('.toast-message *')).toHaveCount(0);
  });

  test('the connection toast renders its markup and shows a value in it as typed', async ({ page }) => {
    await goToApp(page);
    // The deploy label is whatever was typed at deploy time; the toast puts
    // it on the version line.
    const label = 'toast <b>text</b> & co';
    await page.evaluate((l) => { (window as any).APP_DEPLOY_LABEL = l; }, label);

    await page.locator('.sync-status-info').first().click();
    const info = toasts(page).filter({ hasText: 'Version:' });
    await expect(info).toBeVisible();
    await expect(info.locator('.toast-message')).toContainText(`[${label}]`);
    await expect(info.locator('.toast-message b', { hasText: 'text' })).toHaveCount(0);
    // Its own markup still renders: the smaller detail block, one line each.
    await expect(info.locator('.toast-message > span')).toContainText('Server:');
    expect(await info.locator('.toast-message br').count()).toBeGreaterThanOrEqual(3);
  });
});
