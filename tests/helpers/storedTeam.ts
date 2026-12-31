/**
 * One team in two places: on the device a test drives, and on the server.
 *
 * For the specs about what the app sends of a team and what it takes over
 * (45-team-refresh, 46-team-lines, 48-team-upload, 49-team-during-game): a
 * coach's own team to work with, what a coach does on the roster screen and
 * during a game, what each side has of the team afterwards, another coach's
 * change made on the server, and ways to put one request in front of another.
 */
import { test, expect, Browser, Page } from '@playwright/test';
import { TEST_PARAMS, BACKEND_URL } from './constants';
import { createTeam, openEditRoster, addPlayer, backToStartGame, startGame } from './app';
import { coachHeaders } from './controllerApi';

/**
 * Every run of a test has a coach of its own. A refresh asks for all of a
 * coach's teams, and one coach for all tests would have those of the others.
 */
export function coach() {
  const { testId, repeatEachIndex, retry } = test.info();
  return `coach-${testId}-${repeatEachIndex}-${retry}`;
}

/** The player whom another coach adds, in the tests about that. */
export const DANA = { id: 'Dana-d0d0', name: 'Dana', gender: 'FMP', number: '22' };

// ─── The requests ───────────────────────────────────────────────────────────

export const TEAM_UPLOADS = /\/api\/teams$/;
export const PLAYER_UPLOADS = /\/api\/players$/;
export const TEAMS_LIST = /\/api\/auth\/teams$/;
export const PLAYERS_LIST = /\/api\/teams\/[^/]+\/players$/;
export const STORED_TEAM = /\/api\/teams\/[^/]+$/;

/** Something to wait for, and the call that ends the wait. */
export function gate() {
  let open = () => {};
  const opened = new Promise<void>(resolve => { open = resolve; });
  return { open, opened };
}

/** Uploads to this address wait until the gate is opened. */
export async function holdUploads(page: Page, address: RegExp) {
  const upload = gate();
  await page.route(address, async route => {
    if (route.request().method() === 'POST') await upload.opened;
    await route.continue();
  });
  return upload;
}

/** The server answers at this address at once; the page gets it on release. */
export async function holdAnswers(page: Page, address: RegExp) {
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

/** Nothing is left on this device's queue. */
export async function everythingStored(page: Page) {
  await expect
    .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('breakside_sync_queue') || '[]').length),
      { message: 'the uploads never finished', timeout: 15_000 })
    .toBe(0);
}

// ─── What a coach does ──────────────────────────────────────────────────────

