/**
 * Shown as typed
 *
 * A team, opponent, squad or player name, a jersey number, a team symbol, a
 * score, an id: each is a value, and whatever characters it holds, the screen
 * that shows it shows it as text. Screens that build their markup as a string
 * pass every such value through the one escaper (utils/escapeHtml.js), which
 * is safe both as element text and inside a quoted attribute; the game header
 * builds its nodes directly. See ARCHITECTURE.md § Markup and text.
 *
 * Each test puts a value with every character that means something to markup
 * (& < > " ') where a name or a number belongs and checks three things: the
 * text on screen is the value as typed, no element was made out of it, and
 * an attribute that carries it reads back as exactly that value.
 *
 * Toasts are pinned in 30-toast-text.
 */
import { test, expect, Page } from '@playwright/test';
import {
  goToApp, createTeam, openEditRoster, addPlayer, backToStartGame,
  startGame, selectAllPlayers, startPoint, DEFAULT_PLAYERS,
} from '../helpers/app';
import { TEST_PARAMS } from '../helpers/constants';

// Building a team and a roster before the first assertion runs long on a
// loaded machine.
test.describe.configure({ timeout: 60_000 });

const ODD_NAME = `Sam "Sky" <b>O'Neil</b> & Co`;
const ODD_NUMBER = '7<i>';
// Short enough (six characters) for the header's large slot.
const ODD_SHORT = `<u>R"'`;

const FIELD = '#panel-playByPlayField-content';

/** The attribute names an element carries, sorted. */
const attributeNames = (el: Element) => el.getAttributeNames().sort();

/** A one-pixel picture in the inline form team icons are stored in. */
const INLINE_ICON =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

async function tapField(page: Page, lengthFrac: number, widthFrac: number) {
  const box = await page.locator(`${FIELD} #fpField`).boundingBox();
  if (!box) throw new Error('#fpField not visible');
  const landscape = box.width >= box.height;
  const fx = landscape ? lengthFrac : widthFrac;
  const fy = landscape ? widthFrac : lengthFrac;
  await page.mouse.click(box.x + box.width * fx, box.y + box.height * fy);
}

/**
 * A game on the Log tab with one play placed on the field. A game with a
 * place in it is the usual game, and it is the one where the Log has a second
 * writer: the replay view, which marks the line it is at and the lines after
 * it. The log is given a window too small to hold its lines, as a long game's
 * log has, so that it has a place to lose.
 *
 * With `coach` and `team`, as a coach of that name with a team of that name
 * (ownCoachAndTeam() below says why a test wants its own). With `passes`,
 * more placed plays: each a player's name and where on the field the catch is.
 */
async function logTabWithOnePlacedPlay(page: Page, own: { coach?: string, team?: string, passes?: [string, number, number][] } = {}) {
  if (own.coach) {
    await page.goto(`/?${TEST_PARAMS}&testUserId=${own.coach}`);
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
  } else {
    await goToApp(page);
  }
  await createTeam(page, own.team || 'Test Team');
  await openEditRoster(page);
  for (const p of DEFAULT_PLAYERS.slice(0, 6)) {
    await addPlayer(page, p.name, p.number, p.gender);
  }
  await addPlayer(page, ODD_NAME, '9', 'FMP');
  await backToStartGame(page);
  await startGame(page, 'offense');
  await selectAllPlayers(page);
  await startPoint(page);
  // Let the post-start cloud-sync echo land before the first gesture.
  await page.waitForTimeout(4_500);

  await page.click('button[data-tab="field"]');
  await expect(page.locator(`${FIELD} #fpField`)).toBeVisible({ timeout: 5_000 });
  await page.locator(`${FIELD} .fp-chip`).filter({ hasText: 'Sam' }).click();
  await tapField(page, 0.30, 0.40);
  await expect(page.locator(`${FIELD} .fp-statusbar`)).toContainText('has the disc', { timeout: 5_000 });
  // More placed plays, each a pass to another place on the field: something
  // for a replay to move the disc along.
  for (const [name, x, y] of own.passes || []) {
    await page.locator(`${FIELD} .fp-chip`).filter({ hasText: name }).click();
    await tapField(page, x, y);
    await expect(page.locator(`${FIELD} .fp-statusbar`)).toContainText(`${name} has the disc`, { timeout: 5_000 });
  }
  // Let the sync that follows the gesture land: the server holds the play,
  // and nothing changes the log behind the checks that follow.
  await page.waitForTimeout(4_500);

  await page.click('#headerSegControl button[data-tab="log"]');
  const log = page.locator('#gameLogEvents');
  const lines = log.locator('[data-entry]');
  // The replay view is there and has marked a line: what the element holds
  // is no longer the markup that was written into it.
  await expect(log.locator('[data-entry].rv-cur')).toHaveCount(1);
  await log.evaluate((el) => { el.style.flex = 'none'; el.style.height = '40px'; });
  return { log, lines };
}

/**
 * A coach and a team that belong to this run of this test alone.
 *
 * Copies of a test that run side by side (--repeat-each) start in step, to
 * the millisecond. As one coach with teams of one name they get in each
 * other's way: a team is found on the Teams screen by its name, and a game's
 * id is its team, its opponent and the millisecond it was started, so two
 * copies can be handed one game and see each other's plays. A copy in
 * another worker, a repeat and a retry each get their own.
 */
function ownCoachAndTeam(word: string) {
  const info = test.info();
  const tag = `${info.workerIndex}-${info.repeatEachIndex}-${info.retry}-${Date.now().toString(36)}`;
  return { coach: `${word.toLowerCase()}-coach-${tag}`, team: `${word} Team ${tag}` };
}

/** Who the last play of the game on screen says caught the disc. */
const lastReceiver = (page: Page) => page.evaluate(async () => {
  const { currentGame } = await import('/utils/helpers.js');
  const game = currentGame();
  const point = game.points[game.points.length - 1];
  const possession = point.possessions[point.possessions.length - 1];
  const event = possession.events[possession.events.length - 1];
  return event.receiver ? event.receiver.name : null;
});

