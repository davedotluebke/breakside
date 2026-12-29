/*
 * The hop from the app to the landing page, and how the app can tell that a
 * hop did not arrive.
 *
 * The app has no page of its own for a visitor who is not signed in: it
 * sends them to the landing page. When that page cannot be had (no network
 * and no copy held, or a site without one), what answers the request is the
 * app's own page: the service worker and the static origin both fall back to
 * it. That page runs at one address only, so it goes back to / (utils/
 * appAddress.js), where the app finds nobody signed in. Left at that, it
 * would leave again, and again, for as long as the landing page stays out of
 * reach.
 *
 * So the hop carries a mark, as the fragment of the address. A fragment is
 * never sent to a server and no cache keys on it, and the way back to / keeps
 * it. The app, finding the mark on its own address, knows that it has just
 * come back from a hop that did not arrive, and stays where it is: main.js
 * shows the app's own sign-in screen. The landing page takes the mark off
 * its address when it does load (landing/landing.js).
 *
 * Nothing is stored and no clock is read: the mark lives only in the address
 * of the one page that came back, and main.js takes it off there, so the
 * next load of the app is free to try the landing page once more.
 *
 * Every hop goes through leaveForLanding(); tests/unit/landingHop.test.mjs
 * keeps it that way, and holds the landing page's copy of the mark to this
 * one.
 */

export const LANDING_PAGE = '/landing/';
export const HOP_MARK = '#from-app';

/** The address the app leaves for: the landing page, marked. */
export function landingHopAddress() {
    return LANDING_PAGE + HOP_MARK;
}

/** Leave for the landing page. */
export function leaveForLanding(location) {
    location.href = landingHopAddress();
}

/** Is this page what came back from a hop that did not reach the landing page? */
export function cameBackFromLanding(location) {
    return location.hash === HOP_MARK;
}

/** This page's address without the mark. */
export function addressWithoutHopMark(location) {
    return location.pathname + (location.search || '');
}
