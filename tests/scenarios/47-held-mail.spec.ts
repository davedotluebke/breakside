/**
 * Held messages on the Email Lists screen
 *
 * A message to a team's lists that waits for a coach says on its row why it
 * was held and what can be done about it, and offers to add its sender to the
 * directory only where the server would do that. The activity log says why a
 * message did not go out. The words are teams/mailReasons.js, whose whole
 * table is pinned in tests/unit/mailReasons.test.mjs; here is what a coach
 * sees and presses.
 *
 * And the search box above the directory: an address typed into it is asked
 * about in a request's body, and is in no URL the page asks for. And names,
 * subjects and addresses of any length, which come from outside: none of them
 * makes the page wider than its screen.
 *
 * The lists and the messages are the test backend's own. No mail service is
 * behind it, so nothing leaves this machine, and a message handed to it comes
 * without the results of a mail service's checks. A test about those sets
 * them on the server's answer.
 */
import { test, expect, APIRequestContext, Page } from '@playwright/test';
import { goToApp, createTeam } from '../helpers/app';
import { BACKEND_URL } from '../helpers/constants';

test.describe.configure({ timeout: 60_000 });

const DOMAIN = 'team.breakside.pro';
const STRANGER = { name: 'Morgan Vale', email: 'morgan@example.com' };

/** One request of the signed-in coach about the team's mail; answers the status. */
function mailRequest(page: Page, path: string, method: string, body: unknown): Promise<number> {
  return page.evaluate(async (ask) => {
    const { authFetch, API_BASE_URL } = await import('/store/sync.js');
    const { currentTeam } = await import('/store/storage.js');
    const response = await authFetch(`${API_BASE_URL}/api/teams/${currentTeam.id}/mail${ask.path}`, {
      method: ask.method, body: JSON.stringify(ask.body),
    });
    return response.status;
  }, { path, method, body });
}

/** A team with email lists and one manager in its directory. Answers the team's part of its addresses. */
async function teamWithLists(page: Page): Promise<string> {
  await goToApp(page);
  await createTeam(page, 'Test Team');
  const slug = `held-${Date.now().toString(36)}`;
  // Once the team's first sync has put it on the server.
  await expect.poll(() => mailRequest(page, '', 'POST', { slug }), { timeout: 15_000 }).toBe(200);
  expect(await mailRequest(page, '/contacts', 'POST', { kind: 'manager', name: 'Nora', email: 'nora@example.com' })).toBe(200);
  return slug;
}

/** Hand the backend a message as a mail service would; answers what became of it. */
async function receive(request: APIRequestContext, to: string, subject: string, text = 'Is practice on tonight?', name = STRANGER.name, email = STRANGER.email) {
  const raw = [
    `From: ${name} <${email}>`,
    `To: ${to}`,
    `Subject: ${subject}`,
    'Date: Tue, 29 Dec 2026 18:00:00 +0000',
    `Message-ID: <${subject.replace(/\W/g, '')}.${to}>`,
    'MIME-Version: 1.0',
    'Content-Type: text/plain; charset=utf-8',
    '',
    text,
    '',
  ].join('\r\n');
  const response = await request.post(`${BACKEND_URL}/api/mail/dev/inbound`, {
    data: raw, headers: { 'Content-Type': 'message/rfc822' },
  });
  expect(response.status()).toBe(200);
  return (await response.json()).results;
}

async function openEmailLists(page: Page) {
  await page.evaluate(async () => {
    const { showTeamMailScreen } = await import('/teams/teamMail.js');
    showTeamMailScreen();
  });
  await expect(page.locator('#mailQuarantineSection')).toBeVisible();
}

