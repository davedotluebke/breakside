# Running the test suites

Status: current as of 2026-09-05; the two sections on sign-in specs and on specs that serve the site their own way were added 2026-12-27, the backend section was brought up to date 2026-12-29, and the section on two tests with one game was added 2026-12-30.

## Backend

`pytest breakside_server/` from the repo root. The suite leaves the checkout's `data/` alone. Each test file names a temporary directory for the storage it is about (its own fixture on `tmp_path_factory`, or `isolated_data` in `conftest.py`), and `pytest_configure` in `conftest.py` gives the run a data directory of its own for whatever a test reaches beside that. The one file that reads `data/` on purpose, and only reads it, is `test_existing_data.py`; it is skipped where there is no real data set.

The fixtures date from July 2026. Running the suite from a checkout older than that writes fixture teams and players into the real `data/` directory; that happened four times in one morning before the fix. Rebase old worktrees onto main before running backend tests.

## Frontend unit tests

```bash
node --test 'tests/unit/*.test.mjs'
```

Quote the glob. On Node 25 the bare directory form (`node --test tests/unit/`) fails with "Cannot find module". `tests/package.json`'s `npm test` is the Playwright suite, not these.

### `node --check` is a silent no-op on this repo's modules

Verified 2026-08-24 on Node 25.8. `node --check file.js` parses a bare `.js` file as CommonJS. If the file contains `import` or `export`, which every frontend module here does, it exits 0 regardless of syntax errors:

```
printf 'const = 1;\n'                          > a.js   # node --check a.js -> exit 1 (caught)
printf 'import{a}from"./x.js";\nconst = 1;\n'  > b.js   # node --check b.js -> exit 0 (MISSED)
```

Use one of:

```bash
node --input-type=module --check < path/to/file.js
cp file.js /tmp/x.mjs && node --check /tmp/x.mjs
```

The extension drives the parse goal, and there is no root `package.json` with `"type": "module"`.

## Playwright e2e

Ports are derived per worktree in `tests/helpers/constants.ts`: `slot = fnv1a(repoRoot) % 800`, frontend `3100 + slot`, backend `8200 + slot`. Concurrent worktrees never collide or silently reuse each other's servers. Overrides: `BREAKSIDE_E2E_FRONTEND_PORT`, `BREAKSIDE_E2E_BACKEND_PORT`. The ranges avoid dev-server 3000, human worktree ports 3001 and up, backend 8000, and `dev-backend.sh`'s 8000 to 8099 auto-pick.

From a worktree:

```bash
cd <worktree>/tests && npm ci && npx playwright install chromium   # each worktree needs its own node_modules
CI=1 npx playwright test                                            # CI=1 forces fresh servers from THIS worktree
```

### Optional sweeps (not run by default)

`tests/sweep/` holds long scripted walks that the normal suite skips: `playwright.config.ts` runs `scenarios/` only, and the sweeps have their own `sweep/sweep.config.ts`. Run one by name from `tests/`:

```bash
npx playwright test --config sweep/sweep.config.ts sticky-sweep     # pinned table cells: bleed-through and jumps
npx playwright test --config sweep/sweep.config.ts viewport-sweep   # layout on small phones
BREAKSIDE_THEME=dark npx playwright test --config sweep/sweep.config.ts theme-sweep dialogs-sweep   # contrast, once per theme
```

With no name, the config runs every sweep in the directory, so name the ones you want. Output goes to `tests/sweep/shots/` (gitignored). `sticky-sweep` is the only one that asserts. It fails on any change in a pinned region at a whole-number DPR, or on a table it was meant to test that didn't scroll. Run it after touching table, border or sticky CSS; background in ARCHITECTURE.md § CSS Styling Gotchas. The others are for review by eye: see ARCHITECTURE.md § Verifying a change and [small-phone-layout.md](small-phone-layout.md).

### Specs that drive the sign-in forms

