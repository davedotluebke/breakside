/**
 * A refresh of the teams never undoes a change made on this device
 * (store/sync.js syncUserTeams, answerMayPredateChange).
 *
 * The app asks for the account's teams and their players every few seconds,
 * and takes over what looks newer. Two answers look newer and are not: one
 * that comes while a change made here is still waiting to be stored, and one
 * that was asked for before the change was stored and comes after. Both show
 * how things were before. Taken over, a player just added was off the team on
 * this device, and the next upload, for the next player, took them off the
 * stored team as well; a player just taken off was back.
 *
 * Each test puts a refresh into one of these gaps. What another coach changed
 * is still taken over, if need be by the next refresh.
 *
 * Nor does a refresh take away what the coach is in the middle of on a screen:
 * the ticks for a new line, an icon that waits for Save.
 */
import { test, expect, Page } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import { createTeam, openEditRoster, addPlayer, backToStartGame } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';

/**
 * Every run of a test has a coach of its own. The refresh asks for all of a
 * coach's teams, and one coach for all tests would have those of the others.
 */
function coach() {
  const { testId, repeatEachIndex, retry } = test.info();
  return `team-refresh-${testId}-${repeatEachIndex}-${retry}`;
}

const TEAM_UPLOADS = /\/api\/teams$/;
const PLAYER_UPLOADS = /\/api\/players$/;
const TEAMS_LIST = /\/api\/auth\/teams$/;
const PLAYERS_LIST = /\/api\/teams\/[^/]+\/players$/;

/** Something to wait for, and the call that ends the wait. */
function gate() {
  let open = () => {};
  const opened = new Promise<void>(resolve => { open = resolve; });
  return { open, opened };
}

/** Uploads to this address wait until the gate is opened. */
async function holdUploads(page: Page, address: RegExp) {
  const upload = gate();
  await page.route(address, async route => {
    if (route.request().method() === 'POST') await upload.opened;
    await route.continue();
  });
  return upload;
}

/** The server answers at this address at once; the page gets it on release. */
async function holdAnswers(page: Page, address: RegExp) {
  const answered = gate();
  const release = gate();
  await page.route(address, async route => {
    const response = await route.fetch();
    answered.open();
    await release.opened;
    await route.fulfill({ response });
  });
  return { answered: answered.opened, release: release.open };
}

/**
 * The players' list, which the refresh asks for after the teams, does not come.
 * When it does, it mends who is on the team; on a slow connection that takes a
 * while, and what the coach does meanwhile is what these tests are about.
 */
function withoutThePlayersList(page: Page) {
  return page.route(PLAYERS_LIST, route => route.fulfill({ status: 503, body: '' }));
}

