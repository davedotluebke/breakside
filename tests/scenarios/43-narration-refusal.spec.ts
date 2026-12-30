/**
 * A refused narration request (narration/refusalWords.js and its callers)
 *
 * When the server refuses a narration request it says why in one sentence,
 * and that sentence is what the coach reads. An answer with no sentence in it
 * is told by its status, and nothing of its body is shown.
 * tests/unit/refusalWords.test.mjs pins what counts as a sentence; this is
 * the toast on each route, to the character:
 *
 *   - /token, through the mic button: for a line, for a play and for the
 *     squads, each behind its own opening. No socket is opened, and the
 *     button is back at rest
 *   - /finalize, after a recording through the real engine
 *   - /lineup: the sentence; a 503 and a 404 in the app's own words, whatever
 *     the body says; a 422, whose `detail` is a list, by its number
 *   - /squads, over the squad picker
 *   - a page of HTML from a proxy, on /token and /finalize: the number alone
 *
 * Every one of these toasts is text, with no element in it. One with a
 * sentence stays for eight seconds, one without for the default four.
 *
 * The microphone and the recognizer are helpers/fakeRealtime.ts; the four
 * routes are answered inside the page, so no model, no key and no real
 * refusal is needed.
 */
import { test, expect, Page } from '@playwright/test';
import {
  goToApp, setupTeamWithPlayers, startGame, selectAllPlayers, startPoint, DEFAULT_PLAYERS,
} from '../helpers/app';
import { installFakeRealtime, serverSays, committed, delta, completed, commitsSent, EMPTY_COMMIT } from '../helpers/fakeRealtime';

const SENTENCE = 'Please wait a moment and try again.';
/** What a proxy says when the server behind it does not answer. */
const HTML_PAGE = '<html>\r\n<head><title>502 Bad Gateway</title></head>\r\n<body>\r\n'
  + '<center><h1>502 Bad Gateway</h1></center>\r\n</body>\r\n</html>\r\n';

const WITH_SENTENCE_MS = 8000;
const DEFAULT_MS = 4000;

type Route = 'token' | 'finalize' | 'lineup' | 'squads';

const mic = (page: Page) => page.locator('#narrationMicBtn');

/** What a tap on the mic would record now: 'event', 'lineup' or 'squads'. */
const expectTarget = (page: Page, name: string) =>
  expect.poll(() => page.evaluate(() => (window as any).narrationMicButton._currentTargetName())).toBe(name);

/**
 * A short tap. The button has no click listener, only press and release; the
 * two go out together, so that a slow machine cannot make a long press of it.
 */
async function tapMic(page: Page) {
  await mic(page).evaluate((button) => {
    for (const type of ['mousedown', 'mouseup']) {
      button.dispatchEvent(new MouseEvent(type, { button: 0, bubbles: true, cancelable: true }));
    }
  });
}

/** The first tap on a device, which asks before any audio leaves it. */
async function firstTap(page: Page) {
  await tapMic(page);
  await expect(page.locator('#narrationDisclosureModal')).toBeVisible();
  await page.locator('#narrationDisclosureEnableBtn').click();
}

/**
 * Answer the narration routes inside the page. window.__answers holds what a
 * route answers with; a route not in it goes on to whatever was there before.
 * Call this after installFakeRealtime(), which answers every token request
 * with a token: the wrapper installed last is asked first.
 *
 * window.__timers holds how long each timer was set for, by its id, so that a
 * test can tell how long a toast is to stay without waiting for it to go.
 */
async function answerInPage(page: Page) {
  await page.addInitScript(() => {
    const w = window as any;
    w.__answers = {};
    w.__asked = [];
    const inner = window.fetch.bind(window);
    window.fetch = (input: any, init?: any) => {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const route = (url.match(/\/api\/narration\/(\w+)$/) || [])[1];
      const answer = route && w.__answers[route];
      if (!answer) return inner(input, init);
      w.__asked.push(route);
      return Promise.resolve(new Response(answer.body, {
        status: answer.status, headers: { 'Content-Type': answer.type },
      }));
    };

    w.__timers = {};
    const setTimer = window.setTimeout.bind(window) as any;
    (window as any).setTimeout = (fn: any, ms?: number, ...args: any[]) => {
      const id = setTimer(fn, ms, ...args);
      w.__timers[id] = ms;
      return id;
    };
  });
}

/** From here on `route` answers this: an object as JSON, a string as a page. */
async function refuse(page: Page, route: Route, status: number, body: Record<string, unknown> | string) {
  const answer = typeof body === 'string'
    ? { status, body, type: 'text/html' }
    : { status, body: JSON.stringify(body), type: 'application/json' };
  await page.evaluate(([r, a]) => { (window as any).__answers[r] = a; }, [route, answer] as const);
}

