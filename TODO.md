# Breakside Roadmap

This document tracks active work, near-term improvements, and the longer-term backlog. The original framing was a "Multi-user rollout" plan; multi-user shipped, so the scope is now broader.

For deployment info and technical architecture, see **[ARCHITECTURE.md](ARCHITECTURE.md)**.

Sections, in roughly priority order:

- **Active** — what's being worked on right now
- **Near Term** — small/medium items queued behind active work
- **Backlog** — solid ideas, not yet scheduled
- **Future Enhancements** — bigger asks, deferred until after current themes stabilize

---

## Active

### 🧱 Limits on the server, and devices that change hands (shipped 2026-12-29 and 30: backend, 2.34.2 to 2.36.0)

Design: ARCHITECTURE.md § How much an account or a team may make or use,
§ Narration limits, § Whose data a device holds.

- [x] The server checks the shape and size of what it is sent, counts what an
      account creates in a day, and bounds what narration may cost. The app's
      sync queue waits when the server says to, and holds while nobody is
      signed in (2.34.2).
- [x] Signing out clears the device, and another account is asked before it
      takes over changes that never reached the server (2.35.0). Pages,
      scripts and stylesheets are served with `Cache-Control: no-cache`.
- [x] An answer from the server that was asked for before a change on the
      device no longer undoes that change (2.35.2). The ticks for a new line
      and an unsaved team icon stay through a refresh, and a line a coach
      makes outside a game is stored with the team (2.35.3).
- [x] Team email lists: a message from somebody in the directory goes out at
      once only when a mail check ties it to their address; otherwise a coach
      delivers it. A team's lists have limits on what they send and hold
      (backend, 2026-12-30). Email Lists says why a message is held, and the
      privacy page follows (2.36.0). See ARCHITECTURE.md § Team mailing lists.
- [ ] **Look at Email Lists and at a team's lines on a phone (Dave):** the
      held messages and the icons in the light theme; tick players, wait a
      quarter of a minute, make a line, and see it on a second device.
- [ ] **Try a voiced lineup on a phone (Dave).** The speech token now asks the
      provider for a 30-second lifetime, and that has only run against a
      stand-in. If the server log says the provider refused `expires_after`,
      set `NARRATION_SPEECH_TOKEN_SECONDS=0`.
- [ ] **Try the take-over question on a real tablet (Dave):** record with no
      signal as one account, close the app, sign in as another. The question
      should name the number of changes.
- [x] Coming back from Google: a page takes a session from its address only as
      the answer to a sign-in started in the same browser. Tried with a real
      Google account on staging; shipped in 2.35.1. See § Sign-in mail links.
- [ ] A limit's sentence is not shown everywhere: a refused share link says
      "check your connection", and a refused event shows the raw answer.
- [ ] When the server refuses the request that works a narration out, the app
      shows the server's sentence and does not try again. Keep the transcript
      and offer another try, so that the coach need not say it again.
- [ ] Find out when the provider retires `gpt-4o-transcribe`, the default
      transcription model, and choose what follows it before that day.
- [ ] Try `claude-haiku-5-5` for the slow pass: the lineup matrix first, then
      a phone.
- [ ] `tests/scenarios/05-offline-reconnection.spec.ts` (line 39) sometimes
      needs its second try on a busy machine.

### 🧪 Field-test the two features shipped 2026-07-26 (share links + set tracking)

- [ ] **Share link opened in iOS Safari asked for a login, then rendered unstyled**
      (2026-09-02). **Re-test after the 2026-09-05 `share-route` merge:** share links
      now open as a guest session inside the app (no sign-in gate on that route), and
      the "unstyled" half was the app's relative asset URLs resolving under `/view/` —
      the head shim now boots from `/?share=` (see ARCHITECTURE.md § Share Links).
      Original observation kept below. The viewer is meant to be public — no sign-in, ever. Observed: tapping a
      `/view/{hash}` link on the phone showed the *app's* login screen; after signing in (as
      the coach) the result was an unstyled page of bare elements. So the app shell ran
      where the viewer should have. Suspects: iOS routing an in-scope link into the
      **installed PWA** (check `manifest.json` `scope` against `/view/`); the service worker
      serving the cached app shell so the `index.html` redirect shim to `/viewer/?share=`
      never ran; or the shim running in standalone mode where `viewer.css` / `viewer.js`
      (**relative** paths in `viewer/index.html`) resolved against the wrong base. Ruled
      OUT: `nosniff` — prod serves `viewer.css` as `text/css` and `viewer.js` as
      `text/javascript` (checked 2026-09-02). Repro first in a Safari **private** tab with
      the PWA not installed, to separate PWA link-capture from a viewer bug.

Both merged as `2405fbd` with suites green (332 backend / 133 unit / 21 e2e) and
walked through end-to-end — but only against a **local dev backend on one desktop
browser**. Nothing below has been exercised on real devices, real origins, or a
real game. Listed roughly in the order a failure would hurt most.

**Share links** — *the API half stays inert until the EC2 `git pull` + `systemctl
restart breakside`; confirm that happened before treating anything here as broken.*

- [ ] **The actual promise: mint a link in the PWA, open it logged-out on another
      device** (phone, different browser, no account). Everything else is detail.
- [ ] **`/view/<hash>` on www AND staging.** Rides the same S3 404-fallback shim as
      `/join/<code>` — and staging needed a bucket `ErrorDocument` fix before `/join`
      resolved there (see G11.5 below). Assume nothing; test both origins.
- [ ] **Live updating during a real game**: score + play-by-play should move within
      ~3s while a coach records. Then lock the phone and wake it — polling pauses
      while the tab is hidden and should catch up on resume.
- [ ] **Copy-to-clipboard on iOS Safari.** The dialog copies *after* awaiting the
      create call, and Safari can revoke the user-gesture context across an `await`.
      There's an `execCommand` fallback and the URL is visible in the row, but
      confirm the copy actually lands on a real iPhone. *Since 2.2.0 (branch
      `qr-codes`, merged 2026-09-20) a created link also opens with its QR code showing, so the
      sideline hand-off no longer depends on the clipboard at all; the copy
      path still wants the real-iPhone check for the message-a-link case.*
- [ ] **Expiry + revoke on a live link**: a revoked link should leave a watcher on
      the last-known state under the "expired" banner, not a blank or error page.
