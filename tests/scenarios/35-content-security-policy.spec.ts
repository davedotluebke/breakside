/**
 * The site under its content security policy, enforced
 *
 * scripts/cloudfront-csp-function.js is the policy the live sites are served
 * with. A local server sends none, so nothing in the rest of this suite would
 * notice a page the policy breaks. This spec serves the working tree from a
 * server of its own that sends that policy, ENFORCED, on every file it has,
 * and answers a path it has no file for as the live origin does: with the
 * app's page, as an error, without the policy. It then uses the site as a
 * person would:
 *
 *   - the harness is real: inline script, an inline handler, and a script,
 *     frame or connection to a host the policy does not name are all refused;
 *   - the app boots (boot.js does what index.html's inline scripts used to),
 *     a game is played, a control wired by name answers its click, and the
 *     export dialog may load Google's sign-in script;
 *   - the sign-in check may load its script and its frame, and the token
 *     reaches the sign-in service;
 *   - the landing, join, docs and privacy pages load with nothing refused;
 *   - short links still land where they should;
 *   - a link from a sign-in mail is sent on to the confirm page and finished
 *     there (tests/scenarios/38-mail-links.spec.ts is that page in full);
 *   - a page opened at any other path the site has no file for is sent to
 *     the app's own address, and nothing of the app runs before it gets
 *     there, with or without the start-up script;
 *   - with the service worker in control, another origin's stylesheet and
 *     script still load (the worker leaves them to the browser), the worker
 *     fills its cache, and the app loads through it;
 *   - with the network gone and nobody signed in, the installed app comes to
 *     rest: on the landing page if the worker holds it, and on its own
 *     sign-in screen if not. It does not go round between the two;
 *   - on the staging host, the page is marked as staging before it is drawn.
 *
 * The only changes made to the policy are the ones a local run needs and a
 * live site does not: the test backend is added as a place to connect to,
 * and for the service worker test a second local server stands in for an
 * outside host. Google, Cloudflare and the sign-in service are stand-ins;
 * nothing here leaves the machine, and a request to an outside host that
 * has no stand-in fails the test that made it.
 *
 * What the policy must contain is tests/unit/contentSecurityPolicy.test.mjs.
 * Background: ARCHITECTURE.md § Content security policy.
 */
import { test as base, expect, Page } from '@playwright/test';
import { execFileSync } from 'child_process';
import fs from 'fs';
import http from 'http';
import { AddressInfo } from 'net';
import path from 'path';
import { BACKEND_URL, REPO_ROOT, TEST_PARAMS } from '../helpers/constants';
import {
  endGame, expectFinalScore, expectScore, goToApp, selectAllPlayers, setupTeamWithPlayers,
  startGame, startPoint, weScoreSkip,
} from '../helpers/app';
import { callsTo, stubAuthService, tokenOf } from '../helpers/authService';
import { openAppSignInScreen, openJoinPage, openLandingPage, typeInto } from '../helpers/authPages';

// ─── The policy, read from the file that is published ───────────────────────

const FUNCTION_SOURCE = fs.readFileSync(path.join(REPO_ROOT, 'scripts', 'cloudfront-csp-function.js'), 'utf8');
const POLICY: string = new Function(`${FUNCTION_SOURCE}\nreturn POLICY;`)();

type Extra = Record<string, string[]>;

/** The policy with more sources allowed under the named directives. */
function policyWith(extra: Extra): string {
  return POLICY.split('; ').map((directive) => {
    const name = directive.split(' ')[0];
    return extra[name] ? `${directive} ${extra[name].join(' ')}` : directive;
  }).join('; ');
}

// ─── A server that sends it ─────────────────────────────────────────────────

const TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json',
  '.xml': 'application/xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.ico': 'image/x-icon',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
  '.mp4': 'video/mp4',
};

interface Site {
  url: string;
  /**
   * The same site by its IPv6 loopback address, or null on a machine without
   * one. A different origin from `url`, and one where the app keeps its
   * service worker: main.js leaves it out on "localhost" and "127.0.0.1"
   * only, its development switch.
   */
  v6: string | null;
  /** Take the network away (every request is cut off unanswered), or give it back. */
  network(up: boolean): void;
  /** Sources to allow on top of the policy, until the next call. */
  allow(extra: Extra): void;
  /** Serve the service worker with this precache list, as a deploy stamps one in. */
  precache(urls: string[]): void;
  /**
   * Keep every answer for the app's own address (/) back until the returned
   * function is called. `asked()` says how many are waiting or were let go.
   */
  holdTheRoot(): { asked(): number; letGo(): void };
  close(): Promise<void>;
}

function listen(server: http.Server, host: string, port = 0): Promise<number> {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, () => resolve((server.address() as AddressInfo).port));
  });
}

/**
 * Serve `handler` on this machine's own addresses only (127.0.0.1 and, where
 * there is one, ::1, which is the first a browser tries for "localhost"):
 * the working tree is not something to offer the local network.
 */
async function listenOnThisMachine(handler: http.RequestListener): Promise<{ port: number; v6: boolean; close(): Promise<void> }> {
  const v4 = http.createServer(handler);
  const port = await listen(v4, '127.0.0.1');
  const servers = [v4];
  const v6 = http.createServer(handler);
  try {
    await listen(v6, '::1', port);
    servers.push(v6);
  } catch { /* no IPv6 here, or the port is taken there: 127.0.0.1 will do */ }
  return { port, v6: servers.length === 2, close: async () => { await Promise.all(servers.map(closeServer)); } };
}

const closeServer = (server: http.Server) => new Promise<void>((resolve) => {
  server.closeAllConnections?.();
  server.close(() => resolve());
});

/**
 * The working tree, served as the live sites serve it, nothing cached:
 *
 *   - a file that exists comes with the policy header, as the edge function
 *     adds it to every answer of the static origin that is not an error;
 *   - a path with no file behind it (a short link, a mistyped address, an
 *     asset named relatively under one of those) is answered with the app's
 *     page and status 404, and WITHOUT the policy: the edge does not run its
 *     function on an error answer. That is why the app must not start from
 *     such a page (utils/appAddress.js).
 */
