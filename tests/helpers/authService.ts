/**
 * A stand-in for the sign-in service (Supabase Auth), for specs that drive
 * the sign-in, sign-up and password forms.
 *
 * `stubAuthService(page)` answers every request the page makes to
 * `…/auth/v1/…` and records it; nothing reaches the real service, whatever
 * project the page is configured for. `keepToThisMachine(page)` goes further
 * and refuses every request to a host other than localhost (the landing pages
 * load web fonts, for one). Call it first: Playwright tries the route
 * registered last before the ones registered earlier.
 *
 * The answers are the smallest thing each caller accepts:
 *
 *   POST /signup                     a user and no session ("check your email")
 *   POST /token?grant_type=password  400 invalid_credentials, so the page
 *                                    stays where it is; a password listed in
 *                                    `accept` gets a session instead
 *   POST /recover                    {}
 *   POST /logout                     204
 *   GET, PUT /user                   the sample user
 *   anything else                    404, so a call nobody expected shows up
 *
 * With `requireToken`, the first three behave like a project that has its
 * challenge switch on: a request without a `captcha_token` is refused with
 * 400 captcha_failed before anything else is looked at.
 */
import { Page, Route } from '@playwright/test';

export interface AuthCall {
  method: string;
  /** The path after `/auth/v1`, e.g. `/signup`. */
  path: string;
  /** The query string, without the `?`. */
  query: string;
  /** The JSON body, or null when there was none. */
  body: any;
}

export interface AuthServiceOptions {
  /** Passwords the password grant accepts. Every other one is refused. */
  accept?: string[];
  /** Refuse sign-in, sign-up and reset requests that carry no challenge token. */
  requireToken?: boolean;
}

/** The challenge token a recorded call carried, or undefined. */
export function tokenOf(call: AuthCall): string | undefined {
  return call.body?.gotrue_meta_security?.captcha_token;
}

const CORS = { 'access-control-allow-origin': '*' };

function json(route: Route, status: number, body: unknown) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    headers: CORS,
    body: JSON.stringify(body),
  });
}

export function sampleUser(email: string) {
  return {
    id: '00000000-0000-4000-8000-000000000001',
    aud: 'authenticated',
    role: 'authenticated',
    email,
    app_metadata: { provider: 'email', providers: ['email'] },
    user_metadata: {},
    identities: [{ provider: 'email' }],
    created_at: '2026-01-01T00:00:00Z',
  };
}

/** Refuse every request that would leave this machine. */
export async function keepToThisMachine(page: Page) {
  await page.route(
    url => !['localhost', '127.0.0.1'].includes(url.hostname),
    route => route.abort(),
  );
}

/** Answer and record the page's calls to the sign-in service. */
export async function stubAuthService(page: Page, options: AuthServiceOptions = {}): Promise<AuthCall[]> {
  const accept = options.accept || [];
  const calls: AuthCall[] = [];

  await page.route(/\/auth\/v1\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    let body: any = null;
    try { body = request.postDataJSON(); } catch { /* no body, or not JSON */ }
    const call: AuthCall = {
      method: request.method(),
      path: url.pathname.replace(/^.*\/auth\/v1/, ''),
      query: url.search.replace(/^\?/, ''),
      body,
    };
    calls.push(call);

    const challenged = call.method === 'POST'
      && (call.path === '/signup' || call.path === '/recover'
        || (call.path === '/token' && call.query.includes('grant_type=password')));
    if (options.requireToken && challenged && !tokenOf(call)) {
      return json(route, 400, {
        code: 400,
        error_code: 'captcha_failed',
        msg: 'captcha protection: request disallowed (no captcha response (captcha_token) found in request)',
      });
    }

    if (call.method === 'POST' && call.path === '/signup') {
      return json(route, 200, {
        ...sampleUser(body?.email || 'someone@example.org'),
        confirmation_sent_at: '2026-01-01T00:00:00Z',
      });
    }
    if (call.method === 'POST' && call.path === '/token' && call.query.includes('grant_type=password')) {
      if (accept.includes(body?.password)) {
        return json(route, 200, {
          access_token: 'stub-access-token',
          token_type: 'bearer',
          expires_in: 3600,
          expires_at: Math.floor(Date.now() / 1000) + 3600,
          refresh_token: 'stub-refresh-token',
          user: sampleUser(body?.email || 'someone@example.org'),
        });
      }
      return json(route, 400, {
        code: 400,
        error_code: 'invalid_credentials',
        msg: 'Invalid login credentials',
      });
    }
    if (call.method === 'POST' && call.path === '/recover') return json(route, 200, {});
    if (call.method === 'POST' && call.path === '/logout') {
      return route.fulfill({ status: 204, headers: CORS });
    }
    if ((call.method === 'GET' || call.method === 'PUT') && call.path === '/user') {
      return json(route, 200, sampleUser('sam@example.org'));
    }
    return json(route, 404, { code: 404, msg: `No stub for ${call.method} ${call.path}` });
  });

  return calls;
}

/** The recorded calls to one endpoint, e.g. `callsTo(calls, '/signup')`. */
export function callsTo(calls: AuthCall[], path: string): AuthCall[] {
  return calls.filter(c => c.path === path);
}
