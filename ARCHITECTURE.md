# Breakside Architecture

This document describes the technical architecture of the Breakside ultimate frisbee statistics tracker.

## Target Platform

**Phone-first.** Layout, gesture surfaces, and UI density are designed for a
phone in the coach's hand on the sideline. Tablet may be optimized for later.
Desktop is not an important target — desktop-specific affordances (hover
states, keyboard shortcuts beyond basics, multi-column layouts) are
nice-to-have at best, and should not constrain phone UX decisions.

Practical implications:

- iOS PWA is a primary runtime. Capabilities that don't work there (e.g.
  Fullscreen API on non-`<video>` elements) need CSS-based workarounds, not
  feature detection that silently degrades.
- "Looks fine on desktop" is not a sign-off; test on phone-sized viewports
  (iPhone 15 Pro 393×852 / 15 Pro Max 430×932) before declaring a UI change
  done.
- Touch ergonomics (tap targets ≥ ~36px, drag affordances, no hover-only UI)
  take precedence over visual density.

## System Overview

Breakside uses a hybrid architecture with a Progressive Web App (PWA) frontend hosted on CloudFront/S3 and a FastAPI backend on EC2.

```
                              USERS
                                │
         ┌──────────────────────┼──────────────────────┐
         ▼                      ▼                      ▼
   breakside.pro          www.breakside.pro      api.breakside.pro
   (apex domain)                                        
         │                      │                      │
         ▼                      ▼                      ▼
   EC2 / nginx              CloudFront             EC2 / nginx
   (301 redirect)             (CDN)                 (proxy)
         │                      │                      │
         └──────────────►  S3 Bucket              FastAPI
                          (PWA + Viewer)         (port 8000)
```

### Live URLs

| Service | URL | Hosted On |
|---------|-----|-----------|
| **PWA** | https://www.breakside.pro | CloudFront → S3 |
| **PWA (redirect)** | https://breakside.pro | EC2 → www |
| **Staging PWA** | https://staging.breakside.pro | CloudFront → S3 |
| **API** | https://api.breakside.pro | EC2 → FastAPI |
| **Health Check** | https://api.breakside.pro/health | EC2 |

Staging uses the same production API. For development the API endpoint can be overridden with the `?api=<url>` query parameter (saved to localStorage, cleared with `?api=reset`).

**What the override honours** ([utils/apiOrigin.js](utils/apiOrigin.js); `landing/apiOrigin.js` is its twin for the landing pages). The API base is where the app's requests go, a signed-in user's token attached, so the value is never used as typed (one older call does not follow the override at all: `syncUserToBackend()` in `auth/auth.js` always asks the configured API):

- Only its **origin** (scheme, host, port) is saved and used. A path, query, fragment or user name in the value is dropped, so a request is always `<origin>/api/…`.
- The production API is honoured from any page.
- A loopback or LAN address (a dev backend on `localhost`, a laptop on the same wifi) is honoured only on a **development page**: one served from a loopback or LAN host itself, or the staging site. A page on any other host accepts the production API or nothing.
- Anything else is refused.
- These rules decide what the app will *try*. Where the content security policy is enforced, the browser also refuses a connection to any host the policy does not name (§ Content security policy), so on such a host only the production API can be reached, whatever was saved.

The saved value goes through the same rules on every load (`resolveApiOverride`, called by `store/sync.js getApiBaseUrl()`), so one saved by an older version is reduced to its origin, or dropped, the next time the app starts. Tests: `tests/unit/apiOrigin.test.mjs` (every rule, for both copies) and `tests/scenarios/32-api-override.spec.ts`.

---

## Frontend Architecture

### PWA Structure

The frontend is a vanilla JavaScript Progressive Web App with no framework dependencies.

```
breakside/
├── index.html              # Main HTML entry point
├── main.js                 # Application bootstrap (~436 lines)
├── css/                    # Application styles: tokens.css (color palette) + per-concern files split from the old main.css (load order preserved in index.html)
├── manifest.json           # PWA manifest
├── service-worker.js       # Service worker for offline functionality
├── version.json            # Version tracking
├── .well-known/security.txt # Where to report a security problem (RFC 9116)
│
├── store/                   # Data layer
│   ├── models.js           # Data structure definitions (Player, Game, Team, etc.)
│   ├── storage.js          # Serialization/deserialization and local storage
│   └── sync.js             # Server synchronization logic
│
├── utils/                   # Utility functions
│   ├── helpers.js          # Pure utility functions and state accessors
│   ├── statistics.js       # Legacy statistics calculation and game summaries
│   ├── eventStats.js       # Player + team stat aggregation (goals, assists,
│   │                       # hockey assists, breaks/holds), event/phase filters
│   ├── statsHelp.js        # Long-press column-header help modal for stats tables
│   ├── statsLevel.js       # Fun/Basic/Advanced/Full stats menu (persisted setting)
│   ├── funStats.js         # The Fun level's shout-outs (pure)
│   ├── statsAudience.js    # Which level this user may see (viewer lock)
│   ├── statsColumns.js     # The stats columns — one definition, every table
│   │                       # and every export
│   ├── tableSort.js        # Click-to-sort controller for on-screen stats tables
│   ├── gameTabPolicy.js    # Which in-game tab when: launch tab, tracking-tab
│   │                       # preference, first-point hint (pure)
│   ├── exportWorkbook.js   # Format-neutral export workbooks (pure)
│   ├── xlsxExport.js       # Excel (.xlsx) writer (SheetJS-backed)
│   └── sheetsExport.js     # Google Sheets writer (GIS token + Sheets API)
│
├── vendor/                  # Third-party libraries (vendored for offline use)
│   └── xlsx.mini.min.js    # SheetJS community build (xlsx read/write)
│
├── screens/                 # Screen management
│   └── navigation.js       # Screen navigation and state management
│
├── teams/                   # Team management
│   ├── teamSelection.js    # Team selection and team CRUD operations
│   ├── rosterManagement.js # Roster display, player and line management
│   └── teamSettings.js     # Team settings, member list, invite management
│
├── game/                    # Game core logic
│   ├── gameLogic.js        # Game initialization, scoring, undo
│   ├── gameScreen.js       # Game screen with tabbed panel layout (Simple / Full / Line / Log / All)
│   ├── pointManagement.js  # Point creation, timing, transitions
│   ├── controllerState.js  # Multi-coach role management
│   └── genderRatioDropdown.js # Gender ratio rule selection
│
├── playByPlay/              # Play-by-play tracking
│   ├── keyPlayDialog.js    # Key play recording dialog (Simple mode)
│   ├── pullDialog.js       # Pull tracking dialog
│   ├── scoreAttribution.js # Score attribution dialog
│   ├── fullPbp.js          # Full PBP tab — every-event entry surface (see docs/full-pbp-requirements.md)
│   └── fullPbp.css         # Full PBP layout + density styles
│
├── narration/               # AI speech narration (mic → transcript → events)
│   ├── micButton.js        # Floating mic FAB (tap or hold-to-record)
│   ├── micButton.css       # Mic button + transcript panel styles
│   ├── eventBus.js         # Tiny pub/sub for client update pipeline
│   ├── realtimeSession.js  # OpenAI Realtime API WebSocket client
│   ├── narrationEngine.js  # Orchestrator: fast pass + slow pass + apply
│   └── transcriptDisplay.js # Live transcript panel above the mic button
│
├── ui/                      # UI components
│   ├── panelSystem.js       # Panel layout and drag-to-resize system
│   ├── panelSystem.css      # Panel system styles
│   ├── activePlayersDisplay.js # Line-tab helpers (running scores)
│   ├── eventLogDisplay.js   # Event log management
│   └── buttonLayout.js      # UI consistency functions
│
└── images/                  # App icons and logos
    ├── logo.wordmark.png       # Wordmark, light theme (baked white background)
    ├── logo.wordmark.dark.png  # Wordmark, dark theme (transparent, light lettering)
    ├── favicon-*.png, favicon.ico  # App icons: generated by scripts/make-icons.py
    └── staging/                # Same icons on the staging purple
```

### Module Loading (ES modules)

The frontend is native ES modules — still no build step, no bundler; every file
ships to S3 as-is and runs directly in the browser.

- `index.html` loads exactly one app script: `<script type="module" src="main.js">`.
  The only other script tags are the vendored Supabase client and
  `vendor/xlsx.mini.min.js` (both classic scripts providing the
  `supabase`/`XLSX` globals), and `/boot.js` (next bullet). The page has no
  inline `<script>` block at all (§ Content security policy).
- **`/boot.js` is what has to happen before the first paint**, and so cannot
  wait for a deferred module: the bounce of every address that is not the
  app's own (the short links `/join/<code>` and `/view/<hash>` to where they
  live, any other path to `/`; next bullet), the staging flag
  (`window._isStaging`, and the class `staging` on `<html>`), the theme
  (`data-theme` on `<html>`, § Theming), the icon, manifest and
  wordmark-preload links, and, as the body is parsed, the dark wordmark on the
  splash. It is a classic script in `<head>`, ahead of every stylesheet, named
  by its **absolute** path: `index.html` is also what a static origin answers
  `/view/<hash>` and `/join/<code>` with, and a relative path would be looked
  up under those. Everything but the wordmark is set on `<html>`, which exists
  when the script runs, so it is in place before any stylesheet applies. The
  wordmark is an `<img>` in a `<body>` that does not exist yet, so it is
  swapped from a `MutationObserver` as the parser adds it (disconnected at
  `DOMContentLoaded`). By the HTML standard that callback runs before the
  browser next paints; the page does not lean on it: `css/base.css` does not
  show a two-tone image in the dark theme until it carries `data-light-src`,
  the mark `/boot.js` and `utils/theme.js` leave on one they have handled, so
  the worst case is a wordmark one frame late, never the wrong one. The file
  reaches everything through `window` and `document` and keeps no globals of
  its own besides the two flags, so `tests/unit/boot.test.mjs` runs the
  shipped file against a stand-in page, and runs its theme step side by side
  with `utils/theme.js` (the two are copies of one decision and must agree).
  It is in the service worker's precache like any other script (the list is
  built from the deployed files).
- **The app runs at one address: `/` (or `/index.html`).** A static origin
  answers a path it has no file for with `index.html`, so without a rule the
  app would start wherever it was opened: at `/app/`, at a mistyped path, at
  anything. It must not, because that answer comes without the site's
  response headers (§ Content security policy, "One address"). Two guards,
  either of which is enough: `/boot.js` sends any such path to `/`, query and
  fragment kept; and `utils/appAddress.js`, **the first module `main.js`
  imports**, does the same and then throws. (Both also send a link from a
  sign-in mail, which arrives at `/` itself, on to the page that finishes it:
  § Sign-in mail links.) A module that throws while it is
  evaluated stops every module after it from being evaluated, so no code of
  the app runs anywhere else, whether or not `/boot.js` arrived and however
  long the browser takes to leave. Keep that import first and the module free
  of imports of its own (`tests/unit/appAddress.test.mjs` does). A short link
  never reaches the module: `main.js` is named relatively and is not a file
  under `/view/` or `/join/`, which is also why `/boot.js` must stay the one
  that handles them.
- `main.js` is the entry point. Its top import block lists every module in the
  order the old `<script>` tags used, so top-level side effects (state init,
  DOM wiring) keep their historical relative order. Modules import what they
  use by name: `import { currentGame } from './utils/helpers.js'`.
- Shared mutable state lives in `store/storage.js` (`currentTeam`, `teams`,
  `currentEvent`, …) and is exported as **live bindings**. Reads import the
  binding; cross-module **writes must use the exported setters**
  (`setCurrentTeam()`, `setCurrentEvent()`, `setTeams()`) — assigning to an
  imported binding is a runtime TypeError.
- Dependency flow is still data → utils → features → UI for *imports*.
  **Back-edges** (a lower layer notifying a higher one, e.g. `store/sync.js`
  refreshing the teams screen) do NOT import upward; they call late-bound
  window hooks: `window.updateSyncStatusDisplay?.()`. Each such hook is a
  deliberate, documented `// window survivor:` at its owner. Cross-module
  reactions also use DOM CustomEvents: `breakside:screen-shown` (dispatched by
  `screens/navigation.js showScreen()`) and `breakside:controller-ui-updated`
  (dispatched by `game/controllerState.js`) replaced the pre-module
  monkey-patching of `window.showScreen`/`window.updateControllerUI`.
- **Adding a new file**: create it as a module (use `export`, import what you
  need), then add `import './dir/newFile.js';` to `main.js`'s import block at
  the position matching its layer. Never add a classic `<script>` tag for app
  code. If lower-layer code must call into your file, expose a
  `window.myHook = myHook; // window survivor: late-bound back-edge hook` and
  call it as `window.myHook?.()` from below — don't import upward.
- **Module timing**: modules are deferred — they evaluate after the DOM is
  parsed (so top-level `document.getElementById(...)` works) and before
  `DOMContentLoaded` fires. Modules are always strict mode: undeclared-variable
  assignments throw, so declare everything.
- **Surviving `window.*` globals** are the exception, not the wiring. Every one
  carries a `// window survivor:` comment at its assignment. Categories:
  e2e test seams (`window.currentGame`, `window.pingController` — the Playwright
  suite reads/replaces these, and controller polling deliberately calls
  `window.pingController(...)` so the test override takes effect;
  `window.startControllerPolling`/`stopControllerPolling`), `main.js` bootstrap
  globals (`APP_VERSION`/`APP_BUILD`/`swRegistration`/… — nothing may import
  from the entry module), the `window.breakside.auth`/`.loginScreen` auth
  namespace, late-bound back-edge hooks (above), and a few documented debug
  seams. Handlers for controls in generated markup are not among them: those
  are registered by name (§ Markup and text).
- `landing/` pages are separate HTML entry points with their own self-contained
  classic scripts (they share no files with the app) and are exempt from all of
  this; so is `docs.js`, the docs page's one script. `service-worker.js` is a
  worker script — also classic, also exempt; it caches module files at fetch
  time exactly like any other asset, so no SW changes were needed for the
  migration.

### Boot Splash

`index.html` ships with `#teamRosterScreen` **visible** — it is the one screen
section without an inline `display: none`. Nothing navigates away from it until
`initializeApp()` finishes (auth init is async and can take a network round
trip), so between first paint and that point the user briefly sees the Start
Game subscreen before the app lands on the team list.

[css/splash.css](css/splash.css) + [ui/splashScreen.js](ui/splashScreen.js) cover
that window with `#splashScreen`: a full-viewport white panel holding the
wordmark (white to match the logo's own background), `z-index: 100000`, first
element in `<body>`, which retracts upward like a window shade and is then
removed from the DOM.

Two decisions worth knowing before changing it:

- **It's an overlay, not "hide the screens until ready."** `main.js` runs
  `matchButtonWidths()` at `DOMContentLoaded`, and hidden elements measure zero.
  Giving `#teamRosterScreen` a `display: none` would silently break button
  sizing; a fixed overlay leaves the layout underneath intact. If you ever do
  hide it, fix the measurement first.
- **Dismissal is signal-driven.** `screens/navigation.js` dispatches
  `breakside:screen-shown` on every `showScreen()`; the first one retracts the
  splash. `main.js` calls `dismissSplash()` directly on the auth-screen path,
  which bypasses `showScreen()`. Any *new* boot path that shows UI without going
  through `showScreen()` must call `dismissSplash()` too — the `MAX_VISIBLE_MS`
  timer in the module is a safety net so a missed signal can't lock the user
  out, not a substitute for wiring the path up. The logged-out redirect to
  `/landing/` deliberately keeps the splash up: covering that hop is the point.

The wordmark is `<link rel="preload" as="image">`ed in `<head>` (same file the
header logo uses, so no extra bytes) and the module waits briefly for it, so the
shade never flies up as an empty white panel on a cold load. In dark mode the
panel is `--surface-page` (true black), and `/boot.js`, which adds that preload
link, names the dark wordmark instead and swaps the splash image to it before
it is painted — see § Theming below.

### Theming (light / dark)

The app ships two palettes. Dark is not only a preference: `--surface-page` is
**pure `#000`**, and on the OLED phone propped on a sideline for two hours a
black pixel is an unlit pixel. That is why the dark palette steps up from black
as little as it can and leans on borders rather than luminance for separation.

**Where the colors live.** [css/tokens.css](css/tokens.css) is the only file
allowed to contain a raw color. It has exactly two blocks:

- `:root` — the light palette (the app's original look)
- `:root[data-theme="dark"]` — the dark overrides

Every component stylesheet references `var(--token)` and nothing else.
[scripts/lint-css-tokens.py](scripts/lint-css-tokens.py) keeps that honest and
is worth re-running after any color work. It makes three checks, each catching
a class of bug that light mode hides and dark mode exposes: a **raw color**
outside tokens.css (it cannot flip with the theme), a **role mismatch** (a
`--surface-*` in a `color:` is fine in light mode by accident and gone in
dark), and a **parity** break (a `:root` token with no dark counterpart keeps
its light value on a black page; it also flags dark-only and unreferenced
tokens).

```bash
./scripts/lint-css-tokens.py
```

**How a theme is chosen.** [utils/theme.js](utils/theme.js) resolves the
`display.theme` setting (`auto` | `light` | `dark`, stored in the same
`breakside_advanced_settings` blob as every other Advanced Setting) against
`prefers-color-scheme` and writes the **resolved** value — never `auto` — to
`data-theme` on `<html>`.

The default is **`dark`**, not `auto`: the app is used outdoors on a phone for
hours at a stretch, so the battery argument wins even for a user whose device
is set to light. That default is written in *three* places that must agree —
`getPreference()` in theme.js, the pre-paint copy in `boot.js`, and the
`DEFAULTS` map in [settings/advancedSettings.js](settings/advancedSettings.js).
A user who has explicitly chosen a theme is unaffected; only "never touched it"
resolves to the default. Resolving in JS rather than wrapping the dark block in
a media query means the palette is defined once, and the `<meta name="theme-color">`
/ iOS status-bar style can be kept in agreement with whatever CSS decided.

`boot.js`, the classic script `index.html` loads from `<head>` (§ Module
Loading), carries a deliberately duplicated, minimal copy of the read-and-
resolve step. Without it the app paints white and snaps to black. The
duplicate and `theme.js` must agree on the storage key; if you move the
setting, move both. (`tests/unit/boot.test.mjs` runs the copy through the
same cases: nothing stored, each stored choice, the guest toggle, storage
that throws.)

**Four rules for adding a color** (also stated at the top of tokens.css):

1. No raw hex in a component stylesheet — add a token.
2. Every `:root` token gets a dark counterpart, unless it is deliberately
   theme-invariant (`--white`, `--black`, the `--overlay-scrim` family).
3. Pick the token by **role**, not by value. The same light-mode hex is often
   three different tokens: `#ddd` is `--surface-dim` in a `background`,
   `--border-light` in a `border`, and neither in a `color`. Only the
   role-correct one survives the flip.
4. An accent drawn as **text on the page** uses the `--*-ink` variant, not the
   base. Base accents are tuned as button *fills* with white labels on top;
   inks are tuned for legibility against the page. The two must diverge in
   dark, because a fill dark enough to carry white text cannot also be light
   enough to read as text on black.
   *Worked example:* the Full PBP "Break" action drew in `--pbp-blue-deep` —
   the fill behind an armed chip. In light that reads fine and nobody notices;
   in dark it is 2.65:1 while every sibling action, all on `-ink` tokens, sits
   at 7.9–9.5. The family simply had no blue ink in it. If you reach for a
   base accent in a `color:` and there is no matching `-ink`, that is the bug,
   not the workaround — add the ink.

**Gender coding is one purple/green pair, everywhere.** `--gender-fmp-*` is
purple and `--gender-mmp-*` is green, in the app and in the public viewer.
Deliberately *not* blue/pink, and not the Material purple/blue the select-line
ratio badge used until Aug 2026 — blue reads as a gendered signal. A gender
control takes `--gender-*-surface` as its fill and `--gender-*-ink` as its
text; the `-tint` variants are for cells that carry inherited body text. Chips
on near-black need real chroma to survive: the first dark cut lifted only
1.2–1.5:1 off the card and read as grey blocks rather than purple and green
ones.

**Things that are deliberately theme-invariant**, and why:

- `--white` / `--black`. `--white` is the label color on every colored button,
  so it stays `#fff` in both themes. The *sheet* color that used to be white is
  a separate token, `--surface-card`, and that one goes near-black. Confusing
  the two is how the app header ended up white with a dark-mode wordmark on it.
- Everything drawn **on the Field-mode pitch** — the disc, event markers, the
  pegman halo. The pitch is green in both themes, so those follow the pitch,
  not the page. See the `--fp-*` block in
  [playByPlay/fieldPbp.css](playByPlay/fieldPbp.css), which keeps its own light
  and dark palettes next to each other for the same reason.
- Modal scrims. A scrim sits *over* content in both themes, so it is dark in
  both. Translucent **washes** (`--wash-*`) are the opposite case: they flip
  polarity, because a black wash reads as "slightly recessed" on a light
  surface and as nothing at all on a dark one.

**Shadows become rings.** A soft black blur over a black page renders as
nothing, so the `--shadow-*` presets carry a hairline light ring in dark mode
instead. Use the presets rather than writing a `box-shadow` literal — a raw
one silently disappears in dark.

**Borders are pitched brighter than a literal inversion.** `#eee` on white is a
1.24:1 hairline the eye still resolves; the same ratio near black is not,
because contrast sensitivity falls with luminance. The dark ramp lands at
roughly 1.5–3.8:1 against `--surface-card`.

**The two-tone wordmark.** `images/logo.wordmark.png` is black-and-orange
lettering on a baked white background, so on a dark surface the black half
vanishes and the white block shows. `images/logo.wordmark.dark.png` is derived
from it (un-composited off the white, neutral ink flipped, orange kept). An
element opts in with `data-dark-src`; `theme.js` swaps `src` on every theme
change, and `boot.js` does the first swap for images that are in the page as
shipped (the splash), with the same `data-light-src` bookkeeping, so the two
never undo each other. Markup **built at runtime** must call `refreshThemedImages(root)` after
building — pass the subtree, since `document.querySelectorAll` cannot see a node
that has not been inserted yet. `game/gameScreenPanels.js` is the live example.

**Not themed** (all self-contained, none of them load `css/tokens.css`): the
marketing landing page, the invite join page, and the public game viewer. The
in-app auth screen has always drawn its own dark blue gradient and looks the
same in both themes.

**Verifying a change.** [tests/sweep](tests/sweep) runs the app through 27
screens and 22 dialogs per theme, screenshotting each and measuring WCAG
contrast for every visible text run and border against its real composited
backdrop (opacity folded in, so a deliberately dimmed control scores the way it
actually looks). Run it once per theme and diff the two result sets — what
matters is findings that are *dark-only* or *worse in dark*, since the app
carries plenty of pre-existing light-mode ones:

```bash
cd tests
BREAKSIDE_THEME=dark  ./node_modules/.bin/playwright test --config sweep/sweep.config.ts
BREAKSIDE_THEME=light ./node_modules/.bin/playwright test --config sweep/sweep.config.ts
```

Two things about that harness are load-bearing:

- **A walk only measures what it can reach.** Components gated behind unusual
  game state — an alternating gender ratio, a held coach role, a Start Point
  in its warning state, a negative point timer — never render, so they are
  never measured, and both dark-mode color bugs found by eye after the sweep
  came back clean were in exactly that blind spot. The **swatch board** at the
  end of `dialogs-sweep.spec.ts` mounts those from their real class names
  against the real stylesheets. When you add a state-gated component, add it
  there; it is cheaper than teaching the walk to reach it.
- **The auditor freezes animations before sampling.** The point timer pulses,
  so a live sample returns whatever opacity the pulse was mid-way through —
  the same token measured 4.42, then 3.23, then 3.80. Findings are now
  reproducible run to run, and pulsing elements are scored at full opacity,
  i.e. their best case.

### CSS Styling Gotchas

A handful of non-obvious cascade and box-model details have bitten layout work in this codebase. Check this list before chasing a "why is the button the wrong size" rabbit hole.

- **Global `button { padding: 10px 15px; margin: 10px; }`** lives in [css/base.css](css/base.css). Every panel button inherits both. When a custom button looks too tall, too narrow, or has unexpected gaps, it's almost always the inherited `margin: 10px` (not just padding). Override **both** in the panel/component scope: e.g. `.panel-playByPlayFull button { margin: 0; }`. Forgetting this was the root cause of the Full PBP row-height debugging episode.
  - **Recurring symptom: `<button>`s and `<div>`s in the same flex container space differently.** A flex/grid layout that mixes the two — e.g. a column of `<div>` chips followed by `<button>` modifiers, or a button row relying on `gap` — will look unevenly spaced and overflow, because only the buttons carry the inherited `margin: 10px` (flex margins are *not* collapsed, and they stack on top of `gap`). The buttons appear "spaced more widely" than the divs, and a `gap`-based row wraps sooner than its measured widths predict. Both the Field-tab pull modifier overflow and the score-dialog action row wrapping to extra rows were this. Fix: `margin: 0` on the button elements in that scope and let `gap` (or the chips' own spacing) do the work.
- **Global `input[type="text"], input[type="number"], select { padding: 8px; margin: 10px; }`** in [css/tables.css](css/tables.css) outranks a single-class component rule: `input[type="text"]` is (0,1,1), `.my-input` is (0,1,0). A component input with `width: 100%` then overflows its container by the 20px of margin, and its own padding silently never applies. Use two classes (`.edit-player-field .edit-player-input`). Similarly, `.modal-content` is restyled in three stylesheets, and [css/teams-manage.css](css/teams-manage.css) loads last with `max-width: 400px`, so a dialog's own `max-width` needs `.modal-content.my-dialog-content`. The Edit Player dialog hit both (2026-09-29).
- **An icon button is white until something says otherwise.** The same global rule gives every `<button>` `color: var(--white)`, and `.icon-button` clears the background but sets no color. On a dark card that looks right, and the app is dark by default, so nobody notices; on a card of the light theme the icon cannot be seen at all. Several buttons of the Email Lists screen were like that until 2026-12-30. Give the scope a color that follows the theme (`#teamMailContent .icon-button { color: var(--text-primary); }`), and look at a new screen in both themes.
- **Reusable button presets carry their own size.** `.pbp-start-point-btn` (in [ui/panelSystem.css](ui/panelSystem.css)) is a "loud CTA" preset (16px/20px padding, 1.2rem font, 12px radius) designed for the PBP panel where it's the only thing competing for space. Reusing it in denser contexts requires slimming via a sibling class — see `.line-tab-start-point-btn`. Setting only `display` is not enough.
- **`width: 100%` on flex/grid children resolves against the *containing block including its padding*.** When a 100%-width child overflows on the right, the fix is usually to drop `width: 100%`, use `align-self: stretch`, and add `box-sizing: border-box`. The "They turnover / They score" buttons in Full PBP hit this.
- **Flex/grid children with their own min-content won't shrink below it** unless you give them `min-width: 0` (flex) or `minmax(0, …fr)` (grid columns). If a 60/40 split is rendering more like 75/25, this is why. Full PBP migrated from flex to grid for exactly this reason.
- **Service worker caching makes CSS look "stuck."** The PWA serves the cached `service-worker.js` until its `cacheName` constant changes. If a CSS edit isn't visible after deploy, bump `cacheName` in [service-worker.js](service-worker.js) and double-reload. Always verify against build number in version.json before assuming the change didn't deploy.
- **`.form-group` is styled globally for the DARK auth screen.** [auth/auth.css](auth/auth.css) defines `.form-group`, `.form-group label`, `.form-group input` and `::placeholder` **unscoped** — white label text, `rgba(255,255,255,0.05)` input background, white input text, `rgba(255,255,255,0.2)` border. Those rules leak into every `.form-group` in the app. Drop one onto a white settings card (`.settings-section` is `background: white`) and it renders **white-on-white**: invisible label, invisible placeholder, and an input you can only locate by tapping it, because the orange `:focus` border is its only visible state. Set Tracking shipped this way and it read as "an apparently blank space". The fix is an ancestor class in [css/teams-manage.css](css/teams-manage.css) (`.identity-form`, `.sets-form`), which outranks auth.css on specificity so no `!important` is needed even though auth.css loads later — but it is opt-in per section, so **any new form on a settings card must be added to that selector list** or it inherits the same invisibility. Note the file is `auth/auth.css`, not `css/auth.css`; grepping only `css/` will convince you the rules don't exist.
- **`position: sticky` table cells need `border-collapse: separate`, and their frame must belong to the cells.** The stats tables (game summary, event roster, team roster, scrimmage stats) use sticky header rows and sticky leftmost columns. With the default `border-collapse: collapse`, sticky cell backgrounds render transparent and other rows bleed through on scroll. The fix (in [css/tables.css](css/tables.css)) is `border-collapse: separate; border-spacing: 0;` plus an opaque `background-color` on every `th`/`td`, and a raised `z-index` on the header-row corner cells so they outrank both the sticky row and sticky column. Sticky also silently no-ops unless the scroll container (`.roster-table-container`) is the actual `overflow: auto` ancestor. The second half: any line on a pinned edge must be drawn by the cells, because the table's own frame sits outside them and scrolls away. Tables inherit that frame from the global `table` border in [css/base.css](css/base.css) unless they override it. In a collapsed table, the outer border band is painted by the table at the cells' unscrolled positions, so scrolled cells' border segments slide through it beside the pinned cells. In a separate-borders table, the table border pushes the pinned row or column 1px in from the edge at rest, so it jumps 1px on the first scroll. The cures in use: the stats tables drop their top and left table border and give the edge cells a 2px border instead (same look at rest); the scrimmage squad picker ([css/teams.css](css/teams.css)) and the flow-chart matrix ([ui/gameFlowChart.css](ui/gameFlowChart.css)) have no table border and let the scroll box draw the frame; the Line tab's collapsed `#panelActivePlayersTable` hides its top, left and bottom outer borders (`border-*-style: hidden`, [ui/panelSystem.css](ui/panelSystem.css)). Check any change to these tables with the sticky sweep, `npx playwright test --config sweep/sweep.config.ts sticky-sweep` from `tests/` ([tests/sweep/sticky-sweep.spec.ts](tests/sweep/sticky-sweep.spec.ts)): it pixel-diffs every pinned region across scroll positions at 1x, 2x and 3x.

- **Anything wider than the phone shrinks the whole screen.** With `width=device-width`, a mobile browser that finds content wider than the viewport widens the layout viewport to fit it and shows the entire page scaled down (or lets it pan sideways), so one overflowing control makes every font on that screen smaller. `window.innerWidth` then reports the widened width, so a check against it finds nothing wrong: compare against the phone's own width, as the viewport sweep's audit does ([docs/dev-notes/small-phone-layout.md](docs/dev-notes/small-phone-layout.md)). Two instances fixed on 2026-09-29: `#enforceGenderRatioSelect` had `min-width: 280px` with `max-width: 50%` (**`min-width` always wins that conflict**), which zoomed Start Game out on every phone 412px wide or narrower; and `.roster-table-container` had `width: 100%` plus `margin: 0 20px`, 20px past its parent on every phone.
- **In iOS Safari, `vh` is the height with the toolbars hidden.** A page that never scrolls never collapses Safari's toolbars, and the in-game screen never scrolls, so a `max-height: 96vh` dialog ran 70–100px under Safari's bottom toolbar, which is exactly where its Score / Proceed / Done buttons sit. Cap overlay heights with `svh` (the height with toolbars showing, which never changes mid-scroll) after a `vh` line as the fallback; full-screen shells use `dvh` (`.game-screen-container` is `100dvh`). An installed Home Screen app has no toolbars, so this only bites in the browser. Chromium device emulation treats all three units the same, so no automated sweep here can catch it; check on a real iPhone in Safari.

When CLAUDE finds a *new* gotcha worth remembering across sessions, add it here rather than to CLAUDE.md.

### Markup and text

Much of the UI is built as HTML strings (a template literal assigned to `innerHTML`). The rule for that code: **every value in the string that is not itself markup goes through `escapeHtml()` from [utils/escapeHtml.js](utils/escapeHtml.js), or through one of the narrower helpers below, at the point it is interpolated.** A value is anything that is not a constant in the source: a team, opponent, squad or player name, a jersey number, a symbol, a score, a count, an id, a URL, an error string, anything read from a synced document or a server reply. It then shows as typed, whatever characters it holds.

- **One escaper.** `escapeHtml` escapes `& < > " '`, so the same call is right for element content and for a quoted attribute value; `escapeAttr` is the same function under the name that reads well inside an attribute. Attribute values in templates are always quoted. A value that cannot be turned into text at all (a record where a name belongs) is written as nothing, so the screen is still drawn. No module defines an escaper of its own: `tests/unit/escapeHtml.test.mjs` looks for the usual ways of writing one, by name and by shape, which catches a copy but cannot prove there is none. The two exceptions are the QR encoder (`utils/qrCode.js`, a self-contained leaf with no imports) and `landing/publicGames.js` (a classic script, which cannot import).
- **Comparing markup.** Markup read back from an element is not the string that was written: a quote is written as an entity and read back as the character. Nor does it stay as written: other code marks the nodes (the replay view puts classes on the Log's lines). Code that asks "has this changed?" compares what it would write with what it wrote last time, and asks "is what I wrote still there?" of the nodes themselves (are the first and the last still the ones that write produced), never of `innerHTML`. The Log tab does both, in `updateGameLogEvents()` in `game/gameScreenSync.js`, which must not redraw and scroll when nothing is new. Lines that stand do not mean a game that stands: a sync can bring the same plays back as new objects, or move a place or a time, without changing a word of the log. So when the lines are left alone the replay view is still told to read the game again (`onGameUpdated()` in `playByPlay/replayView.js`): it rebuilds its engine from the plays the game holds now, so that its editor is not changing plays the game no longer has, and it moves nothing in the log. In the Log tab the view hears of a game changed from elsewhere through `updateGameLogEvents()` only (it also reads the game again after a write of its own editor's). On a share guest's screen it is told by `refreshGameSummaryForShare()` in `teams/gameSummary.js`, which a guest's poll calls (of one shared game, or of the game that is open from an event share); a coach's Review screen mounts a new view each time it is drawn. A path that replaces the plays and redraws nothing leaves it on the old ones until the log is next refreshed; one is known, the wake handler in `game/controllerState.js` when the server's plays are the ones the device already had (it announces only plays that are new). The editor then refuses the next correction, once: its refusal is a toast, on the app's page a toast calls `logEvent()`, which refreshes the Log tab while the game screen shows, and that refresh has the view read the game again, so the same correction made a second time is taken.
- **Numbers are written as numbers.** A count or a score that comes from a document or a server reply goes through `safeNumber()`: a string where a number belongs becomes 0 rather than text in the page.
- **Team icons** are drawn only from the inline `data:image/…;base64,` form the server's image proxy returns (`safeIconUrl()`). Any other address is not fetched, and the team's symbol or name shows instead.
- **Links** whose address comes from outside the app (the Google Sheets link after an export) are drawn only for an `https:` address (`safeHttpsUrl()`).
- **Nodes where that is no harder.** The game header's team identities (`game/gameScreenPanels.js`) are built with `createElement` and `textContent` and take only strings, so nothing there can be read as markup.
- **No handlers in markup.** Inline `onclick="…"` attributes are not used anywhere, in the pages or in generated markup: a content security policy that does not allow inline script does not run them. A control inside generated markup is marked `data-app-action="<name>"`, and the module that owns the behaviour registers the function once, `registerAction('show-connection-info', () => showConnectionInfo())` ([utils/actions.js](utils/actions.js)). One click listener on `document` does the dispatch, so it keeps working however often the markup is rebuilt, and inside toasts. A name nobody registered does nothing but a console warning, and `tests/unit/actions.test.mjs` holds the names in markup and the registered ones to each other. iOS Safari passes a tap on an element that is not a button or a link up to `document` only if the element looks clickable, so [css/base.css](css/base.css) gives every `[data-app-action]` element `cursor: pointer`. A screen that delegates clicks within its own container (the mail tab, Advanced Settings) keeps its own `data-action` attribute; the two never see each other's controls. Code that builds elements one by one calls `addEventListener` as usual.
- **Tables keyed by an id from a document are objects without a prototype**, so an id is only ever a key, however it is spelled: an ordinary object answers to `toString`, `constructor` and a handful of other names it was never given, and a team, game, event or player id is whatever the document says. [utils/idTable.js](utils/idTable.js) makes them: `newIdTable()`, `toIdTable(parsed)` for one read from storage or a reply, `groupById(items, keyOf)`. Made this way today: the per-player stats map (`newStatsMap()` in `utils/statAccumulator.js`), the connections matrix, the name resolver in `utils/helpers.js`, the team list's games-by-team, games-by-event and events-by-team tables, the sync layer's offline copies of players, teams and games, the icon cache, the event roster's overrides, the share viewer's id-to-name table and an event share page's games and their stamps (the address can name a game, `&game=<id>`), the mail tab's directory and label tables, and the empty stand-in a screen draws with while its stats are still loading. A `Map` or a `Set` does as well. A new table keyed by an id is made the same way, never as `{}`; the server refusing such ids is the other half and belongs to it. Tables keyed by something the app chose itself (a squad letter, a field name, a column) stay ordinary objects.
- **An event rebuilt from a document keeps its class.** Both rebuilds (`deserializeEvent()` in `store/storage.js`, `hydrateEvent()` in `store/models.js`) copy the document's fields onto a new model event with `assignEventFields()`, which leaves out a name that is not a field's: one spelled like a method of the event (`summarize`, `constructor`, …) or `__proto__`. `type` is the constructor's business. A type is a string that names an event class, or it names none (an array of one name does not name that class). Where it names none the two differ: `hydrateEvent()` gives a plain `Event`, of that type when the type is some other string and of type `Unknown` when it is missing, empty or not a string, with the generic `summarize()`; `deserializeEvent()` refuses the document (`Unknown event type`).

Toasts have their own rule (next section): text by default, markup on request.

Tests: `tests/unit/escapeHtml.test.mjs`, `tests/unit/actions.test.mjs`, `tests/unit/idKeyedTables.test.mjs`, `tests/unit/eventFields.test.mjs`, `tests/unit/gameLogRenderer.test.mjs` (log lines), `tests/unit/fieldRender.test.mjs` (chips and replay icons), `tests/scenarios/31-shown-as-typed.spec.ts` (Field tab, Log tab, replay field, game header, event share screen, pending-sync dialog, connections matrix, and the counts a reply brings to the two erasure dialogs and the email lists screen), `tests/scenarios/36-ids-like-built-in-names.spec.ts` (the Teams screen, and an event share page opened at a game it does not have) and `tests/scenarios/37-named-controls.spec.ts` (controls wired by name answer a click). Not every screen has a test of its own: the rest of the mail tab, Team Settings and the export dialog follow the rule above and are covered by reading, not by a browser test.

### Content security policy

The static sites are served with a content security policy: a response header
that tells the browser where a page may take script, frames, styles, fonts and
images from, and which hosts its script may connect to. Whatever ends up in a
page, the browser runs no script that is not one of the site's own files or
from one of the two outside places named below, and script on the page can
make no request (a fetch, a socket, a form post) to a host that is not on the
list. It does not decide where a link, or `window.open`, may take the
visitor.

**Where it lives.** [scripts/cloudfront-csp-function.js](scripts/cloudfront-csp-function.js)
is the policy: a CloudFront Function on the viewer-response event that adds
the header to every response that is not an error, pages and the service
worker script alike. It is published by hand and is part of no deploy (steps
in `breakside-ops`). `scripts/cloudfront-security-headers.json` carries the
same value for a deployment that would rather use a response-headers policy; a
unit test keeps the two identical. **A local server sends no policy at all**,
so a page the policy would break looks fine on localhost. Two tests stand in
for that: `tests/unit/contentSecurityPolicy.test.mjs` (what the pages and the
shipped code may contain and name) and
`tests/scenarios/35-content-security-policy.spec.ts` (the working tree served
under the policy, enforced, and used).

**One address.** CloudFront runs no response function on an error answer, and
the static origin answers a path it has no file for with the app's page and
status 404 (the fallback that lets a short link reach `/boot.js` on an origin
without the edge redirect). So the app's page can arrive *without* the policy:
at any path that is not a file. The answer to that is in the app, not in the
header: the app runs only at `/` (§ Module Loading, "one address"), and
nothing of it is evaluated on a page opened anywhere else; such a page is
sent to `/`, which is a file and comes with the policy. The landing, join,
docs and privacy pages are files too. The scenario spec serves unknown paths
the way such an origin does and has a test for each half of the guard. A
deployment can also see to it at the origin, in one of two ways; the app
assumes neither. One is to carry the policy in a response-headers policy,
which CloudFront adds to error answers as well. The other is to name
`404.html` as the origin's error document in place of `index.html`. That page
runs no script, loads nothing from another site (so it uses the device's own
fonts) and names every file from the top of the site, because it is shown at
whatever path was asked for; `tests/unit/notFoundPage.test.mjs` holds the
page, and the stylesheets it links, to that, and the scenario spec shows the
page answered at a path several folders deep. On such an origin a short link
depends on the edge redirect (`scripts/cloudfront-short-links-function.js`),
since the fallback that would have brought it to `/boot.js` is gone, and an
old address under `/app/` shows the page and no longer the app: naming the
page takes back what 2.34.0 gave those addresses. One case keeps the old
behaviour. In a browser that has the app's service worker, a navigation the
network does not answer in time is answered from the worker's store with the
app's page, at any path, and `/boot.js` then sends a short link or an `/app/`
address on as before.

**What it allows.**

| Directive | Sources | For |
|-----------|---------|-----|
| `script-src` | the site's own files, `https://challenges.cloudflare.com`, `https://accounts.google.com/gsi/client` | The app; the sign-in check's widget (§ Sign-in check); Google's sign-in script for the Sheets export. No `'unsafe-inline'`, no `'unsafe-eval'` |
| `frame-src` | `https://challenges.cloudflare.com`, `https://accounts.google.com/gsi/` | The frames those two scripts open |
| `connect-src` | the site itself, the API, the Supabase project, `wss://api.openai.com`, `https://sheets.googleapis.com`, `https://accounts.google.com/gsi/` | Sync, sign-in, the narration socket, the Sheets export. This is the list of hosts script can send anything to |
| `style-src` | the site's own files, `'unsafe-inline'`, `https://fonts.googleapis.com`, `https://accounts.google.com/gsi/style` | `style="…"` attributes are used throughout the app, so inline styles stay allowed; Google Fonts is for the landing, docs and privacy pages only |
| `font-src` | the site's own files, `https://fonts.gstatic.com` | |
| `img-src` | the site's own files, `data:` | Team icons are stored inline (§ Markup and text) |
| `media-src`, `worker-src`, `manifest-src`, `default-src` | the site's own files | Clips, the service worker, the manifest, and anything not named above |
| `base-uri 'self'`, `object-src 'none'`, `form-action 'self'`, `frame-ancestors 'none'` | | No `<base>` pointing elsewhere, no plugins, no form posting elsewhere, nobody frames the site |

**What that asks of the code.**

- **No inline script, anywhere.** No page has a `<script>` block with code in
  it, and no markup, written by hand or generated, has an `on…=` attribute
  (§ Markup and text) or a `javascript:` address. Work that must happen before
  the first paint is a classic script *file* loaded from `<head>`: `/boot.js`
  for the app (§ Module Loading), `/docs.js` for the docs page. Nothing
  evaluates a string as code (`eval`, `new Function`, a string handed to a
  timer).
- **A new outside host is added to the policy in the same change as the code
  that uses it**: under the right directive in `POLICY`, and in the JSON copy.
  The unit test writes out the hosts of every directive, so any change to a
  list is a change to the test; it holds each outside address a script writes
  out against a stated use (the directive, by host and path); it checks each
  page's tags against the directive for that kind of tag; and it fails if the
  policy names a host nothing mentions any more. It reads source text and
  follows no value to where it is used: an address put together at run time,
  a constant reused for a second purpose, and what a vendored or outside
  script does once loaded are beyond it. What a browser actually refuses is
  the scenario spec's to show, for the flows it drives. After a change to the
  policy the function has to be published again, and for a host new code
  depends on, before that code is deployed.
- **No object addresses as sources, and no worker but the service worker.**
  `blob:` is in no directive, so an image, a clip, a script or a worker whose
  source is an object address is refused; the three places that make one use
  it for a download (a link with `download`, clicked), which the policy does
  not govern. The vendored Supabase client's realtime socket and its optional
  worker are not used, and would be refused: using them means adding to the
  policy first.
- **Prefer the site's own copy.** The app page loads nothing from outside:
  fonts, icons and the Supabase client are vendored. Each outside host is one
  more thing the policy has to trust.
- `mockups/` is not covered: those pages are sketches with inline script, and
  they do not run under the policy once it is enforced.

**The service worker answers only this origin's requests.** A request for
another origin is left to the browser (no `respondWith`), as if no worker were
installed. The reason is how a policy treats a worker: a request the worker
re-issues with `fetch()` is checked against the *worker's* policy as a
connection (`connect-src`), whatever the page wanted it for. A stylesheet from
Google Fonts or the sign-in check's script, passed through the worker, would
be refused unless that host were also on the list of hosts script may send
data to, which is the list the policy most needs to keep short. Left to the
browser, each is checked as what it is. The price is that such a request no
longer gets the worker's five-second cap. In the app nothing waits on one:
the sign-in check gives up on its script after ten seconds of its own, and the
export dialog does not wait for Google's. The landing, join, docs and privacy
pages do: each loads a Google Fonts stylesheet from `<head>`, which holds the
page's first paint until it arrives or fails. For a visitor on a device where
the app's worker is installed, a stalled connection used to end that wait
after five seconds; now it ends when the browser's own patience does. (A
first-time visitor, with no worker, was always in that position.) Serving
that font from the site, as the app's own fonts are, would end the wait and
take two hosts off the policy; it is not done yet. The scenario spec has a
test that fails against a worker that passes outside requests through.

**Report-only, then enforced, host by host.** The function sends the policy as
`Content-Security-Policy-Report-Only` (the browser logs what it would refuse
in the console, and refuses nothing) except on the hosts listed in its
`ENFORCE_ON`, where it sends `Content-Security-Policy`. The list is empty as
committed. Publishing the function report-only is harmless at any time. What
to know before adding a host to the list:

- The policy allows no inline script, so it can be **enforced on a host only
  after** the frontend without inline script is live there; a page from
  before that change breaks under it.
- That holds for every later deploy to that host too. **A branch cut before
  2.34.0 does not work on a host that enforces**: its inline start-up scripts
  and `onclick` attributes are refused, so the page comes up without its
  theme and with dead buttons, and the only clue is in the console. Staging
  deploys whatever checkout runs the script, so once staging enforces, rebase
  a branch onto `main` before deploying it there (AGENTS.md § Staging
  deployment says the same).
- Once enforced on a host, a page there can reach only the API the policy
  names. The `?api=` override to a backend on `localhost` (§ Live URLs) then
  works only from a locally served page, which has no policy.
- **Taking a host off the list again does not reach everyone at once.** A
  browser that holds a copy of a page and revalidates it gets "not modified",
  and that answer can add a header to the stored copy but cannot take one
  away: the page stays enforced in that browser until the page itself
  changes. That is the landing, join, docs and privacy pages for a visitor
  without the app's worker (the worker fetches the app's own files afresh).
  And a service worker keeps the policy it was installed under until a deploy
  replaces it. So a rollback is "take the host off the list, publish, **then
  deploy a change to the pages**"; the steps are in `breakside-ops`.
- What the local tests cannot show: Google's real consent window, the real
  narration socket, iOS Safari, an installed Home Screen app, and the
  function on CloudFront itself. Those are checked on staging, in the
  console, while the policy is still report-only there.

### Toasts (`showControllerToast`)

Every toast goes through `showControllerToast(message, type, duration, options)` in [game/controllerState.js](game/controllerState.js); the narration layers, `ui/hints.js` and `playByPlay/replayEdit.js` wrap it. **A toast shows its message as text unless markup is requested.** A caller interpolates names and other free text (a team, opponent, player or coach name, an error string from the server) as they are, and they appear as typed.

A toast that needs markup (a line break, a bold counter, a button) passes `{ html: true }` in `options`, and passes each value it interpolates through `escapeToastText` (exported beside the helper; it is the app's one escaper, § Markup and text, under the name toast callers know) at the point it is interpolated. Five do: the "open twice" toast (`showDuplicateAccountToast`), the stopped clock (`game/clockStoppedToast.js`), the standby countdown (`ui/standbyTimer.js`, markup from `idleToastMarkup`), and the connection-info and battery-report toasts in `teams/syncStatusUI.js`. Action buttons (`options.actions`) need no opt-in, and their labels are text. The handoff prompt (`showHandoffRequestUI`) is built by hand, for its countdown buttons, and follows the same rule. Code that later rewrites a toast's `.toast-message` itself (the standby countdown does, once a second) is writing markup and escapes the same way.

Tests: `tests/scenarios/30-toast-text.spec.ts` (the helper both ways; a coach name in the handoff prompt and the take-over toast; a value inside the connection toast) and `13-offline-team-list.spec.ts` (team and opponent names in the sync-conflict toast). The markup toasts are pinned in `17-standby-timer` and `23-clock-stoppage`.

### Line Selection: Wholesale & Auto

Player selection is **always manual** — the coach checks/unchecks players directly. Two one-shot action buttons augment it (there is no persistent "mode" — an earlier Manual/Wholesale/Auto cycling toggle was removed):

- **Wholesale** — clears the active line (blank-checkbox icon).
- **Auto** — fills the *empty* slots up to the field count, **keeping** whoever is already checked, choosing players with the fewest points played in the current game and respecting the gender ratio. If the line is already full it no-ops with a warning toast.

`computeAutoLine(alreadySelected)` does the augment-fill; `clearLineSelection(context)`, `autoFillLineSelection(context)`, and the shared `applyLineSelection(context, players)` implement the actions (all in `game/gameScreen.js`). Two contexts: `'main'` (the Line tab) and `'sub'` (the injury-substitution dialog).

**Where the controls live.** To keep the toolbar uncluttered, **Wholesale** and the **Game/Event** time-stats toggle live in a dedicated **controls header row** inside the player table — built in `updateSelectLineTable`, light-grey banded with a thick bottom border, between the score rows and the player rows. The Wholesale icon sits over the checkbox column (the whole `th.select-line-th-wholesale` cell is tappable), a "Player" label over the names, and the Game/Event toggle over the time column (whole `th.select-line-th-stats` cell tappable). The **Auto** button stays in the toolbar.

- The table is rebuilt on every refresh, so these header clicks are **delegated** on `#panelTableContainer` (matching `.select-line-th-wholesale` / `.select-line-th-stats`), not bound to the cells directly.
- **Sort icons.** A small ▲▼ icon (`.select-line-sort-btn`, `data-sort-key` `name` or `time`) follows the "Player" label and the Game/Event/Total label. The whole Player cell (`th.select-line-th-name`) also sorts by name, since the icon alone is a small target; the time icon has to stay a separate target because the stats cell itself is the Game/Total toggle, so the delegated handler checks the sort icon first. Each icon cycles ascending → descending → the default order (played last point, played any, not played); tapping the other icon starts it at ascending. Time sorts by whatever the time column shows in the current mode (`panelDisplayedTime`), ties by name. The cycle and comparator are pure in `utils/lineRosterSort.js` (unit-tested); the state is a module variable in `game/selectLine.js`, device-local and reset on reload. Rows reorder only on a full table rebuild, not on the per-second time tick.
- Gotcha: the per-second `updateSelectLineTimeCells()` updater is scoped to `tbody .active-time-column` — the header toggle cell also carries `.active-time-column`, and an unscoped query would overwrite it and shift every player's time down a row.

**Auto algorithm:**
1. Determine expected player count and gender ratio from game settings; subtract what's already checked.
2. Sort the remaining roster by points played ascending (fewest first).
3. Fill the gender deficit first (target counts minus already-selected per gender), then top up any remaining slots from whoever's left.

### Combined vs Separate line planning

`game.pendingNextLine.useSeparateLines` (synced, last-writer-wins on `useSeparateLinesAt`) controls how the coach plans lines and what the line-type toggle button flips between:

- **Combined** (default) — one **Next** line (`odLine`) plus an **On Deck** line (`odOnDeckLine`); the toggle flips `od ↔ odOnDeck`.
- **Separate** — distinct **O** and **D** lines; the toggle flips `o ↔ d` (green/red cue). On Deck is Combined-only.

The flag only changes which buckets the UI exposes — `getEffectiveLineForNextPoint` still blends `oLine`/`dLine`/`odLine` by timestamp at point start, so the fielded-line logic below is unchanged. `autoSelectActiveTypeForNextPoint` is clamped so Combined mode never lands on a side-specific bucket the UI can't show.

### Effective Line for the Next Point

The Line tab maintains up to three independent lineups per game — `oLine`, `dLine`, and `odLine` — under `game.pendingNextLine`. When `startNextPoint()` fires, only one of them gets played. The selection rule (in `getEffectiveLineForNextPoint(game)` in `game/gameScreen.js`) is intentionally simple:

1. Determine whether the next point is offense or defense (via `determineStartingPosition()`).
2. Compare the matching typed line's `*ModifiedAt` to `odLineModifiedAt`. The most recently edited non-empty line wins.
3. Fall back to whichever is populated; final fallback is empty `odLine`.

The interesting consequence: a separate O line, once created, persists across points until the OD line is edited *more recently*. Run a separate O line for several offense points without re-touching it, sprinkle in a defense point, run the O line again — all without re-doing the lineup.

`autoSelectActiveTypeForNextPoint()` keeps the visible view in lockstep with the effective line by setting `pendingNextLine.activeType` to match. It runs both at point-end transition (`transitionToBetweenPoints`) and after each `refreshPendingLineFromCloud` poll cycle, so the Active Coach's view follows the Line Coach's edits without any manual toggle. The Start Point button label tags the line type when a separate typed line is in play (`Start Point (O-line)` / `Start Point (D-line)`); the combined OD case stays `Start Point (Offense)` / `Start Point (Defense)`.

Feedback colors (count / gender-ratio warnings) on the Start Point button are computed against the *effective* line, not the visible checkboxes — so even if a coach is browsing a different line at tap time, the feedback hue reflects what would actually start.

### On Deck Line (planning two points ahead)

The Line Coach can prepare the line for the point *after* the next one while the current point is still in progress. This is a single, **side-agnostic** lineup (not a full O/D/OD mirror): `game.pendingNextLine.odOnDeckLine`, paired with `odOnDeckLineModifiedAt`. The motivation: once the next line is set, the Line Coach was otherwise idle and would start points early just to advance the panel.

**Toggle / storage.** On Deck is the second view in **Combined** mode — the line-type toggle flips `od ↔ odOnDeck` (see *Combined vs Separate line planning* above). The `activeType` value `'odOnDeck'` is chosen so the existing `activeType + 'Line'` string-concatenation pattern (used throughout `savePanelSelectionsToPendingNextLine`, `updateSelectLineTable`, `updateSelectLineSubtitle`) resolves to the `odOnDeckLine` bucket with no special-casing.

**Promotion.** In `startNextPoint()` (`game/pointManagement.js`), *after* the effective line for the point being started has been read, a non-empty `odOnDeckLine` is promoted into the next-line bucket: `odLine = [...odOnDeckLine]; odLineModifiedAt = now`, then `odOnDeckLine` is cleared. Promotion is side-agnostic — it always seeds `odLine`, dodging the O/D side-consistency logic entirely; `getEffectiveLineForNextPoint` then resolves the side normally at the following point. Stamping `odLineModifiedAt = now` (a time *during* the just-started point) is load-bearing: it keeps the promoted line from being overwritten by the ending-7 reseed in `transitionToBetweenPoints`, whose reference time is the *previous* point's end. Empty On Deck = no-op; the cleared view re-renders to its empty default for fresh planning.

**Projection column.** In the On Deck view only, `updateSelectLineTable` appends one read-only column: each player's points-played-so-far, `+1` if they're in the *tentative next* set (a dash otherwise, matching the table's points-not-played idiom). The tentative-next set is phase-dependent — `isPointInProgress() ? odLine : getEffectiveLineForNextPoint(game).line` — because the O/D side is genuinely unknown until the in-progress point ends. The column is pure-derived (recomputed each render, no stored projection state). Its header is colored by the on-deck point's gender ratio via `getGenderRatioForPoint(game, game.points.length + 1)` — deterministic because the alternation schedule doesn't depend on who wins.

**Two guards** keep the new view from leaking into the next-line logic:
- `getEffectiveLineForNextPoint` treats a `lineCoachViewing` value of `'odOnDeck'` as "no Next-line view preference" (Priority 1 is skipped) — an On Deck view must never resolve into a Next bucket.
- `autoSelectActiveTypeForNextPoint` returns early when `activeType === 'odOnDeck'`, so a coach planning On Deck isn't yanked back to the Next view when a point ends.

**Sync.** `odOnDeckLine` merges per-axis by `odOnDeckLineModifiedAt`, exactly like the O/D/OD lines: added to `_LINE_KEYS` in `merge_pending_next_line` (`breakside_server/storage/game_storage.py`), to both client read-merge sites in `store/sync.js`, and to `serializeGame`/`deserializeGame` in `store/storage.js`. (`activeType` itself stays local-only, as before.)

### Lineup Ready Signal

Multi-coach coordination ping. The Line Coach taps a button on the Line tab to signal the Active Coach that the next line is set. Implementation:

- `game.pendingNextLine.lineupReadyAt` (ms timestamp) and `lineupReadyBy` (display name) — written by the Line Coach, persisted via `serializeGame` (in `store/storage.js`) so they cross the sync boundary.
- The Active Coach's existing 3-second pendingLine refresh diffs the timestamp pre/post-merge. New + recent (<60s) → toast `<Coach> says lineup ready`.
- Visible state machine, shared between both coaches:
  - **Active** (Line Coach, no ping yet this window): blue button, label `Lineup Ready`, tap sends.
  - **Sent**: green button/badge, label `✓ Lineup Ready`. Both coaches see it.
  - **Pending** (Active Coach view, awaiting ping): desaturated-blue read-only badge, label `Lineup Pending`.
  - **Disabled**: solo coach, point in progress, no peer, etc. — desaturated-blue, tap surfaces a reason toast.
- Staleness gate: a `lineupReadyAt` from before the most recent `point.startTimestamp` is treated as leftover from a prior between-points window, not the current one. This is also how the field gets implicitly "cleared" cross-device — `startNextPoint` sets the local copy to null, but the staleness check is what makes the UI actually reset.

The ping is **not** a commit gate. Lineup edits sync continuously through `savePanelSelectionsToPendingNextLine` → `saveAllTeamsData()` → server, regardless of whether the Lineup Ready ping has been sent.

### Multi-Coach Connection Recovery

Three layers, in order from least to most invasive:

1. **Server-side role timeout = 120s** (`STALE_TIMEOUT_SECONDS` in `breakside_server/storage/controller_storage.py`, override via `BREAKSIDE_STALE_TIMEOUT` env var). Mobile browsers aggressively throttle/freeze setInterval when the page is hidden, so a coach pocketing their phone for ~half a minute would lose their roles; 120s gives a more forgiving grace window. Genuine disconnects still free the role eventually.
2. **Wake-handler fallback** (`document.addEventListener('visibilitychange', ...)` in `game/controllerState.js`). If polling was running before the sleep, immediately re-pings + retries to re-claim any expired roles. New: if `currentGameIdForPolling` is null but `currentGame()` exists (PWA reload from background that didn't restart polling), it now restarts polling from the in-memory game id.
3. **Manual "Rejoin Game" menu item** (in the in-game hamburger menu). Visible only when controller polling is not active. Tapping it walks `currentGame()` → `teams[].games` (any game without `gameEndTimestamp`) to find the in-progress game and calls `startControllerPolling(gameId)`. Toast: `"Reconnected — tap a role button to reclaim it"`. The fallback path covers cases where the wake handler couldn't fire (e.g. user opened the menu without a sleep/wake cycle).

### In-Game Tab System

The in-game UI is organized into six tabs, switched via a segmented control in the orange header:

- **Simple** — The legacy Key Play–driven Play-by-Play panel only, full-screen. Streamlined buttons (We Score / They Score / Key Play / Undo / Sub / Events / More) plus the Key Play modal for granular event entry.
- **Full** — The new every-event-entry panel (`playByPlay/fullPbp.js`), full-screen. Player rows + per-row contextual action buttons (drop / score / throwaway / break / block / interception / …, and Drops Pull / Catches Pull / Picks Up while an offensive point's pull is unreceived — see *Point clock and the first touch* below), a horizontal modifier-flag chip strip below, a bottom-row "They turnover / Events / They score" action set in D-mode, and a flex-sized mini event log at the bottom. See **docs/full-pbp-requirements.md** for the full design and **Full PBP integration** below for the runtime architecture.
- **Line** — Select Next Line panel only, full-screen (the O/D toggle switches the single panel between combined, O, D, and On Deck views).
- **Log** — Game Log (Follow) panel only, full-screen.
- **All** — The full vertical panel stack with drag-to-resize (see next section). The advanced layout. Uses Simple PBP — the Full PBP layout is excluded from All-view because its custom-shaped panel doesn't compose well with the drag-to-resize stack.

The segmented control DOM lives in `createHeaderPanel()` (`game/gameScreenPanels.js`); switching logic and persistence live in `panelSystem.js` (`switchTab()`, `applyTabState()`, `updateSegmentedSlider()`); the rules for which tab to show when are pure, in `utils/gameTabPolicy.js` (unit-tested in `tests/unit/gameTabPolicy.test.mjs`). Two facts persist per device in `localStorage`:

- `breakside_active_tab` — the tab the coach is on. Every game entry re-reads it (`loadActiveTab()`), so a reload mid-point comes back to it.
- `breakside_last_pbp_tab` — the **tracking-tab preference**: the last tab events were tracked from, one of `simple` / `full` / `field` / `all` (All counts because it shows the PBP and Line panels together). Written on every pick of a tracking tab, and absent until the coach has ever picked one.

**Which tab, when** (`gameTabPolicy.launchTab` / `trackingTabAtPointStart`):

- **A game opens on the Line tab** — from the team list, Start Game, Continue Game or a scrimmage (`enterGameScreen()` → `showGameScreen({ launch: true })`, the default) — whatever tab was active last: the first thing a coach does is pick the line. A game re-opened mid-point (a reload during a point) comes back on the tab it was left on. A viewer keeps their last tab, defaulting to All, which for a viewer is the log-only layout. The point transitions (`startNextPoint`, `moveToNextPoint`) and the returns from Team Settings and the roster pass `{ launch: false }` and keep the tab.
- **Start Point leaves the Line tab for the tracking preference** (`switchToTrackingTab()`). With no preference yet — a coach's first point ever on this device — it goes to **Simple** and shows the `first-tracking-tab` hint (`ui/hints.js`, so *Hide all hints* suppresses it) pointing at the Full and Field tabs. The switch records Simple as the preference like any other pick, so the hint shows once and a coach who stays on Simple keeps starting there; a coach who then picks Full starts every later point on Full.

**Single-tab mode** sets the visible panel's class to `tab-fullscreen`, which hides its title bar and applies `flex: 1 1 auto` so it fills the viewport. All other content panels get `hidden`. **All mode** removes the class and re-applies saved panel states via `applyAllPanelStates()`, restoring drag heights.

`updatePanelsForRole()` re-applies the tab state at the end so role-based visibility (e.g. viewer mode hiding play/line panels) doesn't leak into single-tab mode. `enterSplitMode`/`exitSplitMode` adjust `selectLine` vs `selectOLine`/`selectDLine` visibility independently of the tab state, and the Line tab routes to whichever panels are appropriate.

### Panel Drag-to-Resize System

The in-game UI is a vertical stack of panels managed by `ui/panelSystem.js`. Panels are resized by dragging their title bars. The last panel (Follow/Game Log) is flex-fill and absorbs remaining space. This system is active in the **All** tab; in the other tabs, drag handles are hidden and a single panel fills the viewport.

**Layout model:** Panels `P[0], P[1], …, P[N-1]` are stacked vertically. Each has a title bar (~36px) at its top edge and a content area below. Each has a `minHeight` (title-bar-only for most; larger for PBP and Follow). Title bar position of panel `i` equals the sum of heights of panels `0` through `i-1`.

**Drag algorithm — `moveTitleBar(i, delta)`:** A recursive function that moves title bar `i` by `delta` pixels. Moving down grows the panel above and shrinks the panel below. When the panel being shrunk hits its `minHeight`, the function recurses to push the next neighbor in the same direction (cascading). Title bar 0 is pinned (never moves). Follow (last panel) absorbs freely with no title bar below to push.

```
moveTitleBar(i, delta):
    if delta > 0 (moving down):
        canShrink = height[i] - minHeight[i]
        if canShrink < delta and not last panel:
            pushed = moveTitleBar(i + 1, delta - canShrink)  // cascade
            canShrink += pushed
        actual = min(delta, canShrink)
        height[i-1] += actual    // panel above grows
        height[i]   -= actual    // panel below shrinks

    if delta < 0 (moving up):
        canShrink = height[i-1] - minHeight[i-1]
        if canShrink < |delta| and i-1 > 0:
            pushed = moveTitleBar(i - 1, delta + canShrink)  // cascade
            canShrink += |pushed|
        actual = max(delta, -canShrink)
        height[i-1] += actual    // panel above shrinks
        height[i]   -= actual    // panel below grows
```

**Two drag modes** (toggled in Settings):

- **Spring-back (default):** Each frame resets heights to their start-of-drag values and applies the absolute delta from the drag start position. When the finger reverses, all panels spring back to their original sizes.
- **Physical:** Each frame applies an incremental delta from the previous frame's position. Pushed panels stay where they are because nothing asks them to move back — the recursion only pushes, never pulls.

**Line type toggle:** The O/D button on the Select Next Line toolbar cycles through four modes: `od` → `o` → `d` → `odOnDeck` → `od`. Each mode manages a separate player selection stored in `pendingNextLine` (`odLine`, `oLine`, `dLine`, `odOnDeckLine`). When a point ends, `selectAppropriateLineAtPointEnd()` (→ `autoSelectActiveTypeForNextPoint()`) decides which view to show next:
- If the coach was in combined `od` view, it stays in `od` (sticky preference).
- If in `o` or `d` view, auto-switches to `o` or `d` based on who scored (team scored → defense next, opponent scored → offense next).
- If in `odOnDeck` view, it stays there (the coach is planning two points ahead; don't interrupt — see *On Deck Line* above).

### Full PBP integration

The "Full" tab (`playByPlay/fullPbp.js`) is a self-contained panel that subscribes to `narrationEventBus` and writes events through the same code paths the manual Key Play flow and AI narration use — `ensurePossessionExists`, stat updates, `logEvent`, `updateScore` / `moveToNextPoint`, `saveAllTeamsData`. There's no separate Full-PBP data model.

Key runtime properties:

- **State reconstruction.** Every `render()` call walks the current point's possessions and derives `(mode, holder)` from the most recent event, rather than storing UI state. Drop a Simple Mode event mid-stream, undo via the global Undo, or have narration finalize a slow-pass — the Full panel reflects the new truth on the next render.
- **Inferred events.** A boolean `inferred_flag` on the base `Event` class (default `false`) is set on synthetic events created by the Full panel's O/D pill toggle (Turnover / Defense{unforcedError}). Surfaces as `(inferred)` prefix in `summarize()` output. Tap the pill twice in a row with no events between → second tap retracts the inferred event rather than stacking another one.
- **Bus integration.** Full PBP publishes `eventAdded` (source `'manual'`), `eventAmended` (modifier-chip toggles), and `eventRetracted` (Undo, pill-toggle retraction) so other subscribers (transcript display, future ultra-compact log) see all manual edits the same way they see narration events.
- **Layout.** Player rows fill the panel's full width; modifier chips live in a horizontal strip below the rows; a bottom action row holds `[They turnover] [⚙ Events] [They score]` in D-mode and just `[⚙ Events]` centered in O-mode; a mini event log fills whatever vertical slack remains. Density is governed by a small set of CSS knobs flipped between "roomy" (default, build-207 values) and "compact" (build-206 values) by an inline icon button in the Full PBP header; the choice is persisted per-device in localStorage (`breakside_full_pbp_density`, see `playByPlay/fullPbp.js`) and applied as a `density-compact` class on `.panel-playByPlayFull`.
- **Score auto-tab-switch.** `moveToNextPoint()` (in `game/pointManagement.js`) auto-switches to the **Line** tab for whoever picks the next line — the Line Coach, or a solo coach (no second coach seen this session, the same "no role enforcement" rule as `canEditPlayByPlay`, so the switch does not wait on the roles landing from the server or on being online) — regardless of which PBP mode (Simple, Full, narration) triggered the score, and never for a viewer or from the All tab. Conversely, `startNextPoint()` auto-switches from the Line tab back to the user's tracking-tab preference (Simple with a hint on the first point ever; see *In-Game Tab System*) — so a solo coach round-trips Simple/Full → Line → Simple/Full automatically.

Full design + decision history: **docs/full-pbp-requirements.md**.

### Field PBP spatial coordinate frame

The "Field" tab (`playByPlay/fieldPbp.js`) is a spatial event-entry surface: the
coach taps a drawn field to record *where* each throw / catch / turnover / block
/ pull happened. It writes the same `Throw` / `Turnover` / `Defense` / `Pull`
events as the other tabs (through `pbpPossession`), but each event also stores a
`from` / `to` location.

Stored locations use a **normalized, size-independent field frame** — an `{x, y}`
pair on each event's `from` / `to`:

- **`x` = progress toward the attacking endzone.** `x = 0` at the **defending**
  endzone (goal) line, `x = 1` at the **attacking** endzone (goal) line. `x < 0`
  is inside the defending endzone; `x > 1` is inside the attacking endzone.
- **`y` = across the field.** `y = 0` at the **home** sideline, `y = 1` at the
  **away** sideline.

Why normalized rather than yards: the frame is deliberately decoupled from the
endzone-depth setting and from yards/meters, so it works unchanged for short
fields (4v4/5v5/middle-school) and **a change to the endzone-depth setting only
re-scales the on-screen endzone margins — it never moves a stored point relative
to the playing field.** (This supersedes an earlier "canonical yards keyed off
endzone depth" frame, which re-scaled past games when the depth setting changed.)

At render time the normalized `{x, y}` is scaled to the on-screen field — whose
length *includes* the depth-dependent endzones — by the yard-based `pct()` /
`toField()` helpers; `toNorm()` / `fromNorm()` in `fieldRender.js` are the only
bridge between the two frames. The two display flips (`flipAD` = attack
direction, which auto-alternates per point; `flipHA` = which sideline is home)
are **render-time only** — stored `{x, y}` never change, so re-opening a game or
flipping orientation never moves a recorded event. The canonical convention lives
in the `playByPlay/fieldRender.js` file header; keep the two in sync.

**Renderer split.** The drawing code lives in `playByPlay/fieldRender.js`
(extracted 2026-09 for the replay viewer, docs/replay-viewer-plan.md § 5):
geometry, `toNorm`/`fromNorm`, `pct`/`toField`/`clampLoc`/`inAttackEZ`, the
static pitch layers, the located-event layer (arrows / markers / disc),
possession segmentation and the fade cohorts (**per instance** —
`createFadeTracker()`, so two fields on screen never share a boundary), and
`chipHTML`. Every render function takes an explicit
`view = { o, flipAD, flipHA }` (orientation + the *effective* flips) rather
than reading the Field tab's private state. `fieldPbp.js` keeps the
interactive surface — entry state, gestures, pull stopwatch, pickers,
orientation, flip persistence — and passes its view in. The renderer also
offers an optional **actor layer** (`actorLayerHTML` / `applyActorPositions`):
player icons at reconstructed positions, animated by CSS transitions on
`left`/`top` whose duration is the per-render `--fp-dur` custom property
(CSS in `fieldPbp.css`, "Actor layer"); the Field tab does not render it.
Unit tests: `tests/unit/fieldRender.test.mjs`.

### Event timestamps (`Event.at`, `Possession.startedAt`)

Every PBP event carries `at` — epoch ms of when it was recorded — and every
possession carries `startedAt`. Both were added 2026-09 for the replay viewer
(docs/replay-viewer-plan.md); nothing else reads them yet.

- `Possession.addEvent()` is the chokepoint and stamps `at` via `stampEvent()`
  (idempotent: an event that already has `at` keeps it, which is the hook for a
  future narration path that supplies transcript-relative timing). The
  bypasses — the pull dialog's `events.unshift(pull)` and the `Other`
  events (timeout, halftime, injury sub, lineup correction, force-swap) that
  `game/gameScreenEvents.js` pushes directly — call `stampEvent` themselves;
  any new bypass must too.
- `Possession` stamps `startedAt` in its constructor, since possessions are
  created on their first recorded event or on a They-turnover/They-score tap,
  which *is* the possession change. `deserializePointsFromServer` overwrites
  it with the stored value, **`null` for legacy data** — a legacy possession
  must never inherit the load time.
- **Never synthesize a timestamp** for data recorded before this existed. A
  consumer that finds `at === null` treats the event as untimed (the replay
  plays it "play after play"). `serializeEvent` diffs against a default
  instance, so an unstamped event simply has no `at` key on the wire.
- `Point.startTimestamp` is *not* a substitute: it doubles as the running-timer
  segment marker and is nulled on every pause.

Round-trip tests: `tests/unit/eventTimestamps.test.mjs` (client) and
`test_event_timestamps_survive_sync_round_trip` in
`breakside_server/test_api.py` (server passes both fields through untouched).

### Point clock and the first touch (`Point.clockPending`, `Pickup`)

`Point.startTimestamp` is the point clock's running-segment marker and `totalPointTime` its banked play time (game/gameTimer.js). On an offensive point the pull is still in the air at Start Point, so the Full and Field tabs **arm** the clock instead of starting it (`point.clockPending = true`, no `startTimestamp`) and the first recorded touch starts it. Point time, and therefore per-player playing time, then measures actual play. The rules and the pure helpers are in `store/pointClock.js` (a leaf module, like the zombie normalizer, so game/, playByPlay/ and narration/ share it without cycles).

- **The first touch** is any `Throw` / `Turnover` / `Defense` / `Pull` / `Pickup` appended through `pbpPossession.create*` or the narration engine (`startPointClock`). `Other` / `Violation` never start the clock. Simple mode has no pickup tap, so an offensive point started with the Simple (or All) tab as the recording surface starts its clock at Start Point as before (`clockWaitsForFirstTouch`; the surface is `getCurrentMode()` at Start Point, which already maps the Line tab to the last PBP tab). An offensive point armed on Full / Field that the coach then carries to the Simple or All tab starts its clock on arrival (`startPointClockOnSurface`, called from `switchTab` on the device that may record play-by-play), so the line still banks its time; a clock a pickup already started is left alone, passing through Line / Log changes nothing, and a defensive point keeps waiting for its pull. A **defensive point** is armed on every surface and starts on the pull: at the stopwatch's release tap when the coach timed the hang (the pull dialog and the Field tab note `Date.now()` at that tap; `createPull` takes it as `thrownAt`, `startPointClock` as the Date), else when the pull is recorded (Proceed, or the Field tab's landing / Brick tap), else when the dialog is dismissed (X, tap outside, a narrated pull closing it) or the in-field flow abandoned (Undo before anything is entered) — the pull was thrown either way.
- **Pull reception** — `awaitingPull(point)`, an offensive point with no touch yet — is what the Full tab's per-row *Drops Pull / Catches Pull / Picks Up* buttons and the Field tab's *Drops Pull / Catches Pull* action buttons key off. *Catches Pull* and *Picks Up* (and a plain name tap on Full, or a chip tap / drag / field-first pick on Field) write a **`Pickup`** event — the player in `receiver` so every player-reference pipeline (serialization, hydration, erasure, id backfill, lineup correction) covers it, `pullCatch_flag`, optional `to` — which `pbpPossession.reconstructState` reads as "offense, holder = receiver". *Drops Pull* writes a `Turnover{drop}` with **no thrower**: every entry path (Simple, Full, Field, narration) credits Unknown Player for a teammate's throw it cannot attribute, so a null thrower is unambiguous (`Turnover.isPullDrop()`, summarized "X drops the pull"), and `createTurnover` only writes one for `pullDrop: true`. After a block, stall or opponent unforced error — anything but an interception, whose defender already holds — the first name/chip tap likewise writes a `Pickup` into the new offensive possession (2026-09-26), so the holder always derives from the event stream and neither tab keeps holder state of its own.
- **Persistence.** `clockPending` is serialized only while true and synced like any point field, so a reload or the Line Coach's device still sees the point in progress (`isPointInProgress` checks it) with the header chip at 0:00 in the `timer-pending` style. The pause button shows a play icon and starts the clock by hand — the escape hatch when a point started from Full/Field is then recorded in Simple mode. The zombie normalizer clears the flag on concluded and non-last points; `updateScore` clears it, so a point scored with the clock still armed simply ends untimed.
- **Undo.** Undoing the first touch re-arms the clock on those surfaces and drops the time since the mistaken tap (`rearmPointClockIfUntouched`, called from `undoEvent`). The point itself survives: `undoLogic` used to remove a point whose only possession emptied, which for the new flow would have meant a mis-tapped pickup costs the point start, so an offensive point is now kept in that case (its empty state is "pull not yet received"); a defensive point whose lone pull is undone is still removed. Backing out an empty point remains the Undo double-tap.
- **Consumers of the new type.** `deserializeEvent` / `hydrateEvent` know it (an older client cannot load a game containing a `Pickup`; beta compatibility rules apply), the replay engine places a located Pickup's receiver as holder with the disc at the spot, the Field renderer draws a `pickup` marker, and `eventAmend.throwerChainConflict` treats the Pickup as the source of the first throw's holder. **Stats** (`utils/statAccumulator.js`) count a `pullCatch_flag` Pickup as a *pull catch* and a thrower-less drop as a *pull drop* for the receiver: the dropped pull stays inside Drops and TOs (it is one, and TAs + Drops = TOs still holds), the pair surfaces at the Full level as *Pull catches* / *Pull drops* (§ Stats Columns), and a pick-up off the ground counts nothing. **The replay editor** edits a Pickup like any play: receiver chip, *Move receiver* (the catch / pick-up spot, cascading into the first release) and the *caught the pull* flag, offered only for the pull reception (`eventAmend.isPullReception`, the first touch of an offensive point) since a mid-point pick-up is never a catch; a receiver change chains into the first throw's thrower exactly as a pass's would (retarget / bridge). The Full tab's modifier strip still skips a Pickup (`findLastEditableEvent`), so a mis-tapped *Picks Up* / *Catches Pull* is corrected by Undo or in the Log tab.

Tests: `tests/unit/pointClock.test.mjs`, plus the Pickup cases in the `hydrateEvent`, `replayEngine` and `pointTimerNormalizer` tests.

#### Stoppages (`Point.clockStopped`, the "Clock stopped" toast)

A stoppage mid-point — a **timeout** (ours, theirs or neither), an **injury sub**, or the header **pause button** (the manual stop for anything with no event of its own: an injury with no sub, an opponent's injury, weather, a long call) — stops the clock (`stopPointClock`): the running segment is banked, `startTimestamp` is nulled, `lastPauseTime` keeps the moment of the stop and `clockStopped` names the reason (`'timeout' | 'injury' | 'manual'`). The **next recorded play** restarts it: any touch event appended through `pbpPossession.create*` or the narration engine (`touchPointClock`, which starts an armed clock or restarts a stopped one), the toast's *Restart clock* button, or the pause button (a play icon while stopped). The stoppage itself is not play: the header chip, per-player playing time, the Review *Minutes* column and the export all read `totalPointTime` and exclude it.

- **Stopped is persisted point state**, like armed: `clockStopped` is serialized while set and synced like any point field, so a reload or the Line Coach's device shows the frozen chip (`isPointInProgress` counts it as in progress), and the zombie normalizer clears it on concluded and non-last points. The old in-memory pause flag is gone with it; `getPlayerGameTime` now adds the banked segments *and* the running one for the point in progress, which the pause button had been losing.
- **Rules.** A stop is a no-op unless the clock is running: a timeout before the first touch leaves an armed clock armed (the first touch starts it after the stoppage), a stop on top of a stop keeps the first one's moment and reason, and a between-points timeout touches nothing. **An injury sub's stoppage begins when the coach opens the Sub dialog** (the Sub button, or Injury Sub in Game Events), not when the sub is confirmed: `showSubPlayersModal` stops the clock, the toast holds off while the dialog is up and then shows the time since that moment, the sub event's play clock is that moment, and cancelling the dialog leaves the clock stopped (the stoppage was real; the next play or the toast restarts it). A lineup correction neither stops nor restarts. A score with the clock still stopped (Simple mode: timeout, then We Score) banks nothing more and `updateScore` clears the flag; a cancelled score attribution leaves the stoppage and its toast in place. **Undo** of the timeout or injury sub that stopped the clock resumes it *from the stop moment* (`resumePointClockFromStop`, reason-matched: undoing a timeout recorded on top of a manual stop leaves the manual stop), so a mis-tap costs no time; undoing a play leaves a running clock running.
- **The toast** (`game/clockStoppedToast.js`) — "Clock stopped — timeout · 1:23", a live *stopped for* counter, "Restarts on the next play you record", and a *Restart clock* pill — never expires on its own. It is **reconciled from point state** rather than shown and hidden by the call sites: `refreshClockStoppedToast` runs on every 1 s chip repaint (`updateTimerDisplay`, which the play recorders call through the window survivor after a touch), after the stop hooks, and on the standby screen's change event. That is what carries it across a reload, a sync refresh that replaces `game.points`, and standby: toasts sit above the black overlay, so this one hides while standby is up (lit pixels, and a Restart button tappable in the dark) and is rebuilt as the overlay starts to leave. Dismissing it (×, swipe) leaves the clock stopped and stays quiet for *that* stop; the next stop shows it again. Only a device that can record play-by-play shows it (`canEditPlayByPlay`: solo, or the Active Coach); the Line Coach sees the frozen chip.
- **Where the next play may be far away.** In Simple mode the only plays are scores and key plays, and on a defensive point in Full / Field the opponent's throws are not recorded, so after a timeout the clock can stay stopped well after play resumes. The counter on the toast is the reminder; the coach taps *Restart clock*. Chosen over an automatic restart after the rulebook's timeout length (2026-10-05).
- **Split by the sub** (`store/pointPlayTime.js`, a pure leaf). An injury sub also apportions the point's play time: `confirmSubstitution` stops the clock first and then writes the banked play time onto the sub event as `playTimeAtSub` (ms of `totalPointTime` — the play clock at the sub, not the wall clock, so stoppages before and including the sub's own are already out), beside the `playersBefore` snapshot undo already used. `rosterSegments(point, totalMs)` splits the point into stretches, each with its line (the snapshot before each sub, `point.players` after the last), and `playTimeFor(point, totalMs, onList)` sums a player's stretches: the outgoing player is credited up to the sub, the incoming one from it on, a player who goes out and comes back both. All three consumers read it with their own line matcher — `getPlayerGameTime` (the live Select Line cells and the Auto line, passing banked-plus-running for the point in progress), `game/pointStats.js` (the per-player live counters, apply and revert alike; a membership without `onList` still credits the whole point), and `statAccumulator` (Review, export, share viewers), which now also counts **everyone on the field at any moment** as having played the point (`everyoneOn`: points played and +/- for a subbed-out player, as the live counters always did; before, the accumulator credited only the post-sub line). A sub recorded before `playTimeAtSub` existed cannot be placed on the clock: that point is one stretch whose line is `players ∪ substitutedOutPlayers`, each credited in full.

Tests: the stoppage cases in `tests/unit/pointClock.test.mjs`, `pointTimerNormalizer.test.mjs` (a stopped last point survives) and `eventTimestamps.test.mjs` (round trip); `tests/unit/pointPlayTime.test.mjs` (segments, the legacy fallback, the live counters and the accumulator); `tests/scenarios/23-clock-stoppage.spec.ts` end to end (timeout → toast → throw restarts; pause button; dismiss; standby hide and rebuild; undo resumes from the stop; an injury sub stamps the play clock).

### Undo (`game/undoLogic.js`, `gameLogic.undoEvent` / `undoToLogEntry`)

Undo is one pure decision tree, `applyUndoToGame`, that undoes the **last thing recorded on the latest point** and reverts whatever live counters that thing incremented (the thrower's completion, the goal and assist, the per-player point counters through `game/pointStats.js`, the game score); `gameLogic.undoEvent` runs it once and does the screen work its result prescribes. Branches, in order: **0** a between-points event (a timeout, halftime, switch sides or swap recorded after the score, flagged `betweenPoints`) is popped on its own, score untouched — before 2026-10 this case fell through to branch 1, so Undo after a between-points timeout reverted the *score* and left the timeout on the reopened point, and an undone halftime kept flipping the pull side; **1** a scored point whose last event is not a scoring play (a "They Score", a skipped attribution) has its score reverted, and is removed outright when it has no possessions at all; **2** the last event is popped, the score reverted if it was the scoring play, an emptied possession dropped — and an offensive point whose first touch was undone is *kept* (its empty state is "pull not yet received", § Point clock), where a defensive point whose lone pull is undone goes; **3** an empty possession is popped, removing the point when it was the last one. Undoing a halftime takes the Field tab's end swap back with it (`revertPeriodBreakDisplay`).

**Every Undo button is live between points** — the Simple panel's sits in the action row, and the Full and Field tabs keep theirs — so a single tap after a score reopens the finished point. Since 2026-10 that first tap only warns ("Point 4 is over — tap Undo again to reopen it"); a second within 4 s goes ahead, the same double-tap guard as backing out an empty point or deleting a game. A between-points event on top of the score is undone on the first tap: it is just the last thing recorded.

**Press and hold a Log line: it stays, everything after it goes.** The coach presses the last line they know was right (Dave, 2026-11-07 — pointing at the mistake read as natural to the author and wrong on the sideline). Every rendered log line carries its entry index (`buildGameLogEntries`), and `undoLogic.targetAfterEntry` turns the entry into the *target*, the first thing after it: for an event line the next event of its possession, else the next possession, else — a finished point whose score is not this play — the score (the point reopens with its plays kept), else the next point; a scoring play keeps its score, since popping the play is what reverts it, so the next point is the target; a possession delimiter targets its first play; a roster or pull line the point's first possession; a score line or the period note the first between-points event, else the next point. Headers are not part of the game, and the last line has nothing after it (a toast says so). The **Log tab's footer** carries the single-step Undo (the Line tab's button and handler, `#logUndoBtn`) with the hold gesture spelled out beside it; it is hidden for a viewer. `undoToTarget` then **loops the single step** until the target position no longer exists, so each step is one the coach could have taken by hand and the live counters come out exactly as a hand-chained Undo would leave them; the one thing the loop adds is backing out a started-but-empty point on its own (the interactive double-tap, covered here by the confirm). The confirm text comes from `describeUndoTo`, the same loop run on a throwaway clone (`cloneForSimulation`: events keep their prototypes for the `instanceof` checks, their player references become scratch objects): "Undo the 3 events after this line? Point 1 is reopened and point 2 is removed." It is asked in a dialog of the Game Events family (`gameScreenSync.showUndoToHereDialog`: the question, a *Don't ask again* box, Undo / Cancel; × and a backdrop tap cancel; nothing in it is selectable, since it opens under a finger that is still held and the iOS callout was landing on Cancel). The box writes `undo.confirmUndoToHere` false and a toast says where it is turned back on, Advanced Settings → Undo — the one gesture that can take a lot in one go is also the one a practised coach may want no dialog in the way of, so it is their call, per device. `gameLogic.undoToLogEntry` reconciles the screen once at the end: a **reopened point** is live with its **clock stopped** (`stopPointClock(point, 'manual')`, the usual Restart toast — the coach is fixing history, and the wall time since the score is not play; the next recorded play restarts it); a target inside the live point follows the single-step clock rules (re-arm on an undone first touch, resume from an undone stoppage); **reopening a point from the Line tab**, by either the batch or the Undo button's second tap, returns to the recording surface the way Start Point does (`switchToTrackingTab`, a no-op off the Line tab — from the Log tab the coach stays with the result and the Redo toast); a **removed point** leaves the game between points through `moveToNextPoint` with **that point's line seeded as Next** (`seedPendingLine`, stamped now so the point-end reseed leaves it alone — the line was probably right and a play was wrong). One `eventRetracted` and a `pointChanged` go out on the bus so the Full and Field tabs repaint; other devices follow on their next refresh, which replaces the points array wholesale.

The gesture (`ui/longPress.js`, delegated on the log container since the lines are rebuilt by innerHTML on every update; 450 ms, cancelled by a move, the trailing click swallowed in the capture phase so the replay view's tap-to-seek never sees it) is gated at press time in `gameScreenSync.onLogLineLongPress`: play-by-play control (`canEditPlayByPlay` — a viewer and a Line Coach get nothing or the usual toast), a game still in progress, and **the mic not recording** (the narration engine holds references into the possessions the batch would remove; read off the mic button's phase class, as the standby timer does). Not undoable from here: End Game, and anything on the Review screen.

**Redo.** The toast after the batch ("Undid 4 events — point 1 reopened") lasts 8 s, twice the usual, and carries a large yellow **Redo events** button (`toast-action-prominent`; `showControllerToast`'s actions take a `className`). `gameLogic.redoUndoToHere` puts back a snapshot taken before the batch — the game as `serializeGame` writes it (points, score, the pending line) rebuilt through `deserializePointsFromServer`, plus every numeric counter on the roster's Player objects, which is everything the loop can touch — then reconciles the screen the same way the undo did (a live point: score, panels, countdown; else `moveToNextPoint`, with the pending line restored over its reseed) and re-applies any undone halftime's end swap. It is offered only while the game still reads as the batch left it: a **fingerprint** (score; per point the winner, pending conversion and per-possession event counts) taken right after the undo must match, so a Redo after the coach has recorded something new is refused with a toast rather than clobbering the new plays. One snapshot is kept, for the current game; a single Undo does not take one (its own double-tap guards are enough, and nothing it does is large).

Tests: `tests/unit/undoLogic.test.mjs` (branch 0; the loop across two points, a roster-line target, a "They Score" target, an empty point in the way, the live point's first touch; the description leaves the game untouched and agrees with the real run); `tests/scenarios/26-undo-across-points.spec.ts` end to end (between-points timeout undone first, the warn-then-reopen double tap, press-and-hold with the dialog's text (the pressed line kept), a reopened point's stopped clock and replay, the Log footer's Undo, the Line tab's Undo returning to the recording tab, the last line's nothing-after toast, Cancel / × / backdrop leaving the game alone, a roster line removing a point and seeding Next, a header line doing nothing, Redo putting points / score / counters / pending line back and refusing once something new is recorded, *Don't ask again* skipping the dialog and the setting turning it back on).

### Replay viewer (Log tab field playback)

The Log tab (and the post-game summary) mounts a field diagram + transport bar
above the game log for any game that has located events. Design and decisions:
docs/replay-viewer-plan.md; interaction spec: mockups/replay-viewer/index.html.

Layers, bottom-up (all under `playByPlay/`):

- **`replayEngine.js`** (pure leaf, node-tested) — takes a game-shaped object,
  builds `entries` via `buildGameLogEntries` (one log line = one playhead
  position), derives `fieldStateAt(i)` (who is where, disc, holder, arrows —
  from located events only), and `delayBefore(i, lastAnimMs)`: live → the
  animation floor; play-after-play *or an untimed neighbour* → hold; else
  `min(Δat, cap)/speed` with the within-point / between-point caps (0 = Off).
  Timing is never synthesized (see § Event timestamps).
- **`replayController.js`** (DOM-free, mock-timer-tested) — the clock:
  play/pause/seek/step, speeds incl. `'live'` (follow the tail; `refresh()`
  animates new entries or counts them as unseen; any seek back drops to 1×),
  undo clamping, and the narration hook — `'entry'` listeners may return a
  promise that play-after-play waits on (bounded by a ceiling), with
  `saidSoFar` for the commentator's prompt.
- **`fieldRender.js`** — the Field tab's pitch, shared (see § Field PBP
  spatial coordinate frame). The replay uses the static + event layers, a
  per-instance fade tracker, and the actor layer.
- **`replayView.js`** — the only DOM code: the pitch with an Offense/Defense
  badge (+ a persistent gliding disc; the event layer's own disc is hidden by
  `replayView.css`; actor labels fade with the event that placed them, via
  `eventLayerHTML`'s `visibility` out-param), transport bar (⏮ ▶ ⏭ ·
  Live/1×/2×/4×/Speedy · ⟳), per-point timeline (widths ∝ point duration,
  drag to scrub), and the log wiring (`data-entry` lines get `rv-cur`/`rv-future`;
  tap = seek). Mounted by `game/gameScreenSync.js` (lazily, when the log
  renders; live games start in Live) and `teams/gameSummary.js` (stored
  games, Live disabled). Late-bound from `ui/panelSystem.js` via
  `window.replayView` for tab shown/hidden and screen exit. A game with no
  field positions anywhere mounts nothing by default (plan Decision 5: the
  in-game Log tab looks as it always did); the Review screen passes
  `mountWithoutLocations` and gets the transport, timeline and narrator with
  the pitch, its "no field positions" banner and the rotate button hidden
  (`rv-nolocs`), since most games are tracked in Simple / Full mode and the
  log player is worth having without a pitch.
- **`replayNarrator.js`** — the 🔊 toggle on the transport and the voice behind
  it (plan § 9's commentator hook, first subscriber to `entry`). Browser
  speech synthesis, no backend: `phraseEntry()` is a pure layer that turns a
  log entry into a commentator's sentence from the event's own flags ("Block
  by Bob!", "Bob dumps it to Cara", "Us lead, 3 to 2", "Point 4. On the
  line: …") and silences headers and possession delimiters; the mount keeps
  its own queue — Speedy returns a hold so the next play waits for the
  sentence, 2×/4× keep only the newest line, 1×/Live hold a few lines and
  drop intermediate plays (never scores) when a sync lands several entries at
  once; seek, step back, pause and tab-hide cancel. Safari refuses speech
  before the page's first tap, so an utterance that never starts is parked
  and retried on the next pointerdown. A ⚙ beside the toggle (shown while
  narration is on) opens a menu under the transport with two settings:
  **voice** — `replay.voice` = `male` (Daniel, en-GB), `female` (Samantha,
  en-US, the default) or `robot` (Zarvox), Apple's names, resolved by
  `resolveVoice()` with fallbacks by comparable name (Guy / Aria on Edge),
  then by language (en-GB / en-US on Android's unnamed Google voices), the
  robot dropping to a low pitch when no novelty voice exists; an exact voice
  name is accepted too — and **detail** — `replay.narrateLevel` = `pbp`
  (every play), `events` (lineups, scores, period notes and the game's own
  events: timeouts, injury subs, halftime, side switches) or `score` (score
  lines only), applied by `wantsEntry()` before phrasing. Outside
  play-by-play the score line names the scorers from the point's scoring
  event (`scorersOf()`: "Us scores on a throw from Alice to Bob!", a
  Callahan's defender, or just the goal when no assist is known), and
  score-only reads the running score as "Score: Us 9, Them 6." Picking a voice
  speaks a one-line sample. The renderer emits no game-over line, so the
  narrator adds one ("Game over. Us wins, 13 to 9.", from the last
  running-score entry) after the final score of a finished game's replay,
  and live when the sync that sets `gameEndTimestamp` arrives while
  following the tail; seeking back before the last score re-arms it. Pure
  leaf — the mount site passes `advancedSettings` in —
  so `tests/unit/replayNarrator.test.mjs` runs it under node with a fake
  `speechSynthesis`. A server voice (Polly / OpenAI TTS, compared in
  `mockups/commentator/`) would replace only `speak()`.
- **`replayEdit.js`** — editing v1 (plan step 8, Decision 11). The ✎ button
  on the transport opens a sheet (paused only; Play / Go live close it) for
  the line under the playhead: roster chips per role (thrower / receiver /
  defender / puller + Unknown; a Pickup's receiver), modifier chips (a
  Pickup's *caught the pull*, for the pull reception only), and per-player spot
  buttons ("Move thrower" = the release point, "Move receiver" = the catch
  point) that arm a tap-or-drag on the pitch (live preview from the
  mutated event, restored before the write). A receiver change that contradicts the next
  thrower gets an inline *retarget / bridge with two inferred Unknown
  Player passes / cancel* — and a thrower change gets the mirror image
  (the previous pass's receiver, or an interception's defender across the
  possession boundary). Every write is `pbpPossession.amendEvent()`; the
  mount site's `onEdited` re-renders its lines/stats, then the view
  rebuilds its engine and follows the edited play. Gate: `cfg.canEdit()`
  on every write — any coach of the team on both surfaces; the Active
  Coach role is for recording, not corrections. A viewer never sees the ✎
  (re-checked on every transport render, and an open sheet closes if the
  role flips) — the refusal toast is only a backstop. Chips WRAP
  rather than scroll: `.fp-chip` carries `touch-action: none` for the
  Field tab's pegman drag, which makes a scroll strip undraggable on a
  phone.
  `pbpPossession` and the toast are late-bound (`window.*`): importing
  either closes a cycle through `teams/teamList → teams/gameSummary`.
- **Share guests** (`teams/shareGuest.js`, plan Decision 4c) — a share
  link opens the PWA itself as a read-only guest and lands on the same
  Review screen mount above, with `live` on for a game in progress and no
  `canEdit` (so the ✎ never exists). The raw share JSON becomes model
  instances through `store/models.js hydrateGame()` (players as
  `{name, id}` refs, no roster) so `buildGameLogEntries` can summarize
  them; a poll refresh calls `refreshGameSummaryForShare()`, which redraws
  the lines and hands the mounted view `onLogUpdated()` instead of
  re-mounting. See § Share Links. (Until 2026-09 this was a separate
  viewer app under `breakside_server/static/viewer/` that imported the
  replay stack by URL from another prefix, which is why `replayEngine`,
  `fieldRender` and `replayEdit` are leaf modules reading
  `window.advancedSettings` / inlining stubs — a constraint no longer
  enforced, but still cheap to keep.)
- **`eventAmend.js`** (pure leaf, node-tested) — the rules behind an
  amendment, shared with the Full tab's modifier strip and the Field tab's
  marker drag: the modifier tables, throw geometry → huck/reset/swing, the
  spot cascades both ways (a `to` is the next event's `from`; a `from` is
  the previous catch, or the interception spot), the throw-chain
  conflicts in both directions and their two resolutions, and the live counter moves
  (completedPasses / goals / assists follow a player change). `score_flag`
  is refused: a goal change moves the score and the point boundary.

Rules that are easy to break:

- **The engine must build the same entry list the log rendered.** Both use
  `gameLogEntryOptions()` (in-game) or the summary's option object; a drift
  in `versionInfo`/`rosterNames`/`resolvePlayerName` shifts every index and
  the highlighted line no longer matches the field.
- **Collapse, don't hide the log.** No located events in the game → nothing
  mounts (the Log tab is byte-identical to before). No located events in the
  point under the playhead → the stage collapses to a banner. The stage lives
  inside `.game-log-content` (the flex column) so the log keeps `flex: 1`.
- **Orientation and caps are per-device settings** (`replay.*` in Advanced
  Settings); the ⟳ button writes `replay.orientation`.
- Field-tab pointer handlers are NOT attached to the replay's markers; the
  CSS neutralizes their `data-mkidx` cursor. The editor's spot drag listens
  on the pitch element itself, only while armed (`rv-spot-armed`).
- **`saveAllTeamsData()` syncs only the current game.** `amendEvent`
  queues `syncGameToCloud(game)` itself when the edited game is not the
  current one (summary of a stored game) — the first edit path a finished
  game has had.

### Feature Worktrees

For parallel development, feature branches use git worktrees in `.worktrees/<feature-name>`. See CLAUDE.md for the workflow.

### Offline Support

The service worker implements a network-first strategy with cache fallback:

1. Try network request first
2. On success, cache the response. A page (a navigation) is stored under its
   path alone, without its query: the page reads its query from the address
   itself, so one copy answers for every query, and a query can carry what
   should not stay on the device after the visit (an invite's code, a share
   link's code). Any other file is stored as it was asked for
3. On failure (or timeout), serve from cache
4. API calls to `api.breakside.pro` are never cached
5. Files under `/.well-known/` are left to the browser: never answered or
   cached here (§ CI/CD, "security.txt")

Only **same-origin** responses are ever cached, so anything the app shell loads
from a CDN is missing offline. That is why `vendor/` holds supabase-js, Font
Awesome and the Poppins / JetBrains Mono web fonts (`scripts/vendor-fonts.py`
regenerates the fonts). Never add a third-party `<link>` or `<script>` to
`index.html`, or a remote `url()` to a shell stylesheet: vendor it instead.
`breakside_server/test_precache_manifest.py` fails on either.

**A page opened with the network away.** For a navigation the worker looks in
the cache for, in order: the address as asked; the same page without its
query (`/landing/join.html?code=…`); for a directory, its `index.html` (the
precache lists files, so it holds `/landing/index.html` and not `/landing/`,
the address every link uses); and last the app shell (`navigationFallbacks()`
in `service-worker.js`). The middle two are needed, not just nice: the shell
runs at one address only (§ Module Loading, "one address") and the app sends a
visitor who is not signed in to `/landing/`, so answering `/landing/` with the
shell would send the page round in a circle for as long as the network is
away.

**Signed out, and the landing page out of reach.** The app has no page of its
own for a visitor who is not signed in: it leaves for the landing page. Every
such hop goes through `leaveForLanding()`
([utils/landingHop.js](utils/landingHop.js)) and carries a mark as the
fragment of the address, `/landing/#from-app`. A fragment is never sent to a
server and no cache keys on it. The landing page takes the mark off when it
loads (`landing/landing.js`). If the app's own page answers instead (no
network and no copy of the landing page held, or a site that has none), that
page goes back to `/` with the mark still on it, and `main.js`, finding the
mark, takes it off and stays: it shows the app's own sign-in screen with a
line saying that the home page could not be loaded. Nothing is stored and no
clock is read, so the next load of the app tries the landing page again.
Tests: `tests/unit/landingHop.test.mjs` (every hop goes through the one
function, and the landing page's copy of the mark is the same),
`tests/unit/serviceWorkerFetch.test.mjs` (the order above), and two tests in
`tests/scenarios/35-content-security-policy.spec.ts` that install the worker,
take the server away and open the app with nobody signed in, once with the
landing page held and once without.

**A session that cannot be renewed counts as signed out here.** While a
stored session's access token has more than a minute and a half to run, the
app starts without asking anyone, network or no network. Inside that last
minute and a half the sign-in library renews the token first, as part of its
own start, and `getSession()` waits for that; with no network the renewal
gives up after its retries (about 25 seconds on the splash). A token that
still has time to run when the retries end is handed back, and the app
starts signed in, late. One that has run out by then, as one that had run
out before the start, ends the same retries with an error and no session.
`initializeAuth()` ([auth/auth.js](auth/auth.js)) takes that for
nobody signed in, so the start-up leaves in the way described above and comes
to rest on the landing page, or on the app's own sign-in screen when that
page is not held. In the second case the app's page is loaded a second time
and waits out the same retries again, so the sign-in screen is there after
about 50 seconds, not 25. The stored session is not removed: the next start
with a network renews it and the device's data is there again. Not done yet:
telling "cannot ask" from "signed out" at that point, so that a coach who
opens the app out of reach of a network after the token has run out stays in
it.

---

## Backend Architecture

### Local development backends (isolated per session)

When several Claude Code sessions / worktrees advance different server-side work
at once, each should run its **own** backend against its **own** copy of the
data store — never sharing state, and never pointing a localhost frontend at the
production API (which risks polluting real games and writing experimental schema
into prod). `scripts/dev-backend.sh` provides this:

```bash
./scripts/dev-backend.sh                     # auto-picks a free port from 8000;
                                             # copies the main worktree's data/ into
                                             # .dev-data/be-<port>/ and serves it
./scripts/dev-backend.sh --port 8001 --label on-deck   # explicit port + named data dir
./scripts/dev-backend.sh --fresh             # empty data store
./scripts/dev-backend.sh --from <dir>        # seed from a snapshot (e.g. a prod export)
./scripts/dev-backend.sh --reset             # wipe & re-seed this label's data
```

Each instance runs with `BREAKSIDE_AUTH_REQUIRED=false` (no Supabase secrets
needed; membership checks are skipped — see [dependencies.py](breakside_server/auth/dependencies.py)),
so a locally-served frontend reads/writes the copied data with no CORS or auth
setup. Pair a frontend by opening it once with `?api=http://localhost:<port>`
(saved to that origin's localStorage; `?api=reset` clears it). Because
localStorage is keyed per origin **including port**, frontend port 3001↔backend
8001 and 3002↔8002 stay independent. `--reload` watches the worktree's own
`breakside_server/`, so each session tests its own server changes. The
`.dev-data/` copies are gitignored and disposable. Team mail uses the file
transport there (`BREAKSIDE_MAIL_TRANSPORT=file` unless set otherwise): every
relayed message lands as an `.eml` in the data dir's `mail/_outbox/`, and a
send has an id, so `POST /api/mail/dev/inbound` plus `POST /api/mail/dev/event`
exercise list mail and its delivery tracking end to end with nothing sent.

This is the durable replacement for adding `localhost` to the prod API's
`BREAKSIDE_ALLOWED_ORIGINS` — keep prod CORS locked to the real origins.

#### `uvicorn` / `pytest` not found on PATH (python.org macOS builds)

If a bare `uvicorn main:app …` or `pytest` reports "command not found" even
though they're installed, the package console-scripts are in the python.org
framework's own `bin/` — which the installer does **not** add to PATH. It only
symlinks the interpreter (`/usr/local/bin/python3.12 → …/Versions/3.12/bin/python3.12`);
the `uvicorn`/`pytest`/`fastapi`/`pip` wrappers next to it stay unreachable.

Two ways through it:

```bash
# One-off: run the module via the interpreter (no PATH change needed)
/usr/local/bin/python3.12 -m uvicorn main:app --reload --port 8000

# Permanent: put the framework bin on PATH (add to ~/.zshrc), so the bare
# `uvicorn` / `pytest` commands in this doc and CLAUDE.md just work:
export PATH="/Library/Frameworks/Python.framework/Versions/3.12/bin:$PATH"
```

### Server Stack

| Component | Details |
|-----------|---------|
| **Runtime** | Python 3.12 venv (`/opt/breakside/venv`) on Amazon Linux 2023 — migrated 2026-09-03 from AL2 / Python 3.8, which had frozen PyJWT and Pillow below their security fixes |
| **Packages** | The exact set in `breakside_server/requirements.lock`, installed with every file checked against its SHA-256 (*Python packages* below) |
| **Framework** | FastAPI with uvicorn |
| **Web Server** | nginx (reverse proxy, SSL termination) |
| **Process Manager** | systemd |
| **Data Storage** | JSON files on filesystem |
| **SSL** | Let's Encrypt (certbot) |

### Python packages

`breakside_server/requirements.lock` is the set a server runs: one exact
version of each package, and under each the SHA-256 of every wheel PyPI lists
for it. `scripts/install-server-packages.sh` installs from it with
`pip install --require-hashes --only-binary :all: --no-deps`, so a downloaded
file is taken only if its hash is in the lock, nothing is built from source,
and nothing is installed that the lock does not list.
`scripts/lock-hashes.py` writes the hash lines from PyPI's list of files, and
its `--check` says when that list has changed. How to install, on a server
and in a venv of your own, and how to move one package to another version:
[breakside_server/README.md § Installing the packages](breakside_server/README.md#installing-the-packages).

What is easy to get wrong:

- **A deploy does not install packages.** `scripts/deploy-backend.sh` pulls,
  compiles and restarts. A changed lock reaches the server's checkout with a
  deploy, and the install script, which reads the lock from that checkout,
  is run after it. Code that needs a package the server does not have yet
  goes out after the lock, not with it.
- **An installed package is not checked again.** pip compares the installed
  version with the lock's and stops there. The hashes are checked for what is
  downloaded.
- **`pip --isolated` still reads the machine's and the venv's `pip.conf`.**
  The install script also sets `PIP_CONFIG_FILE=/dev/null`, with which pip
  reads no configuration file, and starts pip with an empty environment.
- **The lock holds requirements and comments, nothing else.** pip would also
  follow an option line in it, such as `--extra-index-url`. The install
  script reads the file first and stops on any other line, and
  `tests/unit/requirementsLock.test.mjs` holds the committed file to the same
  form.
- **pip is not in the lock.** It is the program that does the checking.

### TLS, cron PATH, and outbound mail

nginx terminates TLS with Let's Encrypt certificates renewed by `certbot renew`
from a cron entry. Lessons that apply to any host running this stack:

- **Cron's default PATH does not include `/usr/sbin`, where `nginx` lives.**
  certbot's nginx authenticator shells out to `nginx`, so under cron every
  renewal fails with "The nginx plugin is not working" while the same command
  succeeds from a login shell. A June 2026 outage came from exactly this. Put a
  `PATH=` line that includes `/usr/sbin` at the top of the cron file, and
  reproduce with `sudo env -i PATH=/usr/bin:/bin certbot renew --dry-run`.
- **Let's Encrypt no longer emails expiry warnings** (since 2025). Run an
  independent daily expiry check over `/etc/letsencrypt/live/*/fullchain.pem`
  that mails under 20 days, so a silent renewal failure is caught by something
  certbot is not part of.
- Any name served by a CDN in front of the app must not be on the box's
  certificate, or its HTTP-01 challenge fails and takes the whole renewal down.
- EC2 blocks outbound port 25, so a box that needs to send alert mail must
  relay through an authenticated SMTP service (Postfix `relayhost` with SASL).

The production box's exact cron files, scripts, relay settings, and the
contact-address wiring are recorded in the private ops repository
(`breakside-ops`, `runbooks/tls-and-mail.md`).

### Team mailing lists

Each team can have email lists at `<slug>@team.breakside.pro` (design and
rationale: [TODO.Comms.md § Phase 0](TODO.Comms.md#phase-0--team-mailing-lists-teambreaksidepro)).
The code is the `breakside_server/mail/` package, `storage/mail_storage.py`
and `routers/mail.py`; the coach-facing screen is `teams/teamMail.js`,
reached from Team Settings.

| Address | Delivers to |
|---|---|
| `<slug>@` | everyone in the directory |
| `parents-<slug>@` | guardians, managers, coaches |
| `coaches-<slug>@` | coaches (anyone on the team may write to it); `coach-<slug>@` is a synonym, for the team with one coach |
| `staff-<slug>@` | coaches and managers |
| `players-<slug>@` | players and coaches (off unless the team turns it on) |
| `<alias>-<slug>@` | one player, all of their guardians, every coach |
| `<slug>-<event>@` | an event list: coaches, managers, the roster players going (with their guardians) and the event's pickup players (with theirs) |

**Two spellings** (Comms Phase 0.5, TODO.Comms.md). With
`BREAKSIDE_MAIL_BASE_DOMAIN` set (`breakside.pro`), every list is also
reachable with the team in the domain and only the list in the local part:
`team@cudo.breakside.pro` (everyone; also `cudo@breakside.pro` and
`cudo@cudo.breakside.pro`), `parents@cudo.…`, `coaches@cudo.…` (also
`coach@cudo.…`; `addresses.LIST_SYNONYMS` names the extra words, accepted
in both spellings and shown on the screen's "also" line),
`alice@cudo.…` (a player), `states@cudo.…` (an event list). The DNS side is
a wildcard MX on the base domain plus the base domain verified in SES
(`scripts/setup-mail-aws.sh` with `MAIL_BASE_DOMAIN`). `addresses.resolve`
reads any spelling back to `(kind, slug, alias)`; the **list spelling's
local part (`parents-cudo`) stays the internal key** in every log row,
quarantine record and `X-Breakside-List`, and `List-Id` is pinned to
`<parents-cudo.team.breakside.pro>` so parents' filters survive, whichever
spelling is in use. `BREAKSIDE_MAIL_ADDRESS_STYLE` (`list` | `subdomain`)
decides which spelling the screen shows and the relay sends From
(`directory.preferred_address`); the screen shows the other under each
address as "also …" (`altAddresses`). The subdomain spelling has no
cross-team ambiguity (no longest-suffix guessing), but inside a team an
alias, an event name and the word `team` share one namespace: storage
refuses an alias equal to an event name and the reverse, and a slug change
onto either; where old data has both, the event wins
(`parse_subdomain_local`). Hostnames that exist in the zone (`api`,
`staging`, `app`, `www`, `team`) are reserved as slugs, since a wildcard MX
never covers a name that already has records; add any new hostname to
`RESERVED` in the change that creates it. **System forwards**
(`BREAKSIDE_MAIL_FORWARDS="help=<addr>,postmaster=<addr>,abuse=<addr>"`)
are open addresses at the base domain relayed to one recipient
(`relay._forward`): any sender, From rewritten to `"Name via Breakside
Help" <help@…>`, Reply-To the author, the To header kept (so the
recipient's "send as" identity still matches), no List-* headers but our
`X-Breakside-List` loop marker; SES verdicts that would hold a list post
drop a forward instead (nobody reviews a quarantine for `help@`), the
`Precedence: bulk` loop check is skipped for forwards (DMARC aggregate
reports carry it), and the loop guard asks the resolver whether the From
is a *list* address, so a coach writing to a list from the support
identity is not a loop. A forward has no team and is sent without a record:
its only trace is the journal line, and a bounce of its recipient, or a
complaint from them, marks no contact and never suppresses the next one
(Bounces, below). A message the queue hands over again is not forwarded
again; with nothing on disk to say that it was, the relay remembers the
forwards it has made for as long as the server runs, a day at most
(`relay._forwarded`).

**Names.** A team's address name (the slug) is held to two rules that a
player's or an event's name is not. It may not carry a word of
`addresses.SLUG_WORDS` whole between its hyphens (the service's own name,
the words the lists are made of, and words such as `support` or `billing`):
the name is the first thing a recipient reads in the From line of the
team's mail, in either spelling, and it should read as a team. A name the
list refuses by mistake can be written without the hyphen (`moralsupport`).
And two teams may not hold names of which one is the other with something
in front (`alice-teama` beside `teama`; `addresses.slugs_clash`, checked in
`_claim_slug` whichever of the two comes second): in the list spelling an
address such as `alice-teama@` could then be read two ways, as the longer
team's own or as the player `alice` of the shorter, and each address should
have one reading. For the same reason a new name may not turn a player's
address into an event list's, another team's or the team's own
(`alice-teamc`, when a team `alice` has an event list `teamc`): an event
address is matched first, so `update_mail_settings` looks at every player's
address under the new name. And a player is never given an address name
whose address an event list already has (`ensure_player_aliases` takes the
next free one). A name a team already holds is not judged again when its
other settings are saved, so a rule added later locks no team out of its
own settings. The display name is one line of at most 60 characters
(`DISPLAY_NAME_MAX`). Everything that goes into a header of an outgoing
message passes through `addresses.one_line`, which turns each run of
control characters, line separators and marks that turn the direction of
text (a name that ended in one would make the address behind it read
backwards) into one space: when a display name, a subject tag, a contact's
or an event's name is saved, and again when a message is written, which
also covers what was saved before the rule and the relayed message's own
subject and sender name, where an encoded word can decode to a line break.
The mail library refuses to hand over an address header with such a name in
it, so `rewrite.header_text` then reads it from the text as it stands in
the message.

**In-app feedback** (`POST /api/feedback`, `mail/feedback.py`, the app
menu's Give Feedback dialog in `ui/feedbackDialog.js`) delivers to the same
`help=` target, shaped like a forward: From `"Name via Breakside Feedback"
<help@<base>>` (the list domain when no base domain is set), To the support
address, Reply-To the signed-in user, and our loop marker. The body is the
user's text, then their name, email and user ID, then the diagnostics the
client attached (version, device, team and game IDs, sync state). The dialog
names every one of them in a sentence above its Send button, built from the
object it sends (`describeIncluded()` in `utils/feedbackInfo.js`), with the
values folded away below it; a line added to `buildDiagnostics()` needs words
in `INCLUDED_WORDS`, and `privacy.html` lists the same details. Nothing is
stored, the send included, so a
bounce of the message marks no contact. Limits are in memory:
5 per account per hour and 60 server-wide, a failed send gives its slot
back. Refusals map to 400 / 429 / 503 (no `help=` forward) / 502 (provider),
and on any of them the dialog keeps the draft and offers a `mailto:` link
carrying the same text.

**Event lists** (`cudo-states@`) are for the logistics of one tournament or
trip: a subset of the roster plus pickup players who are not on the team,
each of whom may have several parent addresses, none of whom should get
the team's other mail. A list is a record on the directory (`events[]`:
`slug`, `name`, the usual `enabled` / `postPolicy` / `subjectTag` /
`replyTo`, `playerIds` for the roster players going, an optional `eventId`
linking it to a tournament event, and its own `contacts[]`). The event's
contacts are pickup players (`kind: player`, `playerIds` holding one
generated pickup id, or the tournament roster's pickup id) and their
guardians (`kind: guardian`, pointing at pickup ids), in the same shape as
directory contacts so bounces, pausing and multiple addresses work
unchanged (`policy.event_members`). They are found by the sender lookup for
their event's list only, so a pickup's parent can write to `cudo-states@`
and is a stranger to `parents-cudo@`. A directory contact who is not on the
list (a parent whose player is not going) is held with reason
`not-on-event`; a coach can release. Defaults: on, anyone on the list may
post, replies to the list, subject `[CUDO States]`. Linked to a tournament
event, "Copy from the event roster" (`directory.sync_event_roster`, also
run on creation) ticks the roster players on the event's roster and adds
its pickup players by name, for the coach to fill in addresses; the list
stays its own copy, since who gets the logistics mail and who is on the
stats roster are different questions. Routing: the event's full local part
is registered in `_slugs.json` (`events`) and `parse_local_part` matches it
exactly before the slug rules. Because the event shape puts the slug first
and the player-alias shape puts it last, `cudo-states@` could also read as
player `cudo` on a team whose slug is `states`; storage refuses an event
name whose address already resolves to another team, a slug or alias that
would form an existing event address, and (within the team) an event whose
address is a player's alias read backwards (`_check_event_local`,
`_validate_event`). Player erasure takes the player off every event list.

**Pipeline.** SES receives mail for the domain, stores the raw MIME in S3
(30-day lifecycle) and notifies an SNS topic; an SQS queue subscribes. The
app long-polls that queue from a background task started in the lifespan
(`mail/inbound.py`), fetches the object, and hands it to `mail/relay.py`,
which applies policy (`mail/policy.py`), rewrites headers
(`mail/rewrite.py`) and sends through SES (`mail/transport.py`). Bounce and
complaint notifications from the SES identity land on the same queue and
are recorded on the contact when they are about a send this server has on
record (Bounces, below); SES's own feedback *emails* are switched off,
because a Delivery Status Notification is addressed to the message's From,
which for relayed mail is the list address, and would come back through
the receipt rule as a post. There is no inbound HTTP endpoint and no port
25 on the box; if the API is down, mail waits in the queue.

**Directory search.** One box above the Directory and Player addresses
cards on the admin screen filters both (`teams/mailSearch.js`, pure and
unit-tested): every token of the query must appear in one of a row's
strings (name, every address, linked players, role label, notes; for a
player row the name, alias, address, own emails and guardian names), and
the hits are marked in place. The case it exists for is a parent entered
as the second address on their partner's card: the row is named for
someone else, so in a long list the address was invisible until a reply
from it arrived. A query that is an address also asks the server about it,
which answers with the relay's own policy functions: the contacts carrying
it (and its position among their addresses), the lists it may post to and
the ones that deliver to it,
the player addresses it is behind, the event lists it is on (a pickup
parent exists only there), and any team member it belongs to. The route is
`POST /api/teams/{id}/mail/lookup` with `{"email": …}`: a question and not
a change, but a log of requests keeps the URL and never the body, and an
address someone looked up has no place in such a log. The same route by GET
with `?email=` gives the same answer, for copies of the app from before it
asked by POST, and can go once none of them is in use. What holds for the
lookup holds for every request the app makes: no script of the site puts
an email address in a URL (`tests/unit/addressInUrl.test.mjs`). A sender's
name in the activity log or on a held message is a button that puts their
address into the search.

**Policy order.** A message the list already has is left alone (The same
message twice, below). Then: an end to the headers (one whose headers go on
past `rewrite.HEADERS_MAX`, 100 KB, is dropped as `headers-too-long`, with
a row in the team's log) → loop guards (our own `X-Breakside-List`,
`Precedence: list|bulk`, `Auto-Submitted`, mail from a list address) and
automated-mail guards (`multipart/report` delivery reports,
`mailer-daemon`/`postmaster` senders, the SMTP null sender; dropped with an
`auto-*` reason, never held, since the bounce itself arrives as a
notification) → SES verdicts (spam/virus
FAIL dropped; DMARC FAIL or SPF+DKIM FAIL quarantined even from a known
sender, and with that reason whatever else the message would be held for,
so that the notice the coaches read says so) → the list is on → sender must
be in the directory → the list's post policy → recipients expanded,
deduplicated, the author included, minus opt-outs, paused/alumni and the
addresses the team has a hard bounce or a complaint on record for (nobody
on the list: dropped as `no-recipients`; people on it and every address
they have marked: held as `no-working-address`, because a coach can clear a
mark and deliver the message then) → the sender check (next paragraph) →
the sending limits (Limits, below). Unknown senders are **quarantined,
never bounced** (bouncing to unknown senders is backscatter); coaches get a
notice and release or discard from the screen. The notice carries the
opening of the author's own text (`rewrite.excerpt`: quoted lines, the
reply's quote header and anything after a signature delimiter dropped, 300
characters cut at a word) so the coaches can tell whose question it is
without opening the app, and a deep link that opens the team's Email Lists
screen (`relay.review_url`, `/?open=mail&team={id}`, § URL Structure). It
says that the sender's name and address, the subject and the opening are
the message's own words, which Breakside did not write and has not checked.
A team's coaches get at most `relay.NOTIFY_MAX_PER_HOUR` (5) notices an
hour: the last of them says that it is the last for about an hour, the
messages held meanwhile are counted, and the next notice says how many
there were, one whose own notice could not be made or sent among them (a
message is held whatever becomes of its notice). A notice's lines are
wrapped at 72 characters, the held message's sender and subject lines
included (they are as long as their sender likes), so the body goes out as
plain text, with each address in one piece. The link is the one line that
is never broken: where a long team id makes it longer than a line of mail
may be, the mail library encodes the body instead, which every mail program
reads back. A coach's address that the team has a hard bounce or a
complaint on record for gets no notice (Bounces, below). Held mail expires
after 14 days.

**Whose word a From line is.** The directory lookup goes by the From
header, and a From header is only what a message says about itself.
`policy.sender_check` says what the receiving service's checks make of it.
It is `pass` when DMARC passes; or when SPF passes and the envelope
sender's domain is the From address's domain, or one is a subdomain of the
other (`domains_align`: DMARC's relaxed alignment by labels, without a
public-suffix list, which this server does not carry); or when DKIM passes
and the message carries exactly one signature, made by such a domain (the
service says only that *a* signature verified, and with one there is no
doubt which; a signature that does not name one domain and only one, as a
plain domain name, is a signature all the same, and counts). It is `fail`
for a DMARC FAIL or for SPF and DKIM both FAIL, and `unverified` for
everything else: a check that is named and came back without an answer, and
a message whose headers are not plain. The second is there because the
checks are about the message as the receiving service read it, while the
sender is looked up by the From line as this server's mail library reads
it, and the library reads a malformed header block without complaint and
settles on one reading of it. `rewrite.plain_author` says whether there was
only one to settle on:

- Every line of the header block is `Name: value` or the continuation of
  one, with something in it besides blanks and with no stray carriage
  return or NUL, and every one ends in CRLF, the empty line after them
  included. Mail travels with CRLF, and the receiving service stores it as
  it came. (Only in a message with no carriage return anywhere are bare
  line feeds the line ends: a store that changed them changed them all, and
  mail as it travels always has some.)
- There is one From line, of at most 1,000 characters.
- It holds one address: `name <local@domain>`, `local@domain`, or the
  address as its own name (`local@domain <local@domain>`). The name is in
  quotes, or free of the characters that mean something in an address line;
  a comma or a colon that a program left inside an encoded word is part of
  the name. A comment is fine as long as it holds no address, and after the
  address there is nothing but comments.

Mail programs write exactly that. A second address beside the bracketed one
or in a comment, or a header name with a space before its colon (a header
to some readers, the end of the headers to others) does not pass, and the
journal has a line for such a message ("can be read more than one way"). An
address longer than any mailbox has (`addresses.ADDRESS_MAX`, 254
characters) is nobody's: such a message is a stranger's, and its log row
names the envelope sender instead. The check is `None` only when the
verdicts are absent or name none of the three checks (a message fed in by
hand, a deployment that does not scan), in which case the message is judged
as if the check did not exist. The result is kept on the log row and on the
held record (`senderCheck`). System forwards keep the rule they had
(above): nobody reviews held mail for a forward.

A message that would be relayed on a known sender's word and is
`unverified` is held with reason `unverified-sender`, unless all of that
sender's mail is like it. Some domains publish none of the checks, and then
nothing ever ties a message to an address there. So once the last
`UNVERIFIED_IN_A_ROW` (3) messages from the address that went out on the
team's lists were `unverified` as well and came the same way, whether the
relay sent them or a coach delivered them, the next one goes out too
(`relay._never_verified`). They came the same way when the same domain
answers for them, as a rule that of the mail service they are written with,
or none does (`policy.answering_domain`: the From line's own when the
checks tie the message to it, else the one whose server sent it, or that
signed it; the row and the held record keep it as `sentBy`, without the
names of hosts: `mx1.example.co.uk` is `example.co.uk`). The coaches are
asked about such a sender three times and not about every message, and the
notice of a held one says so. The question is answered from the team's
activity log (`storage.last_mail_from`: one row for each message, however
many lists it went to, from the newest twelve months). A message that is
tied to its sender ends the row, and so does one that the checks speak
against; one whose headers are not plain never goes out by this rule and
never counts for it (its row and its held record have `oddHeaders`, and the
notice advises asking the sender). A row from before the result was kept is
judged by the verdicts it has, and counts only when none of them is a PASS.
With `UNVERIFIED_IN_A_ROW=0` every unverified message is held;
`BREAKSIDE_MAIL_UNVERIFIED_SENDERS=relay` holds none of them, for a
deployment that would rather not ask.

**Delivering a held message.** `relay.release_quarantine` sends a held
message to the list it was held for, **in the team that holds it**. The
record names the kind of list and, for a player's or an event's address,
which one, and `_held_target` looks for that list in the holding team's
directory and nowhere else: a team that has changed its address name since
delivers to its own list under the new name, and a name that has passed to
another team leads to no other team. The coach's review answers one
question, whether this sender may post this message. Everything else is
decided again as for a message that has just arrived: the list is on, it
has recipients, the limits have room. When the message cannot be delivered
as things stand it stays held, nothing is sent and no second notice goes
out; the route answers 409 with a sentence for the coach (`ReleaseRefused`,
`RELEASE_REFUSALS`). A team's held messages are delivered one at a time
(`storage.mail_release_lock`), so two requests for the same message (a
button pressed twice, two coaches at once) deliver it once, and the second
finds it gone. A message held because the checks speak against it can still
be delivered by a coach, who may know that it is genuine (a school's mail
system that forwards without signing);
`BREAKSIDE_MAIL_RELEASE_FAILED_CHECKS=refuse` turns that off for a
deployment that would have such mail sent again instead. "Deliver and add
sender" adds the address in the held message's own From line: of the
request only the kind, the name and the linked players are used. It is
refused when the message gives no address as its sender (the envelope's is
the sending server's, not the author's), and when the sender check did not
pass, because adding the address takes the From line at its word for every
later message; the coach can still deliver the message on its own, and add
the address to the directory by hand when they know whose it is. And the
sender is added only when the message then goes out: where the delivery is
refused after all (with the sender on the list it would pass a limit), or
the provider fails the send, or anything else stops it, the new contact is
taken out again, so a coach who asked for both gets both or neither.

**What the screen says of it.** The server gives a reason as a key
(`unverified-sender`, `team-hourly-limit`), and `teams/mailReasons.js`, pure
and unit-tested, has the words: a label for every key, and for a held
message a second line with what a coach should know before delivering it. A
message is held for the first reason that applies: one that waits because
its list is turned off can also be a stranger's, or one that nothing ties to
the person it names. So that line says, whatever the reason, how a sender
whom the server did not know (`knownSender`) stands in the directory, and
when it could not be confirmed who sent the message (`senderCheck`).

How the sender stands is looked up in the directory as it is now
(`contactWith` in `teamMail.js`): the server takes mail only from active
contacts, so that of a paused one is held like a stranger's, and a stranger
may have been added since. A contact's field saves in place, without a new
drawing of the screen, and the held rows whose words that changes follow it
(`redrawHeld`). The activity log stays with the key's own label, which has
to do for all of these. Where the headers can be read in more than one way
(`oddHeaders`), the address on the row need not be the writer's, and nothing
is said of how it stands.

The unit test reads the keys out of `policy.py`, `relay.py` and `limits.py`,
so one that is added there without words here fails it; a key the app does
not know, from a server newer than the page, is shown as it is. "Add &
deliver" is offered for a message held because its sender is not in the
directory, when it gives an address that nobody there has by now, and the
sender check passed or there was none to go by (`mayAddSender`). The server
has the last word: a message held before the result of the check was kept is
judged again when it is delivered, and the coach then gets the server's
sentence. On a phone the words have the row's whole width, with the buttons
below them; in the activity log a long reason wraps in its own column.

**The same message twice.** The queue hands a message over again when an
attempt at it failed or the process stopped part-way, and now and then for
no reason at all. A message is known by `rewrite.message_key`: a hash of
its Message-ID, author address, Date and Subject, or of its bytes when it
has no Message-ID. So two stored copies of one message (which differ in the
Received lines each delivery added) are one message; without a Message-ID
they are two. Every `sent` line that a relay adds to Delivery tracking
carries the key, and each provider call is written down as soon as it
returns (`send_batches(…, on_batch=)`). A second attempt therefore sends
only to the addresses not on record as having the message for that list
(`relay._have`), and the row it writes names every provider id, the earlier
attempt's included, so the row's delivery view shows everyone. When there
is no record, because the disk would not take it or because the provider
gave the send no id to record it by, the provider has the call all the
same: the relay goes on, and keeps who it went to in memory
(`relay._unrecorded`, a day at most), where a second attempt finds it for
as long as the server runs. Two gaps are left. A server that stops after a
provider call and before the line about it repeats that one call, 50
addresses at most. And a list is known by its key, which carries the team's
address name, so a message half sent when a team changes its name starts
again under the new one. A list whose log already shows the message relayed
or released is left alone: the result is `drop` / `duplicate`, with a
journal line and no row (`mail_log_shows`). Both questions are asked of the
two newest monthly files only (`_REPEAT_MONTHS`), since a message comes
round again within days, and only a line that holds the key is read as a
record. A message already held for a list is not held a second time and
brings no second notice; if the first attempt got no further than holding
it, the second adds the row to the log and sends the notice. A sender who
means to send the same text again sends a new message, with a Message-ID of
its own, and that is relayed like any other.

**Limits.** Each number is a setting, `BREAKSIDE_MAIL_<NAME>` (`config.py`;
0 means no limit), with a default well above what a team's lists send;
Environment, below, lists them. *Sending* (`mail/limits.py`): a team's
lists send to at most so many addresses in an hour and in a day, all teams
together to so many in a day, and one sender has at most so many messages
relayed to a team's lists in an hour (a message to several lists counts
once). What is counted is addresses actually sent to, a team's test
messages included, in memory; the address counts are started again after a
restart from the `sent` lines of Delivery tracking. The per-sender and
test-message counts start empty then, and a sender with nothing in the last
hour is forgotten once more than `limits.POSTED_SENDERS` are remembered.
Part of the day that all teams share is each team's own: a team whose lists
were set up at least `TEAM_RESERVED_AFTER_DAYS` ago may send to
`TEAM_RESERVED_DAILY` addresses a day whatever the others have sent
(`relay._reserved`), so one team's busy day does not hold up another's
mail. The common figure is therefore a brake and not an end; the end is the
provider's own daily quota. A message that would pass a limit is held for
the coaches with the limit as its reason (`team-hourly-limit`,
`team-daily-limit`, `server-daily-limit`, `sender-hourly-limit`), and a
release that would pass one is refused until there is room. *Test
messages*: one coach may send so many in an hour, and all coaches together
so many; past that the route answers 429, with the seconds until there is
room in `Retry-After`, and neither a refused request nor a message the
provider would not take is counted. *The directory*: so many contacts in a
team, addresses on one contact, event lists in a team, and contacts of an
event list's own; and so many kilobytes in all, because it is read whole
for every message (an edit that makes it smaller, a setting and a mark are
written at any size). Adding past one is refused with a sentence that names
the limit (403, and 400 for one contact with too many addresses).

**Held mail that is full.** A team holds at most so many messages and so
many megabytes, and all teams together so many megabytes, of which
`HELD_MB_RESERVED` are each team's own whatever the others hold
(`_held_full`). When there is no room, whoever fills it makes it
(`policy.gives_way`). A message from somebody in the directory that nothing
puts in doubt stays while there is another to go. Of the rest, messages
with one origin are weighed together: the domain that answers for them
(`sentBy`), else the directory address they give, else nobody, which is an
origin like the others. From the origin with the most messages, the address
with the most loses its oldest one, and so on until there is room; where it
is the megabytes that are used up, their size counts and not their number.
So however much one sender puts there, they replace their own, and a new
parent's question is still where the coaches find it, with a large photo as
well as without. It is the new message that is not kept (`MailStoreFull`)
when it takes up more than any it would replace, or more than there is.
Either way the message that went leaves a `dropped` row (while the day's
rows last, see the next paragraph) with reason `held-mail-full`, the reason
it was to be held for (`wouldHold`) and, if it was held, its
`quarantineId`; and the coaches are told that there is no
room, once a day, in a notice that says which message it was
(`relay._notify_full`; when the notice cannot be sent, the next such
message brings another). A message is held as two files, the message and its
record, or not at all: when the record cannot be written the message is
removed again, and a stored message whose record is missing (the server
stopped between the two) is cleared out with the held mail past its time,
by the date of its file (`purge_expired_quarantine`).

**The activity log's length.** Messages that did not go out (held or
dropped) take at most so many rows of a team's log in a day, for each of
three kinds of sender on its own (`policy.sender_standing`: somebody in the
directory, a message that only gives such an address, a stranger), so what
strangers send takes no row from a parent's message. The journal has a line
for every one, and a message past the day's rows is held all the same.
`read_mail_log` reads the newest rows from the end of the file in blocks,
so reading costs what the rows asked for cost and not what the log has
grown to.

**From rewrite.** Yahoo, AOL and Apple publish DMARC `p=reject`, so a
relayed message must not keep the author's From. Like Google Groups we send
`From: "Name via Parents CUDO" <parents-cudo@team.breakside.pro>` with
Reply-To per list policy (author, list, or the coaches list), a subject
tag, `List-Id`/`List-Post`/`Precedence: list`, and the original From
preserved in `X-Original-From`, plus RFC 2369 `List-Unsubscribe` /
`List-Help` / `List-Owner` pointing at the coaches list, since coaches
manage membership. When the author is not among the list's recipients (a
parent writing to the coaches, a coach writing to another player's alias),
Reply-To names the author as well as the list, so a reply reaches them.
Everything else goes out as it came. The body is not read to be relayed:
its parts, their headers and every attachment are passed on as they are,
with line feeds for line ends. A header the message came with keeps its
lines (`rewrite._as_it_came`), so Message-ID, References and In-Reply-To
hold a thread together however long they are. One that may not go that way
(letters outside ASCII written as they are, a line longer than mail allows,
a control character) goes as one line of text, its names made encoded words
and the line broken at its blanks; and one with a word longer than a line
may be (998 characters) is left out, so no header keeps a message from
going. In a Content-Type or Content-Disposition each parameter is written
on its own (`rewrite._with_parameters`, letters outside ASCII as RFC 2231
has them), and only the parameter that is longer than a line is left out:
so a file keeps its name, and the parts of a message stay apart. What a
message has once (`rewrite._ONCE`: a date, an id, a type) goes out once,
the first where it came with two; the addresses of several To or Cc headers
go out in one. The headers the relay sets are written in the same place and
not by the mail library, which takes time with the square of a header's
length to write one, breaks long ids and addresses into encoded words, and
writes some names so that what follows them reads as something else. Every
line of the headers that go out is a header or the continuation of one.
Reply-To leaves out what is no address that mail could go to, whether it is
the author's or one of the message's own Reply-To; an answer meant for the
author alone then goes to the coaches, since without a Reply-To it would go
to the list. The SESv2
send passes no `FromEmailAddress`: when that parameter is set, SES applies
it over the raw message's From header and the display name is lost (every
inbox showed the bare list address from 2.1.0 to 2.1.7). Recipients are
envelope-only: nobody sees anyone else's address. Mail to a player's alias
goes out as separate copies per group: the guardians' copy carries `[Parent
copy]` after the list tag and the coaches' copy `[Coach copy]`; both
markers are stripped from every inbound subject so a reply does not hand
the player a message labelled as somebody else's copy. When one message is
addressed to several player aliases of the same team, the aliases are
relayed together (`relay._relay_player_group`) and every address receives
one copy however many aliases it is behind: the coaches, or a parent of two
of the players, get a single mail whose From names all the players it
covers ("Dave via Alice Smith, Bob Jones (CUDO)") and whose Reply-To lists
all their aliases, so a reply still reaches every family and is grouped
again on the way back. That grouping needs the aliases to arrive as one
message, and a sender's mail server may deliver them as separate SMTP
transactions (Gmail does), so SES stores one copy and sends one
notification per recipient. The poller (`mail/inbound.py`) therefore holds
Received notifications for `HOLD_SECONDS` (5), keyed by original Message-ID
plus envelope sender, and relays the siblings that arrive in the window as
one message with every recipient. Every inbound mail waits those seconds; a
sibling that arrives later is relayed on its own, as before the grouping
existed. The activity log keeps one row per alias; `copies` counts who that
alias reached and `sharedWith` names the other aliases of the same send. A
player alias plus a group list (`alice-cudo` and `parents-cudo`) is still
two separate relays, so coaches see both copies.

**A message waits while the server cannot tell whom it is for.** It is passed on
once, so a coach whose membership cannot be opened (§ Server-Side Index) would
never get it. An address of a team whose directory cannot be opened, and that
nothing else names, would look like nobody's, or like a player's of another
team: `cudo-states@`, an event list of `cudo`, reads as a player `cudo` of a
team `states`, whose coaches would be sent it to review. In these cases
(`assert_coaches_known`, `assert_mail_names_known`), and if the directory of the
team it is for is damaged, nobody on that list gets the message yet. The relay
serves the other addresses of the message and then raises, which leaves the
message in the queue. When the queue hands it over again, those are not served
twice (The same message twice, above; only a forward, `help@`, is not remembered
once the server has been started again). The queue tries five times, two minutes
apart, and then moves the message to its dead-letter queue, which keeps it for
two weeks (`scripts/setup-mail-aws.sh`): once the file has been put right, it
can be sent back from there. What is broken will not come back by itself. So a
coach whose membership is broken is left out, and only if the team has no other
coach does the message wait; and the addresses of a broken directory that
nothing else names are nobody's, as if the team had been deleted. A held message
that a coach releases meanwhile stays held (`503`).

**What a message costs, and what cannot be read.** One thread handles all
teams' mail, one message at a time, so what it does for a message stays in
proportion to the message's size, whatever is in it. The mail library takes
a header apart in time with the square of its length and holds each line of
a body against every part it is inside of, so it is given only so much: the
first 2,000 characters of a header (`rewrite._READ_MAX`; a subject is
relayed to there), and, to find the text for a notice or the preview, the
first 256 KB of the body, to 5,000 lines (`_beginning`). What is in
pictures and attachments is passed over and does not count, so the text is
found below a photo too; it is the first part that says anything
(`body_text`), and of one text in several forms the plain one. Of a part
the library gets the two headers that say how it is written, to the same
length, and does not take them apart (`_Part`). Text is decoded as
far as it can be: bytes that are UTF-8 after all are read as that, and what
no encoding explains shows as U+FFFD (`addresses.whole_text`). Half a
character left in a string would make every answer that contains it fail,
since JSON goes out as UTF-8; what was stored with one before this rule is
mended as it is read (`mail_storage._read_record`).

**Data.** `data/mail/_slugs.json` maps slug → team for inbound routing;
`data/mail/{teamId}/directory.json` holds the slug, per-list settings and the
contacts (guardians, players with their aliases, managers, "other").
A contact may carry several addresses (`emails`, with `email` kept as the
first for the older shape; bounces are recorded per address); every address
receives list mail and any of them may post. The author receives their own
post too, like any mailing list (Gmail merges it with the Sent copy).
Directories written with the single-address shape
are normalized on read, so no migration is needed. A file that does not hold
the directory of that very team is damaged, and is not used
(`get_mail_directory`), another team's included: this team's mail would go to
their people, and what its coaches change would be stored there.

**Bounces.** SES publishes bounce and complaint events to the same queue
the inbound poller reads (delivery and delay events arrive there too; see
Delivery tracking below). Those two are the sending identity's
notifications, not the configuration set's (`scripts/setup-mail-aws.sh`
steps 5 and 6), so one arrives for any mail that leaves from the identity,
whoever sent it: this server's, and any other sender's that uses the same
identity (a sign-in service set up to send through it, for one). A notice
names the SES id of the send it is about, and **it counts only when this
server has that send on record as having gone to the address it names**
(`find_mail_send_to`; the same test a delivery event gets, on the `sent`
lines of Delivery tracking, which are kept about three months and read
from the files, so the answer does not depend on a restart or on how far
the log has moved on). For any other notice `record_mail_bounce` writes
nothing in any team, no mark and no log row, and answers `None`; the
journal gets one line with the address masked. What that comes to for each
kind of mail the server sends:

| Mail | Send on record | A bounce of it, or a complaint about it |
|---|---|---|
| A list message relayed, or a held one that a coach released | yes | marks the address, as described below |
| A team's test message (`relay.send_test_message`) | yes | marks the address the same way: it is the team's own mail, sent to the coach who asked for it, and its row shows what became of it |
| The notice to the coaches that a message was held | no | marks nothing: it goes to the coaches' own addresses, which the lists keep as no contact, and a mark is for mail of the lists |
| A system forward, Give Feedback | no | marks nothing: no team sent it, and it goes to the one address the forward is configured with |
| Mail this server did not send | no | marks nothing |

Because the address is asked for as well as the send, a notice that names
an address the send did not go to marks nobody (a receiving server that
reports the address it forwarded to, for one), and neither does one that
arrives after an erasure took the address out of the send's record, or
after the record has aged out. A relay writes each provider call down as
soon as it has returned (The same message twice, above), so a notice has
the record of its own send to find, and when a later call of a large list
fails, the calls that succeeded are on record all the same. When the team
that sent a message is erased, its records go with it, so a notice that
arrives afterwards finds no send. In each of these cases an address that
really fails is marked by the next list message sent to it. A complaint is
different: the next message does not bring it again, so a complaint that
finds no send on record is not recorded at all.

For a send that counts, `record_mail_bounce` stamps `bounces[address] =
{at, kind, detail}` on every contact **of the team whose send it was** that
has the address (the directory's contacts and its event lists' own), and
appends a `bounce` / `complaint` row to that team's log. No other team is
touched: the notice is about one team's message, and a team's coaches are
shown what their own mail met. One mark is kept per address, and a standing
mark gives way only to one that weighs as much or more (soft, hard,
complaint, in that order; `_BOUNCE_WEIGHT`), so a passing failure that
follows a permanent one or a complaint changes nothing but the log. A hard
bounce or a complaint takes the address off every list of the team until a
coach clears it, whichever entry the address stands on
(`policy.team_blocked`: the mark is kept on a stored contact, and the same
address may also stand on a second contact, or be a coach's, who is taken
from the memberships and has no stored contact); the lists screen and the
address lookup go by the same set, and the notice of a held message leaves
such an address out as well. The screen shows the mark on every stored
entry that has the address (`policy.with_marks`), and clearing it on one of
them clears it on all (`_clear_marks`). A coach whose address is on no
stored contact is still never marked. A **soft bounce never blocks delivery**,
so the admin screen shows it in amber, dated, and only for 30 days, while a
blocking one stays red until cleared. Each relayed log row records every
SES message id its sends produced (`providerIds`; `providerId` is the
first), and a bounce event names the id of the send that bounced, so the
bounce row is tied to its message (`relayedId`, plus the message's list and
subject; the contact's bounce record gets the subject too). The log
endpoint joins them (`attach_bounces`): a relayed row carries `bounces:
[{at, email, kind, detail}]`, which the activity table renders as ⚠️
"8 recipients, 1 bounced" instead of the plain check. A send to more than
50 addresses goes out in several SES calls, and every call's id is on the
row (`transport.send_batches`; before 2.23.0 only the first was kept, so a
bounce from a later batch stayed unlinked).

**Delivery tracking.** The question "did this parent get that message" has
a per-address answer. Every relay records who each provider call went to,
as soon as the call returns and with the key of the message relayed
(`record_mail_sends`), and the poller records what SES reports for each
recipient afterwards: `Delivery` (the receiving server accepted it, with
the time it took), `DeliveryDelay` (the server said try later and SES is
retrying, with the server's answer), `Reject`, and the bounces and
complaints above. These live in `delivery/{YYYY-MM}.jsonl`, apart from the
activity log: they are per recipient (a list of 53 is 54 lines or more per
message, and the log view reads the newest N lines), and they are the one
place that holds every recipient's address for every message, so they are
kept about three months (`DELIVERY_RETENTION_MONTHS`, purged on each
recorded send) and scrubbed by player erasure. An event names the SES id of
the send it is about; the team is found from the recorded sends (remembered
in memory, searched in the files after a restart), and an event for a send
that was never recorded (a system forward, a coach notice) is skipped. The
log endpoint lays the counts on each tracked row (`attach_delivery`:
`delivery: {sent, delivered, delayed, bounced, complaint, rejected,
pending, slowestSeconds}`), and `GET …/mail/log/{logId}/delivery` returns
the recipients with their state and the contacts carrying each address,
problems first. One recipient with several facts on record shows the worst
(a bounce after "delivered" is a bounce) and a delivery after a delay keeps
the server's deferral text, which is what explains a message that arrived
three hours late. On the screen the row's note ("all delivered", "52
delivered, 1 delayed", "slowest took 3 h 10 min") opens the list; the
wording is `teams/mailDelivery.js`, pure and unit-tested. A grouped
player-alias relay makes one send per audience and puts every id on every
alias's row, so each recorded send carries the aliases it belongs to and a
row shows only its own recipients. **"Delivered" is the receiving server's
acceptance and nothing more**: inbox, spam folder or an organization's
quarantine all look the same from here, and the screen says so. The events
come from the SES configuration set (`scripts/setup-mail-aws.sh` step 6:
`REJECT`, `DELIVERY`, `DELIVERY_DELAY`); a deployment that does not publish
them shows "waiting for delivery reports" for fifteen minutes and then a
muted "no delivery reports". `POST /api/mail/dev/event` feeds one event to
a dev backend; a bounce or a complaint has to name a send that backend
made, like any other.
**Coaches are never stored** — they are derived from team memberships on
every use, so the coaches list cannot go stale. `log/{YYYY-MM}.jsonl` records
every relayed, held, dropped and bounced message; `quarantine/` holds
metadata and raw MIME for held mail. Player erasure removes the player's
alias and contact, unlinks guardians (dropping any left with no player), and
scrubs held mail, log lines and delivery records; team erasure deletes the
directory and frees the slug. All of it is coach-only over the API.

**Environment.** `BREAKSIDE_MAIL_TRANSPORT` (`ses` | `file` | `none`, default
`none`), `BREAKSIDE_MAIL_DOMAIN`, `BREAKSIDE_MAIL_BASE_DOMAIN`,
`BREAKSIDE_MAIL_ADDRESS_STYLE`, `BREAKSIDE_MAIL_FORWARDS`, `BREAKSIDE_MAIL_REGION`,
`BREAKSIDE_MAIL_INBOUND_BUCKET`, `BREAKSIDE_MAIL_QUEUE_URL`,
`BREAKSIDE_MAIL_CONFIGURATION_SET`, `BREAKSIDE_MAIL_OUTBOX_DIR`,
`BREAKSIDE_MAIL_APP_URL`. The poller only starts when the transport is `ses`
and a queue URL is set. The AWS side is provisioned by
`scripts/setup-mail-aws.sh` (idempotent; prints the DNS records and env
lines); the identifiers it generates live in the private ops repo.

The rules above have these settings, each `BREAKSIDE_MAIL_` and the name
(0 turns a limit off, and gives no share where the number is a team's own
share; a value that is no whole number, or none of the words a setting
takes, stops the server from starting, like that of any other limit):

| Setting | Default | What it is |
|---|---|---|
| `UNVERIFIED_SENDERS` | `hold` | `hold` or `relay`: a known sender's message that nothing ties to its From address |
| `UNVERIFIED_IN_A_ROW` | 3 | messages like that, one after the other, that went out before the next one is relayed without being held; with 0 each one is held |
| `RELEASE_FAILED_CHECKS` | `allow` | `allow` or `refuse`: whether a coach can deliver a message held because the checks speak against it |
| `TEAM_HOURLY_RECIPIENTS` | 1500 | addresses a team's lists send to in an hour |
| `TEAM_DAILY_RECIPIENTS` | 5000 | the same in a day |
| `SERVER_DAILY_RECIPIENTS` | 20000 | addresses all teams' lists send to in a day; keep it under the provider's own daily quota |
| `TEAM_RESERVED_DAILY` | 1000 | addresses a team may send to in a day whatever all teams together have sent |
| `TEAM_RESERVED_AFTER_DAYS` | 7 | days from setting its lists up until a team has that share |
| `SENDER_HOURLY_MESSAGES` | 30 | messages relayed for one sender in an hour |
| `TEST_PER_USER_HOURLY` | 5 | test messages one coach may send in an hour |
| `TEST_SERVER_HOURLY` | 30 | test messages all coaches may send in an hour |
| `MAX_CONTACTS` | 300 | contacts in a team's directory |
| `MAX_ADDRESSES_PER_CONTACT` | 5 | addresses on one contact |
| `MAX_EVENTS` | 30 | event lists in a team |
| `MAX_EVENT_CONTACTS` | 100 | an event list's own contacts |
| `MAX_DIRECTORY_KB` | 4096 | kilobytes a team's whole directory may take up |
| `MAX_HELD_MESSAGES` | 500 | held messages in a team |
| `MAX_HELD_MB` | 100 | megabytes of held mail in a team |
| `MAX_HELD_MB_SERVER` | 2000 | megabytes of held mail in all teams; size it to the data disk |
| `HELD_MB_RESERVED` | 5 | megabytes a team may hold whatever the other teams hold |
| `MAX_UNSENT_ROWS_DAILY` | 500 | rows that messages held or dropped add to a team's activity log in a day, for each kind of sender |

**Local testing.** Run a dev backend with `BREAKSIDE_MAIL_TRANSPORT=file`:
every send lands as `.eml` + `.json` envelope in the outbox dir, and
`POST /api/mail/dev/inbound` (body: a raw RFC 822 message; optional
`?to=addr,addr` envelope) processes a message exactly like a queue delivery.
That endpoint and `POST /api/mail/dev/event` answer 404 whenever sign-in is
required, whatever else is set, so they exist on a dev backend and on no
other server. `test_mail_rules.py` covers the pure rules; `test_mail.py` runs
the relay, API, poller (fake SQS/S3) and erasure hooks end to end;
`test_mail_guards.py` covers Names, the sender check, senders never
verified, odd headers, text that cannot be decoded, what a message costs,
delivering a held message, repeats, the limits, held mail that is full, the
notices, and whose contacts a failure marks. The screen's own rules are in
`tests/unit/mailReasons.test.mjs`, `mailDelivery.test.mjs`,
`mailSearch.test.mjs` and `mailAddressInput.test.mjs`, and
`tests/scenarios/47-held-mail.spec.ts` has held messages, the activity log
and the lookup in a browser.

### Server File Structure

```
breakside_server/
├── main.py              # App wiring only: FastAPI app, CORS, router includes
├── config.py            # Configuration from environment variables
├── narration.py         # AI narration router (token + finalize endpoints)
├── mail/                # Team mailing lists: addresses, policy, rewrite, transport, relay, inbound poller
├── validation.py        # ID validation
├── document_checks.py   # The shape of a game, team, player or event a client sends (§ What the server takes from a client)
├── public_view.py       # What a share link shows, field by field and form by form (§ Share Links)
├── json_response.py     # The API's JSON answer, written even when a stored document holds a value JSON cannot carry
├── image_errand.py      # The process each team-icon errand runs in (§ Team icon fetch)
├── image_fetch.py       # The errand itself: fetch a picture, make an icon (§ Team icon fetch)
├── quotas.py            # Counts and daily allowances (§ How much an account or a team may make or use)
├── requirements.txt     # What the code needs, lowest versions (development)
├── requirements.lock    # The exact set a server runs, with a SHA-256 for every file (§ Python packages)
│
├── routers/             # API endpoints, one APIRouter per group
│   ├── __init__.py
│   ├── _shared.py       # Dual-mode import shim (storage/auth/config re-exports)
│   ├── auth_api.py      # /api/auth/* (me, sync-check, teams)
│   ├── events.py        # /api/events*, /api/teams/{id}/events
│   ├── games.py         # /api/games* (sync, list, phase, versions, restore)
│   ├── controller.py    # Controller roles: status/claim/release/handoff/ping
│   ├── shares.py        # Game share links + public /api/share/{hash}
│   ├── invites.py       # Team invites + redeem/revoke
│   ├── mail.py          # Team mailing lists admin (coach-only) + dev inbound endpoint
│   ├── teams.py         # Team CRUD, members, roster, games, active-game
│   ├── players.py       # Player CRUD + games/teams lookups
│   ├── misc.py          # /api info, /health, /api/proxy-image, /api/index/*
│   └── app_redirects.py # Paths outside /api/: redirects to the app's site, no file serving
│
├── storage/             # Data storage layer
│   ├── __init__.py
│   ├── _config.py       # Dual-mode config import (single copy of the dance)
│   ├── file_utils.py    # atomic_write_json + entity_lock (crash/race safety)
│   ├── id_utils.py      # Shared {name}-{hash} ID generation
│   ├── entity_store.py  # JsonEntityStore: shared CRUD for player/team/event
│   ├── json_index.py    # JsonIndex: the look-up files (_index.json), made anew from the records when damaged
│   ├── game_storage.py  # Game versioning, merge, pruning
│   ├── team_storage.py  # Team CRUD operations
│   ├── player_storage.py# Player CRUD operations
│   ├── event_storage.py # Tournament/event CRUD operations
│   ├── user_storage.py  # User account CRUD operations
│   ├── membership_storage.py # Team membership management
│   ├── invite_storage.py    # Invite code management
│   ├── mail_storage.py      # Mailing-list directory, slug index, log, quarantine
│   ├── share_storage.py     # Game sharing management
│   ├── controller_storage.py # In-memory game controller state (single-worker!)
│   └── index_storage.py # Cross-entity index management
│
├── auth/                # Authentication
│   ├── __init__.py
│   ├── jwt_validation.py   # Supabase JWT verification
│   └── dependencies.py     # FastAPI auth dependencies
│
└── tests/
    └── narration/       # Audio-driven narration test harness
        ├── runner.py            # Streams audio → transcript → /finalize → metrics
        ├── test_scenarios.py    # pytest entry point (auto-discovers scenarios)
        ├── tools/
        │   └── generate_synthetic_audio.py   # OpenAI TTS → audio.flac
        └── scenarios/
            └── 001_single_throw/
                ├── transcript.txt   # ground-truth narration
                ├── roster.json      # on-field players + game context
                ├── expected.json    # expected events
                └── audio.flac       # 24kHz mono FLAC, lossless
```

### Data Directory Structure

```
/var/lib/breakside/data/
├── games/
│   └── {game_id}/
│       ├── current.json      # Latest game state
│       └── versions/         # Historical versions
│           ├── 2024-01-15T10-30-45.json
│           └── 2024-01-15T10-35-12.json
├── teams/
│   └── {team_id}.json
├── players/
│   └── {player_id}.json
├── users/
│   └── {user_id}.json        # User profile (synced from Supabase)
├── memberships/              # Team memberships and their index
├── invites/                  # Invite codes
├── events/
│   └── {event_id}.json       # Tournament events
├── shares/                   # Share links
├── mail/
│   ├── _slugs.json           # slug → teamId (routes inbound list mail)
│   └── {team_id}/
│       ├── directory.json    # slug, per-list settings, contacts (coach-only)
│       ├── log/{YYYY-MM}.jsonl
│       ├── delivery/{YYYY-MM}.jsonl   # per-recipient delivery facts, kept ~3 months
│       └── quarantine/{id}.json + {id}.eml
├── index.json                # Cross-entity index
├── erased.json               # Erased player and team IDs, as digests (§ Erasure)
├── deleted-accounts.json     # Accounts deleted in the last eight days, as digests (§ Erasure)
├── account-deletions-unfinished.json   # Only while an account deletion runs, or after one that did not finish (§ Erasure)
└── signing-keys.json         # Last key set that loaded, public keys only (§ Token verification)
```

**Ops rule: never run servers or scripts that touch `/var/lib/breakside/data`
as root.** The API runs as the `breakside` service user; anything created by
root (a dir, a `versions/` folder, an index file) is root-owned and the
service user can no longer write inside it. This caused a real incident
(2026-07-03): one root-owned `versions/` dir made every sync of that game 500
with `PermissionError`. Always run one-off scripts/servers as the service
user (`sudo -u breakside ...`), and fix damage with
`chown -R breakside:breakside /var/lib/breakside/data`. Two server-side
guards now exist, but prevention still beats them: at startup the app probes
the data dir and refuses to boot if it isn't writable (unwritable *nested*
dirs are logged as prominent ERRORs without blocking startup — see
`storage/file_utils.assert_data_dir_writable`, called from the lifespan in
`main.py`), and a failed version-backup write no longer fails the sync (see
below).

### API Endpoints

#### Games
- `POST /api/games/{game_id}/sync` - Sync complete game state
- `GET /api/games/{game_id}` - Get current game state
- `GET /api/games` - List the games of the caller's teams (list metadata includes each game's `phase`)
- `PATCH /api/games/{game_id}/phase` - Update only a game's `phase` label (retroactive event-phase labeling). Metadata-only write — does **not** create a version backup like a full sync does
- `DELETE /api/games/{game_id}` - Delete a game, with its version backups and its share links, and take it off its event's list (§ Share Links, "How long a link lasts")

#### Teams
- `POST /api/teams` - Create a team, or update one by ID (the roster is admitted entry by entry: § Player records and rosters)
- `GET /api/teams/{team_id}`, `PUT /api/teams/{team_id}` - Get / update a team
- `GET /api/teams` - List the caller's teams
- `DELETE /api/teams/{team_id}` - Delete a team that has nothing but members; `409` for one with games, events, share links or email lists (§ Erasure)
- `GET /api/teams/{team_id}/erase-preview`, `POST /api/teams/{team_id}/erase` - What erasing the team would remove / erase it (§ Erasure)
- `GET /api/teams/{team_id}/players`, `/games`, `/active-game` - The team's players, games, and the game being scored now
- `GET /api/teams/{team_id}/events` - List a team's tournament events

#### Events
- `POST /api/events` - Create a tournament event
- `GET /api/events/{event_id}` - Get an event
- `PUT /api/events/{event_id}` - Update an event (name, defaults, roster, `phases`)
- `DELETE /api/events/{event_id}` - Delete an event and its share links (its games become standalone, and keep theirs: § Share Links, "How long a link lasts")

#### Players
- `POST /api/players` - Create a player, or update one by ID
- `GET /api/players/{player_id}`, `PUT`, `DELETE` - Get / update / delete one record (delete only unlinks: § Erasure)
- `GET /api/players` - List the players of the caller's teams
- `GET /api/players/{player_id}/games`, `/teams` - Where the player appears, among the caller's own teams
- `GET /api/players/{player_id}/erase-preview`, `POST /api/players/{player_id}/erase` - What erasing the player would rewrite / erase them (§ Erasure)

#### Index and administration (server admins)
- `POST /api/index/rebuild` - Rebuild cross-entity index
- `GET /api/index/status` - Index status
- `POST /api/erased/clear` - Take one player or team ID off the list of erased IDs (§ Erasure)

#### Versions
- `GET /api/games/{game_id}/versions` - List all versions
- `GET /api/games/{game_id}/versions/{timestamp}` - Get specific version
- `POST /api/games/{game_id}/restore/{timestamp}` - Restore to version

#### Feedback
- `POST /api/feedback` - Email the support inbox a signed-in user's message (`{message, diagnostics}`); see § Team mailing lists, In-app feedback

#### Authentication
- `GET /api/auth/me` - Get current user profile (requires auth)
- `PATCH /api/auth/me` - Update current user profile
- `GET /api/auth/me/delete-preview`, `DELETE /api/auth/me` - What deleting the account would remove / delete it (§ Erasure)
- `GET /api/auth/teams` - List teams user has access to

#### Memberships
- `POST /api/teams/{team_id}/invites` - Generate invite code (`role`: `coach` | `statkeeper` | `viewer`)
- `POST /api/invites/{code}/redeem` - Redeem invite code
- `GET /api/teams/{team_id}/members` - List team members
- `DELETE /api/teams/{team_id}/members/{user_id}` - Remove member

#### Team mail (coach-only; see § Team mailing lists)
- `GET /api/teams/{team_id}/mail` - The admin view: settings, addresses, lists with current recipients, contacts, roster aliases, members, quarantine count
- `POST /api/teams/{team_id}/mail` - Create the directory (`{slug, displayName?}`) or change slug / display name
- `PATCH /api/teams/{team_id}/mail/lists/{kind}` - Per-list `enabled`, `postPolicy`, `subjectTag`, `replyTo`
- `POST/PATCH/DELETE /api/teams/{team_id}/mail/contacts[/{id}]` - Directory contacts (guardian / player / manager / other)
- `POST /api/teams/{team_id}/mail/aliases/sync` - Give roster players without an address one
- `GET /api/teams/{team_id}/mail/quarantine[/{id}]`, `POST …/{id}/release`, `DELETE …/{id}` - Held mail; a release that cannot be made as things stand answers 409 with the reason in `detail`, and the message stays held
- `POST /api/teams/{team_id}/mail/lookup` - What the lists do with mail from and to one address (`{"email"}`; by GET with `?email=` for older copies of the app)
- `GET /api/teams/{team_id}/mail/log?limit=` - Activity log; each tracked send carries its delivery counts
- `GET /api/teams/{team_id}/mail/log/{log_id}/delivery` - One message, recipient by recipient: delivered (and how long it took), delayed, bounced, or no report yet
- `POST /api/teams/{team_id}/mail/test` - Email the requesting coach from the team address (429 past the hourly limit)
- `POST /api/mail/dev/inbound` - Dev backends only: process a raw message as if received
- `POST /api/mail/dev/event` - Dev backends only: process a provider delivery / delay / bounce event

#### Game Control (writes: Coach or Stat Keeper of the game's team)
- `GET /api/games/{game_id}/controller` - Get controller state (roles, pending handoffs)
- `POST /api/games/{game_id}/ping` - Ping to keep role alive; returns controller state + `connectedCoaches` list, and change stamps of the game, its event and its team
- `POST /api/games/{game_id}/claim-active` - Request Active Coach role
- `POST /api/games/{game_id}/claim-line` - Request Line Coach role
- `POST /api/games/{game_id}/release` - Release current role
- `POST /api/games/{game_id}/request-handoff` - Request handoff of a role from current holder
- `POST /api/games/{game_id}/handoff-response` - Accept or deny a handoff request

#### AI Narration
- `POST /api/narration/token` - Mint an ephemeral OpenAI Realtime API session token (so the browser can open a WebSocket without seeing the real API key)
- `POST /api/narration/finalize` - Run the slow-pass: take the accumulated transcript + roster + game context, return a list of `ADD` operations from Claude describing the events found in the narration
- `POST /api/narration/lineup` - Work out the next line from a spoken line call (§ Lineup Narration)
- `POST /api/narration/squads` - Work out the two squads of a scrimmage from a spoken call (§ Squad Narration)

All four are for a caller who may record (Coach or Stat Keeper), bound what one request may carry and count how many reach a provider: § Narration limits.

---

## Data Model

### Names in examples, fixtures and test data

**Never commit a real player's name.** Breakside is coached by the people who
build it, so real rosters leak in easily — sample teams, test fixtures, prompt
examples, mockups, screenshots, commit messages. Everything in the repo uses one
canonical fictional roster, the same one the landing-page screenshots show:

| # | Name | | # | Name |
|---|---------|---|---|---------|
| 7 | Alice | | 5 | Hank |
| 11 | Bob | | 14 | Iris |
| 3 | Charlie | | 8 | Jake |
| 22 | Dana | | 2 | Kris |
| 9 | Eve | | 17 | Mia |

Extend with Nora / Omar / Sam / Tara / Wes / Zoe, and `Morgan Vale` ("MV")
where a full name is needed. Teams are `Team A`…`Team I`; `Breakside` vs
`Rival City` in user-facing screenshots; team symbols `BRK` / `RVL`.

Two standing exceptions, both deliberate:

- `breakside_server/tests/narration/scenarios/001`–`021` use their own
  synthetic roster (Alice / Bob / Carla / Daniel / Ella / Felix / Gina, plus
  Cara / Sky / Hannah). Each scenario's `audio.flac` **speaks** those names, so
  renaming the fixtures would desync them from the audio and silently break the
  eval. Leave them alone, and mirror that roster in the prompt examples in
  `breakside_server/narration.py` that describe it.
- `Dave` / `David Luebke` appear as the author's own name — the LICENSE
  copyright, `Coach Dave` signup placeholders, `Dave L.` invite copy, and
  review-doc prose. Those are intentional, not leaks.

Recorded audio is the one thing a find-and-replace cannot fix. If you hand-record
a narration scenario, call the generic roster out loud.

### Entity IDs

Human-readable IDs with collision-resistant hash suffix:

```javascript
/**
 * Generate a short, human-readable ID
 * Format: {sanitized-name}-{4-char-hash}
 * Examples: "Alice-7f3a", "Sample-Team-b2c4"
 */
function generateShortId(name) {
    const safeName = name
        .replace(/[^a-zA-Z0-9\s-]/g, '')
        .replace(/\s+/g, '-')
        .substring(0, 20)
        .replace(/-+$/, '');
    
    const hash = Math.random().toString(36).substring(2, 6);
    return `${safeName}-${hash}`;
}
```

**Collision Handling:**
- On sync, if ID exists with different data, append 2 more chars
- Example: `Alice-7f3a` collides → try `Alice-7f3a2b`
- Extremely rare with 4-char hash (1 in 1.6M chance per name)

**What the server takes as an ID** (`breakside_server/validation.py` `is_valid_id`, the one rule for every kind): text of 1 to 200 characters (`MAX_ID_CHARS`), letters, digits, `_` and `-` only, not starting with `_` (the server keeps its own files under such names), and not the name of something every JavaScript object inherits (`__proto__`, `constructor`, `toString` and the like), since IDs are used as object keys in the app. Anything else in a path or a body is a `400`; in a stored list it is passed over. A game's ID is made of its date, both team names and a time stamp, so the limit allows the two names about 170 characters together.

### point.players entries: names OR ids (data eras)

`point.players` (and `substitutedOutPlayers` / `substitutedInPlayers`) store
bare strings with no `{name, id}` structure, and what those strings *are*
varies by data era:

- **names** — older games and locally-picked lines (checkbox flows)
- **player ids** — games whose lines came through `pendingNextLine` sync
  (e.g. the Nov-2025 Team D tournament)
- **stale names** — a player renamed or removed mid-game leaves the old
  name frozen in earlier points

**Never resolve these entries with a raw `getPlayerFromName()`** — an id-era
or stale entry comes back `undefined`, which has variously meant dead
Proceed buttons (pull/score dialogs) and player rows silently vanishing
(Full PBP, Field rail). Route through the helpers in `utils/helpers.js`:

- `buildPointPlayerLookup(game)` — entry → `{player, name, obj}` for UI that
  renders player buttons/chips from `point.players` (`obj` is always safe to
  render or record an event against; it falls back to `playerStub(name)`)
- `buildPointMembership(game)` — rename-proof onLine/subbedOut/played tests
- `buildPlayerNameResolver(game)` — entry → stable stats key (stats layer)

Related: button labels may carry jersey-number suffixes
(`formatPlayerName`), so match buttons on `dataset.playerName` (canonical
current name), never on `textContent`.

### Server-Side Index

Cross-entity index for efficient queries:

```json
{
  "lastRebuilt": "2024-01-15T10:30:00Z",
  "playerGames": {
    "Alice-7f3a": ["game_id_1", "game_id_2"],
    "Bob-2d9e": ["game_id_1"]
  },
  "teamGames": {
    "Sample-Team-b2c4": ["game_id_1", "game_id_2"]
  },
  "gameRoster": {
    "game_id_1": ["Alice-7f3a", "Bob-2d9e", "Charlie-4k1m"]
  }
}
```

**Rebuild Logic:**
- Scan all games, extract player IDs from roster snapshots
- Scan all teams, extract player IDs
- Takes ~1 second for hundreds of games
- Triggered via `POST /api/index/rebuild` or automatically if missing

**The index follows the files:**
- A game's sync puts it on the lists. Deleting the game takes it off all
  three, and its roster with it; erasing a team takes the team and its games
  off.
- The two lists the API makes from the index (`GET /api/teams/{id}/games`,
  `GET /api/players/{id}/games`) name only games that are stored, whatever
  the index says.

Memberships, invites and share links each have a look-up file of their own
(`_index.json` in their folder, `storage/json_index.py`), and so have the
addresses of the email lists (`mail/_slugs.json`). The memberships' one
files every membership twice, under its team and under its user, and every
look-up goes from an entry to the membership's file. An entry with no file
behind it is therefore nobody's membership: no role, no place among the
team's members. Erasing a team, deleting one and deleting an account each end
by taking out whatever is still filed under that team's or that account's ID,
so the index does not name it afterwards.

The share links' one files a link under its hash, which is what a guest's
request brings, and under the game or the event it opens. Deleting a game or
an event deletes its links, the records and what is filed about them (§ Share
Links, "How long a link lasts"). Erasing a team ends by taking out every entry
that leads to no record, whosever it was, there and from the invites' one.

**The records count; a look-up file only says where to look.** Who is on a
team, and as what, is what the membership's own file says, and what a code
opens is what the invite's own file says. A look-up file holds nothing that
cannot be worked out from the records. So one that cannot be used is made anew
from them at once, by whichever request comes across it first, reader or
writer, under the lock that every writer holds (`JsonIndex.load`). It cannot be
used if it may not be opened, is torn, is not text or holds something else, or
if it is missing while records are stored. The log says once that it happened.
Such a file is never taken for an empty one: that would put everybody on no
team, and the next new membership, written back into it, would make that last.
(The other way would have been to refuse the write until somebody repairs the
file. That stops every new team, member and invite, and every erase, for as
long as it takes, for the sake of a file that says nothing of its own.) A
look-up file that can be made but not written is made for each request: slow,
and right. If the folder of the records cannot even be listed, there is nothing
to make it from. The answer is a `503` then, nothing is written, and the log
names the folder.

**A damaged record** is one whose file is there and does not hold such a
record. It gives nobody anything, and no list stops at it: it is left out, and
the log names it once, by its ID, which is random. An invite's code is never
logged, since it is all that anybody needs to join, nor is the ID of a team or
an account. (A team's email directory is stored under the team's ID, so of a
damaged one the log only says that there is one. The error that is logged when a
message to that team cannot be passed on may have the path in it.) There are two
kinds, and they differ for whoever asks for that very record:

- *Unreadable*: the file cannot be opened, most likely because of its owner or
  its mode (a script that was run as the wrong user). It can come back as it
  was, so "no" would be a guess. The answer is a `503` with `Retry-After`
  (`RecordsUnreadable`, `main.py`), which the app takes as a request to wait. A
  `403` it would take for a refusal, and after five of those it sets the change
  aside for good (§ Offline Support). So somebody whose membership of a team
  cannot be opened is not let in, and is not told that they are not a member
  either (`assert_memberships_readable`): not when they send a game, not when
  they redeem an invite to the team, and not when they create a team under its
  ID. (A check that refuses something for want of a role asks for just that
  role, `get_user_team_role` or `holds_role`. A list of somebody's teams can
  lack one, so whoever needs the whole list, as an erase does, asks first
  whether it can be had: `erase_scope`.) If it is the only membership they have,
  every list that goes by their teams is a `503` as well (`/api/auth/teams`,
  `/api/teams`, `/api/games`, `/api/players`), since an empty one says "no" too:
  the app would show "No teams yet" and offer to create one, and on an error it
  shows what it has saved. A list that is only shorter is sent as it is. What
  this costs: the queue on their device waits at that change, and their changes
  for other teams wait behind it.
- *Broken*: the file is torn, is not text, or holds something else, the copy of
  another record included. Nothing is left in it that could count, so it counts
  for nothing. The person is on the team no more and can join again.

A file among the records that has a name which no record is ever given (the
copy somebody made by hand, a file of the operating system) is not a damaged
record. It counts for nothing, and nothing waits for it.

**Whose a damaged record is**, only the look-up file still says. So the record
keeps its entries there, also when the file is made anew. They come from the
file that is there, as far as it reads, and from the last one that was whole,
which the server keeps in memory for this. They are entered before those of the
others, so an address name that a damaged directory has goes to no team that did
not have it before. An erase goes by them (§ Erasure). The look-up file also
names the damaged records, under `damaged`. Every request looks at those again,
and the first one that finds a record put right, or gone, makes the look-up file
anew once more.

Both can be lost at once: a record that cannot be opened, and the look-up file
beside it, which the server has not read yet since it was started. Then nothing
says whose the record is. It is nobody's, and the person it is about is told
"no" until somebody puts the file right. That is wrong for one person. The other
way, a `503` for whoever is about to be told "no", would hold up every newcomer
for the sake of one file. It is another matter if there are more such records
than others, because the whole folder has the wrong owner, say. Then nobody is
told that there is nothing of theirs (`JsonIndex.assert_may_say_none`), and no
account is deleted. The addresses of the email lists are stricter, since they
are chosen and not random: while one team's directory cannot be opened and
nothing says whose it is, no team can take a new address name, for itself, an
event list or a player. It could be that team's. What a torn one had is free. If
somebody puts it right after another team has taken its name, or the address of
one of its event lists, the older of the two directories has that address again
once both can be read, and the log says so. The other team keeps the rest of its
own (which is nothing if the two have the same name) and has to choose another
name for what it lost. Its coach is told on saving the settings of the email
lists, if that is the team's own name. A player's address is not looked at then:
mail to one that another team has taken by now goes to that team.

**Two memberships of one team.** Somebody whose membership is broken is on no
list and can join again. Once the first file is put right, they have two. They
are on the team once, with the stronger role of the two, since both were given
to them and nobody has taken either away. Whoever takes them off the team takes
both (`remove_member`), and a damaged one goes too: it would let them in again
one day. One of which nothing says whose it is has to stay, since it can be
somebody else's. The log names it, for whoever puts it right.

**A look-up file that is whole and wrong** is not noticed. It gives nobody more
than the records do: a membership counts only for the account and the team that
it names itself, an invite only for its own code and team, a share link only
for its own hash and what it opens. But it can lack something, and whoever has
that is told "no".
`rebuild_membership_index` (`rebuild_invite_index`, `rebuild_share_index`)
makes it anew.

**The order of the two writes.** A new membership or invite goes into the
look-up file first and is stored then; a delete takes the record first and its
entries then. Either one, stopped in between, leaves entries that lead nowhere,
and never a record that nothing finds and that counts again once the look-up
file is made anew. For each kind there is one lock (`records_lock`), which
whatever makes, changes or deletes a record holds from reading it to writing
it, so a record that is changed while somebody else deletes it is not written
back. The locks are taken in this order: `tombstones.write_gate()`, the
invites', the memberships'. (A team's address name changes under the lock of
its email directory and then the one of `mail/_slugs.json`, until the directory
is stored: `mail_storage._changing_names`. If it cannot be stored, the two
differ until the settings of the email lists are saved once more, with either
name.) `test_damaged_records.py` pins all of this.

### Roster Snapshots

Games capture player state at game time for historical accuracy:

```javascript
{
  rosterSnapshot: {
    players: [
      {
        id: "Alice-7f3a",
        name: "Alice",
        nickname: "Ace",
        number: "7",
        gender: "FMP"
      }
    ],
    capturedAt: "2024-01-15T10:30:00Z"
  }
}
```

### Event References

Events reference players by ID:

```javascript
{
  type: "Throw",
  throwerId: "Alice-7f3a",
  receiverId: "Bob-2d9e",
  // ... flags
}
```

### Tournament Events and Phases

A `TournamentEvent` groups a team's games (tournament, league, etc.) for aggregate stats and a shared event roster. Stored server-side one JSON file per event (`storage/event_storage.py`), referenced from each game via `game.eventId`.

Events carry an ordered, free-form **phases** list, and each game carries an optional `phase` label:

```javascript
// TournamentEvent
{ id, name, teamId, status, defaults, roster, gameIds,
  phases: ["Day 1", "Day 2", "Bracket"] }   // ordered, free-form

// Game
{ /* … */ eventId: "HS-States-a3f2", phase: "Day 1" | null }
```

- **Retroactive & backwards-compatible.** Both fields default to `[]` / `null`. Games predating the feature read back as `phase: null` ("Unassigned"); events without phases behave exactly as before. The schema-loose JSON storage round-trips both with no migration.
- **Phase writes are metadata-only.** The per-game phase picker calls `PATCH /api/games/{id}/phase` rather than a full game sync, so labeling doesn't spawn a version backup of the whole game.
- **`gameIds` belongs to the server.** A new event starts with an empty list, whatever the request holds. Every game sync adds the game to the list of the event it names (`add_game_to_event`), provided that event belongs to the game's own team; a game that names another team's event is stored as sent and joins nothing. A sync that takes a game out of its event, or names another, takes it off the list it was on; `DELETE /api/games/{id}` takes it out too (`remove_game_from_event`). The lists follow the game as stored: a game's first write is stored as sent and joins the event it names, and a later sync whose play was not stored (another coach holds the play, or the stored copy was the more recent) changes neither list. The game is stored first; a list that cannot be written after that is logged and does not fail the sync. The list has an end, 200 games (`MAX_EVENT_GAMES`, far above any tournament or season of scrimmages): a game past it is stored and still carries its `eventId`, but is not on the list, so the event's share link does not show it. The sync's answer says which it was whenever the game names an event: `eventListed`, and `eventFull: true` when the event had no room (`admin_group_games.py` refuses a batch that does not fit before it writes anything). A list from before there was a limit can be longer; a share link then shows its newest 200. `PUT /api/events/{id}` replaces the rest of the event but keeps the stored `gameIds` (`server_fields` in `storage/entity_store.py`), because the Event Settings dialog, the event roster save and a mid-game player add all send a whole event copied from an earlier fetch: a copy older than a delete would restore the deleted game, and one older than a new game's first sync would drop it. Clients never write the list.
- **Stats are phase-aware.** `getEventPlayerStats`, `getEventRecord`, and `getEventTeamStats` take an optional `{ phase }` filter to scope aggregation to one phase ("Day 1 holds", "bracket-only hockey assists").
- **Editing the event roster during an event.** An event game's Line tab offers `getActiveRoster()` (`store/storage.js`), which reads `currentEvent.roster` live, so the roster a game fields is whatever copy of the event this device holds in `currentEvent`; the game's `rosterSnapshot` is a record, not the source. Three rules keep that copy honest, each a lesson from the first tournament weekend, when players re-checked on Day 2 never appeared on the Line tab. (1) **Events are edited and seeded from the stored copy, never the team list's.** The list hands every card button the event from its last draw, up to a refresh interval behind an edit made on the Event Roster screen or on another device; New Event Game, the Event Roster screen and the Event Settings dialog all start from `getEventFromCloud` (`store/sync.js`), falling back to the list's copy offline. The team is read afresh too: a new event's players are those of the stored team when Create Event is pressed, or of this device's copy while an upload of the team is waiting, or when the stored team cannot be read within five seconds (`freshPlayerIds`, `teams/eventDialogs.js`). The list's copy can be without a player added just before it was drawn, and the event then went without them. The settings dialog matters as much as the rest: its save sends the whole event back, roster included, so a stale copy there put the old roster back. The roster save itself returns through `showSelectTeamScreen()` so the list is redrawn before the next tap. (2) **Game entry refetches the event every time, and the ping reports when it moves** (`refreshCurrentEvent`, `game/gameScreenSync.js`). The entry refetch is no longer only for a missing or other event's `currentEvent`; and `POST /api/games/{id}/ping` carries `eventStamp` (the stored event's mtime, beside `gameStamp`), so the first ping after any PUT has every coach in the game refetch the event, redraw the Line tab when the roster differs (`eventRosterDiffers`, `utils/gameRoster.js`) and see a toast naming who was added or removed (`describeEventRosterChange`). An edit still on the sync queue (saved offline) is left alone since the stored copy predates it. The baseline is the first ping after entry, so an edit that lands between the entry refetch and that ping is not noticed until the next move of the stamp (seconds; the entry refetch covers everything before it). The auth dependency leaves the parsed game on `request.state.game`, so the ping reads `eventId` without a second parse. (3) **The in-game menu's Event Roster + Stats** (an event game, coaches only; `openEventRosterFromGame`, `game/gameScreenEvents.js`) opens the same screen over the live game, `showEventRosterUI(event, { returnTo: 'gameScreen' })`: Back returns without saving, Save persists (`persistEventRoster` pushes the result into `currentEvent` synchronously), then `applyEventRosterToLiveGame` grows the game's snapshot with anyone now on the roster (`mergeRosterSnapshot`, `store/models.js` — additive, so a player taken off stays listed in Review, with a fresh `capturedAt` so `_adopt_newer_squad` keeps the grown snapshot whoever syncs it) and prunes the planned lines of anyone taken off (`pruneLinesToSquad`); a point already on the field keeps its line. A save the server cannot be reached for is kept on this device and queued (`syncEventToCloud`), with a toast, because a sideline has no reliable signal. The injury-sub and Correct Lineup dialogs offer the whole team roster regardless (`substitutableRoster`), which is why Correct Lineup was the workaround. Review and the per-game export list the snapshot plus anyone with stats the snapshot lacks (`summaryRosterPlayers`, `utils/gameRoster.js`): a game started from a stale copy before 2.13.0 never grew its snapshot, and listing only the snapshot hid such a player's whole game; the same rule covers a mid-game team add and a Correct Lineup name in any game.

#### Team list groups

Events, the Scrimmages group (§ Intrasquad Scrimmages) and each scrimmage inside it render through one frame, `buildGroupCard` in `teams/teamList.js`: a header whose top row (name, record, chevron) toggles the group, a button row and a body that hide while it is collapsed, so a closed group is one line. Standalone games are not groups. **Order**: the Scrimmages group leads the card whatever its age, then events and standalone games interleaved newest first (an event by its newest game, else its creation). Which groups start open is the pure rule in `store/teamListGroups.js` (unit-tested): among a team's events and its Scrimmages group, the newest by activity and any with a coach in a game right now; but the Scrimmages group (`yieldsToNewer`) starts collapsed when anything listed below it is newer, a standalone game included, so a newer game is never pushed down the screen by an open group of older scrimmages; the same rule again among the scrimmage sub-cards. A coach's toggle is remembered for the session in a module-level Map keyed `teamId|event:<id>` (and `|scrimmages`, `|scrimmage:<id>`), the same contract as the team cards' own expand state: the list redraws every few seconds and must not close a card under a finger. Scrimmages are deliberately *not* stored as a `TournamentEvent`: the two squad-games already say everything about themselves, an event's unit is the single game (the pairing into one scrimmage is what the card exists to show), `eventId` would pull the squad-games into every event consumer (the Line tab's event stats, event roster, `startNewEventGame`, the admin grouping script), and creation would need the server. The reuse is at the rendering layer only.

### Intrasquad Scrimmages

A scrimmage is a practice game between two squads drawn from one team's roster, tracked by two coaches at once (one per squad) and kept apart from the team's games and events. It is stored as **two ordinary Game objects, one per squad, linked by a shared `scrimmageId`** — there is no scrimmage entity on the server, no new endpoint, and nothing new to sync. Pure rules in `store/scrimmage.js` (unit-tested in `tests/unit/scrimmage.test.mjs`); the dialog and Game construction in `teams/scrimmageDialogs.js`; the card in `teams/teamList.js`; the stats screen in `teams/scrimmageStats.js`; the e2e loop in `tests/scenarios/18-intrasquad-scrimmage.spec.ts`.

```javascript
// Game — three fields, null on every real game
{ /* … */ scrimmageId: "Scrimmage-2026-09-27-ab12",
          scrimmageSquad: "X" | "Y",
          scrimmageName: "Tuesday practice" | null,
          team: "Dark",  opponent: "Light",           // this squad, the other squad
          rosterSnapshot: { players: [ /* this squad only */ ] } }
```

- **Each half is a normal game from its squad's side.** `team` is this squad's name, `opponent` the other's, `rosterSnapshot` this squad's players, `startingPosition` from which squad pulls first. Everything downstream — line selection, the three play-by-play modes, undo, the point clock, `accumulateGameStats`, sync and versioning, the controller roles, Review, share links — runs unchanged. The one in-game switch is `getActiveRoster()` (`store/storage.js`): for a squad-game it returns the snapshot resolved to live Players (`squadRoster`), checked before the event branch so a stale `currentEvent` can never widen a squad. The injury-sub and correct-lineup dialogs read the same roster in a scrimmage; the header shows the squad names on both sides where the team icon and "Them" would be (`getSquadIdentityDisplay`: large when six characters or fewer, else the small text style clipped by CSS — never the "Them" fallback, since both squads are this team); a player added mid-scrimmage is appended to the tracked half's snapshot (a squad edit — see below).
- **Squad names are a team setting.** `Team.squadNames` (`{X, Y}`, or null for the defaults Dark / Light; `teamSquadNames()` in `store/scrimmage.js` normalizes either) is edited in Team Settings → *Scrimmage Squads*, and New Scrimmage starts from it — the names a coach types there are saved back to the team when the scrimmage starts (`squadNamesChanged`; a stat keeper's names go on the two games only, since the team is not theirs to edit), so a team that scrimmages in orange and black pinnies says so once. Serialized and synced like `sets` (storage.js, sync.js's two server-merge branches); the team POST stores the body as given, so no backend change. Edit Squads reads the names from the games, as before. The names are also what squad narration listens for (§ Squad Narration).
- **Narrating the squads**: the mic FAB drives the picker while it is open — § Squad Narration. The dialog exposes a seam for it, `getSquadDialogContext()` / `applyNarratedSquads()`, and announces itself with `breakside:scrimmage-dialog`. For narration's collective phrases the dialog also keeps `state.pinned`: the ids the **coach** put on a squad (a tap, a narrated name, a narrated count) as opposed to ones Auto dealt there. It is invisible; a tap pins or un-pins, Clear and a voiced clear empty it, Auto leaves it alone, and Edit Squads opens with everyone on a squad pinned, so "everyone else on Light" cannot reshuffle a scrimmage that is already being played.
- **Both halves are created together**, by whichever coach opens New Scrimmage, and both are synced (`saveAllTeamsData` pushes the current game; the other half is pushed explicitly). The tracked half is pushed last onto `team.games` because `currentGame()` is the tail. The other coach opens the team and taps **Track** on their squad — that is `resumeCloudGame` on an ordinary game. Solo tracking is fine too: an untracked half simply stays at 0–0 with no points.
- **Two coaches per squad** need nothing extra. The controller state (Active Coach / Line Coach, connected-coach detection, handoffs, the line merge, the authoritative-writer rule on sync) is keyed by game id and never reads `scrimmageId`, so two coaches who Track the same squad are two coaches in one game. Consequences: each needs their own coach account (one account twice is the "open twice" warning, not two roles), and a role belongs to one squad-game — helping the other squad means leaving this game and joining that one, which releases the role (or the stale-claim timeout does).
- **Dealing squads** (`autoFillSquads`; the dialog's **Auto** button, and the deal a new scrimmage opens with): like the Line tab's Auto it fills only the empty spots, one pick at a time — each pick to the smaller squad (X first when level, then alternating) — and weighs the two Auto factors that mean anything before a game, position and O/D line, in the order the coach set in Advanced Settings (`autoLine.priorityOrder`; rest and playing time are skipped). A scrimmage builds two lines that should mirror each other rather than one line for a known side, so each factor is read as balance *across* the squads: the picking squad takes whoever it trails the other squad in, gender first (as the ratio comes first on the Line tab), then position (hybrid and unset are a group of their own), then O/D line (Crossover and unset likewise), so every group ends within one of even. Ties are random, as on the Line tab (both shuffle their candidates once through `utils/shuffle.js` and let the first of a tie win), because **Clear** then **Auto** is how a coach gets a fresh deal; with no roles set the deal is exactly a uniform random balanced split, checked against one over 20,000 deals. Players already on a squad stay put and count toward the balance. A "here today" box by each name (ticked by default) marks absentees and injuries: unticking takes the player off both squads, disables their picks, and Auto skips them; nothing about it is stored — a player is simply on neither snapshot. No gender-ratio rule is applied to a squad-game (`alternateGenderRatio: 'No'`).
- **The team list** groups the team's game summaries with `groupScrimmages`, keys the real games through `withoutScrimmages`, and renders one **Scrimmages group** per team — a collapsible card in the games list like an event's (§ Team list groups), titled with the count, carrying the all-scrimmages **Scrimmage stats** button, and holding one collapsible sub-card per scrimmage: label (or just the date) and the score on the toggling row; **Stats**, **Squads**, **End Scrimmage** and delete-both on the button row; a Track / Review row per squad in the body. The team header's Scrimmages button opens the card and the group in place (`revealScrimmagesGroup`) rather than a screen. The score is read from whichever half has recorded points; only when *both* halves have points and disagree is the mismatch shown (`scrimmageScores`) — each squad's own reading, flagged, with a hint line under the squad rows — since each coach records the full score independently and a missed point is the honest state, not something to reconcile silently.
- **Ending** a scrimmage from the card (`endScrimmageWithConfirm`) ends both halves: this device's copies are stamped first, then each half by `PATCH /api/games/{id}/end` (`endGameOnCloud`; an `end` sync-queue type when offline) — a metadata PATCH for the same reason as the squad edit, since the coach pressing End tracks at most one half and holds a stale copy of the other. The server keeps the first end it is given, and `save_game_version` keeps a `gameEndTimestamp` held by either side (`_adopt_game_end`), so the tracking coach's in-flight sync of a pre-end copy cannot un-end the game — and, as a side effect, a Line Coach's own End Game (a non-authoritative sync) now reaches the server too. A coach still tracking a squad is returned to the team list by their next refresh, as when another coach ends the game from inside; `refreshPendingLineFromCloud` checks the end before its no-pending-line early return, because an End Scrimmage can land on a game whose Line tab was never touched. In-game **End Game** on a squad-game ends the other half too (`endOtherScrimmageHalves`, after the usual end of its own: the sibling is found on this device, else in the server's game list), so a scrimmage ends as one thing from wherever it is ended. `list_all_games` (server) and the offline summaries (`localGameSummary`, `store/localTeamView.js`) all carry the three fields — the server must be deployed before clients, or squad-games list as plain "vs Light" games.
- **Stats stay out of the team's record.** `getTeamPlayerStats` (Roster + Stats "All-time") and the all-time export skip scrimmage games, on the summary and again on the loaded game. The **Scrimmage Stats** screen (team card → Scrimmages, or a card's Stats) aggregates every squad-game of every scrimmage — or one scrimmage — through the same `getGamesPlayerStats` / `getGamesTeamStats`, the same column set, Connections, and an Export (`buildScrimmageWorkbook`: a sheet per scrimmage, or per squad for one scrimmage). Rows are everyone on a snapshot in scope, so a player who sat out a practice is absent from that practice's table rather than shown as zeros.
- **Editing squads after creation** (a card's **Squads** button, or **Edit Squads** on the in-game menu of a squad-game) reuses the New Scrimmage picker over both halves: move players, sit them out, shuffle, rename the squads, relabel — and add a player to the roster from the dialog (`addPlayerToRoster`, `teams/rosterManagement.js`, shared with the roster screen; a late arrival no longer costs the assignments already made) or tap a name to open Edit Player. The dialog starts from the truth: this device's live Game for the half it is tracking, the server's document for the other (a local copy may date from creation). **A half's squad definition is four fields — `rosterSnapshot`, `team`, `opponent`, `scrimmageName` — versioned together by `rosterSnapshot.capturedAt`**: every edit rewrites the whole snapshot with a fresh stamp (`squadPatch`), and the newer definition wins wherever two copies meet. Edits reach the server by `PATCH /api/games/{id}/scrimmage` (`patchScrimmageGame`; a `squad` sync-queue type when offline), never a full sync — the editing coach is usually not in the game being edited, so their copy of its play data is stale and a sync would either roll the game back or be ignored. `save_game_version` keeps the newer definition on every sync (`_adopt_newer_squad`), which is what lets the edit survive the Active Coach's next full sync of the copy their phone held; the PATCH bumps a stamp that is not newer than the stored one (a phone whose clock runs behind) and returns the stored definition. Both in-game refresh paths, the Active Coach's included, adopt a newer server definition (`adoptServerSquadDefinition`) and dispatch `breakside:squad-changed`; the game screen prunes the planned lines of anyone who left (`pruneLinesToSquad`, fresh per-line stamps so the prune wins the merge), redraws the header, Line tab and PBP state, and shows a toast built by `describeSquadChange`. **Mid-point policy: a point already on the field keeps its line** (those players were on the field for this squad) and the new squad plays from the next point; the toast says so. The sub dialog lists anyone on the field who has since left the squad, so they can be subbed out on purpose rather than dropped. A player added mid-game from the roster screen is still appended to the tracked half's snapshot, now with a fresh stamp — it is a squad edit like any other.
- **Deleting** a scrimmage deletes both games and forgets them locally (`forgetLocalGames`): a deleted game left at the tail of `team.games` would be re-created by the next `saveAllTeamsData()`, because the sync endpoint creates what it does not find. The per-game delete on the list got the same guard.

### Scrimmage variations

A scrimmage (above) can be played under a **rules variation**: the practice formats a standard game cannot express. Pure rules in `store/scrimmageRules.js` (unit-tested in `tests/unit/scrimmageRules.test.mjs`); the in-game decisions land in `game/gameLogic.js`; the two Simple-panel controls in `game/scrimmageVariations.js`.

```javascript
// Game — the same object on both squad-games; null on real games and plain scrimmages
{ scrimmageRules: { variation: "tenPull", twoPointPlays: false, puller: "X" } }
// Point — the variation state
{ pendingConversion: "team" | "opponent" | null,   // scored, must convert (double score / extra point) or on an unbanked run (Bank)
  pendingValue: 0,                                  // what that side has at stake: 1 under a conversion rule, the unbanked run under Bank
  pointValue: 1,                                    // what the winner earned: 2 for a two-point play or a converted extra point, the banked run, 0 for NO_SCORE
  banked: false }                                   // the point ended on a Bank (no event marks it; Undo needs this)
```

- **The variations are rows of `VARIATIONS`**, each a label, a hint and a few knobs: `possessionLimit` (the point is over once that many possessions have been played, whoever has the disc), `fixedPuller` (the squad in `rules.puller` pulls every point) and `conversion` (`'double'` — a score counts only once the scoring squad brings the disc out and scores again, a turn voids it and play goes on; `'extraPoint'` — a score counts for one, the scoring squad gets one more possession worth a second point, the point ends either way). Shipped: **Ten-pull drill** (limit 2, fixed puller: the receiving squad has one possession, on a turn the pulling squad has one, then the pull is repeated), **Ten possessions** (limit 1, fixed puller; swap the puller in Game Settings when it is the other squad's turn), **Double score**, **Extra point**, **Bank** (`conversion: 'bank'`, `noPull`: one squad has the disc from outside the endzone; each score adds to their unbanked run, held in `pendingValue`, and a chooser then asks **Bank N** or **Press on**; a bank ends the point for the run and the other squad takes the disc, no pull; a turn forfeits the run and play goes on — the other squad's run starts in the same point, so a point is everything up to a bank). **Two-point plays** is an independent toggle that combines with any of them: a checkbox on the Score Attribution dialog (and a one-or-two chooser behind They Score) worth a second point on the score that ends the point — a huck, a cross-gender throw, a possession everyone touched; the coach's call. A new variation is a new row; a new kind of rule is a new knob, read in the few functions below.
- **One scoring entry point.** Every surface that used to call `updateScore(side); moveToNextPoint()` — the Score Attribution dialog, Simple's They Score, the possession core's scoring throw and Callahan, narration — now calls `recordScore(side, { twoPoint })`, which applies `scoreOutcome` first: end the point for `value` points (the plain case), or set `point.pendingConversion` and leave the point live. `updateScore(winner, value)` itself accepts `NO_SCORE` (`'none'`) for a rep nobody scored: the point ends, the score is untouched, and per-player points won/lost are left alone (`game/pointStats.js`). Every turnover-type event (`createTurnover`, a non-Callahan `createDefense`, their narration twins) ends with `settlePointAfterTurnover()` — `turnoverOutcome`: a pending conversion is missed (double: voided, play on; extra point: the point ends at one), or the possession limit is reached (the point ends with `NO_SCORE`). A possession count is only there in Full and Field, so the Simple panel shows a **No Score** button under a possession limit, a **Missed** button while a conversion is pending, and **Bank N** / **Turnover** while a run is unbanked (`manualControls`, two button slots); hidden otherwise. `bankPendingPoints` ends the point with `banked: true`, and `startNextPoint` skips the pull dialog and starts the clock at once under `noPull`. Full/Field's O&D state after our pending score is offense with no holder (`reconstructState`): we bring it out.
- **The fixed puller** is one early return in `determineStartingPosition` (`fixedPointStart`: 'defense' for the pulling squad's half, 'offense' for the other), so the Line tab's O/D default, the pull dialog and the clock arming all follow. Each half stores the same `puller` key and reads its own side from `scrimmageSquad`.
- **Scores are sums of point values.** `game.scores[winner] += pointValue` on the way in; `revertPointScore` and both undo branches subtract `pointValueOf(point)`; the load-time recount in `store/storage.js` (`recountScores`) and the Line tab's running scores, the Review log's "Current score" lines, the Game Flow chart and the flow export all count `pointValue` and skip `NO_SCORE`. A no-score rep is a `'noScore'` kind on the chart (hollow dashed marker) and "Point over — no score" in the log; `classifyPoint` returns `'noScore'` for it and the O/D plus-minus skips it.
- **Undo** knows two more states: our pending score is the last event, so popping it takes it back; their pending score left no event, so Undo on a live point with `pendingConversion === 'opponent'` takes it back without popping anything (Branch 0 in `game/undoLogic.js`). "Taking back" (`takeBackPendingScore`) clears a conversion pending, and under Bank drops the run by one point, clearing it at zero (a two-point score takes two taps). A bank left no event either, so a point with `banked` reverts its score without popping the scoring throw before it (Branch 1), and comes back as the whole run unbanked; a point that ended on a conversion comes back as "pending for the side that won" — the state before the deciding score or the miss.
- **Where the rules are set.** The New Scrimmage dialog (a Variation select, a Two-point plays box; the pull toggle reads "Pulls every point" under a drill and "Starts with the disc" under Bank, where the *other* squad is the one starting on defense) writes the same rules onto both halves. In-game **Game Settings** shows the same three controls for a squad-game and writes **this half only** on Apply — the other coach sets theirs the same way. Prototype limits, deliberate: the rules are not part of the squad definition PATCH, so a mid-game change does not reach the other half; the two-point box counts only on the score that ends the point (a two-point first score under double score is not remembered); under extra point, a They Score while our conversion is still pending ends the point at one for us and does not record their score (the toast says so — tap Missed first).

### Derived Statistics

All stats are computed on demand from the event stream — none are stored on players. The live aggregation path is `utils/eventStats.js` (the older `utils/statistics.js` is legacy):

- **Player stats** (`accumulateGameStats`): goals, assists (the scoring `Throw`'s explicit `assist` holder when set, else its thrower; every stats and undo path follows the same rule), **hockey assists** and **huck hockey assists** (a hockey assist whose throw was a huck — counted in the HA total too), completions, completion %, hucks, defensive plays, turnovers, +/-, points/time played.
- **Hockey assists are the coach's call.** The Score Attribution dialog (`playByPlay/scoreAttribution.js`) carries a line — *Credit [player] with a hockey assist* and, under it, *Huck hockey assist?* — whose dropdown lists the point's players minus the goal thrower and receiver. It is pre-selected to whoever threw to the goal thrower (the last completion of the current offensive possession, with the box checked and the huck box following that throw's flag) when such a throw is on record; a turnover or block since it, an Unknown thrower, or a thrower pick that did not catch it leaves the box unchecked. Simple mode records no throws, so there the line always starts unchecked and the coach names the player before tapping thrower and receiver (which auto-commits). The call lands on the scoring `Throw` as `hockeyAssist` (a Player reference, serialized as name + `hockeyAssistId` exactly like `assist`), `hockeyAssistHuck_flag`, and `noHockeyAssist_flag` for an explicit *none*; `summarize()` appends "(hockey assist: X)" to the log line. `accumulateGameStats` credits the explicit holder, credits nobody on `noHockeyAssist_flag`, and for a score carrying neither — every game recorded before this, narrated scores, and the direct `createThrow` paths — falls back to the thrower of the previous `Throw` in the possession, so older numbers do not move. The field rides along everywhere `assist` does (hydration, the name resolver, Correct Lineup, `eventAmend`'s player fields, the erasure scrubber, the id-migration scripts). Not editable after the fact: the replay editor's sheet exposes neither assist nor hockey assist.
- **Team point classification** (`classifyPoint`): each completed point is one of `break` (scored on D), `cleanHold` (scored on O, no turnover), `hold`/dirty (scored on O after ≥1 turnover), `broken` (started O, lost), or `opponentHold` (started D, lost). Surfaced as per-point badges in the game log and as a per-game / per-event summary line.
- **Break denominators.** `getGameTeamStats` reports breaks per D-point *and* per D-possession. A D-point can contain multiple defensive possessions (turnover-back), so the per-possession rate is the truer measure of D-line conversion.
- **Game flow** (`utils/gameFlow.js`, pure): the point-by-point score margin recounted from point winners (in-progress points skipped), each point's classification and start side, runs (maximal streaks by one side; only 2+ are reported, and the biggest per side), lead changes (a tie never changes the leader), ties, largest leads, the halftime split (the first point carrying an `Other{halftime}` event ends the first half), timeouts by side from `Other{timeout, calledBy}`, and the longest timed point. `describeGameFlow` turns that into the headline lines the Review screen and the xlsx footer print. Drawn by `ui/gameFlowChart.js` as an inline SVG; see § Game Flow below.
- **Connections** (`utils/connections.js`, pure): every thrower→receiver pair with completions, attempts, goals, hucks, drops and throwaways, for one game or a list. Attribution follows `accumulateGameStats`: a `Throw` with both refs is a completion; a `Turnover` with `drop_flag` and both refs, or a throwaway that recorded an intended receiver, is an attempt the pair did not complete; a receiver-less turnover belongs to no pair. Note the one deliberate difference from the per-player table: a drop is *not* in the thrower's Throws/Comp% (fault ruling), but it *is* in the pair's attempts, because "how often do these two connect" is a question about the pair. Ids come from the same `buildPlayerNameResolver` the stats use, so bare-name and `{name, id}` refs land on one pair.

### Game Flow (Review screen)

The Review / post-game summary (`teams/gameSummary.js`) shows a **Game Flow**
section between the team stats line and the log — the share viewer's guests
see it too, since that is the same screen. `ui/gameFlowChart.js` draws it;
`utils/gameFlow.js` and `utils/connections.js` compute it (§ Derived
Statistics above).

- **The chart** is an inline SVG of the score margin (us minus them) after
  every completed point: a polyline from 0–0, the half-plane above zero washed
  green and below washed red (`--flow-us-tint` / `--flow-them-tint`), a marker
  per point coloured by `classifyPoint` (break blue, hold green, broken red,
  their hold hollow — the same reading as the log badges), the biggest run of
  each side as a thick translucent segment, a dashed `½` at halftime, `T`
  markers for timeouts (above for ours, below for theirs), and the final
  score beside the last marker. The vertical range is the margins actually
  reached plus one step past zero, so a wire-to-wire game uses the whole
  height. Colours are CSS classes on the SVG nodes (`ui/gameFlowChart.css`),
  never presentation attributes, so both themes hold and the token lint sees
  them.
- **Sizing.** The SVG is built as a string at the host's real pixel width
  (`viewBox` = width × 190) and rebuilt by a `ResizeObserver`. That is what
  makes the first draw work at all: `renderGameSummary` runs while the screen
  is still `display: none`, so the width is 0 until `showScreen` flips it,
  and the observer fires then. The same path covers the collapsed section:
  the chart is drawn the first time the coach opens Game Flow.
- **Collapsible sections** (`ui/summarySections.js`). Player Stats, Game
  Flow and Game Log are each a `.summary-section` whose heading toggles its
  body (`collapsed` class on the section; CSS in `css/tables.css`). Stats
  and log start open, Game Flow starts collapsed, and every tap is
  remembered per device in `localStorage.breakside_summary_sections`, so a
  coach who opens Game Flow once finds it open on the next game. The replay
  stage mounts inside the log section's body, so it hides with the log and
  re-measures (`onShown`) when the section opens. Keyboard: the headings
  are `role="button"`, Enter/Space toggles.
- **Tooltip.** Hover previews, tap pins (a second tap or a tap elsewhere
  unpins); it lists the score, the point's classification and start side,
  its duration, timeouts, and the line, resolved through the same
  `buildPointPlayerLookup` the "Point N roster:" lines use. **Show in log**
  scrolls the log to that point's roster line, flashes it, and clicks it, so
  a mounted replay (§ Replay viewer) seeks there as well.
- **Connections** shows the top six pairs as bars (completions / attempts,
  goals and hucks as badges) with "Show all", or the full thrower × receiver
  matrix: throwers down by passes thrown, receivers across (vertical
  headings), cells shaded in five steps of `--pbp-blue` by completions with
  `★` per goal connection, a sticky row-header column, and Thrown / Caught
  totals. The block hides when no pass has both ends recorded; the whole
  section hides below two completed points. **Event Roster + Stats** mounts
  the same Connections block over the games in the scope menu.
- **Export.** A whole-team, single-game export (Excel or Google Sheets) gains a **Game Flow** sheet
  (one row per point, the headline lines as a footer) and a **Connections**
  sheet (one row per pair). A single-player export gets neither, since both
  name other players and that export is the privacy-narrowed handout
  (§ Single-player exports).

Unit tests: `tests/unit/gameFlow.test.mjs`, `tests/unit/connections.test.mjs`;
e2e: the multi-point game in `tests/scenarios/02-scoring-and-events.spec.ts`
asserts the section draws. Design notes: `docs/dev-notes/game-flow.md`.

### Possession Sets (zone tracking)

Teams can tag each possession with the set being played — zone, ho-stack,
vert, force-middle, junk — so "is our zone working?" becomes answerable.
The whole feature is **invisible until a team opts in**.

```js
// Team
{ setsEnabled: false,                       // team-level opt-in
  sets: { offensive: [], defensive: [] } }  // coach-defined label lists

// Possession
{ set: "Zone" | null }                      // null = unspecified
```

- **One set per possession — a mid-possession switch overwrites.** `set` is a
  single label, so a team that starts a defensive possession in zone and calls
  "Fire!" partway through can only re-tag it: the possession then reads as man
  for its whole length, and the zone that forced the situation gets no credit
  in the breakdown. Recording the *transition* would need `set` to become a
  sequence (or a set-change event on the possession's event stream) plus a rule
  for which segment a stop or break is attributed to. See TODO.md § Backlog for
  the sketch.

- **Where tags come from.** One control, in three places, all tagging the same
  live possession and offering the label list for the side in play — offensive
  labels on offence, defensive on defence:
  - **Full tab header**, on the top line with the O/D pill and Undo. The
    primary one: a coach taps it as the possession unfolds.
  - **Full tab modifier row** ("Last pass/catch was a:" / "Last D was a:"), a mirror
    of the same possession, so whatever was picked during the possession is
    what shows next to the play it belongs with.
  - **Field tab action row**, immediately left of Events.

  **Tap cycles** — → label1 → … → —; **long-press (450 ms) opens the full
  list**, which also surfaces a tag whose label the team has since deleted
  (marked "no longer configured"). Gestures live in
  [ui/setPicker.js](ui/setPicker.js) and the side/cycle logic in
  [utils/possessionSets.js](utils/possessionSets.js), both shared, so no
  surface can drift from another. Simple mode is deliberately not tagged.
  Missing fields default to `false` / `[]` / `null`, so legacy games need no
  migration.
  - Possessions are created on the first recorded event (on an O point in Full / Field mode that is now the pull reception — the `Pickup` or dropped pull), so the control appears
    after the pull on a D point and after the first throw on an O point. A set
    tap never materializes a possession — empty possessions carry their own
    undo/cleanup edge cases.
  - The Field control is hidden between points: that's when its row is tightest
    (the O/D pill becomes "Start Point (Offense)") and there is no live
    possession to tag anyway.
  - The pull dialog used to hold a defensive-set picker. Removed 2026-08-09: it
    overflowed the dialog on a phone, and at pull time the coach usually can't
    know yet what set the D will end up running. Tagging once play makes it
    obvious is both easier and more accurate.

- **Labels are snapshots, not references.** `Possession.set` is a plain string
  copied in at tag time. Editing Team Settings → Set Tracking changes only what
  is *offered* next; it never renames, remaps or removes a tag already recorded
  on a possession, and nothing in the codebase reconciles the two. So renaming
  "Zone" to "Zone 3-3-1" leaves every previously tagged possession reading
  "Zone", and the breakdown will show both as separate rows — it groups by the
  strings actually present in the data, not by the team's current lists. A tag
  whose label no longer exists still displays and still aggregates; tapping the
  control clears it to unspecified first, then rejoins the current cycle.

- **Aggregation is per possession, not per point** — the mismatch that shapes
  everything below. `getGameTeamStats().sets` returns records keyed
  `` `${side}:${label}` `` (a label listed under *both* sides stays two rows,
  because the denominators mean different things):

  | Field | Side | Meaning |
  |---|---|---|
  | `possessions` | both | possessions tagged with this set, completed points only |
  | `stops` | D | possessions where we got the disc back instead of being scored on |
  | `breaks` | D | won D-points credited to this set |
  | `scores` | O | possessions that ended in our goal |

- **Two attribution rules worth knowing**, both chosen to avoid crediting a set
  for something it didn't do:
  0. *(Log rendering trap.)* A `Turnover` makes the log emit an **inline**
     "on defense" delimiter and suppress the following possession's own, so
     that inline one has to carry the **next** possession's set tag. Reading it
     off the possession holding the Turnover is what once made mid-point
     defensive sets invisible in the log while offensive ones rendered fine.
  1. A defensive possession counts as a **stop** unless it is the *last*
     possession of a point we lost — that is the one they scored on. A
     defensive possession that ends a point we *won* is a Callahan, so it
     counts as a stop, not a score-on.
  2. A **break** is credited only to the set of the **last defensive
     possession** of a won D-point — the stop we actually converted. Run zone,
     get a stop, turn it over, then get a second stop in man and score, and the
     break goes to man; zone keeps its stop but not the break.

- **One rendering path.** The breakdown rides on the team-stats object, and
  `formatTeamStatsLine` appends it, so both stats screens and all three xlsx
  exports pick it up without call-site changes — they already split that
  string on newlines. Lines are bulleted rather than space-indented because
  `.team-stats-line` is `white-space: pre-line`, which collapses leading
  spaces on screen (they would survive only in the spreadsheet).

- **Silent for everyone else.** Nothing is emitted when no possession carries a
  set, so a team that never opted in sees byte-identical output everywhere.

### Stats Columns (one definition, every table)

Three screens show a roster + stats table, and each can export the same table to
.xlsx:

| Screen | Reached from |
|--------|--------------|
| Event Roster + Stats | the **Event roster + stats** button on an event header |
| Review | the **Review** button on a completed game in the team/event list |
| Team Roster + Stats | Edit Roster |

Each pairs its table with a toolbar row holding the **Stats:** level menu, and an
**Export** button in its title bar that opens the Export dialog (§ Statistics Export).

They all read their columns from **`utils/statsColumns.js`**, which holds two
lists side by side: `STATS_COLUMNS` (what the tables render — display strings
like `12:30`, `67%`, `+3`, each with a `type` for the sort controller) and
`SHEET_STATS_COLUMNS` (what the exports write — real Excel values, so the
spreadsheet can do arithmetic). The two differ on purpose: the sheet writes
decimal `Minutes` instead of `Time`, spells out `Throwaways`, splits pull
quality into four sortable columns instead of one `G/O/P/B` string, and carries
the `O pts` / `D pts` denominators that the screen leaves implicit. Keeping both
lists in one file is what makes any *un*intended difference visible.

Every column carries a `level` from `utils/statsLevel.js`, so the Basic /
Advanced / Full menu filters all three tables and all three exports from one
persisted setting (`localStorage.rosterStatsLevel`). Column indices are derived
from the filtered list at render time — nothing hard-codes a position.

The Team aggregate row passes the **summed** stats object back through the same
`value(ps)` functions, so rate columns (Comp%, `..per pt`) recompute from the
totals instead of averaging per-player rates. One deliberate exception: the team
roster's `+/-` totals are the game **scoreline** rather than the sum of player
+/- (which would be ~7× the scoreline); `teamGameLinePlusMinus` in
`teams/rosterManagement.js` splits that scoreline by O/D point the same way.

**The O/D split.** `accumulateGameStats` tracks `pointsPlayedO/D` and
`plusMinusO/D` alongside the overall figures, reading a point as offensive when
`startingPosition === 'offense'` — the same reading `classifyPoint` uses, so the
two halves always add back up to the whole. They surface at the Full level as
`O +/-`, `..per O pt`, `D +/-`, `..per D pt`, which separate an O-line player's
rating from the D-line points they also took. The team roster screen only shows
its scoreline-based O/D totals in Game scope; in Event/All-time scope those
cells read `—`, matching what the plain `+/-` total does there.

**Pull reception.** `pullCatches` (a `Pickup` with `pullCatch_flag`) and
`pullDrops` (a drop with no thrower — `Turnover.isPullDrop`, inlined because
the accumulator also sees plain deserialized objects) surface at the Full
level as `Pull catches` / `Pull drops`, after the pull-quality columns. A
dropped pull is a turnover and a drop like any other, so it stays inside
`Drops` and `TOs` and the pair only says which drops were pulls; a pick-up off
the ground counts nothing. Only the Full and Field tabs record who received
the pull (§ Point clock and the first touch), so Simple-mode games show zeros.

### Fun stats and the viewer restriction

**Fun** is the fourth Stats level, for youth teams: shout-outs rather than a
table. `utils/funStats.js` builds it from the same accumulated stats as every
table:

- **Goals & Assists**: every player with at least one, most goals first. Nobody
  is listed with a zero.
- **Shout-outs**: the top N (default 5) in Hockey assists, Ds, Completions,
  Completion % and Hucks, with everyone tied with the Nth included. Completion %
  needs a minimum number of throws; left blank, it is `defaultMinCompThrows`:
  max(3, the 15th-percentile throw count, nearest rank, among players who threw
  at all): never fewer than 3, more on a bigger sample. A category nobody scored in is left out.

Both numbers are per-device options (`getFunOptions` / `setFunOptions` in
`utils/statsAudience.js`), edited from one line atop the Fun panel ("Shout out
the top [5] players for each stat · Completion % needs [ ] throws") and from the
same line in the Export dialog at the Fun level. The dialog's values start at
the screen's and don't write back. A user held to Fun sees neither control and
gets the defaults; otherwise a viewer could ask for "top 20" and rebuild the
ranking Fun exists to avoid.

Nothing negative (TOs, drops, throwaways, +/-) and nothing a player can't
control (points played, playing time) appears. Fun is not in the
Basic < Advanced < Full rank, so `columnsForLevel` gives only identity columns
for it. On screen (`ui/funStatsView.js`) the Review and Scrimmages tables hide
and the card panel takes their place. The Event and Team roster tables, which
double as attendance and roster lists, keep their names above no stats and lose
the Team row. Connections names drops and throwaways per pair, so it hides at
Fun on screen and is left out of a Fun export. The export writes a list sheet
(`buildFunSheet`), not a filterable table. A single-player Fun export keeps
that player's lines, ranked against the whole roster.

**The viewer restriction.** Team Settings → Viewer Stats sets
`Team.viewerStatsLevel = 'fun'` (null = no restriction). `utils/statsAudience.js`
`activeStatsLevel()` then returns Fun for a viewer of that team (`isViewer()`)
and for a share-link guest, who learns the team's level from the
`viewerStatsLevel` field of `GET /api/share/{hash}` (beside `game`, outside the
public-game allowlist; only known levels pass). The Stats menu and the Export
dialog show Fun alone, disabled. The device's own menu choice is untouched, so
it comes back on an unrestricted team. Coaches are never restricted. Every
screen and export reads `activeStatsLevel()`, never `getStatsLevel()` directly.

This governs what the app shows, not what a viewer can fetch. Stats are
computed in the browser from the game's event log, which viewers and share
guests receive whole because the replay and the game log need it. The Game Log
itself still names drops and throwaways.

### Statistics Export

Every Export button (Review, Event Roster + Stats, Team Roster + Stats) opens one dialog, `ui/exportDialog.js`. It asks for a **format**, then the options that format uses:

| Option | Choices | Starts at |
|--------|---------|-----------|
| Format | Excel (.xlsx) · Google Sheets · Game JSON · Game log (text) | the last format used on this device |
| Scope | Team roster: All Time / Event / Most Recent Game (opens on All Time each visit). Event roster: All games / each phase / each game. Review: the game. | the scope the screen shows |
| Breakdown | "Add a sheet per event" (all-time), "per phase and per game" (event), "per game" (phase) | off; remembered per device |
| Stats | Fun / Basic / Advanced / Full (Fun only, locked, for a restricted viewer) | the screen's Stats menu |
| Players | All players, or one | All players |

**Nothing writes back.** The Stats menu is one persisted setting shared by all three screens (`utils/statsLevel.js`); the dialog passes its level into the builders as an argument and never calls `setStatsLevel`, so exporting at Full leaves a table showing Basic alone. Game JSON and the game log need a single game, so their tiles are disabled for any wider scope; stats-only rows (level, players, breakdown) hide for those two formats. A share guest gets Excel, Google Sheets and the log, not the raw game JSON.

**Build, then write.** Each screen hands the dialog a `buildWorkbook(choice, progress)` callback that loads the games the scope needs and returns a format-neutral model from `utils/exportWorkbook.js`: `{stem, sheets: [{name, rows, widths, formats, filter, frozenRows}]}`. That module is pure (no SheetJS, no DOM) and covered by `tests/unit/exportWorkbook.test.mjs`. The dialog passes the model to a writer:

- `utils/xlsxExport.js`: SheetJS (`vendor/xlsx.mini.min.js`, precached for offline use). Real number types, percent / 0.00 formats, and an `!autofilter` over the header + player rows only, so sorting never drags the title, Team row or footer.
- `utils/sheetsExport.js`: Google Sheets, entirely client-side. One `spreadsheets.create` writes every tab with typed cells (strings as `stringValue`, so a name beginning with `=` stays text), bold title/header rows, frozen rows and column widths; a `batchUpdate` of `setBasicFilter` adds the sort ranges (a failure there is logged, not fatal). The sheet link appears in the dialog rather than opening a tab, since a `window.open` after the awaits would be popup-blocked.

Each stats sheet is a title row, header, player rows, a Team aggregate row and the breaks/holds footer. A single-game, whole-team export adds the **Game Flow** and **Connections** sheets (§ Game Flow).

#### Google Sheets sign-in

Separate from Breakside sign-in, so an email/password account or a share guest can export to their own Drive. Google Identity Services (`accounts.google.com/gsi/client`, loaded only once the Google Sheets tile is selected, so an Excel export never contacts Google) issues an access token for the **`drive.file`** scope, which lets Breakside create spreadsheets and open only the ones it created. The token is kept in memory (about an hour) and never reaches our API. Google opens its consent popup from `requestAccessToken()`, which browsers allow only inside a user gesture, so the Export click calls `getAccessToken()` synchronously before any `await`; that is why the script is preloaded when the tile is picked rather than on Export.

Configuration: `GOOGLE_CLIENT_ID` in `auth/config.js`. Empty hides the Google Sheets tile. The OAuth client needs the Google Sheets API enabled, `drive.file` on its consent screen, and every origin the PWA is served from (production, staging, localhost dev ports) as an authorized JavaScript origin. `privacy.html` carries the Google API Services User Data Policy disclosure the consent-screen review requires.

#### Single-player exports

Picking one player narrows the *rows* of every stats sheet to that player, while the Team row still sums the whole roster (`exportSelection` in `utils/exportWorkbook.js`) and the breaks/holds footer is unchanged. The title row and filename gain the player's name, and the Game Flow and Connections sheets are left out because both name other players.

The point is privacy. A coach who wants to give a player (or a parent) their numbers shouldn't have to hand over the whole team's playing time and error counts, which is what invites comparison — but the numbers are meaningless without team context, so the Team row and footer stay.

---

## Sync Strategy

### Full Game Sync (Stateless)

Every sync operation sends the **complete game state**:

- Game size grows with play-by-play, not with anything else. Measured 2026-12-22 by serializing synthetic 28-point games with the app's own `serializeGame` (25-player roster): Simple mode (points only) ~15 K characters, ~1.5 KB gzipped; Full PBP at ~27 events a point (756 events) ~110 K, ~11 KB gzipped; the same in Field mode, every throw with coordinates, ~150 K, ~19 KB gzipped; an extreme 35-point Field game of 2,275 events ~410 K, ~52 KB gzipped. Version backups live only on the server; a device holds one copy of a synced game (in `teamsData`), plus one queued snapshot and one `localGames` copy while a sync is pending.
- That matters for the device's storage: localStorage is about 5 MB a site, and `teamsData` is rewritten whole on every save, so on the order of 30-40 Full-PBP games saved on one device would fill it. Keeping copies of more games on a device (TODO: games never opened here are invisible offline) wants IndexedDB, not localStorage.
- Simple, idempotent, easy to debug

```javascript
async function syncGameToServer(gameId, gameData) {
    const response = await fetch(`${API_BASE}/api/games/${gameId}/sync`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(gameData)
    });
    return response.json();
}
```

### Automatic Versioning

Every sync creates a timestamped version file:

1. Save to `versions/{timestamp}.json`
2. Copy to `current.json`
3. (Optional) Git commit for full history

The version backup is **best-effort**: if step 1 fails (e.g. an unwritable /
root-owned `versions/` dir — see the ops rule under Data Directory
Structure — or a disk that is nearly full, § How much an account or a team may
make or use), the failure is logged loudly (`VERSION BACKUP FAILED`) but the
sync still succeeds — `current.json` is written and the client gets a normal
200. Only the restore point for that sync is lost. A failure writing
`current.json` itself still fails the sync (that would be real data loss),
and since the app now attaches CORS headers to unhandled 500s (exception
handler in `main.py`), the browser sees a real 500 instead of an opaque
network `TypeError` the sync layer would misread as "offline".

A restore writes a version back as the current state, and it can be undone.
When the newest version is not the game as it stands (it was saved while no
version could be written, or was changed in place since: its phase, a squad,
its end), that is stored as a version first. When it cannot be, and no older
version holds it either, the restore is refused with a `503` and nothing
changes.

### What the server takes from a client

A game, team, player or event arrives as a whole JSON document, written by whatever copy of the app a coach has open, including one that has been off line for a week. The server stores most of it without reading it. Three rules decide what happens to the rest (`breakside_server/document_checks.py`, pure code: no storage, no web framework):

1. **A wrong type where the server reads is refused.** The server reads a game's `points`, each point's `players` and `possessions`, each possession's `events`, the names in an event, the roster snapshot, `team`, `opponent` and `teamId`; a team's `name` and `teamSymbol`; a player's `name`, `nickname` and `number`; an event's `name` and `phases`. One of those in a form the app never writes (a number where a list belongs, an object where a name belongs) gets a `400` that names the field, and nothing is written. No copy of the app sends such a document, and before this rule one of them stored was a fault on every later read of that game.
2. **Length, and a field the server does not need, never refuse a whole document.** (One exception: a player or an event record many times the size of any the app writes.) The sync queue sends whole documents again, tries five times and then sets the change aside (§ Offline Support), so a refusal there loses a coach's work. Text that is too long is cut. An `eventId` that is not an ID, or that names another team's event, is left out (one that names an event the server has not seen yet is kept: an event made off line can arrive after its games). A `phase` or `scrimmageName` that is not text, a `gender` the app does not write, a team icon that is not an inline PNG, JPEG, GIF or WebP are left out. The write goes through, and the server logs what it did by field name and length, never by value. Three bounds are the exception and do refuse, because nothing can be cut to fit them: a document nested more than `MAX_JSON_DEPTH` deep, an ID longer than `MAX_ID_CHARS` (a game's ID is made from both teams' names, so two very long names can reach it), and a roster of more than 500 players.
3. **A value that has no form in an answer is replaced** (`settle`). A key with the name of something every JavaScript object inherits (`__proto__`, `constructor` and the like) is removed at every level. Half of a character pair becomes U+FFFD: text cut by a count of UTF-16 units, as the app cuts some of its labels (`.slice(0, 20)`), can end in the first half of an emoji, and that half has no form in UTF-8. A number that is not finite becomes null, which is what a browser writes for one.

An edit that arrives without a name keeps the name the record has; a new record without one is refused.

**One line of text** (`clean_line`) is what a name, a nickname, a symbol, a jersey number and a phase label are stored as: a run of control characters or line breaks becomes one space, so that a name pasted from a spreadsheet cell keeps its words apart; marks that turn the direction of the text are taken out; then the text is cut to its limit and loses the white space at its ends. Doing it twice gives what doing it once gave, which matters for a **phase label**: an event lists its phases and each of its games names one, and they are compared as text, so the label goes through the same function (`clean_phase`) at the event, at a game's sync and at `PATCH /api/games/{id}/phase`.

The limits are settings in `config.py`, each read from the environment (`BREAKSIDE_` and the name) with the default below. They are far above anything the app produces: the point of them is that there is a limit.

| Setting | Default | What it bounds |
|---|---|---|
| `MAX_JSON_DEPTH` | 32 | Levels of nesting in a document (a game from the app has 8) |
| `MAX_ID_CHARS` | 200 | The length of an ID |
| `MAX_NAME_CHARS` | 100 | A team, opponent, player, event or display name |
| `MAX_SYMBOL_CHARS` | 8 | A team's symbol (the app writes 4) |
| `MAX_JERSEY_CHARS` | 20 | A jersey number written as text (the roster takes any text there once the coach confirms it) |
| `MAX_PLAYER_BYTES` | 16,384 | A whole player record (the app's are a few hundred bytes) |
| `MAX_EVENT_BYTES` | 262,144 | A whole event record (the app's are a few thousand bytes) |
| `MAX_ICON_CHARS` | 400,000 | A team's inline icon (the app keeps its own under 256 KB) |
| `MAX_EVENT_PHASES`, `MAX_PHASE_CHARS` | 50, 40 | An event's phases, and the length of one |
| `MAX_GAME_PLAYER_IDS` | 500 | The player IDs of one game that go into the index (as many as a roster may hold) |

Where the rules run: a game at `POST /api/games/{id}/sync`; a team, player or event at its create and update routes. The game check runs after the caller is known to be allowed to write, and before anything reads the body. The routes that change one part of a stored game give that part the same form: `PATCH .../phase` the label, `PATCH .../scrimmage` the squad names, the nesting limit and `settle`, `PATCH .../end` a time that reads as one. What a coach sends to the Email Lists routes gets the nesting limit and `settle` as well (`_settle` in `routers/mail.py`); its fields have rules of their own (§ Team mailing lists). A version restore asks only whether the version has the shape of a game (rule 1 and the nesting limit) and writes it back as it is, repairs not made, because a restore is meant to be exact.

A setting given a value that is not a whole number in its range stops the server from starting, with a message that names the setting and not the value: a mistyped limit should not quietly become some other limit.

**Display names** are one line of text of at most `MAX_NAME_CHARS`, without control characters, wherever they come from. A profile edit in another form is a `400`. The name the sign-in service passes along is cleaned and never refused, with the part of the email address before the `@` as the fallback. A stored one is read through the same rule (`storage/user_storage.py` `display_name_for`).

**Readers do not assume what writers check.** A file written before a rule existed, or by hand, can hold anything. The list of games (`storage/game_storage.py` `list_all_games`) is made from one line per game, each field taken only in the form and up to the length the list has for it, and a file that is not a game is passed over. A line is remembered and read again only after its game's file changed, whoever asks, so the list costs a `stat` per stored game instead of a parse; the team's active-game route reads the same lines. A read that failed is not remembered: the line from before stands and the next listing tries again. Someone who is on no team gets an empty list of games or teams without a file being looked at, and the list of teams opens only the caller's own teams' files. A game's play token (§ Diverged game copies) and the list of erased names have a value for half of a character pair too. What a route returns is written by `json_response.py` `SafeJSONResponse`, the app's default: a number that is not finite is written as null and half of a character pair escaped. So is FastAPI's own 422, which quotes a request in the wrong form. (The detail of an `HTTPException` and the narration routes' own 422 are written the plain way.) The lists of teams, players and events pass over a file that is not a record and sort without assuming a text name; the ID of a record in them is the name of its file, by which it is read and deleted, whatever ID the file itself gives. The index (§ Server-Side Index) takes only what could be an ID, and a file that is not an index is rebuilt.

**Stored compactly.** Every JSON file the server writes has no indentation and no spaces between items (`storage/file_utils.py` `atomic_write_json`). Indented, a deeply nested document took several times the space on disk that it took on the wire, in every version backup. Files written before this are indented and read the same; nothing rewrites them, each becomes compact when it is next written. Read a file with `python3 -m json.tool` or `jq`.

Tests: `test_document_checks.py` (the rules), `test_input_checks.py` (the routes, the lists, the index), `test_public_view.py` and `test_shares.py` (what a share link shows: § Share Links).

### Team icon fetch (`POST /api/proxy-image`)

A browser cannot read a picture from another site, so for a team icon the server fetches it, makes it at most 256 pixels a side and returns it inline as a PNG. That is the server going to an address of someone else's choosing and decoding what comes back. How fast the far side talks, and how long a decoder works on a file, are not the server's to decide, so **each errand is a process of its own**: `image_errand.py` starts `image_fetch.py` as a program, hands it the address and the limits, reads its answer and sees that it has ended. Starting one takes a fraction of a second, and icons are fetched rarely.

- **Its time.** `IMAGE_FETCH_SECONDS` (15) from start to end, decoding included. The program asks the system to end it then (an alarm, which holds whatever it is busy with, and also when the server has gone away meanwhile), and the server ends it a second later if it is still there. The coach gets a `504`; not a `408`, which some browsers answer by sending the request again.
- **What it is given.** The address and the limits. It starts with an empty environment, no open file or connection of the server's, and imports none of its code; only the libraries installed with the server's own interpreter are there for it (a virtual environment is fine, a `PYTHONPATH` is not looked at). It runs at a lower priority than the server, may not write a file, and has a bound on memory that follows from `IMAGE_MAX_PIXELS`.
- **Where it goes.** `http` or `https` on that scheme's own port; a host that is a name or an IPv4 address written as four decimal numbers; no user name in the address. The name is resolved once, every address it resolves to must be public, and the connection is made to that very address, with the name sent for the far side to pick the site and, on `https`, checked against its certificate. A name that leads somewhere not public is answered like a name that does not exist. A redirect is not followed; the coach is asked for the address of the picture itself.
- **How much it takes.** The picture is read in pieces and reading stops at `IMAGE_FETCH_MAX_BYTES` (5 MB); a size announced as larger is refused unread.
- **What it decodes.** PNG, JPEG, GIF and WebP only. A picture of more than `IMAGE_MAX_PIXELS` (16 million) is refused from its header, before it is decoded. The icon is made from the decoded pixels alone: a colour profile, notes or a preview the file carries stay behind (so a picture in a wide-gamut profile comes out slightly less saturated). A grey picture of 16 bits a pixel is scaled to 8. Without the image library the answer is a `503`, never the fetched bytes.
- **How many.** One errand at a time for an account, `IMAGE_FETCH_CONCURRENCY` (2) for the server; one more gets a `503` with `Retry-After`. An errand counts until its process has ended, whether or not the browser is still waiting.
- **What it says.** An inline PNG or one of a few fixed sentences (the constants at the top of `image_fetch.py`), which the server checks before it passes them on and the coach sees as they are. Nothing the far side sent, and nothing of the address, goes into an answer or into the log; the log gets the kind of fault. A fault of the program's own (a library it cannot find, say) is a `503` and an error in the log, not a verdict on the picture.

The request names the app (`User-Agent` with `APP_ORIGIN`); some sites refuse a program that does not say who it is. Tests: `test_image_fetch.py` (what it fetches and decodes, with a stand-in for the network) and `test_image_errand.py` (the real program against a small server on the same machine).

### How much an account or a team may make or use

Anyone can sign up, so what one account can make the server store or do has an upper end (`breakside_server/quotas.py`). There are two kinds of limit, answered differently on purpose:

- **A count** is how many of something may exist at once. Waiting does not help, so the answer is `403` with a sentence that names the limit ("This team has as many events as a team can have; delete one it no longer needs (the limit is 200)").
- **An allowance** is how much one account may do in a UTC day, or in a minute of the clock. Waiting does help, so the answer is `429` with `Retry-After` in whole seconds, the time until that day or minute is over. `Retry-After` is among the headers a page may read (`expose_headers` in `main.py`). Each account has its own, so nobody can use up what the others on their team need.

| Setting | Default | What it limits | The most that seems honestly possible |
|---|---|---|---|
| `MAX_TEAMS_PER_USER` | 200 | Teams one account coaches, asked when it creates one | 60: one account that holds a whole league |
| `NEW_TEAMS_PER_USER_PER_DAY` | 100 | Teams created in a day | 60: that league, set up in one sitting |
| `MAX_GAMES_PER_TEAM` | 5,000 | Games of one team, scrimmages included | some 250 a year |
| `NEW_GAMES_PER_USER_PER_DAY` | 300 | Games started in a day | 100: a clinic of 50 scrimmages, which are two games each |
| `GAME_BYTES_PER_USER_PER_DAY` | 4 GiB | Bytes by which an account's saves make the stored games grow in a day | 1.7 GiB: 50 long games in Field mode, all recorded under one account |
| `MAX_EVENTS_PER_TEAM` | 200 | Events of one team | 20 a year |
| `NEW_EVENTS_PER_USER_PER_DAY` | 100 | Events created in a day | 60: one for each team of that league |
| `NEW_PLAYERS_PER_USER_PER_DAY` | 2,000 | Player records created in a day | 1,500: every roster of that league, typed in |
| `MAX_SHARE_LINKS_PER_TARGET` | 20 | Share links of one game, or of one event, that work at the same time | 5 |
| `NEW_SHARE_LINKS_PER_USER_PER_DAY` | 200 | Share links created in a day, revoked or not | 50 |
| `MAX_OPEN_INVITES_PER_TEAM` | 200 | Invites of one team that can still be used | 30 |
| `NEW_INVITES_PER_USER_PER_DAY` | 500 | Invites created in a day, revoked or not | 120: two for each team of that league |
| `IMAGE_FETCHES_PER_USER_PER_MINUTE`, `..._PER_DAY` | 20, 200 | Pictures fetched for a team icon | 10, 60 |
| `KEEP_FREE_DISK_BYTES` | 500 MiB | Free space that versions of games leave on the disk (below) | |

Each is one setting in `config.py`, read from the environment (`BREAKSIDE_` and the name); `0` switches that one limit off. Team mail has limits of its own, answered in the same two ways (§ Team mailing lists, "Limits"). A roster has its own (`MAX_ROSTER_ENTRIES` in `routers/teams.py`), and so has the list of games of an event (`MAX_EVENT_GAMES`). How many records there may be says little unless one has a size: a player and an event have one of their own (`MAX_PLAYER_BYTES`, `MAX_EVENT_BYTES`), and a game and a team are bounded by the size of a request, which the reverse proxy in front of the server has to limit. 1 MB is ample: a game of 60 long points with every position recorded is under 400 KB.

**The numbers are far above what coaching does, and that is the rule for changing them.** What the sync queue does with a refusal costs a coach either way (§ Offline Support). A change that a count refuses (`403`) is sent again, five times, and then set aside, so the server never gets it. One that an allowance refuses (`429`) keeps its place and waits, and every change behind it waits too, if need be until midnight UTC; copies of the app from before 2.34.2 set that one aside as well. So on a route the queue writes to (a game, a team, a player, an event) no limit may be one that coaching can reach: those limits are a brake on a client that has run away, and nothing else. The last column is what each was sized from: not what most accounts do, but the most that one could come to.

**Only something new is counted.** Writing a team, player or game that exists goes through at any count. A game is new when the server holds no copy of it; that is asked at the write itself, with the lock held (`save_game_version`'s `guard`), after the caller has been found allowed to record for the team, so that a request without the right uses up nothing. Where a rule has both a count and an allowance, the count is asked first, for the same reason. A refusal stores nothing. What was created and deleted again stays counted for its day.

**Game data is counted by what stays on the disk.** Every sync and every restore stores a version of the whole game, but a game keeps only its newest 200 versions and one a day of the older ones, so in a long game a save soon replaces about as much as it adds. What counts against the writer's day is the bytes the game's folder grew by, versions and conflict backups included and pruned ones taken off, and never less than 0 (`save_game_version` reports it as `grew`). A game leaves about 200 times its final size behind: 3 MB with scores only, 11 MB with every throw, 35 MB for a long one in Field mode, where the same saves write 170 MB in all. It is added after the write and asked before the next one, so the write that passes the limit is still stored and the one after it is refused. A squad edit rewrites the game in place and stores no version; what it adds is counted too, but it is never refused. A game's phase and its end add a few bytes and are not counted.

**Versions stop before the disk is full.** A version of a game that is saved again in a moment is an extra; the game itself is not. With less than `KEEP_FREE_DISK_BYTES` free, a save stores the game, leaves its version out and logs an error (`VERSION BACKUP FAILED`), so that games, teams and players can still be saved. The losing copy of a conflict is still backed up, because it is nowhere else, and a restore does not replace a game that has no version (§ Automatic Versioning). This holds for the server as a whole, however many accounts there are. It buys time, no more: whoever runs the server has to watch the disk.

**Kept in memory.** There is one server process, and a restart starts every allowance again. A day's worth can pass shortly before midnight UTC and another shortly after it. The counts are made from what is stored, each time. Nothing is counted on a server that runs with authentication off (a development or test server), where every request comes from the same stand-in user.

How fast requests may arrive, and how large one may be, is a matter for the reverse proxy in front of the server.

Tests: `test_quotas.py` (the two kinds of limit), `test_quota_routes.py` (each rule where it is asked, what is counted, the room on the disk).

### Offline Support

```
User creates/edits while offline:
1. Save to localStorage immediately
2. Add to sync queue
3. UI works fully offline

When online:
4. Process sync queue
5. POST to server
6. Diverged copies: the most recent play wins, the other is backed up (below)
```

**What an answer means to the queue.** `processSyncQueue` (`store/sync.js`) sends the queued changes one at a time, and stops at the first that is not stored. What happens to that change depends on the answer (`store/syncQueuePolicy.js`, a pure module):

- **2xx**: stored. The change leaves the queue.
- **429, 502, 503 or 504**: a request to wait, from a server that asks a client to slow down or from one that cannot answer just now. The change keeps its place and all of its tries, and the app stays online. The queue holds off for the answer's `Retry-After` (whole seconds or an HTTP date, kept between 1 and 120 seconds), or, without one it can use, for 5 seconds, doubled with each such answer in a row up to 60. A change that is stored ends the run. An answer that names a longer time than 120 seconds is asked about again every two minutes: a run of such answers, however long, sets nothing aside.
- **401**: a request for a sign-in. By then `authFetch` has tried to renew the session and, given a new token, has sent the request once more. The queue is held off as for a request to wait, and no try is used.
- **Any other status** (400, 403, 404, 409, 413, 422 and 500 among them) is about the change itself, and waiting would not help: one of the change's five tries (`MAX_SYNC_RETRIES`), with the next five seconds later. After the fifth the change is set aside in `syncDeadLetter`, with a toast, so that it cannot hold up the changes behind it.
- **No answer** (the request itself failed): the device is taken to be off line, and the queue waits for the browser's `online` event or for any request that completes. A change whose request fails this way ten times, each time after the device was found to be online again, is set aside as well (`MAX_ONLINE_TYPEERROR_RETRIES`).

An upload of a team begins with a question for the stored one (below), and a refusal of that counts like one of the upload. If no answer has begun after ten seconds (`STORED_TEAM_LIMIT_MS`), only the team waits, for the next pass five seconds later. It uses no try, and the changes behind it go on, the game among them.

While a wait is on, nothing is sent, whoever asks for a pass (the `online` event, a new change, a refresh of the team list, a session coming back): the call sets the queue's one timer for the end of the wait and returns, so a new change waits with the rest. The coach is shown no toast for a wait. The sync bar reads Online with the changes counted as pending, and the pending-sync dialog shows the note kept on the change that was answered (`lastError`): the status, the seconds to the next try, and the server's own sentence, the `detail` of its answer. Only used tries are counted there as failed attempts.

The queue is sent only for someone who is signed in. A page with no session sends nothing from it and uses none of a change's tries, and a share link's guest view never sends from it. The queue listens to the auth module (`onAuthStateChange`) and asks for a pass on `SIGNED_IN`, `TOKEN_REFRESHED` and `PASSWORD_RECOVERY`, so what was held for lack of a session goes by itself when one comes back, as after a token that ran out while the device was off line.

`endGameOnCloud` and `patchScrimmageGame` try the server first and queue only when that fails. A request to wait queues their change, as a 5xx does, and holds the queue as above; any other 4xx is thrown for the caller to report (a 401 included, and all but the 404 that `endGameOnCloud` queues for a game not yet on the server).

Two limits on what a page sees of an answer from another origin. It can read `Retry-After` only when the server exposes that header to it (`Access-Control-Expose-Headers`; `expose_headers` in `breakside_server/main.py`), and otherwise sees no header at all, so the queue waits the pause nobody asked for: 5 seconds, doubling to 60. And an answer with no CORS headers at all, such as one made by a proxy in front of the API, never reaches this code: the browser reports a failed request, which is the "no answer" case.

Tests: `tests/unit/syncQueuePolicy.test.mjs`, `tests/scenarios/42-sync-queue-waits.spec.ts`.

**What a refresh takes over.** At every refresh interval the app asks for the account's teams and their players (`syncUserTeams`, `store/sync.js`): on the teams screen each time, elsewhere only outside a game, and when a quick check has found that something changed on the server (`checkForUpdates`). What a device takes over during a game is further down. A team or a player whose stored `updatedAt` is later than this device's is taken over, unless the answer can be from before a change made on this device (`answerMayPredateChange`: the change is still on the queue, or was not known to be stored when the question was asked). Without that rule a player just added could drop off this device's copy, and the next change made here would be uploaded without them. What is passed over is asked for again at the next interval, because another coach's change can be in it, too, and so is an answer that did not come (`askAgain`). The times alone do not tell:

- An upload leaves this device's own `updatedAt` at its old value on purpose: were it moved, an upload that never arrives would hold off what other coaches change. Adding a player to a team or taking one off does not move it either. So the stored team often looks newer.
- The server writes its times without a time zone, and the app reads them as local ones. To a device west of the server, a stored player looks hours newer than an edit made a moment ago.

The players' list only ever adds to a roster and updates it:

- A player who was taken off here is not added again from an answer that can be from before that (`notePlayerTakenOff`). An erase counts as such a change to every team, stored already, and a team that was erased here is passed over for good (`teamsErasedHere`).
- A player whom another coach took off stays on this device's copy, and its next change to the team puts them back on the stored one.

Every change to a team has to be uploaded where it is made (`syncTeamToCloud`), or the next refresh undoes it.

What a coach is in the middle of on a screen outlives a refresh:

- The roster is drawn again after a refresh, and once more when its stats have loaded. The boxes that are ticked for a new line stay ticked (`updateTeamRosterDisplay({ keepTicks: true })`).
- The dialog for deleting a line goes by the line itself. Its place in the list can be another one after a refresh (`showDeleteLineDialog`).
- Team Settings puts a new or removed icon on the team at once and stores it with Save. A refresh in between can put the stored one back, so the settings remember the one that is still to be saved (`unsavedIcons`, `teams/teamSettings.js`).

Tests: `tests/scenarios/45-team-refresh.spec.ts`, `46-team-lines.spec.ts`.

**What an upload of a team stores.** The server replaces the stored team with the one it is sent, and a device's copy can be old: while a game is on it takes over only what was added to the team, and a change made without a connection is sent before anything is refreshed. So the app asks for the stored team before it uploads one, and makes the upload from the two (`withStoredTeam`, `store/sync.js`; the rules are in `store/teamMerge.js`, a pure module):

- **Players**: everyone on this device's copy, and everyone on the stored team who was not taken off here.
- **Lines**: in the same way. A line has no id, so two with the same name and the same players are one line.
- **Settings** (name, short name, icon, sets, viewer stats, squad names): as stored, but for those that were changed here.

The two copies do not tell a player who was taken off here from one whom another coach has added, or an old setting from a new one. So an upload carries a note of what was changed (`changes`, on its item in the queue), and every call of `syncTeamToCloud` says what that is: `{ fields: ['teamSymbol', 'iconUrl'] }` for settings, `{ removed: { playerIds } }` or `{ removed: { lines } }` for what was taken away, nothing for a player or a line that was added. A setting that is not named there is not stored, so a new one has to be.

A player or a line found on the stored team this way is on this device's team from then on, and on the Line tab of the game that is on (in an event's game, once the player is on the event's roster). Other coaches' settings come with the next refresh.

When two coaches have added the same person, each device has given them an id. A player here who is not on the stored team, but has the name of one who is, takes the stored id, as in a refresh: on the team, in the event and the game that are on, and in what is queued of the team and its events (`adoptStoredId`).

While the stored team cannot be read, the change stays on the device: sent without that answer, it could take off whoever another coach has added. Only a 403 or a 404 does not hold it. This account has no such team stored then, and the upload may be the one that makes it. A team that is itself still waiting to be created is not asked about.

One gap is left. What another coach stores between the question and the upload is replaced, until the next change to the team on their device. And an older copy of the app still replaces the whole team with its own.

Tests: `tests/unit/teamMerge.test.mjs`, `tests/scenarios/48-team-upload.spec.ts`.

**What another coach adds during a game.** The teams are not refreshed while a game is on. A refresh takes over everything, and lines and points name their players: one who is gone by then, or has another name, would be missing from the point that is being played. What was added takes nobody away, so a new player or a new line does not wait (`followStoredTeam`, `store/sync.js`). It is on the roster and the Line tab as soon as this device learns of it, with nothing pressed. Everything else, such as another number or a player who was taken off, comes after the game.

The device learns of it from a change stamp of the stored team (`teamStamp`, the time its file was written), and asks for the team only when the stamp is not the one it saw last:

- **On the game screen** the stamp is in the answer to the controller ping: every 2 seconds with several coaches, every 10 for a coach alone.
- **On the roster, opened from the game,** the ping rests. The roster poll asks `GET /api/games/{id}/poll` instead, at every refresh interval (`lookAtStoredTeam`).

The rules are those of a refresh and of an upload: whoever was taken off here stays off, and an answer that can be from before a change made here is not used. Nothing is asked while an upload of the team waits, because that asks for the stored one itself. In these cases, and when there is no answer, the stamp counts as not seen, and the next one asks again. Three more things to know:

- Taking something over uploads nothing. Every phone in the game does it at about the same moment, and if each of them stored its game, all of them would read it again. (When a player here takes the stored id, the game does change, and is stored.)
- An event lists its players by id. When both have changed, the game screen looks at the event after the team (`pingController`, `game/controllerState.js`), so that a new player can be picked, and is named in the message about the roster.
- A server without the stamp changes nothing: what was added then comes with the next upload of the team, or after the game.

Tests: `tests/scenarios/49-team-during-game.spec.ts`; that an idle game asks for no team, `09-in-game-change-gate.spec.ts`; the stamp, `breakside_server/test_game_poll.py`.

### Diverged game copies

A whole-game sync used to be last-write-wins, so a phone that resumed a synced game offline and recorded into it silently overwrote anything recorded elsewhere meanwhile on reconnect, or was overwritten. Since 2026-12:

- **Play token.** The server hashes a game's `points` into a short *play token* (`play_token`, `breakside_server/storage/game_conflict.py`). It leaves out scores, lines, squads and the end stamp, which move without anyone recording play. It is handed out on a sync that stored the writer's play (`play` in the response) and on `GET /api/games/{id}` (`X-Game-Play` header, exposed through CORS like `X-Game-Stamp`).
- **Base.** Each Game on a device carries `basePlay`, the token of the server state its copy grew from. It is set by a sync of its play, by a pull it adopted (`loadGameFromCloud`, `refreshGameStateFromCloud`, `adoptServerCopyOfGame`), and saved with the copy in `teamsData` (`serializeTeam`), never in `serializeGame`, whose output is what syncs and exports. A saved copy and its base are written in the same `setItem`, so a base can be older than its copy (an app killed between a sync and the next save) but never newer. An older base can only cause a needless divergence check; a newer one would let a stale copy pass as a continuation. A queued snapshot carries its base as a field that `syncQueueItem` strips into the `X-Base-Play` request header. The server also drops a `basePlay` found in a body.
- **Decision** (`resolve_divergence`, inside `save_game_version`'s lock, authoritative writers only). No base (a client older than this) means last-write-wins, as before. A base equal to the stored token is a straight continuation (recording, an undo, a Review edit) and is stored as before. Otherwise, if the play differs, the copies **diverged**: the one whose most recent recorded play is newer is kept (`newest_recorded_ms`: the latest event `at`, point start or point end; the incoming copy wins a tie). The rule trusts device clocks, so a stamp is believed only between 2015 and a day past the server's clock; outside that (a wildly wrong clock, a crafted body) it is ignored as if absent, so it can neither win every later divergence nor break the date conversion in the report. The body is client JSON throughout: no shape of `points` may raise. When the stored copy wins, it is kept the way a non-authoritative sync keeps it (`pendingNextLine` merged, squad and end adopted).
- **Conflict.** If the losing copy holds play the kept one lacks (`unique_play`: point starts, events and results counted as a multiset, so the point clock ticking on one phone is not play), it is written to `games/<id>/conflicts/<timestamp>-<server|incoming>.json`, a folder version pruning leaves alone, and the response carries `conflict`. The folder keeps the newest 100 per game (`MAX_CONFLICT_BACKUPS`, env `BREAKSIDE_MAX_CONFLICT_BACKUPS`): real conflicts are a handful a game, and without a cap any coach account could fill the disk with crafted divergent syncs. They are whole game documents, so player erasure (`storage/erasure.py`) scrubs and counts them with the version backups. A loser with nothing of its own (a stale copy resynced, a copy that only caught up) is dropped without a backup or a report.
- **Client** (`afterGameSync`, `store/sync.js`). `kept: "server"` makes the device take over the server's copy before it syncs that game again: in place if it is on screen (`breakside:game-replaced` redraws it), else in its saved team. Its base moves only after the swap, so a point recorded during the swap still reads as diverged and is not lost. A `conflict` shows a warning toast (`store/syncConflicts.js` `conflictMessage`; it names the team and opponent as typed, and a toast shows its message as text: § Toasts) and is kept in `breakside_sync_conflicts` (last 20, cleared on sign-out), since a background sync's toast is easy to miss.
- **Play mark.** The token is computed over the stored JSON and cannot be recomputed on a device, so a device cannot ask "is my play still my base?" with it. Its own counterpart is `baseMark` (`store/playMark.js`): a hash of the play as the device serializes it (each point's start, each event, each result; not the point clock), taken whenever `basePlay` is set and saved next to it. From a sync it is the mark of the snapshot that was *sent*, so play recorded while the request was in flight reads as unsynced. `holdsUnsyncedPlay` (`store/sync.js`) is the one test every replacement of a recorder's play goes through: a sync of the game waiting or in flight, a mark that no longer matches, or no mark at all (a copy from an older build) all mean "holds play the server has not judged", and that play is never replaced by a pull.
- **Following the other copy.** The Active Coach pushes play and never pulled it, which is right between two coaches and wrong for two copies of *one* account: both hold the role (it is keyed by user), so each showed the other's play only when it next recorded something itself, by which time the two had diverged and one side's play was set aside. Now the recorder's pull (`refreshPendingLineFromCloud`, already fetching the whole document for the pending line) compares `X-Game-Play` with the copy's base, and `takeOtherDevicePlay` takes the server's play when it differs, the device holds nothing unsynced, and the base did not move while the pull was in flight (`baseEpoch`: a pull served before this device's own sync was stored must not roll it back). The same happens when a sync from a stale copy is answered `kept: "server"` with no conflict (a line edit made on a copy that had not caught up), and on wake. `breakside:game-replaced` carries `source: "other-device"` and the game screen (`announceOtherDevicePlay`, `game/gameScreenSync.js`) shows "This game was updated on another device", whatever tab is open: for the first play taken since this device last recorded, and whenever the score or the number of points changes. In between it follows quietly, as a Line Coach's screen does. A device that *does* hold unsynced play is left alone; it sends it and the rule above decides.
- **Wake.** Wake recovery pulls the whole game for every role, the Active Coach included (to learn that the game ended). For a device that was recording it now passes `keepUnsyncedPlay`, and `refreshGameStateFromCloud` applies everything except the play when `holdsUnsyncedPlay`. Before, a phone woken with offline play still on its way up could pull the server's older copy over it; the queued snapshot then synced, but the screen went on from the old copy and the next save wrote it back over that play.
- **The queue keeps the newest snapshot.** `addToSyncQueue` replaces an entity's waiting item, and `processSyncQueue` used to remove by type and id after a success, which also removed a newer snapshot queued while the older one was in flight: on a slow uplink the last thing recorded stayed on the phone until something else was saved. It now removes the item it sent, skips one that was replaced, and runs again at once for anything queued meanwhile. When a sync's play is stored, a newer snapshot of the same game still waiting has its base moved to it (`setBaseOnDevice`): it was taken from the same copy afterwards, and left on the old base an undo made in between would be judged against the play it undid.
- **Not covered**: a Line Coach's sync (its play is ignored anyway); version restore (written verbatim); and an undo made on a device that is offline while another records, which can read as the older copy and lose to the server's (online, the other copy now takes the undo with the rest of the play). Restoring a backup from `conflicts/` is by hand for now. Tests: `breakside_server/test_game_conflict.py`, `tests/unit/syncConflicts.test.mjs`, `tests/unit/playMark.test.mjs`, `tests/scenarios/13-offline-team-list.spec.ts` (§ diverged copies of a game).

---

## AI Narration

### Overview

A floating microphone button at the bottom of the game screen lets a coach narrate plays out loud ("Alice throws to Bob, deep huck to Carla for the score"). The system extracts structured `Throw` / `Turnover` / `Defense` / score events from speech and applies them to the game state — the same events a coach would otherwise tap in via the Key Play / Score Attribution dialogs.

The architecture is a **two-pass hybrid**, with the fast pass currently configured for **transcription only** (the structured-extraction fast pass is preserved behind a feature flag for future revisit):

- **Fast pass** (during recording): browser streams audio to OpenAI's Realtime API via a WebSocket. The transcript streams back live and is shown in a floating panel above the mic button — the coach sees they're being heard in real time.
- **Slow pass** (on stop): the accumulated transcript is POSTed to `/api/narration/finalize`, which calls Claude with a structured prompt. Claude returns a list of `ADD` operations (one per event found), which the frontend applies through the same code paths the manual Key Play dialog uses (`ensurePossessionExists`, stat updates, event log, possession transitions).

### Why this split

We tried doing structured event extraction live during recording (gpt-realtime function calling on streaming audio). It worked in quiet conditions but confabulated events in noisy outdoor conditions — extracting structured output from garbled audio fragments is brittle. Decoupling transcription from event extraction gives Claude the full possession context to reason holistically, with much higher accuracy.

The fast-pass-events code path still exists, gated by `FAST_PASS_EVENTS_ENABLED = false` in `narration/narrationEngine.js`. Tools, prompts, and event appliers are all preserved; flip the flag to re-enable.

### Frontend module layout

```
narration/
├── micButton.js           # Floating FAB. Tap toggles, hold engages temp recording
├── micButton.css          # Button + transcript panel styles (also provisional event styles)
├── eventBus.js            # ~30-LOC pub/sub. Channels: eventAdded, eventAmended,
│                          # eventRetracted, transcriptUpdated, scoreChanged, etc.
├── realtimeSession.js     # OpenAI Realtime WebSocket client. PCM16 capture via
│                          # MediaStream + AudioContext + ScriptProcessorNode.
├── transcriptItems.js     # Pure: the transcript kept per committed item, and
│                          # the "is it all in?" answer stop() waits on.
├── refusalWords.js        # Pure: the server's own sentence out of a refused
│                          # request (token, /finalize, /lineup, /squads), or
│                          # nothing when the answer carries none.
├── narrationEngine.js     # Orchestrator. Builds the system prompt, opens the
│                          # session, mirrors its transcript, runs the slow pass,
│                          # applies returned ops via the same applyThrow/etc.
│                          # functions used by the manual flow.
└── transcriptDisplay.js   # Floating panel that shows the live transcript
                           # (subscribes to transcriptUpdated channel).
```

### The transcript and the stop path

The Realtime server does not send one stream of text. It transcribes each stretch of audio it **commits** as its own item: a turn the voice-activity detector closed, or the buffer `stop()` commits by hand. `input_audio_buffer.committed` announces an item, `…input_audio_transcription.delta` events stream its text, `…completed` delivers the final text (and `…failed` says none is coming). Items overlap in time: the coach can say more, and tap stop, while an earlier phrase is still being transcribed.

`narration/transcriptItems.js` therefore keeps the text **per item, joined in commit order with one space**, and `realtimeSession.js` hands that whole transcript to both transcript callbacks as their second argument (`onTranscriptDelta(delta, transcript)`, `onTranscriptComplete(utterance, transcript)`). The narration surfaces mirror it instead of appending deltas themselves. The single appended string this replaced ran phrases together ("…Dana in.Kris", and "inKris" when the first had no full stop), and repeated a phrase when a later one's deltas arrived before its completion.

**`stop()` waits for exactly what is outstanding.** It closes the mic, sends `input_audio_buffer.commit`, and returns when (a) the server has answered that commit, with either a new `committed` item or the benign `input_audio_buffer_commit_empty` error ("buffer too small": the detector had already committed everything), and (b) every committed item has completed or failed. Two backstops cover a server that never answers: six seconds with no transcription event, twelve seconds in all. A socket close ends the wait as well.

It used to wait for "the next completion, or 4 s". Measured against the live API on 2026-11-25, on both transcription models, that was wrong in both directions:

- **A dead four seconds.** Tap stop about 1.6 s or more after the last word and the detector has already committed and transcribed everything; the manual commit is refused as empty, no completion follows, and the whole timeout elapsed before the lineup or events model was even called. Now about 0.2 s.
- **A lost last word.** "…Mia and Dana in." (beat) "Kris", then stop: the first phrase's completion arrived after the tap, was taken for the end, and the socket closed with "Kris" still to come.

Commit to completed normally took 0.4 to 1.5 s and at most 2.3 s across some 500 completions (the longest item the server allows is about 15 s of speech), and one stop in about 100 browser runs took 3.7 s to settle; the backstops are set well clear of that because they cost nothing while the server is answering.

**Each socket's listeners answer only while it is the session's socket.** `stop()` drops its reference before the close handshake finishes, and the server takes a couple of seconds to finish it. Unguarded, that late close event tore down a recording started in the meantime ("Realtime WebSocket closed: 1005"), and a late message would have landed in the new transcript.

Tests: `tests/unit/transcriptItems.test.mjs` (the item bookkeeping, on the event sequences the live API produced) and `tests/scenarios/27-narration-stop-path.spec.ts` (the real session module in the browser against a scripted server). The measurements come from two tools in the narration harness on branch `stt-swap`: `tools/stop_latency_probe.py` (what the server sends, with the client modelled) and `tools/browser_stop_check.js` (the real session module in a page against the live API, a clip in place of the microphone; the old-against-new comparison is recorded in its header). All three surfaces that open a session (plays, lineups, squads) mirror its transcript. `mergeCompletedUtterance` is still exported so that a branch written against the old callbacks loads; a caller that accumulates on its own from the callbacks' first argument gets the old run-together text until it switches to the second.

### Backend endpoints

Four routes are mounted under `/api/narration/`, two of them in `breakside_server/narration.py`:

- **`POST /token`** — receives `{transcription_model}` (one of four: `gpt-live-transcribe`, which is what a request that names none gets, `gpt-transcribe`, and the two `gpt-4o` models, which stay on the list until OpenAI shuts them down on 2027-02-26 because copies of the app in the field ask for them; no other field selects anything), asks OpenAI for a client secret (`POST https://api.openai.com/v1/realtime/client_secrets` with `session.type: "transcription"` and the server's `OPENAI_API_KEY`) and returns `{token, expires_at, mode, model}`. The browser opens its Realtime WebSocket with the token and never sees the key. The token can open a session for thirty seconds after it is made (§ Narration limits). Auth: `require_any_recorder`, a Coach or Stat Keeper of at least one team. It cannot ask about a particular game, because the route is called before one exists (the scrimmage picker). `NARRATION_USE_LEGACY_SESSIONS=1` in the server's environment mints for a conversational `gpt-realtime` session instead, the far more expensive kind the fast-pass experiments used; nothing in a request can select it.
- **`POST /finalize`** — receives `{game_id, transcript, roster, provisional_events, game_context}`, builds a structured prompt (see below), calls Claude via the Anthropic Messages API, parses the response, returns `{operations: [...]}`. Auth: `require_body_game_recorder`, a Coach or Stat Keeper of the team whose game the body names. Falls back to confirming all provisionals if `ANTHROPIC_API_KEY` is unset, so the feature degrades gracefully.

The other two are `POST /lineup` (`narration_lineup.py`, § Lineup Narration, same auth as `/finalize`) and `POST /squads` (`narration_squads.py`, § Squad Narration, auth on the body's `teamId`). What a request to any of the four may carry, how many of them reach a provider, and what a caller is told when a provider fails is in § Narration limits.

### Operation schema

The slow pass returns a list of operations. Each is one of:

- `{op: "CONFIRM", provisional_id}` — leave a fast-pass event as-is (only relevant when the fast pass is enabled)
- `{op: "RETRACT", provisional_id}` — remove a fast-pass event (coach corrected themselves, mishearing, etc.)
- `{op: "ADD", event}` — emit a new event from the transcript

The ADD `event` object has shape:

```json
{
  "kind": "throw" | "turnover" | "defense" | "opponent_score" | "pull",
  "thrower": "Alice", "receiver": "Bob",
  "huck": true, "break_throw": false, "reset": false, "swing": false,
  "hammer": false, "sky": false, "layout": false, "score": true,
  // turnover-specific:  "throwaway", "drop", "good_defense", "stall"
  // defense-specific:   "defender", "interception", "callahan"
  // pull-specific:      "puller", "flick", "roller", "io", "oi", "brick", "quality"
}
```

Player names must match roster entries exactly. The slow-pass prompt explicitly tells Claude to emit bare names (not `"Alice #7"`) — this was a real bug caught by the test harness on its first run.

**Pulls are gated on a named puller.** `puller` is required, and the prompt says so with an explicit `WRONG: {"kind": "pull"}` example; `applyPull` in `narration/narrationEngine.js` drops a pullerless pull as a second line of defense. The reason is that `showPullDialog()` already fires automatically at every point that starts on defense (`game/pointManagement.js`), so the coach has normally already entered the pull by hand — a narrated pull is only worth recording when it names a puller the dialog wouldn't have captured, and a nameless one is pure duplicate. Live probing confirmed this matters: before the required-puller rule was hardened, Haiku emitted a bare `{"kind": "pull"}` for scene-setting narration like "we pulled it" and "they pull". The prompt rules are pinned in `breakside_server/test_narration_finalize.py`.

**One pull per point, guarded from both sides.** Two independent paths can record the pull, so each checks `pointHasPull()` (`utils/helpers.js`) before writing and the first one wins: `applyPull` skips a narrated pull when the dialog already recorded one, and `createPullEvent` (`playByPlay/pullDialog.js`) skips the dialog entry when narration got there first, toasting "Pull already recorded from narration" so the coach isn't left wondering where their quality/hang selections went. A one-sided guard is not enough — the slow pass lands seconds after the coach stops talking, so either order is reachable in practice. `pointHasPull` scans all possessions and keys on `event.type === 'Pull'` rather than `instanceof`, because points rebuilt from the server come back through `deserializeEvent`; `tests/unit/pointHasPull.test.mjs` pins both.

**Dropped events say why.** When an applier declines to record an event it returns null, and the coach gets a warning toast. That toast used to read "N couldn't be matched to on-field players" for *every* cause, which was wrong in the case that reached the field: before `kind=pull` existed, a narrated pull came back as `{kind: "throw", thrower: "Inez"}` with no receiver, `applyThrow` requires both, and the coach was told to check a roster that was fine. Appliers now call `dropWith(reason, detail)` before returning null — `'unmatched-name'` (a name we couldn't match, quoted in the message), `'incomplete'` (a required field missing, e.g. "throw with no receiver"), `'duplicate-pull'`, `'unsupported'` — and `summarizeDrops()` in `narration/dropReasons.js` (pure leaf, unit-tested) turns the collected reasons into one clause. Keep the distinction between "the model named someone we don't have" and "the model named nobody": they send the coach to completely different places.

**A narrated pull dismisses the pull dialog.** `applyPull` calls `closePullDialog()` on success. Without it the coach is left staring at a form asking for an event that is already in the log, since the dialog opens itself at point start and nothing else would close it. This is what makes the narrate-the-pull flow hands-free: Start Point → dialog opens → tap mic, speak, stop → a few seconds later the event lands and the dialog closes on its own. Note the mic button is `position: fixed; z-index: 2000` on `document.body` while `.modal` is `z-index: 1000`, which is why it is reachable while the dialog is up.

Terminology: **"reset" is the canonical name** for the short backward pass (2026-07-19 design call) — in the schema, the `Throw.reset_flag` field, log lines, chips, and stats alike. Coaches saying "dump" set the same `reset` field (the prompt says so explicitly), and games stored before the rename carry `dump_flag`, which `deserializeEvent` aliases onto `reset_flag` (the public viewer, which renders raw server JSON, checks both).

The fast-pass `AMEND` operation is intentionally not emitted by the prompt; corrections are always expressed as `RETRACT` + `ADD` pairs for auditability. The frontend keeps a defensive `AMEND` handler (treats it as retract) in case Claude ignores instructions.

### Environment variables

- `OPENAI_API_KEY` — required for the narration feature to work at all (token endpoint)
- `ANTHROPIC_API_KEY` — required for the slow pass to actually emit events (without it, the endpoint returns `{operations: []}`); `/lineup` and `/squads` answer 503 without it
- `NARRATION_SLOW_MODEL` — optional override for the Claude model used by the slow pass; defaults to `claude-haiku-4-5`
- `NARRATION_LINEUP_MODEL` — optional override for the model of `/lineup` and `/squads`; defaults to the slow pass's
- `NARRATION_USE_LEGACY_SESSIONS` — `1` mints tokens for a conversational session instead of a transcription one (§ Backend endpoints); leave it unset
- the bounds and budgets of the next section, each a variable of the same name as its setting in `breakside_server/config.py`

### Narration limits

The four narration routes are the ones that spend the operator's money on every request: a model route sends a prompt to a metered model, and the token route mints a credential for a metered speech service. So each has a bound on what one request may carry and a budget for how many requests reach a provider. Both are in `breakside_server/narration_limits.py`, and every number is one setting in `config.py` with an environment variable of the same name (the table at the end of this section). A value that is not a whole number in its range refuses the start and names the variable: a mistyped limit must not quietly become some other limit.

**The size of one request.** Every field of a request that is pasted into a prompt has a type that carries its maximum (`Transcript`, `PlayerName`, `JerseyNumber`, `SquadName`, `EventRef`, `EventSummary`, `GenderGroup`, `Count`). Every list has a maximum length: the roster; `previous_lineup`, `current_selection` and each list of `current_squads`, which are names from a roster and can be no longer than it; `provisional_events`. `squad_names` and `current_squads` take the keys `X` and `Y` and no other. Over a bound the answer is a 422 in FastAPI's own shape. `test_narration_bounds.py` walks the JSON schema of each request model and fails on a string without a maximum length, a list without a maximum size, a number without a range, an object that takes any key, and a value of no stated type; only the ids, which reach no prompt, are let through. A field added later without a bound fails there.

The built prompt is then counted in **bytes of UTF-8** (`check_prompt`), and over `NARRATION_MAX_PROMPT_BYTES` the answer is a 413, "This narration request is too large." The field bounds are in characters, which is a poor measure of what is sent: a character can be four bytes, the finalize prompt spells an event's summary with `repr`, and what a model charges for is closer to bytes than to characters. Fields that are each inside their bound can therefore add up to a refusal (a finalize request with every field full comes to about 71,000 bytes). An ordinary prompt is about 10,000 bytes, of which the fixed instructions are 8,300 to 9,800. Nothing is cut to fit, in either check: a client that overruns a bound has a bug worth seeing, and a shortened roster or transcript would be answered as if it were the whole one.

**The work one reply can cause.** What the server does after the model call follows the model's reply and not the request: every name in a reply that is not on the roster as written goes through the closest-name search (§ Lineup Narration, "The closed roster"), which compares it with every name, every word of a name and every nickname on the roster. That search is measured per request (`within_name_search` on `_derive_players` and `_derive_squads`, `count_name_search` and `check_name_search_time` in `_closest_roster_name`), and it has two bounds. Past either, the reply is not worked out, and the route answers as it does for a failed model call; the log names the bound.

- *What is compared*, `NARRATION_MAX_NAME_SEARCH_WORK`: a comparison counts as its two lengths multiplied, each taken as eight at least. A few misheard names on a roster of sixteen come to 30,000 to 40,000 units; on a roster of sixty, twenty two-word names that were all misheard come to between 2 and 2.5 million and twenty-eight to about 3 million, which is where the bound is.
- *How long it takes*, `NARRATION_MAX_NAME_SEARCH_MS`, in processor time of the thread that does it. The count does not bound the time, because `difflib` takes longer than the lengths say when the letters hardly vary: on a laptop a unit took about 0.05 microseconds for ordinary names and 0.4 to 0.5 for names that repeat a letter or two, so 3 million units are 0.15 seconds of the one and 1.3 to 1.5 of the other. The allowance is 1.5 seconds, ten times what the heaviest honest request takes there. It is looked at before each word of a heard name is compared with a player's names, so it is overrun by a few comparisons at most.

A word longer than a name may be is compared with nothing. Both derivations run in a worker thread (`limits.work_out`), so the event loop serves other requests meanwhile, and no more than `NARRATION_DERIVATIONS_AT_ONCE` (2) run at once for all users together, because their threads come from the pool that the rest of the API saves its files in. A reply that has to wait for its turn waits on the event loop, holds no thread and is not refused.

For each entry of a reply, the rest of a derivation makes a pass over the roster, over the transcript or over the reply's own worksheet, and a reply is no longer than the 1,024 output tokens the model call asks for. One step would otherwise pass over the transcript once for each pair of entries: a name the model gave up on is looked for in every phrase of the worksheet, and a phrase counts only if it was really said (`_worksheet_phrase`). The transcript is prepared for that once for all the phrases, not once for each. On the same laptop this rest takes about a tenth of a second at most for a reply of that size, on the largest roster and the longest transcript.

**How many requests.** A `Budget` counts requests on their way to a provider three ways: per user in the clock minute, per user in the UTC day, and for all users together in the UTC day. There are two budgets: `model_calls`, which `/finalize`, `/lineup` and `/squads` share, and `speech_tokens` for `/token`. A route spends from its budget (`limits.spend`) as the last thing before the provider call: after authorization, validation, the key check, the answers that need no model (an empty transcript) and the size bound. So a request that is refused, invalid, too large or not allowed is not counted, and one that the provider then fails is counted, because it was sent. `/token` also asks, without counting anything, whether the caller could make a model call right now (`require_room`): a recording ends in one, and a refusal is worth more before the microphone opens than after the coach has spoken.

Past a limit the answer is a **429** with a fixed sentence as its `detail`, and a `Retry-After` of the seconds left in that minute or day:

| Limit reached | `detail` |
|---|---|
| the user's minute | Too many narrations in a short time. Wait a minute and try again. |
| the user's day | This account has reached its narration limit for the day. Narration is back at 00:00 UTC. |
| the day of all users | Narration has reached its limit for the day for all users. It is back at 00:00 UTC. |
| any limit that is set to 0 | Narration is turned off on the server. (No `Retry-After`: no hour ends it.) |

The count for all users is a ceiling that **fails closed**: once it is reached, nobody's request is sent until the next UTC day. A limit of 0 turns that side of narration off without touching a key; a ceiling of 0 is the plain way to do it. When more than one limit is reached, the caller is given the one that lasts longest. A 429 and not a 503, because the app shows every 503 from `/lineup` and `/squads` as "not configured on the server".

The counts are kept in memory, one set for each process. The API runs with one worker by default (the controller state needs that too), and then one set is the whole truth; started with more, each worker keeps its own counts and every limit is multiplied by their number. A restart forgets them, which can only make the server more generous, and only for the minute and the day in progress. The windows are cut from the clock, a clock minute and a UTC day, which keeps one number per user and makes "when does it work again" a plain answer. The price is that the end of one window and the start of the next are counted apart, so a stretch across the boundary can hold up to twice a limit. The log has a line the first time a user is refused in a window, and a warning when the day's count for all users reaches four fifths of its ceiling and again when it is reached.

*How the defaults were sized.* The app asks for one token per recording (`realtimeSession.start()`), and a recording ends in at most one model call: `/finalize` during a point, `/lineup` between points, `/squads` in the scrimmage picker, and none when nothing was heard. A coach who narrates every line (two recordings a point, allowing a second try) and every point (four more, one for each stretch of play) makes six of each a point. A hundred points, four long games, is a full tournament day: about 600 model calls and 600 tokens for that coach, and 1,200 of each for a team with two such coaches. The busiest minute a person can manage is some ten recordings. That coach's day is three quarters of what one account may do (800 calls), and the team's day is two fifths of the ceiling for all users (3,000); `TestTheDefaults` in `test_narration_budgets.py` and in `test_narration_token.py` replays it. Tokens are allowed a little more than model calls (900 and 4,000), since a recording that is stopped at once takes a token and makes no call.

*What an account's share of the ceiling means.* Four accounts that each use up their day reach the ceiling for model calls, and five reach the one for tokens; narration is then closed for everybody until 00:00 UTC. The line at four fifths of a ceiling is only a line in the log: nobody is told unless somebody reads it.

**The life of a speech token.** The mint request carries `expires_after: {anchor: "created_at", seconds: NARRATION_SPEECH_TOKEN_SECONDS}` beside `session`. By OpenAI's API reference for `POST /v1/realtime/client_secrets` (read 2026-12-29) the seconds may be 10 to 7200 and are 600 when nothing is sent; the token can open sessions until then, and a session that has started is not ended by its token running out. The app opens its session as soon as it has the token and gives up on the connection after ten seconds, so thirty is ample. `NARRATION_SPEECH_TOKEN_SECONDS=0` sends no `expires_after`. And a provider that refuses the field does not stop narration: when a mint that carried it is answered 400, the same request goes out once more without it. If that one is answered with a token, the log has one warning that names the setting, and the field is left out until the next restart. If it fails too, the caller gets the ordinary 502 and nothing is remembered. Either way the mint is counted once.

**When a provider fails.** The caller gets a fixed sentence and nothing of what the provider said. `/token` answers 502 with `SPEECH_FAILED` ("The speech service did not answer as expected. Try again in a moment.") whether the provider could not be reached, answered with a status other than 200, or answered 200 without a token. The provider's own status is not passed on: the app reads a 401 as its own sign-in having run out (`store/authFetchLogic.js` refreshes the session and sends the request again), and a 429 would be taken for a limit of this server's. Of a successful answer only the token and the time it runs out are returned. The three model routes keep their contract, a 200 that changes nothing and carries `error`, and `error` is always `MODEL_FAILED` ("The narration model did not answer as expected."). What the provider answered is in the server's log, which is where an operator looks when narration stops working. The one thing never logged is the body of a 200 answer to a mint, because that is where the secret is: when such an answer holds no token, the log names its fields and leaves out their values.

**The settings.** The bounds on a field and on a list are read when the server starts (the request models are built from them), and how many replies are worked out at once when the first one is; the rest are read on every request. All of them come from the environment, so a change takes a restart either way.

| Setting | Default | What it bounds |
|---|---|---|
| `NARRATION_MAX_TRANSCRIPT_CHARS` | 8000 | the transcript, on all three model routes |
| `NARRATION_MAX_ROSTER_PLAYERS` | 40 | the roster of `/finalize` and `/lineup`, and the lists of names drawn from it |
| `NARRATION_MAX_SQUAD_ROSTER_PLAYERS` | 60 | the roster of `/squads`, and each squad |
| `NARRATION_MAX_NAME_CHARS` | 100 | a player's name, a nickname, a name in any list |
| `NARRATION_MAX_NUMBER_CHARS` | 20 | a jersey number (it is text: "00", "7") |
| `NARRATION_MAX_SQUAD_NAME_CHARS` | 40 | a squad's name (the app's own fields stop at 20) |
| `NARRATION_MAX_PROVISIONAL_EVENTS` | 100 | the fast-pass events of a `/finalize` request |
| `NARRATION_MAX_EVENT_REF_CHARS` | 64 | the id and the type of such an event |
| `NARRATION_MAX_EVENT_SUMMARY_CHARS` | 300 | its one-line summary |
| `NARRATION_MAX_PROMPT_BYTES` | 32768 | the whole prompt, in bytes of UTF-8 |
| `NARRATION_MAX_NAME_SEARCH_WORK` | 3000000 | the closest-name searching for one reply, in characters times characters |
| `NARRATION_MAX_NAME_SEARCH_MS` | 1500 | the same searching, in milliseconds of processor time |
| `NARRATION_DERIVATIONS_AT_ONCE` | 2 | replies worked out at the same time, all users together |
| `NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE` | 30 | model calls, one user, a clock minute |
| `NARRATION_MODEL_CALLS_PER_USER_PER_DAY` | 800 | model calls, one user, a UTC day |
| `NARRATION_MODEL_CALLS_PER_DAY` | 3000 | model calls, all users, a UTC day (0 closes the model side) |
| `NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE` | 30 | tokens, one user, a clock minute |
| `NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY` | 900 | tokens, one user, a UTC day |
| `NARRATION_SPEECH_TOKENS_PER_DAY` | 4000 | tokens, all users, a UTC day (0 closes the speech side) |
| `NARRATION_SPEECH_TOKEN_SECONDS` | 30 | how long a token can open a session (10 to 7200, or 0 to leave it to the provider) |

A gender group (16 characters) and a count such as a score or a line size (0 to 999) are bounded in the code and are not settings.

**What the app shows on a refusal.** `readRefusal` (`narration/refusalWords.js`) takes the server's sentence out of any answer that is not a 200: the `detail` of a JSON body, when it is a string of 1 to 300 characters with none of `{`, `}`, `<`, `>` and no control character. The coach then reads it for eight seconds, after the app's own opening:

- a token: "Narration failed to start: *sentence*"
- `/finalize`: "Narration processing failed — no events added. *sentence*" (the spoken events are not kept for another try)
- `/lineup`: "Lineup processing failed — selection unchanged. *sentence*"
- `/squads`: "Squad processing failed — squads unchanged. *sentence*"

Any other answer gets the app's own words with the status, and nothing of the body. So do a 503 and a 404 from `/lineup` and `/squads`, whatever their body says: "not configured on the server" and "server needs an update" stand where the status would. A 200 that carries `error` is told in the app's own words too, with the server's sentence in the console. The sentences here are therefore written for a coach and kept inside those rules (`test_the_sentences_are_fixed_text`). The narration code in the app does not read `Retry-After`: the sentence says when to come back.

**Tests.** `test_narration_bounds.py` (every field and the prompt), `test_narration_name_search.py` (the count and the time, both bounds, honest requests against the defaults, the worker thread and its turns, the worksheet lookup), `test_narration_budgets.py` (the three counts, what is and is not counted, the routes), `test_narration_token.py` (what is sent to the speech provider, the mint budget) and `test_narration_errors.py` (fixed sentences for every way a provider can fail, and what the log may hold). None of them reaches a provider or waits for a clock: the budgets take their time from `narration_limits._now`, which a test sets, and every provider request goes out on a module-level transport (`narration._transport`, `narration_common._transport`) that `conftest.py` replaces for every test with one that refuses to connect. A test of what is sent puts a fake provider there; only the evaluations marked `live_llm` (opt-in, `NARRATION_LIVE_TESTS=1`) use the real one, and in a run with that flag every other test is still kept from it. `conftest.py` also empties the budgets around every test, since the suite is one process acting as the same few users.

### Cost characteristics

- Fast pass (Realtime API, transcription-intent session): billed by audio
  duration at transcription-model rates — `gpt-4o-mini-transcribe` ~$0.003/min,
  `gpt-4o-transcribe` ~$0.006/min (OpenAI pricing page, verified 2026-07-19; an
  earlier ~$0.06/min figure here was ~20x too high). Worth confirming once
  against the OpenAI usage dashboard.
  **The default is `gpt-4o-transcribe` since 2.25.1** (`narration.transcriptionModel`
  in `settings/advancedSettings.js`; Mini is still a choice in Advanced
  Settings, and a device that picked a model keeps it). The October 2026
  comparison is why: on spoken line calls the full model kept 97.7% of
  roster-name mentions against mini's 82.5%, and under sideline chatter mini
  echoed the vocabulary prompt into the transcript and invented play-by-play.
  About $0.36 instead of $0.18 per hour of mic time. Results and the harness
  that produced them are on branch `stt-swap`
  (`docs/narration-stt-model-eval-2026-10.md`).
- Slow pass (Claude Haiku, ~1-3K tokens per possession): $0.003-0.01 per call —
  about half of narration spend
- A typical full game (~25 possessions, sporadic narration): roughly $0.20-0.50 total

See `docs/narration-stt-research-2026-07.md` for the July 2026 STT landscape
research (pricing, latency, on-device options) behind these numbers.

### Test harness

Audio-driven regression suite in `breakside_server/tests/narration/`. Each scenario is a directory of `(audio.flac, transcript.txt, roster.json, expected.json)` files. The runner:

1. Streams the audio to OpenAI Realtime as a transcription-only session
2. Captures the accumulated transcript
3. Calls `/api/narration/finalize` via `fastapi.testclient.TestClient` (no separate server needed)
4. Compares the resulting operations to expected, computes WER + event precision/recall/F1

`tools/generate_synthetic_audio.py` produces FLAC audio from a text script via OpenAI's TTS API for cheap deterministic scenarios (~$0.002 each). Hand-recorded scenarios go in the same shape and let us measure outdoor / multi-speaker robustness.

Test deps (`websockets`, `soundfile`) are listed in `requirements.txt` under a "Test-only deps" comment. `soundfile` is not in `requirements.lock`, so a venv built from the lock runs everything but these opt-in scenarios.

### Lineup Narration (Lines tab)

A second, independent narration layer lets a coach *speak the next line* instead of tapping checkboxes. It reuses the transcription plumbing but nothing of the in-point event pipeline — separate state machine, separate endpoint — so the two features can evolve without touching each other. Only one can record at a time (they share the realtime-session singleton; each refuses to start while the other is active).

**Lineup narration and squad narration (next section) are one design with two lists, and share their code on both sides.** The rule for anything that applies to both — how names are matched, which words mean which gender group, how a count is verified, how capture, the request and the toasts behave — is that it is written once:

| | Shared | Lineup only | Squads only |
|---|---|---|---|
| Server | `narration_common.py`: text normalization, the evidence checks, the clear / rest / gender-group / count / auto lexicons, the closed roster (`_resolve_roster_name`, `_closest_roster_name`, `_worksheet_phrase`), `_verified_group`, the prompt fragments (`prompt_roster`, `prompt_transcript`, `prompt_worksheet`, `rule_closed_roster`, `rule_gender_words`), the Anthropic call and the reply shapers | `narration_lineup.py`: request / response, `_derive_players`, `_apply_changes`, the lineup rules of the prompt | `narration_squads.py`: request / response, `_derive_squads`, `_apply_squad_changes`, the default squad, pinned / absent players, the squad rules of the prompt |
| Client | `narration/rosterNarration.js` (`createRosterNarration`): the state machine, cancelling a half-open session, the status strip, the request and its failure toasts, the confirmation toast, the group words in the speech hint, the `_applyResult` / `_narrate` seams; `lineupResolve.js` `matchRosterPlayer` and `shortfallText` | `lineupNarration.js`: a spec — the Lines tab's context, payload and apply | `squadNarration.js`: a spec — the picker's context, payload and apply |

A prompt is its own opening and its own rules about lines or squads, with the shared fragments spliced in; `test_both_prompts_use_the_same_names_and_gender_rules` pins that the names rule, the gender words and the roster section are the same text in both. Both have a live matrix (`NARRATION_LIVE_TESTS=1 pytest test_narration_lineup.py test_narration_squads.py -k live`, 126 calls) and **a change to `narration_common.py`'s fragments or guards must pass both**.

- **Entry point**: the one floating mic FAB, not a button of its own. `narration/micButton.js` holds a target per narration layer and picks between them at press time. The predicate is the **game clock, not the tab** (`isLineupContext()`): **between points → lineup on every tab**, so a solo coach never has to detour to the Line tab to call the next line; **during a point → event narration, except on the Line tab**, where a coach is by definition planning the next line rather than watching the disc. A **non-idle layer always wins over the context**, so a lineup recording stays stoppable through the very point start that would otherwise flip the context under it, and neither layer can start a second session against the shared realtime-session singleton. The same tap-toggle and hold-to-record gestures drive both. Phase colours are shared (micButton.css): lineup's `processing` reuses `.mic-finalizing`, so there is no fifth state. Nothing polls: one `render()` paints visibility, colour and tooltip together, and every signal that could change them calls it — game-screen enter/exit (`gameScreenSync.js`), tab switch (`applyTabState()`), `startNextPoint()`, both layers' `setPhase`, and the setting below — while every press reads the target live regardless. The Lines-tab mic button that shipped in build 1105 is gone; `lineupNarration.js` now owns only the inline status strip under the Select Line toolbar.
- **Where the button shows is a setting**: Advanced Settings → Audio Narration → *Mic button* (`narration.mode`, per device): **plays and lineups** (the default: every game tab, both layers), **lineups only** (the Line and All tabs only, and the button then *only ever* drives the lineup layer, even mid-point on the All tab where the default would hand the tap to event narration — the point of the setting is no hot mic within thumb reach on the play tabs), or **off** (no button: one less thing to mis-tap). It applies the moment the select changes (`advancedSettings` calls `refreshVisibility()`), and a non-idle layer keeps the button on screen whatever the setting or tab says, so a recording can always be stopped and its follow-up work seen through. **The room kept clear for the button follows it**: `render()` mirrors the button's visibility as `body.mic-button-visible`, and every layout that reserves its corner is gated on that class — the Field events bar's 88px right padding, the Full tab's log strip (its 88px short-screen floor and the log lines' 80px right padding), the Line tab table's 80px bottom padding, and the Field tab's own `.fp-mic` placeholder, which would otherwise be a dead mic on a tab with no real one. So a coach who turns the mic off, or keeps it for lineups only, gets that space back on exactly the tabs the button left. New reservations should take the same gate. Pinned by `tests/scenarios/20-narration-mic-setting.spec.ts`.
- **A denied microphone gets its own toast.** Both layers' start failures reach the mic button (`lineupNarration.start()` rethrows, as `narrationEngine.startRecording()` always did), and it tells a `NotAllowedError` from `getUserMedia` apart from every other cause. Browsers do not ask twice: WebKit remembers a denial for the life of the page (a reload or a fresh launch of the home-screen app clears it), Chrome remembers it for the site. So every later tap fails the same way at once, which a coach who hit Deny by accident reads as a dead mic. The toast says how to get the prompt back, stays up 15 s rather than the 4 s default because it has to, and carries a **Hide mic button** action that flips the setting to off — the way out for a coach who meant it. Toast actions are a general `showControllerToast` option (`options.actions: [{label, onClick}]`, styled in `css/toasts.css`). There is no way for a page to re-prompt after a denial; that is a browser rule, not ours.
- **Line-report toast lifetime**: the confirmation toast ("7/7 selected. Added: Kris. Off: Wes") is a whole line plus a miscount flag, so it gets reading time rather than glance time — **3× the 4s default on the Line tab** (where the checkboxes beside it already tell the story) and **6× off it** (where the toast is the only feedback). It's dismissed early the moment the coach visibly moves on — point start (via `startNextPoint` → `lineupNarration.onPointStarted()`), a fresh narration superseding it, or leaving the game screen (`breakside:screen-shown`) — plus the usual manual close/swipe. `lineupNarration` holds the live toast and clears its handle through the toast's own `onDismiss`, so a manual close never leaves a detached node behind.
- **Capture**: `narration/lineupNarration.js` opens the same transcription-only Realtime session, but vocabulary-biases the recognizer toward the **full active roster** rather than the on-field seven — calling a line is precisely about naming bench players.
- **Extraction**: on stop, the transcript is POSTed to **`POST /api/narration/lineup`** (`breakside_server/narration_lineup.py`) along with the full roster (names, nicknames, jersey numbers, and each player's gender group), the **expected player count**, the **previous point's lineup**, and the current on-screen selection. The endpoint returns `{players, unmatched, note, fills, …}` — the resulting set of roster names, plus any counts for the Lines tab to fill.
- **Tap-equivalent contract** (see `_build_lineup_prompt` / `_derive_players`): the model NEVER outputs a lineup. It returns only the voiced changes — `{"in": [names], "out": [{name, said}]}` — the verbal equivalent of tapping names on the list, and the SERVER derives `players = (current_selection − outs) ∪ ins` by set arithmetic. Picking, completing, or trimming a line is therefore structurally impossible (the Wholesale-then-"3 go in" fill-out bug class is dead: there is no slot for the model to fill). Bare names add; off/sits/replaced-by language removes; "same line"/"run it back" expands to the previous lineup as ins; later statements override earlier ones and retracted changes vanish; asides are ignored; the expected count is toast context only. An empty selection stays empty — there is NO fallback to the previous lineup (Wholesale means Wholesale). Reciting "the line is X, Y, Z" over a non-empty selection unions (9/7 toast) rather than replacing — clear first for a fresh line.
- **Voiced clear-all**: "wholesale" (coaches verb the button name), "everybody comes off", "all players come off", "clear the line", "start fresh" set `clear: true` with the quoted words in `clear_said`; the server honors it only when the quote occurs in the transcript AND matches a collective-clear lexicon (`_CLEAR_LEXICON_RE` — includes the "whole sale" STT split). A verified clear empties the selection before ins apply ("Let's get a wholesale, then put in Kris and Charlie" → exactly those two) and cancels ins spoken before it; the client applies legitimately-empty results only when `voiced_clear`/`voiced_out` justify them, so "nothing heard" still can't wipe.
- **Out-evidence guards**: each `out` entry must quote the coach's removal words (`said`), and the server honors it only if the quote (a) actually occurs in the transcript and (b) references that player by name token, nickname, or jersey number (digits or spoken words, "number five"). This deterministically kills the two small-model failure modes observed in eval: fabricated removal quotes, and "absent from a recited list" treated as removal. Dropped outs are logged. Roster names that embed jersey numbers ("Jamal 23") must be emitted byte-for-byte; the client matcher's normalized tier is the safety net. The reply leads with a `changes` worksheet (`[{out, in}]`, corrected substitutions only) that the model fills before materializing `players` — added for the Haiku slow-pass flip (`NARRATION_SLOW_MODEL=claude-haiku-4-5`, which lineup inherits via its model fallback); it eliminated Haiku's pad-to-expected-count and note/list-contradiction failures, bringing it to parity with Sonnet on the lineup eval matrix at ~half the latency. The `changes` field is advisory — the endpoint returns only `players`/`unmatched`/`note`.
- **Apply**: returned names are re-validated against the roster (`narration/lineupResolve.js`, unit-tested under `tests/unit/`) and applied through selectLine's `applyLineSelection('main', …)` — the same path as the Wholesale/Auto buttons, so pendingNextLine writes, checkbox sync, subtitle, and cloud sync all behave identically. Matching is digits/decoration-tolerant: a unique **normalized** tier (strip digits, `#`, quoted-nickname spans, punctuation) absorbs the model returning cleaned names against number-embedded roster names (the number-embedded-roster bug) — ambiguous normalizations ("Jamal 23" vs "Jamal 40") deliberately don't match. Error or empty results **never** clear the existing selection. Toasts are sideline-short and delta-based — `"5/7 selected. Added: Priya"`, `"7/7 selected. Added: Kris. Off: Wes"`, `"No roster match: \"Zeb\" — selection unchanged"` — with the model's free-text `note` demoted to the console.
- **Permissions**: gated on `canEditSelectLinePanel()` (Line Coach rule), checked both at record start and again at apply time.
- **No graceful no-LLM fallback**: unlike `/finalize`, `/lineup` 503s without `ANTHROPIC_API_KEY` — there is nothing sensible to return without a model. The model defaults to the finalize pass's (`NARRATION_LINEUP_MODEL` overrides, else `NARRATION_SLOW_MODEL`).
- **The closed roster** (shared with squads, `narration_common.py`): a coach names only players on the roster, so a name the recognizer mangled is one of them. The prompt says so, and the server resolves every `in` / `out` name itself (`_resolve_roster_name`: the exact ladder, a bare jersey number, then the single closest roster name), so `players` always carries roster spellings and a stranger lands in `unmatched` rather than in the line. The search has a bound per request (§ Narration limits, "The work one reply can cause"). A name the model gave up on is recovered as an IN only when its worksheet phrase is a plain "in" with no removal words; "Kris in for Dayna" is never guessed at. The prompt leads with the `phrases` worksheet (each phrase and what it does: in / out / swap / clear / aside), which replaced nothing the Haiku eval relied on and passes the same matrix.
- **Group phrases and counts** (`groups` in the reply; shared lexicons and `_verified_group`): "two more women", "add a guy", "three more" come back as `fills: [{group, count}]` once the quote is found in the transcript, names its gender group and contains its number. The Lines tab fills them with the Auto button's own pick (`computeAutoLine(names, {count, eligible})`: position, rest, O/D line, playing time), adding exactly that many — the coach said how many, so the field count and the gender ratio are not consulted and the line may pass seven, which the toast's `9/7` then shows. "The guys come off" is a whole group coming off (`voiced_group_out`), expanded by the server over the current selection and sparing anyone the coach names in the same breath. What a group phrase *does* is cross-checked against its quote: a count going in must contain no removal words (`_REMOVAL_RE`), a group coming off must. A number coming off, or a whole group going in without the word "auto" (next bullet), is refused — there is no rule for who. Wrap-ups ("Omar completes the lineup", "that's the seven") still fill nothing; the live matrix asserts no fill appears on any scenario that did not ask for one.
- **Voiced Auto** (a `groups` entry with `"does": "auto"`; `_auto_evidence_ok` in `narration_common.py`): "auto the rest", "auto-pick the rest", "auto-select everybody else", "auto the line" hand the remaining picks to the Auto button, and "auto-pick the FMPs" / "auto the guys" hand over one gender group. The server honors it only when the quote is in the transcript and contains the word "auto" — nothing else ("fill in the rest", "that completes the line") is taken for it — with no removal words beside it, and returns `voiced_auto: ["ANY" | "FMP" | "MMP", ...]`; it names nobody. "Otto" is accepted for the word when no roster player answers to it (a recognizer spelling), and the client biases the recognizer with "Auto" for the same reason. The Lines tab applies it last, after names and counts, by running `computeAutoLine(names)` — the button's own computation: field count, gender ratio, then the coach's priority order. For "ANY" it keeps every pick; for a gender group it keeps the picks of that group and leaves the other slots open, so under a 4:3 ratio "auto-pick the FMPs" fills the women's slots and the coach names the men. A voiced Auto that adds nobody (full line, no open slot for that group) says so in the toast, and the button's handler/cutter warning is carried over when it completed the line. With a count ("auto-pick two more women") it is a count like any other. "the rest" is taken out of a group quote before the removal-word check (`_has_removal_words`), since `_REMOVAL_RE` has "rest" for "Wes rests". Two prompt lessons from the build, both measured on Haiku 4.5: the phrase worksheet deliberately has no "auto" kind (adding one took the retraction scenario S5 from 29/30 to 26/30; without it, 20/20), and the rule says in so many words that Auto only fills open slots, because "Wholesale. Auto-select everybody." lost its clear in two of three tries before the rule said so (60 of 60 after, across three scenarios with a clear). Squad narration has its own voiced Auto on the same evidence check (§ Squad Narration, "Voiced Auto"); there Auto deals both squads, which is a different operation, so the two share the guard and nothing else.
- **Debug seams**: `window.lineupNarration._applyResult({...})` drives the apply path from the console/Playwright without mic hardware or an API key (pinned in `tests/scenarios/28-lineup-narration.spec.ts`); `await window.lineupNarration._narrate('Kris in for Wes, and two more women')` drives everything after the recognizer — the real request, server and model — from typed words.

### Squad Narration (scrimmage picker)

A third layer, a sibling of lineup narration, for the New Scrimmage / Edit Squads picker (§ Intrasquad Scrimmages): the coach says who goes on which squad instead of tapping pick buttons. `narration/squadNarration.js` (a spec over the shared capture layer: the strip under the picker's Clear / Auto row, the payload, the apply), `narration/squadResolve.js` (pure: the server's squads → the picker's assignment, the delta, the toast; `tests/unit/squadResolve.test.mjs`), and `POST /api/narration/squads` in `breakside_server/narration_squads.py` (`test_narration_squads.py`). What it shares with lineup narration is tabled in § Lineup Narration.

- **Entry point is the same mic FAB.** `micButton.js` has a third target, `squads`, chosen whenever the picker is open (`squadNarration.isDialogOpen()`, read from the dialog's seam `getSquadDialogContext()`), ahead of the game-clock rule: on the team list there is no game to narrate, and over a game (Edit Squads from the in-game menu) the picker is what the coach is looking at. A busy layer still wins over everything, so a squad recording stays stoppable if the picker closes under it (the close event also stops it, and the result is then discarded with a toast). The button shows while the picker is open unless the mic setting is *off*; *lineups only* allows it, since calling squads is a lineup-type job. `teams/scrimmageDialogs.js` dispatches `breakside:scrimmage-dialog` on open and close; both narration modules listen, nothing polls. CSS: the idle button normally waits under modals (z-index 990 against 1000); `body.scrimmage-dialog-open` lifts it over the picker and lifts the first-use disclosure modal over both, and the dialog body keeps the button's corner clear on the usual `body.mic-button-visible` gate (`css/teams.css`).
- **Capture** biases the recognizer toward the whole roster plus the two squad names, which are what tell this narration apart from a line call.
- **The model reports, the server applies** (`_build_squads_prompt` / `_derive_squads`, which returns a `SquadDerivation`). The reply is `{"phrases", "assign": [{name, squad}], "groups": [{group, squad, count, said}], "rest", "out": [{name, said}], "clear"}`. Five things are the server's, never the model's:
  - **The default squad.** `squad` is spelled as the coach said it or **left blank when no squad was said**; the server maps squad words to the two keys (`_squad_key`: the name, a word of it, the key letter) and puts every blank placement on the first squad. A coach who rattles off names fills Dark, or whatever the first squad is called.
  - **The closed roster.** A coach setting up a scrimmage names only people on the team, so a name the recognizer mangled is one of them. The prompt says so ("Dayna" on a roster with a Dana IS Dana), and the server does it deterministically when the model does not: every placed name goes through `_resolve_roster_name` (the exact ladder, then `_closest_roster_name`: `difflib` similarity against each player's name, each word of it and the nickname, a prefix and a shared first letter counting for a little, taken only above `_CLOSEST_MIN_SCORE` and clear of the runner-up by `_CLOSEST_MIN_MARGIN`, so a name that could be two players stays unmatched). A model that gives up and lists the word in `unmatched` is recovered too: the squad comes from its own **worksheet** (`phrases`: the transcript cut into placement phrases, each with the squad it names, which the prompt has the model fill first), and only from a phrase that really is in the transcript and is not a sit-out. A word the model listed as unmatched *and* placed is dropped from `unmatched`. This was the first production report: "Daniel" heard as "Dania" was dropped about half the time by both models before the rule.
  - **Collective phrases.** "Everyone else on Black" (`rest`), "the FMPs on Orange", "the rest of the guys on Black" (`groups` with `count: null`) are only reported, each with a quote that must occur in the transcript. The server expands them over the roster (`_apply_squad_changes`), which the client now sends with each player's `gender`, `here` (the "here today" box) and `pinned` (placed by the coach rather than dealt by Auto; see § Intrasquad Scrimmages). Nobody who is not here is ever swept up. A **rest** — ungendered, or a group quote containing a rest word (`_REST_LEXICON_RE`) — leaves pinned players where the coach put them, which is what makes narrating in several recordings work ("Alice, Bob, Carla on Dark", stop, "everyone else on Light"); a whole group ("all the women on Orange") moves pinned ones too. Groups are applied first and an ungendered rest covers whoever no group claimed; named placements and sit-outs are applied over all of it. The **gender group is read from the quote** (`_group_in_quote`, `_GROUP_LEXICON`: FMP / GMP / female(-matching) / women / girls / ladies; MMP / BMP / male(-matching) / men / guys / boys, tolerant of "F.M.P.s" and "FMP's") and outranks the model's label, because both models take "GMPs" for a mishearing of "MMPs".
  - **Counts.** "Two more FMPs on Dark", "another guy on Light", "three more on Black" (`group: "ANY"`) are verified (the quote must contain the number, `_count_evidence_ok`) and returned as `fills: [{squad, group, count}]` — nobody on the server picks players. The client picks (`narration/squadResolve.js` → `pickForSquad` in `store/scrimmage.js`): one at a time by the Auto button's balance rules, from players who are here, in the group and not pinned; players off both squads first, and only when there are none does a pick come off the other squad, which is what "two more on Dark" has to mean over a fresh Auto deal. A count that cannot be filled is said in the toast ("Only 1 of 2 FMPs free for Dark").
  - **Voiced Auto** (2.31.0; the picker's Auto button by voice). "Auto the rest", "auto-pick the rest", "auto-select everybody else", "auto the squads", and for one gender group "auto-pick the FMPs" / "auto the guys", are reported as a `groups` entry with `count: null` and a blank squad, and returned as `voiced_auto: ["ANY" | "FMP" | "MMP", ...]`. The evidence is the lineup layer's (`_auto_evidence_ok`: the quote is in the transcript and holds the word "auto", or "Otto" when nobody on the roster answers to it; no removal words), plus one check that is the picker's own, `_hands_to_auto`: **the quote must not name one squad**. Auto deals across both, so "auto the rest onto Black" is not a deal but "the rest onto Black", and is applied as that; the squad is then read from the quote (`_squad_in_quote`), because both models, told that Auto takes no squad, leave the field blank, and a blank squad means the first one. Naming both squads ("auto the rest between Orange and Black") is still a deal. The reverse slip is guarded too, and matters more: "Dana on Black, auto the rest" filed under `rest` with the squad carried over from Dana would send the whole team to Black, so a `rest_said` that holds the word and names no squad is a deal, never a squad. With a count ("auto-pick two more guys for Black") it is a count like any other. The client deals last, after names, sit-outs and counts (`resolveSquadResult` → `autoFillSquads` in `store/scrimmage.js`, the button's own code and the coach's priority order): everyone who is here and on neither squad, around whoever is already placed; like the button's, the picks are not pinned, so a later "everyone else on Black" may still move them. A gender group is dealt against that group's members only, so "auto-pick the FMPs" gives each squad the same number of FMPs whatever else is on them (dealt against everyone, three MMPs already on one squad would push the first three FMPs to the other). As with the button, nothing already on a squad moves: a fresh deal needs a clear first, and the prompt says that Auto never stands in for one ("Start over. Auto everybody." is a clear and a deal). A voiced Auto with nobody left to place says so in the toast.
  Sit-outs (`out`) need quoted evidence that names the player, a mangled name included (`_quote_names_player`); a clear needs the collective-clear lexicon and un-pins everyone. The reply carries the FULL derived squads (`current_squads` ± changes), so the client replaces the picker's assignment outright, then applies the fills, then a voiced Auto. Authorization is `require_body_team_recorder` on the body's `teamId` (Coach or Stat Keeper: whoever may start the scrimmage may narrate its squads), since a new scrimmage has no game yet. The server logs one line of counts per request (placed, out, groups, fills, autos, unmatched, closest-name resolutions, guard drops), no names and no transcript. The 2.26.0 client, which sends none of the new roster fields and ignores `fills`, still works against this server, and a client older than 2.31.0 ignores `voiced_auto` (it places the names and deals nobody).
- **Apply and toast**: `resolveSquadResult` works out the picker's next state — the assignment, who is not here, who the coach placed — and `applyNarratedSquads()` on the dialog seam sets all three (then `renderTable`). **A narrated sit-out unticks the "here" box** rather than only taking the player off a squad, so Auto, a later "everyone else" and a count all leave them alone; a player the coach places is here whatever the box said. Named players and count picks are pinned. The toast is counts plus the delta (`"Orange 5 · Black 4. To Orange: Alice, Bob. To Black: Dana. Out: Eve"`), a warning when something did not match, a count ran short or a voiced Auto found nobody to place. An error result, or one in which nothing was heard, never touches the picker.
- **Testing it.** `window.squadNarration._applyResult({...})` drives the apply path without a server (pinned in `tests/scenarios/18-intrasquad-scrimmage.spec.ts`); `await window.squadNarration._narrate('Alice and Bob on Dark')` drives everything after the recognizer — the real request, server and model — from typed words, which is how the feature is checked over a dev backend started with `ANTHROPIC_API_KEY`. **The gate for prompt changes is the live matrix** in `test_narration_squads.py` (`NARRATION_LIVE_TESTS=1 pytest test_narration_squads.py -k live`: 28 scenarios on both lineup models, about two and a half minutes and a few cents; every scenario that says nothing about Auto is also held to no Auto being heard). The prompt shipped without one in 2.26.0, which is how the mangled-name miss reached production; do not change `_build_squads_prompt`, or anything in `narration_common.py`, without running it (and lineup's). Its mangled names are deliberately not the ones the prompt uses as examples.

### Narration clip recorder (opt-in, device-local)

`narration/clipRecorder.js` keeps a copy of what a narration session heard and produced, so misheard clips can be replayed through the test harness (`breakside_server/tests/narration/`) instead of guessed at. It exists because the harness's scenarios are TTS-clean or synthetic and the real failures happen on sideline audio.

- **Privacy contract** (mirrored in `privacy.html` § Voice narration): off by default; the Advanced Settings toggle (`narration.recordClips`) persists `true` only after the recorder's own disclosure is accepted (`confirmOptIn()`); clips live in this browser's IndexedDB (`narration/clipStore.js`, database `breakside-narration-clips`) and leave the device only through the coach's Export action (share sheet, else download). **There is no upload path** — that absence, not a deployment gate, is the guarantee; do not add one. Retention trims clips older than 30 days or beyond 200 MB total, after every save and at startup. A browser that has never saved a clip never opens the database: the first save sets a `localStorage` marker (`breakside_narration_clips_used`), and the startup trim, the manage dialog's listing and Export all / Delete all are all gated on it, so the feature leaves no trace on a device that did not opt in (pinned by `tests/scenarios/29-narration-clips.spec.ts`). Signing out, and another account opening the app on the device, delete the database and turn the toggle off (§ Whose data a device holds).
- **Capture**: `realtimeSession.setAudioTap({onSessionStart, onAudioChunk, onSessionStop})` observes the outgoing PCM16 chunks *after* they are sent, so a clip is byte-identical to what OpenAI heard (the harness streams PCM16 at 24 kHz). `onSessionStop` fires exactly once per started session — normal stop, capture failure, or socket death (`aborted: true`). Which surface owns the session (`kind`: `events` | `lineup` | `squads`, else `unknown`) is inferred from each surface's `getPhase()`, all of which are `connecting` before they call `start()`, so no surface knows the recorder exists. The transcript is the session's own at stop (kept per utterance: § The transcript and the stop path), so a clip's audio and transcript describe the same session even when the recognizer left a word out. The clip also records which build heard it (`app`: version, build, deploy label).
- **Context**: roster, on-field line and the slow pass's `game_context` are snapshotted at start, **for the two in-game surfaces only**. The squad picker opens from the team screen, where `currentGame()` is whichever game was open last; its first real clips (2026-11-25) came out carrying that stale game's id, score and line. A `squads` or `unknown` clip therefore has no game context, and the bundle writes `game_context: null` rather than inventing one.
- **Results**: three bus channels carry the model's answer back to the clip of the session that produced it. `narrationFinalized` is published by the engine after `/finalize`. `lineupResolved` and `squadsResolved` are published in one place, the shared capture layer (`rosterNarration.js` `processTranscript`), on the channel each layer names in its spec (`resultChannel`). Those two carry the request as well as the response, which for squads is the whole picker state the pass was given (pool, who is here, who is pinned, squad names, current placement); the clip's roster is replaced by that pool.
- **Whose answer it is**: `realtimeSession` numbers its sessions; `stop()` returns the session's id, and the tap is told it at start and at stop. Each publisher passes on the id its `stop()` returned, and the recorder keeps every kept session's save promise under that id (`savesBySession`, the last 16), so an answer finds its own clip however late it arrives, and one that beats the IndexedDB write still lands. Identity rather than recency, on purpose: until 2026-11-26 the target was "the clip saved last", which is wrong whenever sessions and answers interleave. In-point narration lets the next recording start, and finish, while the previous slow pass is still out (`micButton.js`), so the first answer landed on the second clip; and a clip whose own pass had failed picked up the answer to a later session that was not kept. An answer with no session id (words typed through a layer's `_narrate` seam: the same pass runs, but no session heard them), or naming a session that was not kept (setting off, a mis-tap), attaches to nothing. For the same reason the engine announces `payload.transcript` and not its live `accumulatedTranscript`, which the next recording's start has cleared by then. Pinned in `tests/scenarios/29-narration-clips.spec.ts` against a scripted recognizer (`tests/helpers/fakeRealtime.ts`): a spoken lineup through the real session module and capture layer, and two overlapping in-point recordings through the real engine.
- **Export** (`narration/clipBundle.js`, pure, unit-tested): one store-only ZIP per clip in the harness's scenario layout — `audio.wav`, `transcript.txt`, `roster.json` (`{roster, game_context}`), `meta.json`, plus `expected.draft.json` (ADD events from the slow pass), or `lineup.draft.json` / `squads.draft.json` (request + response). `expected.json` is deliberately not written: ground truth is hand-checked, then the draft is corrected and renamed. "Export all" makes one archive with a folder per clip.
- **Settings surface**: `advancedSettings.js` gained a `button` field type (`data-action="ns.fn"`, dispatched to a window namespace because the settings layer sits below the narration modules) for the "Manage clips…" modal, and the opt-in gate in `persist`.

---

## Users and Authentication

### Overview

Breakside uses **Supabase Auth** for user authentication, providing email/password login with JWT tokens. User accounts enable multi-coach collaboration during games, team-based access control, and spectator viewing.

### Authentication Flow

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   Landing   │────▶│  Supabase   │────▶│    PWA      │
│    Page     │     │    Auth     │     │   (JWT)     │
└─────────────┘     └─────────────┘     └─────────────┘
                          │
                          ▼
                    ┌─────────────┐
                    │  FastAPI    │
                    │  (verify)   │
                    └─────────────┘
```

1. User visits landing page (`breakside.pro`)
2. Signs in via Supabase Auth (email/password)
3. Supabase returns JWT access token
4. PWA includes `Authorization: Bearer {token}` on all API calls
5. FastAPI verifies the token's signature itself (next section)

### Token verification

The server checks every access token itself and never asks Supabase about one. `breakside_server/auth/jwt_validation.py` accepts two kinds of signature, each only when the server is configured for it:

| Token signed with | Header `alg` | Checked against | Setting |
|---|---|---|---|
| one of the project's signing keys (Supabase's current scheme) | `ES256`, or `RS256` if the project chose RSA | the public key the token names in `kid`, from the key set the project publishes | `SUPABASE_URL` |
| the legacy JWT secret | `HS256` | the shared secret | `SUPABASE_JWT_SECRET` |

At least one of the two settings must be present or the server refuses to start (`assert_auth_configured()`). With both set, both kinds are accepted, which is the state a project is in while it moves from the secret to a signing key.

The shared secret has a minimum length, 32 bytes (`MIN_SHARED_SECRET_BYTES`; HS256 wants a 256-bit key, and Supabase's own secrets are longer). A blank value counts as not set. A shorter non-blank one refuses the start: it is a placeholder or a pair of quotes left in a config file, and as an HMAC key it would be one that anyone can guess.

**A token cannot choose its check.** The header only selects which configured path applies. An `HS256` token is verified against the secret and nothing else, and is refused outright, before any signature check, once the secret is unset. A public-key token is verified against the published key with its `kid`, using the single algorithm that key's type implies (a P-256 key verifies `ES256`, an RSA key `RS256`). A key the token brings along or points to (`jwk`, `jku`, `x5u`, `x5c`) is never looked at. Anything in the key set that is not a public ES256 or RS256 verification key is ignored. So the usual confusions fail by construction: a published public key used as an HMAC secret, an RSA-signed token that names the elliptic-curve key, `alg: none`, the empty key. `test_signing_keys.py` holds a test for each.

**Expiry and the clock.** A token of either kind must carry `exp`; one without an end is refused, since it would be good for as long as its key is, whatever became of the session. Two machines never agree to the second, so the time claims (`exp`, `iat`, `nbf`) are read with 30 seconds of allowance (`CLOCK_LEEWAY_SECONDS`): a token stamped a moment ahead of this server's clock is accepted at once instead of being refused until the clock catches up, and a token is accepted for 30 seconds past its expiry. Seconds and not minutes, because the allowance is also time added to every token's life.

**The key set** (`auth/signing_keys.py`) comes from `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` and lives in memory. The address must be `https://`; plain `http://` is accepted only for a Supabase stack on localhost. The set is:

- kept current by a task of its own (`signing_keys.start()`, from the app lifespan): fetched at startup and again every ten minutes for as long as the server runs, whether or not anyone is signed in. Startup neither waits for the first fetch nor fails on it. Asking more often would be pointless, since Supabase's edge caches the document for ten minutes.
- fetched on the spot when a token names a key that is not in memory, at most once a minute, and every request waiting for that key shares the one fetch. Junk tokens cannot make the server hammer Supabase. A fetch that failed is retried sooner: after 5 seconds, then 10, 20, 40, and from there once a minute.
- never discarded because a fetch failed. The last set that loaded stays in use until a newer one arrives, so an outage of that endpoint signs nobody out.
- written to `signing-keys.json` in the data directory whenever it loads (when it changed, and otherwise once an hour so that the file's date stays recent). The file holds public keys only, rebuilt from the keys in memory. It is read in exactly one case: the server has loaded no set since it started and a fetch has just failed, which is a restart that meets an outage of the key endpoint. Without the file every signed-in request would be a `503` until the endpoint came back. A copy older than 24 hours, one saved for another key address, or one that does not read as a key set is ignored, and what is read goes through the same filter as the published document. Keys from the file do not count as a loaded set: the server keeps asking on the failure schedule above, a token that names a key the file does not hold is still a `503`, and the first fetch that works replaces them all. If no fetch works they are dropped when the copy is 24 hours old, counted from when it was saved and not from the restart, and public-key tokens are a `503` from then on. The start on the copy and the drop are each one `ERROR` line, so a restart that left the server unable to fetch its keys shows in the log even while sign-ins still work. A write that fails removes the earlier file (logged once): no copy is the safe state, and a copy that has fallen behind would vouch for a key the project may have withdrawn since. If the earlier file cannot be removed either, that is an `ERROR` line that says to remove it by hand.
- read with limits. One fetch has ten seconds in all, follows no redirect, and takes at most 64 KiB, counted while the body arrives and again while it is unpacked if the answer came compressed. At most sixteen usable keys are kept.
- fetched with one HTTP client for the life of the server. Building a client sets up TLS, several milliseconds of the event loop, so it is built once and not for every fetch. It keeps no connection open between fetches (ten minutes apart, the other end would have closed it) and no cookie from one answer to the next request, and a fetch that broke or ran out of time gets a new client the next time.

Two consequences. A key revoked at Supabase is still trusted here until a scheduled fetch returns a document without it: up to ten minutes, plus the ten minutes Supabase's edge may keep serving the old document. That bound holds on an idle server too, because the refresh does not depend on traffic; it does not hold while the key endpoint cannot be reached, since the old set then stays, in memory and, across a restart, in `signing-keys.json` for up to a day. To drop every key at once in that state, delete that file and restart. In the other direction this server adds no wait of its own: a token that names a new key causes a fetch on the spot. The twenty minutes Supabase asks for between creating a standby key and rotating to it are there so that every cache has the key before a token is signed with it.

**What a client sees.** An invalid, expired or unsupported token is a `401`, as it always was (the app's `authFetch` refreshes the session and retries once). A token that names an unknown key *while the key set cannot be fetched* is a `503`: the server cannot tell a good token from a bad one, and the right reaction is to retry, not to sign in again. Its `Retry-After` is the number of seconds until the server's own next attempt (1 to 60).

The same holds on the endpoints that also answer a caller who is not signed in (`get_optional_user`: the team, game and player lists, and an invite's preview). No token there means not signed in. A token that is presented and fails is still a `401` or a `503`, never an answer as if nobody were signed in: an empty team list reads as "your account is empty" to a signed-in client, and the client renews its session only when it sees a `401`.

**When nothing can verify a token.** One broken configuration cannot be refused at startup: no usable shared secret, and a project that turns out to publish no signing key. A project that still signs with its legacy secret, deployed to a server that lost `SUPABASE_JWT_SECRET`, is exactly that, and it would start cleanly and then refuse every signed-in request. So once the key set has been fetched and is empty while no secret is set, `GET /health` answers `503` (`jwt_validation.verification_problem()`) and the log carries an `ERROR` line beginning `No sign-in token can be verified`. `scripts/deploy-backend.sh` checks `/health` a few seconds after the restart and so fails a deploy that causes this, provided the key endpoint has answered by then; the log line is there either way. A key set that could not be fetched at all is not this fault: that is an outage, which may heal, and `/health` stays `200`.

**Moving a project from the shared secret to signing keys** needs no server code change and signs nobody out. The order matters, because the project's legacy API keys (`anon` and `service_role`) are themselves tokens signed with the legacy secret: revoking the secret ends them too.

1. Run with both `SUPABASE_URL` and `SUPABASE_JWT_SECRET` set, the usual state of an existing deployment.
2. In the Supabase dashboard migrate the JWT secret to signing keys, wait twenty minutes, then rotate. New sessions and refreshed tokens are signed with the new key from then on, and the server logs `First token accepted since start that was signed with public key ...` once.
3. When the access-token lifetime has passed (an hour by default; allow some margin), remove `SUPABASE_JWT_SECRET` from the server's environment and restart. Shared-secret tokens are refused from that moment, whatever state Supabase is in. Remove the line altogether; see the minimum length above.
4. Stop using the legacy API keys. Ship the app with a publishable key (`auth/config.js`, `landing/supabaseInit.js`) and give installed copies time to update, since each keeps the key it was loaded with. Give the server `SUPABASE_SECRET_KEY` in place of `SUPABASE_SERVICE_KEY`. Then disable the legacy keys in the dashboard, which shows when each was last used. Supabase requires them to be disabled before it lets the secret be revoked.
5. Revoke the legacy secret at Supabase.

At startup the server logs which of the two checks are on. Every change of the key set is logged with the key ids (`Supabase signing keys loaded: ...`, with `No longer published: ...` when a key went away); a key endpoint that stays down is logged for its first five failed attempts and then every thirtieth.

**Admin key.** Account deletion is the one place the server calls Supabase with elevated rights (`account_deletion.delete_supabase_auth_user`). `SUPABASE_SECRET_KEY`, a secret API key (`sb_secret_...`), is used when set and goes on the `apikey` header only: it is not a JWT, and Supabase's documentation says to send it there and not as a bearer token. Otherwise (a blank value counts as not set) `SUPABASE_SERVICE_KEY`, the legacy `service_role` JWT, goes on both headers as before. The server makes no use of `SUPABASE_ANON_KEY`.

**Tests never contact a Supabase project.** `breakside_server/conftest.py` unsets `SUPABASE_URL` for every test and puts a transport in the key loader that refuses every request, so a shell that exports a real project URL changes nothing. It also gives the saved copy of the key set no place, so no test writes or reads one unless it names a file of its own. A test of the key loader sets its own fake endpoint (`test_signing_keys.py`).

The app's own key (`auth/config.js`, `landing/supabaseInit.js`) is the project's public one, either the legacy `anon` JWT or a publishable key (`sb_publishable_...`). The app only hands it to supabase-js and sends it as `apikey`.

### Password management

All of it is Supabase-side; the API has no password endpoints. Design notes and
the testing recipe are in [docs/dev-notes/password-change.md](docs/dev-notes/password-change.md).

- **Change (signed in)**: Teams screen → Account section → *Change password…*
  (`teams/accountPassword.js`, markup in `index.html`, rules in
  `auth/passwordRules.js`). The dialog asks for the current password and
  `auth/auth.js verifyCurrentPassword()` checks it against GoTrue's password
  grant directly (`POST /auth/v1/token?grant_type=password`, then
  `/logout?scope=local` on the throwaway session it mints), so the app's own
  session is never replaced and no `SIGNED_IN` fires. Only then does
  `updatePassword()` call `supabase.auth.updateUser({ password })`. An
  unchecked-by-default box also revokes every other session
  (`signOut({ scope: 'others' })`, which keeps this one). Google-only accounts
  (no `email` identity) see a note instead of the link.
- **Reset (signed out)**: *Forgot password?* on either sign-in form sends
  `resetPasswordForEmail`. The link in the mail comes back as
  `#token_hash=…&type=recovery` and is finished on `/landing/confirm.html`,
  which has the form for the new password itself (§ Sign-in mail links).
  supabase-js announces a finished reset to every open tab as
  `PASSWORD_RECOVERY`, and a tab that shows the app or the landing page then
  opens its own form without a current-password field: `main.js` the same
  dialog in recovery mode, `landing/landing.js` the landing page's. That
  event is the only thing that opens either. Nothing an address says does,
  because an address is text that anyone can write into a link (§ Coming
  back from a sign-in).
- **Supabase dashboard dependencies.** A `redirectTo` is honoured only if it
  is on *Authentication → URL Configuration → Redirect URLs*; anything else
  falls back to the Site URL, i.e. the production root. Staging needs its own
  origin listed, with `/**` behind it, to receive reset links and the answer
  to a Google sign-in (§ Coming back from a sign-in). If *Secure password change* (require
  reauthentication) is turned on, `updateUser` answers
  `reauthentication_needed`; the dialog then points at the reset link rather
  than implementing the nonce flow.
- **Never redirect to `/app/`.** It is not a route: S3's 404 fallback serves
  `index.html` there, whose relative asset URLs then resolve under `/app/` and
  break. Every redirect and link targets `/`;
  `tests/unit/noAppPathRedirect.test.mjs` pins that. (Since 2.34.0 `/boot.js`
  sends a page opened there on to `/`, § Module Loading; the rule stands.)
- **Landing page twin.** The *My Account* modal on `/landing/` has its own,
  smaller change-password form (`landing/landing.js`): same current-password
  check against the GoTrue grant, same `updateUser`, no extras. `landing/` is
  classic scripts and cannot import `auth/passwordRules.js`, so the rules are
  hand-kept there, like `landing/apiOrigin.js`.
- **Minimum length.** A new password needs eight characters
  (`MIN_PASSWORD_LENGTH` in `auth/passwordRules.js`). That covers every form
  that sets one: sign-up in the app, on the landing page and on the join page,
  the form a reset link opens, and both change-password forms. A form that
  asks for a password that already exists (sign-in, *current password*) has no
  minimum, so an account made under an older rule still signs in. The number
  is repeated where a module cannot reach, in the `minlength` and placeholder
  of the inputs and in `landing/supabaseInit.js` for the landing scripts;
  `tests/unit/passwordRules.test.mjs` holds every copy to the module's, and
  `tests/scenarios/33-password-minimum.spec.ts` drives the forms in a
  browser: the three sign-ups, the landing page's reset-link form, both
  change-password forms, and sign-in in the app and on the landing page. The
  app's own reset-link form (the change-password dialog in its recovery mode)
  and the join page's sign-in are held by the unit test only. The floor
  that counts is the Supabase project's own minimum (*Authentication → Sign
  In / Providers → Email*): set it to the same number, since the forms are
  only a courtesy in front of it. A stricter answer from Supabase comes back
  as `weak_password` and is shown as it is.

### Whose data a device holds

The app keeps a copy of a coach's teams, rosters and games in the browser (`teamsData`, the sync queue and the rest of `LOCAL_DATA_KEYS`), and that copy outlives a session on purpose: a coach whose sign-in runs out at a field with no signal keeps what was recorded. A tablet is also passed from one coach to the next. `auth/deviceData.js` holds the rules that keep the two apart. It is pure and storage-injected (`tests/unit/deviceData.test.mjs`); `tests/scenarios/44-device-changes-hands.spec.ts` drives the pages. **A new storage key that holds anything of a person's goes on one of that file's lists** (`LOCAL_DATA_KEYS` for teams, games and unsent work, `PERSONAL_KEYS` for the rest); one that is on neither outlives every sign-out.

- **The stamp.** `breakside_local_data_owner` holds the id of the account the copy was loaded for. An account that signs in and finds its own id keeps the copy. One that finds no stamp takes the copy as its own: that is every device from before the stamp existed, and the one case where a copy can change owner. A device where someone left by a path that did not clear it, before this was built, hands that copy to whoever opens the app next.
- **Another account's copy is removed before anything is loaded or sent** (`takeOver`), with no copy kept, together with what else on the device is one person's: the cached team icons, an unsent feedback draft, the invite page's return note, and saved narration clips with the switch that keeps them. When the copy holds changes that never reached the server (the queue and the dead letter, counted from storage), the newcomer is asked first with a native `confirm()` (*The question*, below). Cancel signs that session out again (scope `local`, this device only) and leaves everything for the account it belongs to.
- **Leaving on purpose ends the session and clears the device there and then** (`endSession`, then `leave`): the app's Sign Out, the landing page's Sign Out, an invite page's *Use a different account*, and the sign-out that follows an account deletion. Each asks first when something never reached the server, and counts both kinds: changes still waiting to be sent, and changes the queue set aside after repeated errors, which it does not send again. They are counted on the device (`storedChanges()`), because every open page of the app has a queue of its own in memory, and one that only counted its own would erase what a second tab has written there without a word. The app's Sign Out tries its own queue once more before it asks, except when such changes of another tab are on the device (`waitingElsewhere()`): a page writes its whole queue, over whatever is stored. The stamp becomes `nobody`, which no account can claim, so that whatever a page still open in another tab writes back afterwards is removed at the next sign-in, the same account's included. While nobody is signed in, `saveAllTeamsData()` saves nothing on such a device: on a slow network the answer to a refresh can arrive after the sign-out and before the landing page. A session that ends by itself (`SIGNED_OUT` from the library) clears nothing.
- **The copy kept at sign-out** (`auth/signOutBackup.js`) is unchanged: written only when unsent work goes, for the account the stamp names, and gone after a day or at the next sign-in by anyone else.
- **Clear Cache** (`clearLocalData()`) is not a change of hands and takes the copy only. No screen has a button for it at present; the function is kept for the handler in `teams/teamList.js`.
- **The device's own preferences stay** through all of it: theme, panel states, the debug switch, the API override, export and statistics preferences, hints. They are nobody's data.

**One door for a session.** `auth/auth.js` takes a session as the page's own in one function, `takeSession()`, whichever way it arrives: found at start-up, announced by supabase-js, or returned to the sign-in form. It decides with `onArrival()` and acts before `currentSession` is set, synchronously, so nothing runs between the decision and the session becoming usable. It never asks: a session that needs the question sends a running page back to its start. `initializeAuth()` settles the stored session itself (`settleStoredSession()`) and does not wait for `INITIAL_SESSION`: a decision that destroys data should not hang on the library's emission order. Test mode (`enableTestMode`) does not come through it, and stamps nothing.

**The question** is put by a page that is starting, to somebody who is looking at it. A page that starts in the background waits until it is in view. Chrome answers `confirm()` with a no by itself, at once, in a tab that is not the one in front, and taken for an answer that would sign out whoever is just signing in, in the tab that is. For the same reason a no that comes back within 200 ms is not believed the first time: the question is put again at the next sign of a person (focus, a tap, a key), and what comes back then counts. The other tabs go on meanwhile, so everything is read again after each wait and each answer, and an answer counts only for the question it was given to. A browser test that dismisses this dialog has to take as long as a person would (`A_QUICK_READER_MS` in the spec).

**A running page never changes account.** supabase-js keeps one session per browser profile, shared by every tab, and `getSession()` reads it from storage each time. A page that is running for one account holds that account's teams and queue in memory. When a session for another account turns up, by an event or by `getFreshSession()` / `forceRefreshSession()` finding one, the page stops handing out tokens (`isAuthenticated()` goes false) and reloads; the fresh page settles ownership at start-up as above. `updatePassword()` checks the same thing first, because `updateUser()` acts on whatever session the library holds.

The same goes for the device. The store and sync modules read the local copy into memory as they load, before anything is known about a session, so `auth/auth.js` notes the stamp the device carried at that moment (`memoryGoesWith`) and compares it with the stamp there now (`handedOver()`): when the page comes back into view or out of the Back button's memory, when another tab changes the stamp (the `storage` event), and whenever a session is taken or handed out. If they differ the page reloads. A page that slept through a sign-out in another tab would otherwise wake with the first account's teams on its screen. So would one that heard of it: such a page has nobody signed in and leaves for the landing page, and the Back button can still bring it back with everything it had in memory. The check therefore does not ask whether anyone is signed in on the page; and a page with nobody signed in is handed no session by `getFreshSession()` or `forceRefreshSession()`, whatever the library holds. The stamp on the device is not enough by itself: a page that was waiting in the background while another tab took the device over finds the stamp of the very account it is about to start for, and still has the first account's data in memory.

**Ending a session.** `endSession()` in `auth/deviceData.js` is what every sign-out goes through, in the app and on the landing pages. A sign-out has two halves, telling the service and taking the session off the device, and the library's `signOut()` does both, in that order. It is not used, because of two things it does:

- A session that has run out is renewed before the service is told, and when that fails for want of a network the library returns early and leaves the session where it is. `getSession()` then answers `null` with an error, which looks like signed out, and the next page that has a network renews it and is signed in.
- The second half comes whenever the service answers, and takes away whatever session the device holds by then. A page that stopped waiting has gone on to its sign-in form in the meantime, so that can be the next person's.

So the helper does the halves apart. It tells the service (`admin.signOut()` with the session's own token) and waits five seconds at most; then it takes the session off the device through the library's own `_removeSession()`, which tells the other tabs too. What the service answers after that changes nothing, and a renewal still in flight does not bring the session back. When the wait is given up the service may not have been told, as with no network at all: the session is gone from the device all the same. This leans on three names the library does not document (`storage`, `storageKey`, `_removeSession`); `tests/unit/endSession.test.mjs` runs the helper against the copy in `vendor/`, so replacing that copy shows whether it still holds.

In the app the session goes before the data, and the page's own listeners are told last (`leaveDevice()` in `auth/auth.js`): `main.js` leaves for the landing page on `SIGNED_OUT`, so the library's own event is held back until the device is clear. If the session cannot be taken off the device, nothing is cleared and Sign Out says that it failed.

**The landing pages** are classic scripts and do not run the app. Their sign-out buttons go through `landing/leaveDevice.js`, which loads `auth/deviceData.js`, `auth/signOutBackup.js` and `store/storageKeyMigration.js` with `import()` when the button is pressed. It asks first when unsent changes are on the device (the page cannot try to sync them), ends the session, then clears. If the modules cannot be loaded it does not sign out and says so: a sign-out there must never leave the data behind without a word. Signing in on those pages needs nothing: the copy is settled when the app is opened.

**Narration clips.** `forgetClips()` deletes the IndexedDB database by name and turns `narration.recordClips` off, since the switch is a consent the next person has not given. The used-marker goes only once the database is gone, so a deletion that could not finish is tried again at the next leave. `narration/clipStore.js` closes its connection when told the database is being deleted and counts it, so that a start-up trim already under way does not open the database again and leave an empty one.

**Not done here.** Service-worker caches are not cleared at sign-out: pages are stored by path and API answers are never stored (§ Offline Support), and clearing them would take the offline start away. Signing out works with no network, and with one that stalls, for the reason above: the session is gone from the device, though the service may not have been told.

### Coming back from a sign-in

A sign-in with Google leaves the site and comes back to one of its pages with the result in the address: a session in the fragment (`#access_token=…&refresh_token=…`), or the reason there is none (`error`, `error_code`, `error_description`, in the query and in the fragment). A link from Supabase's own mail templates brings a session back the same way, tagged with the kind of mail (`type=recovery`, `type=signup`). Left to itself, supabase-js takes any session it finds there that the sign-in service confirms. That confirms whose session it is, not that the person at this browser meant to sign in as them. So the site settles first whether the library may look at the address at all. `utils/signInReturn.js` has the rule for the app; `landing/signInReturn.js` is its classic twin, loaded in the head of the landing page and of the invite page.

- **A session is taken only as the answer to a sign-in this browser started.** Each of the three Google buttons (the app's sign-in screen, the landing page, an invite's join page) makes up a random value right before it sends the visitor away. It keeps the value and the time as a note in local storage (`breakside_signin_started`), and puts the value in the query of the address it gives Supabase as `redirectTo` (`/?signin=<value>`; an invite page's own query stays beside it, except for the names the library reads a result from, because it reads the query over the answer in the fragment). The load that comes back makes its supabase-js client with `detectSessionInUrl: true` only if its address has the value of the note and the note is no older than ten minutes. Every other load makes it with `false`, and the library does not use the address. Whoever writes a link cannot know the value, so this holds while a sign-in is under way, and after one was given up at Google, as well.
- **One note, one answer.** The answer uses the note up, whether it brings a session or a failure. Any other address leaves the note for the answer that is still to come. A second press replaces the note of the first: of two tabs that are at Google at the same time, the one that left last is let in and the other is not. If nobody is signed in when the other comes back, it says to try again.
- **Supabase has to accept the address with a query.** On the Site URL's own scheme and host it always does. Any other copy of the site needs an entry under *Authentication → URL Configuration → Redirect URLs* that ends in `/**`; without one the visitor comes back to the Site URL, where there is no note, and is not signed in.
- **A session with a mail link's tag is never taken**, note or no note. The links in this site's own mails bring a one-time token to the confirm page instead (§ Sign-in mail links), so a Supabase project behind this site needs the templates in [docs/sign-in-mail-templates.md](docs/sign-in-mail-templates.md).
- **What happens to a result that is not taken.** Whoever was signed in stays signed in and is told nothing, since nothing has changed for them. With nobody signed in, the page shows its sign-in forms with a sentence of the site's own, chosen by what the address carried: a link that has run out, a sign-in that was not finished, one that took too long or was not started in this browser, a link of a kind no longer taken. The address's own words are never shown. The app does this on its own sign-in screen rather than leaving for the landing page.
- **Off the address at once, either way.** supabase-js reads the address while its client is being made: the lock both clients are given is a no-op, so nothing is waited for before that. So the result comes off right after (`landing/supabaseInit.js`; `main.js`, as soon as it has called `initializeAuth()`, which makes the client before its first `await`), with `history.replaceState`, so that no entry of the browser's history keeps it. What the library does next is ask the sign-in service about the session. That can take long and can fail, and people pass on the address of a page that does not work; it should not hold their session. (The app has to load its modules before it gets that far. One that never does still has the result in its address.) The rest of the query stays; an invite's code is in it. A reload in that moment, before the service has answered, loses the sign-in, and the visitor has to press the button again.
- **An invite is joined only with the answer.** The invite page keeps a note of its own that Google was chosen for this invite (`landing/inviteCode.js`), and finishes the join when the load that finds it also brought the answer.
- **Tests.** `tests/unit/signInReturn.test.mjs` runs both copies through the same cases and holds each page to the rule: which file it reads the address with, when, and what it makes its client with. It also runs the vendored library itself: what that reads from some thousands of addresses is compared with what the reader says of them, and the landing pages' own scripts are run up to the client, to see that a session is taken although the address is clean by then. A new copy of the library has to pass that. `tests/scenarios/40-sign-in-return.spec.ts` drives the app, the landing page, the invite page and the confirm page, signed in and signed out; `39-invite-page.spec.ts` has the way back from Google to an invite. The stand-in for the sign-in service sends a visitor back as the real one does. Google's own part, and an installed app on a phone, need a person.

### Sign-in check

Supabase Auth can be told to refuse a password sign-in, a sign-up or a
reset-link request that does not carry a token from a challenge widget (the
project's *Enable CAPTCHA protection* setting, among its Authentication
settings for bot and abuse protection). The app is built to send such a token,
from Cloudflare Turnstile, and to ship before that switch is turned on.

- **Off until a site key is set.** The site key is the widget's public half.
  It is declared in two places, `BREAKSIDE_TURNSTILE_SITE_KEY` in
  `auth/config.js` and `TURNSTILE_SITE_KEY` in `landing/supabaseInit.js`, and
  both are empty as committed. With no key the check does nothing: no script
  is loaded from Cloudflare, nothing is added to the page, and every request
  is what it was before. The widget's secret key never goes in this
  repository; it is entered at Supabase.
- **Order of enabling: the key first, the switch second.** A copy of the app
  with no site key cannot pass a password sign-in once the switch is on, and
  an installed copy updates only when it is next opened. So: set the same key
  in both places, add Cloudflare to `privacy.html` (a unit test fails while a
  key is set and the page does not name Turnstile), deploy, give installed
  copies time to update, and only then turn the switch on at Supabase.
  Turning it off again is the whole rollback. Sessions that already exist,
  token refresh and Google sign-in never need a token.
- **Which requests carry one.** Those the switch covers: `signIn`, `signUp`,
  `resetPassword` and `verifyCurrentPassword` in `auth/auth.js`, and their
  counterparts in `landing/landing.js` and `landing/join.js`.
  `verifyCurrentPassword` is a raw password grant, so there the token goes
  into the JSON body as `gotrue_meta_security.captcha_token`, the place
  supabase-js puts it. Setting a new password (`updateUser`) is not covered
  and sends none. Neither is finishing a link from a sign-in mail
  (`verifyOtp`); the confirm page's two requests for a new mail
  (`resetPasswordForEmail`, and `resend`, which the switch also covers) carry
  one (§ Sign-in mail links).
- **How a token is got.** `auth/captcha.js`: `createCaptcha({ siteKey, win,
  doc })` returns `getToken()` and `prepare()`. The first use loads
  Cloudflare's script from
  `https://challenges.cloudflare.com/turnstile/v0/api.js` (Cloudflare requires
  that address, so it cannot be vendored; it is one of the two scripts the app
  takes from another origin, Google's for the Sheets export being the other,
  and it is loaded only where someone is about to sign in) and draws one
  widget in *execute* mode into `#signInCheck`, a strip across the foot of
  the page that takes no room and lets clicks through; once drawn it stays
  for the life of the page. Each `getToken()` is a fresh run of that widget,
  since a token is good for one request; the widget is reset after every run.
  Most runs need nothing from the person. `prepare()` is called when a
  sign-in form comes up (`showAuthScreen()`, the change-password dialog, the
  landing page's sign-in modal, the join page's sign-in form), so the first
  submit only waits for the challenge itself, about two seconds.
- **When Cloudflare wants a tick.** The widget shows itself in the strip,
  above any dialog, under a one-line caption. The caption is a live region
  that is always in the page and empty at rest; putting the text into it is
  what a screen reader announces. The focus goes from the field the person
  was typing in to the panel (a group labelled "Security check", focusable
  from script only): on a phone that closes the keyboard, which would
  otherwise cover the strip, and for a keyboard the next Tab is the box. The
  focus goes to the panel and not to the widget's frame because Turnstile
  keeps its frame in a closed shadow tree, out of the page's reach. When the
  run is over, focus that is still in the panel or the widget goes back to
  the field it came from, if that field can take it: a form that disables
  its fields while it is busy (the change-password dialog does) gets the
  focus on nothing, not on the panel. The person has two minutes, counted
  once: the widget asking again (a token that ran out before the tick) does
  not start the count over, and the widget is told not to restart itself
  when its own time for the tick runs out; it reports that instead, which
  ends the wait. A widget that asks while no request is waiting gets no
  caption: there is nobody for the tick to serve.
- **Never in the way.** If no token can be had, `getToken()` answers
  `undefined` and the request goes out without one. That is: the script is
  blocked or has not arrived within ten seconds; the widget reports an error;
  it neither answers nor asks within 20 seconds; or the tick does not come in
  time. A script tag that ran out of time is left in the page, because a
  download cannot be called off and the script would run on arrival anyway.
  For the next half minute, or until that download ends, later requests go
  without a token at once rather than wait ten seconds each or add a second
  tag. After that a request loads the script anew beside it, so a download
  that hangs does not leave the page without its check for as long as the
  browser lets it hang. Two copies arriving is harmless: the second keeps
  what the first set up and says so on the console, and should that ever
  change, a widget whose API object is no longer the page's is drawn again.
  With the switch off none of that changes anything. With it on, Supabase
  refuses the request with `captcha_failed`, and `describeCaptchaError()`
  turns that into one sentence for every form, which ends by saying to reload
  the page if it keeps failing; a refused current-password check is not
  reported as a wrong password. A page
  that has no site key at all when that refusal comes (an open tab, or an
  installed copy from before the key was set) says instead that the page is
  out of date and to reload it, which is the only thing that helps there.
- **Two copies.** `landing/` cannot import a module, so `landing/captcha.js`
  holds the same two functions word for word and exposes
  `window.BREAKSIDE_CAPTCHA`. Change `auth/captcha.js` first, then copy the
  two functions across. `tests/unit/captcha.test.mjs` runs both copies through
  the same cases against a stand-in widget, and fails if the two texts or the
  two site keys differ. `tests/scenarios/34-sign-in-check.spec.ts` drives
  every form with and without a key, the tick, and the out-of-date page,
  against stand-ins for the widget and for the sign-in service
  (`tests/helpers/authService.ts`). The stand-in is built as the real widget
  is (its frame in a closed shadow tree); a stand-in with a plain frame once
  passed a focus move that did nothing against the real one. Outside the
  suite, the module was run against Cloudflare's own script with its
  published test keys (a token, a failure, and a box left unticked until the
  wait ran out). A run that ends in a tick is for a person to do on staging
  once a key is set.
- **Hostnames, and local development.** A Turnstile widget answers only on the
  hostnames listed for it at Cloudflare (listing a domain covers its
  subdomains). On any other host, a localhost preview included unless
  `localhost` is listed, the widget reports an error and the request goes out
  without a token, which a project with the switch on refuses.
  `?testMode=true` signs nobody in and is not affected. To try the flow
  locally, Cloudflare publishes test site keys that work on every host.
- **Content security policy.** The policy allows
  `https://challenges.cloudflare.com` as a script source and a frame source
  (§ Content security policy). The policy that is *published* has to be that
  one before a key is set, or the widget is refused wherever the policy is
  enforced.

### Sign-in mail links

Supabase sends the mails that go with signing in: the one that confirms a new
account's address and the one that resets a password. With Supabase's own
templates the link in such a mail goes to the Supabase project's address,
which uses the link up and redirects to the site with the sign-in in the
fragment (`#access_token=…`), and the site does not take a session from there
(§ Coming back from a sign-in). The templates in
[docs/sign-in-mail-templates.md](docs/sign-in-mail-templates.md) link to the
site itself instead, and the site finishes the link:

```
https://<site>/<the page that asked>#token_hash=<hash>&type=<kind>
```

Three things are gained. The link in a mail from Breakside names Breakside's
own site, which is what a reader and a spam filter expect to see. A mail
program or scanner that opens every link before its reader does uses nothing
up, because nothing happens until a button is pressed. And the address is
written out under the link, so a reader whose mail program switched the link
off can copy it.

- **Where a link comes back to.** `{{ .RedirectTo }}` in a template is the
  page the request named, if the project accepts it (the Site URL's own
  scheme and host always; anything else only if it is on *Redirect URLs*),
  and the Site URL otherwise. So each caller says where its mail comes back
  to, and names an address **without a fragment**, because the template
  writes the token after it:

  | Asked from | Comes back to |
  |---|---|
  | the app's sign-up and *Forgot password?* (`auth/auth.js`) | `/` |
  | the landing page's sign-up (`landing/landing.js`) | `/` |
  | the landing page's *Forgot password?*, both places | `/landing/?reset=true` |
  | an invite's join page (`landing/join.js`) | that join page, with its query |
  | the confirm page's own "send it again" | the page the first mail came back to |

  A mail sent by hand from the Supabase dashboard comes back to the Site URL.
- **Getting to the confirm page.** Whichever page a link lands on sends it to
  `/landing/confirm.html?next=<path and query it landed on>#<the fragment>`.
  Three scripts hold that rule, because three kinds of page can receive a
  link and none can share a file with another: `/boot.js` (the app's page,
  before anything loads), `utils/appAddress.js` (the app's module graph: it
  throws, as it does at any address that is not the app's, so no module of
  the app sees the token and the app's own start-up cannot send the page
  elsewhere while the browser is on its way) and `landing/mailLink.js`, the
  first script in the `<head>` of every landing page. The rule is one test on
  the fragment, `/(?:^#|&)token_hash=/`; a link made by Supabase's own
  templates does not match it. `landing.js` and `join.js` start nothing on a page that is
  leaving (`window.BREAKSIDE_MAIL_LINK.leaving`). `/boot.js` and
  `mailLink.js` also listen for a change of fragment: an address pasted into
  a tab that already shows its page loads nothing, and is treated as an
  arrival.
- **A loop that cannot start.** The static origin answers a file it does not
  have with the app's page. If that ever happened to `confirm.html`, sending
  the link on from there would come straight back. So the app's page, found
  at that path, goes to `/` with nothing: the link is left unused for another
  try.
- **On the confirm page.** `landing/mailLink.js` reads the token and `next`
  from the address and takes both off it (`history.replaceState`) before the
  sign-in library is loaded. It hands the token over once, to
  `landing/confirm.js`, which holds it in a closure: not on the address, not
  in storage, not in a global, not in a log. `confirm.js` shows a button with
  words for the kind of link, and on the press calls
  `verifyOtp({ token_hash, type })`, the one place the token goes. Nothing is
  asked of the sign-in service before the press.
- **`next` is one of this site's own pages.** `mailLink.js` resolves it
  against the page's origin and keeps it only if the origin is the same and
  the path is one of `/`, `/index.html`, `/landing/`, `/landing/index.html`,
  `/landing/join.html`; the query is kept, a fragment is not. Anything else
  is `/`. The page never navigates to an address it was given.
- **After the press**, by kind:

  | `type` | Then |
  |---|---|
  | `signup`, `magiclink`, `email` | signed in; on to `next`. For the app, a mark in the tab's session storage (`breakside_just_signed_in`, the one `main.js` already reads) so that the install prompt shows as it does after a sign-in with Google |
  | `recovery` | signed in; the new-password form on the confirm page itself (`updateUser({ password })`, with the option to sign out other devices) |
  | `invite` | the same form, worded for a first password |
  | `email_change` | done, or "one more step" for the first of two links |

  A new account that began on an invite is back on that invite, signed in,
  with *Join Team* to press.
- **A link the service refuses.** A 4xx answer other than 429 means the link
  was used, has run out or was never good (`otp_expired`): the page says so
  in a sentence and, for `signup` and `recovery`, offers a form that asks for
  the mail again (`resend({ type: 'signup' })` or `resetPasswordForEmail`),
  with `next` as the place the new mail comes back to. Neither answer says
  that a mail went out; the service answers the same for an address it does
  not know. If this device is already signed in, the page says as whom and
  links onward. Anything else (no connection, a server fault, 429) says
  nothing about the link: the button stays, and the same press can be made
  again.
- **The sign-in check.** Finishing a link and saving the new password carry
  no token, and need none: Supabase does not put those two requests behind
  its challenge switch (§ Sign-in check). The two requests that ask for a new
  mail are behind it, and take a token from `landing/captcha.js` like every
  other form.
- **The templates and the frontend belong together.** A link made by
  Supabase's own templates signs nobody in here: its reader gets the sign-in
  forms and is told that the link is of a kind the site no longer takes. The
  sign-in service has done its own part by then, so a new account is
  confirmed and can sign in by hand; a reset has to be asked for again, and
  leads somewhere only once the templates are in place. The order is frontend
  first and templates right after it, since a link from the new templates
  that lands on a copy of the site without the confirm page does nothing
  there. Going back to the earlier templates takes an earlier frontend too.
- **Staging and production share one Supabase project**, so one set of
  templates serves both, and a template cannot be tried on staging alone.
  What makes a trial possible is `{{ .RedirectTo }}`: a mail asked for from
  staging comes back to staging, provided staging's origin and its paths are
  on *Redirect URLs*. So the confirm page has to be on staging and on
  production before the templates are switched, and from that moment both
  sites handle the new links.
- **What the Supabase project has to have.** *Site URL* is the site's own
  `https://` address; *Redirect URLs* lists every other copy with its paths;
  *Email OTP expiration* is what the mails say it is (they say one hour); and
  the six templates. The steps are in the templates doc.
- **Tests.** `tests/unit/mailLink.test.mjs` runs the three scripts as shipped
  over one list of addresses, the reading of a link and of `next` over tables
  that include every way to name another site, and holds each template in
  the doc to its rules (a subject that says Breakside, the link and the same
  address as text, no image, the kind its token is made for).
  `tests/scenarios/38-mail-links.spec.ts` drives the page in a browser
  against the stand-in sign-in service: nothing sent before the press, the
  token in the body of one request and nowhere else, each kind's ending, a
  refused link, a press that did not get through, the check on, a link made
  by Supabase's own templates, and a pasted address.

### User Roles

#### Persistent Roles (Team-Level)

| Role | Abilities |
|------|-----------|
| **Admin** | Full system access. Can modify any team, game, player. Can grant/revoke any role. |
| **Coach** | Full access to assigned teams. Administers the team: roster, settings, events, invites, members (and their email addresses), mailing lists, share links, deleting and restoring games. Plus everything a Stat Keeper can do. |
| **Stat Keeper** | Records games for assigned teams: starts, tracks and ends them (the game sync, the Active/Line Coach controller roles, narration). Reads what a Viewer reads. Nothing administrative, and no email addresses — the role exists so a sidelined player or a parent can keep stats on a scrimmage without being made a coach. Stored as `statkeeper`. |
| **Viewer** | Read-only access to assigned teams. Can watch games live, view statistics. |

The split is encoded once on each side. Server: `membership_storage.GAME_RECORDER_ROLES`
(`coach`, `statkeeper`) is what the recording dependencies check
(`require_game_sync_recorder`, `require_game_team_recorder` for the controller
endpoints, `require_body_game_recorder` / `require_any_recorder` for narration);
everything administrative stays on the coach-only dependencies
(`require_team_coach`, `require_game_team_coach` for delete / restore / the
team-list metadata patches / shares, `require_event_team_coach`, the player edit
rules). `test_statkeeper.py` is the matrix. Client: `store/roles.js`
`canRecordGames(role)` / `canManageTeam(role)` decide which team-list buttons,
settings sections and game-menu items a role sees (`store/storage.js`
`isStatKeeper()` / `canManageCurrentTeam()` for the current team). A `null`
role is a local-only team and reads as coach. The UI gating is a courtesy; the
server is the gate.

#### Dynamic Roles (Per-Game)

| Role | Abilities |
|------|-----------|
| **Active Coach** | Has write control for play-by-play events. Can modify current lineup between points. Only one per game. |
| **Line Coach** | Can prepare the next lineup during a point. Only one per game. Any Coach can claim this status. |

### Role Assignment

- **Admin**: Manually granted by existing Admin (stored in user profile)
- **Coach**: Granted via single-use invite code (7-day expiry)
- **Stat Keeper**: Granted via single-use invite code (7-day expiry), the same terms as a coach's: it hands out write access to games
- **Viewer**: Granted via multi-use invite link (permanent, revocable)
- **Active Coach**: Claimed by any Coach or Stat Keeper during a game; requires handoff from current holder
- **Line Coach**: Claimed by any Coach or Stat Keeper during a game; requires handoff from current holder

### Handoff Protocol

When a Coach requests Active Coach or Line Coach status:

```
1. Requester taps role button in sub-header
2. If role is vacant: Immediate claim, requester gets role
3. If role is occupied: Handoff request created
   - Requester sees "Handoff request sent..." toast (duration = timeout)
   - Holder sees toast with Accept (✓) and Deny (✗) buttons
4. Holder response options:
   - Tap Accept: Immediate transfer
   - Tap Deny: Request rejected, requester notified
   - Swipe toast away: Counts as Accept
   - Do nothing: Auto-accepts after timeout (configurable, default 10s)
5. Resolution:
   - On accept: Role transfers, both parties notified
   - On deny: Request cancelled, requester sees error toast
```

The timeout is configurable via `HANDOFF_EXPIRY_SECONDS` in `controller_storage.py`. The server provides `expiresInSeconds` in API responses so clients can show accurate countdowns despite polling delays.

This protocol also handles connectivity loss—any Coach can take over after the timeout if the current holder loses connection.

### Team Membership Data Model

```json
{
  "team_memberships": [
    {
      "id": "mem_TeamA-1234_user-abc",
      "teamId": "TeamA-1234",
      "userId": "user-abc",
      "role": "coach",
      "invitedBy": "user-xyz",
      "joinedAt": "2025-01-15T10:30:00Z"
    }
  ],
  "user_memberships": {
    "user-abc": [/* membership objects */]
  }
}
```

### Player records and rosters

A player record belongs to nobody in particular: it is a file of its own, and teams list players by ID. What decides who may read and change one is the rosters.

- **Reading and editing.** The members of a team that lists a player may read the record; its coaches may change or delete it (`assert_player_edit_access` in `auth/dependencies.py`). A record on no roster is its creator's (`createdBy`), which is what keeps the offline flow working: the app creates a player, syncs it, and only then syncs the team. An update never changes `createdBy`. Admins always pass.
- **A roster entry is a grant**, so a team write does not store `playerIds` as sent (`admit_roster_entries`). An entry is kept when the stored roster already has it; when the roster had it before (next point); when the player has a record that the caller may already edit; or when the player has no record yet, because the app's queue can deliver the team before the player. That last kind grants nothing while there is no record, and is taken away again when somebody who does not coach the team creates one (`release_roster_entries`; an administrator who creates a record is treated like any other creator, except that the team named in the request keeps its entry). Any other entry is dropped and the rest of the write is stored: failing the request would lose a coach's legitimate changes over one stale entry. The answer is still a `200`, with the dropped entries in `droppedPlayerIds`. Erased players are stripped the same way (§ Erasure).
- **A team remembers who it used to list.** Two devices do not always agree on a roster, and a team write replaces the whole document, so a write from the device that is behind takes a player off. Whichever coach notices has to be able to put that player back, including one who did not create the record. So each team file keeps `formerPlayerIds`: the players its roster listed and no longer does, the latest 500. The server writes it after a team write (`_roster_written` in `routers/teams.py`), no request can set it, and it is not part of the team as the API returns it (`team_storage.get_team` leaves it out; `former_player_ids` reads it). Only a player who had a record when they came off the roster is noted, and creating a record under an ID clears every other team's memory of that ID, so an entry that never was a grant cannot turn into one. An erasure removes the player from it like from the roster.
- **A roster is a list of player IDs, and is checked before anything reads it** (`_checked_roster`). A `playerIds` that is not a list is a `400` for everyone, administrators included; an entry that is not a valid ID, or is listed twice, is left out; more than 500 entries is a `400`. Every reader of a stored roster goes through `roster_ids` (`storage/index_storage.py`), which takes anything that is not a list of strings for an empty roster, so one team file of an odd shape, from an older server or written by hand, cannot stop the index or anyone else's work.
- The player upsert links a player only to a team the caller coaches, and `GET /api/players/{id}/teams` answers with the caller's own teams, not every team that lists the player.

### Erasure

*Deleting* unlinks: `DELETE /api/players/{id}` removes one file and leaves the player in every game that mentions them. *Erasing* removes the person, and is a separate pair of routes for a player, a team and an account, each with a preview that runs the same traversal with writes off (`storage/erasure.py`, `account_deletion.py`). There is no undo.

**What an erased player becomes.** Entity IDs are built from names (§ Entity IDs), so the ID has to go as well as the name. Each erasure mints a random stand-in (`Removed-3f9a1c02`, display name `Removed Player`), one per erasure so that two erased players never merge into one row of old statistics, and rewrites every reference to it:

| Where | What is rewritten |
|---|---|
| Games | `current.json`, every version backup and every conflict copy: roster snapshots, lines, events, and the lineup lists a substitution keeps |
| Sentences in a game | The note kept for each substitution and lineup correction: the player's name is replaced as a whole word. A first name that a teammate still in the game shares is left alone |
| Teams | Roster entries and saved lines |
| Tournament events | Roster entries, pickup players, the settings filed under the player's ID, and the lists that refer to players |
| Email lists | The player's contacts and event-list entries, mail held for the player's own address, log lines and delivery records (a send made only for that address goes whole); in what remains, the player's name where it is spelled out: subjects and senders' names in the log, and the names, notes and bounce subjects of contacts who stay |
| The record | Deleted last, so that an erasure interrupted half way can be run again |

A deployment that keeps its games under version control loses that history for the games an erasure rewrote; the receipt says so. The receipt also says what free text can still hold (only names spelled as the record spells them are found).

**Names in sentences somebody typed** (`free_text_rewriter`). In the email lists a name of two or more words is replaced wherever it is spelled out, whatever its capitals. A single word, a nickname or a one-word name, is not: in a sentence it cannot be told from an ordinary word (a player called Will, a practice in May) or from somebody else who goes by it, and a replacement cannot be taken back. Those lines are left as typed and the receipt counts them; a contact's name can be corrected in Email Lists, the app has no field for a contact's note (the receipt says to write in for one), and a subject or a sender's name in the activity log cannot be changed. Mail held for a coach's decision is left as it is. Of its text only the subject is read, and only to count: the receipt says how many messages are held and, if any spell out a name of two or more words, how many do. For a player known by one word it gives no such number, whatever the subjects say. Held mail goes fourteen days after it arrived (cleared out when a team's lists are next used, at an erasure, and when the server starts).

**Who may erase a player, and how far it reaches.** A team *holds* a player when its roster lists them. A roster entry is the one reference the server admits (§ Player records and rosters); a *mention* in a game, on an event roster or on an email list is something anybody can write into a document of their own team, so it gives that team no say.

- A player **with a record**: the caller must coach every team that holds the player, or be an admin. Otherwise `409` with the number of other teams, and nothing is changed. `DELETE /api/players/{id}` asks the same, so deleting the record first is no way round it.
- **Only the caller's own teams' documents are rewritten.** What another team's games, events or email lists say about the player is that team's: it stays as it is, and the receipt counts those documents (and names no team). Through the API a coach of that team erases the player there the same way. The app has no button for that: it offers Erase for a player on a roster, and that team's roster does not list this one. So the receipt says to write in. An admin's erasure has no such limit.
- A player **without a record** (a pickup player, or a player whose record was deleted): erased from the documents of the caller's own teams and nobody else's; `404` when those hold nothing under the ID. Nothing is said about other teams' documents, not even a count, because anyone can type an ID.
- **Names.** A display name is not an identifier, so it is matched far more narrowly than an ID. For a coach it counts in the coach's own teams, which is where a player who has left the roster may still be named without an ID (a saved line, a game from before games carried IDs); a teammate on the roster who shares the name keeps it, and the preview says how many matches were by name alone. For an admin it counts in the teams that refer to the player by ID, and a document elsewhere that has only the name is left and counted. What one team's documents call a player is never looked for in another team's.
- Asking again is answered with zero counts for whoever did it and for the coaches of the teams it reached. To anyone else an erased ID is not found.

**The list of erased IDs** (`erased.json`, `storage/tombstones.py`) is what makes an erasure last. The app is offline-first and re-sends whole documents, so a device that has not synced since would otherwise put the player straight back. With the list, a player write under an erased ID is refused, and team, game and event writes have erased players taken out before they are stored (`strip_erased_from_team`, `scrub_erased_from_game`, `strip_erased_from_event`); the email-list routes refuse to link one. An entry holds digests, never the ID or the name, and belongs to the teams the erasure reached:

- The ID can never be given to a new record by anyone. Inside a team's or a game's document it is recognised only for the teams the erasure reached; another team that sends the same ID gets its document stored as sent.
- A display name is remembered per team and matched only in that team's documents, and never against a value that sits where an ID belongs. Two teams each have a "Sam".
- Each entry records who asked and when, and is written before any file is rewritten. A list that cannot be read is set aside, not replaced.
- `POST /api/erased/clear` (admins) takes an ID off the list, for an erasure made by mistake. It gives nothing back; it only lets the ID exist again.

**On the device that asked.** Only when the server has answered that the erase is done does the app clean its own copy (`teams/erasure.js`, with the transforms of `store/erasureCleanup.js`, which `store/sync.js` applies to the queue it owns). After a failed erase nothing on the device is touched.

- An erased player is taken off every team the device holds and off the event that is on (`currentEvent`). The app sends a whole event when the next thing about it changes, so an event left as it was would put the erased ID into the next upload that waits.
- In the sync queue the player's own uploads are dropped. A team or an event that waits there loses the player and is sent as usual; so does a team's note of who was removed from it (§ Offline Support).
- An event keeps its people under `roster`, and the cleanup takes a player out of the same three places as the server's `scrub_tournament_event`: `playerIds` and the settings in `overrides` by ID, a record in `pickupPlayers` by its ID, or by its name when it has none.
- Uploads that were set aside after repeated errors (`syncDeadLetter`) are never sent again, so the server's own check never sees them. The player's own are dropped. A set-aside team or event that lists the player is cleaned and kept: the rest of it is a coach's work that did not reach the server, which a sign-out counts and asks about.
- Games are the exception. A game on the device, whether it waits, was set aside or is only cached, is not rewritten there: a player is referred to all through a game, and the copy on the device can be the only one. The server cleans a game as it arrives, and a change of a scrimmage's squads the same way; the receipt says how many games still wait, and a cached game is replaced by the stored one at its next refresh. A game that was set aside is never sent, so it keeps what it had until the device is signed out.
- For an erased team everything of it goes: the team, its games and events, in the queue, in the offline tables and among the set-aside uploads.

**Teams.** `POST /api/teams/{id}/erase` removes the team record with everything stored under its ID (memberships, invites, games, tournament events, share links, email lists) and, when asked to, the players it leaves on no roster. If another team's games, events or email lists mention one of those players, the record is erased all the same and that team's documents are left as they are; the preview and the receipt say so. A player who is not erased with the team is left on no roster, and the app has no Erase for one afterwards (it offers Erase in the edit dialog of a player on a roster, and no screen lists the others), so the preview says that the way then is to write in, and the app's receipt says it again (`teams/erasureNotes.js`). `DELETE /api/teams/{id}` is the small case only: a team with nothing but members goes with its memberships and invites, and one with content answers `409`.

A team's share links are those whose record names the team and those that open one of its games or events. They are found by reading the records and not by the look-up file, which can lack one, and the preview and the receipt count them that way (a link made while the erase runs goes too, and may be missing from the number). A record that cannot be read stops nobody's erase. It is the team's if the look-up file has it under one of the team's games or events. If the look-up file has it under nothing that is stored, it could be any team's: it is left, the preview and the receipt say how many such links there are (so do those of an account deletion that takes a team with it), and the log names them by their IDs, which are random.

A team's invites and memberships are found in the same way, by reading them all (`stored_invites`, `stored_memberships`). A damaged one (§ Server-Side Index) is the team's if the look-up file has it under the team, or if its file still names the team, and it goes with the rest, in an erase and in the plain delete. One that nothing places could be any team's. It stays, the log names it, and the preview and the receipt of an erase say how many of those there are: such a file lets nobody in, but it may have been this team's. Once somebody has put it right it counts again. For a team that was erased this means nothing, since an erased ID is never used again. The ID of a team that was only deleted can be: whoever puts such a file right should look which team it names, and delete it if that one is gone.

All of that data is keyed to the team's ID, and it can outlive the record (an older delete, an interrupted erase). **An ID with data still stored under it belongs to the coaches whose memberships of it are still there** (`team_dependants`, `may_claim_team_id`): creating a team under such an ID works for one of them or an admin and is `409` for anyone else, and the erase routes work on it for the same people. An ID with nothing stored under it is free. Whoever erased a team is answered when they ask again; everyone else gets the same `403` whatever the state of the ID.

**While an erasure is at work.** The server does not stop for an erasure: a game syncs, a coach saves the roster, a delivery report comes in. Each of those has to land wholly before the erasure or wholly after it, and the first kind has to be found.

- **One lock for game writes and for the list of erased IDs** (`tombstones.write_gate()`, which is the save lock of `game_storage`). A game write holds it from reading the stored game to writing the new one and its index rows, and an erasure is put on the list under it. So a game write is either done by then, and what it stored is on disk for the erasure to find, or it starts afterwards and is refused or cleaned as it is stored. What a route decided when the request came in may no longer hold by then, so the write asks again under the lock: `save_game_version` takes a `guard` (the sync route's checks that the caller may still record for the team, and takes erased players out of the incoming game and of the stored copy it merges with), and storage itself refuses a game whose team takes no writes (`TeamClosed`, which every route answers with `410`, or `409` while a delete is at work). `PATCH …/phase`, `…/end` and `…/scrimmage` go through the same check. A stored game keeps its team: a sync body without `teamId` does not take it off.
- **A team erase retires the ID first.** Then it lists what is stored under the ID, deletes that, deletes the record before the memberships, and looks once more for anything a request already under way stored in the meantime. The share links go before the games and events they open: if a link's record cannot be read, only its game or its event says which team it belongs to. They go in one step, because whoever makes a link or turns one off meanwhile has to wait for it (`share_storage.delete_shares`). The index files come last, and lose what an erase that stopped partway left in them. The first look at what there is needs all four look-up files (memberships, invites, share links, addresses of the email lists), so a damaged one is made anew before anything is deleted, and if one cannot be had, the erase is a `503` with nothing gone. (An account deletion looks at them before the sign-in identity goes.) What is damaged of another team's holds up nobody's erase. From the first step the team takes no writes: the team routes, the game writes and every route that needs a coach or a recorder answer `410` (after the role check, so nobody without the role learns anything about an ID). An erase that stops partway leaves the team like that until a coach of it, whoever asked for the erase, or an admin sends the same request again, which finishes it.
- **`DELETE /api/teams/{id}`** closes the ID for as long as it takes to see that the team has nothing but members and to remove it (`delete_team_if_empty`). That mark is in memory only.
- **A player erasure** writes the player down, then looks again at whatever was stored since it began its search (a sync that landed in between was stored as it came; `_written_since` keeps that second look to the game folders that changed). It rewrites each document under the lock that document's other writers hold: a game's current file under the save lock, a team or event file under that record's own lock. A request that read the file a moment earlier therefore cannot write its copy back over the cleaned one. Records are deleted under the same lock (`JsonEntityStore.delete`), so an update under way cannot put a deleted record back.
- **Email lists.** A team's mail folder is made by `create_mail_directory` and by nothing else. The log, the delivery records and held mail are written only while it is there, under locks that `delete_mail_directory` takes too, so a message on its way through the relay while its team is erased leaves nothing behind. A delivery report is recorded only for an address still among that send's recipients: reports come in for days after a send, and an erased address is no longer one of them. A damaged directory goes with its team like the rest of the folder, and the preview and the receipt say that the contacts in it cannot be counted. An account deletion and the erase of a player look through the directories of other teams as well, and pass over a damaged one. What it holds stays. The log says that there is one, and the preview and the receipt of a player's erase say it of the teams it searched.

Two things are not exact. A tournament event, invite, share link, email list or membership is refused for a retired ID where the request's access is checked, and the erase's last look removes one stored while it ran; a request held up between that check and its write for longer than the rest of the erase could still store one (a delete has no last look). And a roster or event save that was already under way when a player was written down can carry the erased ID until that document is next written, which strips it. All of this holds within one server process, which is how the server runs (the controller state of § Game Controller State needs the same).

**Accounts.** `DELETE /api/auth/me` deletes the caller's own account and nothing in the request can name another. The sign-in identity at Supabase goes first, and a failure there stops everything before a local file is touched. Then:

- A team whose only member was this account is erased exactly as above, including what is left under an ID whose record is already gone. The request must confirm it (`confirm_erase_teams`), and the preview names those teams. A team where the account is the last coach but others still belong must be handed over first (`409`).
- **No team goes with an account on a guess.** An erase cannot be taken back, and a membership whose file is damaged (§ Server-Side Index) does not say as what somebody is on a team, and perhaps not on which. If it is somebody else's, on a team whose last coach is this account, it counts as another member: `409`, and the preview says that a membership of the team cannot be read, because the list of members does not show it. If it is the account's own, on a team with no other coach, or if a team is to go and one that cannot be opened could be of any team, the server cannot tell: `503`, nothing is deleted, the sign-in identity included, and the log names the memberships to put right. (One that is broken, and that nothing places, will never say more than it does now, so nobody waits for it.) The same goes for every account while most memberships cannot be opened. The account's own damaged memberships go with it wherever the team has another coach.
- A damaged invite or membership that nothing matches to an account stays, and the preview says how many there are.
- A team that carries on is changed in one way only: the account's ID is taken out of its records, each under the lock that a delete of that record holds (one deleted at that moment would otherwise be written back). Share links the account made stay live for that team (the preview counts those that still work, to games and to events, on teams it has left as well); invites it made do not, on whatever team: an invite lets somebody in on the word of a person who is no longer there.
- Player records the account created that are on no roster are erased with it. What the documents of a team that carries on say about such a player, or about a player erased with one of the account's teams, stays as it is, and the preview says for how many players that is.
- Erasures the account asked for stay on the list without naming it.
- The access token already in the browser stays validly signed until it expires, so the account goes on a second list, `deleted-accounts.json` (`storage/deleted_accounts.py`: a salted digest and an end date, eight days, longer than any token can live). A verified token of a listed account is a `401`, on every route, so it can neither read anything nor write the user record back.
- If a step fails after the identity is gone, the person cannot sign in to try again. The log then carries a line beginning `ACCOUNT DELETION INCOMPLETE`, and `account_deletion.delete_local_data(user_id, confirm_erase_teams=True)` finishes the job; it is safe to run twice.

**While an account is being deleted.** The deletion is a look at the account's teams, one call to the sign-in service, and then the work on this server, with other requests arriving in between (`account_deletion.execute_account_deletion`):

- One account deletion runs at a time, from its look to its last step. Two coaches of one team who delete their accounts in the same moment are taken one after the other, so the second is answered as the team's last coach (`409`). A deletion that waits a minute for its turn gives up with a `503`.
- The account's own token is a `401` from the first step on, not only once the account is gone. If the deletion is refused or fails, the token is good again and the request can be sent again.
- The teams that go with the account take no writes and no new member from the look onwards: an invite to one of them answers `410` (not `409`, which the app reads as "already a member"). Whoever joined between the look and that hold is a member, and the deletion is then refused before anything is deleted (`409`, `teams_changed`). If the deletion does not go ahead the teams are open again.
- The call to the sign-in service has three outcomes, not two. Refused, or never connected: nothing was deleted (`deletedAnything: false`). Sent and not answered, or answered with a server error: the identity may be gone, so the answer says that (`deletedAnything: null`) and the log carries the `ACCOUNT DELETION INCOMPLETE` line. Sending the request again settles it, because an identity that is gone counts as deleted.
- From just before that call until the deletion has finished, the account's ID is in `account-deletions-unfinished.json`, the one place it is written down. A deletion that failed leaves it there until a retry or `delete_local_data` finishes the job, and so does one whose process was stopped in the middle; every server start logs the `ACCOUNT DELETION INCOMPLETE` line for what it finds there.

`delete_local_data` run by hand has none of these holds on a running server. A team that has gained a member by the time it gets there is kept and named in its result (`teamsKept`).

The previews and the erasures read every stored game, so they run off the event loop.

### Game Controller State

Per-game controller state (in-memory, managed by `controller_storage.py`):

```json
{
  "activeCoach": {
    "userId": "user-abc",
    "displayName": "Alice",
    "claimedAt": "2025-01-15T10:30:00Z",
    "lastPing": "2025-01-15T10:35:00Z"
  },
  "lineCoach": {
    "userId": "user-xyz",
    "displayName": "Bob",
    "claimedAt": "2025-01-15T10:32:00Z",
    "lastPing": "2025-01-15T10:35:00Z"
  },
  "pendingHandoff": {
    "role": "activeCoach",
    "requesterId": "user-xyz",
    "requesterName": "Bob",
    "currentHolderId": "user-abc",
    "requestedAt": "2025-01-15T10:35:30Z",
    "expiresAt": "2025-01-15T10:35:40Z"
  }
}
```

**Connected Coaches Tracking:**

The server separately tracks all coaches actively polling each game, regardless of whether they hold a role. This is stored in-memory via `record_coach_ping()` / `get_connected_coaches()` in `controller_storage.py`.

- Every `POST /ping` records the coach's presence with `{displayName, lastPing}`
- `get_connected_coaches(game_id)` returns a list of `[{userId, displayName}]` for coaches who pinged within `STALE_TIMEOUT_SECONDS` (15s)
- The ping response includes `connectedCoaches` so clients know how many coaches are present
- The GET `/controller` endpoint does NOT return `connectedCoaches` (only POST `/ping` does)
- Note: Viewers do not call the ping endpoint, so they do not appear in connected coaches
- The in-memory tables (connected coaches, role state, recent releases) are swept for every game at most once a minute, on the way through a ping or a status read (`_sweep_locked`), so a game nobody returns to does not stay in memory until the next restart. The sweep removes only what already counts for nothing: a coach past the stale timeout, a game with no role held and no handoff pending, a release past its cooldown

**Client-Side Role Button Visibility:**

Role claim buttons (Play-by-Play / Next Line) are hidden when only one coach is polling a game. Once multiple coaches are detected, a **latch** keeps the buttons visible for the session (even if the second coach disconnects). The latch resets when exiting the game screen (`resetMultiCoachDetected()`). This logic lives in `updatePanelsForRole()` in `ui/panelSystem.js`.

**Timeouts:**
- `STALE_CLAIM_SECONDS` (30s): Role auto-releases if holder stops pinging
- `STALE_TIMEOUT_SECONDS` (15s): Coach removed from connected list if no ping
- `HANDOFF_EXPIRY_SECONDS` (10s): Pending handoff auto-accepts if holder doesn't respond

**API Response Enrichment:**
- `expiresInSeconds`: Server-calculated time remaining for pending handoff
- `handoffTimeoutSeconds`: Current timeout setting for client reference
- `connectedCoaches`: List of all coaches actively polling (from ping endpoint only)

### Invite Codes

Invites are 8-character codes (alphabet excludes 0/O/1/I/L; case-insensitive)
— 40 bits, because `GET /api/invites/{code}/info` is an unauthenticated,
unthrottled validity oracle and the previous 5-character keyspace (33.5M) was
brute-forceable. Length applies to *generation* only: lookup is a dict hit on
the `byCode` index, so 5-character codes minted earlier still redeem until
they expire. The join inputs accept 5–8 characters for that reason.
Coach invites are single-use with 7-day expiry; viewer invites are multi-use
with 30-day expiry (both revocable). The share URL minted by the API is
`https://www.breakside.pro/join/{code}`.

**How `/join/{code}` resolves** — the canonical join page is
`/landing/join.html?code={code}`; everything else funnels there:

| Origin | Mechanism |
|--------|-----------|
| www/staging (CloudFront→S3) | A CloudFront Function answers `/join/<code>` with a redirect at the edge (`scripts/cloudfront-short-links-function.js`). Fallback for an origin without it: no `/join/*` route exists, so the S3 404 fallback serves `index.html`, whose head script (`/boot.js`) redirects `/join/<code>` to the canonical page before the app boots |
| api.breakside.pro (FastAPI) | `routers/app_redirects.py` 302-redirects to the invite link on the app's site (`routers/invites.py invite_url`), where the row above takes over |

Do NOT serve join.html directly at `/join/{code}`: the page's relative asset
URLs (join.js, supabaseInit.js, CSS) would resolve under `/join/` and the
`{code}` route would answer them with HTML (this was broken until 2026-07;
`test_invite_redeem.py::TestJoinShortLink` pins the API host's redirect). Note
also that the static origins have no `/api/*` — `landing/join.js` maps
breakside hostnames to `https://api.breakside.pro` itself (mirrors
`getApiBaseUrl()`). The API host serves no page (§ URL Structure, "The API
host"), so a page never has the API at its own origin outside local
development.

The Invite Created modal also renders the invite link as a QR code under the
link field (`teams/teamSettings.js showInviteModal`, encoder in
[utils/qrCode.js](utils/qrCode.js) — see § Share Links for its contract), so
the phone that is joining can scan it off the coach's screen instead of
typing the code.

### Multi-User Polling Strategy

**Controller polling** (via `POST /ping`):

| User Type | Poll Interval | Payload |
|-----------|---------------|---------|
| Coach (holding role) | 2 seconds | Controller state + connected coaches list |
| Coach (no role) | 5 seconds | Controller state + connected coaches list |

**Game state refresh** (via `GET /games/{id}`):

| User Type | Poll Interval | Payload |
|-----------|---------------|---------|
| Line Coach / Viewer | 3 seconds | Full game state |

Coaches poll the ping endpoint to maintain role claims and detect other coaches. The game state refresh runs separately for non-Active-Coach users to sync score/event changes. Handoff requests are detected via controller polling. Future optimization: switch to WebSockets if latency becomes problematic.

### URL Structure

| Path | Purpose |
|------|---------|
| `/` | The PWA. Signed out, `main.js` leaves for `/landing/#from-app` (§ Offline Support, "Signed out, and the landing page out of reach"). (`/app/` was the entry point until 2026-09 and is no longer a route; see docs/dev-notes/password-change.md § Things that bit.) |
| `/landing/` | Landing page (intro, login, download instructions) |
| `/landing/confirm.html` | Where a link from a sign-in mail is finished, on the press of a button (§ Sign-in mail links). Reached from whichever page the link came back to, as `?next=<that page>#token_hash=…&type=…`; both are off the address once read |
| `/?open=mail&team={id}` | Deep link into the signed-in app: the team's Email Lists screen. Minted by the held-mail notice (`mail/relay.py review_url`), read by `utils/deepLink.js` at boot, stashed in sessionStorage across the sign-in round trip, opened by `main.js openPendingDeepLink()` once the team list is up. `open` is an allowlist of screens (only `mail` so far) and `team` must look like an id; anything else is ignored. |
| `/view/{game-hash}` | Game share link → the PWA in a read-only guest session (no auth); the head shim boots it as `/?share={hash}` |
| `/join/{code}` | Invite short link → redirects to `/landing/join.html?code={code}` |

**The API host** answers `/api/...` and `/health`, and serves no file: the
server never reads its own checkout to answer a request, so there is no
second copy of the app and no path that could be made to reach a file. The
few other paths it knows are in `routers/app_redirects.py`:

| Path on the API host | Answer |
|----------------------|--------|
| `/`, `/app`, `/app/...` | 301 to the root of the app's site, query string kept |
| `/landing`, `/landing/...` | 301 to the same path on the app's site, query string kept. A path that is not plain file-name segments is a 404 |
| `/join/{code}`, `/view/{hash}` | 302 to the invite or share link the app hands out (`invite_url`, `share_url`); anything but letters and digits is a 404 |
| `/service-worker.js`, `/app/service-worker.js` | A small script kept in the module, never cached, that retires the service worker of an install made on this host (below) |
| anything else | 404 |

The app's site is one setting, `BREAKSIDE_APP_ORIGIN` (`config.APP_ORIGIN`,
default `https://www.breakside.pro`): a scheme and a host, nothing after it,
and a value that is anything else refuses the start (one left blank is the
default). Invite links, share links and every redirect above are built on it,
and nothing in a request (host header, path, query) can send a redirect
anywhere else. That includes the framework's own redirect for a path with
one slash too many, which is built from the request's `Host` header: the app
is created with `redirect_slashes=False`, so `/join/ABC12/` or `/api/teams/`
is a 404. A local backend that should send people to a local frontend sets
the origin, for example `BREAKSIDE_APP_ORIGIN=http://localhost:3000`. The
301s carry `Cache-Control: max-age=3600`, so a browser forgets them within
the hour.

Until December 2026 the API host also served the app out of its checkout, at
the root and under `/app/`, so a browser may still hold a home-screen install
made there, with a service worker that answers from its cache. The app asks
for its worker's script again when one of its pages loads and every five
minutes while it is open. What it gets now is the same script at both
addresses (a browser does not accept a worker script through a redirect, so
`/app/service-worker.js` is answered and not moved). It has no `fetch`
handler and does not call `skipWaiting`:

- A page that is open keeps the worker and the cache it was loaded with. A
  coach in the middle of a game loses nothing, a reload without a connection
  still works, and the API the page talks to has not moved.
- When the last such page has closed, the new worker becomes the active one.
  It deletes the caches and removes the registration, and from then on every
  request reaches the server, which redirects it.
- A visit that the server redirects before any page of the old copy has
  loaded does not start this (seen in Chromium, which checks for a new worker
  only after a page under the worker's scope has loaded). The install then
  stays on the device and runs again only without a connection, from its
  cache; its first update check with a connection retires it as above.

Such an install has to sign in again on the app's site, and a game it had not
synced stays behind in the old address's storage. `test_app_redirects.py`
pins the routes and, where Node is installed, runs the worker script against
stand-ins for the browser's objects. The hand-over itself was checked in
headless Chromium against the real server: an install at the root and one
under `/app/`, each with a page open across the change, and one with nothing
open.

### Game info and status (`store/gameInfo.js`)

**Game info** is five optional facts on a `Game`, all `null` until a coach
fills them in under "Game details" on the Start Game / Game Settings screen
(`game/gameLogic.js`): `gameTo` (target score), `softCapMinutes`,
`hardCapMinutes`, `scheduledStart` (ISO; entered as a time of day and placed
on the game's own date) and `fieldName`. A blank field is shown nowhere. Cap
minutes count from `scheduledStart` when it is set, otherwise from
`gameStartTimestamp`; only with a scheduled start do the caps get clock
times, shown in small type beside the minutes (settings screen and the
Review score block alike). A game may have a hard cap and no soft cap. When
`hardCapMinutes` is set it is what the coach's game-timer cap countdown
counts to (`game/gameTimer.js`), ahead of `roundEndTime` and the 50-minute
`gameDurationMinutes` default.

The filled-in facts render under the score on the Review screen
(`renderSummaryGameInfo`), for coaches and share guests both. They reach a
share guest only through the public allowlist in
`breakside_server/routers/shares.py`, which type-checks each one.

**Game status** is derived, never stored: `gameStatus(game, now)` returns
`{key, label, tone}`. The share viewer's badge shows it in place of "Live"
(`teams/shareGuest.js renderStatusBadge`); `tone: 'stopped'` gets the amber
badge. In priority order:

| Status | When |
|--------|------|
| Final | `gameEndTimestamp` is set |
| Timeout / Injury / Paused | the point in progress has `clockStopped` (`timeout` / `injury` / `manual`); clears when the clock restarts |
| Timeout | between points, a timeout is the last thing logged |
| Halftime | between points, the last finished point carries a halftime event |
| Universe | both teams are one short of the target, or tied after the hard-capped point |
| Hard cap / Soft cap | the clock has passed that cap |
| 2nd half | a halftime was recorded earlier |
| Live | otherwise, including the whole first half: many coaches never tap Halftime, so "1st half" is never claimed |

The soft cap rule is fixed: finish the point in progress, then play to the
higher score plus one, never past `gameTo`. `scoreAtCap` finds that score
from point timestamps and winners, and claims no capped target when the
winners do not add up to the game's score (two-point plays).

The public payload carries `clockStopped` on every point, `null` included,
so the viewer can tell "clock running" from "this backend does not publish
it". Against an older backend the key is absent and the log decides: stopped
while a timeout or injury event is the last one in the point. The badge is
re-derived on every poll, changed or not, because the caps move with the
clock. A game with no activity for `LIVE_RECENCY_MS` still reads "In
progress" whatever its status.

The viewer's connection state is a dot, not a word (`setConnection`): green
while polls succeed, red when they fail. A tap opens a one-line explanation
under it, and the offline line opens by itself when the connection drops and
closes by itself when it returns.

### Share Links (public game and event viewing)

A coach mints a share link from the **Share** dialog (`game/shareGame.js`):
for a game, from the in-game hamburger menu or the Share button on the game
summary; for a whole event, from the Share button on the event's header in
the team list (§ Event share links below). The API returns
`https://www.breakside.pro/view/{hash}` (12-char hex hash; links expire —
1 day to 6 months, revocable from the same dialog). The destination is the
**PWA itself in a read-only guest session** (`teams/shareGuest.js`): no
account, no Supabase init, no team load — the Review screen
(`teams/gameSummary.js`) with its stats table, game log and field replay,
every account-only control hidden by `body.share-guest`, and editing never
offered (no `canEdit` is passed, so the ✎ does not exist). Until 2026-09
this was a separate viewer app under `breakside_server/static/viewer/`
with its own copy of the event phrasing and its own palette (branches
`viewer-shell`, `share-route` retired it).

**How `/view/{hash}` resolves** (same funnel pattern as `/join/{code}`, and
like it, a *same-origin* bounce):

| Origin | Mechanism |
|--------|-----------|
| www/staging (CloudFront→S3) | A CloudFront Function on the viewer-request event (`scripts/cloudfront-short-links-function.js`, deploy notes in breakside-ops) 302s to **`/?share={hash}`** at the edge, keeping any other query. Fallback for an origin without it: the S3 404 fallback serves the PWA `index.html`, whose head script (`/boot.js`, the "shim" below) performs the same redirect — but only after the browser's preload scanner has already requested every relative asset under `/view/`, which is why the edge function exists. `main.js initializeApp()` checks `matchShareRoute()` BEFORE auth and hands off to `startShareGuest()` |
| api.breakside.pro (FastAPI) | `routers/app_redirects.py` 302-redirects to the canonical www URL (`routers/shares.py share_url`) — the API host serves no copy of the app |
| localhost (dev) | `scripts/dev-server.sh` serves `index.html` for `/join/*` and `/view/*` (production's S3 `ErrorDocument` equivalent), so the same shim runs; pair a dev backend with `?api=` |

Why the shim bounces to `/` instead of booting in place: every asset
reference in `index.html` is **relative**, so at `/view/{hash}` they would
resolve under `/view/` and 404 — the "unstyled page of bare elements" seen
on 2026-09-02. `tests/unit/shortLinkShim.test.mjs` pins the redirect;
`test_shares.py::TestViewShortLink` pins the API host's.

**The guest session** (`teams/shareGuest.js`): all data flows through the
public endpoints only — `GET /api/share/{hash}` (full game + change stamp)
and `GET /api/share/{hash}/poll` (stamp only; the full game is refetched
when the stamp moves; stamp = `current.json` mtime_ns). The raw JSON is
hydrated into model events by `store/models.js hydrateGame()` (players as
`{name, id}` refs resolved against the roster snapshot; no roster objects)
and shown with `showGameSummaryForShare()`; a moved stamp goes through
`refreshGameSummaryForShare()`, which redraws score / stats / log lines in
place and lets the mounted replay pick up the new tail rather than
re-mounting it. Polling pauses while the tab is hidden. A share dying
mid-view (410) keeps the last state with an "expired" banner; a dead link
on first load gets `#shareErrorScreen`. The LIVE badge requires a missing
`gameEndTimestamp` AND recent activity (~30 min) — an abandoned game is not
"live". Theme: a guest follows the device (`auto`) instead of the app's
dark default, unless a preference is stored on that origin (a coach
opening a link on their own phone) — the pre-paint boot (`boot.js`) and
`startShareGuest()` make the same call.

**What the public payload carries** (`breakside_server/public_view.py`
`PUBLIC_*_FIELDS`, pinned by `test_shares.py::TestPublicGameProjection`):
names/ids of the
players who appeared, the flags and `quality` of every event, and — since
the viewer's field replay (2026-09-05, § Replay viewer) — each event's
`from`/`to` field positions, `at` timestamp and pull `hang`, possession
`startedAt`, and the point's `startingPosition` / `startTimestamp` /
`endTimestamp`. Still stripped: `description`, `calledBy`/`calledByName`,
`pullerGender`, roster gender/number/position, and every coaching field.

**And in which form.** A stored game is whatever a client sent, so the same
module also fixes the form of each field it lets through: a score is a whole
number (0 otherwise), a name or an ID is text of limited length, a time is a
number or a short text, a field position is its numbers and nothing else, a
flag is a boolean. A value in another form is shown as `null`, and a point,
possession, play or roster entry that is not an object is left out, so a
game in a form nobody foresaw gives a page with holes in it, not an error
and not a value the viewer has no place for. A stored file that is not a
game at all opens as "not found". The cards of an event's games and of the
public list take the same forms. The module is pure, so it can be run over
stored games to see what a change to it would alter before the change ships;
`test_public_view.py` pins that a game in a regular form comes out as it
always did.

**Event share links (2026-10).** One link for a whole event: its games and
its stats. Same URL shape and the same funnel as a game link — the share
record carries `kind: "event"` and an `eventId` instead of a `gameId`
(`storage/share_storage.py share_kind`; links written before the field
existed read as game shares; the index gains a `byEvent` bucket), so nothing
in the routing table above changes. `POST /api/events/{id}/share` mints one
(coach of the event's team; default expiry 31 days, since an event is
reviewed in the weeks after it); `GET /api/events/{id}/shares` lists them;
revoke is the shared `DELETE /api/shares/{id}`. They go with the event,
whether it is deleted by itself or with its team ("How long a link lasts",
below).

What the public endpoints answer, for an event hash:

| Endpoint | Payload |
|----------|---------|
| `GET /api/share/{hash}` | `event` (allowlist `PUBLIC_TOURNAMENT_FIELDS` in `public_view.py`: name, phases, status — never the roster, defaults or ids), `games` (one card per listed game that is stored and belongs to the event's team: id, phase, both team names, score, start/end timestamps, that game's change stamp as `version`, `updatedAt`; chronological), `version`, `viewerStatsLevel`, `shareInfo`. A card takes each field only in the shape a card has (a stored game is whatever a client sent: a score that is not a whole number reads 0, a name that is not text reads "Unknown"), and a game no card can be made of is left out, so one odd game does not take the link down for the rest |
| `GET /api/share/{hash}/poll` | `version` only: a hash over the event file's mtime and the (id, stamp) of every game the link shows (`_event_games`, the same list the full view is made from), so it moves when the event is renamed, one of its games changes, or a game joins or leaves the event, and does not move for a game on the list that is not shown. One `stat` per listed game; a game is opened only if it changed since it was last looked at, to learn whose it is (the card is remembered with its stamp) |
| `GET /api/share/{hash}/games/{game_id}` (+ `/poll`) | exactly what a game share serves — `public_game_view`, same allowlist — but only for a game the event lists **now** and that belongs to the event's team (`_shared_event_game_or_raise`): a game added later is reachable without a new link; a game removed from the event, one that is not stored and one of another team are the same 404 through it; and a single-game hash answers 404 here. A card carries the game's id because it is the fetch key; the id is `{date}_{team}_vs_{opponent}_{hash}`, nothing the card doesn't already say |

The guest (`teams/shareGuest.js`) sees `event` in the payload and lands on
`#shareEventScreen` (`teams/shareEventScreen.js`): the record, the games by
phase with a Final / Live / In progress chip each (`utils/eventShare.js
cardStatus`, the game badge's 30-minute rule), and the event's stats —
built in the browser from the games fetched through the link, so the
columns, Stats menu, Fun panel, team line, Connections and Export are the
coach's Event Roster + Stats screen read-only. The public projection strips
a game's `id` and `phase`; the guest attaches both from the card so the
scope menu (all games / phase / game) and the export's per-game sheets
work. The per-game stamps on the cards are what make polling cheap: when
the event stamp moves, `diffEventGames` refetches only the games whose
stamp changed and drops the ones no longer listed.

The server keeps the same economy on its side. Which games a link shows is
decided on every read (listed, stored, and of the event's team), but a
game's card is remembered with the stamp of the game it was built from
(`_card_cache` in `routers/shares.py`, bounded, in memory), so the full
view opens a game again only after a sync moved its stamp, and the polls
open no game at all. A guest's page polls every few seconds, so a poll
has to cost a `stat` per game and not a parse.

Tapping a game shows it on the Review screen exactly as a game share
would, with a back button to the event (`#shareEventBackBtn`; the usual
summary back button stays hidden for guests, it navigates to team
screens). The URL carries the game as `?game=<id>` through
`history.pushState`, so the browser's own Back / Forward move between the
event and its games and the address bar is always a link to what is on
screen — a cold load of `/?share=<hash>&game=<id>` (or `/view/<hash>?game=…`;
the CloudFront function and the head shim keep the query) opens that game
with the event one tap back. While a game is on screen its own stamp is
polled; returning to the event refetches the event payload to catch up on
the other games. The one guest footer (the public-page disclosure and the
theme toggle) moves under whichever screen is showing. Fun stats: the
event payload carries the team's `viewerStatsLevel` like a game's does,
and the lock applies to the event screen, every game opened from it, and
the Export dialog. `test_shares.py::TestEventShares` pins the server
contract; `tests/unit/eventShare.test.mjs` the pure helpers.

**How long a link lasts.** Until its date passes or a coach turns it off
(410 from then on), or until the game or the event it opens is deleted. From
then on it is a 404, whatever state it was in: nothing is kept about it.

- *A game's own links go with the game.* Deleting a game deletes its share
  records and what the look-up file has about them, the links that had run
  out or been turned off included (`share_storage.delete_game_shares`, called
  by `game_storage.delete_game`). They are deleted rather than marked
  revoked: a record names the game, by an ID made of its date and the two
  teams' names. What a revoked link's record is kept for ends with the game:
  the list of the game's links (`GET /api/games/{id}/shares`), and the 410
  that has a guest ask for a fresh link. Whoever opens a deleted game's link
  reads that the link isn't valid; a page that was open on the game keeps the
  last score, under the "expired" banner.
- *A game that is new to the server has no link.* A device that still holds a
  deleted game stores it anew with its next sync, under the same ID, and a
  coach who wants it shared makes a new link. The save sees to that as well:
  before the first write under an ID it deletes the links still filed there
  (`share_storage.delete_leftover_shares`), as there are when the server was
  stopped after a delete took the game's files and before it took its links.
- *A link to the game's event stays.* It is the event's, and shows whichever
  games the event lists and the server holds. A deleted game is off the list,
  so it is off the page and a 404 through the link; the event's stamp moves,
  so a page that is open drops it at the next poll; the other games open as
  before, and an event whose games are all deleted is a page with no games.
  A game that is stored again and names the event is on the list again, and
  so on the page.
- *An event's links go with the event.* Deleting an event deletes the links to
  it in the same way (`share_storage.delete_event_shares`, called by
  `event_storage.delete_event`). The event's games stay, and so do the links
  to them. Here the links go first and the event after them, so that a delete
  which fails in between leaves an event, which can be deleted again. The
  other way round it would leave links to an event that is gone, and only
  erasing the team would take those: deleting the event again is a 404, and
  unlike a game, an event is never stored again under its old ID.
- *A team's links go with the team*, all of them at once and before its games
  and events. Which ones those are: § Erasure.

Which links are a game's or an event's is read from the records themselves,
since the look-up file is worked out from them; a record that cannot be read
goes by where the look-up file has it (`share_storage.stored_shares`). A list
of links leaves such a record out, and the log names it; a look-up file that
cannot be used is made anew (§ Server-Side Index). The link itself opens
nothing while its record is damaged: `503` if the file cannot be opened, so
that a page which is open keeps what it shows and asks again, and `404` if the
file is broken. The records go before
their entries, so a delete that stops between the two leaves entries that lead
nowhere and not a link that opens something; the end of the next team erase
takes those out. Whatever in the server changes or deletes a stored record
holds one lock from reading it to writing it (`share_storage.records_lock`),
so a record that is being changed (a link turned off, a deleted account's ID
taken out) while its game or its event is deleted is not written back. A new
link's record and entries are written under the same lock, so a delete finds
both or neither.
`admin_group_games.py` is a process of its own and does not hold that lock.
`test_share_links_after_delete.py` pins all of this.

**Public listing exists but is disabled (2026-09-07).** The share flow once
had a second, separate opt-in: `POST /api/games/{id}/share?listed=true` (a
"List publicly" checkbox in the dialog) surfaced the game in
`GET /api/public/games`, which a "Happening on Breakside" section on the
landing page (`landing/publicGames.js`) rendered as cards. It is switched
off, not removed, and the reason is worth keeping next to the code: the
cards show the team name, the opponent name and the score, and anyone with a
free account can coach a team with any name they like, so the feature let
an arbitrary stranger put arbitrary text on the site's home page. That is a
defacement vector, and there was no moderation step in front of it. Share
links themselves (a URL you hand to parents) are unaffected.

How it is off, layer by layer:

| Layer | State |
|-------|-------|
| Backend | `config.public_listing_enabled()` reads `BREAKSIDE_PUBLIC_LISTING` (default `false`; production leaves it unset). While off, `?listed=true` is coerced to `false` (not rejected — a cached PWA build still gets a working link), `GET /api/games/{id}/shares` reports `listed` as `false` for every row, and `GET /api/public/games` is 404. `test_shares.py::TestPublicListingDisabled` pins this; the listing tests run with the flag on |
| PWA | `PUBLIC_LISTING_ENABLED = false` in `game/shareGame.js` hides the checkbox and the "Public" badge and drops `listed=` from the create call. Cosmetic only; the backend gate is the one that matters |
| Landing | The section markup and the `<script src="publicGames.js">` tag are removed from `landing/index.html` (the file and its CSS remain). The script fails safe to hidden on a 404 anyway |
| Erasure preview | The "shared publicly" warning now counts games that a currently-valid share link opens, a link to the game or to an event that lists it, rather than `listed` shares |

Shares minted while listing was on keep `listed: true` on disk; nothing
reads it while the flag is off.

**QR codes.** Every row in the Share Game dialog has a QR button that shows
the link as a code under the row (rendered lazily, once per row), and a link
that was just created opens with its code showing — the coach made it to hand
to someone standing right there. The code is the share URL and nothing else,
so a phone camera opens the viewer directly; it also sidesteps the clipboard,
which iOS Safari has been known to refuse after the `await` in the create
call. The encoder is [utils/qrCode.js](utils/qrCode.js): a pure,
dependency-free byte-mode encoder for versions 1–10 at all four
error-correction levels (a share URL is ~43 bytes, a version-4 symbol), with
`qrSvg()` producing an inline SVG that carries its own white field and
four-module quiet zone. That field is literal black-on-white in both themes
on purpose — a scanner wants a dark code on a light ground, and the quiet
zone is part of the symbol — which is why the SVG holds raw colours rather
than tokens (the token lint covers stylesheets, not SVG text). Versions above
10 are deliberately unsupported; `encodeQr` throws rather than emit a symbol
it has not been tested against, and the unit test round-trips every level,
version and mask through an independent decoder (`jsqr`, a devDependency of
`tests/`).

**If it comes back, it should come back admin-only.** The backlog entry in
TODO.md sketches it: listing as an action only a Breakside admin
(`is_admin`) can take, for games the admin has looked at — a verified team,
a real event — with the coach's opt-in as a precondition rather than the
whole gate. Do not re-enable the coach-side checkbox as-is: the flag is one
env var away, and the abuse case is unchanged.

### Client-Side Auth Module

```
auth/
├── config.js         # Supabase URL and public (publishable) API key; the sign-in check's site key
├── auth.js           # Supabase client, session management
├── deviceData.js     # Whose data the device holds, and what goes when it changes hands (§ Whose data a device holds)
├── signOutBackup.js  # The copy kept for a day when a sign-out removes unsent work
├── captcha.js        # The sign-in check (§ Sign-in check)
└── loginScreen.js    # Login/signup UI component

teams/
└── teamSettings.js   # Team settings, member list, invite management UI
```

Exported via `window.breakside.auth`:
- `initializeAuth()` - Initialize Supabase client
- `isAuthenticated()` - Check if user is logged in
- `getCurrentUser()` - Get current user object
- `getAuthHeaders()` - Get `Authorization: Bearer {token}` header
- `signIn(email, password)` - Sign in
- `signOut()` - Sign out and clear the device (§ Whose data a device holds); `main.js` then leaves for the landing page

---

## Deployment

### Infrastructure

The production deployment is: CloudFront distributions in front of two S3
buckets (production and staging PWA), one EC2 instance running nginx and
uvicorn for the API, Let's Encrypt on the box, ACM on CloudFront, DNS at a
registrar (not Route53), Supabase for authentication, and a nightly S3 backup
driven by the instance role.

Distribution IDs, bucket names, instance and network identifiers, DNS records,
tracked copies of the box's config files, and the mail setup behind
`help@breakside.pro` live in the private ops repository (`breakside-ops`:
`INVENTORY.md`, `etc/`, `runbooks/`). They are deliberately not in this file.

To self-host, everything needed is here: `breakside_server/` (the API),
`scripts/deploy-backend.sh` (assumes a root-owned clone at `/opt/breakside`
and a systemd unit named `breakside`), `scripts/install-server-packages.sh`
(installs the Python packages of `breakside_server/requirements.lock` into
that clone's venv, every file checked; § Python packages),
`scripts/deploy-staging.sh`
(parameterised by `STAGING_BUCKET`, `STAGING_CF_DIST`, `AWS_PROFILE`),
`scripts/backup-data.sh` (run by root's cron; it reads the data directory as
the account that owns it, so that account needs the instance role too, and it
skips symbolic links), `scripts/cloudfront-csp-function.js`, the
environment variables listed in `breakside_server/config.py`, and the sign-in
mails for the Supabase project in `docs/sign-in-mail-templates.md`, without
which a password-reset link does not work (§ Sign-in mail links). Put your own
contact and address in `.well-known/security.txt` and `SECURITY.md`: both name
this project's.

### CI/CD

**Production** — GitHub Actions workflow (`.github/workflows/main.yml`):
1. Triggers on push to `main` branch
2. Stamps the deploy-time build number into the checkout (`increment-version.py stamp` — see *Version stamping* below); nothing is committed or pushed back
3. Syncs PWA files to S3 (`breakside.pro`) using the shared exclude list `scripts/deploy-excludes.txt`
4. Sends the files of `scripts/deploy-revalidate.txt` a second time, with `Cache-Control: no-cache` (*Browser caching* below)
5. Uploads the stamped `version.json` and `service-worker.js` with no-cache headers
6. Invalidates the CloudFront cache

**Actions by commit** — Both workflows (`main.yml` and `tag-release.yml`) name each action by the full commit id of a release, with the release in a comment on the same line (`# v7.0.1`), so a run uses the same code until that line changes. `.github/dependabot.yml` has Dependabot propose newer releases once a week, as a pull request that moves the commit and the comment together. `.github/` is not on the deploy workflow's skip list, so merging one deploys the site again.

**AWS sign-in** — The deploy job stores no AWS key. It asks GitHub for an OIDC token (`permissions: id-token: write`), and `configure-aws-credentials` exchanges that for credentials that last for the run, an hour at most. The role's ARN is the repository secret `AWS_DEPLOY_ROLE_ARN`. To set the role up for a copy of this repository:

- *Who may use it.* The role trusts the provider `token.actions.githubusercontent.com` with the audience `sts.amazonaws.com` and one subject, this repository's `main`. Both triggers of the workflow, a push to `main` and a manual run from it, carry that subject; a manual run from another branch does not, and stops at the sign-in. For a repository created after 2026-07-15 the subject holds the owner's and the repository's numbers as well as their names (`repo:<owner>@<owner id>/<repo>@<repo id>:ref:refs/heads/main`), and a role that names the short form refuses every run. `gh api repos/<owner>/<repo>/actions/oidc/customization/sub` prints the part before `:ref:`. If the job is ever given an `environment:`, the subject ends in `:environment:<name>` instead.
- *What it may do.* `s3:ListBucket` on the site's bucket, `s3:PutObject` and `s3:DeleteObject` on what is in it, and `cloudfront:CreateInvalidation` on the distribution. A new AWS command in the workflow needs its permission added to the role first.

**Version stamping** — Build numbers are **never committed**. The committed `version.json` carries the placeholder `build: "dev"` (and `service-worker.js` the cacheName `'build-dev'`); the committed semver `version` string is bumped manually via `python3 increment-version.py major|minor|patch`. At deploy time, both the production workflow and `deploy-staging.sh` run `increment-version.py stamp`, which:
- computes the build number as `git rev-list --count HEAD` (deterministic, monotonic on `main`, no committed state);
- writes it (plus `deployStamp`, and `deployLabel` on staging) into the *deployed* `version.json`;
- rewrites the service-worker `cacheName` to `build-<n>` (staging: `build-<n>-stg-<stamp>`).

The client (`main.js` `checkForAppUpdate`) compares builds and deploy stamps by **inequality**, not ordering, so any newly stamped deploy triggers the update prompt, and the new SW cacheName purges old CacheStorage on activate. Because nothing is committed at deploy time there are no CI bot commits, no pre-commit hook bump, and no cherry-pick caveat — a cherry-picked commit on `main` gets its build number stamped at deploy like any other push.

**S3 exclude list** — `scripts/deploy-excludes.txt` is the single source of truth for what the PWA syncs exclude, shared by production CI and the staging script (backend, data, scripts, tests, docs, dot-directories, gitignored local secrets). Note `aws s3 sync --delete` never deletes bucket objects matching an exclude, so files published before a pattern was added must be removed once with `aws s3 rm`.

**Browser caching** — The bucket sends no `Cache-Control` unless a deploy sets one, and a browser told nothing keeps a file by its own rule of thumb (commonly a tenth of the time since the file was last uploaded: hours when deploys are days apart, days when they are weeks apart). After a deploy such a browser can show an old page, or a new page with an old script. Three things stand against that:

- `version.json` and `service-worker.js` are uploaded with `no-cache, no-store, must-revalidate`.
- Where the app's service worker is in control, it fetches every file of the site with `cache: 'reload'`, past the browser's cache (`reloadRequest()` in `service-worker.js`). That covers the app once it has been opened, and the other pages of the site in the same browser.
- Every page, script and stylesheet is sent with `Cache-Control: no-cache`: the browser may keep its copy and must ask before it uses it, so an unchanged file costs one short answer. This is for a browser in which no worker is in control: a first visit, an invite link or a link from a sign-in mail opened in a browser that has never had the app, a private window, another app's built-in browser. Pages, scripts and stylesheets are what must fit together, so all of them are listed and not the pages alone: a page that is asked about while its scripts are not would come up new with old scripts after a deploy. Under a worker the header changes nothing, since `cache: 'reload'` fetches each file whole whatever the header says. The list is `scripts/deploy-revalidate.txt`, shared by both deploys. Each sends the listed files a second time after the sync (`aws s3 cp --recursive`, with the exclude list applied after the list, so nothing is sent that the sync does not publish), because one `sync` puts the same headers on everything it uploads, and skips a file it takes to be unchanged, which would then stay without. The second upload has to follow the sync, which replaces a file together with its headers. If it fails, the deploy carries on with a warning: the files are up, without the header.

`tests/unit/deployRevalidate.test.mjs` fails when a published page, script or stylesheet is not covered by the list, when a page loads something from this site that is not, and when the two deploys differ in how they send it. Pictures, fonts and video are left to the browser's rule of thumb: an old copy of one of those breaks nothing. Both deploys look for the two shared lists before they upload anything and stop if one is missing. A change to either list alone deploys nothing (`scripts/` is among the paths a push may touch without a deploy), so it takes effect with the next deploy.

**security.txt** — `.well-known/security.txt` (RFC 9116) says where to report a security problem and links to `SECURITY.md`. It is a plain file that both deploys publish like any other: no line of the exclude list matches it, and a push that changes it deploys. It has an `Expires` date, after which nobody should go by it, so it must be renewed about once a year, and an old copy must not outlive the renewal. That is why it is on the `deploy-revalidate.txt` list although no page loads it, and why the service worker leaves `/.well-known/` alone. The AWS CLI sends it as `text/plain` without a charset, so it is kept to ASCII. Neither CloudFront function changes it: the short-link one answers only `/view/<hash>` and `/join/<code>`, and the content security policy one adds its header and nothing else. `tests/unit/securityTxt.test.mjs` holds all of this, and fails from 30 days before the `Expires` date as the reminder to renew it.

**Staging** — Manual deploy via `./scripts/deploy-staging.sh "<short version description>"`:

Always pass a short version description (e.g. `"test audio narration v2"`) so testers can visually verify which build they're running. The deploy:

1. Stamps build number + `deployStamp` + `deployLabel` into temp copies of `version.json`/`service-worker.js` (working tree untouched)
2. Syncs the working directory to `staging.breakside.pro` (same shared exclude list as prod)
3. Sends the files of `scripts/deploy-revalidate.txt` a second time, with `Cache-Control: no-cache`
4. Uploads the stamped `version.json` and service worker with no-cache headers
5. Invalidates the CloudFront cache

Staging has a purple header (vs production orange) via the `staging` class that `/boot.js` sets on `<html>` (css: `html.staging`). The deploy stamp lets the PWA detect redeploys without a commit — tap Online/About to check for updates. The label appears in the version toast as `[label]`, making it the easiest way to confirm "am I actually on the build I just deployed?"

**Claude Desktop PATH issue** — Claude Code Desktop strips the shell PATH to a minimal `/usr/bin:/bin:/usr/sbin:/sbin`, so tools like `aws` at `/usr/local/bin` aren't found. This is a [known bug](https://github.com/anthropics/claude-code/issues/3991) — the `env.PATH` key in `settings.json` and shell dotfiles (`.zshenv`, `.zprofile`, `.zshrc`) are all ignored for Bash tool commands. The deploy script works around this by sourcing `~/.zshenv` at the top, which sets the full PATH including `/usr/local/bin` and `/opt/homebrew/bin`. Any new scripts that need tools outside the minimal PATH should do the same: `[[ -f "$HOME/.zshenv" ]] && source "$HOME/.zshenv"`.

---

## Quick Reference Commands

### Test account (browser preview)

Claude Code uses a dedicated Supabase account when verifying changes in
the in-IDE browser preview. Email + password live in `test-credentials.local`
(gitignored, never committed). To drive preview against the real backend:

```js
localStorage.setItem('breakside_api_url', 'https://api.breakside.pro');
location.reload();
// then sign in with the credentials from test-credentials.local
```

To create or rotate the account: sign up at `test@luebke.us`, confirm
the verification email, and update `test-credentials.local`.

### Interactive "user logs in, then Claude proceeds" testing

Some verification needs a *specific* logged-in account (the user's own
teams/games), not the generic test account — e.g. "create a game for team X
and exercise the new flow." Supabase login (especially Google OAuth) can't be
driven headlessly, so use this handoff:

1. **Claude** starts the preview server for the worktree and points it at the
   real backend so the user's teams load:
   ```js
   localStorage.setItem('breakside_api_url', 'https://api.breakside.pro');
   location.href = '/index.html';   // redirects to /landing/ for login
   ```
2. **Claude** tells the user the preview is ready and asks them to sign in in
   the preview browser window, then say "proceed" (or similar).
3. **User** logs in interactively and gives the go-ahead. *Claude must wait —
   do not poll or auto-continue; the user controls when login is done.*
4. **Claude** resumes: confirm the authenticated state
   (`window.breakside.auth.isAuthenticated()` is `true` and the Select Team
   screen is showing), then drive the app with `preview_*` tools (select the
   named team, start a game, etc.).

Notes:
- The preview browser is the same window the user sees in the IDE, so a login
  they perform there is visible to Claude's subsequent `preview_eval`/snapshot
  calls — the session persists.
- Don't reload or renavigate after the user logs in unless necessary; a reload
  re-runs the auth check (it won't log them out, but avoid surprising them).
- This is for *interactive* verification only. Never ask the user for their
  password or try to type their credentials — they sign in themselves.

### Driving the preview against a local backend (no prod CORS change)

The preview server is served from `http://localhost:<port>`, but the **prod
API's CORS allowlist only contains the real origins** (`www`/`staging.breakside.pro`)
— a localhost preview origin is blocked, so its data calls (list teams, load
games, sync) silently fail and **no teams appear** even though Supabase login
succeeded. Do **not** "fix" this by adding the localhost origin to prod
`BREAKSIDE_ALLOWED_ORIGINS` (that's the temp hack TODO.md tracks for removal).
Instead, point the preview at an **isolated local backend**, which runs
auth-disabled and returns `Access-Control-Allow-Origin: *`:

1. **Start an isolated backend** for the worktree (see § Local development
   backends). `--fresh` starts empty; omit it to seed from the main worktree's
   `data/`:
   ```bash
   ./scripts/dev-backend.sh --port 8007 --label <feature> --fresh
   ```
2. **Point the preview frontend at it** — load the app once with the `?api=`
   override (saved to that origin's localStorage; `?api=reset` clears it):
   ```js
   location.href = '/index.html?api=http://localhost:8007';
   ```
   Supabase login still works (auth is independent of the data API), so an
   already-signed-in preview session stays signed in; only data calls re-route.
3. **Create test data and drive the flow.** Because the isolated backend has
   its own data store, the user's *real* cloud teams won't be listed (its
   membership store doesn't link the logged-in user) — so create a throwaway
   team + game in the UI and exercise the feature against that. This is the
   right tool when **Claude needs to drive the app end-to-end itself**
   (create team → start game → …), as opposed to the interactive handoff above
   where the user explores their own real data on **staging** (a real,
   CORS-allowed origin).

Cleanup when done: stop the preview server(s) and `kill` the `dev-backend.sh`
uvicorn process (or just close the terminal running it); the `.dev-data/<label>/`
copy is gitignored and disposable.

### EC2 / API

```bash
# SSH. `breakside` is a local ~/.ssh/config alias that tunnels over AWS SSM
# (ProxyCommand + AWS-StartSSHSession). The box's security group has NO port
# 22, so SSM is the only way in — there is no direct fallback; if the tunnel
# misbehaves use `aws ssm start-session --target <instance-id>` directly.
# Aliases, keys and instance ids: breakside-ops, runbooks/ec2-access.md.
ssh breakside

# Service management
sudo systemctl status breakside
sudo systemctl restart breakside
sudo journalctl -u breakside -f

# Deploy API updates (pull, byte-compile, restart, health-check; see CLAUDE.md)
ssh breakside 'sudo bash -s' < scripts/deploy-backend.sh

# Rebuild index
curl -X POST https://api.breakside.pro/api/index/rebuild
```

### S3 / CloudFront

```bash
# Deploy PWA
aws s3 sync . s3://breakside.pro/ \
  --exclude ".git/*" \
  --exclude "breakside_server/*" \
  --exclude "data/*" \
  --exclude "scripts/*" \
  --exclude "*.py" \
  --exclude "*.md" \
  --exclude ".DS_Store"

# Invalidate cache
aws cloudfront create-invalidation --distribution-id <distribution-id> --paths "/*"
```

---

## Power Management

Phones have to survive a full tournament day, so the app treats "what is
running right now" as an explicit, single-owner decision rather than a
property that emerges from a dozen independent `setInterval` calls.

**Three modules, one rule.**

| Module | Role |
|---|---|
| `utils/powerPolicy.js` | Pure rules. No DOM, no timers, no imports. Answers "which loops should run" and "should the wake lock be held". Unit-tested in `tests/unit/powerPolicy.test.mjs`. |
| `utils/powerManager.js` | The **only** `visibilitychange` listener that decides what may run. Feeds context into the policy and broadcasts the plan. |
| `utils/wakeLockManager.js` | Owns the screen wake lock sentinel. |
| `utils/powerLog.js` | Counts what actually happened, for field measurement. |

**The plan is broadcast, not imported.** `powerManager` dispatches a
`breakside:power-plan` CustomEvent carrying the whole plan; each loop's owning
module listens for its own flag:

```js
document.addEventListener('breakside:power-plan', (e) => {
    if (e.detail.plan.autoSync) startAutoSync(); else stopAutoSync();
});
```

An event rather than a registry because listeners live at every layer —
`store/sync.js` (data) through `ui/` — and a data-layer module cannot import
upward into `utils/` (see § Module Loading). The event carries the entire plan,
not just the delta, so a listener that missed an edge still converges.

Two other modules do listen to `visibilitychange` directly, and both are
deliberate rather than leaks: `game/controllerState.js` runs its sleep/wake
role-recovery there (it relies on `powerManager` being registered first, via
`main.js` import order, so polling is back up before recovery runs), and
`utils/theme.js` re-resolves an `auto` theme that the OS may have flipped while
we were backgrounded. Neither starts or stops a loop — that decision stays with
the plan. Anything that *does* control a loop belongs in `loopPlan()`.

**Adding a new recurring loop:** add its id to `LOOPS` in `powerPolicy.js`, give
it a rule in `loopPlan()`, and have its owner listen for the flag. Do not add a
bare `setInterval` at module scope — three of those existed before this system
and each ran for the entire lifetime of the tab, including on screens where the
thing they updated didn't exist.

### The shared base tick

The plan says *whether* a loop may run; `breakside:power-tick` says *when*. The
four out-of-game polls (`TICK_DRIVEN_LOOPS` in `powerPolicy.js`; the roster poll
goes on while the roster is open over a game) don't own
intervals at all — `powerManager` runs one interval and dispatches a tick
carrying the ids that are due:

```js
document.addEventListener('breakside:power-tick', (e) => {
    if (!running || !e.detail.due.includes('autoSync')) return;
    autoSyncOnce();
});
```

This is a battery change, not a correctness one, and the reason is the radio
rather than the CPU. After any request a phone's radio sits in a high-power
state for several seconds before dropping to idle, so the bill tracks *how many
separate times you woke it*, not how many bytes you sent — three requests in one
moment share a tail, three spread over ten seconds pay three. Left to
themselves the four loops installed their intervals whenever their modules
happened to start (sign-in, opening the roster screen, leaving a game), so their
phases scattered.

Two rules in `tickSchedule()` are deliberate and easy to get backwards:

- **The base is the shortest period, not the GCD.** A GCD would be exact, but a
  coach who sets the Cloud refresh interval to 7s would get gcd(7000, 30000) =
  1000 — a 1-second tick, ten times today's timer wakeups, to serve loops that
  wanted 7 and 30 seconds. It self-corrects at the far end too: at a 120s
  refresh the base falls back to the 30s active-game poll, so that notification
  isn't dragged out to two minutes.
- **Multiples round up.** A period that isn't a clean multiple of the base runs
  slightly slower than asked, never faster; the other way would quietly poll the
  API harder than the user's own setting allows.

Due-ness is "at least N ticks since this loop last ran", not `tickIndex % N`.
Both keep same-period loops together, but the modulo form silently *skips* a
loop whenever its multiple lands on a tick the browser threw away — and a
backgrounded phone throttles plenty.

Ticks count from the device's own start epoch, deliberately **not** the wall
clock: aligning every client in the world to :00 and :10 would hand the server a
thundering herd.

The in-game loops are deliberately not on the tick. The 1s display timer sends
nothing, and after the change gate below the only in-game network loop left is
the 2s controller ping — there is nothing for it to align with.

### In-game change gating

The in-game refresh (`game/gameScreenSync.js`) used to `GET /api/games/{id}` —
the whole game, every point and event — every 3 seconds regardless of whether
anything had changed. It now pulls only when a change stamp says the server's
copy moved. `utils/changeStamp.js` holds the comparison; the stamp is
`current.json`'s mtime, the same token the public share poll has always used.

Two sources, and the cheap one is the point:

| Client | Stamp from | Cost while idle |
|---|---|---|
| Coach | `gameStamp` on the 2s controller ping | **nothing** — the request was already being sent |
| Viewer (never pings) | `GET /api/games/{id}/poll` | ~30 bytes vs ~6 KB |

**Unknown means pull.** A null stamp — old server, failed poll, ping not landed
yet — has to mean refetch. That is the only direction in which this can lose
data, and it would fail silently rather than loudly, which is why the rule lives
in one pure module with its own tests.

The ping also carries the stamps of the game's event and of its team
(`eventStamp`: § Tournament Events and Phases, "Editing the event roster during
an event"; `teamStamp`: § Offline Support, "What another coach adds during a
game"). For those two an unknown stamp means "leave it alone": an older server
sends none, and the app then does what it did before there were any.

**The stamp is claimed before the fetch, never after.** A write landing in
between costs one extra refetch next tick; recording the later stamp would mark
a change as seen that was never pulled. For the same reason a refresh that
didn't reach the server gives the stamp back — otherwise one transient failure
strands the client on stale state until some other coach happens to write.

Latency went *down*, not up: the ping fires `breakside:game-stamp-changed` when
its stamp moves and the refresh runs on that event, so an Active Coach sees a
Line Coach's line edit within a ping (≤2s) rather than within a poll (≤3s).
That matters because the `pendingNextLine` merge assumes near-live refresh
(TODO.md § Multi-Coach Line Selection). Both halves — idle silence *and* fast
propagation — are pinned by `tests/scenarios/09-in-game-change-gate.spec.ts`,
together, because either one alone is trivially satisfiable by breaking the
other.

**Resume restores only what was suspended.** Loops that something else stops
deliberately — auto-sync on sign-out, roster polling on navigation — track a
`suspendedByPower` flag, because a plain "plan says true → start" resurrects
them. Loops whose start functions carry their own guards (auth, online, screen
visible) don't need it.

**`stop` is not always the opposite of `start`.** `stopControllerPolling()` also
clears the polling game id and resets every role flag: correct when leaving a
game, destructive for a ten-second app switch. It has a separate
`suspendControllerPolling()` / `resumeControllerPolling()` pair for the power
path. Check for this asymmetry before wiring a loop up.

### Screen wake lock

Held during a game so the display doesn't sleep. It *spends* power; the point is
that it lets a coach dim the screen to near-minimum for a three-game day without
losing the session, and brightness dominates every other term in the budget.
On by default (`power.keepScreenAwake` in Advanced Settings → Battery), with a
☀ indicator in the game header that toggles it.

**The sharp edge:** the browser silently releases a wake lock whenever the page
becomes hidden, and never restores it. An acquire-on-entry implementation
therefore works exactly once and dies at the coach's first app switch. This is
why the wake lock re-evaluates on every power plan instead of tracking whether
it "already has" a lock, and why it lives next to the visibility owner.
Support: Chrome/Edge and Safari 16.4+; a silent no-op elsewhere.

### Standby screen

The wake lock keeps the screen alive; standby makes keeping it alive cheap.
Tapping the ☀ covers the game with [ui/standbyScreen.js](ui/standbyScreen.js):
a `position: fixed` overlay that is literal `#000` in both themes, showing the
score and, between points, the next-point countdown, in translucent white. On
an OLED panel a black pixel is an unlit pixel, so the saving scales with how
little is drawn — which is why the overlay replaces the UI rather than
scrimming it, why its text is dim, and why the labels are text rather than the
team icon. On an LCD it is merely a calmer display; the settings copy says
"OLED" for that reason. Tap anywhere to come back.

Three things about it are load-bearing:

- **The waking tap is swallowed.** The overlay is the tap's own target, so the
  control under the thumb never sees it. Exit happens on `click`, not
  `pointerup`: hide the overlay on pointerup and the browser's synthesized
  click lands on whatever is under the finger by then — a They Score, say.
  The overlay then fades for ~180 ms and keeps intercepting through the fade,
  which absorbs a bounced second tap.
- **It mirrors; it does not compute.** Score and countdown are read off the
  header elements the game already keeps current (`#gameScoreUs`,
  `#gameScoreThem`, `#timerDisplay`, and the countdown box's inline `display`)
  through a `MutationObserver`. Standby owns no timer and no copy of the game
  state, so it adds zero wakeups; the battery report gains a `Standby screen:`
  span instead. The read rules are pure, in
  [utils/standbyView.js](utils/standbyView.js). Note the countdown only runs
  after a point ends (`moveToNextPoint`), never before the first pull, so a
  fresh game shows the score alone.
- **It never outlives the game screen.** It listens for the power plan's
  `inGame` going false and tears down at once, so no leave/end path has to
  remember it.

Stacking: z-index 9000 — above the game container (whose own stacking context
holds the Field landscape takeover), the countdown box, the dialogs and the
mic button, and **below toasts**. A handoff request from another coach arrives
as a toast, and a coach in standby has to see it. Being backgrounded does not
leave standby; a coach who pocketed the phone black comes back to black. The
`theme-color` meta goes to black for the duration and is handed back by
re-running the theme, not by restoring the value seen on the way in (an `auto`
preference may have re-resolved meanwhile).

The ☀ itself changed contract when this landed: a **tap** enters standby and a
**press-and-hold** turns the idle timer below on or off (persisted, with a
confirming toast). The button shows in every game whether or not the browser
has a wake lock, since standby needs neither; the icon still reports the lock
(dimmed when not held). Letting the screen sleep is the "Keep screen awake"
setting under Advanced Settings → Battery, no longer a gesture on the button.

**The idle timer** ([ui/standbyTimer.js](ui/standbyTimer.js)) enters standby
by itself. After `power.standbyIdleSec` seconds with no tap or key (default
60, a Battery setting), a persistent toast counts down five seconds — "Idle
for 60 seconds, entering standby in 5 seconds", with "Long-press ☀ to toggle
standby timer" on a smaller line — and then the overlay fades in over 700 ms
**without taking the tap** (`pointer-events: none` for the fade, the
`standby-screen--entering` state). Only once opaque does it become the
tap-swallowing screen above. Any tap or key during the countdown or the fade
cancels the entry and restarts the idle clock; dismissing the toast (tap, ×
or swipe) is itself a tap. A cancelled fade-in hides at once rather than
fading out, because the tap that cancelled it has already reached the UI and
a swallowing fade would eat the next one.

The gate is pure ([utils/standbyPolicy.js](utils/standbyPolicy.js)), checked
when the idle clock fires and again on every countdown tick: never for the
**Active Coach mid-point** (a coach who is not Active Coach is never held for
the point), never with a **dialog, popover or menu open**, never while the
**mic** is recording or connecting. Between points nobody is held, on any tab:
waking is a tap, and a tap's delay before Start Point is nothing. A held gate
just re-arms the clock, so the idle period is always measured from the last
input and the moment the point ends the clock is already running. The timer owns no recurring loop: one
`setTimeout` re-armed on input, then five 1-second ticks; the input listeners
run in the capture phase so a tap the overlay swallows still resets the clock.
It is armed only while the page is visible and in a game (the power plan), so
a hidden page never counts as idle. Wakeups are counted under `standbyIdle`.

### Measuring

`navigator.getBattery()` does not exist on iOS — the Battery Status API was
never shipped in WebKit and was removed from Firefox — so battery deltas alone
would measure only the Android half of the field. `utils/powerLog.js` therefore
leads with an **activity proxy** that works everywhere: timer wakeups per loop,
API requests per subsystem, and seconds spent visible / in a game / holding a
wake lock / with the mic open. Real battery levels are sampled where available
(session start, each point boundary, game exit) as a cross-check. Read it from
Online/About → "Battery report…", which has a copy button for field reports; it
states explicitly when readings aren't available, so an iPhone report isn't
misread as a bug.

Request classes are chosen so the numbers are readable rather than merely
correct. The role keepalive lives at `/api/games/{id}/ping` but counts as
`controller`, not `games` — classifying it by URL prefix buried the in-game full
game poll inside a bucket three times its size, which is the one number the log
existed to expose. Change-stamp polls get their own `gamePoll` class for the
same reason: ~30 bytes against ~6 KB shouldn't read as "we still poll
constantly". Pushing our own writes is split out as `gameSync` on the same
principle, and that one was learned the hard way: the first field report after
F1 shipped was unreadable because the coach had recorded a few events, and a
coach recording generates syncs whether or not the change gate works — so a
healthy idle game and a completely broken gate produce the same `games` number.

`games` now means "we pulled the whole game" and nothing else. In a game with
nothing being recorded it should sit near zero while `requests.controller`
continues at the ping cadence; if it doesn't, the change gate isn't working.
**Measure it by sitting in a game and touching nothing** — any recording you do
during the window lands in `gameSync`, but each of your own writes also triggers
one legitimate refetch (see POLLING_OPTIMIZATION.md on why that refetch was
deliberately kept), so an active window still can't isolate the gate.

### One resume, one pull

Wake recovery (`game/controllerState.js`'s `visibilitychange` handler) stops the
refresh loop, re-fetches the game itself, does role recovery, and restarts the
loop. The restart clears `lastRefreshedStamp` deliberately — a stamp from before
a sleep can't be trusted — which meant the loop's first tick pulled the *identical*
payload again three seconds later. Two full pulls per resume, on a device that
gets pocketed all game.

`GET /api/games/{id}` now returns its change stamp as **`X-Game-Stamp`**, and
recovery hands that to `noteGameStateRefreshed()` so the tick can skip. Four
details are load-bearing:

- **The server stats the file BEFORE reading it.** A write landing in between
  then makes the stamp older than the payload, so the client re-pulls
  needlessly — wasteful but correct. Stat *after* the read and the stamp would
  be newer than the payload, and the client would skip the very update it
  describes.
- **The seed must come from the same response as the payload.** Seeding from a
  later source — the next ping's stamp, say — claims state we never applied and
  silently drops anything written in between. That is why this needed a server
  change rather than a client-side variable.
- **It's a header, not a body field.** The body *is* the game object, which the
  client persists and syncs back; a stamp in there would become part of the game
  model and eventually be echoed to the server.
- **`expose_headers` is required.** Request and response headers are not
  symmetric in CORS: `allow_headers=["*"]` governs what the browser may *send*,
  and JS can only read a response header if it is CORS-safelisted or named in
  `expose_headers`. Without it the header arrives on the wire and reads back as
  `null` in `fetch()`.

Seeding also has to happen *after* the restart, since `startGameStateRefresh()`
clears the stamp; seeding before it is simply wiped. `tests/scenarios/09` pins
the whole thing at one pull per resume.

### The solo-coach ping backoff

Everything above is about loops the client owns. The controller ping is the
exception: **the server names its cadence**, and the client obeys.

After the in-game change gate landed, the ping was the only in-game network loop
left — and it also became the change channel, since the game's change stamp
rides on the ping response. That makes cadence and change-detection latency the
same number, which is the argument *against* slowing it down. But it only bites
when there is a second coach:

> A coach alone in a game pings 30×/minute to keep a role nobody is contesting
> and to detect changes nobody is making.

So `POST /api/games/{id}/ping` returns `pingInterval`: `PING_INTERVAL_SOLO_MS`
(10s) while the connected-coach count is 1, `PING_INTERVAL_MULTI_MS` (2s)
otherwise. The floor is `STALE_TIMEOUT_SECONDS` (120s), after which the server
frees the role — 10s leaves 12× margin, enough to absorb dropped requests on a
bad sideline connection.

Four things about it are load-bearing:

- **The decision is server-side and atomic with recording the ping.** Split
  "record this coach" from "count the coaches" and the second coach's *first*
  ping is answered from a list it isn't in yet — so the coach who just made the
  game multi-coach is the one told to poll slowly. `record_coach_ping()` does
  both under one lock for exactly this reason.
- **The client obeys the server; the sticky latch is a floor, not an override.**
  `game/controllerState.js` keeps `multiCoachSeen`, and once set it refuses any
  *slower* cadence for the rest of the game — clamping to the fastest the server
  has named rather than to a hardcoded constant. Hardcoding it there would mean
  `BREAKSIDE_PING_INTERVAL_MULTI` silently did nothing on the client, which
  defeats the point of putting cadence server-side. The role-based constants
  remain only as the fallback for a server that says nothing at all. The latch
  is *not* `ui/panelSystem.js`'s `_multiCoachDetected`, which answers "should the
  role buttons show" and can be set by hand from the game menu — a manual button
  reveal is no reason to triple the request rate.
- **Handoff expiry is sized to the holder's cadence, not a constant.** A request
  aimed at a backed-off holder stays open for 2× their recorded interval,
  because a fixed 10s window can elapse entirely inside one of their gaps —
  auto-approving a role away from a coach who was never shown the prompt.
- **One user on two devices is guarded, not supported.** Connected coaches are
  keyed by user id, so two instances of one account collapse to one entry: each
  would be told it was solo, both would back off, and each would then be a
  remote writer the other was slow to see — the one case where backing off is
  actively wrong. The ping carries a per-tab `X-Breakside-Instance` id used
  *only* to detect that, hold both copies fast, and warn. It is deliberately not
  an identity: sessionStorage only, never persisted, never keys connected
  coaches, and absent means "can't tell" rather than "duplicate". See TODO.md.
  The warning is once per other *copy*, not once per transition into the
  duplicate state: a copy ages out after 2.5 missed pings, so the state flaps
  whenever either device is put down (a tab in the background, airplane mode),
  and a warning re-armed by each clear came back every time the other copy did.
  The ping names the account's other live copies (`otherInstances`: a 12-hex
  hash of each instance id, at most 8, never the id itself, which is whatever a
  client put in a header), and `utils/otherCopies.js` remembers which it has
  announced, in sessionStorage like the instance id. The server keeps an id
  only when it is of the form the app generates (at most 64 characters of
  `[A-Za-z0-9_-]`; anything else counts as no id) and at most 16 per account
  and game, dropping the copy seen least recently (`_usable_instance_id`,
  `MAX_TRACKED_INSTANCES`). Against a server that
  sends only the flag, the client warns once per game on screen. What the two
  copies do about each other's play is § Diverged game copies (Following the
  other copy).
- **Two copies of one account share its roles.** Roles are keyed by user id
  too, so what one copy claims or releases, both do, and a role cannot be
  given to one device and not the other. Three places act on that
  (`hasOtherCopyInGame`, `game/controllerState.js`, true while the last ping
  reported another live copy):
  - *Leave Game* releases the leaver's roles, and the server then holds off
    auto-assigning to that user for `RELEASE_COOLDOWN_SECONDS` (60). From one
    of two copies that took the roles from the copy still in the game for a
    minute, so a copy that is not alone leaves without releasing. (Two
    copies that leave together both skip it; the roles then lapse at the
    stale timeout, as they do when a tab is simply closed.)
  - A *role button* tapped from one of two copies shows the open-twice toast
    again, whose last line says how two devices do get their own roles (a
    separate coach account). A release is carried out only when another
    coach is connected to take the role; with nobody else in the game it
    would only strip it from both copies. Claims go through, so a vacant
    role can always be taken back.
  - The *"No coach has claimed a role"* warning is raised only while roles
    are in play: the role-button latch is set (`isMultiCoachDetected`, a
    second coach seen or the buttons turned on from the menu), which is also
    what the edit checks enforce roles by. With one account in the game, on
    one device or several, unclaimed roles block nothing and there is no
    button to tap; they are unclaimed there for up to a minute after any
    release, including a coach alone leaving a game and coming straight back.
  Tests: `tests/scenarios/03-multi-coach-roles.spec.ts` (§ one account on two
  devices).

Two things about the instance header that look like problems and aren't. It
doesn't add a CORS round trip — the ping already carries `Authorization` and a
JSON content type, so it was never a "simple" request and was being preflighted
anyway (and Starlette echoes requested headers rather than returning a literal
`*`, so `allow_headers=["*"]` is still valid alongside `allow_credentials`). And
sessionStorage is per-tab, which is the point: a reload keeps its id, so
refreshing doesn't look like a second device.

The residual false positive is a *relaunch* — a killed PWA or a new tab starts a
new session, so for one liveness window (2.5× the cadence) the departed instance
still looks live and the coach sees one spurious warning. Bounded,
self-resolving, and the safe direction to err: a missed duplicate corrupts data,
a spurious one is a toast.

The cost the backoff buys is discovery latency: a solo coach learns that anyone
else arrived on its next ping, so up to one slow interval late. That bound is
asserted directly in `tests/scenarios/11-solo-ping-backoff.spec.ts`; specs about
*other* multi-coach timing synchronize past it with `waitForMultiCoachSeen()`
rather than racing it.

### Animations

Looping animations are the ones that matter: a one-shot transition is cheap, but
anything running `infinite` keeps the compositor from idling for as long as the
element is on screen. The header timer's danger/negative states pulse a fixed
number of times rather than forever — they're entered once a point runs long or
a game passes its cap and then persist for the rest of the game. A global
`@media (prefers-reduced-motion: reduce)` block in `css/base.css` neutralizes
animation and transition durations app-wide.

Note that `updateTimerDisplay()` removes and re-adds these state classes every
second. That does **not** restart the animation — restarting requires a forced
reflow between the remove and the add, which it doesn't do — so a finite
iteration count really does terminate. Verified empirically; don't "fix" it by
adding a reflow.

## Performance Characteristics

| Metric | Value |
|--------|-------|
| Average game size | 5.85 KB |
| Compressed size | ~1.17 KB |
| Sync time | 25-50ms |
| Index rebuild | ~1 second (hundreds of games) |
| PWA load (cached) | <100ms |
| PWA load (network) | <500ms |