async function startSite(): Promise<Site> {
  let extra: Extra = {};
  let precacheUrls: string[] = [];
  let held: Promise<void> | null = null;
  let askedForTheRoot = 0;
  let networkUp = true;
  const handler: http.RequestListener = async (request, response) => {
    if (!networkUp) { request.socket.destroy(); return; }
    let pathname = '/';
    try { pathname = decodeURIComponent(new URL(request.url || '/', 'http://site').pathname); } catch { /* served as / */ }
    if (pathname === '/' && held) {
      askedForTheRoot++;
      await held;
    }
    let file = path.normalize(path.join(REPO_ROOT, pathname));
    const headers: Record<string, string> = {
      'Cache-Control': 'no-cache',
      // The one change every test here needs: the test backend is a place
      // the app may connect to, as the real API is on the live sites.
      'Content-Security-Policy': policyWith({
        ...extra,
        'connect-src': [BACKEND_URL, ...(extra['connect-src'] || [])],
      }),
    };
    if (file !== REPO_ROOT && !file.startsWith(REPO_ROOT + path.sep)) {
      response.writeHead(403, headers).end();
      return;
    }
    if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
    if (!fs.existsSync(file)) {
      const page = fs.readFileSync(path.join(REPO_ROOT, 'index.html'));
      response.writeHead(404, {
        'Cache-Control': 'no-cache',
        'Content-Type': TYPES['.html'],
        'Content-Length': String(page.length),
      }).end(page);
      return;
    }
    let body = fs.readFileSync(file);
    if (pathname === '/service-worker.js' && precacheUrls.length) {
      // What a deploy does to this file (increment-version.py stamp).
      const source = body.toString('utf8');
      const empty = 'const PRECACHE_URLS = [];';
      if (!source.includes(empty)) throw new Error('service-worker.js no longer declares an empty PRECACHE_URLS');
      body = Buffer.from(source.replace(empty, `const PRECACHE_URLS = ${JSON.stringify(precacheUrls)};`), 'utf8');
    }
    response.writeHead(200, {
      ...headers,
      'Content-Type': TYPES[path.extname(file).toLowerCase()] || 'application/octet-stream',
      'Content-Length': String(body.length),
    }).end(body);
  };
  const { port, v6, close } = await listenOnThisMachine(handler);
  return {
    url: `http://localhost:${port}`,
    v6: v6 ? `http://[::1]:${port}` : null,
    network(up: boolean) { networkUp = up; },
    allow(more: Extra) { extra = more; },
    precache(urls: string[]) { precacheUrls = urls; },
    holdTheRoot() {
      let letGo: () => void = () => {};
      held = new Promise<void>((resolve) => { letGo = resolve; });
      askedForTheRoot = 0;
      return { asked: () => askedForTheRoot, letGo: () => { held = null; letGo(); } };
    },
    close,
  };
}

/** A second origin with one stylesheet and one script: an "outside host". */
async function startOutsideHost(): Promise<{ url: string; requests: string[]; close(): Promise<void> }> {
  const requests: string[] = [];
  const server = http.createServer((request, response) => {
    requests.push(request.url || '');
    if (request.url === '/outside.css') {
      response.writeHead(200, { 'Content-Type': 'text/css', 'Cache-Control': 'no-store' })
        .end('html { --outside-style: loaded; }');
    } else if (request.url === '/outside.js') {
      response.writeHead(200, { 'Content-Type': 'text/javascript', 'Cache-Control': 'no-store' })
        .end('window.__outsideScript = "ran";');
    } else {
      response.writeHead(404).end();
    }
  });
  // 127.0.0.1, where the site is "localhost": a different origin.
  const port = await listen(server, '127.0.0.1');
  return { url: `http://127.0.0.1:${port}`, requests, close: () => closeServer(server) };
}

// ─── What the browser refused ───────────────────────────────────────────────

interface Violation {
  directive: string;
  blocked: string;
  page: string;
  sample?: string;
}

/**
 * Record everything the policy refuses on this page, across navigations:
 * the browser's own event for it, and the console line it prints.
 */
async function watchPolicy(page: Page): Promise<Violation[]> {
  const seen: Violation[] = [];
  await page.exposeFunction('__policyRefused', (violation: Violation) => { seen.push(violation); });
  await page.addInitScript(() => {
    document.addEventListener('securitypolicyviolation', (event) => {
      (window as any).__policyRefused({
        directive: event.effectiveDirective,
        blocked: event.blockedURI,
        page: location.pathname,
        sample: event.sample || undefined,
      });
    });
  });
  page.on('console', (message) => {
    if (/Content Security Policy/i.test(message.text())) {
      seen.push({ directive: 'console', blocked: message.text().slice(0, 300), page: page.url() });
    }
  });
  return seen;
}

const THIS_MACHINE = ['localhost', '127.0.0.1', '[::1]'];

const test = base.extend<{ refused: Violation[]; unanswered: string[] }, { site: Site }>({
  site: [async ({}, use) => {
    const site = await startSite();
    await use(site);
    await site.close();
  }, { scope: 'worker' }],
  // Every page.goto('/...') in this file, and in the shared helpers it
  // calls, goes to the server that sends the policy.
  baseURL: async ({ site }, use) => { await use(site.url); },
  // Nothing here is to reach a real outside host. A request to one that no
  // stand-in answers (stand-ins are registered later, so they are asked
  // first) is stopped here and fails the test, unless the test says it
  // expected some by emptying this list.
  unanswered: [async ({ page }, use) => {
    const unanswered: string[] = [];
    await page.route(
      url => /^https?:$/.test(url.protocol) && !THIS_MACHINE.includes(url.hostname),
      (route) => { unanswered.push(route.request().url()); return route.abort(); },
    );
    await use(unanswered);
    expect(unanswered, 'requests to an outside host that no stand-in answered').toEqual([]);
  }, { auto: true }],
  refused: async ({ page, site, unanswered }, use) => {
    site.allow({});
    site.precache([]);
    site.network(true);
    await use(await watchPolicy(page));
  },
});

