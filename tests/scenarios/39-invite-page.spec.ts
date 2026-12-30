/**
 * The invite page
 *
 * A team's invite link opens /landing/join.html?code=<code>. The page shows
 * what the invite is for, and joins the team only when its visitor asks:
 *
 *   - by pressing Join Team;
 *   - by signing in or creating an account on the page, whose buttons say
 *     that this is what they do;
 *   - by choosing Google there: the page keeps the code while the visitor is
 *     away at Google, and finishes the join when they are back for it.
 *
 * Nothing else joins. A visitor who is signed in already and only opens the
 * link is shown the invite and the button. The sign-in library announces the
 * session it holds again whenever a page comes back into view, and that is
 * not a sign-in. A code kept from some earlier visit joins nothing either.
 *
 * tests/unit/inviteCode.test.mjs has what counts as a code. The sign-in
 * service and the API are stand-ins; nothing here leaves the machine.
 */
import { test, expect, Page } from '@playwright/test';
import { BACKEND_URL } from '../helpers/constants';
import { AuthServiceOptions, keepToThisMachine, stubAuthService } from '../helpers/authService';
import { signedInAlready, signInInThisTab, typeInto } from '../helpers/authPages';

const API = `api=${encodeURIComponent(BACKEND_URL)}`;
const CORS = { 'access-control-allow-origin': '*' };

/** The page's own start-up has run: it has asked about the invite and looked for a session. */
const settled = (page: Page) => page.waitForEvent('console', m => m.text().includes('INITIAL_SESSION'));

/**
 * The API's two answers for the invites this spec opens, and a record of
 * every request to join.
 */
async function setUp(page: Page, options: AuthServiceOptions = {}) {
  await keepToThisMachine(page);
  await page.route('http://localhost:8000/**', route => route.abort());
  const calls = await stubAuthService(page, options);

  const joined: string[] = [];
  await page.route('**/api/invites/*/info', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    headers: CORS,
    body: JSON.stringify({ teamName: 'Sample Team', role: 'viewer', invitedBy: 'A coach', expiresAt: null }),
  }));
  await page.route('**/api/invites/*/redeem', (route) => {
    joined.push(new URL(route.request().url()).pathname);
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: CORS,
      body: JSON.stringify({ team: { name: 'Sample Team' }, membership: { role: 'viewer' } }),
    });
  });
  return { calls, joined };
}

/** The sign-in library's own listener: the page has come back into view. */
const backIntoView = (page: Page) => page.evaluate(() => { window.dispatchEvent(new Event('visibilitychange')); });

/** Long enough for anything the page meant to start by itself to have started. */
const aMoment = (page: Page) => page.waitForTimeout(1200);

test.describe('A visitor who is signed in already', () => {
  test('is shown the invite, and joins when they press Join Team and not before', async ({ page }) => {
    const { joined } = await setUp(page);
    await signedInAlready(page);

    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await expect(page.locator('#invitePreview')).toBeVisible();
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();

    // Left alone, and looked away from and back at, twice.
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);
    expect(joined).toEqual([]);
    await expect(page.locator('#successState')).toBeHidden();
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();

    await page.click('#joinTeamBtn');
    await expect(page.locator('#successState')).toBeVisible();
    expect(joined).toEqual(['/api/invites/ABCD1234/redeem']);
  });

  test('does not join because of a code kept from some earlier visit', async ({ page }) => {
    const { joined } = await setUp(page);
    await signedInAlready(page);
    // As a visit that left for Google and never came back would have left it.
    await page.addInitScript(() => {
      try { localStorage.setItem('pendingInviteCode', 'WXYZ9876'); } catch { /* about:blank */ }
    });

    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);

    expect(joined).toEqual([]);
    await expect(page.locator('#successState')).toBeHidden();
  });

  test('is not sent to an invite the address does not name', async ({ page }) => {
    // The address names no invite, and one is kept from an earlier visit:
    // the page has nothing to show, and what was kept is gone.
    const { joined } = await setUp(page);
    await signedInAlready(page);
    await page.goto(`/landing/join.html?${API}`);
    await page.evaluate(() => localStorage.setItem('pendingInviteCode', 'WXYZ9876'));

    await page.goto(`/landing/join.html?${API}`);
    await expect(page.locator('#errorState')).toBeVisible();
    await expect(page.locator('#errorTitle')).toHaveText('No Invite Code');
    await aMoment(page);
    expect(joined).toEqual([]);
    expect(await page.evaluate(() => localStorage.getItem('pendingInviteCode'))).toBeNull();
  });
});

