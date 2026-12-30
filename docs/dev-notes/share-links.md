# Share links

Status: shipped (merged 2026-07-26; the public payload was narrowed to an allowlist 2026-08-23 and widened again for replay positions in 2026-09; the standalone viewer app was retired 2026-09-05 — share links now open inside the PWA; event share links added 2026-10-04, branch `event-share`). Routing chain and payload in ARCHITECTURE.md § Share Links. This note is the non-obvious infrastructure fact and its corollaries.

Last verified: 2026-10-04.

## A share link is the app, booted from the root

`/view/<hash>` has no route on any static origin; the S3 404 fallback serves the PWA's `index.html`, whose head shim (in `/boot.js` since 2026-12, loaded by absolute path so it is found from `/view/`) bounces to `/?share=<hash>` on the same origin. `main.js initializeApp()` checks for a share hash before auth and starts a read-only guest session (`teams/shareGuest.js`) on the Review screen. The API host answers `/view/<hash>` with a 302 to the canonical www URL; it serves no copy of the app at that path.

Corollaries:

- The shim must bounce rather than boot in place, because `index.html`'s asset URLs are relative and would resolve under `/view/`. That was the "unstyled page" half of the 2026-09-02 iOS report. Keep the `?share=` form working: it is what the shim produces.
- `scripts/dev-server.sh` serves `index.html` for `/join/*` and `/view/*` so both shims are testable locally. `tests/unit/shortLinkShim.test.mjs` pins both by running the shipped `boot.js`; `test_shares.py::TestViewShortLink` pins the API host's redirect.
- There is exactly one renderer for a game: the Review screen. A guest sees `showGameSummaryForShare()`; a poll refresh goes through `refreshGameSummaryForShare()` so the mounted replay keeps its playhead. Event phrasing, dark mode, and stats changes reach share links with no extra work — which is why the separate viewer was retired (it had drifted on all three).
- The guest theme defaults to the device (`auto`), not the app's dark default. A stored preference on that origin still wins.

## Event share links: the same route, on purpose

An event link is a `/view/<hash>` like any other; what differs is what `GET /api/share/<hash>` answers (`event` + game cards instead of `game`). That choice is what kept the feature off the CloudFront function, the head shim, the API host's redirect and `matchShareRoute()`: none of them changed. The game inside an event is addressed by a query parameter (`?game=<id>`), which every one of those already passes through — the shim test pins it.

Things that are easy to get wrong next time this area is touched:

- The projection (`breakside_server/public_view.py` since 2026-12; `routers/shares.py` keeps the old underscore names as aliases) has **two** kinds of "event": `PUBLIC_EVENT_FIELDS` / `public_event()` are the play-by-play event allowlist (a throw, a D). The tournament allowlist is `PUBLIC_TOURNAMENT_FIELDS` / `public_tournament_view()`. Shadowing the first with the second silently dropped every replay field from the game projection during development; the projection tests caught it.
- A game's `id` and `phase` are deliberately **not** in the public game projection (`test_internal_and_coaching_fields_are_gone`). The event's cards carry both, and `teams/shareGuest.js loadEventGame` attaches them to the hydrated game. Don't "fix" the projection to include them.
- Event stats are computed client-side from one fetch per game (same as the coach's Event Roster screen). The cards carry each game's stamp so a poll refetches only what moved (`utils/eventShare.js diffEventGames`); the event stamp itself is a hash over the event file's mtime plus every card's stamp, so a rename or a phase change reaches guests too.
- The guest footer is a single DOM node moved between `#shareEventScreen` and `#gameSummaryScreen` (`placeGuestFooter`); don't duplicate its ids.
- Verification recipe: `scripts/dev-backend.sh --fresh --label <x> --port <p>`, seed a team/event/games with the storage modules under `BREAKSIDE_DATA_DIR=.dev-data/<x>`, mint with `share_storage.create_event_share_link`, open `http://localhost:<fe>/?share=<hash>&api=http://localhost:<p>`. Bump a game's `current.json` (or re-save it) to watch the poll pick it up.

## What a spectator's phone needs (2026-11-14, first parent feedback)

- The Game Summary title bar is sticky for a guest (`body.share-guest`, css/tables.css). Once the Score block scrolls under it, the "Game Summary" title swaps for a compact two-line score (`watchScorePinned` in teams/gameSummary.js, an IntersectionObserver on `#finalScore`). Title and score share one grid cell and swap by `visibility`, so the bar's height never changes; a swap that resized the bar would move the observed block and could flicker at the boundary.
- A poll redraw keeps the log's scroll (`renderSummaryLogLines({ keepScroll })`): parked at the bottom → stays at the bottom as plays arrive; anywhere else → stays put. A live game with no replay mounted (no field positions) opens at its latest play. The replay's `onLogUpdated` only pulls the log to the current line while live-following, so a paused reader is not yanked back on every update.

## Deploy note

The feature has a backend half (share endpoints, the `/view` redirect). Staging cannot exercise new endpoints until the backend is deployed, because staging talks to the production API. The share dialog shows a friendly error until then; do not debug that as a bug.

## Public listing: disabled 2026-09-07

The "List publicly" checkbox and the landing page's "Happening on Breakside" section are switched off, not deleted. Any coach of any team could put a game — team name, opponent name, score, all free text — on the site's home page with nothing in between, which is a defacement vector for anyone with a throwaway account. Share links are unaffected.

The switch is `config.public_listing_enabled()` (env `BREAKSIDE_PUBLIC_LISTING`, default off); the layer-by-layer state and the intended admin-only return path are in ARCHITECTURE.md § Share Links, and the backlog entry is in TODO.md. To exercise the listing locally: `BREAKSIDE_PUBLIC_LISTING=true` on the dev backend, flip `PUBLIC_LISTING_ENABLED` in `game/shareGame.js`, and restore the section plus the `publicGames.js` script tag in `landing/index.html` (the last commit before the disable, `git log -S publicGamesSection -- landing/index.html`, shows both).

## History

- 2026-07-26: shipped with a standalone viewer under `breakside_server/static/viewer/`, synced to `/viewer/` on each static origin and served by the API at `/static/viewer/`. Its asset paths had to stay relative because of the two prefixes, and viewer-only commits once failed to trigger the deploy (fixed 2026-08-23 with a path re-include).
- 2026-09-05 (`viewer-shell`): the viewer became a shell over the shared modules (log renderer, models, replay view) with token-based dark mode.
- 2026-09-05 (`share-route`): the viewer directory, its S3 sync steps, the API-host static mounts and the leaf-allowlist test were removed; share links became a guest route in the app.