test.describe('held messages', () => {
  test('each says why it waits, and offers to add its sender only where the server would', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    expect(await receive(request, `${slug}@${DOMAIN}`, 'Practice')).toMatchObject([{ action: 'quarantine', reason: 'unknown-sender' }]);
    for (const [name, kind, status] of [['Omar', 'other', 'paused'], ['Sam', 'other', 'paused'], ['Sam', 'manager', 'active']]) {
      expect(await mailRequest(page, '/contacts', 'POST', { kind, name, status, email: `${name.toLowerCase()}@example.com` })).toBe(200);
    }

    // The message the server holds, several times over: each with a reason of
    // its own and with what the checks made of its sender.
    const rows: { held: Record<string, unknown>; why: string; advice?: string; add?: boolean }[] = [
      { held: { senderCheck: null }, why: 'Sender not in the directory', add: true },
      { held: { senderCheck: 'pass' }, why: 'Sender not in the directory', add: true },
      { held: { senderCheck: 'pass', from: null }, why: 'Sender not in the directory' },
      // Nora is in the directory, and so is Omar, who is paused. Sam is there twice, paused as one of them.
      { held: { senderCheck: 'pass', from: 'nora@example.com' }, why: 'Sender was not active in the directory when it came' },
      { held: { senderCheck: 'pass', from: 'sam@example.com' }, why: 'Sender was not active in the directory when it came' },
      { held: { senderCheck: 'pass', from: 'Omar@Example.com' }, why: 'Sender is in the directory, but not active' },
      {
        held: { senderCheck: 'unverified', from: 'omar@example.com' },
        why: 'Sender is in the directory, but not active',
        advice: 'It could not be confirmed who sent it.',
      },
      {
        held: { senderCheck: 'unverified' },
        why: 'Sender not in the directory',
        advice: 'It could not be confirmed who sent it. If you know the address, add it with the form below.',
      },
      {
        held: { reason: 'not-allowed-to-post', senderCheck: 'unverified', knownSender: true },
        why: 'Sender may not post to this list',
        advice: 'It could not be confirmed who sent it.',
      },
      { held: { reason: 'not-allowed-to-post', senderCheck: 'pass', knownSender: true }, why: 'Sender may not post to this list' },
      {
        held: { senderCheck: 'unverified', oddHeaders: true },
        why: 'Could not confirm who sent it (it may still be genuine)',
        advice: 'The technical lines at its top are not written the way mail programs write them. '
          + 'Unless you expect it, ask the person it names before you deliver it.',
      },
      {
        held: { reason: 'unverified-sender', senderCheck: 'unverified', knownSender: true },
        why: 'Could not confirm who sent it (it may still be genuine)',
        advice: 'If you are sure that it is from the person it names, deliver it.',
      },
      {
        held: { reason: 'unverified-sender', senderCheck: 'unverified', knownSender: true, oddHeaders: true },
        why: 'Could not confirm who sent it (it may still be genuine)',
        advice: 'The technical lines at its top are not written the way mail programs write them. '
          + 'Unless you expect it, ask the person it names before you deliver it.',
      },
      { held: { reason: 'dmarc-fail', senderCheck: 'fail', knownSender: true }, why: 'Possible spoof (sender domain check failed)' },
      {
        held: { reason: 'list-disabled', senderCheck: 'pass' },
        why: 'List is turned off',
        advice: 'Sender not in the directory. The message can be delivered once the list is turned on.',
      },
      {
        held: { reason: 'team-hourly-limit', senderCheck: 'pass', knownSender: true },
        why: 'The team\'s sending limit for one hour was reached',
        advice: 'The message can be delivered once an hour has passed.',
      },
      {
        held: { reason: 'no-working-address', senderCheck: 'pass', knownSender: true },
        why: 'Delivery to everyone on this list is stopped',
        advice: 'Every address has failed, or has reported the team\'s mail as unwanted. '
          + 'When one works again, clear its mark, then deliver the message.',
      },
      { held: { reason: '<b>new</b>', senderCheck: 'pass', knownSender: true }, why: '<b>new</b>' },
    ];
    let fromServer: Record<string, unknown>[] = [];
    await page.route('**/api/teams/*/mail/quarantine', async (route) => {
      const response = await route.fetch();
      fromServer = (await response.json()).items;
      return route.fulfill({
        response, json: { items: rows.map((row, i) => ({ ...fromServer[0], ...row.held, id: `h${i}`, subject: `Practice ${i}` })) },
      });
    });
    await openEmailLists(page);

    const messages = page.locator('.mail-held');
    await expect(messages).toHaveCount(rows.length);
    for (const [i, { why, advice, add }] of rows.entries()) {
      const message = messages.nth(i);
      await expect(message.locator('.member-name')).toHaveText(`Practice ${i}`);
      await expect(message.locator('.mail-reason')).toHaveText(why);
      await expect(message.locator('.mail-held-advice'), why).toHaveText(advice ? [advice] : []);
      await expect(message.locator('[data-action="release-add"]'), `add the sender of ${i}: ${why}`).toHaveCount(add ? 1 : 0);
      await expect(message.locator('[data-action="release"]')).toHaveCount(1);
    }
    await expect(messages.locator('b')).toHaveCount(0);
    // The names the rows above are set by are the names the server uses.
    expect(fromServer).toHaveLength(1);
    expect(fromServer[0]).toMatchObject({
      reason: 'unknown-sender', from: STRANGER.email, fromName: STRANGER.name, senderCheck: null, knownSender: false,
    });
    await expect(page.locator('#mailQuarantineSection .section-description')).toContainText('sooner when there is no room for more');
    await expect(page.locator('#teamMailContent')).toContainText('can be held too, for instance when it cannot be confirmed who sent it');
  });

  test('has room for its words beside its buttons, or the buttons go below; a long word breaks', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    const link = `https://example.com/${'practice'.repeat(25)}`;
    await receive(request, `${slug}@${DOMAIN}`, `Directions ${link}`, `The field is here: ${link}`);
    await receive(request, `${slug}@${DOMAIN}`, 'Practice');
    await openEmailLists(page);
    const messages = page.locator('.mail-held');
    await expect(messages).toHaveCount(2);
    for (const message of await messages.all()) {
      await message.locator('[data-action="preview-held"]').click();
      await expect(message.locator('.mail-held-preview')).toBeVisible();
    }
    for (const width of [320, 375, 521, 667, 844, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `the page at ${width}`).toBeLessThanOrEqual(width);
      for (const message of await messages.all()) {
        const row = (await message.boundingBox())!;
        const words = (await message.locator('.member-details').boundingBox())!;
        expect(words.width, `the words at ${width}`).toBeGreaterThanOrEqual(Math.min(300, row.width - 30));
        for (const button of await message.locator('button:visible').all()) {
          const place = (await button.boundingBox())!;
          expect(place.x + place.width, `${await button.getAttribute('data-action')} at ${width}`).toBeLessThanOrEqual(row.x + row.width);
        }
      }
    }
  });

  test('what it says of itself is shown as text, never as markup', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    // The name and the address are also put into attributes, where a quote
    // would be the end of the value.
    const name = 'Morgan "MV" <b>Vale</b>';
    const address = 'morgan"mv"<b>@example.com';
    await receive(request, `${slug}@${DOMAIN}`, 'Practice <b>tonight</b>', 'Is it <b>on</b>?', `"${name.replace(/"/g, '\\"')}"`);
    await page.route(/\/mail\/(quarantine|log)(\?|$)/, async route => {
      const response = await route.fetch();
      const json = await response.json();
      for (const one of json.items || json.entries) one.from = address;
      await route.fulfill({ response, json });
    });
    await openEmailLists(page);
    const message = page.locator('.mail-held');
    await expect(message.locator('.member-name')).toHaveText('Practice <b>tonight</b>');
    await expect(message.locator('.mail-link')).toHaveText(`${name} <${address}>`);
    await expect(message.locator('.mail-link')).toHaveAttribute('data-email', address);
    await expect(message.locator('[data-action="release-add"]')).toHaveAttribute('data-name', name);
    await expect(message.locator('[data-action="release-add"]')).toHaveAttribute('data-from', address);
    await message.locator('[data-action="preview-held"]').click();
    await expect(message.locator('.mail-held-preview')).toHaveText('Is it <b>on</b>?');
    await expect(page.locator('.mail-log')).toContainText('Practice <b>tonight</b>');
    await expect(page.locator('.mail-log .mail-link')).toContainText(name);
    await expect(page.locator('.mail-log .mail-link')).toHaveAttribute('data-email', address);
    await expect(page.locator('#teamMailContent b')).toHaveCount(0);
  });

  test('Add & deliver puts a stranger in the directory and sends the message on', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    await receive(request, `${slug}@${DOMAIN}`, 'A second question');
    await receive(request, `${slug}@${DOMAIN}`, 'Practice');
    await openEmailLists(page);
    await expect(page.locator('.mail-held [data-action="release-add"]')).toHaveCount(2);
    await expect(page.locator('[data-section="directory"]')).not.toContainText(STRANGER.email);

    const answers = ['other', STRANGER.name];
    page.on('dialog', dialog => dialog.accept(answers.shift()));
    await page.locator('.mail-held', { hasText: 'Practice' }).locator('[data-action="release-add"]').click();
    const other = page.locator('.mail-held');
    await expect(other).toHaveCount(1);
    await expect(page.locator('[data-section="directory"]')).toContainText(STRANGER.email);
    // Their other message is not to add them a second time.
    await expect(other.locator('.member-name')).toHaveText('A second question');
    await expect(other.locator('.mail-reason')).toHaveText('Sender was not active in the directory when it came');
    await expect(other.locator('[data-action="release-add"]')).toHaveCount(0);
    await expect(other.locator('[data-action="release"]')).toHaveCount(1);
    const latest = page.locator('.mail-log tr').first();
    await expect(latest).toContainText('Practice');
    await expect(latest).toContainText('to 2 recipients');       // Nora, and the sender
    expect(answers, 'both questions were asked').toEqual([]);
  });

  test('an address saved in place in the directory changes what the row says, and closes nothing', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    await receive(request, `${slug}@${DOMAIN}`, 'Practice');
    await receive(request, `${slug}@${DOMAIN}`, 'Something else', 'Hello.', 'Zoe', 'zoe@example.com');
    await openEmailLists(page);
    const nora = page.locator('[data-section="directory"] .member-item', { hasText: 'nora@example.com' });
    await nora.locator('[data-action="edit-contact"]').click();
    const message = page.locator('.mail-held', { hasText: 'Practice' });
    await expect(message.locator('.mail-reason')).toHaveText('Sender not in the directory');
    await message.locator('[data-action="preview-held"]').click();
    await expect(message.locator('.mail-held-preview')).toHaveText('Is practice on tonight?');
    const other = page.locator('.mail-held', { hasText: 'Something else' });
    await other.evaluate(row => row.setAttribute('data-test-same-row', ''));

    // It was Nora, from a second address, which is added to her entry.
    const emails = page.locator('.mail-contact-editor input[name="emails"]');
    await emails.fill(`nora@example.com, ${STRANGER.email}`);
    await emails.press('Tab');
    await expect(message.locator('.mail-reason')).toHaveText('Sender was not active in the directory when it came');
    await expect(message.locator('[data-action="release-add"]')).toHaveCount(0);
    await expect(message.locator('.mail-held-preview')).toBeVisible();
    await expect(message.locator('.mail-held-preview')).toHaveText('Is practice on tonight?');
    await expect(emails, 'her entry is still being edited').toBeVisible();
    await expect(other.locator('.mail-reason')).toHaveText('Sender not in the directory');

    // And taken out again.
    await emails.fill('nora@example.com');
    await emails.press('Tab');
    await expect(message.locator('.mail-reason')).toHaveText('Sender not in the directory');
    await expect(message.locator('[data-action="release-add"]')).toHaveCount(1);
    await message.locator('[data-action="preview-held"]').click();
    await expect(message.locator('.mail-held-preview')).toBeHidden();
    await expect(other, 'a row that says the same as before is not drawn again').toHaveAttribute('data-test-same-row', '');
  });

  test('Add & deliver waits for an address that is being saved, and adds nobody twice', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    await receive(request, `${slug}@${DOMAIN}`, 'Practice');
    await openEmailLists(page);
    await page.locator('[data-section="directory"] .member-item', { hasText: 'nora@example.com' })
      .locator('[data-action="edit-contact"]').click();
    const message = page.locator('.mail-held');
    await expect(message.locator('[data-action="release-add"]')).toHaveCount(1);
    await page.route(/\/mail\/contacts\//, async route => {
      await new Promise(done => setTimeout(done, 400));
      await route.continue();
    });
    const asked: string[] = [];
    page.on('dialog', dialog => { asked.push(dialog.message()); return dialog.dismiss(); });

    // The press leaves the field, which saves it, and is on the button too.
    await page.locator('.mail-contact-editor input[name="emails"]').fill(`nora@example.com, ${STRANGER.email}`);
    await message.locator('[data-action="release-add"]').click();
    await expect(message.locator('.mail-reason')).toHaveText('Sender was not active in the directory when it came');
    await expect(message.locator('[data-action="release-add"]')).toHaveCount(0);
    // The screen takes the next press only once it is done with that one.
    await expect(async () => {
      await message.locator('[data-action="preview-held"]').click();
      await expect(message.locator('.mail-held-preview')).toHaveText('Is practice on tonight?', { timeout: 500 });
    }).toPass({ timeout: 10_000 });
    expect(asked, 'no question which role to add them as').toEqual([]);
    await expect(page.locator('[data-section="directory"] .member-item', { hasText: STRANGER.email })).toHaveCount(1);
  });

  test('a delivery the server will not make: its sentence, and the message stays', async ({ page, request }) => {
    const slug = await teamWithLists(page);
    expect(await receive(request, `players-${slug}@${DOMAIN}`, 'Practice')).toMatchObject([{ reason: 'list-disabled' }]);
    await openEmailLists(page);
    await expect(page.locator('.mail-held .mail-reason')).toHaveText('List is turned off');

    const [dialog] = await Promise.all([
      page.waitForEvent('dialog'),
      page.locator('.mail-held [data-action="release"]').click({ noWaitAfter: true }),
    ]);
    expect(dialog.message()).toBe('This list is turned off. Turn it on, then deliver the message.');
    await dialog.accept();
    await expect(page.locator('.mail-held')).toHaveCount(1);
  });
});