test.describe('A visitor who signs in on the page', () => {
  test('with a password: joins the team', async ({ page }) => {
    const { joined } = await setUp(page, { accept: ['correct horse battery'] });
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await expect(page.locator('#signinForm')).toBeVisible();

    await typeInto(page, '#signinEmail', 'sam@example.org');
    await typeInto(page, '#signinPassword', 'correct horse battery');
    await page.click('#signinForm button[type="submit"]');

    await expect(page.locator('#successState')).toBeVisible();
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);
    expect(joined).toEqual(['/api/invites/ABCD1234/redeem']);
  });

  test('with Google: joins the team when they are back, once', async ({ page }) => {
    const { joined } = await setUp(page, { google: 'sam@example.org' });
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await expect(page.locator('#googleSignInBtn')).toBeVisible();

    await page.click('#googleSignInBtn');

    await expect(page.locator('#successState')).toBeVisible();
    // The page's own address again, with nothing of the sign-in on it.
    const here = new URL(page.url());
    expect(here.pathname).toBe('/landing/join.html');
    expect(here.searchParams.get('code')).toBe('ABCD1234');
    expect([...here.searchParams.keys()]).toEqual(['code', 'api']);
    expect(here.hash).toBe('');
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);
    expect(joined).toEqual(['/api/invites/ABCD1234/redeem']);
    // What the page kept while the visitor was away is used up.
    expect(await page.evaluate(() => localStorage.getItem('pendingInviteCode'))).toBeNull();
  });

  test('with Google, on a connection that drops on the way back: the address keeps the invite and nothing else', async ({ page }) => {
    // Whoever copies the address of a page that did not work must not pass
    // their session on with it.
    const { joined } = await setUp(page, { google: 'sam@example.org' });
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await page.route('**/api/invites/*/info', route => route.abort());
    await page.route(/\/auth\/v1\/user$/, route => route.abort());
    await page.click('#googleSignInBtn');

    await expect(page.locator('#errorTitle')).toHaveText('Error Loading Invite');
    const here = new URL(page.url());
    expect(here.pathname).toBe('/landing/join.html');
    expect(here.searchParams.get('code')).toBe('ABCD1234');
    expect([...here.searchParams.keys()]).toEqual(['code', 'api']);
    expect(here.hash).toBe('');
    expect(joined).toEqual([]);
  });

  test('with Google, and comes back without an account: a sign-in elsewhere afterwards joins nothing', async ({ page, context }) => {
    const { joined } = await setUp(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await expect(page.locator('#googleSignInBtn')).toBeVisible();
    // The note the page leaves itself as its visitor goes; at Google they
    // press Cancel, and the sign-in service sends them back with that.
    await page.evaluate(() => (window as any).BREAKSIDE_INVITE_CODE.keepForReturn(localStorage, 'ABCD1234', Date.now()));
    const failed = 'error=access_denied&error_description=The+user+denied+the+request';
    const back = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}&${failed}#${failed}`);
    await back;
    await expect(page.locator('#authSection')).toBeVisible();

    const front = await context.newPage();
    await setUp(front, { accept: ['correct horse battery'] });
    await signInInThisTab(front, 'sam@example.org', 'correct horse battery');

    // The invite page shows who is signed in now, and waits to be asked.
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();
    await aMoment(page);
    expect(joined).toEqual([]);
  });

  test('with Google, and comes back some other way: is shown the invite, and joins nothing', async ({ page }) => {
    // They left for Google, went back, signed in without it, and opened the
    // invite again: the page has its note that Google was chosen for this
    // invite, and somebody is signed in, but there is no answer from Google.
    const { joined } = await setUp(page, { accept: ['correct horse battery'] });
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    const note = () => page.evaluate(() => localStorage.getItem('pendingInviteCode'));
    await page.route('**/auth/v1/authorize?**', route => route.abort('aborted'));
    const left = page.waitForRequest('**/auth/v1/authorize?**');
    await page.click('#googleSignInBtn');
    await left;
    await signInInThisTab(page, 'sam@example.org', 'correct horse battery');
    expect(await note()).not.toBeNull();

    const again = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await again;
    await expect(page.locator('#userEmailDisplay')).toHaveText('sam@example.org');
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();
    await aMoment(page);
    expect(joined).toEqual([]);
    expect(await note()).toBeNull();
  });

  test('with Google, for one invite: does not join another opened afterwards', async ({ page }) => {
    const { joined } = await setUp(page, { google: 'sam@example.org' });
    const ready = settled(page);
    await page.goto(`/landing/join.html?code=ABCD1234&${API}`);
    await ready;
    await page.click('#googleSignInBtn');
    await expect(page.locator('#successState')).toBeVisible();
    expect(joined).toEqual(['/api/invites/ABCD1234/redeem']);

    const again = settled(page);
    await page.goto(`/landing/join.html?code=WXYZ9876&${API}`);
    await again;
    await expect(page.locator('#joinTeamBtn')).toBeEnabled();
    await aMoment(page);
    await backIntoView(page);
    await aMoment(page);
    expect(joined).toEqual(['/api/invites/ABCD1234/redeem']);
  });
});
