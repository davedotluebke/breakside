/**
 * The API override keeps only an origin
 *
 * `?api=<url>` (and the value it saves under `breakside_api_url`) chooses the
 * server the app talks to. Whatever is typed, only the scheme, host and port
 * are kept and used, so every request is `<origin>/api/…`. A loopback or LAN
 * address is honoured only on a development page (one served from such a
 * host itself, or staging): any other page accepts the production API or
 * nothing. utils/apiOrigin.js has the rule; landing/apiOrigin.js is its twin
 * for the landing pages; tests/unit/apiOrigin.test.mjs runs both through every
 * page host.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL, FRONTEND_URL } from '../helpers/constants';

/** A value with more in it than an origin. */
const WITH_EXTRAS = `${BACKEND_URL}/some/path?x=1#part`;

const SAVED_KEY = 'breakside_api_url';

const savedOverride = (page: Page) => page.evaluate(key => localStorage.getItem(key), SAVED_KEY);

const apiBaseInUse = (page: Page) => page.evaluate(async () => {
  const { API_BASE_URL } = await import('/store/sync.js');
  return API_BASE_URL;
});

/** Every request the page makes to the test backend, as it is made. */
function recordBackendRequests(page: Page): string[] {
  const seen: string[] = [];
  page.on('request', r => { if (r.url().startsWith(BACKEND_URL)) seen.push(r.url()); });
  return seen;
}

async function appIsUp(page: Page) {
  await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });
}

test.describe('API override', () => {
  test('the app saves and uses the origin of what was typed', async ({ page }) => {
    const requests = recordBackendRequests(page);
    await page.goto(`/?testMode=true&api=${encodeURIComponent(WITH_EXTRAS)}`);
    await appIsUp(page);

    expect(await savedOverride(page)).toBe(BACKEND_URL);
    expect(await apiBaseInUse(page)).toBe(BACKEND_URL);
    // The parameter is gone from the address bar; the rest of the query stays.
    expect(new URL(page.url()).search).toBe('?testMode=true');

    // Every call the app made went to a path of its own under that origin.
    await expect.poll(() => requests.length).toBeGreaterThan(0);
    for (const url of requests) {
      expect(new URL(url).pathname, url).toMatch(/^\/(api\/|health$)/);
    }
  });

  test('a saved value is reduced to its origin on the next load', async ({ page }) => {
    await page.addInitScript(({ key, value }) => {
      try { localStorage.setItem(key, value); } catch { /* about:blank */ }
    }, { key: SAVED_KEY, value: WITH_EXTRAS });
    const requests = recordBackendRequests(page);
    await page.goto('/?testMode=true');
    await appIsUp(page);

    expect(await savedOverride(page)).toBe(BACKEND_URL);
    expect(await apiBaseInUse(page)).toBe(BACKEND_URL);
    await expect.poll(() => requests.length).toBeGreaterThan(0);
    for (const url of requests) {
      expect(new URL(url).pathname, url).toMatch(/^\/(api\/|health$)/);
    }
  });

  test('?api=reset removes the saved value', async ({ page }) => {
    await page.addInitScript(({ key, value }) => {
      try { localStorage.setItem(key, value); } catch { /* about:blank */ }
    }, { key: SAVED_KEY, value: BACKEND_URL });
    // Without an override a localhost page talks to port 8000; nothing from
    // this test should reach whatever may be listening there.
    await page.route('http://localhost:8000/**', route => route.abort());
    await page.goto('/?testMode=true&api=reset');
    await appIsUp(page);

    expect(await savedOverride(page)).toBeNull();
    expect(await apiBaseInUse(page)).toBe('http://localhost:8000');
  });

  test('the join page uses the origin of what was typed', async ({ page }) => {
    const requests = recordBackendRequests(page);
    await page.goto(`/landing/join.html?code=ABCD1234&api=${encodeURIComponent(WITH_EXTRAS)}`);
    await expect.poll(() => requests).toEqual([`${BACKEND_URL}/api/invites/ABCD1234/info`]);
  });

  test('the join page on a public host does not honour a local address', async ({ page }) => {
    // The page is served to the browser under the production host name, from
    // the local files; nothing in this test leaves the machine.
    const apiCalls: string[] = [];
    await page.route('**/*', (route) => {
      const url = route.request().url();
      if (url.includes('/api/')) apiCalls.push(url);
      return route.abort();
    });
    await page.route('https://api.breakside.pro/**', (route) => {
      apiCalls.push(route.request().url());
      return route.fulfill({
        status: 404,
        contentType: 'application/json',
        headers: { 'access-control-allow-origin': '*' },
        body: JSON.stringify({ detail: 'Invite not found' }),
      });
    });
    await page.route('https://www.breakside.pro/**', async (route) => {
      const { pathname } = new URL(route.request().url());
      const response = await page.request.get(`${FRONTEND_URL}${pathname}`);
      await route.fulfill({ response });
    });

    await page.goto(`https://www.breakside.pro/landing/join.html?code=ABCD1234&api=${encodeURIComponent(BACKEND_URL)}`);
    await expect.poll(() => apiCalls).toEqual(['https://api.breakside.pro/api/invites/ABCD1234/info']);

    // The production API itself may be named, with or without extras.
    apiCalls.length = 0;
    await page.goto(`https://www.breakside.pro/landing/join.html?code=ABCD1234&api=${encodeURIComponent('https://api.breakside.pro/some/path?x=1')}`);
    await expect.poll(() => apiCalls).toEqual(['https://api.breakside.pro/api/invites/ABCD1234/info']);
  });
});
