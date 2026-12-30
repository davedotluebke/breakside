/**
 * A refresh of the teams never undoes a change made on this device
 * (store/sync.js syncUserTeams, changedHereSince).
 *
 * The app asks for the account's teams and their players every few seconds,
 * and takes over what looks newer. Two answers look newer and are not: one
 * that comes while a change made here is still waiting to be stored, and one
 * that was on its way while the change was stored. Both show how things were
 * before. Taken over, a player just added was off the team on this device, and
 * the next upload, for the next player, took them off the stored team as well;
 * a player just taken off was back.
 *
 * Each test puts a refresh into one of these gaps. What another coach changed
 * is still taken over.
 */
import { test, expect, Page } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from '../helpers/constants';
import { createTeam, openEditRoster, addPlayer } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';

const COACH = 'team-refresh-coach';

/** Something to wait for, and the call that ends the wait. */
function gate() {
  let open = () => {};
  const opened = new Promise<void>(resolve => { open = resolve; });
  return { open, opened };
}

/** Player ids are `{name}-{hash}`: the names, sorted. */
const names = (ids: string[]) => ids.map(id => id.replace(/-[^-]*$/, '')).sort();

/** A team with Alice on it, stored; the coach is on the roster screen. */
async function teamWithAlice(page: Page) {
  await page.goto(`/?${TEST_PARAMS}&testUserId=${COACH}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
  const uploaded = page.waitForRequest(r => /\/api\/teams$/.test(r.url()) && r.method() === 'POST');
  await createTeam(page, `Refresh Test Team ${Date.now().toString(36)}-${test.info().workerIndex}`);
  const teamId = (await uploaded).postDataJSON().id as string;
  await openEditRoster(page);
  await addPlayer(page, 'Alice', '7', 'FMP');
  await everythingStored(page);
  expect(await storedNames(page, teamId)).toEqual(['Alice']);
  return teamId;
}

/**
 * The players' list, which the refresh asks for after the team, does not come.
 * When it does, it mends who is on the team; on a slow connection that takes a
 * while, and what the coach does meanwhile is what these tests are about.
 */
function withoutThePlayersList(page: Page) {
  return page.route(/\/api\/teams\/[^/]+\/players$/, route => route.fulfill({ status: 503, body: '' }));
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

/** Name and number of everyone on the team, as this device has it. */
function rosterHere(page: Page, teamId: string): Promise<string[]> {
  return page.evaluate(id => (window as any).teams.find((t: any) => t.id === id)
    .teamRoster.map((p: any) => `${p.name} ${p.number}`).sort(), teamId);
}

async function storedNames(page: Page, teamId: string) {
  const resp = await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(COACH) });
  return names((await resp.json()).playerIds);
}

/** Nothing is left on this device's queue. */
async function everythingStored(page: Page) {
  await expect
    .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]').length),
      { message: 'the uploads never finished', timeout: 15_000 })
    .toBe(0);
}

const refresh = (page: Page) => page.evaluate(() => (window as any).syncUserTeams());

test.describe('a refresh of the teams', () => {
  test('leaves a team alone while an upload of it is waiting', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await withoutThePlayersList(page);
    const upload = await holdUploads(page, /\/api\/teams$/);

    await addPlayer(page, 'Bob', '11', 'MMP');
    expect((await refresh(page)).success).toBe(true);
    await addPlayer(page, 'Charlie', '3', 'MMP');
    upload.open();

    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
  });

  test('does not take over an answer from before an upload that has arrived since', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await withoutThePlayersList(page);
    const asked = gate();
    const answer = gate();
    await page.route(/\/api\/auth\/teams$/, async route => {
      const response = await route.fetch();
      asked.open();
      await answer.opened;
      await route.fulfill({ response });
    });

    const refreshed = refresh(page);
    await asked.opened;
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob']);
    answer.open();
    expect((await refreshed).success).toBe(true);
    await addPlayer(page, 'Charlie', '3', 'MMP');

    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
  });

  test('does not put back a player who was just taken off', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    await addPlayer(page, 'Bob', '11', 'MMP');
    await everythingStored(page);
    const upload = await holdUploads(page, /\/api\/teams$/);

    page.on('dialog', dialog => dialog.accept());
    await page.locator('#rosterList').getByText('Bob').click();
    await page.click('#editPlayerDeleteBtn');
    expect((await refresh(page)).success).toBe(true);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 7']);
    upload.open();
    await everythingStored(page);

    // The upload for the next player would have brought him back there, too.
    await addPlayer(page, 'Charlie', '3', 'MMP');
    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Charlie']);
  });

  test('still takes over what another coach changed', async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const asCoach = { headers: coachHeaders(COACH) };
    const team = await (await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, asCoach)).json();
    const [alice] = (await (await page.request.get(`${BACKEND_URL}/api/teams/${teamId}/players`, asCoach)).json()).players;
    const now = new Date().toISOString();
    const bob = { id: 'Bob-b0b0', name: 'Bob', gender: 'MMP', number: 11, teamId, updatedAt: now };
    for (const [address, data] of [
      ['players', { ...alice, number: 8, updatedAt: now }],
      ['players', bob],
      ['teams', { ...team, name: `${team.name} B`, playerIds: [alice.id, bob.id], updatedAt: now }],
    ] as const) {
      expect((await page.request.post(`${BACKEND_URL}/api/${address}`, { ...asCoach, data })).ok(), address).toBeTruthy();
    }

    expect((await refresh(page)).success).toBe(true);
    expect(await rosterHere(page, teamId)).toEqual(['Alice 8', 'Bob 11']);
    const name = await page.evaluate(id => (window as any).teams.find((t: any) => t.id === id).name, teamId);
    expect(name).toBe(`${team.name} B`);
  });
});