/** Does an inline event handler run on this page? Under the policy it must not. */
const inlineHandler = (page: Page) => page.evaluate(() => {
  const w = window as any;
  delete w.__inlineHandler;
  const button = document.createElement('button');
  button.setAttribute('onclick', 'window.__inlineHandler = "ran";');
  document.body.appendChild(button);
  button.click();
  button.remove();
  return (w.__inlineHandler || 'did not run') as string;
});

// ─── Stand-ins for the outside hosts ────────────────────────────────────────

/** Google Fonts: a stylesheet that names one font file, and that file. */
async function stubFonts(page: Page): Promise<string[]> {
  const requested: string[] = [];
  await page.route('https://fonts.googleapis.com/**', (route) => {
    requested.push(route.request().url());
    return route.fulfill({
      status: 200,
      contentType: 'text/css',
      body: `@font-face { font-family: 'Space Grotesk'; src: url(https://fonts.gstatic.com/s/stub/stub.woff2) format('woff2'); }
             html { --outside-fonts: loaded; }`,
    });
  });
  await page.route('https://fonts.gstatic.com/**', (route) => {
    requested.push(route.request().url());
    return route.fulfill({ status: 404, body: '' });
  });
  return requested;
}

const SITE_KEY = '1x00000000000000000000AA';   // Cloudflare's published test key

/** Serve the app's config with a site key, so the sign-in check is on. */
async function configureSiteKey(page: Page) {
  const source = await (await page.request.get('/auth/config.js')).text();
  const declared = /const BREAKSIDE_TURNSTILE_SITE_KEY = '[^']*';/;
  expect(source).toMatch(declared);
  await page.route('**/auth/config.js', route => route.fulfill({
    status: 200,
    contentType: 'text/javascript; charset=utf-8',
    body: source.replace(declared, `const BREAKSIDE_TURNSTILE_SITE_KEY = '${SITE_KEY}';`),
  }));
}

/**
 * A stand-in for Cloudflare's script that does what the real one does as far
 * as the policy is concerned: it is a script from that host, and it puts a
 * frame from that host on the page. It then answers with a token.
 */
async function stubChallenge(page: Page) {
  await page.route('https://challenges.cloudflare.com/**', (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith('/cdn-cgi/')) {
      return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><title>challenge</title>' });
    }
    return route.fulfill({
      status: 200,
      contentType: 'text/javascript',
      body: `window.turnstile = {
        render(element, params) {
          const frame = document.createElement('iframe');
          frame.addEventListener('load', () => { window.__challengeFrame = 'loaded'; });
          frame.src = 'https://challenges.cloudflare.com/cdn-cgi/challenge-platform/stub';
          element.appendChild(frame);
          this.params = params;
          return 'stub-widget';
        },
        reset() {},
        execute() { setTimeout(() => this.params.callback('token-under-policy'), 0); },
      };`,
    });
  });
}

// ─── The tests ──────────────────────────────────────────────────────────────

