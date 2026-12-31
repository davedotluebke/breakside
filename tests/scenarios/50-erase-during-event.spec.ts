/**
 * Erasing a player takes them off the event as this device has it: off the
 * event that is on, out of an upload of the event that still waits, and out
 * of a team or an event that was set aside (teams/erasure.js,
 * store/erasureCleanup.js).
 *
 * The server takes an erased player out of every event it stores and out of
 * every event it is sent. But a player's id is made of the name, and until an
 * upload has been sent it is on the device; one that was set aside is never
 * sent. An event keeps its people in a roster of its own, which the cleanup
 * after an erase did not look at.
 *
 * What an erase does to the team on the device: 45-team-refresh.spec.ts and
 * 48-team-upload.spec.ts.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { addPlayer } from '../helpers/app';
import { coachHeaders } from '../helpers/controllerApi';
import {
  coach, gate, everythingStored, erasePlayer, eventGameOn,
} from '../helpers/storedTeam';

const EVENT_UPLOADS = /\/api\/events\/[^/]+$/;
const QUEUE_KEY = 'breakside_sync_queue';
const SET_ASIDE_KEY = 'syncDeadLetter';

/** Player ids are `{name}-{hash}`. */
const names = (ids: string[]) => ids.map(id => id.replace(/-[^-]*$/, '')).sort();

/** Who is on the event that is on, as this device has it. */
async function onEventHere(page: Page) {
  return names(await page.evaluate(async () => {
    const { currentEvent } = await import('/store/storage.js' as string);
    return currentEvent.roster.playerIds as string[];
  }));
}

/** Who is on the stored event of the game that is on. */
async function onStoredEvent(page: Page) {
  const eventId = await page.evaluate(() => (window as any).currentGame().eventId);
  const resp = await page.request.get(`${BACKEND_URL}/api/events/${eventId}`, { headers: coachHeaders(coach()) });
  return names((await resp.json()).roster.playerIds);
}

/** A list the device keeps, as it is stored. */
const kept = (page: Page, key: string) => page.evaluate(k => localStorage.getItem(k) || '[]', key);

/** A game of an event is on, with Alice and Bob; the coach is on the team's roster. */
async function eventGameWithBob(page: Page) {
  await eventGameOn(page);
  await addPlayer(page, 'Bob', '11', 'MMP');
  await everythingStored(page);
  expect(await onEventHere(page)).toEqual(['Alice', 'Bob']);
  expect(await onStoredEvent(page)).toEqual(['Alice', 'Bob']);
}

// The app may have asked for something just before a test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

test.describe('erasing a player during a game of an event', () => {
  test('takes them off the event that is on, and the next upload of it does not name them', async ({ page }) => {
    await eventGameWithBob(page);
    await erasePlayer(page, 'Bob');
    expect(await onEventHere(page)).toEqual(['Alice']);

    // Omar joins the event that is on, and the device sends the whole event.
    const sent: string[] = [];
    page.on('request', r => {
      if (EVENT_UPLOADS.test(r.url()) && r.method() === 'PUT') sent.push(r.postData() || '');
    });
    await addPlayer(page, 'Omar', '5', 'MMP');
    await everythingStored(page);
    expect(sent.length).toBeGreaterThan(0);
    for (const upload of sent) expect(upload).not.toContain('Bob');
    expect(await onStoredEvent(page)).toEqual(['Alice', 'Omar']);
  });

  test('takes them out of an upload of the event that still waits', async ({ page }) => {
    await eventGameWithBob(page);

    // An upload of the event, with Bob on it, that does not get through.
    const reached = gate();
    const release = gate();
    await page.route(EVENT_UPLOADS, async route => {
      if (route.request().method() === 'PUT') {
        reached.open();
        await release.opened;
      }
      await route.continue();
    });
    await addPlayer(page, 'Omar', '5', 'MMP');
    await reached.opened;
    expect(await kept(page, QUEUE_KEY)).toContain('Bob');

    await erasePlayer(page, 'Bob');
    const waiting = JSON.parse(await kept(page, QUEUE_KEY));
    expect(waiting.map((item: any) => item.type)).toContain('event');
    expect(JSON.stringify(waiting)).not.toContain('Bob');

    release.open();
    await everythingStored(page);
    expect(await onStoredEvent(page)).toEqual(['Alice', 'Omar']);
  });

  test('takes them out of a team and an event that were set aside, and keeps those', async ({ page }) => {
    await eventGameWithBob(page);
    // What the queue sets aside after its last try: the upload as it was.
    await page.evaluate(async key => {
      const { currentEvent, currentTeam, serializeTournamentEvent } = await import('/store/storage.js' as string);
      const at = { retryCount: 5, quarantinedAt: new Date().toISOString() };
      localStorage.setItem(key, JSON.stringify([
        { type: 'event', action: 'update', id: currentEvent.id, data: serializeTournamentEvent(currentEvent), ...at },
        { type: 'team', action: 'update', id: currentTeam.id, ...at,
          data: { id: currentTeam.id, name: currentTeam.name, playerIds: currentTeam.teamRoster.map((p: any) => p.id) } },
      ]));
    }, SET_ASIDE_KEY);
    expect(await kept(page, SET_ASIDE_KEY)).toContain('Bob');

    await erasePlayer(page, 'Bob');
    const setAside = JSON.parse(await kept(page, SET_ASIDE_KEY));
    expect(setAside.map((item: any) => item.type)).toEqual(['event', 'team']);
    expect(names(setAside[0].data.roster.playerIds)).toEqual(['Alice']);
    expect(names(setAside[1].data.playerIds)).toEqual(['Alice']);
    expect(JSON.stringify(setAside)).not.toContain('Bob');
  });
});