/**
 * Correct the play the replay is on, from its editor: another receiver.
 *
 * The replay has to be working on the plays the game holds now, not on ones
 * it held before, and its editor shows which: it changes a play only if that
 * play is in the game, and says so when it is not.
 */
async function correctReceiverFromTheLog(page: Page, name: string) {
  await page.click('.rv-editbtn');
  const sheet = page.locator('.rv-edit');
  await expect(sheet).toBeVisible();
  const chip = sheet.locator(`.rv-edit-row[data-role="receiver"] .fp-chip[data-pname="${name}"]`);
  await expect(chip).toBeVisible();
  // The tap and the look at the game are one turn of the page's script, so
  // what is read is what the editor itself wrote into the game on screen. A
  // correction made to some other copy of the game, sent to the server and
  // pulled back a moment later, reads the same after a wait; it is not what
  // is meant here, and with no network it would never arrive.
  const receiver = await chip.evaluate(async (el) => {
    const { currentGame } = await import('/utils/helpers.js');
    (el as HTMLElement).click();
    const game = currentGame();
    const point = game.points[game.points.length - 1];
    const possession = point.possessions[point.possessions.length - 1];
    const event = possession.events[possession.events.length - 1];
    return event.receiver ? event.receiver.name : null;
  });
  expect(receiver, 'the tap changed the play in the game on screen').toBe(name);
  await expect(page.locator('#toastContainer .toast').filter({ hasText: 'no longer in the game' })).toHaveCount(0);
}