test.describe('the site under its content security policy, enforced', () => {
  test('the harness is real: inline script, an inline handler and unlisted hosts are refused', async ({ page, refused }) => {
    await stubFonts(page);
    // The outside host answers, so anything that fails below fails because
    // of the policy and for no other reason.
    await page.route('https://unlisted.example.org/**', route => route.fulfill({
      status: 200,
      contentType: route.request().url().endsWith('.js') ? 'text/javascript' : 'text/html',
      headers: { 'access-control-allow-origin': '*' },
      body: route.request().url().endsWith('.js') ? 'window.__unlistedScript = "ran";' : '<!doctype html>',
    }));
    await page.goto('/privacy.html');

    const result = await page.evaluate(async () => {
      const w = window as any;

      const inline = document.createElement('script');
      inline.textContent = 'window.__inlineScript = "ran";';
      document.head.appendChild(inline);

      const button = document.createElement('button');
      button.setAttribute('onclick', 'window.__inlineHandler = "ran";');
      document.body.appendChild(button);
      button.click();

      const outsideScript = await new Promise<string>((resolve) => {
        const script = document.createElement('script');
        script.onload = () => resolve('loaded');
        script.onerror = () => resolve('refused');
        script.src = 'https://unlisted.example.org/x.js';
        document.head.appendChild(script);
      });

      let connection = 'made';
      try { await fetch('https://unlisted.example.org/collect', { method: 'POST', body: 'x' }); } catch { connection = 'refused'; }

      const frame = document.createElement('iframe');
      frame.src = 'https://unlisted.example.org/frame';
      document.body.appendChild(frame);
      await new Promise(resolve => setTimeout(resolve, 300));

      return {
        inlineScript: w.__inlineScript || 'did not run',
        inlineHandler: w.__inlineHandler || 'did not run',
        outsideScript,
        unlistedScript: w.__unlistedScript || 'did not run',
        connection,
      };
    });

    expect(result).toEqual({
      inlineScript: 'did not run',
      inlineHandler: 'did not run',
      outsideScript: 'refused',
      unlistedScript: 'did not run',
      connection: 'refused',
    });
    // And the browser said so, once for each kind.
    await expect.poll(() => [...new Set(refused.map(v => v.directive))])
      .toEqual(expect.arrayContaining(['script-src-elem', 'script-src-attr', 'connect-src', 'frame-src']));
  });

  test('the app boots, a game is played, and controls answer', async ({ page, refused }) => {
    // What the splash image looked like right after the parser added it and
    // every observer had had its say, which is before it is first painted
    // and long before any module runs.
    await page.addInitScript(() => {
      const w = window as any;
      new MutationObserver((records, observer) => {
        const img = document.querySelector('#splashScreen img');
        if (!img) return;
        observer.disconnect();
        queueMicrotask(() => {
          w.__splashAtFirst = { src: img.getAttribute('src'), light: img.getAttribute('data-light-src') };
        });
      }).observe(document, { childList: true, subtree: true });
    });

    await goToApp(page);

    // boot.js did what the inline scripts used to do.
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    expect(await page.evaluate(() => (window as any).__splashAtFirst)).toEqual({
      src: 'images/logo.wordmark.dark.png',
      light: 'images/logo.wordmark.png',
    });
    await expect(page.locator('head link[rel="icon"]')).toHaveCount(7);
    await expect(page.locator('head link[rel="apple-touch-icon"]')).toHaveAttribute('href', 'images/favicon-192x192.png');
    await expect(page.locator('head link[rel="manifest"]')).toHaveAttribute('href', 'manifest.json');
    await expect(page.locator('head link[rel="preload"][as="image"]')).toHaveAttribute('href', 'images/logo.wordmark.dark.png');
    expect(await page.evaluate(() => [(window as any)._isStaging, (window as any)._darkTheme])).toEqual([false, true]);
    await expect(page.locator('html')).not.toHaveClass(/staging/);
    // The icons, the manifest and the wordmark it named were fetched.
    const fetched = await page.evaluate(() => performance.getEntriesByType('resource').map(entry => new URL(entry.name).pathname));
    expect(fetched).toContain('/images/logo.wordmark.dark.png');

    // No two-tone image is left unseen: in the dark theme one is not shown
    // until it has its dark source (css/base.css), so each must have got it.
    const wordmarks = () => page.evaluate(() => [...document.querySelectorAll('img[data-dark-src]')].map(img => ({
      dark: (img.getAttribute('src') || '').endsWith(img.getAttribute('data-dark-src') || 'none'),
      shown: getComputedStyle(img).visibility,
    })));
    expect((await wordmarks()).length).toBeGreaterThan(0);
    for (const wordmark of await wordmarks()) expect(wordmark).toEqual({ dark: true, shown: 'visible' });

    // A control wired by name (utils/actions.js), not by an inline handler.
    await page.click('#syncStatusContainer .sync-status-info');
    await expect(page.locator('.toast').filter({ hasText: 'Server:' })).toBeVisible();

    // A game, start to finish.
    await setupTeamWithPlayers(page);
    await startGame(page, 'offense');
    await expectScore(page, 0, 0);
    // The game screen builds its own wordmark; that one too.
    expect((await wordmarks()).length).toBeGreaterThan(1);
    for (const wordmark of await wordmarks()) expect(wordmark).toEqual({ dark: true, shown: 'visible' });
    await selectAllPlayers(page);
    await startPoint(page);
    await weScoreSkip(page);
    await expectScore(page, 1, 0);
    await endGame(page);
    await expectFinalScore(page, 1, 0);

    // The export dialog may load Google's sign-in script for the Sheets choice.
    await page.route('https://accounts.google.com/gsi/client', route => route.fulfill({
      status: 200,
      contentType: 'text/javascript',
      body: `window.__googleScript = 'ran';
             window.google = { accounts: { oauth2: { initTokenClient: () => ({ requestAccessToken() {} }) } } };`,
    }));
    await page.click('#exportGameSummaryBtn');
    const dialog = page.locator('#exportDialogModal');
    await expect(dialog).toBeVisible();
    await dialog.locator('.export-format[data-format="sheets"]').click();
    await expect.poll(() => page.evaluate(() => (window as any).__googleScript)).toBe('ran');

    expect(refused).toEqual([]);
  });

  test('the sign-in check may load its script and its frame, and the token reaches the sign-in service', async ({ page, refused }) => {
    await configureSiteKey(page);
    await stubChallenge(page);
    const calls = await stubAuthService(page);
    await openAppSignInScreen(page);

    await typeInto(page, '#loginEmail', 'sam@example.org');
    await typeInto(page, '#loginPassword', 'correct horse');
    await page.click('#loginForm button[type="submit"]');

    await expect.poll(() => callsTo(calls, '/token').length).toBe(1);
    expect(tokenOf(callsTo(calls, '/token')[0])).toBe('token-under-policy');
    await expect.poll(() => page.evaluate(() => (window as any).__challengeFrame)).toBe('loaded');
    expect(refused).toEqual([]);
  });

  test('the landing, join, docs and privacy pages load with nothing refused', async ({ page, refused }) => {
    const fonts = await stubFonts(page);
    await stubAuthService(page);
    const styled = () => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--outside-fonts').trim());

    await openLandingPage(page);
    await expect(page.locator('.hero, header').first()).toBeVisible();
    expect(await styled()).toBe('loaded');

    await openJoinPage(page);
    expect(await styled()).toBe('loaded');

    await page.goto('/docs.html');
    // docs.js built the clips.
    await expect(page.locator('.docs-clip .device-frame video').first()).toBeAttached();
    expect(await styled()).toBe('loaded');

    await page.goto('/privacy.html');
    await expect(page.locator('h1').first()).toBeVisible();
    expect(await styled()).toBe('loaded');

    // The stylesheet's font file was asked for too (font-src).
    await expect.poll(() => fonts.some(url => url.startsWith('https://fonts.gstatic.com/'))).toBe(true);
    expect(refused).toEqual([]);
  });

  test('the page for an address with no file loads with nothing refused, and asks no other site for anything', async ({ page, refused }) => {
    // 404.html, which a host can name as its error document (ARCHITECTURE.md
    // § Content security policy, "One address"). Nothing is stubbed here: a
    // request to another site would be a real one, and the page makes none.
    const asked: string[] = [];
    page.on('request', request => asked.push(request.url()));

    await page.goto('/404.html');
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Open Breakside' })).toHaveAttribute('href', '/');
    // Styled by the site's own stylesheets: the card has its border.
    await expect(page.locator('.confirm-card')).toHaveCSS('border-top-style', 'solid');

    const here = new URL(page.url()).origin;
    expect(asked.length).toBeGreaterThan(2);
    expect(asked.filter(url => new URL(url).origin !== here)).toEqual([]);
    expect(refused).toEqual([]);
  });

  test('answered at an address several folders deep, that page still finds its styles, its picture and its way back', async ({ page, refused }) => {
    // What an origin does that names 404.html as its error document: the
    // page comes at whatever path was asked for, with status 404 and without
    // the site's response headers. The server of this file answers an
    // unknown path with the app's page, so for one path the answer is given
    // here.
    const DEEP = '/no/such/page/here';
    await page.route(url => url.pathname === DEEP, route => route.fulfill({
      status: 404,
      contentType: 'text/html; charset=utf-8',
      body: fs.readFileSync(path.join(REPO_ROOT, '404.html')),
    }));
    const asked: string[] = [];
    page.on('request', request => asked.push(request.url()));

    const answer = await page.goto(DEEP);
    expect(answer?.status()).toBe(404);
    expect(answer?.headers()['content-security-policy']).toBeUndefined();
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
    expect(new URL(page.url()).pathname).toBe(DEEP);

    // Every file is named from the top of the site, so each is found from here.
    await expect(page.locator('.confirm-card')).toHaveCSS('border-top-style', 'solid');
    await expect.poll(() => page.locator('.nav-logo-img').evaluate(
      (img: HTMLImageElement) => img.complete && img.naturalWidth > 0,
    )).toBe(true);
    const here = new URL(page.url()).origin;
    await expect(page.getByRole('link', { name: 'Open Breakside' })).toHaveJSProperty('href', `${here}/`);
    await expect(page.getByRole('link', { name: 'Breakside', exact: true })).toHaveJSProperty('href', `${here}/`);

    // Nothing was asked for under the path the page was shown at, and nothing of another site.
    const paths = asked.map(url => new URL(url).pathname);
    expect(paths.filter(pathname => pathname !== DEEP && pathname.startsWith('/no/'))).toEqual([]);
    expect(paths).toEqual(expect.arrayContaining(['/landing/landing.css', '/landing/confirm.css', '/images/logo.wordmark.png']));
    expect(asked.filter(url => new URL(url).origin !== here)).toEqual([]);
    expect(refused).toEqual([]);
  });

  test('short links still land where they should', async ({ page, site, refused }) => {
    await stubFonts(page);
    await stubAuthService(page);
    // The invite bounce carries only the code, so the join page it lands on
    // asks the API a localhost page has by default, on port 8000. That is
    // allowed for this test and answered here; nothing reaches that port.
    const LOCAL_DEFAULT_API = 'http://localhost:8000';
    site.allow({ 'connect-src': [LOCAL_DEFAULT_API] });
    await page.route(`${LOCAL_DEFAULT_API}/**`, route => (
      new URL(route.request().url()).pathname === '/api/invites/ABCD1234/info'
        ? route.fulfill({
          status: 200,
          contentType: 'application/json',
          headers: { 'access-control-allow-origin': '*' },
          body: JSON.stringify({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
        })
        : route.abort()));

    // /join/<code> is answered with the app's page, whose boot script bounces it.
    await page.goto('/join/ABCD1234');
    await page.waitForURL(url => url.pathname === '/landing/join.html');
    expect(new URL(page.url()).searchParams.get('code')).toBe('ABCD1234');
    await expect(page.locator('#invitePreview')).toBeVisible();

    // /view/<hash> boots the app from the root with the hash as ?share=.
    await page.goto(`/view/a8f3e2b1c9d4?api=${encodeURIComponent(BACKEND_URL)}`);
    await page.waitForURL(url => url.pathname === '/' && url.searchParams.get('share') === 'a8f3e2b1c9d4');
    await expect(page.locator('html')).toHaveAttribute('data-theme', /^(light|dark)$/);
    // The rest of the query came along: the app saw the ?api= override (it
    // saves it and takes it out of the address).
    await expect.poll(() => page.evaluate(() => localStorage.getItem('breakside_api_url'))).toBe(BACKEND_URL);

    expect(refused).toEqual([]);
  });

  test('a link from a sign-in mail is sent on to the confirm page, and finished there', async ({ page, refused }) => {
    await stubFonts(page);
    const TOKEN = '3f9a1c0b7e2d4a6895c1f0e3b2a7d4c6918e5f0a3b7c2d1e4f6a8b90';
    const calls = await stubAuthService(page, { mailLinks: { [TOKEN]: 'recovery' } });
    const onConfirmPage = (url: URL) => url.pathname === '/landing/confirm.html' && url.search === '' && url.hash === '';

    // The link comes back to the landing page, whose first script sends it on.
    await page.goto(`/landing/?reset=true#token_hash=${TOKEN}&type=recovery`);
    await page.waitForURL(onConfirmPage);
    await expect(page.locator('#readyTitle')).toHaveText('Reset your password');
    // The page came with the policy, and its stylesheets were applied.
    expect((await page.request.get('/landing/confirm.html')).headers()['content-security-policy']).toBeTruthy();
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--outside-fonts').trim())).toBe('loaded');
    await expect(page.locator('#readyState')).toHaveCSS('text-align', 'center');

    // The press reaches the sign-in service, and so does the new password.
    await page.click('#confirmBtn');
    await expect(page.locator('#passwordState')).toBeVisible();
    await typeInto(page, '#newPassword', 'eight-88');
    await typeInto(page, '#newPasswordConfirm', 'eight-88');
    await page.click('#passwordBtn');
    await expect(page.locator('#doneTitle')).toHaveText('Your new password is set');
    expect(callsTo(calls, '/verify')).toHaveLength(1);
    expect(calls.filter(call => call.method === 'PUT' && call.path === '/user')).toHaveLength(1);

    // The same link at the app's own address: the start-up script sends it
    // on before anything of the app runs. It was used above, and says so.
    await page.goto(`/?api=${encodeURIComponent(BACKEND_URL)}#token_hash=${TOKEN}&type=recovery`);
    await page.waitForURL(onConfirmPage);
    await page.click('#confirmBtn');
    await expect(page.locator('#spentState')).toBeVisible();
    expect(await inlineHandler(page)).toBe('did not run');

    await expect.poll(() => refused.some(v => v.directive === 'script-src-attr')).toBe(true);
    expect(refused.filter(v => !['script-src-attr', 'console'].includes(v.directive))).toEqual([]);
  });

  test('a page opened at a path the site has no file for is sent to the app\'s own address', async ({ page, refused }) => {
    // What the site answers there: the app's page, as an error, and without
    // the policy.
    const answer = await page.request.get('/no-such-page');
    expect(answer.status()).toBe(404);
    expect(answer.headers()['content-security-policy']).toBeUndefined();
    expect(await answer.text()).toContain('<script src="/boot.js"></script>');
    // The app's own address is a file, and comes with it.
    expect((await page.request.get('/')).headers()['content-security-policy']).toBeTruthy();

    await page.goto(`/no-such-page?${TEST_PARAMS}#here`);
    // The query and the fragment come along.
    await page.waitForURL(url => url.pathname === '/' && url.searchParams.get('testMode') === 'true' && url.hash === '#here');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 10_000 });

    // Where the app runs, the policy holds.
    expect(await inlineHandler(page)).toBe('did not run');
    await expect.poll(() => refused.some(v => v.directive === 'script-src-attr')).toBe(true);
    expect(refused.filter(v => !['script-src-attr', 'console'].includes(v.directive))).toEqual([]);
  });

  test('nothing of the app runs at such a path, with or without the start-up script', async ({ page, site, refused }) => {
    // The start-up script, which would send the page on at once, never
    // arrives; and the site keeps its answer for the app's own address
    // back, so the page stays where it was opened for as long as this test
    // looks at it.
    await page.route('**/boot.js', route => route.abort());
    const root = site.holdTheRoot();
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    const toTheBackend: string[] = [];
    page.on('request', (request) => { if (request.url().startsWith(BACKEND_URL)) toTheBackend.push(request.url()); });

    // The page reports on itself: a browser that is on its way elsewhere
    // does not answer questions put to the page it is leaving. It looks a
    // moment after the first module has thrown (or, if nothing throws,
    // after long enough for the whole app to have started), and tries an
    // inline handler while it is at it.
    let report: (state: unknown) => void = () => {};
    const there = new Promise<unknown>((resolve) => { report = resolve; });
    await page.exposeFunction('__fromTheOtherPath', (state: unknown) => report(state));
    await page.addInitScript(() => {
      if (location.pathname !== '/no-such-page') return;
      const w = window as any;
      let looked = false;
      const look = () => {
        if (looked) return;
        looked = true;
        const button = document.createElement('button');
        button.setAttribute('onclick', 'window.__inlineHandler = "ran";');
        document.body.appendChild(button);
        button.click();
        button.remove();
        w.__fromTheOtherPath({
          path: location.pathname,
          startUpScript: typeof w._isStaging,
          // Hooks the app's modules put on window as they are evaluated:
          // one from an early module, one from a late one, one from main.js.
          hintsHook: typeof w.hints,
          logHook: typeof w.updateGameLogEvents,
          updateHook: typeof w.checkForAppUpdate,
          splash: !!document.getElementById('splashScreen'),
          teamSections: document.querySelectorAll('.team-section').length,
          inlineHandler: w.__inlineHandler || 'did not run',
        });
      };
      window.addEventListener('error', () => setTimeout(look, 1_500));
      setTimeout(look, 8_000);
    });

    try {
      await page.goto(`/no-such-page?${TEST_PARAMS}`, { waitUntil: 'commit' });
      expect(await there).toEqual({
        path: '/no-such-page',
        startUpScript: 'undefined',
        hintsHook: 'undefined',
        logHook: 'undefined',
        updateHook: 'undefined',
        splash: true,
        teamSections: 0,
        // This is the page that came without the policy: an inline handler
        // runs here, which is why nothing of the app may.
        inlineHandler: 'ran',
      });
      // The first module of the app asked the browser to leave, and threw;
      // that is the only thing that went wrong on the page.
      expect(errors.length).toBe(1);
      expect(errors[0]).toMatch(/runs only at the root of its site/);
      expect(root.asked()).toBe(1);
      expect(toTheBackend).toEqual([]);
    } finally {
      root.letGo();
    }

    await page.waitForURL(url => url.pathname === '/');
    await expect(page.locator('#selectTeamScreen')).toBeVisible({ timeout: 10_000 });
    // Here the same hooks are there: the app runs, at its own address.
    expect(await page.evaluate(() => {
      const w = window as any;
      return [typeof w.hints, typeof w.updateGameLogEvents, typeof w.checkForAppUpdate];
    })).toEqual(['object', 'function', 'function']);
    expect(await inlineHandler(page)).toBe('did not run');
    expect(refused.filter(v => !['script-src-attr', 'console'].includes(v.directive))).toEqual([]);
  });

  test('with the service worker in control, another origin\'s stylesheet and script still load', async ({ page, site, refused }) => {
    const outside = await startOutsideHost();
    // The worker as a deploy publishes it: with a list of files to keep for
    // offline use. In the working tree the list is empty.
    const PRECACHE = ['/', '/index.html', '/boot.js', '/main.js', '/css/base.css', '/version.json'];
    site.precache(PRECACHE);
    await page.addInitScript(() => {
      (window as any).__controlledFromTheStart = !!(navigator.serviceWorker && navigator.serviceWorker.controller);
    });
    try {
      // The page may take a stylesheet and a script from the outside host.
      // It is NOT a host script may connect to, and neither is any real
      // outside host a page takes its fonts or a widget from.
      site.allow({ 'style-src': [outside.url], 'script-src': [outside.url] });
      await stubFonts(page);
      await page.goto('/privacy.html');

      // The app registers its worker everywhere but on localhost; here it is
      // registered by hand, from a page that does not unregister it.
      await page.evaluate(async () => {
        await navigator.serviceWorker.register('/service-worker.js');
        await navigator.serviceWorker.ready;
        if (!navigator.serviceWorker.controller) {
          await new Promise(resolve => navigator.serviceWorker.addEventListener('controllerchange', resolve, { once: true }));
        }
      });

      // The worker fetched its list while it installed, under the policy it
      // was itself served with (its own files are places it may connect to).
      await expect.poll(() => page.evaluate(async () => {
        const kept: string[] = [];
        for (const name of await caches.keys()) {
          for (const request of await (await caches.open(name)).keys()) kept.push(new URL(request.url).pathname);
        }
        return kept.sort();
      })).toEqual(expect.arrayContaining(PRECACHE));

      // A navigation answered through the worker, under the policy.
      await page.reload();
      await expect(page.locator('h1').first()).toBeVisible();
      expect(await page.evaluate(() => !!navigator.serviceWorker.controller)).toBe(true);

      const loaded = await page.evaluate(async (host) => {
        const load = (element: HTMLLinkElement | HTMLScriptElement) => new Promise<string>((resolve) => {
          element.onload = () => resolve('loaded');
          element.onerror = () => resolve('failed');
          document.head.appendChild(element);
        });
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = `${host}/outside.css`;
        const script = document.createElement('script');
        script.src = `${host}/outside.js`;
        const results = { stylesheet: await load(link), script: await load(script) };
        // This origin's own files still come through the worker.
        const own = await fetch('/version.json');
        return {
          ...results,
          styleApplied: getComputedStyle(document.documentElement).getPropertyValue('--outside-style').trim(),
          scriptRan: (window as any).__outsideScript || 'did not run',
          ownFile: own.status,
        };
      }, outside.url);

      expect(loaded).toEqual({
        stylesheet: 'loaded',
        script: 'loaded',
        styleApplied: 'loaded',
        scriptRan: 'ran',
        ownFile: 200,
      });
      expect(outside.requests).toEqual(expect.arrayContaining(['/outside.css', '/outside.js']));
      expect(refused).toEqual([]);

      // The app itself, loaded through the worker: its page, its start-up
      // script and every module come by way of the worker's fetch handler.
      // (On localhost the app then takes the worker out again, which is why
      // it was registered from another page; this load is still under it.)
      await goToApp(page);
      expect(await page.evaluate(() => (window as any).__controlledFromTheStart)).toBe(true);
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
      expect(refused).toEqual([]);
    } finally {
      await page.evaluate(async () => {
        for (const registration of await navigator.serviceWorker.getRegistrations()) await registration.unregister();
      }).catch(() => {});
      await outside.close();
    }
  });

  test('with the service worker in control, a page opened with a query is kept under its path alone', async ({ page, site, refused, unanswered }) => {
    site.precache(['/', '/index.html']);
    await stubFonts(page);
    try {
      // Registered by hand, from a page that starts nothing (see the test above).
      await page.goto('/privacy.html');
      await page.evaluate(async () => {
        await navigator.serviceWorker.register('/service-worker.js');
        await navigator.serviceWorker.ready;
        if (!navigator.serviceWorker.controller) {
          await new Promise(resolve => navigator.serviceWorker.addEventListener('controllerchange', resolve, { once: true }));
        }
      });

      // A page opened through the worker, with the kind of query a link to
      // this site can carry.
      await page.goto('/privacy.html?code=ABCD1234&share=a8f3e2b1c9d4');
      await expect(page.locator('h1').first()).toBeVisible();
      expect(await page.evaluate(() => !!navigator.serviceWorker.controller)).toBe(true);

      const kept = () => page.evaluate(async () => {
        const addresses: string[] = [];
        for (const name of await caches.keys()) {
          for (const request of await (await caches.open(name)).keys()) {
            const url = new URL(request.url);
            addresses.push(url.pathname + url.search);
          }
        }
        return addresses.sort();
      });
      await expect.poll(kept).toContain('/privacy.html');
      expect((await kept()).filter(address => address.includes('?'))).toEqual([]);

      // That one copy answers for the page with any other query, when the
      // network is away.
      site.network(false);
      await page.goto('/privacy.html?code=WXYZ5678', { waitUntil: 'commit' });
      await expect(page.locator('h1').first()).toBeVisible();
      expect(new URL(page.url()).search).toBe('?code=WXYZ5678');
      expect(refused).toEqual([]);
    } finally {
      site.network(true);
      await page.evaluate(async () => {
        for (const registration of await navigator.serviceWorker.getRegistrations()) await registration.unregister();
      }).catch(() => {});
    }
    // With the network gone no outside host answered either.
    unanswered.length = 0;
  });
});