/** The app's start screen, for this test's coach. */
export async function openApp(page: Page) {
  await page.goto(`/?${TEST_PARAMS}&testUserId=${coach()}`);
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

/** A team with Alice on it, stored; the coach is on the roster screen. */
export async function teamWithAlice(page: Page) {
  await openApp(page);
  const uploaded = page.waitForRequest(r => TEAM_UPLOADS.test(r.url()) && r.method() === 'POST');
  // A game's id is made of the names and the time, and tests that run side by
  // side could come to the same one: so each run has a name of its own.
  await createTeam(page, `Refresh Test Team ${coach().slice(-9)}`);
  const teamId = (await uploaded).postDataJSON().id as string;
  await openEditRoster(page);
  await addPlayer(page, 'Alice', '7', 'FMP');
  await everythingStored(page);
  expect(await storedNames(page, teamId)).toEqual(['Alice']);
  return teamId;
}

export const rosterRow = (page: Page, name: string) => page.locator('#rosterList tr', { hasText: name });
export const tickBox = (page: Page, name: string) => rosterRow(page, name).locator('input[type="checkbox"]');

/** Take a player off the team, as a coach does it. */
export async function takeOff(page: Page, name: string) {
  page.once('dialog', dialog => dialog.accept());
  await page.locator('#rosterList').getByText(name).click();
  await page.click('#editPlayerDeleteBtn');
  await expect(page.locator('#rosterList').getByText(name)).toHaveCount(0);
}

/** Erase a player for good, as a coach does it. */
export async function erasePlayer(page: Page, name: string) {
  await page.locator('#rosterList').getByText(name).click();
  await page.click('#editPlayerEraseBtn');
  await confirmErase(page);
  await expect(page.locator('#rosterList').getByText(name)).toHaveCount(0);
}

/** Go through the erase dialog, once it has counted what there is. */
export async function confirmErase(page: Page) {
  await page.fill('#eraseTypeInput', 'ERASE');
  await page.click('#eraseConfirmBtn');
  await expect(page.locator('#eraseCancelBtn')).toHaveText('Done');
  await page.click('#eraseCancelBtn');
}

/** Make a line of the players who are ticked, as a coach does it. */
export async function createLine(page: Page, name: string) {
  await page.fill('.line-name-input', name);
  await page.click('.add-line-button');
}

/** Delete the line that comes first in the list. */
export async function deleteFirstLine(page: Page) {
  await page.click('.delete-line-button');
  await page.check('#line-0');
  await page.click('.delete-line-dialog .delete');
}

/** On the first screen. A team with a game that is on can be open already. */
export async function openTeamCard(page: Page) {
  await expect(page.locator('.team-header')).toBeVisible();
  if (!await page.locator('.team-games-container').isVisible()) await page.locator('.team-header').click();
}

/** From the roster to the card of the team on the first screen. */
export async function backToTeamCard(page: Page) {
  await backToStartGame(page);
  await page.click('#backFromStartGameBtn');
  await openTeamCard(page);
}

// ─── During a game ──────────────────────────────────────────────────────────

/** How often the app looks for changes on the roster screen. */
export const REFRESH_INTERVAL_MS = 10_000;

/** From the game to the team's roster. */
export async function openRoster(page: Page) {
  await page.click('#gameMenuBtn');
  await page.click('#menuRoster');
  await expect(page.locator('#rosterList')).toBeVisible();
}

/** From the roster to the game it was opened from. */
export async function backToGame(page: Page) {
  await page.click('#backToStartGameBtn');
  await expect(page.locator('.game-screen-container')).toBeVisible();
}

/** A game of a team with Alice is on; the coach is on the team's roster. */
export async function gameOn(page: Page) {
  const teamId = await teamWithAlice(page);
  await backToStartGame(page);
  await startGame(page, 'offense');
  await openRoster(page);
  await everythingStored(page);
  return teamId;
}

/** As gameOn, with a game of an event. */
export async function eventGameOn(page: Page) {
  const teamId = await teamWithAlice(page);
  await backToTeamCard(page);
  await page.click('.new-event-btn');
  await page.fill('#newEventName', 'Fall Test Classic');
  await page.click('#createEventBtn');
  await page.click('.event-new-game-btn');
  await startGame(page, 'offense');
  await openRoster(page);
  await everythingStored(page);
  return teamId;
}

/** Another device in the game that is on. Its context is the caller's to close. */
export async function joinGame(browser: Browser) {
  const page = await (await browser.newContext()).newPage();
  await openApp(page);
  await openTeamCard(page);
  await page.locator('.game-item .game-join-btn', { hasText: 'Join' }).click();
  await expect(page.locator('.game-screen-container')).toBeVisible();
  return page;
}

// ─── What the team is, here and on the server ───────────────────────────────

type Line = { name: string; players: string[] };

/** Lines with their players, one string each: `Handlers: Alice, Bob`. */
export const asText = (lines: Line[]) => lines.map(line => `${line.name}: ${line.players.join(', ')}`);

/** The team's lines with their players, as this device has them. */
export async function linesHere(page: Page, teamId: string): Promise<string[]> {
  return asText(await page.evaluate(id => (window as any).teams.find((t: any) => t.id === id).lines, teamId));
}

/** Name and number of everyone on the team, as this device has it. */
export function rosterHere(page: Page, teamId: string): Promise<string[]> {
  return page.evaluate(id => (window as any).teams.find((t: any) => t.id === id)
    .teamRoster.map((p: any) => `${p.name} ${p.number}`).sort(), teamId);
}

/** All that this device has stored of the team; nothing if it has no such team. */
export function keptHere(page: Page, teamId: string): Promise<string> {
  return page.evaluate(id => {
    const teams = JSON.parse(localStorage.getItem('teamsData') || '[]');
    return JSON.stringify(teams.filter((t: any) => t.id === id));
  }, teamId);
}

export async function storedTeam(page: Page, teamId: string) {
  const resp = await page.request.get(`${BACKEND_URL}/api/teams/${teamId}`, { headers: coachHeaders(coach()) });
  return resp.json();
}

/** The names on the stored team; player ids are `{name}-{hash}`. */
export async function storedNames(page: Page, teamId: string): Promise<string[]> {
  const ids: string[] = (await storedTeam(page, teamId)).playerIds;
  return ids.map(id => id.replace(/-[^-]*$/, '')).sort();
}

/** The stored team's lines with their players. */
export const storedLines = async (page: Page, teamId: string) => asText((await storedTeam(page, teamId)).lines);

/**
 * Another coach's device stores these players, and the team with them on it.
 * `changes` is what else that coach changed about the team; given a whole
 * team, theirs is made from that one instead of from what is stored by now.
 */
export async function storeElsewhere(page: Page, teamId: string, players: { id: string }[], changes = {}) {
  const team = { ...await storedTeam(page, teamId), ...changes };
  const updatedAt = new Date().toISOString();
  const playerIds = [...new Set([...team.playerIds, ...players.map(p => p.id)])];
  const store = async (kind: string, data: object) => {
    const resp = await page.request.post(`${BACKEND_URL}/api/${kind}`, { headers: coachHeaders(coach()), data });
    expect(resp.ok(), `${kind}: ${resp.status()}`).toBe(true);
  };
  for (const player of players) await store('players', { ...player, teamId, updatedAt });
  await store('teams', { ...team, playerIds, updatedAt });
}
