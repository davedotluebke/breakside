/**
 * The site under its content security policy, enforced
 *
 * scripts/cloudfront-csp-function.js is the policy the live sites are served
 * with. A local server sends none, so nothing in the rest of this suite would
 * notice a page the policy breaks. This spec serves the working tree from a
 * server of its own that sends that policy on every response, ENFORCED, and
 * then uses the site as a person would:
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
 *   - with the service worker in control, another origin's stylesheet and
 *     script still load (the worker leaves them to the browser);
 *   - on the staging host, the page is marked as staging before it is drawn.
 *
 * The only changes made to the policy are the ones a local run needs and a
 * live site does not: the test backend is added as a place to connect to,
 * and for the service worker test a second local server stands in for an
 * outside host. Google, Cloudflare and the sign-in service are stand-ins;
 * nothing here leaves the machine.
 *
 * What the policy must contain is tests/unit/contentSecurityPolicy.test.mjs.
 * Background: ARCHITECTURE.md § Content security policy.
 */
import { test as base, expect, Page } from '@playwright/test';
import fs from 'fs';
import http from 'http';
import { AddressInfo } from 'net';
import path from 'path';
import { BACKEND_URL, REPO_ROOT } from '../helpers/constants';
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
  /** Sources to allow on top of the policy, until the next call. */
  allow(extra: Extra): void;
  close(): Promise<void>;
}

function listen(server: http.Server, host?: string): Promise<number> {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, host, () => resolve((server.address() as AddressInfo).port));
  });
}

const closeServer = (server: http.Server) => new Promise<void>((resolve) => {
  server.closeAllConnections?.();
  server.close(() => resolve());
});

/**
 * The working tree, served like scripts/serve-static.py serves it (short
 * links answered with index.html, nothing cached), plus the policy header on
 * every response, as the edge function adds it.
 */
async function startSite(): Promise<Site> {
  let extra: Extra = {};
  const server = http.createServer((request, response) => {
    let pathname = '/';
    try { pathname = decodeURIComponent(new URL(request.url || '/', 'http://site').pathname); } catch { /* served as / */ }
    if (/^\/(join|view)\/[A-Za-z0-9]+\/?$/.test(pathname)) pathname = '/index.html';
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
      response.writeHead(404, { ...headers, 'Content-Type': 'text/plain' }).end('not found');
      return;
    }
    const body = fs.readFileSync(file);
    response.writeHead(200, {
      ...headers,
      'Content-Type': TYPES[path.extname(file).toLowerCase()] || 'application/octet-stream',
      'Content-Length': String(body.length),
    }).end(body);
  });
  const port = await listen(server);
  return {
    url: `http://localhost:${port}`,
    allow(more: Extra) { extra = more; },
    close: () => closeServer(server),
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

const test = base.extend<{ refused: Violation[] }, { site: Site }>({
  site: [async ({}, use) => {
    const site = await startSite();
    await use(site);
    await site.close();
  }, { scope: 'worker' }],
  // Every page.goto('/...') in this file, and in the shared helpers it
  // calls, goes to the server that sends the policy.
  baseURL: async ({ site }, use) => { await use(site.url); },
  refused: async ({ page, site }, use) => {
    site.allow({});
    await use(await watchPolicy(page));
  },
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
    await expect(page.locator('body')).not.toHaveClass(/staging/);
    // The icons, the manifest and the wordmark it named were fetched.
    const fetched = await page.evaluate(() => performance.getEntriesByType('resource').map(entry => new URL(entry.name).pathname));
    expect(fetched).toContain('/images/logo.wordmark.dark.png');

    // A control wired by name (utils/actions.js), not by an inline handler.
    await page.click('#syncStatusContainer .sync-status-info');
    await expect(page.locator('.toast').filter({ hasText: 'Server:' })).toBeVisible();

    // A game, start to finish.
    await setupTeamWithPlayers(page);
    await startGame(page, 'offense');
    await expectScore(page, 0, 0);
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

    // /join/<code> is answered with index.html, whose boot script bounces it.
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

  test('with the service worker in control, another origin\'s stylesheet and script still load', async ({ page, site, refused }) => {
    const outside = await startOutsideHost();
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
    } finally {
      await page.evaluate(async () => {
        for (const registration of await navigator.serviceWorker.getRegistrations()) await registration.unregister();
      }).catch(() => {});
      await outside.close();
    }
  });
});

test.describe('the staging site, under the same policy', () => {
  // The page below is served as if from the staging host. No worker may be
  // registered from it: a worker's own requests are not answered by this
  // test, and nothing here is to reach the real site.
  test.use({ serviceWorkers: 'block' });

  test('the page is marked as staging before it is drawn', async ({ page, site, refused }) => {
    const STAGING = 'http://staging.breakside.pro';
    // Every outside host is refused, the staging host included...
    await page.route(url => !['localhost', '127.0.0.1'].includes(url.hostname), route => route.abort());
    // ...except that its plain-http address is answered by the local server.
    await page.route(`${STAGING}/**`, async (route) => {
      const asked = new URL(route.request().url());
      const response = await route.fetch({ url: `${site.url}${asked.pathname}${asked.search}` });
      await route.fulfill({ response });
    });

    // The state of the page right after the parser added the splash and
    // every observer had its say: before the splash is first painted, and
    // long before any module runs.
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
            bodyClass: document.body.className,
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
      bodyClass: 'staging',
      title: 'Breakside STG',
      homeScreenName: 'Breakside STG',
      manifest: 'manifest-staging.json',
      firstIcon: 'images/staging/favicon.ico',
      touchIcon: 'images/staging/favicon-192x192.png',
    });
    expect(refused).toEqual([]);
  });
});
