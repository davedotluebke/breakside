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
 *   POST /token?grant_type=refresh_token
 *                                    a new session for the account whose
 *                                    refresh token it is; 400
 *                                    refresh_token_not_found for any other
 *   POST /recover                    {}
 *   POST /resend                     {}
 *   POST /verify                     a session for a token hash listed in
 *                                    `mailLinks`, sent as the kind it was
 *                                    made for, the first time; 403
 *                                    otp_expired for any other, and for the
 *                                    same one again
 *   POST /logout                     204
 *   GET, PUT /user                   the user the session is for; with
 *                                    `knownTokens`, 403 bad_jwt for a session
 *                                    that is not one of them
 *   GET /authorize                   with `google`: straight back to the page
 *                                    the request names, with a session in
 *                                    the fragment, as the real service sends
 *                                    a visitor back once Google has let them
 *                                    in; with `googleSaysNo`, back with the
 *                                    reason instead, in the query and in the
 *                                    fragment; with neither, 404
 *   anything else                    404, so a call nobody expected shows up
 *
 * Every address is one account, with one id and one session, except
 * SECOND_ACCOUNT, which is another: for specs where two people use one
 * device.
 *
 * With `requireToken`, sign-up, password sign-in, reset and resend behave
 * like a project that has its challenge switch on: a request without a
 * `captcha_token` is refused with 400 captcha_failed before anything else is
 * looked at. /verify is not among them, as on the real service: the token of
 * a mail link is what it checks.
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
  /** Refuse sign-in, sign-up, reset and resend requests that carry no challenge token. */
  requireToken?: boolean;
  /**
   * The links from sign-in mails the service will finish: token hash → the
   * kind it was made for ('signup', 'recovery', …). Each works once.
   */
  mailLinks?: Record<string, string>;
  /**
   * The sessions the service made, by their access tokens. With this, a
   * request about any other session is refused, as the real service refuses
   * one it did not make. Without it every session is taken for a good one.
   */
  knownTokens?: string[];
  /**
   * The address of the account a Google sign-in comes back as. The page
   * leaves for the sign-in service (GET /authorize), which would hand the
   * visitor to Google; the stand-in sends them straight back.
   */
  google?: string;
  /** The visitor did not go through with it at Google: they come back with an error. */
  googleSaysNo?: boolean;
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

/** The one address that is an account of its own; every other is the sample user. */
export const SECOND_ACCOUNT = 'tara@example.org';

const isSecond = (email: string) => email === SECOND_ACCOUNT;

export function sampleUser(email: string) {
  return {
    id: isSecond(email) ? '00000000-0000-4000-8000-000000000002' : '00000000-0000-4000-8000-000000000001',
    aud: 'authenticated',
    role: 'authenticated',
    email,
    app_metadata: { provider: 'email', providers: ['email'] },
    user_metadata: {},
    identities: [{ provider: 'email' }],
    created_at: '2026-01-01T00:00:00Z',
  };
}

/** The session the stand-in service gives the account with this address. */
export function sessionFor(email: string) {
  return {
    access_token: isSecond(email) ? 'stub-access-token-2' : 'stub-access-token',
    token_type: 'bearer',
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    refresh_token: isSecond(email) ? 'stub-refresh-token-2' : 'stub-refresh-token',
    user: sampleUser(email),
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
  const mailLinks = options.mailLinks || {};
  const usedLinks = new Set<string>();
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
      && (call.path === '/signup' || call.path === '/recover' || call.path === '/resend'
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
        return json(route, 200, sessionFor(body?.email || 'someone@example.org'));
      }
      return json(route, 400, {
        code: 400,
        error_code: 'invalid_credentials',
        msg: 'Invalid login credentials',
      });
    }
    if (call.method === 'POST' && call.path === '/token' && call.query.includes('grant_type=refresh_token')) {
      const whose = ['sam@example.org', SECOND_ACCOUNT].find(email => sessionFor(email).refresh_token === body?.refresh_token);
      if (whose) return json(route, 200, sessionFor(whose));
      return json(route, 400, {
        code: 400,
        error_code: 'refresh_token_not_found',
        msg: 'Invalid Refresh Token: Refresh Token Not Found',
      });
    }
    if (call.method === 'POST' && call.path === '/recover') return json(route, 200, {});
    // The real service answers a resend the same way whether or not the
    // address has an account that is waiting for the mail.
    if (call.method === 'POST' && call.path === '/resend') return json(route, 200, {});
    if (call.method === 'POST' && call.path === '/verify') {
      const refuse = (msg: string) => json(route, 400, { code: 400, error_code: 'validation_failed', msg });
      if (!body?.type) return refuse('Verify requires a verification type');
      if (!body.token_hash || body.token) return refuse('Verify requires either a token or a token hash');
      // With a token hash the real service takes its kind and nothing else.
      if (body.email || body.phone || body.redirect_to) return refuse('Only the token_hash and type should be provided');
      if (mailLinks[body.token_hash] !== body.type || usedLinks.has(body.token_hash)) {
        return json(route, 403, {
          code: 403,
          error_code: 'otp_expired',
          msg: 'Email link is invalid or has expired',
        });
      }
      usedLinks.add(body.token_hash);
      return json(route, 200, sessionFor('sam@example.org'));
    }
    if (call.method === 'POST' && call.path === '/logout') {
      return route.fulfill({ status: 204, headers: CORS });
    }
    if ((call.method === 'GET' || call.method === 'PUT') && call.path === '/user') {
      const bearer = (request.headers()['authorization'] || '').replace(/^Bearer\s+/i, '');
      if (options.knownTokens && !options.knownTokens.includes(bearer)) {
        return json(route, 403, {
          code: 403,
          error_code: 'bad_jwt',
          msg: 'invalid JWT: unable to parse or verify signature',
        });
      }
      return json(route, 200, sampleUser(
        bearer === sessionFor(SECOND_ACCOUNT).access_token ? SECOND_ACCOUNT : 'sam@example.org'));
    }
    if (call.method === 'GET' && call.path === '/authorize' && options.googleSaysNo) {
      const reason = new URLSearchParams({
        error: 'access_denied',
        error_code: 'access_denied',
        error_description: 'words written into the address',
      });
      const back = new URL(url.searchParams.get('redirect_to')!);
      reason.forEach((value, name) => back.searchParams.set(name, value));
      return route.fulfill({ status: 302, headers: { location: `${back}#${reason}&sb=` } });
    }
    if (call.method === 'GET' && call.path === '/authorize' && options.google) {
      const session = sessionFor(options.google);
      const fragment = new URLSearchParams({
        access_token: session.access_token,
        expires_at: String(session.expires_at),
        expires_in: String(session.expires_in),
        provider_token: 'stub-google-token',
        refresh_token: session.refresh_token,
        sb: '',
        token_type: session.token_type,
      });
      return route.fulfill({
        status: 302,
        headers: { location: `${url.searchParams.get('redirect_to')}#${fragment}` },
      });
    }
    return json(route, 404, { code: 404, msg: `No stub for ${call.method} ${call.path}` });
  });

  return calls;
}

/** The recorded calls to one endpoint, e.g. `callsTo(calls, '/signup')`. */
export function callsTo(calls: AuthCall[], path: string): AuthCall[] {
  return calls.filter(c => c.path === path);
}