/** The route of every request answered here so far. */
const asked = (page: Page) => page.evaluate(() => (window as any).__asked);

/** How many sockets to the recognizer the page has opened. */
const socketsOpened = (page: Page) => page.evaluate(() => (window as any).__rt.sockets.length);

/**
 * The one error toast on screen says exactly this, as text, and is to stay
 * this long. Closes it, so that the next one is alone again.
 */
async function expectErrorToast(page: Page, words: string, stayMs: number) {
  const toast = page.locator('#toastContainer .toast-error');
  await expect(toast).toHaveCount(1);
  const message = toast.locator('.toast-message');
  await expect(message).toHaveText(words);
  expect(await message.evaluate((el) => el.textContent), 'to the character').toBe(words);
  await expect(message.locator('*'), 'the message is text: no element in it').toHaveCount(0);
  expect(await toast.evaluate((el) => (window as any).__timers[(el as HTMLElement).dataset.timeoutId || '']),
    `how long "${words}" stays`).toBe(stayMs);
  await toast.locator('.toast-close').click();
  await expect(toast).toHaveCount(0);
}

/** The names ticked on the Line tab, sorted. */
const selected = (page: Page) =>
  page.locator('#panelActivePlayersTable tbody input.active-checkbox').evaluateAll((els) => els
    .filter((e) => (e as HTMLInputElement).checked)
    .map((e) => (e as HTMLElement).dataset.playerName || '')
    .sort());