/** A team with Alice on it, stored; the coach is on the roster screen. */
async function teamWithAlice(page: Page) {
  await page.goto(`/?${TEST_PARAMS}&testUserId=${coach()}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
  const uploaded = page.waitForRequest(r => TEAM_UPLOADS.test(r.url()) && r.method() === 'POST');
  await createTeam(page, 'Refresh Test Team');
  const teamId = (await uploaded).postDataJSON().id as string;
  await openEditRoster(page);
  await addPlayer(page, 'Alice', '7', 'FMP');
  await everythingStored(page);
  expect(await storedNames(page, teamId)).toEqual(['Alice']);
  return teamId;
}

/** From the roster screen to the list of teams. */
async function backToTeams(page: Page) {
  await backToStartGame(page);
  await page.click('#backFromStartGameBtn');
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
}

/** Take a player off the team, as a coach does it. */
async function takeOff(page: Page, name: string) {
  page.once('dialog', dialog => dialog.accept());
  await page.locator('#rosterList').getByText(name).click();
  await page.click('#editPlayerDeleteBtn');
  await expect(page.locator('#rosterList').getByText(name)).toHaveCount(0);
}

/** Give a player another number, as a coach does it. */
async function giveNumber(page: Page, name: string, number: string) {
  await page.locator('#rosterList').getByText(name).click();
  await page.fill('#editPlayerNumber', number);
  await page.click('#editPlayerConfirmBtn');
  await expect(page.locator('#editPlayerDialog')).toBeHidden();
}

/** Erase a player for good, as a coach does it. */
async function erasePlayer(page: Page, name: string) {
  await page.locator('#rosterList').getByText(name).click();
  await page.click('#editPlayerEraseBtn');
  await confirmErase(page);
  await expect(page.locator('#rosterList').getByText(name)).toHaveCount(0);
}

/** Go through the erase dialog, once it has counted what there is. */
async function confirmErase(page: Page) {
  await page.fill('#eraseTypeInput', 'ERASE');
  await page.click('#eraseConfirmBtn');
  await expect(page.locator('#eraseCancelBtn')).toHaveText('Done');
  await page.click('#eraseCancelBtn');
}

const rosterRow = (page: Page, name: string) => page.locator('#rosterList tr', { hasText: name });
const tickBox = (page: Page, name: string) => rosterRow(page, name).locator('input[type="checkbox"]');

/** Make a line of the players who are ticked, as a coach does it. */
async function createLine(page: Page, name: string) {
  await page.fill('.line-name-input', name);
  await page.click('.add-line-button');
}

/** The team's lines with their players, as this device has them. */
function linesHere(page: Page, teamId: string): Promise<string[]> {
  return page.evaluate(id => (window as any).teams.find((t: any) => t.id === id)
    .lines.map((line: any) => `${line.name}: ${line.players.join(', ')}`), teamId);
}

/** From any screen of the team to its settings. */
async function openTeamSettings(page: Page) {
  await page.click('#appMenuBtn');
  await page.click('#menuAppTeamSettings');
  await expect(page.locator('#teamSettingsScreen')).toBeVisible();
}

/** Load an icon in the team's settings; the picture comes at once. */
async function loadIcon(page: Page, icon: string) {
  await page.route('**/api/proxy-image', route => route.fulfill({ json: { dataUrl: icon } }));
  await page.fill('#teamIconUrlInput', 'https://icons.example/team.png');
  await page.click('#fetchIconBtn');
  await expect(page.locator('#iconStatus')).toContainText('Icon loaded');
}

/** Press Save under the team's short name and icon, and wait until it is stored. */
async function saveIdentity(page: Page) {
  await page.click('#saveIdentityBtn');
  await everythingStored(page);
}

const refresh = (page: Page) => page.evaluate(() => (window as any).syncUserTeams());

/**
 * The app's clock strikes: a refresh interval is over. On the roster screen
 * two loops look for updates; whichever finds some refreshes the teams and
 * draws the roster again.
 */
const intervalPasses = (page: Page, loop: 'autoSync' | 'rosterPoll') => page.evaluate(due => {
  // The app starts this one once a coach has signed in; test mode skips that.
  (window as any).startAutoSync();
  document.dispatchEvent(new CustomEvent('breakside:power-tick', { detail: { due: [due] } }));
}, loop);

/** What the app does at every refresh interval: it refreshes if a quick check finds updates. */
const refreshIfDue = (page: Page) => page.evaluate(async () => {
  const { checkForUpdates, syncUserTeams } = await import('/store/sync.js' as string);
  if (await checkForUpdates()) await syncUserTeams();
});

/** Nothing is left on this device's queue. */
async function everythingStored(page: Page) {
  await expect
    .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]').length),
      { message: 'the uploads never finished', timeout: 15_000 })
    .toBe(0);
}

/** The team's name, as this device has it. */
const nameHere = (page: Page, teamId: string): Promise<string> =>
  page.evaluate(id => (window as any).teams.find((t: any) => t.id === id).name, teamId);

/** All that this device has stored of the team; nothing if it has no such team. */
function keptHere(page: Page, teamId: string): Promise<string> {
  return page.evaluate(id => {
    const teams = JSON.parse(localStorage.getItem('teamsData') || '[]');
    return JSON.stringify(teams.filter((t: any) => t.id === id));
  }, teamId);
}

/** Name and number of everyone on the team, as this device has it. */
function rosterHere(page: Page, teamId: string): Promise<string[]> {
  return page.evaluate(id => (window as any).teams.find((t: any) => t.id === id)
    .teamRoster.map((p: any) => `${p.name} ${p.number}`).sort(), teamId);
}

async function storedTeam(page: Page, teamId: string) {
  const resp = await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(coach()) });
  return resp.json();
}

/** The names on the stored team; player ids are `{name}-{hash}`. */
async function storedNames(page: Page, teamId: string): Promise<string[]> {
  const ids: string[] = (await storedTeam(page, teamId)).playerIds;
  return ids.map(id => id.replace(/-[^-]*$/, '')).sort();
}

/**
 * Another coach's device stores these players, and the team with them on it.
 * `changes` is what else that coach changed about the team.
 */
async function storeElsewhere(page: Page, teamId: string, players: { id: string }[], changes = {}) {
  const team = await storedTeam(page, teamId);
  const updatedAt = new Date().toISOString();
  const playerIds = [...new Set([...team.playerIds, ...players.map(p => p.id)])];
  const store = async (kind: string, data: object) => {
    const resp = await page.request.post(`${BACKEND_URL}/api/${kind}`, { headers: coachHeaders(coach()), data });
    expect(resp.ok(), `${kind}: ${resp.status()}`).toBe(true);
  };
  for (const player of players) await store('players', { ...player, teamId, updatedAt });
  await store('teams', { ...team, ...changes, playerIds, updatedAt });
}

/**
 * The stored team looks newer than the one here, as it does after any change
 * that the app has not refreshed since. Without this, a refresh of the app's
 * own could have made the two equal, and there would be nothing to take over.
 */
const makeStoredTeamNewer = (page: Page, teamId: string) => storeElsewhere(page, teamId, []);

test.describe('a refresh of the teams', () => {
  // The app may have asked for something just before a test ends.
  test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

  test('leaves a team alone while an upload of it is waiting', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await withoutThePlayersList(page);
    const upload = await holdUploads(page, TEAM_UPLOADS);

    await addPlayer(page, 'Bob', '11', 'MMP');
    await makeStoredTeamNewer(page, teamId);
    expect((await refresh(page)).success).toBe(true);
    await addPlayer(page, 'Charlie', '3', 'MMP');
    upload.open();

    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
  });

  for (const asked of ['before the change', 'while the upload was on its way']) {
    test(`does not take over an answer from before an upload: asked ${asked}`, async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await withoutThePlayersList(page);
      const answers = await holdAnswers(page, TEAMS_LIST);
      const upload = await holdUploads(page, TEAM_UPLOADS);
      const addBob = () => addPlayer(page, 'Bob', '11', 'MMP');

      if (asked !== 'before the change') await addBob();
      await makeStoredTeamNewer(page, teamId);
      const refreshed = refresh(page);
      await answers.answered;
      if (asked === 'before the change') await addBob();
      upload.open();
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob']);

      answers.release();
      expect((await refreshed).success).toBe(true);
      await addPlayer(page, 'Charlie', '3', 'MMP');
      await everythingStored(page);
      expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
    });
  }

  test('does not put back a player whose removal is waiting', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    const upload = await holdUploads(page, TEAM_UPLOADS);

    await takeOff(page, 'Bob');
    await storeElsewhere(page, teamId, [{ id: 'Dana-d0d0', name: 'Dana', gender: 'FMP', number: 4 }]);
    expect((await refresh(page)).success).toBe(true);
    // This device lacks both. Dana was added by another coach just now.
    expect(await rosterHere(page, teamId)).toEqual(['Alice 7', 'Dana 4']);
    upload.open();
    await everythingStored(page);

    // The upload for the next player would have brought him back there, too.
    await addPlayer(page, 'Charlie', '3', 'MMP');
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Charlie', 'Dana']);
  });

  test('does not put back a player from an answer from before the removal', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    const answers = await holdAnswers(page, PLAYERS_LIST);

    const refreshed = refresh(page);
    await answers.answered;
    await takeOff(page, 'Bob');
    await everythingStored(page);
    answers.release();

    expect((await refreshed).success).toBe(true);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 7']);
  });

  test('does not bring back an erased player from an older list of players', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    const answers = await holdAnswers(page, PLAYERS_LIST);

    const refreshed = refresh(page);
    await answers.answered;
    await erasePlayer(page, 'Bob');
    // Someone else of that name joins. The old list must not make them the
    // erased player either: the server would not keep them on the team.
    await addPlayer(page, 'Bob', '12', 'MMP');
    await everythingStored(page);
    answers.release();
    expect((await refreshed).success).toBe(true);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 7', 'Bob 12']);

    await addPlayer(page, 'Charlie', '3', 'MMP');
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
  });

  test('does not bring back an erased player from an older list of teams', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    const answers = await holdAnswers(page, TEAMS_LIST);
    // Another coach saved a line. A line lists its players by name.
    await storeElsewhere(page, teamId, [], { lines: [{ name: 'Zone', players: ['Alice', 'Bob'] }] });

    const refreshed = refresh(page);
    await answers.answered;
    await erasePlayer(page, 'Bob');
    answers.release();

    expect((await refreshed).success).toBe(true);
    expect(await keptHere(page, teamId)).toContain('Alice');
    expect(await keptHere(page, teamId)).not.toContain('Bob');
  });

  test('does not bring back an erased team from an older list of teams', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const { name } = await storedTeam(page, teamId);
    await backToTeams(page);
    const answers = await holdAnswers(page, TEAMS_LIST);

    const refreshed = refresh(page);
    await answers.answered;
    await page.locator('.team-header', { hasText: name }).getByTitle('Erase team permanently').click();
    await confirmErase(page);
    answers.release();

    expect((await refreshed).success).toBe(true);
    expect(await keptHere(page, teamId)).toBe('[]');
  });

  // The server writes its times without a time zone, and the app reads them as
  // local ones. To a coach west of the server, a stored player looks hours
  // newer than an edit made a moment ago.
  test.describe('for a coach west of the server', () => {
    test.use({ timezoneId: 'Pacific/Honolulu' });

    test('leaves a player alone while an edit of them is waiting', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const upload = await holdUploads(page, PLAYER_UPLOADS);

      await giveNumber(page, 'Alice', '8');
      expect((await refresh(page)).success).toBe(true);
      expect(await rosterHere(page, teamId)).toEqual(['Alice 8']);
      upload.open();
      await everythingStored(page);
    });

    test('does not take over a player from an answer from before the edit', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const answers = await holdAnswers(page, PLAYERS_LIST);

      const refreshed = refresh(page);
      await answers.answered;
      await giveNumber(page, 'Alice', '8');
      await everythingStored(page);
      answers.release();

      expect((await refreshed).success).toBe(true);
      expect(await rosterHere(page, teamId)).toEqual(['Alice 8']);
    });
  });

  test('still takes over what another coach changed', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const { name, playerIds: [aliceId] } = await storedTeam(page, teamId);
    await storeElsewhere(page, teamId, [
      { id: aliceId, name: 'Alice', gender: 'FMP', number: 8 },
      { id: 'Bob-b0b0', name: 'Bob', gender: 'MMP', number: 11 },
    ], { name: `${name} B` });

    expect((await refresh(page)).success).toBe(true);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 8', 'Bob 11']);
    expect(await nameHere(page, teamId)).toBe(`${name} B`);
  });

  // This device's change is stored, but it does not hear of that for a while.
  // Another coach's change comes in between: a refresh passes it over with the
  // rest of the answer, and by the next interval nothing new has happened on
  // the server. Missed, it would be undone by the next upload from here.
  test('asks again for a team it passed over', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const { name } = await storedTeam(page, teamId);
    const uploads = await holdAnswers(page, TEAM_UPLOADS);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await uploads.answered;
    await storeElsewhere(page, teamId, [], { name: `${name} B` });

    await refreshIfDue(page);
    expect(await nameHere(page, teamId)).toBe(name);
    uploads.release();
    await everythingStored(page);

    await expect.poll(async () => {
      await refreshIfDue(page);
      return nameHere(page, teamId);
    }).toBe(`${name} B`);
  });

  // The check for updates has noted another coach's change as seen by the time
  // the refresh asks for it.
  for (const [what, address, status] of [
    ['the list of teams', TEAMS_LIST, 503],
    ['the list of teams, for want of a sign-in,', TEAMS_LIST, 401],
    ['the list of players', PLAYERS_LIST, 503],
  ] as const) {
    test(`asks again when ${what} did not come`, async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const { name, playerIds: [aliceId] } = await storedTeam(page, teamId);
      let refused = 0;
      await page.route(address, (route) => {
        refused += 1;
        return refused > 1 ? route.fallback() : route.fulfill({ status, body: '' });
      });
      await storeElsewhere(page, teamId, [{ id: aliceId, name: 'Alice', gender: 'FMP', number: 9 }], { name: `${name} B` });

      await refreshIfDue(page);
      expect(refused).toBeGreaterThan(0);

      await expect.poll(async () => {
        await refreshIfDue(page);
        return [await nameHere(page, teamId), ...await rosterHere(page, teamId)];
      }).toEqual([`${name} B`, 'Alice 9']);
    });
  }

  test('asks again for a player it passed over', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const { playerIds: [aliceId] } = await storedTeam(page, teamId);
    const uploads = await holdAnswers(page, PLAYER_UPLOADS);
    await giveNumber(page, 'Alice', '8');
    await uploads.answered;
    await storeElsewhere(page, teamId, [{ id: aliceId, name: 'Alice', gender: 'FMP', number: 9 }]);

    await refreshIfDue(page);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 8']);
    uploads.release();
    await everythingStored(page);

    await expect.poll(async () => {
      await refreshIfDue(page);
      return rosterHere(page, teamId);
    }).toEqual(['Alice 9']);
  });

  for (const loop of ['autoSync', 'rosterPoll'] as const) {
    test(`leaves the ticks for a new line on the roster (${loop})`, async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const { playerIds: [aliceId] } = await storedTeam(page, teamId);
      await addPlayer(page, 'Bob', '11', 'MMP');
      await everythingStored(page);

      await tickBox(page, 'Alice').check();
      await storeElsewhere(page, teamId, [{ id: aliceId, name: 'Alice', gender: 'FMP', number: 9 }]);
      await intervalPasses(page, loop);
      await expect(rosterRow(page, 'Alice')).toContainText('Alice (9)');
      await tickBox(page, 'Bob').check();
      await createLine(page, 'Handlers');

      expect(await linesHere(page, teamId)).toEqual(['Handlers: Alice, Bob']);
      // They were for this line. The next one starts without.
      await expect(tickBox(page, 'Alice')).not.toBeChecked();
    });
  }

  // The roster shows the players at once, and their stats when the team's
  // games have loaded. That draws it again, too, and a refresh can come before.
  test('leaves the ticks for a new line on the roster while its stats load', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const { playerIds: [aliceId] } = await storedTeam(page, teamId);
    await page.reload();
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    const games = await holdAnswers(page, /\/api\/games(\?|$)/);
    await page.evaluate(async id => {
      const { teams, setCurrentTeam } = await import('/store/storage.js' as string);
      setCurrentTeam(teams.find((t: any) => t.id === id));
      const { showEditRosterScreen } = await import('/screens/navigation.js' as string);
      showEditRosterScreen('selectTeamScreen');
    }, teamId);
    await tickBox(page, 'Alice').check();

    await storeElsewhere(page, teamId, [{ id: aliceId, name: 'Alice', gender: 'FMP', number: 9 }]);
    await intervalPasses(page, 'rosterPoll');
    await expect(rosterRow(page, 'Alice')).toContainText('Alice (9)');
    await expect(tickBox(page, 'Alice')).toBeChecked();
    const drawnBefore = await tickBox(page, 'Alice').elementHandle();

    games.release();
    await expect.poll(() => drawnBefore!.evaluate(box => box.isConnected)).toBe(false);
    await expect(tickBox(page, 'Alice')).toBeChecked();
  });

  test('does not take away a line that was just made', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await tickBox(page, 'Alice').check();
    await createLine(page, 'Handlers');
    await everythingStored(page);
    await makeStoredTeamNewer(page, teamId);

    await refresh(page);
    expect(await linesHere(page, teamId)).toEqual(['Handlers: Alice']);
  });

  test('does not bring back a line that was just deleted', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await storeElsewhere(page, teamId, [], { lines: [{ name: 'Handlers', players: ['Alice'], lastUsed: null }] });
    await refresh(page);
    expect(await linesHere(page, teamId)).toEqual(['Handlers: Alice']);

    await page.click('.delete-line-button');
    await page.check('#line-0');
    await page.click('.delete-line-dialog .delete');
    await everythingStored(page);
    await makeStoredTeamNewer(page, teamId);

    await refresh(page);
    expect(await linesHere(page, teamId)).toEqual([]);
  });

  // The dialog lists the lines as they were when it was opened. A line is not
  // edited but made anew, so another coach's change moves the others up.
  for (const [what, changed, left] of [
    ['has another place by now', ['Zone: Alice', 'Deep: Alice'], ['Deep: Alice']],
    ['was made anew meanwhile', ['Handlers: Alice', 'Zone: Alice, Bob'], ['Handlers: Alice', 'Zone: Alice, Bob']],
  ]) {
    test(`does not have another line deleted when the chosen one ${what}`, async ({ page }) => {
      const teamId = await teamWithAlice(page);
      const storeLines = (lines: string[]) => storeElsewhere(page, teamId, [], {
        lines: lines.map(line => {
          const [name, players] = line.split(': ');
          return { name, players: players.split(', '), lastUsed: null };
        }),
      });
      await storeLines(['Handlers: Alice', 'Zone: Alice']);
      await refresh(page);
      await page.click('.delete-line-button');
      await page.check('#line-1');
      await storeLines(changed as string[]);

      await refresh(page);
      await page.click('.delete-line-dialog .delete');
      await expect(page.locator('.delete-line-dialog')).toHaveCount(0);
      await everythingStored(page);
      expect(await linesHere(page, teamId)).toEqual(left);
      expect((await storedTeam(page, teamId)).lines.map((line: any) => `${line.name}: ${line.players.join(', ')}`)).toEqual(left);
    });
  }

  test.describe('while the settings of a team are open', () => {
    // Two pictures of one pixel.
    const RED = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR42mO4IycHAALyARlNudhnAAAAAElFTkSuQmCC';
    const BLUE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR42mOQs7kDAAGyATfBjyy7AAAAAElFTkSuQmCC';

    test('leaves a new icon to be saved', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await openTeamSettings(page);
      await loadIcon(page, RED);
      await makeStoredTeamNewer(page, teamId);

      await refresh(page);
      await saveIdentity(page);
      expect((await storedTeam(page, teamId)).iconUrl).toBe(RED);
    });

    test('leaves a removed icon to be saved', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await storeElsewhere(page, teamId, [], { iconUrl: RED });
      await refresh(page);
      await openTeamSettings(page);
      await page.click('#clearIconBtn');
      await expect(page.locator('#iconStatus')).toHaveText('Icon removed');

      await refresh(page);
      await saveIdentity(page);
      expect((await storedTeam(page, teamId)).iconUrl).toBeNull();
    });

    test('leaves a new icon to be saved after a look at the email lists', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await openTeamSettings(page);
      await loadIcon(page, RED);
      await page.click('#openTeamMailBtn');
      await page.click('#backFromTeamMailBtn');
      await expect(page.locator('#iconPreview')).toHaveAttribute('src', RED);
      await makeStoredTeamNewer(page, teamId);

      await refresh(page);
      await saveIdentity(page);
      expect((await storedTeam(page, teamId)).iconUrl).toBe(RED);
    });

    // A picture can take a while to load, and the coach goes on meanwhile.
    test('does not have an icon saved for another team than it was loaded for', async ({ page }) => {
      await teamWithAlice(page);
      const picture = gate();
      await page.route('**/api/proxy-image', async route => {
        await picture.opened;
        await route.fulfill({ json: { dataUrl: RED } });
      });
      await openTeamSettings(page);
      await page.fill('#teamIconUrlInput', 'https://icons.example/team.png');
      await page.click('#fetchIconBtn');
      await page.click('#backFromSettingsBtn');
      await page.click('#backFromStartGameBtn');
      const uploaded = page.waitForRequest(r => TEAM_UPLOADS.test(r.url()) && r.method() === 'POST');
      await createTeam(page, 'Another Team');
      const otherId = (await uploaded).postDataJSON().id as string;
      await openTeamSettings(page);

      picture.open();
      await expect(page.locator('#fetchIconBtn')).toBeEnabled();
      await expect(page.locator('#iconPreviewContainer')).toBeHidden();
      await saveIdentity(page);
      expect((await storedTeam(page, otherId)).iconUrl).toBeNull();
    });

    // An icon is saved once. After that the stored one counts again.
    test("does not put a saved icon over another coach's with the next save", async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await openTeamSettings(page);
      await loadIcon(page, RED);
      await saveIdentity(page);
      await storeElsewhere(page, teamId, [], { iconUrl: BLUE });

      await refresh(page);
      await page.fill('#teamSymbolInput', 'RTT');
      await saveIdentity(page);
      expect(await storedTeam(page, teamId)).toMatchObject({ teamSymbol: 'RTT', iconUrl: BLUE });
    });

    test('does not keep an icon that was not saved for the next visit', async ({ page }) => {
      const teamId = await teamWithAlice(page);
      await openTeamSettings(page);
      await loadIcon(page, RED);
      await page.click('#backFromSettingsBtn');
      await storeElsewhere(page, teamId, [], { iconUrl: BLUE });

      await refresh(page);
      await openTeamSettings(page);
      await page.fill('#teamSymbolInput', 'RTT');
      await saveIdentity(page);
      expect(await storedTeam(page, teamId)).toMatchObject({ teamSymbol: 'RTT', iconUrl: BLUE });
    });
  });
});