// ─── The installed app with the network gone ────────────────────────────────

/** The files a deploy has the worker keep, from the deploy's own function. */
function deployPrecacheList(): string[] {
  const listed = execFileSync('python3', ['-c', `
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('stamp', sys.argv[1] + '/increment-version.py')
stamp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stamp)
print(json.dumps(stamp.build_precache_manifest(sys.argv[1])[0]))
`, REPO_ROOT], { encoding: 'utf8' });
  return JSON.parse(listed);
}

/**
 * Install the worker with `precache` as a deploy would stamp it, take the
 * network away, and open the app with nobody signed in. Hands back every
 * address the tab then went to, in order, as it happens.
 */
async function openTheAppOffLine(page: Page, site: Site, precache: string[]): Promise<string[]> {
  const origin = site.v6!;
  // Whatever may be listening on the default API port of this machine is no
  // part of this test.
  await page.route('http://localhost:8000/**', route => route.abort());
  site.precache(precache);
  // Register from a page that starts nothing, as main.js does on a live
  // host, and wait until the worker has filled its cache and taken control.
  await page.goto(`${origin}/privacy.html`);
  await page.evaluate(async () => {
    await navigator.serviceWorker.register('/service-worker.js');
    await navigator.serviceWorker.ready;
    if (!navigator.serviceWorker.controller) {
      await new Promise(resolve => navigator.serviceWorker.addEventListener('controllerchange', resolve, { once: true }));
    }
  });
  const kept = await page.evaluate(async () => {
    const paths: string[] = [];
    for (const name of await caches.keys()) {
      for (const request of await (await caches.open(name)).keys()) paths.push(new URL(request.url).pathname);
    }
    return paths;
  });
  // The whole list, and (as on a live site that the visitor has not opened
  // the landing page of since the deploy) no entry for the directory itself.
  expect(kept.sort()).toEqual(expect.arrayContaining(precache));
  expect(kept).not.toContain('/landing/');

  site.network(false);
  const wentTo: string[] = [];
  page.on('framenavigated', (frame) => {
    if (frame !== page.mainFrame()) return;
    const url = new URL(frame.url());
    wentTo.push(url.pathname + url.search + url.hash);
  });
  await page.goto(`${origin}/`, { waitUntil: 'commit' });
  return wentTo;
}