test.describe('shown as typed', () => {
  test('the Field tab: a player chip, its number, and the status line', async ({ page }) => {
    await goToApp(page);
    await createTeam(page, 'Test Team');
    await openEditRoster(page);
    for (const p of DEFAULT_PLAYERS.slice(0, 6)) {
      await addPlayer(page, p.name, p.number, p.gender);
    }
    await addPlayer(page, ODD_NAME, '9', 'FMP');
    await backToStartGame(page);
    await startGame(page, 'offense');
    await selectAllPlayers(page);
    await startPoint(page);

    // Let the post-start cloud-sync echo land before the first gesture (as
    // in 06-field-throw-classification).
    await page.waitForTimeout(4_500);

    // The roster form only takes digits for a number; a synced roster holds
    // whatever the document says.
    await page.evaluate(async ({ name, number }) => {
      const { currentTeam } = await import('/store/storage.js');
      currentTeam.teamRoster.find((p: any) => p.name === name).number = number;
    }, { name: ODD_NAME, number: ODD_NUMBER });

    await page.click('button[data-tab="field"]');
    await expect(page.locator(`${FIELD} #fpField`)).toBeVisible({ timeout: 5_000 });

    const chip = page.locator(`${FIELD} .fp-chip`).filter({ hasText: 'Sam' });
    await expect(chip).toHaveCount(1);
    await expect(chip.locator('.fp-nm')).toHaveText(ODD_NAME);
    await expect(chip.locator('.fp-num')).toHaveText(ODD_NUMBER);
    await expect(chip.locator('.fp-nm *, .fp-num *'), 'a name or a number has no elements in it').toHaveCount(0);
    expect(await chip.evaluate(el => (el as HTMLElement).dataset.pname)).toBe(ODD_NAME);
    expect((await chip.evaluate(attributeNames)).filter(n => n !== 'style')).toEqual(['class', 'data-pname']);
    // Every chip is still one of the seven players, nothing more.
    await expect(page.locator(`${FIELD} .fp-chip:not(.unknown)`)).toHaveCount(7);

    // Tap the chip, then the field: the pickup is recorded for that player
    // (the name read back from the chip is the name looked up), and the
    // status line names them.
    await chip.click();
    await tapField(page, 0.30, 0.40);
    const status = page.locator(`${FIELD} .fp-statusbar`);
    await expect(status).toContainText(`${ODD_NAME} has the disc`, { timeout: 5_000 });
    await expect(status.locator('b')).toHaveCount(1);
    await expect(status.locator('b')).toHaveText(ODD_NAME);
    await expect(status.locator('i, u')).toHaveCount(0);
  });

  test('the Log tab: a name is text, and a log with nothing new is left as it is', async ({ page }) => {
    const { log, lines } = await logTabWithOnePlacedPlay(page, ownCoachAndTeam('Log'));
    // The point's roster line lists the seven players, this one among them.
    await expect(lines.filter({ hasText: ODD_NAME })).not.toHaveCount(0);
    await expect(log.locator('b, i, u'), 'no element was made out of a name').toHaveCount(0);

    // The app refreshes the log often (after every pull of the server's copy
    // that it takes in, with every toast, after every event). With
    // nothing new to show it must leave the lines alone: rebuilding them
    // throws the coach's place in the log back to the bottom each time.
    // So: read back to the top, as a coach does; a mark on the first line's
    // element is gone if the lines were rebuilt, and the place is lost if
    // the log was scrolled.
    //
    // Each look is made in one turn of the page's script (to the top, mark
    // the line, refresh, look). The app has a clock of its own: a change of
    // roles re-applies the open tab, which takes the Log to its foot, and
    // that must not come between a refresh and the look at what it did.
    const lineCount = await lines.count();
    expect(await log.evaluate(el => el.scrollHeight > el.clientHeight + 40), 'the log is long enough to scroll').toBe(true);
    const refreshes = await page.evaluate(() => {
      const el = document.getElementById('gameLogEvents')!;
      const firstLine = () => el.querySelector('[data-entry]') as any;
      el.scrollTop = 0;
      firstLine().keptByTest = true;
      const seen: Array<{ kept: boolean, top: number }> = [];
      for (let i = 0; i < 3; i++) {
        (window as any).updateGameLogEvents();
        seen.push({ kept: firstLine().keptByTest === true, top: el.scrollTop });
      }
      return seen;
    });
    expect(refreshes).toHaveLength(3);
    refreshes.forEach((seen, i) => {
      expect(seen.kept, `the first line is the same element after refresh ${i + 1}`).toBe(true);
      expect(seen.top, `the log is where the coach left it after refresh ${i + 1}`).toBe(0);
    });
    await expect(lines).toHaveCount(lineCount);
    // The whole-screen redraw that a sync sets off is the same story.
    const redraw = await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      const el = document.getElementById('gameLogEvents')!;
      const firstLine = () => el.querySelector('[data-entry]') as any;
      el.scrollTop = 0;
      firstLine().keptByTest = true;
      document.dispatchEvent(new CustomEvent('breakside:game-replaced', {
        detail: { gameId: currentGame().id, source: 'wake' },
      }));
      return { kept: firstLine().keptByTest === true, top: el.scrollTop };
    });
    expect(redraw.kept, 'the first line is the same element after a whole-screen refresh').toBe(true);
    expect(redraw.top, 'and the log is where the coach left it').toBe(0);

    // Lines that something else has rewritten are not taken for the app's
    // own: the next refresh puts the log back.
    await log.evaluate((el) => { el.innerHTML = '<div class="game-log-line">not the log</div>'; });
    // The lines written anew carry the replay's mark as soon as they are
    // there. Nothing was added to the game, so the replay, which is
    // following the game, has no step to take that would mark them later.
    const markedAtOnce = await page.evaluate(() => {
      (window as any).updateGameLogEvents();
      return document.querySelectorAll('#gameLogEvents [data-entry].rv-cur').length;
    });
    expect(markedAtOnce, 'the replay marked its line in the rebuilt log, in the same turn').toBe(1);
    await expect(lines).toHaveCount(lineCount);
    await expect(log).not.toContainText('not the log');
    await log.evaluate((el) => { el.scrollTop = 0; });
    await lines.first().evaluate(el => { (el as any).keptByTest = true; });

    // Something new does rebuild them, so the check above is not passing on
    // a log that never updates.
    await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      const { Possession, Other } = await import('/store/models.js');
      const game = currentGame();
      const point = game.points[game.points.length - 1];
      const possession = new Possession(true);
      possession.addEvent(new Other({ description: 'Checked by the test' }));
      point.addPossession(possession);
      (window as any).updateGameLogEvents();
    });
    await expect(log).toContainText('Checked by the test');
    expect(await lines.first().evaluate(el => (el as any).keptByTest === true),
      'the lines were rebuilt for the new event').toBe(false);
    // New lines carry no mark until the replay view is told of them.
    await expect(log.locator('[data-entry].rv-cur'), 'the replay marked its line in the rebuilt log').toHaveCount(1);
  });

  test('the Log tab: plays that come back from the server reading the same leave the lines standing, and the replay, paused on one, shows and edits it as it is now', async ({ page }) => {
    const { log, lines } = await logTabWithOnePlacedPlay(page, ownCoachAndTeam('Pulled'));
    const lineCount = await lines.count();
    expect(await log.evaluate(el => el.scrollHeight > el.clientHeight + 40), 'the log is long enough to scroll').toBe(true);

    // What a Line Coach's screen does whenever the server's copy moves:
    // take the server's copy, then redraw. (Its refresh loop redraws by
    // itself; the test asks for the same redraw through the game screen's
    // own listener. A screen that wakes takes the copy too, but is redrawn
    // only when a play has changed.) The plays come back as new objects that
    // read exactly as the old ones did.
    const pulled = await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      const { refreshGameStateFromCloud } = await import('/store/sync.js');
      const el = document.getElementById('gameLogEvents')!;
      const firstLine = () => el.querySelector('[data-entry]') as any;
      const game = currentGame();
      const pointBefore = game.points[game.points.length - 1];
      const result = await refreshGameStateFromCloud(game.id);
      // From here to the look, one turn of the page's script.
      el.scrollTop = 0;
      firstLine().keptByTest = true;
      document.dispatchEvent(new CustomEvent('breakside:game-replaced', {
        detail: { gameId: game.id, source: 'wake' },
      }));
      const now = currentGame();
      return {
        refreshed: result.refreshed,
        newObjects: now.points[now.points.length - 1] !== pointBefore,
        kept: firstLine().keptByTest === true,
        top: el.scrollTop,
      };
    });
    expect(pulled.refreshed, "the server's copy was taken").toBe(true);
    expect(pulled.newObjects, 'and its plays are new objects').toBe(true);
    expect(pulled.kept, 'the lines read the same, so they were left standing').toBe(true);
    expect(pulled.top, 'and the log is where the coach left it').toBe(0);
    await expect(lines).toHaveCount(lineCount);

    // A reader who taps a line has the replay paused on that play, and the
    // field shows it. Another device then moves the place of the catch: the
    // server's copy differs in a place only, which no line of the log
    // mentions. After the next pull the lines still stand, and the field
    // shows the play where it is now.
    await lines.last().click();
    const disc = () => page.evaluate(() => {
      const d = document.querySelector('.rv-root .rv-disc') as HTMLElement | null;
      return d && !d.hidden ? { left: d.style.left, top: d.style.top } : null;
    });
    const discBefore = await disc();
    expect(discBefore, 'the field shows the play').not.toBeNull();
    const moved = await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      const { authFetch, API_BASE_URL, refreshGameStateFromCloud } = await import('/store/sync.js');
      const el = document.getElementById('gameLogEvents')!;
      const firstLine = () => el.querySelector('[data-entry]') as any;
      const game = currentGame();
      const doc = await (await authFetch(`${API_BASE_URL}/api/games/${game.id}`)).json();
      const point = doc.points[doc.points.length - 1];
      const possession = point.possessions[point.possessions.length - 1];
      possession.events[possession.events.length - 1].to = { x: 0.3, y: 0.2 };
      const sent = await authFetch(`${API_BASE_URL}/api/games/${game.id}/sync`, {
        method: 'POST', body: JSON.stringify(doc),
      });
      const result = await refreshGameStateFromCloud(game.id);
      firstLine().keptByTest = true;
      document.dispatchEvent(new CustomEvent('breakside:game-replaced', {
        detail: { gameId: game.id, source: 'wake' },
      }));
      return { sent: sent.status, refreshed: result.refreshed, kept: firstLine().keptByTest === true };
    });
    expect(moved).toEqual({ sent: 200, refreshed: true, kept: true });
    expect(await disc(), 'the field shows the play where it is now').not.toEqual(discBefore);

    // And a correction made from the log lands on the play the game holds now.
    expect(await lastReceiver(page)).toBe(ODD_NAME);
    await correctReceiverFromTheLog(page, 'Bob');
    // The line for the play reads the new name: this change does rebuild the log.
    await expect(lines.last()).toContainText('Bob');
  });

  test('the Log tab: a coach who leaves the game and joins it again corrects a play from the log', async ({ page }) => {
    // Joining builds the game anew from what the device holds: the same
    // plays, as new objects, shown in the Log tab the visit before left
    // behind, and by the replay that goes with it.
    // The team is found again by its name on the Teams screen, so the coach
    // and the team are this run's own.
    const own = ownCoachAndTeam('Rejoin');
    const team = own.team;
    const { lines } = await logTabWithOnePlacedPlay(page, own);
    const lineCount = await lines.count();
    // Nothing of the game is still waiting to be sent.
    await expect.poll(() => page.evaluate(() => {
      const queue = JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]');
      const pending = JSON.parse(localStorage.getItem('breakside_local_games') || '{}');
      return queue.length + Object.keys(pending).length;
    }), { message: 'the sync queue never drained', timeout: 15_000, intervals: [250] }).toBe(0);
    await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      (window as any).gameBeforeLeaving = currentGame();
    });

    page.on('dialog', (dialog) => dialog.accept());   // "Leave this game?"
    await page.click('#gameMenuBtn');
    await page.click('#menuLeaveGame');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    const section = page.locator('.team-section', {
      has: page.locator('.team-header-name', { hasText: team }),
    });
    await expect(section).toBeVisible({ timeout: 15_000 });
    const games = section.locator('.team-games-container');
    if (!(await games.isVisible())) await section.locator('.team-header-name').click();
    await section.locator('.game-item button', { hasText: 'Join' }).click();
    await expect(page.locator('.game-screen-container')).toBeVisible({ timeout: 8_000 });

    await page.click('#headerSegControl button[data-tab="log"]');
    await expect(lines).toHaveCount(lineCount);
    expect(await page.evaluate(async () => {
      const { currentGame } = await import('/utils/helpers.js');
      return currentGame() !== (window as any).gameBeforeLeaving;
    }), 'the game on screen was built anew').toBe(true);

    await lines.last().click();
    expect(await lastReceiver(page)).toBe(ODD_NAME);
    await correctReceiverFromTheLog(page, 'Carol');
    await expect(lines.last()).toContainText('Carol');
  });

  test('the Log tab: a refresh in the middle of a running replay leaves the disc to finish its flight', async ({ page }) => {
    const { lines } = await logTabWithOnePlacedPlay(page, {
      ...ownCoachAndTeam('Replay'), passes: [['Bob', 0.55, 0.75], ['Carol', 0.70, 0.30]],
    });
    const lineCount = await lines.count();
    // Back to the first placed play, paused there. Play then steps on to the
    // first pass, and the disc glides to the catch; a second pass is still
    // to come, so the replay is running while it does.
    await lines.nth(lineCount - 3).click();
    await expect(lines.nth(lineCount - 3)).toHaveClass(/\brv-cur\b/);
    // Every pull of the server's copy that the app takes in, and every
    // toast, refreshes the log. One that arrives during
    // the flight finds the lines reading as before, tells the replay, and
    // the replay reads the game again without drawing the field afresh: a
    // fresh drawing would put the disc at the catch at once.
    //
    // Play is pressed from inside the page, so that the watch for the flight
    // is running before the replay starts and sees the first one begin.
    const flight = await page.evaluate(() => new Promise<null | Record<string, unknown>>((resolve) => {
      const el = document.getElementById('gameLogEvents')!;
      const all = () => [...el.querySelectorAll('[data-entry]')] as any[];
      const disc = document.querySelector('.rv-root .rv-disc') as HTMLElement;
      const playButton = document.querySelector('.rv-root .rv-play') as HTMLElement;
      const started = Date.now();
      const look = () => {
        const gliding = !disc.hidden && disc.classList.contains('rv-fly') && parseFloat(disc.style.transitionDuration) > 0;
        if (!gliding) {
          if (Date.now() - started > 10_000) return resolve(null);
          return requestAnimationFrame(look);
        }
        const before = disc.style.transitionDuration;
        all()[0].keptByTest = true;
        (window as any).updateGameLogEvents();
        resolve({
          before,
          after: disc.style.transitionDuration,
          flying: disc.classList.contains('rv-fly'),
          kept: all()[0].keptByTest === true,
          // Which line the replay is on, counted from the last, and whether
          // it is still running (its button then offers Pause).
          fromLast: all().length - 1 - all().findIndex(line => line.classList.contains('rv-cur')),
          button: playButton.title,
        });
      };
      playButton.click();
      look();
    }));
    expect(flight, 'the replay moved the disc along the pass').not.toBeNull();
    expect(flight!.fromLast, 'the flight looked at is the first pass, with one more to come').toBe(1);
    expect(flight!.button, 'so the replay is still running').toBe('Pause');
    expect(flight!.kept, 'the lines read the same, so they were left standing').toBe(true);
    expect(flight!.after, 'the disc goes on gliding for as long as it was going to').toBe(flight!.before);
    expect(flight!.flying, 'and is still in flight').toBe(true);
    // The replay runs out at the last play and stops there.
    await expect(lines.last()).toHaveClass(/\brv-cur\b/, { timeout: 15_000 });
    await expect(page.locator('.rv-root .rv-play')).toHaveAttribute('title', 'Play');
    // Not looked at here: the flight of a replay's last play. The replay
    // stops as that play starts to move, and a refresh that arrives during
    // it draws the field as it then stands, the disc at the catch.
  });

  test('the replay field: a player icon is drawn from a name and a number', async ({ page }) => {
    await goToApp(page);
    const result = await page.evaluate(async ({ name, number }) => {
      const R = await import('/playByPlay/fieldRender.js');
      R.refreshGeometry(20);
      const layer = document.createElement('div');
      document.body.appendChild(layer);
      const view = { o: 'landscape', flipAD: false, flipHA: false };
      const draw = (pos: { x: number, y: number }) => R.applyActorPositions(layer, view, { [name]: pos }, {
        players: (n: string) => ({ name: n, number }),
        holder: name,
      });
      draw({ x: 0.5, y: 0.5 });
      // A second pass finds the same icon by its name and moves it.
      draw({ x: 0.25, y: 0.5 });
      const actors = Array.from(layer.querySelectorAll('.fp-actor')) as HTMLElement[];
      const out = {
        children: layer.children.length,
        actors: actors.length,
        pname: actors[0]?.dataset.pname,
        attributes: actors[0]?.getAttributeNames().sort(),
        name: actors[0]?.querySelector('.fp-nm')?.textContent,
        number: actors[0]?.querySelector('.fp-num')?.textContent,
        nested: layer.querySelectorAll('.fp-nm *, .fp-num *').length,
        holder: actors[0]?.classList.contains('holder'),
      };
      layer.remove();
      return out;
    }, { name: ODD_NAME, number: ODD_NUMBER });

    expect(result).toEqual({
      children: 1,
      actors: 1,
      pname: ODD_NAME,
      attributes: ['class', 'data-pname', 'style'],
      name: ODD_NAME,
      number: ODD_NUMBER,
      nested: 0,
      holder: true,
    });
  });

  test('the game header: team symbol, opponent, squad names and the team icon', async ({ page }) => {
    await goToApp(page);
    await createTeam(page, 'Test Team');
    await openEditRoster(page);
    for (const p of DEFAULT_PLAYERS) await addPlayer(page, p.name, p.number, p.gender);
    await backToStartGame(page);
    await startGame(page, 'offense', ODD_SHORT);

    // The opponent, typed on the start screen.
    const them = page.locator('#headerTeamThem');
    await expect(them).toHaveText(ODD_SHORT);
    await expect(them.locator('*')).toHaveCount(1);
    await expect(them.locator('span.team-identity-symbol-large')).toHaveText(ODD_SHORT);

    /**
     * Draw the header with these fields on the team (and the game), describe
     * what was drawn, and put everything back: all in one step, so nothing
     * else in the app ever sees the borrowed values.
     */
    const drawHeader = (team: Record<string, unknown>, game: Record<string, unknown> = {}) =>
      page.evaluate(async ({ team, game }) => {
        const { currentTeam } = await import('/store/storage.js');
        const currentGame = (window as any).currentGame();
        const redraw = (window as any).updateHeaderTeamIdentities;
        const keep = (obj: any, fields: object) => Object.fromEntries(Object.keys(fields).map(k => [k, obj[k]]));
        const savedTeam = keep(currentTeam, team);
        const savedGame = keep(currentGame, game);
        const describe = (id: string) => {
          const box = document.getElementById(id)!;
          const first = box.firstElementChild as HTMLElement | null;
          return {
            text: box.textContent,
            elements: box.querySelectorAll('*').length,
            tag: first ? first.tagName : null,
            className: first ? first.className : null,
            attributes: first ? first.getAttributeNames().sort() : null,
            title: first ? first.title : null,
            alt: first ? first.getAttribute('alt') : null,
            src: first ? first.getAttribute('src') : null,
          };
        };
        Object.assign(currentTeam, team);
        Object.assign(currentGame, game);
        try {
          redraw();
          return { us: describe('headerTeamUs'), them: describe('headerTeamThem') };
        } finally {
          Object.assign(currentTeam, savedTeam);
          Object.assign(currentGame, savedGame);
          redraw();
        }
      }, { team, game });

    const requests: string[] = [];
    page.on('request', r => { if (r.url().includes('icons.example')) requests.push(r.url()); });

    // A team symbol.
    let drawn = await drawHeader({ teamSymbol: ODD_SHORT, iconUrl: null });
    expect(drawn.us).toMatchObject({
      text: ODD_SHORT, elements: 1, tag: 'SPAN', className: 'team-identity-symbol-large', attributes: ['class'],
    });

    // A value that is not text (a synced document can hold anything) is not
    // a symbol or a name: the header falls back to "Us" and "Them".
    drawn = await drawHeader({ teamSymbol: [ODD_SHORT], name: [ODD_SHORT], iconUrl: null }, { opponent: [ODD_SHORT] });
    expect(drawn.us).toMatchObject({ text: 'Us', elements: 1, tag: 'SPAN' });
    expect(drawn.them).toMatchObject({ text: 'Them', elements: 1, tag: 'SPAN' });

    // An icon is drawn from the inline form it is stored in and from nothing
    // else: an address elsewhere is not fetched, and the symbol shows.
    drawn = await drawHeader({ teamSymbol: 'RV', iconUrl: 'https://icons.example/logo.png' });
    expect(drawn.us).toMatchObject({ text: 'RV', elements: 1, tag: 'SPAN' });
    drawn = await drawHeader({ teamSymbol: 'RV', iconUrl: `x" title="y` });
    expect(drawn.us).toMatchObject({ text: 'RV', elements: 1, tag: 'SPAN' });

    drawn = await drawHeader({ teamSymbol: null, iconUrl: INLINE_ICON, name: ODD_NAME });
    expect(drawn.us).toMatchObject({
      elements: 1, tag: 'IMG', className: 'team-identity-icon-large',
      attributes: ['alt', 'class', 'src'], alt: ODD_NAME, src: INLINE_ICON,
    });

    // Squad names take both header slots in a scrimmage; a long one is
    // clipped by CSS and carried whole in its title.
    drawn = await drawHeader({}, { scrimmageId: 'scrim-test', team: ODD_NAME, opponent: ODD_SHORT });
    expect(drawn.us).toMatchObject({
      text: ODD_NAME, elements: 1, tag: 'SPAN', title: ODD_NAME, attributes: ['class', 'title'],
    });
    expect(drawn.us.className).toContain('team-identity-squad');
    expect(drawn.them).toMatchObject({
      text: ODD_SHORT, elements: 1, tag: 'SPAN', className: 'team-identity-symbol-large', attributes: ['class'],
    });

    expect(requests, 'no icon address outside the page was fetched').toEqual([]);
    // Everything borrowed was put back.
    await expect(them).toHaveText(ODD_SHORT);
  });

  test('the event share screen: scores are numbers, ids and phase names are values', async ({ page }) => {
    await goToApp(page);
    const cardId = `game "one" <b>`;
    const phase = `Pool "A" <i>`;
    await page.evaluate(async ({ cardId, phase, opponent }) => {
      const { renderShareEvent } = await import('/teams/shareEventScreen.js');
      (window as any).__openedGame = null;
      renderShareEvent({
        event: { name: 'Autumn Cup', phases: [phase] },
        cards: [
          { id: cardId, team: 'Team A', opponent, phase, scores: { team: '<b>9</b>', opponent: 3 } },
          { id: 'game-two', team: 'Team A', opponent: 'Team C', phase, scores: { team: 7, opponent: { toString: () => '<i>4</i>' } } },
        ],
        games: {},
      }, { onOpenGame: (id: string) => { (window as any).__openedGame = id; } });
    }, { cardId, phase, opponent: ODD_NAME });

    const rows = page.locator('#shareEventGames .share-event-game');
    await expect(rows).toHaveCount(2);
    // A score that is not a number is written as 0; a number as itself.
    await expect(rows.nth(0).locator('.share-event-game-score')).toHaveText('0–3');
    await expect(rows.nth(1).locator('.share-event-game-score')).toHaveText('7–0');
    await expect(page.locator('#shareEventGames .share-event-game-score *')).toHaveCount(0);
    await expect(rows.nth(0).locator('.share-event-game-who')).toHaveText(`vs ${ODD_NAME}`);
    // The only elements a row holds are its own: no element came from a value.
    await expect(page.locator('#shareEventGames b, #shareEventGames i:not(.share-event-game-chevron)')).toHaveCount(0);
    expect(await rows.nth(0).evaluate(attributeNames)).toEqual(['class', 'data-game-id', 'title', 'type']);
    expect(await rows.nth(0).evaluate(el => (el as HTMLElement).dataset.gameId)).toBe(cardId);
    await expect(page.locator('#shareEventGames .event-phase-header')).toHaveText(phase);

    // Opening the row hands over the id as it was given.
    await rows.nth(0).evaluate(el => (el as HTMLElement).click());
    expect(await page.evaluate(() => (window as any).__openedGame)).toBe(cardId);

    // The "Show:" menu: each option's value is the phase or the game id.
    const values = await page.locator('#shareEventScope option').evaluateAll(
      opts => opts.map(o => (o as HTMLOptionElement).value));
    expect(values).toEqual(['', `phase:${phase}`, `game:${cardId}`, 'game:game-two']);
    const optionAttributes = await page.locator('#shareEventScope option').evaluateAll(
      opts => opts.map(o => o.getAttributeNames().sort().join(',')));
    expect(optionAttributes).toEqual(['value', 'value', 'value', 'value']);
    await expect(page.locator('#shareEventScope optgroup').nth(0).locator('option')).toHaveText(phase);
  });

  test('the pending-sync dialog: a queued change is listed as text', async ({ page }) => {
    // A queue entry the test backend never accepts, in place before the app
    // loads (store/sync.js reads the queue once, at module init).
    await page.addInitScript((entry) => {
      try { localStorage.setItem('breakside_sync_queue', JSON.stringify([entry])); } catch { /* about:blank */ }
    }, {
      type: 'game', action: 'update <i>', id: 'g1',
      data: { team: ODD_NAME, opponent: ODD_SHORT },
      timestamp: 1, retryCount: '<b>2</b>', lastError: `could not reach <b>"the server"</b>`,
    });
    await goToApp(page);
    // Offline, so the entry stays as seeded instead of being retried.
    await page.context().setOffline(true);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));

    const badge = page.locator('#syncStatusContainer .pending-badge');
    await expect(badge).toHaveText('1 pending');
    await badge.click();

    const dialog = page.locator('#pendingSyncDialog');
    await expect(dialog).toBeVisible();
    const item = dialog.locator('#pendingSyncList .pending-sync-item');
    await expect(item).toHaveCount(1);
    await expect(item).toContainText(`game: ${ODD_NAME} vs ${ODD_SHORT}`);
    await expect(item.locator('.pending-sync-action')).toHaveText('update <i>');
    await expect(item.locator('.pending-sync-error')).toHaveText(`last error: could not reach <b>"the server"</b>`);
    // A retry count that is not a number is not written at all.
    await expect(item.locator('.pending-sync-retry')).toHaveCount(0);
    await expect(dialog.locator('#pendingSyncList b, #pendingSyncList i, #pendingSyncList u')).toHaveCount(0);

    await page.context().setOffline(false);
  });

  test('counts in a reply: a number is written as one, anything else is not written', async ({ page }) => {
    // The two dialogs below draw a summary from the server's reply, with its
    // counts in bold. The replies are made up here; what is checked is what
    // the dialogs do with a count that is not a number.
    const CORS = { 'access-control-allow-origin': '*' };
    await page.route('**/api/players/*/erase-preview', route => route.fulfill({
      headers: CORS,
      json: {
        willErase: { players: 1, games: '<b>2</b>', versions: 3, rosters: null, events: { count: 5 }, mailContacts: '4' },
        warnings: [`A game with ${ODD_NAME} is shared.`],
      },
    }));
    await page.route('**/api/auth/me/delete-preview', route => route.fulfill({
      headers: CORS,
      json: {
        canDelete: true,
        willErase: { teams: 2, games: '<i>9</i>', versions: [7], shares: 1, players: true },
        teamsToErase: [{ name: ODD_NAME, games: '<u>3</u>' }, { name: 'Team B', games: 1 }],
        warnings: [],
      },
    }));
    await goToApp(page);

    await page.evaluate(async (name) => {
      const { showErasePlayerDialog } = await import('/teams/erasure.js');
      showErasePlayerDialog({ id: 'Sam-7f3a', name });
    }, ODD_NAME);
    const erase = page.locator('#eraseBody');
    await expect(erase.locator('.erase-summary li')).toHaveText([
      '1 player record erased',
      '3 saved game versions rewritten',
    ]);
    await expect(erase.locator('.erase-warnings li')).toHaveText(`A game with ${ODD_NAME} is shared.`);
    await expect(page.locator('#eraseDialogLede strong').first()).toHaveText(ODD_NAME);
    await expect(page.locator('#eraseDialog b, #eraseDialog i, #eraseDialog u')).toHaveCount(0);
    await page.click('#eraseCancelBtn');

    await page.click('[data-app-action="delete-account"]');
    const account = page.locator('#deleteAccountBody');
    await expect(account.locator('.delete-account-summary li')).toHaveText([
      'Your Breakside sign-in and profile',
      '2 teams',
      '1 share link',
    ]);
    await expect(account.locator('.delete-account-teams li')).toHaveText([
      `${ODD_NAME} (0 games)`,
      'Team B (1 game)',
    ]);
    await expect(account.locator('b, i, u')).toHaveCount(0);
  });

  test('the email lists screen: the held count and an address\'s place are written from numbers, or not at all', async ({ page }) => {
    await goToApp(page);
    await createTeam(page, 'Test Team');

    // The team gets its lists on the test backend, once its first sync has
    // put it there.
    await expect.poll(() => page.evaluate(async () => {
      const { authFetch, API_BASE_URL } = await import('/store/sync.js');
      const { currentTeam } = await import('/store/storage.js');
      const slug = `shown-${Date.now().toString(36)}`;
      const response = await authFetch(`${API_BASE_URL}/api/teams/${currentTeam.id}/mail`, {
        method: 'POST', body: JSON.stringify({ slug }),
      });
      return response.status;
    }), { timeout: 15_000 }).toBe(200);

    // The screen's state is the server's own, with the one count under test
    // set here; the answer about an address is made up whole.
    let held: unknown = '<b>3</b>';
    // What the server is made to say of an address, by the name before its
    // @: how many addresses the contact has, which of them this one is, and
    // how the screen is to put that.
    const places: Record<string, [unknown, unknown, string]> = {
      // One address: nothing to count.
      single: [1, 1, 'the address of'],
      // A count that is a string, even one that reads as a number, is no count.
      text: ['3', 1, 'the address of'],
      // The first and the last of two, the commonest case with a count above one.
      first: [2, 1, 'the first of 2 addresses on'],
      last: [2, 2, 'the second of 2 addresses on'],
      middle: [3, 2, 'the second of 3 addresses on'],
      // A place that is not a number, or is none of the places there are, is
      // no place: the address is then one of them, and no more is said.
      markup: [3, '<i>2</i>', 'one of 3 addresses on'],
      beyond: [3, 4, 'one of 3 addresses on'],
      between: [3, 1.5, 'one of 3 addresses on'],
      nought: [3, 0, 'one of 3 addresses on'],
      below: [3, -1, 'one of 3 addresses on'],
      // The first five places are written as words.
      third: [5, 3, 'the third of 5 addresses on'],
      fourth: [5, 4, 'the fourth of 5 addresses on'],
      fifth: [5, 5, 'the fifth of 5 addresses on'],
      // Past the fifth a place is written as a number, with the ending the
      // number takes when it is read out.
      sixth: [30, 6, 'the 6th of 30 addresses on'],
      eleventh: [30, 11, 'the 11th of 30 addresses on'],
      twelfth: [30, 12, 'the 12th of 30 addresses on'],
      thirteenth: [30, 13, 'the 13th of 30 addresses on'],
      twentyfirst: [30, 21, 'the 21st of 30 addresses on'],
      twentysecond: [30, 22, 'the 22nd of 30 addresses on'],
      twentythird: [30, 23, 'the 23rd of 30 addresses on'],
      // And past a hundred the ending goes by the last two figures.
      hundredfirst: [130, 101, 'the 101st of 130 addresses on'],
      hundredeleventh: [130, 111, 'the 111th of 130 addresses on'],
      hundredtwelfth: [130, 112, 'the 112th of 130 addresses on'],
      hundredthirteenth: [130, 113, 'the 113th of 130 addresses on'],
      hundredtwentysecond: [130, 122, 'the 122nd of 130 addresses on'],
    };
    // The same for a contact who is only on the list for one event: the
    // screen has a line of its own for that.
    const EVENT_NAME = 'Away <i>Trip</i> & back';
    const eventPlaces: Record<string, [unknown, unknown, string]> = {
      tripsingle: [1, 1, 'the address of'],
      tripthird: [3, 3, 'the third of 3 addresses on'],
      tripeleventh: [12, 11, 'the 11th of 12 addresses on'],
      tripmarkup: [3, '<u>2</u>', 'one of 3 addresses on'],
      tripbeyond: [2, 3, 'one of 2 addresses on'],
    };
    const lookup = (email: string, addressCount: unknown, addressIndex: unknown, onEvent = false) => {
      const contact = {
        id: 'c1', name: ODD_NAME, kind: 'other', playerNames: [], status: 'active', deliverable: true,
        derived: false, addressCount, addressIndex,
      };
      return {
        configured: true, email, member: null,
        contacts: onEvent ? [] : [contact],
        events: onEvent ? [{ id: 'e1', name: EVENT_NAME, enabled: true, mayPost: false, receives: true, contacts: [contact] }] : [],
        mayPost: [], mayPostToPlayerAddresses: false, receives: [], playerAddresses: [],
      };
    };
    // And one answer in which every other piece of text the server sends
    // holds markup: the address itself, a kind the screen has no word for, a
    // status, a player's name, a list's key, a member's name and role.
    const part = (kind: string, more: Record<string, unknown> = {}) => ({
      id: `c-${kind}`, name: ODD_NAME, kind, playerNames: [], status: 'active', deliverable: true,
      derived: false, addressCount: 1, addressIndex: 1, ...more,
    });
    const everything = {
      configured: true, email: '<b>everything</b>@example.com',
      member: { displayName: '<i>Mem</i>', role: '<u>role</u>' },
      contacts: [
        part('<i>kind</i>', { status: '<u>paused</u>' }),
        part('guardian', { playerNames: ['<b>Kid</b>'] }),
        part('player', { playerNames: ['<i>Kid</i>'], deliverable: false }),
      ],
      events: [{
        id: 'e1', name: EVENT_NAME, enabled: false, mayPost: true, receives: true,
        contacts: [part('<u>kind</u>', { status: '<b>former</b>' })],
      }],
      mayPost: ['<b>key</b>'], mayPostToPlayerAddresses: true,
      receives: ['<i>key</i>'], playerAddresses: [{ playerName: '<u>Kid</u>' }],
    };
    await page.route('**/api/teams/*/mail**', async (route) => {
      const request = route.request();
      const tail = new URL(request.url()).pathname.split('/mail')[1] || '';
      // The screen's state is read; an address is asked about by POST, in the body.
      const asked = `${request.method()} ${tail}`;
      if (asked !== 'GET ' && asked !== 'POST /lookup') return route.continue();
      const response = await route.fetch();
      if (tail === '') {
        return route.fulfill({ response, json: { ...(await response.json()), quarantineCount: held } });
      }
      const email: string = request.postDataJSON().email;
      const name = email.split('@')[0];
      if (name === 'everything') return route.fulfill({ response, json: everything });
      const [count, place] = places[name] || eventPlaces[name] || [1, 1];
      return route.fulfill({ response, json: lookup(email, count, place, name in eventPlaces) });
    });
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(String(error)));

    const open = () => page.evaluate(async () => {
      const { showTeamMailScreen } = await import('/teams/teamMail.js');
      showTeamMailScreen();
    });
    await open();
    const heldSection = page.locator('#mailQuarantineSection');
    await expect(heldSection.locator('h3')).toHaveText('Held messages');
    await expect(heldSection).toContainText('Nothing held.');
    await expect(heldSection.locator('.mail-badge, b')).toHaveCount(0);

    held = 2;
    await open();
    await expect(heldSection.locator('h3 .mail-badge')).toHaveText('2');

    // An address typed into the search box is looked up.
    const result = page.locator('#mailSearchResult');
    for (const [name, [, , words]] of Object.entries(places)) {
      await page.fill('#mailPeopleSearch', `${name}@example.com`);
      await expect(result).toContainText(`${name}@example.com is ${words} ${ODD_NAME} (other).`);
      await expect(result.locator('b, i, u'), `nothing in the answer for "${name}" is markup`).toHaveCount(0);
    }
    for (const [name, [, , words]] of Object.entries(eventPlaces)) {
      await page.fill('#mailPeopleSearch', `${name}@example.com`);
      await expect(result).toContainText(`${name}@example.com is ${words} ${ODD_NAME} (other) on the event list ${EVENT_NAME} only.`);
      await expect(result).toContainText(`Receives: the event list ${EVENT_NAME}.`);
      await expect(result.locator('b, i, u'), `nothing in the answer for "${name}" is markup`).toHaveCount(0);
    }
    // Every other piece of text in an answer is written as it was sent.
    await page.fill('#mailPeopleSearch', 'everything@example.com');
    for (const words of [
      `<b>everything</b>@example.com is the address of ${ODD_NAME} (<i>kind</i>) <u>paused</u>.`,
      `(parent / guardian of <b>Kid</b>).`,
      `(the player <i>Kid</i>) bounced.`,
      `(<u>kind</u>) on the event list ${EVENT_NAME} only <b>former</b>.`,
      `<b>key</b>`,
      `any player's address`,
      `the event list ${EVENT_NAME} (turned off)`,
      `<i>key</i>`,
      `<u>Kid</u>'s address`,
      `Also a team member (<i>Mem</i>, <u>role</u>).`,
    ]) {
      await expect(result).toContainText(words);
    }
    await expect(result.locator('b, i, u'), 'nothing in that answer is markup').toHaveCount(0);
    expect(errors, 'no script error on the way').toEqual([]);
  });

  test('the connections matrix: a cell names its pair in its title', async ({ page }) => {
    await goToApp(page);
    const out = await page.evaluate(async ({ name }) => {
      const { mountConnections } = await import('/ui/gameFlowChart.js');
      const { setCurrentTeam } = await import('/store/storage.js');
      setCurrentTeam(null);   // review the game as a guest does: no team of the device's own
      const roster = [{ id: 'Sam-7f3a', name }, { id: 'Bob-1b2c', name: 'Bob' }];
      const game = {
        team: 'Team A', opponent: 'Team B',
        rosterSnapshot: { players: roster },
        points: [{
          winner: 'team', startingPosition: 'offense', players: [],
          possessions: [{ offensive: true, events: [
            { type: 'Throw', thrower: roster[0], receiver: roster[1] },
          ] }],
        }],
      };
      const host = document.createElement('div');
      document.body.appendChild(host);
      mountConnections(host, game, { view: 'matrix' });
      const cell = host.querySelector('td.gf-cell[title]') as HTMLElement | null;
      const result = {
        title: cell?.title,
        attributes: cell?.getAttributeNames().sort(),
        rowHeader: host.querySelector('th.gf-row')?.textContent,
        nested: host.querySelectorAll('th b, td b').length,
      };
      host.remove();
      return result;
    }, { name: ODD_NAME });

    expect(out).toEqual({
      title: `${ODD_NAME} → Bob: 1 of 1 completed`,
      attributes: ['class', 'title'],
      rowHeader: ODD_NAME,
      nested: 0,
    });
  });
});
