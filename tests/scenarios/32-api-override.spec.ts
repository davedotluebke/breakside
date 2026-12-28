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
import { keepToThisMachine } from '../helpers/authService';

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
    // The join page asks another host for its fonts; a test run does not.
    await keepToThisMachine(page);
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

test.describe('API override, the app on a public host', () => {
  // The app registers its service worker on any host but localhost, and a
  // worker's own requests are not answered by this test: none may be
  // registered from a page that is served here as the production site.
  test.use({ serviceWorkers: 'block' });

  test('a saved local address is dropped, a typed one is not kept, and neither is ever asked for', async ({ page }) => {
    const LAN = 'http://192.168.1.100:8000';
    // The page is served to the browser under the production host name, from
    // the local files; nothing in this test leaves the machine.
    const asked: string[] = [];
    page.on('request', request => asked.push(request.url()));
    await page.route('**/*', route => route.abort());
    await page.route('https://api.breakside.pro/**', route => route.fulfill({
      status: 404,
      contentType: 'application/json',
      headers: { 'access-control-allow-origin': '*' },
      body: JSON.stringify({ detail: 'Not found' }),
    }));
    await page.route('https://www.breakside.pro/**', async (route) => {
      const { pathname } = new URL(route.request().url());
      try {
        const response = await page.request.get(`${FRONTEND_URL}${pathname}`);
        const body = await response.body();
        await route.fulfill({ status: response.status(), headers: response.headers(), body });
      } catch {
        // The page had moved on (to the landing page) before this file was
        // answered; the browser no longer wants it.
      }
    });

    // What happens to the saved value, and on which page: the app's own
    // page is left for the landing page as soon as it finds nobody signed
    // in, so the page says it while it is still there.
    const changes: Array<{ on: string; value: string | null }> = [];
    await page.exposeFunction('__savedOverrideChanged', (change: { on: string; value: string | null }) => { changes.push(change); });
    await page.addInitScript(([key, lan]) => {
      // A value saved on an earlier visit; put there once, before the first page.
      if (!sessionStorage.getItem('__seeded')) {
        sessionStorage.setItem('__seeded', '1');
        localStorage.setItem(key, lan);
      }
      const { setItem, removeItem } = Storage.prototype;
      Storage.prototype.setItem = function (name: string, value: string) {
        if (this === localStorage && name === key) (window as any).__savedOverrideChanged({ on: location.pathname, value });
        return setItem.call(this, name, value);
      };
      Storage.prototype.removeItem = function (name: string) {
        if (this === localStorage && name === key) (window as any).__savedOverrideChanged({ on: location.pathname, value: null });
        return removeItem.call(this, name);
      };
    }, [SAVED_KEY, LAN]);

    // A saved LAN address, from before the rule or from another page.
    await page.goto('https://www.breakside.pro/');
    await page.waitForURL(url => url.pathname.startsWith('/landing/'));
    expect(changes).toEqual([{ on: '/', value: null }]);
    expect(await savedOverride(page)).toBeNull();

    // A local address typed into the address of the production site.
    changes.length = 0;
    await page.goto(`https://www.breakside.pro/?api=${encodeURIComponent(BACKEND_URL)}`);
    await page.waitForURL(url => url.pathname.startsWith('/landing/'));
    expect(changes).toEqual([]);
    expect(await savedOverride(page)).toBeNull();

    // Neither address was asked for at any point, by any page on the way.
    const hosts = [...new Set(asked.map(url => new URL(url).host))];
    expect(hosts).not.toContain(new URL(LAN).host);
    expect(hosts).not.toContain(new URL(BACKEND_URL).host);
    // What was asked of an API went to the production one.
    for (const url of asked.filter(candidate => new URL(candidate).pathname.startsWith('/api/'))) {
      expect(url.startsWith('https://api.breakside.pro/')).toBe(true);
    }
  });
});