- [x] ~~**"List publicly"**: game appears in the landing page's "Happening on
      Breakside" and disappears again when the share is revoked or expires.~~
      N/A — public listing was disabled 2026-09-07 (see Backlog, "Public game
      listing, admin-only"). Nothing to field-test.
- [x] ~~Worth knowing: **two viewer copies are deployed**~~ — obsolete since
      2026-09-05: the standalone viewer is gone; share links open inside the PWA
      (`teams/shareGuest.js`), so there is one copy, deployed with the app.

**Set tracking (zone)** — invisible until a team opts in via Team Settings → Set Tracking.

- [ ] **Does the pull-dialog set picker slow down pull recording?** That dialog is
      used under real time pressure; an extra control there is the main UX risk.
- [ ] **Phone layout for the Full-PBP `Set:` chip.** It's appended *after* the seven
      throw-modifier chips on a `nowrap` row that scrolls horizontally (verified:
      layout doesn't break) — but on a narrow screen it will sit off-screen and may
      never be discovered. Decide whether it should lead the row or get its own line.
- [ ] **Sticky default**: the pull picker pre-selects the last set used. Confirm that
      helps over a full game rather than silently mis-tagging when the D changes.
- [ ] **Multi-coach**: tag a set mid-point on one device, confirm it survives the
      sync merge and appears on the other.
- [ ] **Legacy games unchanged**: untagged possessions must read exactly as before
      in the log (no empty parens, no styling drift).
- [ ] Not built yet — stage 6 (per-set stat filters + xlsx column). See the
      *Per-possession set flag* item under Backlog.

### ✅ Temp ops cleanup — remove localhost from prod CORS (resolved 2026-07-19)

Added `http://localhost:3002` (and possibly `:3001`/`:3000`) to `BREAKSIDE_ALLOWED_ORIGINS`
in `/etc/breakside/env` on EC2 so the localhost-only Claude preview could hit the prod API
while building the **Field tab** (`field-position` branch). Low risk (auth is a Bearer JWT in
`localStorage`, not reachable cross-origin), but remove it once Field-tab dev wraps up:

- [x] On the API box, edit `/etc/breakside/env`, drop the `http://localhost:*`
      origin(s) from `BREAKSIDE_ALLOWED_ORIGINS`; `sudo systemctl restart breakside`
      *(done 2026-07-19 — inspection found **no** localhost entries anywhere in the env
      file (never persisted or already removed). Restarted anyway to pick up G2/G3;
      curl-verified: preflight from `http://localhost:3002` rejected, prod origin 200
      with allow-origin header.)*
- [x] ~~Revert the `field-tab-phase0` staging deploy / remove the `field-app` launch entry~~
      *(done — the `field-app` entry is gone from `.claude/launch.json` and staging has been
      redeployed many times since)*

### AI Narration

MVP shipped. Coach speaks naturally; the system extracts structured game events. See **AI Narration** in [ARCHITECTURE.md](ARCHITECTURE.md) for the full design. Active work going forward is the post-MVP improvements list below.

- [ ] **Mic button setting + denied-microphone toast** (branch `narration-mic-setting`, merged 2026-09-29 and shipped in 2.10.1; e2e `tests/scenarios/20-narration-mic-setting.spec.ts`). Advanced Settings → Audio Narration → *Mic button*: plays and lineups / lineups only (Line and All tabs) / off. A denied mic gets a 15 s toast with a *Hide mic button* action. The room the small-phone pass (2.7.1) keeps clear for the button (Field events bar, Full log strip, Line table, the Field tab's placeholder mic) is gated on `body.mic-button-visible`, so it comes back on the tabs the button leaves. **Verify on an iPhone (Dave):** after tapping Don't Allow, a reload (Safari) or close-and-reopen (home-screen app) should bring the permission prompt back on the next mic tap — that is WebKit's per-page denial cache as documented, not something checked on a device here. If it does *not* come back, the denial has been persisted and the toast's "browser settings" sentence is the operative one (Settings → Safari → Microphone, or the site's aA menu).
- [ ] **Squad narration + team squad names** (branch `squad-narration`, built 2026-10-27; rebased, merged and shipped in 2.26.0 on 2026-11-25, backend deployed first). The mic FAB drives the New Scrimmage / Edit Squads picker while it is open: "Alice and Bob on Orange, Dana on Black", "Eve sits out", "everyone else on Black"; names spoken without a squad go on the first squad (a server rule, not a prompt instruction). Squad names are a team setting (Team Settings → Scrimmage Squads) and are remembered from the last New Scrimmage. Backend: `POST /api/narration/squads` in `narration_lineup.py`, open to coaches and stat keepers (`require_body_team_recorder`; a stat keeper can open New Scrimmage); the team's squad names stay a coach's setting. Verified: unit (`squadResolve`, `scrimmage`), backend (`test_narration_squads.py`), e2e `18-intrasquad-scrimmage` (apply seam), preview over a dev backend. **Verify in production (Dave):** the live path (transcription → `/squads` → picker) has never run with a real microphone and model — say a split into the picker, check unstated names land on the first squad, and that "everyone else on …" and "… sits out" do what they say. It went straight to production without a staging pass because staging was taken. Design: ARCHITECTURE.md § Squad Narration.
- [ ] **Squad narration: mangled names, absent players, gender groups and counts** (branch `squad-groups`, built 2026-11-25; backend deployed to production the same day, frontend tested by Dave with a microphone on staging and shipped in 2.27.0 on 2026-11-26). Follows the first production test of 2.26.0, where "Daniel" came through the recognizer as "Dania" and was dropped: reproduced on both lineup models about half the time. Now the roster is closed (prompt rule plus a deterministic closest-name fallback on the server, with the squad recovered from the model's worksheet when it gives up). Fixed on the way: "everyone else" swept up players whose "here" box was unticked, and moved players the coach had already placed in an earlier recording. New: "the FMPs on Orange", "the rest of the guys on Black" (FMP / GMP / women / girls / female-matching…, MMP / BMP / men / guys…), and "two more FMPs on Dark" / "another guy on Light" / "three more on Black", which the picker fills by Auto's balance rules; a narrated sit-out now unticks the "here" box. Backend and frontend both change — **deploy the backend first** (the 2.26.0 client works against the new server; the new client against the old server would lose the new phrases). Verified: backend 978, unit 788, the live matrix (18 scenarios × Haiku 4.5 and Sonnet 4.5), and the real client → server → model path over a dev backend with typed transcripts (`squadNarration._narrate`). Dave's staging test with a microphone passed (2026-11-26). Worth watching in use: how the recognizer writes "FMPs" / "GMPs" in wind and crowd noise (the hint carries FMP / MMP; the server tolerates "F.M.P.s" and "FMP's"; a group phrase it cannot read is ignored, never mis-applied). Design: ARCHITECTURE.md § Squad Narration. The closed-roster fallback for `/api/narration/lineup` followed on branch `lineup-parity` (next item).
- [ ] **Lineup narration brought level with squad narration; shared code on both sides** (branch `lineup-parity`, built 2026-11-26; backend deployed to production the same day, frontend tested by Dave with a microphone on staging and shipped in 2.28.0 on 2026-11-26). Lineup narration gains what squads got in 2.27.0: names the recognizer mangled are matched to the roster (prompt rule plus the server's closest-name fallback), "two more women" / "add a guy" / "three more" are filled by Auto's own pick, and "the guys come off" takes a whole gender group off. The two layers now share their code: `narration_common.py` under `narration_lineup.py` and a new `narration_squads.py` (the squads endpoint moved out; same URL), with the names rule, gender words, roster section and worksheet instruction written once and spliced into both prompts; `narration/rosterNarration.js` under `lineupNarration.js` and `squadNarration.js`, which are now specs. Verified: backend and unit suites, both live matrices (lineup grew from 18 to 27 scenarios; 90 calls on Haiku 4.5 and Sonnet 4.5), e2e incl. a new `28-lineup-narration.spec.ts`, and the typed-transcript path over a dev backend. The voiced Auto followed the same day in 2.29.0 (branch `voiced-auto`, frontend + backend): "auto the rest", "auto-pick the rest", "auto-select everybody else" run the Auto button over what the coach named, and "auto-pick the FMPs" / "auto the guys" fill one gender group's open slots. Verified by the live matrix (35 scenarios on Haiku 4.5 and Sonnet 4.5), e2e, and typed transcripts over a dev backend; **not yet tried with a real microphone** (does the recognizer write "auto", or "Otto"? both are handled). Squad narration got its own in 2.31.0 (branch `squad-auto`, frontend + backend, 2026-11-26): "auto the rest" / "auto-select everybody else" deal whoever is here and on neither squad the way the picker's Auto button does, "auto-pick the FMPs" deals one gender group evenly, and "auto the rest onto Black" is read as "the rest onto Black". Verified by the squad live matrix (28 scenarios on both models, and 20 runs of each on Haiku 4.5), unit and e2e, and typed transcripts over a dev backend; **not yet tried with a real microphone** either. Design: ARCHITECTURE.md § Lineup Narration (the shared-code table, "Voiced Auto") and § Squad Narration ("Voiced Auto").
- [ ] **Narration clip recorder: opt-in, kept on the device** (branch `narration-clips`, built 2026-09-29 and finished 2026-11-25 to 26; last staged as "narration-clips v6", checked by Dave on his phone, shipped in 2.30.0 on 2026-11-26; frontend only). Advanced Settings → Audio Narration → *Keep narration clips on this device* is off unless the coach turns it on, and turning it on shows the disclosure first. With it on, every narration session (plays, lineups, squad set-up) leaves a clip in this browser: the audio exactly as the recognizer was sent it, the transcript, the roster, and what the model was asked and answered. *Saved clips → Manage clips…* lists them, exports one clip or all of them as a ZIP in the test harness's scenario layout (share sheet, else download) and deletes them; clips are trimmed after 30 days or 200 MB. **There is no upload path, by design** (Dave's decision of 2026-09-29): a clip leaves the device only when the coach exports it. Each answer is attached to the clip of the session that produced it, by a session id, so overlapping recordings and late answers cannot swap results. Verified: unit (`clipBundle`), e2e `29-narration-clips.spec.ts` against a scripted recognizer (`tests/helpers/fakeRealtime.ts`, shared with spec 27), and Dave's phone: two squad clips recorded, exported with Export all → share sheet → AirDrop and checked on a laptop (2026-11-25), and still listed after the app updated to a later build (2026-11-26). Design and the privacy contract: ARCHITECTURE.md § Narration clip recorder, `privacy.html` § Voice narration. Open:
  - **Verify on a phone (Dave):** the session-id attach has only run against the scripted recognizer. With the setting on, narrate two plays back to back (tap the mic again while the first is still being worked out) and check in an export that each clip's `expected.draft.json` belongs to its own audio.
  - No play-by-play or lineup clip has been exported from a real phone yet (the first export was two squad clips), and the report that a name was missed until it was said loudly still has no clip. Those are the clips worth collecting first.
  - The first real clips have not been replayed through the recognizer comparison (`stt_eval.py` on branch `stt-swap`). That sends the audio to the transcription provider, so it waits for Dave's say-so per batch.
  - A clip names its build and transcription model but not the session's other recognizer settings (vocabulary hint, pause detection, noise reduction, microphone processing), so a replay assumes that build's defaults. Record them with the clip if exact reproduction turns out to matter.

---

## Near Term

### 🧾 Event roster during an event (shipped: 2.13.0 on 2026-10-06, follow-ups as 2.15.0 on 2026-10-11)

Weekend bug: players unchecked from the event roster on Day 1 and re-checked on
Day 2 never appeared on the Line tab; the coach started points with someone
else and used Correct Lineup (which offers the whole team roster) to fix them.
Root cause and fixes in ARCHITECTURE.md § Tournament Events and Phases,
"Editing the event roster during an event": games and event edits were seeded
from the team list's copy of the event (a refresh interval stale after a save),
and game entry kept a same-id `currentEvent` for the whole game. Shipped:
every event edit and every game entry starts from the stored event, and the
in-game menu has **Event Roster + Stats** for an event game.

- [x] **Live propagation to the other coaches in the game** (branch
      `event-roster-followups`, 2026-10-06). The ping carries the stored event's
      stamp (`eventStamp`, beside `gameStamp`); a move has every coach in the game
      refetch the event, redraw the Line tab and see who was added or removed.
      ARCHITECTURE.md § Tournament Events and Phases.
- [x] **Last weekend's games** — checked on the box 2026-10-06. Of the three Day 2
      games, two captured the full team roster and list everyone; the first Day 2
      game was started from the Day 1 copy, captured 19 players, and two of the
      Day 2 arrivals played it without being in its snapshot, so its Review table
      and export omitted them. Rather than edit a stored snapshot, Review and the
      per-game export now list the snapshot plus anyone with stats it lacks
      (`summaryRosterPlayers`, `utils/gameRoster.js`), which also covers a mid-game
      team add and a Correct Lineup name in any game.

### 🥏 Intrasquad scrimmages (merged 2026-09-27; field-tested 2026-09-28)

**New Scrimmage** on a team card deals the roster onto two squads and starts
two linked games at once, one per squad; two coaches each track one squad
with the ordinary in-game toolkit, the card folds the halves back together,
and a **Scrimmage Stats** screen aggregates them across practices, apart from
the team's games, events and all-time stats. Design and data model:
ARCHITECTURE.md § Intrasquad Scrimmages. The backend half (the three
`list_all_games` fields) went to production first as `67aacfa`; the frontend
was checked on staging (`scrimmage v1`) before the merge. Verified: unit
(`tests/unit/scrimmage.test.mjs`), backend, and the e2e loop
`tests/scenarios/18-intrasquad-scrimmage.spec.ts`.

The 2026-09-28 practice found the two gaps that mattered: squads could not be
changed once created, and a late arrival could not be added without leaving
the dialog and losing the assignments. Both are on branch
`claude/brave-wright-jpnjy2` (unmerged): **Edit Squads** from the card or the
in-game menu, propagated to every coach's phone with a toast that says what
changed, a player-add row in the dialog, and squad names / label editable
the same way. Backend: `PATCH /api/games/{id}/scrimmage` plus the
newer-squad rule in `save_game_version` — deploy the backend before the
frontend, or a squad edit's PATCH 404s (the client queues it and retries).

Branch `scrimmage-cards` (2026-09-29, unmerged) reworks the team card after
the first practice's screenshot: scrimmages sit in a **Scrimmages group**,
a collapsible card like an event's with the all-scrimmages stats on its
header and one collapsible sub-card per scrimmage (Stats, Squads, **End
Scrimmage**, delete; in-game End Game on a squad-game ends the other half
too); events fold the same way, the newest group open and
the rest one line each; the team header's Scrimmages button opens the
group in place. The score mismatch ("Orange 2–0 · Black 3–3": each squad's
own reading, when both halves have points and disagree) is flagged and
explained under the squad rows. Backend: `PATCH /api/games/{id}/end` and
the sticky end stamp in `save_game_version` — deploy the backend before the
frontend, or End Scrimmage's PATCH 404s. Design and the reasons scrimmages
stay out of the event model: ARCHITECTURE.md § Team list groups. The same
branch replaced the dialog's Shuffle with **Clear** / **Auto** (Auto fills
the empty spots the way the Line tab's Auto does, position and O/D line in
the Advanced Settings order, balanced across the squads, random ties) and
added a "here today" box by each name for absentees. The Line tab's Auto
breaks its own full ties at random now too (it used to fall back to name
order, so Wholesale then Auto always rebuilt the same line), through the
shared `utils/shuffle.js`. The dialog's overlay is top-aligned and scrolls
with the page pinned behind it: centred, a dialog taller than the phone put
its header and close X above the reachable range.
Follow-ups, none blocking:

- [ ] **Field test the squad edits** at the next practice: change a squad
      from the card while both squads are being tracked (both phones should
      toast within a few seconds and their Line tabs follow); change one
      mid-point (the point keeps its line; the new squad shows from the next
      point); add a late arrival from the dialog. Then delete this item or
      turn what broke into items below.
- [ ] **Score reconciliation.** When both halves have points and disagree,
      the card shows both scores and nothing more. A "copy the other squad's
      score" or per-point comparison would need the two games side by side.
- [ ] **Per-squad breakdown on the stats screen** (who won when the squads
      were re-dealt). The export already has a sheet per squad for one
      scrimmage; the screen shows the two halves together.
- [ ] **Docs-site clip** for the section (docs/DOCS_SITE.md conventions).

### 📈 Game Flow + Connections (shipped in 2.3.0, 2026-09-22)

The Review screen gained a **Game Flow** section (score-margin chart with
runs, lead changes, halftime and timeouts, plus headline lines) and a
**Connections** block (thrower→receiver pairs, list or matrix), also on Event
Roster + Stats and as two extra sheets in the game xlsx export. The same
release made the Review screen's sections collapsible (Game Flow starts
collapsed, remembered per device) and restyled its footer actions, whose
download button now saves the game rather than the team. How it works:
ARCHITECTURE.md § Game Flow (Review screen); design calls and traps:
docs/dev-notes/game-flow.md. Follow-ups, none blocking:

- [ ] **Field-test on a real tournament game.** The chart was built against a
      synthetic full-mode game and the sample data. Things to look at on a
      real one: the `T` markers when both sides call a timeout on the same
      point (they stack above/below, but a busy point may crowd the label);
      a 25+ point game's axis labels (every k-th point is labelled, k = ⌈N/12⌉);
      the matrix on a phone with a 20-player event roster (it scrolls
      sideways; the thrower column is sticky).
- [ ] **Connections per phase / per half.** The event screen follows the scope
      menu (all / phase / one game); a per-half split for a single game would
      need `halftimeAfter` from `buildGameFlow` threaded into
      `buildConnections`.
- [ ] **Game log (text)** in the Export dialog could carry the headline lines (`describeGameFlow`)
      under the log text; today only the screen and the xlsx have them.
- [ ] **Docs-site clip** for the section (docs/DOCS_SITE.md conventions).

### 📤 Export dialog + Google Sheets (shipped to production 2026-09-26, no staging pass)

One dialog behind every Export button: format (Excel / Google Sheets / game
JSON / game log), scope with optional breakdown, stats level, players. See
ARCHITECTURE.md § Statistics Export.

- [x] **Google Cloud setup.** OAuth web client in the Breakside project,
      Sheets API on, `drive.file` scope (Google: no scope verification needed),
      support email help@breakside.pro (a Workspace group). Client id is in
      `auth/config.js`. Tested end to end from localhost on 2026-09-26.
- [x] **Brand verification** passed 2026-09-26: Google's sign-in page shows
      the Breakside name, logo and privacy link (checked from the account
      chooser). No Terms of Service URL is set, so Google shows that phrase
      unlinked; add one if Breakside ever gets terms.
- [ ] **Field-test on iOS Safari**: the consent popup must open from the
      Export tap; also a large all-time workbook, filters and percent
      formats, and re-consent after the hour-long token expires.
- [x] **Review the privacy.html Google Sheets paragraph** (Limited Use
      disclosure) and bump its "Last updated" date. Done 2026-09-26 (1a2bba7):
      Google's sign-in script now loads only once Google Sheets is picked.
- [ ] **Frozen panes in the .xlsx**: the vendored SheetJS build can't write
      them; Google Sheets exports freeze the name columns and header rows.
- [ ] **Connections sheet for multi-game scopes?** Only single-game exports
      carry it today, though the event screen shows Connections.

### 🔑 Password change and reset (merged 2026-09-12)

Design and test recipe: docs/dev-notes/password-change.md.

- [x] Tried with a real account on staging 2026-09-12; works. (If a staging
      reset link ever lands on www instead, add the staging origin to
      Supabase → Authentication → URL Configuration → Redirect URLs.)
- [x] `/app/` redirect targets (in-app Google sign-in, the join page's
      post-join redirect and its *Open Breakside App* link) now point at `/`;
      `tests/unit/noAppPathRedirect.test.mjs` pins it. Merged 2026-09-12
      after the in-app Google sign-in was verified on staging.
- [x] *Change password* link on the landing page's *My Account* modal
      (merged 2026-09-12). Smaller than the app's dialog on purpose: no
      show-passwords toggle, no sign-out-other-devices.
- [ ] Google-only accounts: offer *Set a password* so they can also sign in
      by email? Needs a reauthentication story first, since there is no
      current password to check.

### ✉️ Sign-in mail links (shipped in 2.34.0, 2026-12-29)

Design: ARCHITECTURE.md § Sign-in mail links. The mails themselves:
docs/sign-in-mail-templates.md.

- [x] A link in a confirmation or reset mail opens a page on the site itself
      (`/landing/confirm.html`) and is finished there on the press of a
      button. A real reset link was finished end to end on staging on
      2026-12-29.
- [x] A session in an address is taken only as the answer to a Google
      sign-in started in the same browser, so links from Supabase's own mail
      templates are no longer taken (ARCHITECTURE.md § Coming back from a
      sign-in). Tried with a real Google account on staging on 2026-12-29,
      and it worked: from the landing page, from an invite link, and from the
      app on an iPhone's home screen. The app's own sign-in screen, which
      shows only when a sign-in has failed or the landing page cannot be
      loaded, was tried there up to Google's page and back. The address
      Google's answer comes back to has a query (`/?signin=…`), which the
      Supabase project's Redirect URLs have to accept for every copy of the
      site but the main one.
- [ ] Still to try with a real mail: confirming a new account (asked for
      from the landing page, from the app, and from an invite's join page),
      and a link opened from a phone's mail app, which shows it in a browser
      of its own.
- [ ] The confirm page reads any refusal from the sign-in service, other
      than "too many requests", as a link that is used up. A copy of the
      site with a wrong API key would say "This link can't be used any more"
      about a link that is still good.
- [ ] `landing/join.css` uses nine CSS variables that the join page never
      defines (`--bg-card`, `--bg-dark`, `--bg-hover`, three `--accent-*`
      and three `--text-*`; the last three exist only in the app's
      `css/tokens.css`, which that page does not load). Seen while building
      this, not changed by it.

### Replay viewer — follow-ups (docs/replay-viewer-plan.md; steps 1–8 + share viewer shipped 2026-09-05)

Deliberately left out of editing v1 / the share-viewer port:

- **Endzone ↔ goal**: moving a spot into or out of the attacking endzone
  leaves `score_flag` alone. A goal change moves the score, `point.winner`
  and the point boundary, so if wanted it belongs in a confirm that routes
  through the score-attribution flow — not `pbpPossession.amendEvent`.
- **Insert / delete events** (undo-stack and possession-boundary
  implications); editing the opponent's plays.
- **Edit a point's roster from the log** (next phase, 2026-09-07): tapping a
  "Point N roster: …" line on the signed-in Review screen should open the
  substitute-player dialog (the roster-change one, not the injury sub) to
  change who played that point — re-keying that point's stats and
  membership, not just the label.
- **Assist** is not editable from the sheet (only thrower / receiver /
  defender / puller).
- **Undo of an amendment**: the `eventAmended` bus payload carries
  `previousEvent`, nothing consumes it yet.
- **Sliding-panel split** for the Log tab (like the All tab), with the
  field auto-rotating as its panel shrinks (plan Decision 10).
- **Commentator**: v1 shipped as the browser-voice narrator (branch
  `replay-narrator`, `playByPlay/replayNarrator.js`; ARCHITECTURE.md §
  Replay viewer); it is the live-game narration spectators asked for in
  [#33](https://github.com/davedotluebke/breakside/issues/33) (closed). Voice
  and style quality is tracked as
  [#44](https://github.com/davedotluebke/breakside/issues/44), which points
  at the September mockups on branch `tts-narration-mockup`. The ⚙ beside
  the 🔊 picks the voice (male / female / robot) and the detail level
  (play-by-play / game events / score only). Follow-ups: a server voice (Polly
  generative, compared in `mockups/commentator/`) behind a share-hash-keyed
  endpoint with clip caching, swapping only `speak()`; an LLM rewrite using
  `saidSoFar` if the rule-based phrasing proves too flat; verify on an iPhone
  that a stored-on toggle resumes speaking after the first tap (the parked
  utterance path) and what happens to speech when the screen locks.
- **Share viewer**: the sticky stage + card highlighting were preview-tested
  only, not on a phone; the card headers are deliberately not seekable (a
  tap toggles the card). A "jump to now" nudge when a parent scrolls up
  during a live game may be wanted.


### Code-review follow-ups (see the June 2026 code review report §8, archived in breakside-ops)

The 2026-06/07 whole-codebase review program (A1…F5) is **complete**; everything still
open from it lives in **the June 2026 code review report §8** (archived in the private breakside-ops repo) (the G1–G11
punch list) — that section is the single source of truth for review follow-up work, so
cleanup items are no longer scattered across this file's sections. Status snapshot
(2026-07-19 session):

- **MERGED 2026-07-19:** **G3** backend suite green (231/0 fresh-worktree, deterministic),
  **G2** CORS-on-500s + version-backup degrade + startup writability check, **G4**
  authFetch 401-retry (+ proxy-image auth fix), **G6** game-log renderers unified
  (`utils/gameLogRenderer.js`), **G11.6** console sweep, and the
  **`point.startTimestamp`-at-score-time fix** (updateScore no longer stamps score time
  as the point start). **G2/G3 went live on EC2 2026-07-19** — `git pull` + restart done,
  service healthy, startup writability probe logged no unwritable-dir errors.
- **G7 MERGED 2026-07-19** (branch `g7-e2e-ports`): e2e ports derive per worktree (no more
  3099/8100 singleton), and the multi-coach/sleep-wake flake was root-caused — specs raced
  the offline-first first game sync (controller endpoints 404 until it lands) and slept fixed
  margins against server-side staleness; both fixed test-side (`tests/helpers/controllerApi.ts`).
  Measured: 4/64 failures before → 0/64 after (retries=0, repeat-each=8). The suite's
  `retries: 2` can likely drop after a burn-in period. Known coverage gap: the
  `visibilitychange` wake handler is still not exercised (see 04's header; overlaps G11.1).
- **FIXED 2026-07-19 — staging `/join/{code}` (G11.5).** Root cause was the **S3 website
  config**, not CloudFront: prod's bucket had `ErrorDocument: index.html` (SPA fallback),
  staging's lacked it. Dave applied `put-bucket-website` on `staging.breakside.pro`
  (IndexDocument + ErrorDocument both `index.html`) and invalidated `/join/*` on
  the staging distribution. Verified: `get-bucket-website` shows the config, and
  `staging.breakside.pro/join/<code>` now serves the app's `index.html` byte-identical to
  prod (both via S3's ErrorDocument mechanism, which returns HTTP 404 with the SPA body —
  prod has always worked this way).
- **✅ DONE 2026-07-19 — prod stats spot-check (G8).** Dave pulled a prod snapshot to
  `.dev-data/prod-snapshot/` (gitignored; deleted 2026-09-27 — a laptop copy of
  production data ages out like any other snapshot, see the backup runbook in
  breakside-ops) and the old-vs-new replay ran
  against all three teams: **Team A and Team B match exactly** (0 per-player
  diffs, 0 unresolved); **Team C's 23/24 per-player diffs are the id-keying fix
  working** — a mid-tournament mass rename on 2026-07-12 (jersey-number prefixes) split
  every player across two name buckets; id-keying reunites them, all diffs gains, team
  totals identical. Also answered: the write-migration was never run on prod (no
  `playerIds` anywhere) and isn't needed — frontend era resolvers are the stats path.
  Full findings + script caveats in the archived code review report §G8 (breakside-ops).
- **Verified clean (G8):** prod + staging S3 buckets contain no stray `.claude/` /
  `.vscode/` / `.worktrees/` objects (checked 2026-07-19).
- **G11.1–.2 exercised locally 2026-07-19** (two-tab multi-coach via
  `?testMode=true&testUserId=<id>` against a dev backend seeded with the real Nov-2025
  Team D vs Team E game). **Verified good:** injury-sub undo restores `point.players`
  verbatim + removes the sub event + no O/D surface flip (real id-era game); Line-tab Undo
  does a clean score-revert + empty-point back-out; role gating/View Only for the roleless
  coach; roles-expire takeover; the startTimestamp fix live on real data. **Bugs found —
  each deserves a focused session:**
  1. ✅ **FIXED 2026-07-19 (branch `fix-handoff-toast`) — handoff toasts + the real root
     cause.** Deep-dive rewrote the original diagnosis: `authFetch` never sent
     `X-Test-User-Id` (bearer-only, and the bearer is null in test mode), so EVERY
     test-mode page's requests were attributed to the backend's DEFAULT test user —
     `?testUserId=<other>` pages silently acted as the wrong user. The "false 'You are
     now Active Coach'" was a self-claim by the holder's own identity (role never moved,
     original `claimedAt` — there was never a reversal), and the e2e holder page pinged
     as the wrong user so `hasPendingHandoffForMe` stayed false (no prompt). Shipped:
     (a) `authFetchLogic` `getExtraHeaders` dep forwards the test header (test-mode only,
     prod rejects it); (b) the `handoffResolved` boolean latch → keyed
     `lastResolvedHandoffKey` (a new request always prompts — the old latch could
     suppress it for its whole lifetime); (c) **role-loss toasts**: losing a role you
     didn't give away now shows "<coach> took over <role>" (level-based transition
     detection, deduped; release/accept suppress their own); (d) throttled-tab expiry
     guard (no late auto-accept POST for an already-resolved handoff, honest "already
     resolved" toast on a 400). Pinned by a new e2e test (scenarios/03: prompt → deny →
     re-prompt → accept → external-takeover toast); suites 21/21 e2e, 74/74 unit.
  2. ✅ **FIXED 2026-07-19** (branch `claude/clever-lewin-617873`) — **Id-era
     `pendingNextLine` soft-locked Start Point.** Every place that compared stored
     line/point entries to roster names now routes through F2's era resolver:
     Line-panel checkbox render + On Deck projection (`membership.onList`), the
     Next Line header, `checkPanelGenderRatio`, the injury-sub modal render AND
     `confirmSubstitution`'s in/out diff (a raw diff on an id-era point counted the
     whole line as everyone-out/everyone-in; staying entries now keep their stored
     form, per the applyLineupCorrection convention). Re-verified live on the real
     Team-E game via dev backend: boxes render checked, header shows names, Start
     Point starts point 14 with id-era players preserved, sub in/out diff exact,
     sub-undo still restores `point.players` verbatim, O/D toggle no longer wipes
     the line. e2e spec 07 green (20/20 suite, retries as configured).
  3. ✅ **FIXED 2026-07-19** (same branch) — **Id-era display gaps:** game-log
     "Point N roster:" lines resolve to names via a new `resolvePlayerName` option
     on `buildGameLogText` (renderer stays a pure leaf; summarizeGame +
     renderGameSummaryEventLog pass `buildPointPlayerLookup` resolution — unit
     tests pin it), and the Next Line header resolves via the same lookup.
     The related `updateScore`/`revertPointScore` seam (raw-name matching for
     the legacy live counters — symmetric no-ops on id-era games) got its
     paired-migration session 2026-07-19 (branch `claude/reverent-hellman-c773a7`):
     both sides now match via `buildPointMembership` (extracted to pure
     `game/pointStats.js`, unit-tested), and each newly-scored point is stamped
     `playerStatsCounted` (serialized) so undo picks the matching that did the
     incrementing — unmarked pre-fix points revert by raw name, keeping undo on
     reopened id-era games a harmless no-op no matter how far back it chains.
     Historical id-era points keep their gap in the legacy counters by design
     (no backfill): event-derived stats (utils/eventStats.js) are the accurate
     path and already resolve ids.
  4. ✅ **FIXED 2026-07-19** (branch `worktree-zombie-point-normalizer`) —
     **Zombie point in real data.** Ground truth differed from the original
     note: the live zombie was Team-E's **point 1** (winner `""`,
     `startTimestamp` running since Nov 2025, totalPointTime 0) — point 13
     only carries a *static* 45-min banked `totalPointTime` (start==end
     score-time stamps, the old updateScore bug). All four Nov-2025 games
     had zombie markers (13/8/15/14 repaired). `deserializePointsFromServer`
     now runs `normalizePointTimers` (`store/pointTimerNormalizer.js`, pure
     leaf, unit-tested): a running `startTimestamp` is nulled when the point
     is concluded (winner/endTimestamp), a later point exists, or the marker
     is >12h from now in either direction; a genuinely live last point
     survives mid-game reloads and cloud refreshes untouched. Stale segments
     are dropped, never banked. Verified live on the real Team-E game via dev
     backend: Game-time column shows banked minutes (not ~352,7xx), and the
     repaired state syncs back to the store (self-healing). Legacy *static*
     `totalPointTime` inflation (that 45-min point 13) is left as-is by
     design — the true duration is unknowable. Unit 95/95, e2e 20/21+flaky
     pass (flaky spec clean in isolation).

### ES-module migration follow-ups (from task E1, 2026-07-03)

The frontend is now native ES modules (branch `es-modules`). Cleanups the
migration surfaced but deliberately did not do (behavior-preserving rule):

- [x] **Consolidate authFetch onto the 401-retry variant.** auth/auth.js's
      401-refresh-retry `authFetch` had been dead code since store/sync.js's
      simpler same-named global overwrote it at load time; the migration
      deleted the dead copy to preserve runtime behavior. The retry logic was
      the better implementation (B2 work) — port it into `store/sync.js`'s
      `authFetch` deliberately, with the test-mode guard intact.
      *Done (G4, branch `g4-authfetch-retry`): retry ported into
      `store/sync.js` via new pure `store/authFetchLogic.js` (single-flight
      refresh, retry-once, test-mode untouched; 14 unit tests). Also fixed
      `teamSettings.js` proxy-image raw fetch that sent no auth.*
- [x] **Delete dead code found during conversion** *(done — F2 deleted
      `updateGameSummaryRosterDisplay` + `utils/statistics.js`; the F3 cleanup
      sweep (merged 2026-07-19) deleted the remaining caller-less shims:
      `selectTeam`, `populateCloudGames`, `deleteCloudGame`, `importCloudGame`,
      `triggerManualSync`, `pullDataFromCloud`, `removeGameStatsFromRoster`,
      etc. — only historical comments reference them now)*.
- [x] **Countdown timer display**: `game/pointManagement.js`'s
      `updateTimerDisplay(seconds)` (targeting `#timerDisplay`) had been
      shadowed by `game/gameTimer.js`'s zero-arg version since gameTimer was
      introduced — its countdown ticks never updated `#timerDisplay`.
      *(Fixed on `game-events`, 2026-07-04: the countdown owns its own
      renderer now — MM:SS with the timer-normal/warning/danger colors,
      holds 00:00 in red at expiry, anchored below `#panel-header` so it
      doesn't cover the point chip, hidden when the setting is 0.)*

### Backend test suite — ✅ GREEN (G3, merged 2026-07-19)

Fixed on branch `g3-green-tests`: test paths updated to `/api/...`; the real bug was
test_api's fixture writing to the repo's **real `data/` dir** and leaking
`dependency_overrides` into later modules (that's what broke test_auth in full runs) —
all modules now use isolated tmp data dirs and restore what they patch; the suite leaves
zero files in `data/`. `test_existing_data.py` auto-skips where real data is absent
(worktrees). Narration live-LLM scenarios are **opt-in** (`NARRATION_LIVE_TESTS=1`,
marker `live_llm`) so the default run is deterministic: **fresh worktree = 231 passed /
49 skipped in ~5s**.

Remaining:
- [x] **Main-worktree `data/` cleanup** *(done 2026-07-19: purged the 7 junk
      test-game dirs plus 142 fixture teams, 118 fixture players, 134 test
      memberships, 1 share, 2 expired invites; all four indexes rebuilt.
      `test_existing_data.py` 24/24 on main and the full backend suite now
      leaves zero files in `data/`. Hazard: worktrees on pre-G3 commits still
      write fixtures into the real `data/` if backend pytest runs there —
      rebase such worktrees onto main before running backend tests.)*
- [x] Two narration scenarios (`013_hammer_sky_combo`, `019_nickname_recognition`)
      scored **F1 0.0** in the last live run *(root-caused + fixed 2026-07-19 on
      `g5-narration-fix` — unrelated to the G5 socket outage: 013 failed
      deterministically because the slow pass split "…to Ella, Ella skies…for the
      score" into two throws (the real one + a bogus Ella→Ella self-throw carrying
      sky+score); 019 ("Acer hits Hammer…") failed stochastically on the
      nickname-vs-jargon collision. Two targeted prompt rules added in
      `breakside_server/narration.py`: catch clauses modify the SAME throw / never
      thrower==receiver, and words in player positions are player references. 013+019
      pass twice consecutively; full-corpus regression run green 2026-07-19 — 20
      passed / 0 failed / 5 skipped (the audio-less hand-record scenarios).)*

### Multi-user rollout — final items

The multi-user push is mostly done. A few items linger:

- [x] ~~PWA: Join game via URL (`/view/{game-hash}`)~~ **Shipped 2026-07-23
      (branch `share-links`) as the full share-link flow:** Share Game dialog
      (in-game hamburger + game-summary button) mints `/view/{hash}` links
      (expiry 1 day–6 months, revocable, auto-copy); `/view/{hash}` resolves on
      every origin (S3-fallback shim on www/staging, FastAPI 302 on api) into
      the standalone viewer's new **share mode**. See ARCHITECTURE.md § Share
      Links. *Server-side pieces need the EC2 restart on deploy.*
- [x] **Viewer: Show live score and play-by-play** — share mode polls a cheap
      change stamp (`/api/share/{hash}/poll`, mtime-based) every 3s and
      refetches the full game only on change; LIVE/In progress/Final badge
      (LIVE requires activity within 30 min); polling pauses when the tab is
      hidden; mid-view expiry keeps the last state under an "expired" banner.
      (The pre-existing browse viewer had been dead for anonymous visitors
      since auth hardening — every endpoint it fetched required auth.)
- [x] **Landing page: List recent public games** — "Happening on Breakside"
      section fed by `GET /api/public/games`. Listing is a per-share opt-in
      (`listed=true`, the dialog's "List publicly" checkbox) — a share link
      alone never lists the game. Hero "Watch Live Games" button retargets to
      the section while it's populated (its old `/viewer/` target is
      anonymous-empty). **Disabled 2026-09-07** (defacement vector; see
      Backlog, "Public game listing, admin-only"). Code kept, switched off at
      the API (`BREAKSIDE_PUBLIC_LISTING`, default off), in the dialog, and
      on the landing page.
- [x] **"Clear pending" in connection info** — the Online/About toast now shows
      "N pending updates waiting to sync" with a View / Clear… button opening
      the existing pending-sync dialog (reachable mid-game, unlike the
      teams-screen badge). Same branch (`share-links`).
- [ ] Share-flow follow-ups (deliberately deferred): ~~QR code in the Share
      dialog~~ (shipped in 2.2.0, `qr-codes`); central share-link
      management outside the dialog (Team Settings list of all team shares);
      viewer polish (fade transition on score change).
- [ ] **Live weather on a game** (parent request from the first live-viewer
      use, CUDO tournament 2026-11-14): show current conditions (temperature,
      wind, precipitation) to spectators while a game is live, and save them
      with the game so Review and the share link show what it was played in.
      Not a tweak: a game has no location today, so this needs (1) a location
      on the game or its event (coach's device geolocation at game start, or
      a field/venue on the event), (2) a weather provider fetched by the
      backend, not by each spectator, (3) a new field on the game plus an
      entry in the public share allowlist (`routers/shares.py`), and (4)
      display in the guest view and Review. Decide first whether one
      snapshot at game start is enough or conditions are sampled through
      the game (wind is the one that changes how a game plays). Location is
      personal data on a public link; store conditions, not coordinates.
      Tracked as [#32](https://github.com/davedotluebke/breakside/issues/32).
- [ ] Other requests from the same feedback, deliberately not built with the
      sticky score bar / log-follow tweaks (branch `viewer-tweaks`): a
      newest-first order for the Game Log, and a pin/unpin option for the
      sticky bar. Wait for a second request. Tracked as
      [#31](https://github.com/davedotluebke/breakside/issues/31). The rest
      of that feedback (spoken play-by-play, richer status and game details
      in the score bar, notifications, a glossary, tournament-level ideas)
      is filed as issues
      [#33](https://github.com/davedotluebke/breakside/issues/33) to
      [#43](https://github.com/davedotluebke/breakside/issues/43).

### Multi-user rollout — completed (historical)

<details>
<summary>Phase 5: optimizations</summary>

- [x] API poll endpoint with version check (avoid fetching unchanged data)
- [x] Role-based polling intervals (Active Coach: push-only, Viewer: 5s)
- [x] Server-side version tracking for optimized polling
- [x] Conflict notification toast: "Game updated by another coach"
- [x] API: `GET /api/teams/{team_id}/active-game`
- [x] Auto-join prompt when another coach starts/resumes a game

</details>

<details>
<summary>Phase 7: viewer experience</summary>

- [x] PWA: Read-only mode for Viewers (hide event buttons, "Spectating" badge, live updates)

</details>

### Offline reliability, and account-free solo use

Both items below came out of the 2026-08-16 audit in
**[docs/offline-no-account-audit.md](docs/offline-no-account-audit.md)** — which
was prompted by a docs draft claiming "you can use Breakside without an account".
That claim is false today, and checking it turned up several things that hurt
*signed-in* offline users too. The audit has the full evidence (code refs plus a
browser test against a local dev server); this is the actionable summary.

The two are separable — the first is bug-fixing, the second is a feature — but
items 1a and 1b below are prerequisites for the second either way.

#### 1. Make offline (with an account) as reliable as practical

README currently promises "Full functionality without internet connection" and
"Works fully offline, syncs when connected" (lines 96, 190). The sync layer
mostly earns that; the app *shell* does not. Four problems, roughly by severity:

- [x] **1a. Sign Out silently destroys unsynced local data.** ***(DONE 2026-08-16,
      branch `claude/breakside-offline-audit-8ux2js`.*** `handleSignOut()` now goes
      through a new `confirmSignOutWithPending()` in `teams/syncStatusUI.js`: with
      nothing pending it's unchanged (no new nagging); with items pending **and
      online** it drains the queue first — `processSyncQueue()` attempts every item
      once before returning, so the count immediately after is an honest "what's
      genuinely stuck" — and signs out silently if that clears it; only if changes
      are *still* stranded does it `confirm()`, naming the count and saying plainly
      they'll be erased, with a reason tailored to online ("check View / Clear… for
      why") vs offline ("reconnecting first would let them sync"). Cancel restores
      the button and touches nothing. `clearLocalData()` (`auth/auth.js`) now
      snapshots to `breakside_signout_backup` before wiping — best-effort,
      never throws, drops the prior backup before writing so two snapshots can't
      stack against the quota — and its five keys moved into one `LOCAL_DATA_KEYS`
      list so the backup can't drift from the removals. Verified in a browser
      across four cases (offline+pending cancel/accept, online+pending, empty
      queue); suites green: 198 unit, 21 e2e. **Follow-up left open:** there is no
      restore *UI* — recovery is currently by hand from devtools. Worth adding an
      offer-to-restore at sign-in if this ever fires in the wild.)*

      <details><summary>Original problem statement</summary>

      `handleSignOut()`
      (`teams/syncStatusUI.js:165`) → `signOut()` → `clearLocalData()`
      (`auth/auth.js:368`) removes `teamsData`, `breakside_sync_queue`, and the
      three `breakside_local_*` keys — **with no confirmation dialog and no
      `getPendingSyncCount()` check**. A coach who recorded a tournament with no
      signal and then taps Sign Out loses the games *and* the queue that would
      have uploaded them. The wipe exists for a good reason (don't leak one
      account's data to the next), so the fix isn't to delete it:
      *Suggested:* block on a confirm when `getPendingSyncCount() > 0`, naming
      what's at stake ("3 games haven't synced yet — signing out will discard
      them"), with a "Sync now, then sign out" primary action. Consider stashing
      the wiped payload under a timestamped `breakside_signout_backup_*` key for
      one session as a safety net. Small, self-contained, worth doing on its own.

      </details>

- [x] **1b. The Supabase CDN is a single point of failure for offline launches.**
      ***(DONE 2026-08-16, same branch.*** supabase-js v2.112.3 is now vendored at
      `vendor/supabase-js.min.js` — the package's own `jsdelivr` entry point
      (`dist/umd/supabase.js`), byte-identical to what the CDN served, so this
      pins rather than upgrades. All three consumers switched:
      `index.html`, `landing/index.html`, `landing/join.html`. `vendor/` is not in
      `scripts/deploy-excludes.txt`, so it ships with both deploys, and being
      same-origin it now lands in the service-worker cache like any other asset.
      The file's header carries provenance, the `npm pack` update recipe, and a
      "do not revert to the CDN" note with the reason. Verified in a browser with
      `cdn.jsdelivr.net` hard-blocked: `window.supabase` present on all three
      pages, zero jsdelivr requests, and — the actual payoff — **a device with a
      session and local data now stays in the app instead of being bounced to
      `/landing/`** (`isAuthenticated() === true` with both the CDN and
      `supabase.co` unreachable). That was the §4 failure mode.)*

      <details><summary>Original problem statement</summary>
      `index.html:141` loads supabase-js from `cdn.jsdelivr.net`, and
      `service-worker.js:67` caches only *same-origin* responses with
      `networkResponse.ok` — so that script is **never** in the SW cache (an
      opaque cross-origin response has `ok === false` regardless). If it fails to
      load, `initializeAuth()` bails at `auth/auth.js:47`, `isAuthenticated()`
      returns false, and `main.js:356` redirects to `/landing/` — *regardless of
      what's in localStorage*. Verified in the audit: a device seeded with a team
      and a pending queue still got bounced, data intact but unreachable. The only
      thing preventing this in the wild is the browser HTTP cache holding the CDN
      script (the SW uses a plain `fetch` for cross-origin, so the HTTP cache
      still applies) — a finite, unverified, evictable window.
      *Suggested:* vendor supabase-js next to `vendor/xlsx.mini.min.js` so it's
      same-origin and SW-cacheable. Small change, removes the whole failure mode,
      and makes the README claim true. Pin the version and note the update
      procedure alongside it.

      </details>

- [x] **1c. Nothing requests persistent storage.** ***(DONE 2026-08-16, same
      branch.*** `requestPersistentStorage()` in `store/storage.js`, called from
      `saveAllTeamsData()` — so it fires on the **first real data write**, not at
      load: browsers weigh site engagement when deciding (Firefox prompts
      outright), so asking at the moment the user first has something to lose both
      scores better and reads better. Once per session, no-ops when already
      persisted, never throws — a failed request must not disturb a save. The
      Online/About toast now also reports the tier ("Storage: durable" vs
      "Storage: best-effort (may be evicted)"), which is the diagnostic you want
      when someone says their data vanished. Verified in a browser: not requested
      on load, requested exactly once on the first team creation, not re-requested
      on later writes, and the toast reflects the real state. Headless Chromium
      denies the grant, which the log reports honestly rather than glossing.)*

      <details><summary>Original problem statement</summary>

      No `navigator.storage.persist()`
      call exists anywhere in the codebase, so all local data is best-effort and
      evictable — and on iOS Safari a non-installed PWA's storage is subject to
      ITP's 7-day eviction. This is the quiet one: it costs nothing until a coach
      opens the app after a two-week gap and finds an empty roster.
      *Suggested:* call `navigator.storage.persist()` on first data write (not on
      load — the prompt lands better once the user has something to lose), and
      surface `navigator.storage.persisted()` in the Online/About toast so the
      state is diagnosable. Trivial to add.

      </details>

- [x] **1d. The manual update button can reload mid-game.** ***(DONE 2026-08-16,
      same branch.*** `forceAppUpdate()` (`main.js`) now consults the same
      `isReloadUnsafe()` the automatic path uses, and raises a confirm rather than
      reloading silently. **Note the wording deliberately does not promise an
      automatic later install:** `__breaksideUpdatePending` is set by the
      automatic deferral but **read nowhere**, so nothing re-tries the reload when
      the game ends — the honest promise is "applied next time you open the app",
      which is true because the new worker has already claimed the clients.
      (Wiring that flag up to actually re-try on game end is a possible follow-up;
      it isn't a correctness gap, just an unused signal.))*

      <details><summary>Original problem statement</summary>

      The *automatic*
      service-worker reload is correctly gated on `isReloadUnsafe()`
      (`main.js:190`), which defers while a game is on screen or narration is
      recording. `forceAppUpdate()` (`main.js:268`), reached from About →
      "Update Now", has **no such guard**, and `confirmAppUpdate()`
      (`syncStatusUI.js:250`) deliberately skips confirmation. Committed events
      survive (game state is persisted on every change — 53 `saveAllTeamsData()`
      call sites), but in-memory uncommitted point state doesn't.
      *Suggested:* have `forceAppUpdate()` consult `isReloadUnsafe()` and, when
      unsafe, warn rather than silently reload — the automatic path's deferral
      logic and `window.__breaksideUpdatePending` already exist to build on.

      </details>

  **All four of 1a–1d are now done**, with the guards covered by a new e2e spec
  (`tests/scenarios/12-data-loss-guards.spec.ts`, 6 tests) — both failure modes
  are "no prompt appeared", which looks like success until someone loses a
  tournament, so they're worth pinning. Suites: 27 e2e, 198 unit, 339 backend.

  **1e — service-worker precache (done 2026-08-17, branch `polling-opt`).**
  Field-testing 1b/§4 on a phone showed offline launch still failing: stuck
  splash, broken logo. Vendoring supabase-js removed the CDN dependency but the
  worker had *no precache*, so offline only worked if you happened to have
  fetched every asset online since the last deploy — and each deploy wipes the
  previous cache. The app shell is now precached from a manifest generated at
  deploy time by `increment-version.py stamp` (same exclude list as the S3 sync,
  so it can't list an unshipped file or rot as modules are added). Pinned by
  `breakside_server/test_precache_manifest.py`, including that every module
  `main.js` imports is in the manifest.

  **1f — offline team list (done 2026-08-17, same branch).** Closes the
  *signed-in* half of §2. `populateCloudTeamsAndGames()` falls back to
  `buildLocalTeamData(teams)` (`store/localTeamView.js`) when the server is
  unreachable, translating stored teams/games into the shape the existing
  renderer already reads rather than growing a second renderer that would
  drift. A banner says the list is local. `activeCoaches` is empty and events
  aren't grouped — neither is knowable offline. Pinned by
  `tests/scenarios/13-offline-team-list.spec.ts`, which goes genuinely offline
  and also checks the fallback doesn't latch once the server answers again.

  **1g to 1k and the team card order below were merged and shipped in 2.33.0
  on 2026-12-26** (frontend live; the backend deploy for the last backend
  commit of the merge is the maintainer's to run).

  **1g — fonts and icons vendored (done 2026-12-03, branch
  `claude/affectionate-mccarthy-f2ysxs`).** 1b's lesson, applied to the rest of
  the shell: Font Awesome still came from cdnjs and Poppins / JetBrains Mono
  from Google Fonts, and the worker caches only same-origin responses. Offline
  with a cold browser cache, every icon-only button (menu, mic, undo) went blank
  and text fell back to the system font; the 2026-11-07 blank mic/hamburger on
  staging was this. Now `vendor/fontawesome/` (5.15.3, byte-identical to cdnjs,
  woff2 only) and `vendor/fonts/` (Google's own files, latin + latin-ext,
  generated by `scripts/vendor-fonts.py`), so they are in the precache
  (+0.35 MB). `test_precache_manifest.py` now fails if `index.html` or a shell
  stylesheet loads from another origin, or a font it names is not precached.
  Checked in Chromium: with every non-localhost request blocked, main showed
  10 of 10 icons blank, the branch none, and its render is byte-identical to
  main online; a deploy-stamped worker served the fonts with the server
  killed. Not yet seen on a phone. The CloudFront CSP function drops cdnjs
  (report-only; publishing it is an ops step). The landing, docs and privacy
  pages still use Google Fonts (Space Grotesk); they need the network to sign
  in anyway, so they were left.

  **1h — games open offline (done 2026-12-03, same branch).** Phone test of
  1g: the offline list (1f) showed this device's games, but tapping any of
  them alerted "Failed to resume game: Cannot load game: Offline".
  `loadGameFromCloud()` (`store/sync.js`) checked only the pending-sync cache,
  which empties once a game uploads, and then the server. It now falls back to
  the copy in the saved teams when the server can't be reached, offline or a
  request that gets no answer. An HTTP error still throws, and online the
  server's copy still wins. Join, Review and scrimmage Track all load through
  it. (The stats screens do too, but offline their game lists come from
  `listServerGames()`, which then has only unsynced games; not addressed.)
  Pinned by two tests in
  `tests/scenarios/13-offline-team-list.spec.ts`: rejoin a synced game offline,
  record a point, reconnect, see it on the server; review a synced finished
  game offline.

  **1i — diverged copies keep the newest play (done 2026-12-22, same branch;
  backend change, deploy the backend before or with the frontend).** 1h's
  caveat: a game resumed offline synced back whole, last write wins, over
  anything recorded elsewhere meanwhile. Maintainer's rule: keep the copy
  with the most recently recorded play, back up the other, report the
  conflict. A device now sends the server's play token its copy grew from
  (`X-Base-Play`). When the server has moved on since, it keeps the newer
  play, writes a losing copy that held play of its own to
  `games/<id>/conflicts/` (apart from version pruning; newest 100 kept)
  and says so; the device shows a
  warning toast and, when it lost, takes over the server's copy. Undo and
  ordinary recording are continuations and unaffected; old clients keep
  last-write-wins. Design and limits: ARCHITECTURE.md § Diverged game copies.
  Restoring from `conflicts/` is by hand for now; the device keeps the
  reports in `breakside_sync_conflicts` but there is no screen for them yet.
  Tests: `breakside_server/test_game_conflict.py` (27), e2e spec 13 (both
  ways round). Seen working on a phone and a laptop 2026-12-26.

  **1j — two copies of one account follow each other (done 2026-12-26, same
  branch; small backend change for the warning, the rest is the client).**
  Phone-test feedback on 1i. (a) The "open on another device" warning came
  back over and over: it re-armed each time the other copy dropped off for a
  few seconds (airplane mode, a tab in the background) and fired again when
  it returned. It is now once per other copy: the ping names the account's
  other live copies by opaque token (`otherInstances`) and the client
  remembers which it has announced (`utils/otherCopies.js`). (b) A copy
  learned of the other's play only when it next recorded something itself,
  by which time the two had diverged and one side's play went to a backup.
  Two copies of one account both hold the Active Coach role, and the Active
  Coach never pulled play. Now a copy that holds nothing unsynced takes the
  other's play as it lands and says "This game was updated on another
  device", on any tab; what it records next builds on it, so two copies
  that are both online no longer conflict at all. A copy that does hold
  unsynced play keeps it and the 1i rule decides. Two older faults turned
  up on the way and are fixed with it: waking a phone could pull the
  server's older copy over play still on its way up, and a save made while
  an earlier sync of the same game was in flight was dropped from the queue
  unsent. Design: ARCHITECTURE.md § Diverged game copies (Play mark,
  Following the other copy, Wake, The queue keeps the newest snapshot).
  Tests: e2e spec 13 (five more) and spec 11 (warn once),
  `tests/unit/playMark.test.mjs`, `tests/unit/otherCopies.test.mjs`,
  `breakside_server/test_controller.py`. Seen working on two phones
  2026-12-26.

  **1k — two copies of one account and the roles (done 2026-12-26, same
  branch; client only).** Phone-test feedback on 1j: with one account in a
  game on two phones, both showed "No coach has claimed a role. Tap a role
  to claim it." Cause: Leave Game on either phone released the account's
  roles, which are shared by both copies, and the server holds off
  re-assigning after a release for a minute. Nothing was blocked, and with
  one account the role buttons are not even on screen. Now: a copy that is
  not alone leaves without releasing; the warning is only raised while
  roles are in play (a second coach seen, or the buttons turned on from the
  menu), which also stops it for a coach alone who leaves a game and comes
  straight back; and the open-twice toast gained the line "To assign
  play-by-play and line-calling roles, create a separate coach account at
  breakside.pro." and is shown again when a role button is tapped from one
  of two copies (a tap that would only release the role for both is not
  carried out). Design: ARCHITECTURE.md § The solo-coach ping backoff, "Two
  copies of one account share its roles". Tests: e2e spec 03 (six, § one account on two
  devices), spec 11. Not yet seen on a phone.

  **Team card order (done 2026-12-22, same branch).** Phone-test feedback: the
  Scrimmages group now leads each team card, and events and loose games
  follow newest first as before. It starts collapsed when anything listed
  below it is newer (`yieldsToNewer`, `store/teamListGroups.js`), so a newer
  game isn't pushed down the screen by an open group of older scrimmages.

- [ ] **Games this device never opened are invisible offline.** The offline
      list is built from the saved teams, so a team whose games were only ever
      viewed elsewhere shows "0 games" (CUDO Fall 2026 in the 1h phone test),
      and events don't group (they live only on the server). Options:
      (a) remember the last online list (metadata only, small) and draw that
      offline, marking games not on this device; (b) also keep full copies of
      some games automatically (in-progress, the current event's). Needs a
      decision.
      *Sizing (2026-12-22), for (b):* version backups exist only on the
      server; a device holds one copy of a synced game. A game's size is its
      play-by-play: about 15 K characters in Simple mode, 110 K Full PBP,
      150 K Field mode (28 points; ARCHITECTURE.md § Full Game Sync). Against
      localStorage's ~5 MB per site, rewritten whole on every save, that is
      30-40 Full-PBP games, so "every game" does not fit there. Gzipped the
      same games are 1.5 / 11 / 19 KB, and IndexedDB allows hundreds of MB,
      so latest-state copies of every game of the coach's teams would fit
      easily in IndexedDB. Suggested shape: (a), plus latest-state copies in
      IndexedDB, fetched in the background only when a game's play token
      (`X-Game-Play`, from 1i) has changed. Heavy users' `teamsData` is
      itself a latent quota risk and worth watching.

- [ ] **Two open tabs of the app overwrite each other's waiting changes.**
      Each page reads the sync queue from the device once, when it starts, and
      writes its own whole list back at every change (`saveSyncQueue()`,
      `store/sync.js`). What one tab recorded is gone from the device as soon
      as the other tab saves, and is lost if the first tab is closed before it
      has sent it. Sign Out looks for such changes before it erases anything
      (`waitingElsewhere()`, `auth/deviceData.js`); nothing else does. A page
      could keep the stored entries it does not know when it saves; the care it
      needs is that an entry another tab has just sent does not come back.

- [ ] **A player whom another coach took off comes back.** A refresh adds
      players to a device's roster and never takes one off (`syncUserTeams()`,
      `store/sync.js`). So a second coach's device goes on showing the player,
      and its next change to the team puts them back on the stored roster, for
      everybody. A refresh could take off whoever is no longer in the stored
      team's `playerIds`, provided the answer cannot be from before a change
      made on this device (`answerMayPredateChange()`). Go by the team's
      `playerIds`, not by the answer that lists its players: that one leaves
      out a player whose own record has not arrived yet. A player added here
      whose upload was refused must not vanish either. And not before every
      coach's app has the refresh that leaves a waiting change alone: an older
      one can still store a team that is a player short. Today the next change
      from another device puts that player back; a refresh that takes players
      off would drop them there as well.

- [ ] **Times from the server carry no time zone.** The server writes them with
      `datetime.now().isoformat()` (`storage/entity_store.py`), and the app
      reads them as local ones (`new Date(...)` in `syncUserTeams()`). East of
      the server they look older than they are: what another coach changed on a
      player, or in a team's settings, is not taken over by a device that
      changed the same one within the hours of the difference, and its next
      change then writes over it. (West of the server they look newer, which a
      refresh allows for.) The repair has two halves: times with a zone from
      the server, and the old ones read as being in the server's zone.

- [ ] **A player added during a game can take another coach's off the team.**
      During a game the teams are refreshed only on the teams screen and at the
      start of the app (`autoSyncOnce()` and `pollRosterOnce()` rest), and an
      upload stores the whole team. When two coaches each add somebody while a
      game is on, the stored team has only the one who was added last, until
      the next change from the other device brings theirs back. A change made without a connection, or right after a
      game, can do the same. The upload could ask for the stored team first and
      keep whoever is on it and was not taken off here (`takenOffHere`,
      `store/sync.js`). A line made during a game stays on the device for this
      reason (`storeLines()`, `teams/rosterManagement.js`), so a later refresh
      can still remove it. That goes for every game this device has not seen
      end: when another coach ended it, until it is opened here again. With
      such an upload a line could be stored at once like any other.

- [ ] **Adding a player clears the ticks for a new line.** So does sorting the
      roster, another scope or stats level, and an edit of a player: each draws
      the roster again (`updateTeamRosterDisplay()`), and only a redraw that the
      coach did not ask for keeps the ticks (`keepTicks`).

- [ ] **A team icon counts before Save is pressed.** Team Settings puts it on
      the team as soon as it is loaded or removed (`fetchAndCacheIcon()`,
      `clearTeamIcon()`, `teams/teamSettings.js`). Without Save it shows on this
      device until a refresh puts the stored one back, and any other change to
      the team stores it for everybody. The settings could keep it to themselves
      until Save; "Icon loaded and cached!" would then have to say that Save is
      still to come.

  **Worth knowing about the upgrade path generally:** upgrading does *not* itself
  delete data. `forceAppUpdate()` clears Cache Storage only, and the SW's
  `activate` handler deletes stale *caches*, never localStorage. The risk is
  indirect: the reload re-runs `initializeApp()`, and if the session can't be
  restored at that moment (1b, or an expired refresh token), the user lands on
  `/landing/` with data stranded — and 1a is then one tap away.

#### 2. Solo, offline, no account

> **SHELVED 2026-08-17** — see the Backlog entry "Account-free operation".
> Whether to support this at all is an open product question. The analysis below
> is kept because it is still accurate; it just isn't queued work.

- [ ] **Problem: there is no anonymous path into the app at all.** Three
      independent gates, any one of which blocks it:
      (i) `main.js:356` redirects a sessionless visitor to `/landing/`, and its
      two "running in offline mode" fallbacks (lines 374, 379) are **dead code** —
      `initializeAuth()` catches every failure internally and never throws, and
      `auth/auth.js` is a static import so `window.breakside.auth` is always
      defined;
      (ii) `/landing/` has no non-auth entry — `loginBtn`, `getStartedBtn` and
      `quickstartBtn` all open the sign-in modal (`landing/landing.js:66-68`);
      (iii) `showSelectTeamScreen()` logs `"(cloud-only mode)"` and early-returns
      with "Please sign in to access your teams and games" (`teams/teamList.js:34-54`).

  The good news is that the hard part already exists. The offline
  create-and-queue path is built and exercised (`createTeamOffline`,
  `addToSyncQueue`, `processSyncQueue`), and `syncUserTeams()` (`store/sync.js:1309`)
  **merges rather than clobbers** — so a locally-created team already survives a
  later sign-in, and its queued entry uploads. What's missing is a way to *reach*
  any of it without a session. Sub-items, in dependency order:

  - [ ] **2a. An entry point.** A "Continue without an account" affordance on the
        landing page setting a `breakside_local_mode` flag, and a `main.js` check
        for it (or for existing local data) before the redirect. Deliberately
        *not* a reuse of `canActOffline()` (`auth/auth.js:175`) — that predicate
        means "we can't confirm your auth state", which is a different question
        from "this user chose to work locally". Needs a real `isLocalMode()`.
  - [ ] **2b. A local team list.** Restore a local-teams renderer behind
        `showSelectTeamScreen()`'s early return and as a branch in
        `populateCloudTeamsAndGames()`. This is the bulk of the work — the
        cloud-only rewrite removed the path that used to exist, so check the
        history before rebuilding it from scratch.
  - [ ] **2c. Gate by capability, not by session.** The scattered "Please sign in"
        checks in `teams/teamSettings.js` (invites, members),
        `teams/activeGamePolling.js`, `game/shareGame.js` and
        `game/controllerState.js` should read "needs an account" and hide
        cleanly. This is exactly where the docs claim's second half — *"cloud
        sync, multi-coach, and share links need one"* — stops being aspirational.
  - [x] **2d. Don't burn the sync queue while anonymous.** ***(DONE in 2.34.2,
        2026-12-29: `queueMaySend()` in `store/sync.js` holds the queue while
        nobody is signed in, a 401 is a wait and not a failed try, and the
        queue starts again at the next sign-in.)*** `processSyncQueue()`
        (`store/sync.js:314`) is gated on `isOnline` but **not** on
        `isAuthenticated()`. An anonymous-but-online user's queued items would
        401, retry five times at 5s intervals (`MAX_SYNC_RETRIES`, line 255), and
        be quarantined into `syncDeadLetter` — destroying precisely the data
        they'd want uploaded at sign-up. Add an auth check so the queue holds
        instead. Small, but a hard prerequisite for 2a.
  - [ ] **2e. Sign-in migration.** When a local user signs in, do their local
        teams get adopted by the new account? The client-side merge is already
        additive; what's missing is the prompt and the server-side ownership
        handoff. This is a product decision before it's code.

  Sizing: 2a and 2d are each an afternoon. 2b and 2c are the real project. 2e
  needs a decision first.

  **Until this ships, the docs should say an account is required.** Suggested
  wording, accurate today subject to 1b: *"Breakside needs a free account. Once
  you're signed in it works offline — record a whole tournament with no signal
  and it syncs when you're back."*

---

## Multi-Coach Line Selection: Intent Rule & LC-Viewing Label — ✅ SHIPPED

> **Status: implemented and merged to main (May 2026).** Server-side
> sync fix landed earlier in `9fadda1`; the client-side intent rule,
> LC-viewing label, dual-role greying, and live mid-point refresh landed
> via the `intent-rule-lc-label` branch, then were simplified by
> `simplify-line-selection` (split view removed; Lineup Ready reduced to
> a fire-and-forget ping). Both merged together.
>
> **What's live now** (so a future on-deck/"next next line" session has the
> current shape, not the original design):
> - `getEffectiveLineForNextPoint` picks the next line with the **side
>   fixed by who-scored** (never flipped). Priority: (1) LC's current
>   view (`lineCoachViewing`) if newer than every `*ModifiedAt` — `'od'`
>   → odLine, else the determined side's line; (2) per-axis most-recent
>   edit; (3) same-side fallback; (4) last-point safety net.
> - **LC-viewing label** on the AC's panel ("Line Coach: viewing the X
>   line") via synced `lineCoachViewing` / `lineCoachViewingAt`.
> - **Greying:** line panel editable iff the current user holds the Line
>   Coach role (solo coaching unrestricted). O|D toggle stays interactive
>   even when greyed.
> - **Lineup Ready** is a fire-and-forget ping (toast on both ends); no
>   persistent badge, no latch, no `lineupReadyMode`. Visible only to a
>   pure LC.
> - The `!isPointInProgress()` refresh gate is gone — the AC sees LC
>   edits + the viewing label live during a point.
> - **Split view removed.** `activeType` is `'o' | 'd' | 'od'` only.
>
> **Conventions for new `pendingNextLine` fields** (e.g. on-deck): pair
> each value field with its own `*ModifiedAt`/`*At` timestamp and extend
> `merge_pending_next_line` in `breakside_server/storage/game_storage.py`
> (+ the read-merge in `store/sync.js` and serialize/deserialize in
> `store/storage.js`) to resolve it last-writer-wins. Apply the same
> role-based greying to any new line-selection surface.

<details>
<summary>Original design notes (superseded — kept for history)</summary>

### Context

The Line Coach (LC) plans the next line; the Active Coach (AC) records play. Today the AC has no clear signal of what the LC is currently doing, and the auto-pick rule for the "intended next line" is per-axis only (compares `oLine` vs `odLine` for an O-point, `dLine` vs `odLine` for a D-point), with no explicit "I'm done — use this" override. Field testing surfaced that the AC has to manually toggle views to discover whether the LC has prepared a separate O / D line, and the LC can't directly express the intent "use separate lines" vs "use the combined line."

### Goals

- The AC always knows what the LC is currently doing without having to ask, without forcing the AC's own view to mirror the LC's.
- The "intended next line" at point-end follows a clear rule that honors both the LC's most recent action and an explicit "Lineup Ready" intent signal.
- Solo coaching behavior is unchanged — these rules only activate when two coaches hold distinct roles.

### Design

1. **LC-viewing label, not view-following.** The AC's line panel header shows a small sub-line — e.g. `"Line Coach: viewing the D line"` — whenever the LC's view differs from the AC's local view. The AC's view is never auto-switched between points (except at point-end via the intent rule below). This replaces an earlier "AC view follows LC view" design that introduced a follow / manual-override state machine; the label gives the same information without coercion and naturally collapses to silence when nobody uses anything but O/D.

2. **Label is hidden in three cases:**
   - The AC's local view already matches the LC's view (no signal to convey).
   - No LC role is currently claimed.
   - The AC and LC are the same user (solo / dual-role).

3. **Viewing vs. editing distinction.** If the LC has edited any line in the last ~10s, the label reads `"Line Coach: editing the D line"`. Otherwise `"Line Coach: viewing the D line"`. The editing variant is a stronger nudge for the AC to look. The `*ModifiedAt` timestamps already on each line make this free.

4. **Intent rule (corrected) for point-end auto-switch.** When a point ends, `autoSelectActiveTypeForNextPoint` picks which line the AC's panel jumps to. Rule, in priority order:
   1. **Lineup Ready latch.** If the LC pressed Lineup Ready since the last point ended, use the line type they were viewing when they pressed it (new field `lineupReadyMode`). Strongest signal — explicit "I'm done, this is the line."
   2. **Most recent edit, per axis.** For an upcoming O-point, compare `oLineModifiedAt` vs `odLineModifiedAt`; for a D-point, compare `dLineModifiedAt` vs `odLineModifiedAt`. Newer non-empty side wins. (This is the current code — per-axis comparison is intentional and stays.)
   3. **Empty-axis fallback.** If the choice above is empty, fall through: typed-for-axis (non-empty) → `odLine` (non-empty) → whatever's non-empty → empty.

   Rejected alternative: a "global separate-intent" rule (any edit to *either* of `oLine`/`dLine` means the LC intends separate lines regardless of which axis was touched). That surfaces empty rosters when the LC only prepared one side — e.g. prepping D for the next defense point shouldn't make the AC see an empty O line if the team scores instead.

5. **Lineup Ready latch lifecycle.**
   - **Set** when the LC presses the Lineup Ready button. Records `lineupReadyAt`, `lineupReadyBy`, and (new) `lineupReadyMode` ∈ `'o' | 'd' | 'od'` capturing the LC's view at press time.
   - **Cleared** by: (a) the LC editing any line (the edit supersedes), (b) the LC pressing Lineup Ready again from a different view (new latch overwrites), (c) the next point starting (current behavior, already in `startNextPoint`).

6. **Greying / read-only rules for the line panel.**
   - **Editable** iff the current user holds the Line Coach role. Editing is always tied to the LC role; the AC observes via the LC-viewing label.
   - Concretely:
     - **Two users, AC ≠ LC** → LC user edits; AC user observes (greyed).
     - **Dual-role** (same user holds both, e.g. coming out of `auto_assign_roles_if_unclaimed`) → editable (holds LC).
     - **LC vacant while AC is claimed** → AC sees the panel greyed until they explicitly claim LC (single tap). Handles "LC went AFK" cleanly: AC claims LC, edits, optionally releases.
   - Solo coaching (no multi-coach detection) is unchanged — no role enforcement, panel always editable.
   - The O|D toggle stays interactive in the greyed state — viewing different line types is independent of editability.
   - **Historical note:** an earlier draft of this design said "editable iff `isActiveCoach && isLineCoach`" (i.e. dual-role only). That was a misstatement — it would have prevented the LC from editing in the most common multi-coach case (AC ≠ LC), which is the very situation the LC role exists for. The rule above is the corrected version.

7. **Drop the `!isPointInProgress()` refresh gate.** With the server-side merge from `9fadda1`, it's safe to pull `pendingNextLine` during a live point too. This lets the LC-viewing label and any line edits update live for the AC instead of waiting for the next between-points window. The gate exists at [`game/gameScreen.js:5397`](game/gameScreen.js#L5397) — remove the `!isPointInProgress()` condition around `refreshPendingLineFromCloud`.

### Data model additions

In `Game.pendingNextLine` ([store/models.js](store/models.js)) and the server-side payload. The server's `merge_pending_next_line` in [breakside_server/storage/game_storage.py](breakside_server/storage/game_storage.py) already preserves unknown keys, but it needs to be extended to merge the new timestamp-keyed fields the same way it handles `oLine` / `dLine` / `odLine`:

```
lineCoachViewing:     'o' | 'd' | 'od' | 'split' | null   // LC writes their activeType
lineCoachViewingAt:   ISO timestamp                       // merge key — most recent writer wins
lineupReadyMode:      'o' | 'd' | 'od' | null             // alongside existing lineupReadyAt/By
```

**Convention for any new fields** (including any added by the on-deck feature): pair each value field with a `*ModifiedAt` ISO timestamp, and extend `merge_pending_next_line` to compare timestamps. That keeps the multi-coach sync robust for free.

### Implementation pointers

- **LC writes `lineCoachViewing`** wherever they change `activeType` — currently `enterSplitMode`, `exitSplitMode`, and the O|D toggle handler in [game/gameScreen.js](game/gameScreen.js). Gate on `isLineCoach` so the AC's local activeType never leaks into the synced field.
- **AC reads `lineCoachViewing`** in the panel header render path (alongside `updateSelectLineSubtitle`). Render the label per #1–#3 above.
- **Greying logic** lives in `canEditSelectLinePanel` ([game/gameScreen.js](game/gameScreen.js)). Today: editable when "Line Coach OR Active Coach OR both roles unclaimed." Replace with: editable iff the current user holds the Line Coach role (`state.isLineCoach`) in multi-coach mode; always editable in solo. Update `updateSelectLinePanelState` to surface the new condition in the read-only overlay. The `.panel-selectLine.readonly .select-line-od-toggle` CSS rule in [ui/panelSystem.css](ui/panelSystem.css) needs to be removed so the O|D toggle stays interactive in the greyed state.
- **Intent rule corrections** go in `getEffectiveLineForNextPoint` at [game/gameScreen.js:4164](game/gameScreen.js#L4164). Add the Lineup Ready latch check before the timestamp comparison; add the empty-axis fallback after.
- **Lineup Ready cleared on line edit** — augment `handleSplitCheckboxChange`, `savePanelSelectionsToPendingNextLine`, and `saveSplitPanelSelections` to clear `lineupReadyAt`/`lineupReadyMode` when the LC modifies any line.
- **Refresh-gate removal** at [game/gameScreen.js:5397](game/gameScreen.js#L5397).

### Out of scope (deliberately)

- **Tap-to-switch on the label** (one-tap mirror of the LC's view). Easy to add later if coaches ask; start informational only.
- **Spectator / viewer behavior** stays unchanged — they continue to see the AC's view.
- **The "AC view follows LC view" design** discussed earlier (with manual-override breaking the follow until point-end + a "resume sync" affordance) is **rejected** in favor of the simpler label-based approach.

</details>

---

## Voice lineup (Lines-tab mic) — follow-ups

Shipped through build 1105 / commit 35aa1f1 (2026-07-28): tap-equivalent
contract (model returns only voiced in/out changes + verified clear; server
does the set arithmetic — it structurally cannot pick or fill a line),
wholesale/everybody-off idiom, additive partial utterances, numbers-in-names
matching, short delta toasts. Field-verified on production. Remaining:

- [x] **Make the 18-scenario lineup eval permanent.** *(DONE — ported by commit
      `0eeba34`; this entry was stale. It lives in
      `breakside_server/test_narration_lineup.py` as
      `test_live_lineup_eval_matrix`: all 18 scenarios (W1–W3, C1–C3, S1–S5,
      A1–A5, M1–M2) parametrized over `claude-haiku-4-5` +
      `claude-sonnet-4-5-20250929`, each running end-to-end — real prompt →
      real model → `_derive_players` → the real `narration/lineupResolve.js`
      matcher under node — behind the `NARRATION_LIVE_TESTS=1` gate. S1 is
      constraint-graded rather than exact-matched; every other scenario asserts
      an exact resolved set, and all of them assert no unmatched-name leak.*

      **First actual run 2026-08-06: 36/36 green, twice consecutively, ~80s
      and a few cents per pass.** The gate had never been executed since it was
      written, so this is its first confirmation that it both runs and passes.
      Model coverage checks out against `_lineup_model()`: the built-in default
      (`claude-sonnet-4-5-20250929`) and production's Haiku override are both in
      the matrix. *(Since then that Sonnet model was retired: the built-in
      default is `claude-haiku-4-5`, and it is the one model in the matrix.)* Run
      it before shipping any lineup prompt or model change:

      ```bash
      cd breakside_server && NARRATION_LIVE_TESTS=1 python3 -m pytest test_narration_lineup.py -k live -q
      ```
- [ ] **Field-watch two deliberate behavior choices** (revisit only if they
      annoy in practice): reciting a full line over a non-empty selection
      UNIONS (e.g. 9/7 warning toast; wholesale first is the intended flow),
      and same-normalized roster names ("Jamal 23" vs "Jamal 40") refuse
      fuzzy matching — the model must emit the exact spelling.
- [ ] **If Haiku lineup quality regresses** (watch retraction-style compound
      subs), set `NARRATION_LINEUP_MODEL` to a larger model in
      `/etc/breakside/env` + restart — the per-pass override exists for
      exactly this. Add that model to `_EVAL_MODELS` and run the live matrix
      first; the Sonnet 4.5 that was 18/18 on every eval round is retired.
- [ ] Optional: Playwright e2e over the `window.lineupNarration._applyResult`
      seam (unit tests + live eval + manual field tests covered everything
      so far; the seam was built for this).

Ops note: backend deploys are `ssh breakside 'sudo bash -s' < scripts/deploy-backend.sh`
after pushing main (see CLAUDE.md); the old tmux route is gone.

## AI Narration — improvements

Improvements deferred from the initial implementation (see Active section above for the architecture summary).

### ✅ FIXED — narration broken everywhere since OpenAI's GA cutover (G5; root-caused + fixed 2026-07-19, branch `g5-narration-fix`)
- [x] **Root cause (proven by a three-variant live WS experiment):** the browser still
      offered the retired `openai-beta.realtime-v1` WebSocket **subprotocol**; since the
      GA cutover OpenAI accepts the handshake and then kills the session (error + close
      4000 `beta_api_shape_disabled`) before any audio flows. Narration died in the field
      (~early July) with **no client deploy involved** — the 6/27–28 GA migration cleaned
      the URL/payload shapes but left this vestigial third subprotocol, and the Python
      test runner (header auth, no subprotocols) couldn't catch it. The client then
      masked the death: the fatal close lands during the (multi-second on iOS)
      getUserMedia permission prompt, `handleSocketClose` ignores closes while
      `!sessionActive`, `send()` silently drops frames on a closed socket, and
      `startRecording()`'s continuation stomps the error-reset — hence Dave's exact
      symptom: green mic button, mic permission granted, empty transcript forever, and
      **zero `/api/narration/finalize` POSTs in the EC2 logs** (7/04 shows 5 successful
      token mints, no finalize, matching "it's broken, try again").
- [x] Shipped on `g5-narration-fix` (client + server): subprotocol removed (pinned by
      `tests/unit/narrationRealtimeSocket.test.mjs` source tripwires); socket death
      during mic setup now fails loudly (and capture failure closes the socket instead
      of leaking it); **id-era roster fix** — `getOnFieldPlayers` now era-resolves via
      `buildPointPlayerLookup` (narration was missed by G11.1's resolver sweep, so on
      id-era games the slow pass got an empty roster and silently dropped every event;
      verified live on the real Team-E game: old resolution `[]`, new resolution all 7);
      and **every silent failure path now toasts** (finalize non-200, finalize
      200-with-`error` — previously never read — dropped-event counts, no-speech,
      live-session death, plus a positive "N events added" ack).
- [ ] **Field-verify on staging with a real mic (Dave)** — everything up to the
      microphone is verified (live WS experiment + in-app browser probe + finalize
      round-trip); the mic leg needs a human. Then merge + EC2 restart (the
      `narration.py` prompt fix is server-side).

### Quality / accuracy

- [ ] **Narration mis-splits a dropped pass across a pause (text→events phase).** Repro
      2026-09-02 on staging, iOS: narrated *"Ella throws to Bob ⟨pause⟩ who drops it. They
      pick it up and score."* The log showed THREE events — "Ella throws to Bob" (a
      completion), then "Bob drops a pass from **Unknown Player**", then "Opponent scores".
      The Full tab for the same point produces the correct single event, "Bob drops a pass
      from Ella", so Drop handling itself is fine — the fault is in turning text into
      events. Two suspects: the pause splits one throw into a completion plus a
      thrower-less drop, and `narrationEngine.js` `applyTurnover` then falls back to the
      literal "Unknown Player" roster entry instead of inferring the thrower from the throw
      it just recorded. Add this exact utterance to the narration scenarios
      (`breakside_server/tests/narration/`) as a regression, and A/B it against Sonnet —
      prod runs Haiku 4.5 for the slow pass (`NARRATION_SLOW_MODEL`); worth knowing whether
      this is a model-quality gap or an engine merge rule any model would need.
- [x] **Remove vocabulary-mapping dead code from slow-pass prompt.** A/B test across the test corpus (commit `e24098e`) showed `NARRATION_VOCAB_GUIDANCE=off` (no explicit jargon→flag map) outperformed `=on` by +0.082 mean F1 with no regressions. Deleted the `vocab_section` branch in `_build_finalize_prompt`, the `NARRATION_VOCAB_GUIDANCE` env var, and the structurally-identical "Event-to-function mapping" block in the dead `buildInstructions()` in `narration/narrationEngine.js`.
- [ ] **Improve transcription accuracy**
  - [x] Switch to OpenAI's dedicated **Realtime transcription session** (`?intent=transcription` + `session.type=transcription` minted via `/v1/realtime/client_secrets`). No LLM in the loop, no `response.*` events, kills the "Transcription complete." ack-text spam, cheaper (no output-token billing). Legacy conversational path still reachable via `NARRATION_USE_LEGACY_SESSIONS=1` env var or `mode: 'conversation'` (used when fast-pass is re-enabled).
  - [x] Adopt `semantic_vad` (eagerness `medium` by default — keeps multi-clause narrations like "Alice throws — short pass to Bob — score" together rather than fragmenting on every breath) and `noise_reduction: near_field`.
  - [x] **Advanced Settings UI** (header menu → Advanced Settings) exposes the per-device narration knobs without devtools: VAD eagerness, noise reduction, transcription model (mini ↔ `gpt-4o-transcribe`), vocabulary hint (biases ASR toward roster names + ultimate jargon via the transcription `prompt` field), force-English, and browser audio constraints (echo cancellation / noise suppression / auto-gain — AGC defaults on but can be turned off to test wind handling). Stored in `localStorage` via `settings/advancedSettings.js`; legacy `window.NARRATION_*` globals still win as dev overrides. Also added a Sync group with the cloud refresh interval (applies on reload).
  - [x] **`gpt-4o-transcribe` vs mini: the default is now the full model (2.25.1, 2026-11-25).** Compared on the corpus and on the lineup matrix spoken by TTS, clean and over a sideline crowd bed (2026-10-01, six OpenAI recognizers). On line calls the full model kept 97.7% of roster-name mentions (mini 82.5%) and passed the lineup matrix end to end 94.4% of the time (mini 87.0%); in noise mini inserted junk (WER 1.25 against 0.46), twice echoing the vocabulary prompt into the transcript. Twice the audio rate, about $0.36 per hour of mic time. Results and the harness (`stt_eval.py`) are on branch `stt-swap`: `docs/narration-stt-model-eval-2026-10.md`. Not yet measured on real field audio; that waits on clips from the opt-in recorder (shipped in 2.30.0: Active § AI Narration).
  - [ ] **Sound-alike names ("Kris" heard as "Chris").** Every recognizer does it to some degree (mini 30 of 30 mentions, full 4 of 30) even with the name in the vocabulary hint, and it costs a lineup: the client matcher (`narration/lineupResolve.js`) leaks "Chris" as unmatched, and the server's out-evidence guard rejects "Chris is coming off" because the quote does not name Kris. Add a sound-alike tier (Soundex or double metaphone, unique roster hit only) to both. The audio lineup scenarios on `stt-swap` can score it.
  - [ ] **`/finalize` can invent an event from name-less chatter.** On the sideline-chatter probe one run in twelve turned "Nice throw! Woo!" into `throw Alice → Bob`. A recognizer swap cannot touch that; it wants a prompt guard (no roster name in the clause, no event).
  - [x] **Tapping stop dropped the last word, and often waited four seconds for nothing: fixed in 2.26.1** (found 2026-11-25 against the live API while checking the default flip; same on both models). `stop()` used to commit the buffer and wait for the *first* transcription-completed event, capped at 4 s. (1) **Dead wait:** tap stop about 1.6 s or more after the last word and the detector had already committed and transcribed everything, the manual commit came back "buffer too small", no completion followed, and "processing" sat for the full 4 s before the lineup or events model was called (all 23 probe runs that ended in a pause or in crowd noise). (2) **Lost add-on:** "…Priya and Dana in." beat "Kris", then stop at once: the earlier phrase's completion arrived first, the socket closed, and the add-on never reached the transcript (7 of 64 runs on mini and 10 of 64 on the full model in a sweep aimed at that window, 0 and 1 of 84 on the mixed clip set). (3) **Glued utterances:** phrases were joined with nothing between them ("…Dana in.Kris", "inKris" in 2 of 143), and once an earlier phrase was appended twice. (4) **A recording started right after another was cut off:** a finished session's socket closes a couple of seconds late, and its close event tore down the next session ("Realtime WebSocket closed: 1005"; every second run when sessions followed each other within a quarter of a second in the browser check). The fix keys the transcript by committed item (`narration/transcriptItems.js`), has `stop()` wait until its commit is answered and every committed item has completed or failed (backstops: 6 s without a transcription event, 12 s in all), and makes each socket's listeners answer only while it is the session's socket. Checked old against new in a browser on the live API (full model, a test clip in place of the microphone): stop after a three-second pause took 4.0 s before and 0.2 to 0.4 s after; back-to-back recordings were cut off in 15 of 31 runs before and 0 of 16 after; a one-word add-on 0.5 to 0.8 s after the previous phrase was lost or glued in 3 of 16 runs before and missing in 1 of 16 after (a run the server took 3.7 s to answer). See ARCHITECTURE.md § The transcript and the stop path; reproduce with `tools/stop_latency_probe.py` (the server's side) and `tools/browser_stop_check.js` (the browser's) in the narration harness on branch `stt-swap`.
  - [ ] **A one-word add-on can still be left out by the recognizer itself.** With only about 0.4 s between a phrase and a single added name, the detector sometimes does not split the two, and the one item's final text then lacks the name: 3 of 10 runs after the stop-path fix (all 4 of 4 before it), with the server's own completed transcript ending at the first phrase. Nothing in `stop()` can recover that. Worth trying: append a few hundred milliseconds of silence to the buffer before the manual commit so the last word is not the very end of the audio, and measure with `tools/browser_stop_check.js` in the narration harness on branch `stt-swap` (the real session in a page, a clip in place of the microphone).
  - [ ] **Measure the vocabulary hint's effect** — A/B the new transcription `prompt` biasing (names + jargon) against off, on the corpus. Watch for the failure mode where biasing toward a term makes the recognizer over-produce it.
  - [ ] Stronger client-side noise suppression / windscreen mic recommendation in coach docs
- [ ] **Outdoor / multi-speaker robustness**
  - Field-test transcript word error rate against wind, crowd, and bystander voices
  - Now that transcription is decoupled from event extraction, this is a focused, measurable problem
- [ ] **Possession-boundary handling**
  - Current slow-pass prompt is told only the starting offense/defense state; doesn't explicitly handle multi-possession narrations
  - May need prompt strengthening or a more structured event-stream format to track team-side flips

### Cost at scale

**Measured datum (2026-08-05).** A real 3-day / 6-game tournament with lineup narration on and
event narration off: **$0.43 all-in** — $0.28 Claude (Haiku 4.5) + $0.15 OpenAI STT, over ~120
lineup calls. That's **$0.0036 per lineup call, $0.072 per game, ~$3.58 per team-season** (50
games). Event narration would add ~$0.0078/point (~$7.81/team-season). Extrapolated: 1,000 teams
≈ $3.6k/yr lineups-only, ≈ $11k/yr with events. **Conclusion: API cost is not a reason to meter,
paywall, or usage-cap narration at any near-term scale.** The levers below are worth knowing, not
worth doing yet.

Cost splits ~65% Claude / 35% STT. Within the STT half, only 57% is audio ($1.25/1M audio tokens
≈ 2,400 tok/min; the tournament ran ~14s of mic-open per line call). The other 43% is *text* — the
vocabulary-bias `prompt` from `advancedSettings.js` (`buildNarrationVocabularyPrompt`), which
OpenAI re-applies to every VAD-segmented utterance (~2.3 per line call), plus transcript output.

- [ ] **Trim the vocabulary hint on the lineup path** — the ~186-token prompt is 46% ultimate
      jargon (`callahan`, `huck`, `bookends`, `footblock`…) that a coach never says while *calling
      a line*; only the roster names and a few terms (`handler`, `cutter`, `strike`, `deep`) earn
      their place there. A lineup-specific subset would cut ~7% of all-in cost. Interacts with
      "Measure the vocabulary hint's effect" above — measure accuracy first, then trim.
- [ ] **Prompt caching is unused** (`grep cache_control breakside_server/` is empty). Moot today:
      the lineup prompt is 1,825 tokens, below Haiku 4.5's 4,096-token minimum cacheable prefix.
      It's also ordered cache-hostile — the ~1,200-token static instruction block sits *last*, after
      the volatile roster and transcript. Reorder static-first if the prompt ever grows past the
      minimum or the model changes (Sonnet's minimum is 1,024).
- Model choice is the biggest lever and is already exercised — the Haiku flip cut the Claude half
      ~3x (see `NARRATION_SLOW_MODEL`). The transcription default went the other way on
      2026-11-25: `gpt-4o-transcribe` (comparison above) **doubles** the audio rate, $2.50 vs
      $1.25 per 1M audio tokens, for the name accuracy it buys.
- To re-measure: Console usage pages give the totals (Anthropic's Admin/Usage API needs an
      *organization* — it's unavailable for individual accounts, which is why
      `platform.claude.com/settings/admin-keys` 404s). Divide the OpenAI audio-token count by 2,400
      for audio-minutes rather than dividing dollars by the published $/min, which bundles text.

### Coverage
- [x] **Add `swing` to the slow-pass throw schema** *(done 2026-07-19, branch
      `narration-swing-reset` — swing in the schema + `applyThrow`, with an explicit
      rule that the spoken verb "swing"/"swings it" always sets the flag. Rode along:
      the **dump→reset rename** per Dave's design call — "reset" is canonical in code,
      logs, and stats: `Throw.reset_flag` (constructor param `reset`), summarize/log
      "reset", Key Play button relabeled, Full/Field chip props, Field
      `classifyThrow` return keys, viewer (prints reset+swing, reads
      `reset_flag||dump_flag`). Legacy stored `dump_flag` aliases to `reset_flag` at
      `deserializeEvent` (single chokepoint; verified live) and re-saves emit the
      clean key. Narration prompt: spoken "dump" and "reset" BOTH set `reset`. Corpus
      012/015/015b/020 expectations updated; runner key fields gain reset+swing (dump
      kept so strays surface). Full corpus 20/0 twice (one unreproduced stochastic
      single-scenario flip across four runs — inherent LLM variance at the F1
      threshold, see test_scenarios.py docstring). ARCHITECTURE.md § AI Narration
      documents the terminology.)*
- [x] **Add `record_pull` to the slow-pass schema** *(done 2026-08-06, branch
      `narration-record-pull`) — `kind: "pull"` in the schema
      (`puller`, `flick`, `roller`, `io`, `oi`, `brick`, `quality`) plus
      `applyPull` in `narration/narrationEngine.js`. Three guards make it safe
      to narrate a pull the dialog already collected: **a named puller is
      required** (a bare `{"kind":"pull"}` is dropped client-side and the
      prompt shows it as a WRONG example); **one Pull per point, checked from
      both sides** via `pointHasPull()` in `utils/helpers.js` — narration skips
      if the dialog got there first AND the dialog skips (with a toast) if
      narration did, since the slow pass lands seconds after the coach stops
      talking and either order is reachable; and **a narrated pull closes the
      pull dialog**, so the coach isn't left filling in a form for an event
      already in the log. Rationale: `showPullDialog()` fires automatically at
      every D-point start, so an unattributed narrated pull is pure duplicate.
      End-to-end this makes the flow hands-free: Start Point → dialog opens →
      tap mic, speak, stop → event lands, dialog closes itself.
      Hardening the puller rule was driven by live probing — Haiku emitted a
      pullerless pull for "we pulled it" and "they pull" until the rule got
      an explicit REQUIRED gate; after it, 7/7 probe cases twice consecutively
      (named pull, named pull after a mid-narration score, named pull with
      flags, plus the four unattributed/opponent-pull negatives from the
      corpus). Corpus: 018's expected gains the Daniel pull; 007/010/011/015
      stay unchanged as the negatives. New deterministic suite
      `breakside_server/test_narration_finalize.py` (11 tests) pins the prompt
      rules and gives `score_events`/`_event_signature` their first coverage
      in the default run — the live corpus module is entirely
      `NARRATION_LIVE_TESTS`-gated, so they had none;
      `tests/unit/pointHasPull.test.mjs` (9 tests) pins the duplicate guard.
      Suites: backend 346, unit 157, e2e 21/21.*
  - [ ] **Still needs a human: the mic leg.** Everything up to the microphone
        is verified, but nobody has confirmed on a real device that the mic
        button actually takes the tap while the pull dialog is up (it should —
        `z-index` 2000 over the modal's 1000, and `startRecording` has no
        dialog gate — but that's read off the CSS, not observed), nor timed
        how long the dialog lingers while the slow pass runs. Worth folding
        into the next staging field test.
- [ ] **Re-evaluate streaming events (fast pass)**
  - Currently disabled via `FAST_PASS_EVENTS_ENABLED = false` in `narrationEngine.js`
  - All code is preserved — flip the flag to re-enable
  - Worth revisiting when we have a story for noisy-environment confidence (e.g. confidence-gating, transcript-stability checks)
  - **Before turning back on**: the "Event-to-function mapping" section in the dead `buildInstructions()` was already dropped along with the slow-pass vocab map (same failure modes). Still worth A/B'ing whether the per-property `description` fields on the tool definitions (e.g. `huck: "A long/deep throw"`) are pulling weight or are just a stealth vocab map.

### New voice-driven flows

Today the mic only narrates plays *during* a point. Two adjacent flows would extend voice control into the moments around each point:

- [ ] **Speech-driven point start (incl. pull recording)**
  - Tap mic on the pre-point screen and speak: "Alice, Bob, Carol, Dan, Eve, Frank, Grace — Bob hucks a flick OI pull, brick" → app selects those 7 players, transitions to in-point, and records the pull with puller + flags in one shot.
  - ~~Requires the `record_pull` schema gap to be closed first~~ — **unblocked
    2026-08-06**: `kind: "pull"` and `applyPull` exist (see Coverage above), so
    the pull leg of this flow has somewhere to land. Note the puller-required
    rule: "Bob hucks a flick OI pull" works, a bare "we pull" records nothing.
  - Touch points: `narration/narrationEngine.js` (new pre-point intent + applier), new pull schema in `breakside_server/narration.py`, `pointManagement.js` (programmatic line-select + start-point hook), `game/gameScreen.js` (mic surfaced on Line tab when between points).
  - Open question: one mic-tap or two? Single tap that handles "line + pull" feels natural orally but mixes two state transitions; safer to gate the pull narration behind the line being confirmed first.

- [x] ~~**Speech-driven line selection (oral roll-call)**~~ **SHIPPED** as the
      Lines-tab mic (build 1105 / `35aa1f1`, 2026-07-28) — tap mic on the Line
      tab, speak names, checkboxes tick. Name resolution was extracted into
      `narration/lineupResolve.js` (shared helper, unit-tested in
      `tests/unit/lineupResolve.test.mjs`); the model returns only voiced
      in/out deltas and the server does the set arithmetic. Wholesale-first is
      the intended flow for a full line. The edge cases listed here were
      resolved as deliberate behavior choices — see **Voice lineup (Lines-tab
      mic) — follow-ups** above for what remains (permanent eval, field-watch
      items) and ARCHITECTURE.md § Lineup Narration for the contract.

### UX
- [ ] **Transcript panel UI polish**
  - Fade older text so most recent stays prominent
  - Highlight player names as they're recognized (would need light-weight name detection client-side)
  - Optionally show a "this will become events when you stop" hint

### Test suite

The audio-driven test harness is implemented in `breakside_server/tests/narration/`. Skeleton works end-to-end. Scenarios `001`–`003` are the original baseline; `004`–`020` were scaffolded in a corpus-expansion pass and their synthetic `audio.flac` is **generated and committed** (20 of the 25 scenario dirs have audio). The five without audio are the hand-record variants (`004b`, `008b`, `015b`, `019b`, `021`) — those need a human, a phone, and a windy field.

Corpus structure:

| Theme | Scenarios |
|---|---|
| Baseline | 001 single throw • 002 multi-throw possession • 003 drop + interception + score |
| Self-correction | 004 name correction • 005 event-type downgrade (huck → throwaway) • 006 score → drop in endzone |
| Possession flips | 007 D-line layout block → score • 008 multi-flip yo-yo • 009 stall + opp score |
| End-of-point | 010 Callahan • 011 opp-score-only |
| Ultimate jargon | 012 reset/swing/IO • 013 hammer + sky combo • 014 footblock + bookends |
| Side commentary | 015 mid-narration coach chatter • 016 coach uncertainty |
| Numbers | 017 jersey-number-only references |
| Long form | 018 multi-possession spanning a point boundary |
| Alt roster (nicknames + phonetic + name=vocab) | 019 nickname recognition • 020 phonetic similarity + name "Sky" |
| Real audio (hand-record) | 004b name correction outdoor • 008b yo-yo outdoor • 015b commentary outdoor • 019b nickname short outdoor • 021 adversarial / coach-on-tilt |

Remaining work:

- [x] **Generate audio for 004–020** via `tools/generate_synthetic_audio.py` *(done — all 20
      synthetic scenarios have a committed `audio.flac`)*
- [ ] **Hand-record 004b / 008b / 015b / 019b / 021** in noisy outdoor conditions; same expected.json, different audio.flac. Built-in regression for outdoor robustness. *(These five are the only scenario dirs still without audio.)*
- [ ] **Re-record a live-conditions scenario to replace the deleted `022_live_field_point`.** The original was a phone recording of a real game point — wind, sideline chatter, dead-air gaps that fragmented the transcript into subject-less clauses ("Upfield to the handler.Turns it over…"). It caught four prompt gaps clean TTS never did. It was deleted in the name scrub because the recording *speaks real player names*, which no text edit can fix. Narrate a fresh point calling the generic roster (Alice/Bob/Charlie/Dana/Eve/Hank/Iris) and rebuild roster/transcript/expected alongside it.
- [ ] **Schema gap: opponent unforced turnover.** Several scenarios above (007, 008, 014) gloss over what happens when the opponent throws it away to us — the narration schema in `breakside_server/narration.py` has no event for "they turnover". The Full-PBP requirements doc models this as `Defense{unforcedError, defender=null}`. Decide whether to add it to the narration schema or handle implicitly via the next throw being from us.
- [x] **Schema gap: `record_pull`.** *(closed 2026-08-06 — see the Coverage
      section above.)* Worth knowing how it landed, because the answer was not
      what this entry assumed: the "they pull" / "we pull" openers **stay**
      dropped on the floor, deliberately. They name no puller, and an
      unattributed pull duplicates what the pull dialog already collects at
      point start. Only a pull that names one of our players becomes an event.
      So 007/010/011/015 keep their expectations as negative cases, and 018
      ("Daniel pulls") is the positive one.
- [ ] **Noise injection** — mix in wind/crowd samples to simulate field conditions, run the same scenarios at varying SNR.
- [ ] **CI integration** — run on PRs that touch `narration/` or `breakside_server/narration.py`. Fail on metric regression beyond a threshold. Cost note: ~$0.10 per scenario per run.

---

## Backlog

- [ ] **Renew `Expires` in `.well-known/security.txt` before 2027-11-01** (it reads 2027-12-01; `tests/unit/securityTxt.test.mjs` fails from 2027-11-01 and says how).

- [x] **Point clock / pull reception follow-ups** (built 2026-09-22, merged 2026-09-26 as 2.6.0; see ARCHITECTURE.md § Point clock and the first touch). D points start on the pull since 2.6.1 (stopwatch tap / Proceed / landing tap / dismissal). Mid-point pickups after a block / stall / opponent error log a `Pickup` too since 2026-09-26 (turnover-to-pickup gaps are therefore measurable). Pull catches (`Pickup.pullCatch_flag`) and dropped pulls (`Turnover.isPullDrop()`) count at the Full stats level as *Pull catches* / *Pull drops* (a dropped pull stays inside Drops / TOs), and the replay editor edits a `Pickup` (receiver, spot, and the *caught the pull* flag for the pull reception only) — shipped in 2.6.2 (2026-09-26, `pull-reception-stats`). Still open, small: the Full tab's modifier strip skips a `Pickup`, so a mis-tapped *Picks Up* / *Catches Pull* is fixed by Undo or in the Log tab's editor.

- [ ] **Public game listing, admin-only (the "Happening on Breakside" section).**
      The coach-side version shipped 2026-07-26 and was **disabled 2026-09-07**:
      a "List publicly" checkbox in the Share dialog put the game's team name,
      opponent name and score on the breakside.pro home page, with nothing in
      between. Anyone can make a free account, create a team, and name the team
      and the opponent whatever they like, so the feature was a way for a
      stranger to put arbitrary text on the site's front page — a defacement
      vector, not a stats feature — and the abuse case has no fix short of a
      human in the loop. Share links (a URL handed to parents) are unaffected.
      The code is intact: `config.public_listing_enabled()` gates the API,
      `PUBLIC_LISTING_ENABLED` in `game/shareGame.js` hides the checkbox, and the
      landing section plus `publicGames.js` tag are removed from
      `landing/index.html`. Layer-by-layer state in ARCHITECTURE.md § Share Links.
      **If it returns, it returns as an admin action**: a Breakside admin
      (`is_admin`) lists a game they have looked at — a verified team, a real
      event — with the coach's opt-in as a precondition, not the whole gate.
      Sketch: keep `listed` as the coach's request, add an admin-set
      `listingApprovedBy`/`At` on the share (or a separate allowlist of team ids),
      and have `/api/public/games` require both; an admin surface (the existing
      admin router) to approve/revoke; the checkbox comes back reading "Request
      public listing". Do not simply flip the env var — the abuse case is
      unchanged.

- [ ] **Verify: offline team creation when auth fails to initialise.** A 2026-03
      note recorded that the create-team handler returned early with an alert
      when `isAuthenticated()` was false, so the offline fallback in its `catch`
      was unreachable (Supabase down at a tournament = cannot create a team).
      The handler has since moved (`teams/rosterManagement.js` now checks auth
      *or* `navigator.onLine`); confirm the account-free path covers it and
      close this, or fix.
- [ ] **Verify: Team Settings reachable from in-game.** Requested so a coach can
      mint a viewer invite without leaving the game. `#menuAppTeamSettings` now
      exists in the app header menu (`main.js`); confirm that menu is available
      on the in-game screen and that Back returns to the game rather than team
      selection. If not, add it to the in-game hamburger with context-aware back.

- [ ] **Account-free operation — SHELVED 2026-08-17, and it's a product question
  before it's an engineering one.** Whether Breakside should work with no account
  at all is undecided; it is parked here rather than dropped so the analysis
  isn't re-done from scratch if the answer turns out to be yes.

  This covers the rest of `docs/offline-no-account-audit.md`:
  **§1** (entry is hard-gated on a Supabase session — three independent gates,
  detailed above under *Offline reliability, and account-free solo use* § 2 with
  sub-items 2a–2e), the **account-free half of §2** (the signed-in half shipped
  — `store/localTeamView.js` already renders teams and games with no server, it
  just isn't reachable while signed out), and **§3**, which is that audit's
  empirical retest and only means anything once §1 lands.

  What's already paid for, if it's ever picked up: the offline create-and-queue
  path exists and is exercised, `syncUserTeams()` merges rather than clobbers so
  a local-only team survives a later sign-in, the local list renderer exists, and
  the "Continue without an account" button is still in `index.html` — hidden,
  with a comment naming exactly what unblocks it.

  Everything user-facing currently says an account is required (README, the docs
  page, and the hidden button), so nothing is promising this in the meantime.
  The open product question is 8 in the audit's list: when a local user signs in,
  do their local teams get adopted by the new account?

- [ ] **One user on two devices is unsupported — decide whether to support it.**
  Connected coaches are keyed by *user id* (`_connected_coaches[game_id][user_id]`
  in `breakside_server/storage/controller_storage.py`), so one account running
  the app in two places collapses to a single entry. That was harmless when
  cadence was fixed, but the solo ping backoff reads that count: two instances of
  one user would each be told they were solo, both would back off to 10s, and
  each would then be a remote writer the other was slow to see — the one case
  where the backoff is actively wrong. Roles would also flip-flop, since both
  copies satisfy the same holder check.
  **Currently guarded, not supported:** the ping carries a per-tab
  `X-Breakside-Instance` id, and the server holds both copies on the fast cadence
  and returns `duplicateInstance: true` plus the other copies' opaque tokens
  (`otherInstances`), which the client turns into a warning toast, once per
  other copy. That id is deliberately *not* an identity — sessionStorage only,
  never persisted, never keys connected coaches.
  **Since 2026-12-26 the two copies also follow each other's play** (entry 1j
  above; ARCHITECTURE.md § Diverged game copies): each takes what the other
  records as it lands, so recording from either, one at a time, works. Both
  recording at the same moment is still a conflict the newest-play rule settles.
  To actually support it, connected coaches would need to key on (user, device),
  role holding would need to name a device, and the "which of my devices is
  authoritative" question would need an answer. Not obviously worth it: the
  plausible want is a tablet on the sideline plus a phone in hand, which the
  existing multi-coach roles already cover if the second one signs in separately.

- [ ] **Code health: fold duplicated game-screen helpers** (deferred from the `gameScreen.js` split, D1). When `game/gameScreen.js` was split into `gameScreenPanels/Events/Timer/selectLine/gameScreenSync.js`, the split was kept a pure verbatim move for verifiability, so three already-identified, behavior-identical duplications were left in place. Fold them when convenient: `endGameFlow()` (the near-identical `handleEndGame` in `gameScreenEvents.js` vs `handleGameEventEndGame`), `installPollInterval()` (the clear-interval / `setInterval(ping)` idiom repeated ~3× across `controllerState.js`), and `stopPointTimerInto(point)` (the "add elapsed to `totalPointTime`, null `startTimestamp`" block duplicated in both score handlers in `gameScreenEvents.js`). Purely mechanical; do behind the e2e suite.
- [x] **Code health: `ui/activePlayersDisplay.js`'s sticky active-players table is dead code** *(DONE 2026-08-06, branch `dead-active-players-table`
  — deleted; the file went 429 → 53 lines. Confirmed unreachable first: neither
  `#activePlayersTable` nor `#tableContainer` exists in `index.html` or is built
  at runtime (the `tableContainer` hits in `game/selectLine.js` are local
  variables holding `#panelTableContainer`), and every removed function was
  referenced only from inside the file. `#statsToggle`, which `togglePlayerStats`
  targeted, is likewise absent. **Two live exports were kept**: `getRunningScores`
  (used by `game/selectLine.js` for the Line-tab score header) and
  `clearNextLineSelections` (called by `gameLogic.js`, `pointManagement.js`,
  `selectLine.js`). **Finding worth acting on:** `clearNextLineSelections` is now
  provably inert — its variable's only writer was `captureNextLineSelections`,
  itself dead and deleted, so `nextLineSelections` is permanently null. Removing
  it plus its four call sites is a safe follow-up, left undone so the deletion
  stayed contained to one file. **CSS:** only the two provably-dead id-scoped
  rules went (`#tableContainer`, `#activePlayersTable`). The unscoped `.active-*`
  rules were deliberately left — see the rewritten comment above them in
  `css/tables.css`; all six classes are worn by three live tables, and while the
  Line tab overrides every sticky declaration from `ui/panelSystem.css`,
  confirming they're inert for `#subPlayersTable` and the roster table needs eyes
  on those surfaces mid-game. Verified: unit 148/148, e2e 21/21 (covers the Line
  tab, pull dialog, and line selection). The CSS deletions target ids that exist
  nowhere, so no visual regression is reachable from them.)*

  <details><summary>Original analysis (kept — the CSS half is still open)</summary>

  (found during the `teams/` refactor, D2). `updateActivePlayersList` / `createActivePlayersTable` / `makeColumnsSticky` target `#activePlayersTable` / `#tableContainer`, but neither element exists anywhere in `index.html` — the whole codepath is unreachable from any live screen. The live in-game "before point" table is `game/selectLine.js`'s panel-based system (`#panelActivePlayersTable`; its sticky styling is the id-scoped `.active-*` rules in `ui/panelSystem.css` plus the `makePanelColumnsSticky()` width-sync). Either delete the dead table code in `activePlayersDisplay.js`, or confirm there's a reason it's still there and wire it up. If deleting, the *unscoped* `.active-*` rules in `css/tables.css` (formerly main.css) can be pruned — but carefully, not wholesale: they're shared, not dead. `.active-checkbox-column` (text-align/padding) styles the live team-roster table's checkbox cells (`teams/rosterManagement.js`), and `.active-time-column`'s `font-style: italic` styles the live Line-tab time cells. Only the `position: sticky`/background/box-shadow/border/z-index declarations added for the dead table are safe to drop from the unscoped rules; the `#rosterTable`-scoped and `#panelActivePlayersTable`-scoped sticky rules serve live tables and must stay.

  </details>

- [x] **Code health: merge the duplicated game-log renderers** *(DONE 2026-07-19, G6: the two frontend copies now delegate to `utils/gameLogRenderer.js` — `buildGameLogText` + `renderGameLogHTML`, pure leaf module, unit-tested in `tests/unit/gameLogRenderer.test.mjs`. Per-surface differences are parameters (version/roster header lines, score badges); the Turnover possession-boundary drift was reconciled, so the post-game summary now shows the O/D delimiters too. The public viewer stays bespoke — separate origin, can't import PWA modules, card layout — with a keep-in-sync header comment at its `renderPossessions`/`renderEvent`. Format changes now land in exactly one place; only `Event.summarize()` phrasing changes still need hand-mirroring in the viewer.)*
- [ ] **Major refactor (someday, probably not soon): point lifecycle — create the next Point the moment the last one ends.** Technically a new point begins when the previous one ends (that's when between-point timeouts, switch sides, halftime happen), but the code creates a `Point` only at Start Point (`pointManagement.startNextPoint`) because its roster and starting position aren't knowable earlier — the line hasn't been picked and an intervening switch-sides can still flip O/D. Today between-point events therefore attach to the *completed* point's last possession, flagged `betweenPoints: true`, and the log renderers re-order them after the score lines — a display-level fix that works fine. Moving to always-materialized points would mean: placeholder Points with null players/startingPosition that `startNextPoint` fills in; reworking `isPointInProgress()` (its `possessions.length` fallback would misfire on a placeholder holding a timeout); auditing every `getLatestPoint()` consumer (~16 files: undo — including the empty-point double-tap backout — stats, narration, timers, all PBP surfaces) for "real point or placeholder?"; suppressing the phantom per-point column in the Line-tab table and the empty `Point N roster:` header in the log; end-game cleanup of a trailing placeholder; and sync back-compat (older clients and the deployed viewer would render the placeholder as a real point). Sized on 2026-07-05 as days of work with regression risk across the core game flow, versus the shipped render-order fix; revisit only if between-point *timing* data (e.g. actual time between points, timeout durations) becomes a feature goal.
- [ ] **Low-power / reduced-motion mode** (long-term). A toggle (and/or honoring the OS `prefers-reduced-motion`) that disables non-essential animations to save battery during long sideline sessions. One-shot transitions (e.g. the Field tab's 5s possession-change fade) are cheap, but *continuous/looping* animations and per-frame JS (`requestAnimationFrame`/`setInterval`) keep the GPU/CPU from idling and do drain battery — so the rule of thumb is: avoid always-running animations, and let this mode strip any that exist. Audit current usage (e.g. pull hangtime `setInterval`, any CSS loops) when implementing. Noted while building the Field tab.
- [ ] **Rare / administrative events** (long-term). Capture uncommon events that don't fit the main offense/defense/pull flows: offsides on the pull (O or D), cards (yellow / blue / red), and similar officiating/administrative calls. Likely surfaces via the "⋯ more" overflow on the Field/Full tabs (and the existing Game Events modal). Will need new event model support + summarize/serialization, and a decision on whether they affect possession (most don't). Noted while building the Field tab; out of scope for that effort.
- [ ] **Stats: "50-50" drop/throwaway flag** (someday). Add a `50-50` chip to the `TURNOVER_MODIFIERS` set in `playByPlay/fullPbp.js` — the "Last turnover was a:" row, currently `{huck, good D}` — for turnovers where the blame genuinely splits: a tough but catchable disc, a throw into coverage the receiver got hands on, a miscommunication. Motivated by the turnover fault-attribution fix (2026-08-05): a drop is now charged to the receiver *alone* and a throwaway to the thrower alone, which makes fault a binary call at the moment of entry. The 50-50 flag is the escape hatch for plays that aren't binary, so coaches aren't forced to libel one player or the other.
  - **Model**: new `fiftyFifty` constructor arg → `fifty_flag` on `Turnover` (`store/models.js`), following the `receiverError` → `drop_flag` pattern. Serialization is automatic (`deserializeEvent` copies unknown props), but `summarize()` needs phrasing ("50-50 between X and Y"), and the viewer's bespoke event renderer (`breakside_server/static/viewer/viewer.js`) needs the same line.
  - **Open question — how it scores.** Options: (a) half a turnover to each player, which makes TOs fractional and ugly in a table; (b) a full turnover to both, which double-counts against the team total; (c) a turnover to neither, tracked only as its own count; (d) its own bucket so `TAs + Drops + 50-50s = TOs`, preserving the "every turnover is charged once" invariant that `utils/statAccumulator.js` now maintains. (d) looks cleanest and fits the existing Full-level column set — add a `50-50` column next to TAs/Drops, and mirror it in `utils/xlsxExport.js` + `utils/statsHelp.js`.
  - Whatever is chosen, keep `utils/statAccumulator.js` and the viewer's `computePlayerStatsFromGame` in step — they compute turnovers independently and must agree.
- [x] **Feature**: When Active Coach ends game, all coaches/viewers navigate to game summary. *(Wake recovery + foreground 3-second refresh both detect `gameEndTimestamp` and navigate away.)*
- [x] O/D line view persistence between points (combined O/D stays; separate O/D auto-switches based on who scored; split preserved).
- [x] **Feature**: Line selection mode toggle (Manual / Wholesale / Auto) *(later superseded — the cycling mode toggle was replaced by one-shot Wholesale/Auto buttons on `line-selection-rework`; see "Wholesale/Auto icon UI redesign" under Future Enhancements → Line Selection.)*
  - Tappable text element in each player-selection table header that cycles through three states:
    - **Manual** (default): Whatever the user has checked. This is the normal behavior today.
    - **Wholesale**: All players unchecked (clean slate for building a line from scratch).
    - **Auto**: App suggests a lineup — picks players with fewest points played while respecting the game's gender ratio rules. Falls back gracefully when available players can't meet the ratio.
  - Tap cycles: Manual → Wholesale → Auto → Manual.
  - Toggling away from Manual saves the current checked set as a snapshot. Toggling back to Manual restores that snapshot.
  - Any manual checkbox change while in Wholesale or Auto immediately returns to Manual state, and the modified set becomes the new snapshot.
  - Resets to Manual at the start of each new point.
  - Present in all three player-selection contexts: main Select Next Line panel, O/D split panels, and injury substitution dialog.
- [x] Hide role buttons when only one coach on team or only one coach polling (more room for panels).
- [x] O/D split panels: O/D button splits "Select Next Line" into two separate panels ("Select Next O Line" / "Select Next D Line").
- [x] **Bug**: Line panel checkboxes are editable by non-Line-Coach in multi-coach games
  - Fixed in `canEditSelectLinePanel` (`game/gameScreen.js`): early-allow now checks the `_multiCoachDetected` latch (exposed via `window.isMultiCoachDetected`) instead of "no role claimed yet", so once a second coach has been seen this session the panel requires holding Line Coach (during point) or Line/Active Coach (between points). The existing `updateSelectLinePanelState` plumbing handles the rest — checkboxes get `disabled=true`, the `.readonly` class greys out the Manual/Wholesale/Auto toggle and the lines/OD buttons, and the "View Only" overlay appears. `cycleSelectionMode` was already gated by `canEditSelectLinePanel`. The injury-sub dialog is gated upstream by Active Coach (`canEditPlayByPlayPanel`) so no changes were needed there.
- [x] **Stats & Analytics** (breaks/holds, hockey assists, event phases, .xlsx export). Shipped together:
  - **Breaks / clean+dirty holds.** `classifyPoint` + `getGameTeamStats` / `getEventTeamStats` in `utils/eventStats.js`; per-point badges in the game log; per-game and per-event summary line; reported per D-point *and* per D-possession.
  - **Hockey assists + huck hockey assists** in `accumulateGameStats` (thrower of the pass before the assist); HA / Huck HA columns on both stats tables.
  - **Event phases.** `TournamentEvent.phases` + `Game.phase`; phases editor + auto-label-by-day in the event settings dialog; inline per-game phase picker; `PATCH /api/games/{id}/phase` (metadata-only); phase-filtered event stats; phase grouping in the event games list.
  - **Stats-screen polish.** Long-press column-header help modal (`utils/statsHelp.js`); two-line team-stats summary; points-played team total; sticky header row + sticky leftmost columns on both tables.
  - **Excel (.xlsx) export** replacing CSV on game summary, event roster (phase tabs), and team roster (event tabs); SheetJS vendored in `vendor/`; scoped AutoFilter for click-to-sort; real number/percent/time cell types. See `utils/xlsxExport.js`.

- [ ] **Analytics**: Honor per-point / per-possession recording-mode flags (`Point.modes` / `Possession.modes`)
  - **What exists now.** Every `Point` and `Possession` records which PBP recording modes were active during it, as a deduped array of `'simple'` / `'full'` / `'field'`. A possession's `modes` is stamped when an event is actually *recorded* into it (`Possession.addEvent` in `store/models.js`, reading `window.getCurrentMode()` from `ui/panelSystem.js`; the pull stamps itself in `playByPlay/pullDialog.js`) — NOT on creation or tab switches, so merely browsing/mis-tapping tabs leaves no trace. `Point.getModes()` derives the point's union from its possessions. Serialized/deserialized in `store/storage.js` and `store/sync.js`; legacy games (and points/possessions with no recorded events) have an empty `modes` array. The backend stores them as opaque JSON — no schema changes needed.
  - **Why.** These tell analytics how completely each point/possession was tracked, so stats can be included, excluded, or caveated:
    - `'simple'` present on a point ⇒ the coach likely *didn't* capture every throw; per-throw stats (completions, touches, hockey assists, etc.) for that point are unreliable. Only PT and goals/assists should be trusted.
    - `'field'` for the *entirety* of a possession (`modes` === `['field']`) ⇒ we have accurate location data for every throw in it; safe to feed into spatial/field analytics.
    - `'full'` ⇒ every throw recorded but without (reliable) location data.
    - Mixed arrays (e.g. `['simple','field']`) ⇒ mode changed mid-point/possession; treat the lower-fidelity floor as the trust level.
  - **TODO.** Update the stats computations (`utils/eventStats.js` — `accumulateGameStats`, `classifyPoint`, `getGameTeamStats`/`getEventTeamStats`) and the `.xlsx` export (`utils/xlsxExport.js`) to read `modes` and exclude/flag low-fidelity points & possessions accordingly. Decide on UI: a per-point badge or a footnote on the stats screen indicating which rows are mode-limited. Handle empty-`modes` legacy games (treat as unknown — probably "include but flag", matching how pre-existing tournament data is kept elsewhere).

- [x] **Refinement**: Hockey assists as an explicit judgment call (not auto-derived)
  — *shipped in 2.16.0 (2026-10-11, branch `hockey-assist`, frontend + backend); see ARCHITECTURE.md § Derived
  Statistics "Hockey assists are the coach's call".* Shipped as sketched below
  with two differences: the control is a checkbox-gated line — *Credit [player]
  with a hockey assist* + *Huck hockey assist?* — rather than a bare dropdown,
  so "none" is an explicit, stored decision (`noHockeyAssist_flag`) and not a
  placeholder; and the dropdown never offers the goal thrower or receiver (a
  give-and-go score therefore starts unchecked instead of crediting the scorer
  with their own HA, which the old derivation did). Back-compat went with (a):
  a score carrying neither field keeps the previous-throw derivation, so
  existing numbers are unchanged. Still open: editing the HA after the fact
  (the replay sheet edits neither assist nor HA), and narrated scores, which
  land without a decision and so still derive.
  - **Problem with current behavior.** Today a hockey assist is awarded automatically to whoever threw the pass *before* the scoring pass (`accumulateGameStats` in `utils/eventStats.js` walks back through the possession). But like hockey / other sports that track pre-assists, a hockey assist is really a judgment call — was the goal *notably enabled* by that prior pass, or was it just the previous touch? Auto-derivation over-counts (every dump-swing-score gets one) and can't be recorded at all in Simple mode where the prior pass usually isn't entered.
  - **Proposed model.** Make the hockey assist an explicit attribution captured in the Score Attribution dialog (`playByPlay/scoreAttribution.js`), alongside the existing goal + assist pickers:
    - Add a "Hockey assist" control: a player dropdown.
    - **Full mode**: pre-select the thrower of the recorded pass-before-the-assist (the current auto-derivation result) but leave it editable — and allow clearing it to "no hockey assist."
    - **Simple mode**: default the dropdown to a placeholder like "Select HA passer" (the prior pass usually wasn't recorded, so there's nothing to pre-fill); coach picks from the roster or leaves it unset.
  - **Storage.** Record the chosen HA player on the scoring `Throw` event (e.g. `hockeyAssistId` / `hockeyAssist` name) rather than re-deriving it. Honor the huck case: a separate flag (or derive huck-HA from whether the recorded HA pass was a huck — only possible in Full mode where that pass exists).
  - **Stat computation.** `accumulateGameStats` reads the explicit HA attribution instead of walking the possession. **Backwards compat:** games played before this change have no explicit field — decide whether to (a) fall back to the existing auto-derivation for those, or (b) show them as having no HA. Leaning toward (a) so the tournament data already collected keeps its (approximate) HA numbers.
  - **Interplay with the explicit assist.** The scoring `Throw` already carries an optional `assist` holder that every stats and undo path credits (`assist || thrower`), though no surface sets it yet. The derived HA ignores it and still goes to the thrower of the throw before the scoring pass. Once a coach can name a different assist holder, decide what that HA should be (and whether one person can hold both).
  - **Touch points:** `playByPlay/scoreAttribution.js` (dialog UI + new picker), `store/models.js` (Throw field), `store/storage.js` (serialize/deserialize the field), `utils/eventStats.js` (read explicit field, fall back to derivation), and the AI narration path (`narration/narrationEngine.js` + `breakside_server/narration.py`) if we want narrated scores to capture HA too.

- [x] **Feature**: Per-possession defensive/offensive set flag (zone tracking, etc.)
  - **STATUS 2026-08-06 (branch `possession-sets-stage6`): COMPLETE through
    stage 6.** Stages 1–5 shipped 2026-07-26 — schema/serialization (unit +
    API round-trip tests), Team Settings opt-in (toggle + comma-separated
    lists with dedupe/length caps), the set pickers, and set tags in the log
    (`— Team on defense (Zone) —`, renderer tests) + public-viewer
    possession headers.
  - **Stage 6 (2026-08-06): per-set breakdown in team stats.** Landed as a
    breakdown block rather than a filter dropdown — you see every set at once
    and compare them side by side, instead of picking one and re-reading:

    ```
    Breaks: 2/3 D-points (2/5 D-possessions)
    Holds: 2 clean + 0 dirty / 3 O-points
    By set:
    • Zone (D): 2/4 stops, 1 break
    • Ho (O): 3/5 scored
    ```

    Reported per possession (sets live on possessions; breaks/holds are
    per point), so each set is judged on its own terms. Two attribution
    rules — a defensive possession is a stop unless it's the last one of a
    point we lost (a won point ending on D is a Callahan, so still a stop),
    and a break is credited only to the set of the **last** defensive
    possession of a won D-point, i.e. the stop we actually converted. Both
    documented in ARCHITECTURE.md § Possession Sets.

    Rides on the team-stats object so both stats screens and all three xlsx
    exports (game summary, event roster, team roster) pick it up with no
    call-site changes; the xlsx gets it as footer rows under the existing
    breaks/holds footer, outside the AutoFilter range. `rosterManagement`'s
    hand-rolled team-stats re-sum was replaced by the shared
    `getGamesTeamStats` — a numeric-only merge silently dropped the new
    field. 13 unit tests in `tests/unit/setStats.test.mjs` (161/161 suite).
    Emits nothing when no possession is tagged, so opted-out teams are
    unaffected on every surface.
  - **Field-test round, 2026-08-09** (same branch). Fixed: Team Settings'
    Set Tracking fields were white-on-white and unfindable (unscoped
    `.form-group` rules from `auth/auth.css` — see ARCHITECTURE.md § CSS
    Styling Gotchas); the game log silently dropped a defensive set tagged
    mid-point (the inline post-Turnover delimiter has to carry the *next*
    possession's tag); and the Full chip only rendered on offence, so a
    defensive-only team saw no control anywhere. Changed: the pull-dialog
    defensive picker was **removed** (overflowed on a phone, and the set
    usually isn't knowable at pull time); tagging moved to a `Set:` control
    on the Full tab's top line and in the Field tab's action row, with a
    second copy beside "Last turnover was a:" / "Last D was a:" bound to
    that possession; tap cycles, long-press opens a light anchored popover.
    Both primary controls key off the **live mode**, not the last
    possession — those diverge at a change of possession, which is exactly
    when a coach names the set they're switching into.
  - **Not built (deliberate):** a per-point set badge in the game log, and
    the set-vs-phase composition (`{set}` alongside `{phase}` in
    `filterGames`) — the breakdown block answers the v1 question without
    either. Revisit if coaches ask to slice a single set across a phase.
  - **Known limitation: one set per possession.** `Possession.set` is a
    single label, so a defence that starts in zone and calls "Fire!" partway
    through can only be re-tagged — the possession then reads as man for its
    whole length, and the zone that forced the situation gets no credit. See
    the set-transition item under Backlog.
  - Tag each possession with the set being played (zone, ho-stack, vert-stack, force-middle, junk…). Primary v1 use case is marking which defensive possessions were played in zone, so that "breaks while running zone" type splits become possible later. Must stay invisible for teams that don't opt in.
  - **Data model**:
    - `Team.setsEnabled: boolean` (default `false`) — team-level opt-in.
    - `Team.sets: { offensive: string[], defensive: string[] }` — team-configurable label lists.
    - `Possession.set: string | null` — single label per possession; null = unspecified.
  - **Serialization** (`store/storage.js`): round-trip `setsEnabled` + `sets` in `serializeTeam`/`deserializeTeams`; round-trip `set` on each possession in `serializeGame`/`deserializeGame`. `Possession` constructor takes optional `set = null`. Server payloads are schema-loose, so no API changes.
  - **Backwards compat**: missing fields default to `false` / `[]` / `null`; UI hidden everywhere unless `setsEnabled` is on.
  - **UI surfaces** (all guarded by `team.setsEnabled === true`):
    1. **Team settings opt-in** (`teams/teamSettings.js`): toggle + two editable lists (offensive sets, defensive sets).
    2. ~~**Defensive picker — pull dialog**~~ — built, then **removed 2026-08-09**: it overflowed the dialog on a phone, and at pull time the coach usually can't know yet what set the D will run. Defensive sets are tagged from the Full/Field control instead (see 3).
    3. **Set picker — Full + Field tabs** (`playByPlay/fullPbp.js`, `playByPlay/fieldPbp.js`): a cycling control that tags the live possession, offering the label list for the side in play (offensive labels on offence, defensive on defence). Shared logic in `utils/possessionSets.js`. Simple mode deliberately not tagged. *Originally offensive-only on Full — that meant a defensive-only team saw no control anywhere; fixed 2026-08-09 along with the pull-dialog removal.*
    4. **Display in event log** (`ui/eventLogDisplay.js` and game summary log): prepend possession blocks with `[Zone]` etc. when `possession.set` is set.
    5. **Aggregation** — *shipped 2026-08-06, but as a breakdown block rather than the filter sketched here.* `getGameTeamStats(game).sets` returns per-set records and `formatTeamStatsLine` renders them all at once ("Zone (D): 2/4 stops, 1 break"), so no `{set}` option and no composition with the phase filter was needed. See the stage-6 note at the top of this item.
  - **Undo**: set lives on the possession itself, so existing undo handling needs no changes.
  - **Ship order**: schema + serialization → team settings opt-in → defensive picker (zone use case) → offensive chip → event-log display → aggregation filters.
  - **Cross-cutting**: bump `cacheName` in `service-worker.js` on any deploy touching CSS or top-level files; add a round-trip test for `setsEnabled`/`sets` in the server test suite.

- [ ] **Extension**: Record a *transition* between sets within one possession ("Fire!")
  - **Problem.** `Possession.set` holds a single label, so a defence that starts
    in zone and switches to man partway through — the classic "Fire!" call —
    can only be re-tagged. The possession then reads as man for its whole
    length: the zone that forced the stall or the panic throw gets no credit,
    and a coach reviewing "is our zone working?" sees a possession that never
    mentions it. The same applies on offence (a vert set that breaks into ho).
  - **UI.** The set control's long-press popover
    ([ui/setPicker.js](ui/setPicker.js)) is the natural home: alongside the
    plain list of labels, a checkbox or toggle — "switched to this set" vs
    "correct the set" — so a tap that means *we changed* is distinguishable
    from a tap that means *I mistagged it*. Plain tap-to-cycle should keep
    meaning "correct it" (it's the fast path, used to fix a mis-tap), which
    means the transition can only be recorded from the popover.
  - **Model.** Either `Possession.set` becomes a sequence
    (`[{label, at}]`, first entry = the set it started in) with the current
    string kept as a read-side alias for back-compat, or a set-change lands on
    the possession's own event stream like any other event (which gets undo,
    serialization and log rendering for free — probably the cheaper route).
    Legacy possessions keep a bare string and must read as a one-entry
    sequence.
  - **Stats — the real design question.** `getGameTeamStats().sets` currently
    credits a whole possession to one label, so the attribution rules
    (ARCHITECTURE.md § Possession Sets) need a per-segment answer: which
    segment owns the **stop**, and which owns the **break**? Most defensible
    is probably "the set in play when the possession ended" for the stop, with
    earlier segments counted as *played* but not *credited* — otherwise a team
    that always bails to man would show man doing all the work. Whatever is
    chosen, `possessions` (denominator) and `stops`/`breaks` (numerator) stop
    being the same unit, so the display line needs rethinking too.
  - **Touch points:** [store/models.js](store/models.js) (Possession),
    [store/storage.js](store/storage.js) (serialize/deserialize),
    [utils/statAccumulator.js](utils/statAccumulator.js) (per-set records +
    `formatSetStatsLines`), [utils/gameLogRenderer.js](utils/gameLogRenderer.js)
    and the viewer's bespoke renderer (a possession header showing one label
    would need to show the sequence), plus the set control itself.

- [ ] **Extension**: Richer modifier flags on `Turnover` events
  - The Full PBP "Last turnover was a:" panel currently exposes only `huck` and `good D` because those are the only orthogonal flags on the `Turnover` model today. To support "threw it away while attempting a *break* / *hammer* / *dump*" (and `sky` / `layout` for drops, e.g. receiver tried to layout but missed), add `break_flag`, `hammer_flag`, `dump_flag`, `sky_flag`, `layout_flag` to the `Turnover` constructor in `store/models.js` and surface them in `summarize()`.
  - Touch points: `store/models.js` (constructor + summarize), `playByPlay/fullPbp.js` (extend `TURNOVER_MODIFIERS`), `breakside_server/narration.py` slow-pass schema (add fields to the turnover event spec), `narration/narrationEngine.js` `applyTurnover` (forward the flags), and possibly `teams/gameSummary.js` if CSV columns enumerate flags.
  - Backwards compat: existing serialized turnovers without these flags should default false on load — no migration needed.
- [x] **Feature**: Undo across point boundaries *(SHIPPED in 2.22.0,
  2026-11-07, branch `undo-across-points`; see ARCHITECTURE.md § Undo)*. The premise here was
  stale: every Undo button was already live between points, so one tap after
  a score silently reopened the finished point — and after a between-points
  timeout it reverted the *score* and left the timeout on the reopened point
  (halftime likewise, still flipping the pull side). Shipped: a between-points
  event is undone on its own (branch 0 of `undoLogic`); the first Undo from
  between points only warns, a second tap within 4 s reopens; and **press and
  hold a Log line** to undo it and everything after it, across points, behind
  a confirm that names what goes ("Undo 4 events back to here? Point 1 is
  reopened and point 2 is removed."). A reopened point is live with its clock
  stopped; a removed point seeds Next with its line. Gated on play-by-play
  control, a live game, and the mic not recording. The batch is the single
  step in a loop, so counters come out as a hand-chained Undo would leave
  them. Unit tests in `tests/unit/undoLogic.test.mjs`, e2e
  `tests/scenarios/26-undo-across-points.spec.ts`.
  - **2026-11-03 (Dave's staging pass):** too easy to take a lot by accident,
    so the native `confirm()` became a dialog with a *Don't ask again* box
    (the `undo.confirmUndoToHere` setting, Advanced Settings → Undo turns it
    back on), and the toast afterwards lasts 8 s with a large yellow **Redo
    events** button that puts everything back (`gameLogic.redoUndoToHere`:
    a storage-format snapshot plus the roster's live counters, offered only
    while the game still reads as the undo left it).
  - **2026-11-07 (second staging pass):** the pressed line now *stays* and
    everything after it goes (press the last line you know was right); the
    Log tab has a footer with the single-step Undo and the hold hint; and
    reopening a point from the Line tab returns to the recording tab, as
    Start Point does.
  - **Left out, deliberately:** undoing End Game (the Review screen has no
    undo).
  - **Closed on the phone (Dave, 2026-11-07):** the iOS text-selection
    callout that landed on the dialog's Cancel under a still-held finger has
    not recurred since the dialog went unselectable; and the blank mic /
    hamburger icons seen once on staging were Font Awesome (cdnjs) failing
    to load for that page load — a reload cleared it, nothing in the app.
    (Root cause was the CDN dependency itself; vendored 2026-12-03, see
    *Offline reliability* § 1g.)
  - **Field-watch:** whether the warn-then-reopen double tap annoys when a
    coach taps We Score by mistake and reaches straight for Undo (one extra
    tap now), and whether a reopened point's stopped clock is the right
    default or the coach expects it running.

- [ ] **Bug**: `point.startTimestamp` is null at score time despite being set at point start
  - **Symptom**: `gameLogic.js` logs `Warning: point.startTimestamp is null; setting to now` during `updateScore()`, then sets it to the current time (score time, not point start time).
  - **Root cause (suspected)**: `pointManagement.js:78` sets `point.startTimestamp = new Date()` immediately after pushing the point to `game.points`. However, `saveAllTeamsData()` serializes the game to localStorage as JSON shortly after. When the game object is later read back (via sync cycle, cloud refresh, or localStorage reload), the `Date` object may not survive deserialization — JSON.stringify converts Dates to ISO strings, but the deserializer may not reconvert them, or the in-memory game reference may get replaced by a freshly deserialized copy that lost the Date.
  - **Impact**: Any code comparing `point.startTimestamp` to other timestamps during the point gets the wrong value. The `transitionToBetweenPoints()` "reset to ending line" logic used `pointStartTime` to decide whether the pending line was modified during the point — but since `pointStartTime` was actually score time, modifications made during the point appeared to be "before" the point started, causing them to be overwritten. (Worked around in the line-selection-mode branch by also checking `lineSelectionModes.main`.)
  - **Where to look**: `pointManagement.js` (startNextPoint), `store/storage.js` (serialization), `store/sync.js` (syncGameToCloud / refreshPendingLineFromCloud / refreshGameStateFromCloud), `store/models.js` (Point constructor / serialization). Check whether the in-memory `game` object gets replaced by a deserialized copy after sync, and whether Date fields survive the round-trip.

---

### Docs site (`/docs.html`) — nice-someday clips

Both were considered during the 2026-08 build and deliberately skipped; the page
covers each in text today. See `docs/DOCS_SITE.md` for what else is uncovered
and why, and DEMO_VIDEOS.md for how to record.

- [ ] **Field mode in landscape.** The Field entry's clip is portrait; the text
      describes the landscape takeover (full-screen field, app chrome gone,
      long-press the attack/defend/home/away labels to flip perspective) without
      showing it. Needs a second viewport in `tests/playwright.demo.config.ts` —
      the demo config is portrait 480×960 throughout, and the docs page frames
      every clip as a 1:2 phone, so a landscape clip needs its own frame styling
      in `docs.css` too. Both themes, as with everything else there.
- [ ] **Speech narration.** The only Advanced entry with no clip. Recording it
      needs a live OpenAI Realtime + Claude backend and audio injected into the
      page (Chromium's `--use-file-for-fake-audio-capture`, plus a Playwright
      launch arg the demo config doesn't currently set), and the transcription
      round-trip makes the take slow and non-deterministic in a way the rest of
      the series isn't. Worth doing when narration itself is stable enough that
      a scripted phrase reliably produces the same events twice.
- [ ] **Clips for the point clock, standby screen, pinned teams and Email
      Lists entries** are optional (see docs/DOCS_SITE.md). `full-01-offense`
      and `field-01-offense` were re-recorded 2026-09-26 and now open on the
      pull-reception buttons.

## Future Enhancements

Bigger asks, deferred until current themes settle.

### Visual polish
- [ ] **Light-mode contrast pass.** The dark-mode work added a contrast auditor
      (`tests/sweep/`) that measures every visible text run and border against
      its real composited backdrop. Dark mode came out clean — 0 findings that
      are dark-only or worse-in-dark — but it surfaced ~147 *pre-existing*
      light-mode findings that nobody has ever swept for. Nothing here is new
      or urgent; it is a standing list of places the app is harder to read on
      a bright sideline than it needs to be. The recurring ones:
      - every orange dialog header (`.prominent-dialog-header h2`) is 2.53:1
        on white. Fixing it means a darker orange for text specifically —
        `--brand-orange-ink` existed for this and was pruned as unused.
      - the in-game point-timer warning colors are 2.52:1 (`--timer-warning`)
        and 3.84:1 (`--timer-danger`) on the white header — the one place a
        coach glances at mid-point. (`--timer-negative` clears 4.5 at rest;
        note both danger and negative *pulse*, so they spend part of every
        second below their measured value. The auditor freezes animations, so
        these numbers are the best case.)
      - MMP green on its pastel surface is 3.51:1 app-wide (the FMP/MMP
        buttons in edit-player and the roster, and the select-line ratio
        badge, which was migrated onto that pair in Aug 2026). FMP purple is
        fine at 5.13:1; the green is the weak half of the pair.
      - disabled buttons (`Score`, `Callahan`, `Continue Game`) sit at
        2.0–3.6:1. Arguably intentional for a disabled control, but the Score
        button is the primary action of its dialog.
      Run `BREAKSIDE_THEME=light` in `tests/sweep` for the current full list;
      see ARCHITECTURE.md § Theming.

### User & Auth
- [ ] User profile settings (update display name)
- [x] Google OAuth login
- [ ] Apple OAuth login
- [x] Custom SMTP for Supabase emails (branded sender): on since 2026-12-29
- [ ] **Brand the OAuth consent screen (before going wide).** Google sign-in
      currently shows the raw Supabase project domain
      (`mfuziqztsfqaqnnxjcrr.supabase.co`), surfaced as a "Will appear as…" note
      on the landing-page auth modal (`landing/index.html` `.google-note`). Needs a
      custom auth domain (e.g. `auth.breakside.pro`), which requires the paid
      Supabase tier. Once configured, drop the apologetic `.google-note` line.

### Team Management
- [x] QR code generation for invites (shipped in 2.2.0, branch `qr-codes`, 2026-09-20)
- [ ] Role change (promote viewer to coach)
- [ ] Invite via email (send directly from app)
- [ ] Bulk invite (upload CSV of emails)
- [ ] Team admin role (separate from coach)
- [ ] Invite analytics dashboard
- [ ] Email Lists: discard several held messages at once, and show the ones
      from people in the directory first. The other open items of the lists
      are in TODO.Comms.md § Phase 0

### Player Features
- [ ] Player ↔ User account linking
- [ ] Player self-service (edit own stats, profile photo)
- [ ] O-line / D-line presets with auto-promotion
- [ ] Refactor player references to use ID instead of name
  - Currently `Point.players`, `pendingNextLine`, etc. store player names
  - Using `player.id` (e.g., "Alice-7f3a") would handle duplicate names
  - Requires updating all `includes(playerName)` checks, serialization, data migration

### Infrastructure
- [ ] WebSocket upgrade for real-time sync
- [x] Rate limiting and abuse prevention: in the server itself since
      2026-12-29 (counts and daily allowances per account, ARCHITECTURE.md
      § How much an account or a team may make or use). Limits per address in
      the web server in front of it are each deployment's own.
- [ ] "Publish" games to make them searchable/discoverable
- [ ] Git-based backup and version history
- [x] **e2e tests: stop hardcoding ports 3099/8100.** Done (G7): `tests/helpers/constants.ts` now derives per-worktree ports from a hash of the repo root path (frontend 3100–3899, backend 8200–8999, same slot), overridable via `BREAKSIDE_E2E_FRONTEND_PORT`/`BREAKSIDE_E2E_BACKEND_PORT`; the config, helpers, and specs all import from it, and global-setup logs the derived ports each run. `scripts/dev-server.sh` now honors `$BREAKSIDE_PORT` (CLI arg still wins; bare invocation still defaults to 3000).

### Battery

Field reports: phones don't last a full day of 3–4 games. Battery sinks ranked by suspected impact (no instrumentation yet — confirm before optimizing):

1. **Screen-on time for hours** — by far the dominant drain. CPU, radio, and display all stay warm any time the screen is lit.
2. **In-game polling for non-Active-Coach roles** — Line Coach / Viewer poll the game state on a short cadence even when nothing has changed. Active Coach is push-only, so this only hits the secondary devices.
3. **Audio pipeline while mic is active** — `ScriptProcessorNode` resampling + base64 PCM frames over WebSocket every ~170ms. Modest when running, zero when idle. Worth measuring before changing anything; AudioWorklet may be more efficient than the deprecated ScriptProcessor we use now.
4. **Light HTTP polling between games** — what the Advanced Settings "Cloud refresh interval" controls. Almost certainly noise compared to (1) and (2), but exposing it means a power-user can dial it down.

Higher-leverage interventions, in roughly priority order:

- [x] **Screen Wake Lock API + brightness guidance** *(shipped on branch
      `battery`, 2026-08-09)* — `utils/wakeLockManager.js` holds a lock during a
      game; ☀ indicator in the game header toggles it (opt-out sticky for the
      rest of the game so pocketing the phone survives an app switch);
      `power.keepScreenAwake` in Advanced Settings → Battery, on by default;
      a hint toast on first acquire tells the coach to dim their screen, which
      is where the actual saving comes from. Silent no-op where unsupported.
      **The trap, for anyone touching this:** browsers auto-release a wake lock
      on hide and never restore it, so it re-acquires on every power plan
      rather than assuming it still holds one. See ARCHITECTURE.md § Power
      Management.

- [x] **Pause polling when tab is backgrounded / phone is pocketed** *(shipped
      on branch `battery`, 2026-08-09)* — `utils/powerManager.js` is now the
      app's single `visibilitychange` owner and broadcasts a
      `breakside:power-plan` event; every recurring loop follows it. Measured
      in the preview: **zero timer wakeups while hidden**, where before *nothing*
      in the app was visibility-gated. Three loops turned out to be worse than
      this item assumed — they ran for the lifetime of the tab, not just during
      a game: the narration transcript phase poll (5×/sec), the mic-button
      visibility poll (2×/sec) and the point timer (1/sec). The first two are
      deleted rather than gated (the engine tells them now); the third is
      plan-driven. The accepted risk (backgrounded Line Coach misses a handoff
      until resume) stands.

- [x] **Stop polling for game state that hasn't changed** *(shipped on branch
      `polling-opt`, 2026-08-10)* — this is sink (2) above, and it was worse
      than the ranking assumed: the 3s in-game refresh pulled the **entire
      game** (every point, every event) 20×/minute regardless of whether
      anything had changed, on every device including the Active Coach's. It
      now pulls only when a change stamp says the server's copy moved, and for
      a coach that stamp rides on the controller ping they were already
      sending — so an idle game costs **zero** extra requests, measured
      4-pulls-per-12s → 0. Viewers, who never ping, fall back to a ~30-byte
      poll instead of a ~6 KB payload. Latency improved too (the ping's stamp
      change triggers the refresh, so ≤2s instead of ≤3s). Same commit deleted
      the point-timer loop, which had been redrawing an element removed in Feb
      2026, and put the four out-of-game polls on one shared tick so they wake
      the radio together instead of at four unrelated offsets. See
      ARCHITECTURE.md § Power Management and POLLING_OPTIMIZATION.md.

      Left deliberately undone: backing the **controller ping** off for a solo
      coach. After the above it is the only remaining in-game request stream
      (~30/min), and a coach alone in a game is pinging that hard to hold a
      role nobody contests and detect changes nobody is making — but role
      expiry, handoff timing and change propagation all hang off that one
      interval, so it wants a real game's battery report first.
      POLLING_OPTIMIZATION.md § F4 has the proposal.

- [ ] **Audit Full PBP for persistent repaints / animations**
  - Partly done on branch `battery`: the header timer's danger/negative states no longer pulse `infinite` (they were entered once past a time cap and then ran for the rest of the game), and a global `prefers-reduced-motion` block landed in `css/base.css` — which also covers most of the "Low-power / reduced-motion mode" backlog item above.
  - Still to audit: the mini-log auto-scroll on each event, gradient/box-shadow that triggers full-layer repaints, and the remaining `infinite` pulses (`pendingPulse` on the role-claim button, `pulse` on the teams screen, the narration mic pulses — all of which are at least bounded by a transient state rather than running all game).

- [ ] **AudioWorklet migration for the narration mic path**
  - `ScriptProcessorNode` runs on the main thread and is deprecated; AudioWorklet runs on the audio thread and is the documented modern replacement. Should reduce per-frame CPU + main-thread jank during narration.
  - Bundled with the speech-driven flows when those land (less churn to do it once).

- [ ] **WebSockets for non-Active-Coach in-game sync** — see `### Infrastructure` above
  - Less polling overhead on the secondary devices. Modest savings; only worth it after (1) and (2) above are shipped.
  - **Weaker case now that (2) has shipped.** The change-stamp gate already
    removed the full-game pulls a socket would have replaced; what's left is
    the 2s controller ping, which a socket wouldn't remove so much as convert
    into a persistent connection with its own keepalive. Worth re-costing
    against the solo-coach ping backoff (POLLING_OPTIMIZATION.md § F4) before
    committing to the infrastructure.

- [x] **Instrument before you optimize** *(shipped on branch `battery`,
      2026-08-09 — but not the way this item imagined)*. `navigator.getBattery()`
      **does not exist on iOS**: the Battery Status API was never shipped in
      WebKit and was removed from Firefox, so snapshots alone would measure only
      the Android half of the field. `utils/powerLog.js` therefore leads with an
      activity proxy that works everywhere — timer wakeups per loop, API
      requests per subsystem, seconds visible / in game / wake-lock-held /
      mic-open — and samples real battery levels where available as a
      cross-check. Read it at Online/About → "Battery report…" (copy button for
      pasting into a field report).
  - **Still open — the actual field measurement.** Take a real tournament day
    on staging and read the log: how many wakeups and requests per hour, and on
    an Android device, points of battery per game. That's the number that tells
    us whether the remaining items below are worth building.

### Line Selection
- [x] Auto fill algorithm (priority-ordered) — shipped on `auto-line`
  - `computeAutoLine` / `buildAutoLineStats` in [game/gameScreen.js](game/gameScreen.js). Auto only *fills empty slots* up to the field count (7 for 7v7, 5 for 5v5, …); already-checked players are kept, and a full line fills nothing. Wholesale clears so Auto can repopulate from scratch.
  - Strict decreasing priority: (1) satisfy the active gender ratio's per-gender targets; (2) prefer players **not on the last point**; (3) prefer **less time played**, bucketed into **quintiles** (equal-time players share a bucket) so "about the same time" is one equivalence class; within a quintile tiebreak by (4) **fewer points played**, then (5) **longest current bench streak** (out the most points in a row).
  - All metrics are **current-game** scope. Time = `getPlayerGameTime`; roster = `getActiveRoster()` (event-aware, includes pickups).
- [x] Handlers / cutters + O/D-line preference in Auto — shipped on `auto-line-2`
  - Player `position` (handler / cutter / hybrid) and `defaultLine` (O / D / Crossover) attributes on the Player model (unset ⇒ hybrid / crossover); editable in the roster player dialog, and **inherited-but-overridable per event** (tap a team player in the event roster → "Event Position / Line"; overrides stored in `event.roster.overrides`). Resolvers `getEffectivePosition` / `getEffectiveDefaultLine` (store/storage.js).
  - Auto priority is now: gender ratio → **rest (not on last point)** → **position** (aim ≥ floor(n/2) handler-capable, ≥ ceil(n/2) cutter-capable; hybrids/unlabeled satisfy both) → **O/D-line preference** (by resolved point side; skipped in combined mode mid-point and On Deck) → PT quintile → fewer points → bench streak → name. Position/O-D are **soft** (never override rest); only gender pulls in a just-played player. Need-aware greedy in `computeAutoLine` (game/selectLine.js).
  - Warning toast "Auto line may have too few handlers/cutters" when the minimums can't be met (silent when players are unlabeled).
  - **Still open**: explicit per-line **minimum** counts the coach can set (current rule is a fixed half/half target, not a configurable minimum).
- [ ] AI/stats-driven "moneyball" auto-subbing
  - Use accumulated game/event stats (and/or an AI model) to pick players who **play well together** and suggest matchup-aware lines, beyond simple fatigue/rotation balancing.
- [ ] Reward-workhorses tiebreak (optional)
  - A deeper tiebreak that, all else equal, can prefer players with more total points played — deferred; current final tiebreak is name for determinism.
- [x] Wholesale/Auto icon UI redesign — shipped on `line-selection-rework`
  - Replaced the cycling Manual/Wholesale/Auto text toggle with two one-shot actions: **Wholesale** (clear) and **Auto** (fill empty slots). No persistent "mode" — selection is always manual.
  - Empty-checkbox icon for Wholesale, now living in a **table controls header row** (over the checkbox column); a lightning-bolt icon for **Auto** in the toolbar. The Game/Event time toggle also moved into that header row.
  - Snapshot/double-tap-restore was dropped along with modes (no longer meaningful — Auto augments the current selection rather than replacing it, and Wholesale is a deliberate one-shot clear).
  - Also added the **Combined / Separate** planning-mode control (per-game, synced): Combined = Next + On Deck; Separate = distinct O/D lines. See README and ARCHITECTURE § *Combined vs Separate line planning*.
- [ ] "Suggest lineups every point" toggle in pre-game/roster screen (auto mode as default each point)

### UI/UX
- [ ] Comprehensive UI redesign
- [ ] **Teams view arrangement: revisit if the simple model chafes.** Since
      2.5.0 (2026-09-22) the list is most-recently-opened first with a pinned
      group on top. A newly pinned team lands at the top of that group, so arranging
      the group means unpinning and re-pinning in the wanted order; there is
      deliberately no drag handle. If coaches want more control, candidates
      are drag-to-reorder within the pinned group, an explicit sort choice
      (recent / alphabetical / most recent game), and season or archive
      grouping. Design notes: docs/dev-notes/team-list-order.md.
- [ ] **Dark mode support** — *in progress in its own session (2026-08-09)*.
      Note the battery angle: on an OLED phone (iPhone X and later except XR/11,
      most flagship Androids) a black pixel is simply off, so dark mode is a
      real power saving for the whole session — no interaction, no gating, no
      way for it to cost a coach a tap. Our current UI is mostly white, which is
      the worst case on OLED. It does nothing on an LCD phone (SE, XR, 11),
      where the backlight is uniform regardless of what's drawn. Worth saying
      that plainly wherever it's offered rather than implying a universal win.
- [ ] **Rename "Advanced Settings" → "App Settings", split basic vs advanced.**
      The screen has grown well past "advanced" (display density, player
      numbers, field geometry, sync cadence, battery) and the name now
      discourages coaches from finding settings they'd actually want. Keep one
      screen, organised into a basic section (the things a normal coach should
      touch — display, battery, dark mode) and an advanced section (narration
      A/B knobs, auto-line priority order, field thresholds). Touches
      `settings/advancedSettings.js` (the declarative `SCHEMA` array already
      groups fields, so this is mostly regrouping plus a section divider) and
      the menu label in `game/gameScreenPanels.js` (`#menuSettings`). Pairs
      naturally with the dark-mode session, since that adds a setting.
- [x] **Black standby screen between/during points** — *shipped in 2.2.0
      (branch `standby-screen`, merged 2026-09-20)*, to the design settled
      2026-08-09 (kept below). Tap ☀ in the game header for a `#000` overlay showing the score
      and, between points, the next-point countdown; tap anywhere to return,
      and that tap is swallowed (exit on `click`, overlay keeps intercepting
      through its fade). The release-the-wake-lock toggle moved to
      press-and-hold on the same button, with a confirming toast. Mirrors the
      header via a MutationObserver, so zero extra wakeups; the battery report
      gains a `Standby screen:` line. ARCHITECTURE.md § Standby screen,
      docs/dev-notes/standby-screen.md, `tests/scenarios/15-standby-screen.spec.ts`.
      **Idle timeout shipped in 2.4.0** (branch `standby-timer`, merged
      2026-09-23; the open question below, resolved): after `power.standbyIdleSec` idle a toast
      counts down five seconds, then a non-swallowing fade-in any tap cancels;
      gated for the Active Coach mid-point, any open dialog, and the mic;
      press-and-hold ☀ toggles it. ARCHITECTURE.md § Standby
      screen. The biggest OLED saving available, and a better between-points
      display than the full UI anyway.
  - **Trigger:** repurpose the ☀ indicator in the game header (added by the
    `battery` branch) to enable/disable standby, with a toast confirming the new
    state on each tap.
  - **During a point:** show the score and "Tap to return", nothing else. No
    game clock, no point clock — the less lit area the better, and neither is
    needed while standing on the line.
  - **Between points:** also show the countdown timer for starting the next
    point, which is the one number that matters in that window.
  - **Tap anywhere returns** to the full UI, and that first tap must be
    *swallowed* — it exits standby without also firing whatever control sits
    underneath, or coaches will record phantom events on wake.
  - Dim toward true black (`#000`), not grey: on OLED the saving scales with how
    little light is emitted, and a grey scrim over a white UI leaves most of it
    lit.
  - **Open question:** what puts it *into* standby — only an explicit tap on the
    ☀, or an idle timeout once enabled? An idle timeout is the bigger win but
    needs gating (never for the Active Coach mid-point on offense; fine between
    points, on defense, or for a Line Coach / viewer). Start with the explicit
    tap, which has no failure mode, and consider the timeout after field use.
  - Composes with the wake lock rather than replacing it: the lock keeps the
    screen alive, standby makes keeping it alive cheap.
- [x] **Compact / roomy density toggle for Full PBP**
  - Inline icon button in the Full PBP header (between mode pill and Undo) toggles between "roomy" (default — build-207 numbers: min-height 48, margin 6, name padding 8/10, action padding 7/10) and "compact" (build-206: min-height 40, margin 4, name padding 6/8, action padding 5/10).
  - Persisted per-device in localStorage as `breakside_full_pbp_density`, applied as a `density-compact` class on `.panel-playByPlayFull`.
  - Mini-log absorbs the resulting slack either way (`.full-pbp-log-reserve` is `flex: 1 1 auto`).

---

## Quick Reference

### Testing Auth Locally

```bash
# Auth is REQUIRED by default (since the review program's F1 hardening).
# For local dev with auth disabled, either use the helper (recommended —
# isolated data copy + free port + CORS *):
./scripts/dev-backend.sh

# ...or disable auth explicitly:
cd breakside_server && BREAKSIDE_AUTH_REQUIRED=false python3 main.py

# Test with auth enabled (the secret must be the real one, at least 32
# bytes; anything shorter refuses the start. ARCHITECTURE.md § Token verification)
BREAKSIDE_AUTH_REQUIRED=true SUPABASE_JWT_SECRET=<the-project's-jwt-secret> python3 main.py

# Run auth tests
pytest test_auth.py -v
```

### Deploy Commands

```bash
# Local dev server
./scripts/dev-server.sh            # serves on http://localhost:3000

# Deploy to staging (working directory, no commit needed)
# ALWAYS pass a short version description as the argument — it's written
# into version.json as `deployLabel` and shown in the staging Online/About
# overlay so you and other testers can visually confirm which build is
# live (especially useful when rapidly iterating).
./scripts/deploy-staging.sh "test audio narration v2"

# Deploy PWA to production (via GitHub Actions)
git push origin main

# Force PWA cache refresh
# Edit service-worker.js: increment cacheName (e.g., 'v8' → 'v9')

# Deploy API to EC2 (push main first; the box pulls from origin)
ssh breakside 'sudo bash -s' < scripts/deploy-backend.sh
```

### Supabase Dashboard

- Project: https://mfuziqztsfqaqnnxjcrr.supabase.co
- Auth settings: Dashboard → Authentication → Settings
- User management: Dashboard → Authentication → Users
- **Important:** Set Site URL to `https://www.breakside.pro` for email redirects

### Backend: CORS headers on unhandled 500s (from staging shakedown, 2026-07-03)

Both shipped as G2 (branch `g2-backend-hardening`; tests in
`breakside_server/test_error_handling.py`; ops rule documented in
ARCHITECTURE.md § Data Directory Structure). Requires the usual EC2 backend
restart to take effect after merge.

- [x] An unhandled exception in FastAPI returns a bare 500 **without CORS
      headers** (Starlette's ServerErrorMiddleware sits outside CORSMiddleware),
      so browsers block the response and fetch rejects with a TypeError
      ("Load failed" on Safari) — the client can't tell a server bug from a
      network drop. Add an exception handler / middleware ordering fix so
      error responses carry CORS headers. Confirmed in the wild 2026-07-03:
      a PermissionError 500 on game sync surfaced in Safari as "Load failed"
      with no status code, costing three diagnosis round-trips.
      → Done: `Exception` handler in `main.py` returns 500 JSON with CORS
      headers mirroring the middleware config (origin allowlist + credentials).
- [x] **Version-backup write failure shouldn't 500 the whole sync.** The
      2026-07-03 staging incident was a root-owned `versions/` dir under one
      old game in `/var/lib/breakside/data/games/` (PermissionError in
      `atomic_write_json`) failing every sync of that game. Consider: log
      loudly + still accept the game state (or return a structured error),
      and add a startup ownership/writability check over the data tree.
      → Done: backup write degrades (loud `VERSION BACKUP FAILED` log, sync
      still succeeds); `assert_data_dir_writable()` runs at startup (fail-fast
      on the data dir, prominent ERROR for unwritable nested dirs).