/** The tab has stopped going anywhere: no new address for a second and a half. */
async function expectAtRest(page: Page, wentTo: string[]) {
  const before = wentTo.length;
  await page.waitForTimeout(1_500);
  expect(wentTo.slice(before), 'addresses the tab went to while it should have been at rest').toEqual([]);
}

test.describe('the installed app, with the network gone and nobody signed in', () => {
  // The app sends a visitor who is not signed in to the landing page, and
  // the app's page, opened anywhere but at its own address, goes back there.
  // With no network the worker answers both requests, so what it answers
  // them with decides whether those two rules meet in a circle.
  test.beforeEach(({ site }) => {
    test.skip(!site.v6, 'this machine has no IPv6 loopback address, the one local origin where the app keeps its worker');
  });

  test('it shows the landing page the worker holds', async ({ page, site, refused, unanswered }) => {
    const precache = deployPrecacheList();
    expect(precache).toContain('/landing/index.html');
    try {
      const wentTo = await openTheAppOffLine(page, site, precache);

      await expect(page).toHaveURL(`${site.v6}/landing/`);
      await expect(page.locator('#loginBtn')).toBeVisible();
      await expect(page).toHaveTitle('Breakside - Ultimate Frisbee Stats Tracker');
      expect(await page.evaluate(() => !!navigator.serviceWorker.controller)).toBe(true);
      await expectAtRest(page, wentTo);
      // The app once, the hop, and the landing page taking the mark off.
      expect(wentTo).toEqual(['/', '/landing/#from-app', '/landing/']);
      expect(refused).toEqual([]);
    } finally {
      site.network(true);
    }
    // With the network gone no outside host answered either (the landing
    // page's fonts); that is the situation, not a failure.
    unanswered.length = 0;
  });

  test('and when the worker does not hold it, the app stays on its own sign-in screen', async ({ page, site, refused, unanswered }) => {
    // A cache without the landing page: an install that could not fetch it,
    // or a site that has none.
    const precache = deployPrecacheList().filter(url => url !== '/landing/index.html');
    try {
      const wentTo = await openTheAppOffLine(page, site, precache);

      await expect(page.locator('#authScreen')).toBeVisible();
      await expect(page.locator('#authError')).toHaveText(/home page couldn't be loaded/);
      await expect(page.locator('#splashScreen')).toHaveCount(0);
      await expect(page).toHaveURL(`${site.v6}/`);
      await expectAtRest(page, wentTo);
      // The app, the hop, the app's page answering in the landing page's
      // place and going back with the mark, and the mark taken off: once
      // round, and no further.
      expect(wentTo).toEqual(['/', '/landing/#from-app', '/#from-app', '/']);
      expect(refused).toEqual([]);

      // Loaded again by hand, it tries the landing page once more, and no
      // more than once.
      wentTo.length = 0;
      await page.reload({ waitUntil: 'commit' });
      await expect(page.locator('#authScreen')).toBeVisible();
      await expectAtRest(page, wentTo);
      expect(wentTo).toEqual(['/', '/landing/#from-app', '/#from-app', '/']);
    } finally {
      site.network(true);
    }
    unanswered.length = 0;
  });
});

test.describe('the staging site, under the same policy', () => {
  // The page below is served as if from the staging host. No worker may be
  // registered from it: a worker's own requests are not answered by this
  // test, and nothing here is to reach the real site.
  test.use({ serviceWorkers: 'block' });

  test('the page is marked as staging before it is drawn', async ({ page, site, refused, unanswered }) => {
    const STAGING = 'http://staging.breakside.pro';
    // Every outside host is stopped (the `unanswered` fixture), the staging
    // host included, except that its plain-http address is answered by the
    // local server.
    await page.route(`${STAGING}/**`, async (route) => {
      const asked = new URL(route.request().url());
      try {
        const response = await route.fetch({ url: `${site.url}${asked.pathname}${asked.search}` });
        await route.fulfill({ response });
      } catch {
        // The page had moved on, or the test had ended, before this answer
        // came: the app leaves for the landing page while files it asked for
        // are still on their way. Nobody is waiting for it.
      }
    });

    // The state of the page right after the parser added the splash: long
    // before any module runs. Nothing here waits on an observer of the
    // start-up script's own: the class is on <html> before there is a body.
    let report: (state: unknown) => void = () => {};
    const atSplash = new Promise<unknown>((resolve) => { report = resolve; });
    await page.exposeFunction('__atSplash', (state: unknown) => report(state));
    await page.addInitScript(() => {
      new MutationObserver((records, observer) => {
        if (!document.getElementById('splashScreen')) return;
        observer.disconnect();
        queueMicrotask(() => {
          const href = (selector: string) => document.head.querySelector(selector)?.getAttribute('href');
          (window as any).__atSplash({
            host: location.hostname,
            isStaging: (window as any)._isStaging,
            rootClass: document.documentElement.className,
            pillShown: getComputedStyle(document.querySelector('#splashScreen .splash-staging-pill')!).display !== 'none',
            title: document.title,
            homeScreenName: document.getElementById('appTitle')?.getAttribute('content'),
            manifest: href('link[rel="manifest"]'),
            firstIcon: href('link[rel="icon"]'),
            touchIcon: href('link[rel="apple-touch-icon"]'),
          });
        });
      }).observe(document, { childList: true, subtree: true });
    });

    await page.goto(`${STAGING}/`);
    expect(await atSplash).toEqual({
      host: 'staging.breakside.pro',
      isStaging: true,
      rootClass: 'staging',
      pillShown: true,
      title: 'Breakside STG',
      homeScreenName: 'Breakside STG',
      manifest: 'manifest-staging.json',
      firstIcon: 'images/staging/favicon.ico',
      touchIcon: 'images/staging/favicon-192x192.png',
    });
    // The app goes on to its sign-in screen: on this host it is not in test
    // mode, and nobody is signed in.
    await expect(page.locator('#splashScreen')).toHaveCount(0, { timeout: 15_000 });
    expect(refused).toEqual([]);
    // What the app asked of outside hosts on the way (the real API, the
    // sign-in service) was stopped, as meant; none of it is a test failure.
    expect(unanswered.filter(url => new URL(url).hostname === 'staging.breakside.pro')).toEqual([]);
    unanswered.length = 0;
    // Answers still on their way are let go of here, not when the page closes.
    await page.unrouteAll({ behavior: 'ignoreErrors' });
  });
});