test.describe('a refused narration request', () => {
  test.beforeEach(async ({ page }) => {
    await installFakeRealtime(page);
    await answerInPage(page);
    await goToApp(page);
  });

  test('no token, for a line and for a play: the mic button\'s opening and the server\'s sentence', async ({ page }) => {
    await setupTeamWithPlayers(page, 'Night Owls');
    await startGame(page, 'offense');
    await refuse(page, 'token', 429, { detail: SENTENCE });

    // Between points the mic is for the next line.
    await expectTarget(page, 'lineup');
    await firstTap(page);
    await expectErrorToast(page, `Lineup narration failed to start: ${SENTENCE}`, WITH_SENTENCE_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);

    // In a point, off the Line tab, it is for the play.
    await selectAllPlayers(page);
    await startPoint(page);
    await expectTarget(page, 'event');
    await tapMic(page);
    await expectErrorToast(page, `Narration failed to start: ${SENTENCE}`, WITH_SENTENCE_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);

    // A page of HTML in place of the server's answer: its number, none of it.
    await refuse(page, 'token', 502, HTML_PAGE);
    await tapMic(page);
    await expectErrorToast(page, 'Narration failed to start: Token fetch failed (502)', DEFAULT_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);

    // Three taps, three requests, and it never came to a socket.
    expect(await asked(page)).toEqual(['token', 'token', 'token']);
    expect(await socketsOpened(page)).toBe(0);
  });

  test('a refused /finalize, after a recording through the real engine', async ({ page }) => {
    await setupTeamWithPlayers(page, 'Night Owls');
    await startGame(page, 'offense');
    await selectAllPlayers(page);
    await startPoint(page);
    await expectTarget(page, 'event');
    await page.evaluate(async () => {
      const { narrationEventBus } = await import('/narration/eventBus.js');
      (window as any).__finalized = [];
      narrationEventBus.subscribe('narrationFinalized', (p: any) =>
        (window as any).__finalized.push({ transcript: p.transcript, operations: p.operations, error: p.error }));
    });

    /** Tap, say this, tap: the engine sends it to /finalize. */
    const narrate = async (tap: (page: Page) => Promise<void>, said: string) => {
      await tap(page);
      await expect(mic(page)).toHaveClass(/mic-recording/);
      await serverSays(page, committed('u1'), delta('u1', said), completed('u1', said));
      const commitsBefore = await commitsSent(page);
      await tapMic(page);
      await expect.poll(() => commitsSent(page)).toBe(commitsBefore + 1);
      await serverSays(page, EMPTY_COMMIT);
    };

    await refuse(page, 'finalize', 429, { detail: SENTENCE });
    await narrate(firstTap, 'Alice throws to Bob.');
    await expectErrorToast(page, `Narration processing failed — no events added. ${SENTENCE}`, WITH_SENTENCE_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);

    await refuse(page, 'finalize', 502, HTML_PAGE);
    await narrate(tapMic, 'Bob throws to Carol.');
    await expectErrorToast(page, 'Narration processing failed (502) — no events added', DEFAULT_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);

    // What the clip recorder hears of the two: the words said, and the status.
    expect(await asked(page)).toEqual(['finalize', 'finalize']);
    expect(await page.evaluate(() => (window as any).__finalized)).toEqual([
      { transcript: 'Alice throws to Bob.', operations: [], error: 'HTTP 429' },
      { transcript: 'Bob throws to Carol.', operations: [], error: 'HTTP 502' },
    ]);
  });

  test('a refused /lineup: the sentence, or the app\'s own words, and the line stays as it was', async ({ page }) => {
    await setupTeamWithPlayers(page, 'Night Owls');
    await startGame(page, 'offense');
    for (const name of ['Alice', 'Bob']) {
      await page.locator(`#panelActivePlayersTable input.active-checkbox[data-player-name="${name}"]`).check();
    }
    /** The real request, from typed words. Resolves once the answer is dealt with. */
    const narrate = () => page.evaluate(() => (window as any).lineupNarration._narrate('Carol in for Bob'));

    await refuse(page, 'lineup', 429, { detail: SENTENCE });
    expect(await narrate()).toBe(true);
    await expectErrorToast(page, `Lineup processing failed — selection unchanged. ${SENTENCE}`, WITH_SENTENCE_MS);

    // The sentence is shown as text: what reads like markup stays as it is.
    await refuse(page, 'lineup', 413, { detail: 'Say it in two parts &amp; try again.' });
    expect(await narrate()).toBe(true);
    await expectErrorToast(page,
      'Lineup processing failed — selection unchanged. Say it in two parts &amp; try again.', WITH_SENTENCE_MS);

    // Two statuses have words of the app's own, and a sentence in the body
    // does not replace them.
    await refuse(page, 'lineup', 503, { detail: SENTENCE });
    expect(await narrate()).toBe(true);
    await expectErrorToast(page,
      'Lineup processing failed (not configured on the server) — selection unchanged', DEFAULT_MS);
    await refuse(page, 'lineup', 404, { detail: SENTENCE });
    expect(await narrate()).toBe(true);
    await expectErrorToast(page,
      'Lineup processing failed (server needs an update) — selection unchanged', DEFAULT_MS);

    // A request that did not validate is answered with a list.
    await refuse(page, 'lineup', 422, {
      detail: [{ type: 'missing', loc: ['body', 'roster'], msg: 'Field required', input: {} }],
    });
    expect(await narrate()).toBe(true);
    await expectErrorToast(page, 'Lineup processing failed (422) — selection unchanged', DEFAULT_MS);

    expect(await asked(page)).toEqual(['lineup', 'lineup', 'lineup', 'lineup', 'lineup']);
    expect(await selected(page)).toEqual(['Alice', 'Bob']);
  });

  test('over the squad picker: no token, and a refused /squads', async ({ page }) => {
    // The card is found by the team's name, and a retry's backend still has
    // the first attempt's team.
    const team = `Night Owls ${Date.now().toString(36)}`;
    await setupTeamWithPlayers(page, team);
    await page.click('#backFromStartGameBtn');
    const card = page.locator('#cloudTeamsList .team-section', {
      has: page.locator('.team-header-name', { hasText: team }),
    });
    await expect(card).toBeVisible({ timeout: 15_000 });
    if (!(await card.locator('.team-games-container').isVisible())) {
      await card.locator('.team-header').click();
    }
    await card.locator('.new-scrimmage-btn').click();
    await expect(page.locator('#scrimmagePickerBody tr[data-player-id]')).toHaveCount(DEFAULT_PLAYERS.length);
    const picks = () => page.locator('#scrimmagePickerBody tr[data-player-id]').evaluateAll((rows) =>
      rows.map((r) => (r.querySelector('.scrimmage-pick.on') as HTMLElement | null)?.dataset.squad || null));
    const dealt = await picks();
    expect(dealt, 'the picker opens with everyone dealt').not.toContain(null);

    await refuse(page, 'token', 429, { detail: SENTENCE });
    await expectTarget(page, 'squads');
    await firstTap(page);
    await expectErrorToast(page, `Squad narration failed to start: ${SENTENCE}`, WITH_SENTENCE_MS);
    await expect(mic(page)).toHaveClass(/mic-idle/);
    expect(await socketsOpened(page)).toBe(0);

    await refuse(page, 'squads', 429, { detail: SENTENCE });
    expect(await page.evaluate(() => (window as any).squadNarration._narrate('Everyone on Dark'))).toBe(true);
    await expectErrorToast(page, `Squad processing failed — squads unchanged. ${SENTENCE}`, WITH_SENTENCE_MS);
    expect(await asked(page)).toEqual(['token', 'squads']);
    expect(await picks()).toEqual(dealt);
  });
});
