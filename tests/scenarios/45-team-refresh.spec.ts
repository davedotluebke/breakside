/**
 * A refresh of the teams never undoes a change made on this device
 * (store/sync.js syncUserTeams, changedHereSince).
 *
 * The app asks for the account's teams every few seconds and takes over what
 * looks newer. Two answers look newer and are not: one that comes while an
 * upload of the team is still waiting, and one that was on its way while the
 * upload went through. Both list the team as it was before. Taken over, a
 * player just added was off the team on this device, and the next upload,
 * for the next player, took them off the stored team as well.
 *
 * Each test puts a refresh into one of these gaps and then adds one more
 * player, as a coach would. The players' own list, which the refresh asks for
 * next and which mends the team when it arrives, is out of reach throughout:
 * on a slow connection it is, for a while.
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
  await page.route(/\/api\/teams\/[^/]+\/players$/, route => route.fulfill({ status: 503, body: '' }));
  return teamId;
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
    const upload = gate();
    await page.route(/\/api\/teams$/, async route => {
      if (route.request().method() === 'POST') await upload.opened;
      await route.continue();
    });

    await addPlayer(page, 'Bob', '11', 'MMP');
    expect((await refresh(page)).success).toBe(true);
    await addPlayer(page, 'Charlie', '3', 'MMP');
    upload.open();

    await everythingStored(page);
    expect(await storedNames(page, teamId)).toEqual(['Alice', 'Bob', 'Charlie']);
  });

  test('does not take over an answer from before an upload that has arrived since', async ({ page }) => {
    const teamId = await teamWithAlice(page);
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

  test("still takes over another coach's change", async ({ page }) => {
    const teamId = await teamWithAlice(page);
    const stored = await (await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(COACH) })).json();
    const renamed = await page.request.post(`${BACKEND_URL}/api/teams`, {
      headers: coachHeaders(COACH),
      data: { ...stored, name: `${stored.name} B`, updatedAt: new Date().toISOString() },
    });
    expect(renamed.ok()).toBeTruthy();

    expect((await refresh(page)).success).toBe(true);
    const here = await page.evaluate(id => (window as any).teams.find((t: any) => t.id === id).name, teamId);
    expect(here).toBe(`${stored.name} B`);
  });
});