Added 2026-12-27. The suite has no account and must not reach the real sign-in service, so the specs that submit sign-in, sign-up, reset and change-password forms (`33-password-minimum`, `34-sign-in-check`), and the one that drives the links of sign-in mails (`38-mail-links`, added 2026-12-28), use two helpers:

- `tests/helpers/authService.ts`. `keepToThisMachine(page)` aborts every request to a host other than localhost; call it first. `stubAuthService(page, { accept, requireToken })` stands in for the Supabase Auth endpoints, records each call (`callsTo(calls, '/signup')`, `tokenOf(call)`), and answers the way the real service does: a sign-up gets a user and no session, a password grant is refused unless the password is listed in `accept`, and with `requireToken` a request without a challenge token gets the service's own refusal. A link from a sign-in mail is finished for a token hash listed in `mailLinks` (hash → the kind it was made for), once; any other, the same one again, or one sent as another kind gets the service's `otp_expired`, and a resend gets the same empty answer whether or not the address is known. With `google` set to an address, a press of a Google button comes straight back to the page with a session in the fragment, as the real service sends a visitor back; with `googleSaysNo`, it comes back with an error in the query and in the fragment. With `knownTokens`, the service refuses a question about any session it did not make (by access token), as the real one does; without it every session is taken for a good one. `signedInAlready(page)` in `tests/helpers/authPages.ts` puts a session on the device before the page loads. For an answer the helper does not have (no connection, a rate limit, a link accepted without a sign-in), register a route of your own for that one endpoint after the helper: Playwright tries the route registered last first, and `route.fallback()` hands a call back to the helper.
- `tests/helpers/authPages.ts`. How to reach each form without signing in: the app's sign-in screen (the app shows it when a sign-in link comes back with an error), the landing page once its start-up has settled, and the join page for an invite that exists only in the test.

Two techniques from `34-sign-in-check` are worth reusing. To test a build-time setting in both states, rewrite the served file on the way to the page (`page.route('**/auth/config.js', ...)` with the fetched source and one line replaced), so the spec does not depend on the committed value. To get a signed-in app that is not in test mode, put a session for the stand-in service into `localStorage` under supabase-js's own key before the page loads (`openAppSignedIn`); the test backend runs with auth off and accepts any bearer token.

### Specs that serve the site their own way

Added 2026-12-27. `35-content-security-policy` does not use the suite's static server: it starts one of its own that sends the content security policy, enforced, on every file, and answers a path it has no file for the way the live origin does (the app's page, status 404, no policy). Three things learned there:

- **A page that is on its way elsewhere does not answer `page.evaluate`.** Once a page has asked to navigate (`location.replace`) and the answer is being held back, Playwright's `evaluate` waits for the new page instead of running in the old one, and the test times out. To look at such a page, have it report on itself: an init script that gathers what the test wants and hands it to a function exposed with `page.exposeFunction`. Hold the navigation at the server, not with `page.route`.
- **A request to an outside host with no stand-in should fail the test, not leave the machine.** That spec's `unanswered` fixture registers a catch-all first (stand-ins registered later are asked first) and asserts it caught nothing. `page.route` does not see a service worker's own requests, so a spec that serves a page as a public host blocks workers (`test.use({ serviceWorkers: 'block' })`); `32-api-override` does the same.
- **Bind a test server to this machine.** `server.listen(0)` listens on every interface, and such a server offers the whole working tree to the local network while it runs. Listen on `127.0.0.1` and `::1` (the first a browser tries for `localhost`).

### A page the browser keeps for the Back button

Playwright's Chromium runs with the back/forward cache off, so `page.goBack()` always loads the page afresh, and a test cannot get a page back with what it had in memory. `44-device-changes-hands` stands in for it in three steps: it closes the way out, so that the page stays where it is when it tries to leave (`page.route(/\/landing\//, route => route.abort('aborted'))`, which the browser takes for a cancelled navigation; answering with a 204 hangs Playwright); it changes on the device what should have changed meanwhile, from inside that page, which hears no `storage` event for its own changes; and it dispatches `new PageTransitionEvent('pageshow', { persisted: true })`.

