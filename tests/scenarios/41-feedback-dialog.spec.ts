/**
 * Give Feedback: what goes with a message is said before it is sent
 *
 * With the words typed, the dialog sends a list of details about the app and
 * the device (utils/feedbackInfo.js). A sentence above the Send button names
 * every one of them and is built from that same list; the values themselves
 * are folded away below it. tests/unit/feedbackInfo.test.mjs pins the words;
 * this opens the dialog in a browser and holds the sentence against what the
 * Send button then posts.
 */
import { test, expect } from '@playwright/test';
import { goToApp, createTeam } from '../helpers/app';

test.describe('Give Feedback', () => {
  test('names in plain view every detail it then sends', async ({ page }) => {
    let posted: any = null;
    await page.route('**/api/feedback', async (route) => {
      posted = route.request().postDataJSON();
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"sent"}' });
    });
    await goToApp(page);
    await createTeam(page, 'Team A');   // so that a team is among the details

    await page.click('#appMenuBtn');
    await page.click('#menuAppFeedback');
    await expect(page.locator('#feedbackDialog')).toBeVisible();

    // The sentence is in view with nothing opened, and the values are not.
    const sentence = page.locator('#feedbackIncluded');
    await expect(sentence).toBeVisible();
    await expect(sentence).toContainText('Sent with your message: your name, account email and account ID, plus ');
    const details = page.locator('#feedbackDetails');
    expect(await details.evaluate((d: HTMLDetailsElement) => d.open)).toBe(false);
    await expect(page.locator('#feedbackDetailsList')).toBeHidden();
    const said = (await sentence.textContent()) || '';

    // Opened, the folded part gives a value for each detail.
    await details.locator('summary').click();
    const shown = await page.locator('#feedbackDetailsList dt').allTextContents();
    expect(shown.length).toBeGreaterThan(5);
    await details.locator('summary').click();

    await page.fill('#feedbackMessage', 'The score went backwards after an undo.');
    await page.click('#feedbackSendBtn');
    await expect(page.locator('#feedbackDone')).toBeVisible();

    // What was posted: the words, and the details the sentence named.
    expect(Object.keys(posted).sort()).toEqual(['diagnostics', 'message']);
    expect(posted.message).toBe('The score went backwards after an undo.');
    const sent = Object.keys(posted.diagnostics);
    expect(sent).toEqual(shown);
    expect(sent).toEqual(expect.arrayContaining(['App', 'Site', 'Device', 'Viewport', 'Online', 'Team', 'Local time']));
    const words: Record<string, string> = await page.evaluate(
      async () => ({ ...(await import('/utils/feedbackInfo.js' as string)).INCLUDED_WORDS }),
    );
    for (const label of sent) {
      expect(words[label], `words for ${label}`).toBeTruthy();
      expect(said, `${label} is named above Send`).toContain(words[label]);
    }
    // One name for each detail, and no more: the list ends with the last one.
    expect(said.endsWith(`and ${words[sent[sent.length - 1]]}.`)).toBe(true);
  });

  test('every time it opens, the sentence is there and the values are folded away', async ({ page }) => {
    await goToApp(page);
    for (let round = 0; round < 2; round++) {
      await page.click('#appMenuBtn');
      await page.click('#menuAppFeedback');
      await expect(page.locator('#feedbackIncluded')).toBeVisible();
      await expect(page.locator('#feedbackIncluded')).toContainText('the app version');
      await expect(page.locator('#feedbackDetailsList')).toBeHidden();
      await page.locator('#feedbackDetails summary').click();
      await expect(page.locator('#feedbackDetailsList')).toBeVisible();
      await page.click('#feedbackCancelBtn');
      await expect(page.locator('#feedbackDialog')).toBeHidden();
    }
  });
});