test('the icons of the screen can be seen on their cards, in either theme', async ({ page, request }) => {
  const slug = await teamWithLists(page);
  await receive(request, `${slug}@${DOMAIN}`, 'Practice');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(async (to) => {
      const { setPreference, applyTheme } = await import('/utils/theme.js');
      setPreference(to);
      applyTheme(to);
    }, theme);
    await openEmailLists(page);
    await expect(page.locator('.mail-held')).toHaveCount(1);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    // Each icon's contrast with the nearest background painted behind it.
    const contrasts = () => page.locator('#teamMailContent .icon-button:visible').evaluateAll(buttons => buttons.map((button) => {
      const rgb = (colour: string) => (colour.match(/[\d.]+/g) || []).map(Number);
      const luminance = (colour: string) => {
        const [r, g, b] = rgb(colour).map(v => (v / 255 <= 0.03928 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      let behind: Element | null = button;
      while (behind && rgb(getComputedStyle(behind).backgroundColor)[3] === 0) behind = behind.parentElement;
      const [light, dark] = [luminance(getComputedStyle(button).color), luminance(getComputedStyle(behind!).backgroundColor)]
        .sort((a, b) => b - a);
      return [button.getAttribute('data-action') || 'copy', Math.round(((light + 0.05) / (dark + 0.05)) * 10) / 10] as const;
    }));
    // A colour fades in when the theme changes.
    await expect.poll(async () => (await contrasts()).filter(([, ratio]) => ratio < 3), { message: `too faint in the ${theme} theme` }).toEqual([]);
    expect(new Set((await contrasts()).map(([what]) => what)))
      .toEqual(new Set(['copy', 'preview-held', 'discard', 'edit-contact', 'toggle-status', 'remove-contact']));
    // The ones that take something away are red, and no other is.
    const red = await page.locator('#teamMailContent').evaluate((content) => {
      const probe = content.appendChild(document.createElement('i'));
      probe.style.color = 'var(--color-danger)';
      const danger = getComputedStyle(probe).color;
      probe.remove();
      return [...content.querySelectorAll('.icon-button')].filter(b => getComputedStyle(b).color === danger).map(b => b.getAttribute('data-action'));
    });
    expect(new Set(red), `red in the ${theme} theme`).toEqual(new Set(['discard', 'remove-contact']));
  }
});

test('the activity log says in words why a message did not go out', async ({ page, request }) => {
  const slug = await teamWithLists(page);
  await receive(request, `${slug}@${DOMAIN}`, 'Practice');
  const rows = [
    { action: 'quarantined', reason: 'unverified-sender', words: 'Could not confirm who sent it (it may still be genuine)' },
    { action: 'quarantined', reason: 'sender-hourly-limit', words: 'This sender\'s limit for one hour was reached' },
    { action: 'dropped', reason: 'held-mail-full', words: 'Discarded: no room for more held messages' },
    { action: 'dropped', reason: 'no-recipients', words: 'Nobody is on this list' },
    { action: 'dropped', reason: 'headers-too-long', words: 'The technical lines at its top are too long to pass on' },
    { action: 'dropped', reason: 'spam', words: 'The mail service marked it as spam' },
    { action: 'failed', reason: 'the <i>provider\'s</i> own words', words: 'the <i>provider\'s</i> own words' },
    { action: 'dropped', reason: null, words: 'dropped' },
  ];
  await page.route(/\/mail\/log\?/, async (route) => {
    const response = await route.fetch();
    const { entries } = await response.json();
    const made = rows.map((row, i) => ({ ...entries[0], id: `l${i}`, action: row.action, reason: row.reason }));
    return route.fulfill({ response, json: { entries: [...entries, ...made], count: entries.length + made.length } });
  });
  await openEmailLists(page);

  const what = page.locator('.mail-log tr td:last-child');
  // The server's own row for the held message comes first.
  await expect(what).toHaveText(['Sender not in the directory, or not active', ...rows.map(row => row.words)]);
  await expect(page.locator('.mail-log i')).toHaveCount(0);
});

test('a long reason wraps in its own column of the activity log, and leaves the others their width', async ({ page, request }) => {
  const slug = await teamWithLists(page);
  await receive(request, `${slug}@${DOMAIN}`, 'Practice on Thursday');
  let reason = 'Nobody is on this list';
  await page.route(/\/mail\/log\?/, async (route) => {
    const response = await route.fetch();
    const { entries } = await response.json();
    const failed = { ...entries[0], id: 'l1', action: 'failed', reason };
    return route.fulfill({ response, json: { entries: [...entries, failed], count: entries.length + 1 } });
  });
  /** How wide each column but the last is. */
  const columns = async () => {
    await openEmailLists(page);
    await expect(page.locator('.mail-log tr td:last-child').last()).toHaveText(reason);
    return page.locator('.mail-log tr').first().locator('td:not(:last-child)')
      .evaluateAll(cells => cells.map(cell => cell.getBoundingClientRect().width));
  };
  for (const width of [375, 1200]) {
    await page.setViewportSize({ width, height: 812 });
    reason = 'Nobody is on this list';
    const beside = await columns();
    reason = 'The provider did not take the message, and gave a reason that goes on for a good while. '.repeat(2).trim();
    const squeezed = (await columns()).map((now, i) => now / beside[i]);
    expect(Math.min(...squeezed), `at ${width}: ${squeezed.map(s => s.toFixed(2)).join(' ')}`).toBeGreaterThan(0.8);
  }
});

test('an address typed into the search box is asked about in a request\'s body, and is in no URL', async ({ page }) => {
  await teamWithLists(page);
  await openEmailLists(page);

  const asked: { method: string; url: string; body: string | null }[] = [];
  page.on('request', r => asked.push({ method: r.method(), url: r.url(), body: r.postData() }));
  const result = page.locator('#mailSearchResult');
  await page.fill('#mailPeopleSearch', STRANGER.email);
  await expect(result).toContainText(`${STRANGER.email} is not in the directory.`);
  await page.fill('#mailPeopleSearch', 'nora@example.com');
  await expect(result).toContainText('nora@example.com is the address of Nora (team manager).');
  await expect(result).toContainText('Receives: Everyone, Parents and Staff.');
  // An address asked about before is answered from what the page has.
  await page.fill('#mailPeopleSearch', STRANGER.email);
  await expect(result).toContainText(`${STRANGER.email} is not in the directory.`);

  const lookups = asked.filter(r => r.url.includes('/lookup'));
  expect(lookups.map(r => [r.method, new URL(r.url).search, r.body && JSON.parse(r.body)])).toEqual([
    ['POST', '', { email: STRANGER.email }],
    ['POST', '', { email: 'nora@example.com' }],
  ]);
  expect(asked.filter(r => /@|morgan|nora/i.test(decodeURIComponent(r.url))).map(r => r.url)).toEqual([]);
});

test('a long address in the search box breaks in the lines that say nobody matches it', async ({ page }) => {
  await teamWithLists(page);
  await openEmailLists(page);
  await page.locator('[data-search]').fill(`${'morgan'.repeat(10)}@${'practice'.repeat(7)}.example.com`);
  const lines = page.locator('.mail-search-count');
  await expect(lines).toHaveText([/^No people match/, /^No players match/]);
  for (const width of [320, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth), `the page at ${width}`).toBeLessThanOrEqual(width);
    const cutOff = await lines.evaluateAll(all => all.filter(line => line.scrollWidth > line.clientWidth).length);
    expect(cutOff, `lines with text beside their box at ${width}`).toBe(0);
  }
});

test('an address too long for its row in the directory breaks there, and a short one stays on its line', async ({ page }) => {
  await teamWithLists(page);                                    // with Nora, nora@example.com
  const long = `${'practice'.repeat(6)}@example.com`;
  expect(await mailRequest(page, '/contacts', 'POST', { kind: 'manager', name: 'Omar', emails: `omar@example.com, ${long}` })).toBe(200);
  // The long one is marked, and with two addresses on a row the mark names its own.
  await page.route(/\/mail$/, async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    const mail = await response.json();
    mail.contacts.find((c: { name: string }) => c.name === 'Omar').bounces = { [long]: { kind: 'hard', at: '2026-12-29T18:00:00Z', count: 1 } };
    return route.fulfill({ response, json: mail });
  });
  await openEmailLists(page);
  const rows = page.locator('[data-section="directory"] .member-item');
  await expect(rows.locator('.member-name')).toHaveText([/^Nora/, /^Omar/]);
  await expect(rows.nth(1).locator('.mail-flag')).toContainText(long);
  for (const width of [320, 375, 1024]) {
    await page.setViewportSize({ width, height: 800 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth), `the page at ${width}`).toBeLessThanOrEqual(width);
    const outside = await rows.evaluateAll(all => all.flatMap(row => [...row.querySelectorAll('.member-role, .mail-flag, button')]
      .filter(part => part.getBoundingClientRect().right > row.getBoundingClientRect().right)
      .map(part => `${row.querySelector('.member-name')!.firstChild!.textContent!.trim()}: ${part.textContent!.trim() || part.getAttribute('data-action')}`)));
    expect(outside, `what is outside its row at ${width}`).toEqual([]);
    const lines = await rows.first().locator('.member-email').evaluate((address) => {
      const text = document.createRange();
      text.selectNodeContents(address);
      return text.getClientRects().length;
    });
    expect(lines, `the lines of the short address at ${width}`).toBe(1);
  }
});