### Two tests that end up with one game

A game's ID is made of the date, the two names and the time in milliseconds (`generateGameId`, `store/sync.js`). Spec files run side by side, and with `--fully-parallel` the tests of one file do as well. Those go through the same steps at the same pace, so two of them can create a game in the same millisecond. If the names are the same too, both games have one ID, and the later upload replaces the other test's game. Nothing is refused, because access is not checked on the test server. What it looks like: the page that made the game still has it, and the team's list on a second page says "0 games". Give each run a team name of its own (`teamWithAlice` in `tests/helpers/storedTeam.ts`, `uniqueTeamName` in `18-intrasquad-scrimmage.spec.ts`). Seen 2026-12-30 in about one run of 20, with five workers.

### Boots that never reach the first screen (connection resets)

Seen 2026-10-11 on a new MacBook (macOS 27): 8 of 10 smoke-test boots timed out with the splash still up, and the page's request log showed a dozen stylesheets and modules failing with `ERR_CONNECTION_RESET`, all from the local frontend server. `python3 -m http.server`, which the suite used until then, speaks HTTP/1.0 (no keep-alive, so Chromium opens a connection per file for the ~135 the app loads at boot) behind a listen backlog of 5; this machine resets the overflow where the previous one queued it. Both Playwright configs and `scripts/dev-server.sh` now use `scripts/serve-static.py` (HTTP/1.1 keep-alive, backlog 128, dual-stack). If boots ever flake this way again, check `page.on('requestfailed')` output before suspecting the app: the symptom in the DOM snapshot is the Start Game screen, which is only `index.html`'s initial state under the splash.

### Failures while the machine itself is off line

The suite talks only to this machine, but the pages in it do not know that: Chromium's `navigator.onLine` follows the machine's own connection, and so do the `online` and `offline` events. A Wi-Fi drop of half a minute therefore fails tests that have nothing to do with each other, retries included, and the moment it comes back sends a queue that a test expected to wait. Look at the failed test's `error-context.md` under `tests/test-results/` first: a page that says "You're offline" in a test that never went off line is this. On macOS the times are in the system log (with the full path, because zsh has a `log` of its own):

```bash
/usr/bin/log show --last 30m --style compact --predicate 'process == "configd" AND eventMessage CONTAINS "network changed"'
```

Seen 2026-12-29: 42 seconds without a connection failed one test three times in a row and another once, and nothing was wrong with either.

### A browser Playwright didn't download

`BREAKSIDE_E2E_CHROMIUM=/path/to/chrome` makes both Playwright configs launch that binary instead of the build the installed `@playwright/test` expects. It exists for Claude Code cloud sessions: the container ships a Chromium at `/opt/pw-browsers/chromium`, forbids `playwright install`, and the pinned `@playwright/test` wants a newer build, so without the variable every spec dies at launch with "Executable doesn't exist". Set it in the cloud environment's variables; leave it unset on a laptop, where `npx playwright install chromium` is the right fix. The one caveat is version skew: a browser a few builds older than the package usually works (the whole suite passed on 1194 against a package expecting 1208), but a failure that only reproduces under the variable should be re-checked with a matching browser before anyone debugs the app.

Flakiness was root-caused in July 2026: specs raced the offline-first first game sync (controller endpoints 404 until it lands; `waitForGameOnServer` in `tests/helpers/controllerApi.ts` fixes that) and slept fixed margins against server staleness (now condition-polls). `retries: 2` is still configured and could probably drop. Known gap: the `visibilitychange` wake handler is not exercised by spec 04. See also the multi-coach trap in [polling-and-multi-coach.md](polling-and-multi-coach.md).

The pre-merge hook on the main checkout runs this whole suite on non-fast-forward merges into `main`.
