# Polling optimisation and the solo-coach backoff

Status: shipped (branch `polling-opt`, F1 to F4 merged and deployed; verified from git 2026-08-24). Mechanism in ARCHITECTURE.md § Power Management and POLLING_OPTIMIZATION.md. This note is what those do not say. The section on the e2e trap was last verified 2026-12-30.

## The correction that unlocked F4

The brief and the `ping_controller` docstring both said roles expire 30 s after the last ping. They expire at **120 s** (`STALE_TIMEOUT_SECONDS`, raised from 30 because mobile browsers freeze `setInterval` on hidden pages and pocketed phones were losing roles). That made a 10 s solo cadence twelve times under the floor rather than three, which turned the solo-coach backoff from speculative into the best remaining item. Both docstrings were corrected.

## Three constraints the backoff forced

All three are now in ARCHITECTURE § Power Management; the short form so nobody re-derives them:

1. Cadence must be chosen atomically with recording the ping, or the coach who just made the game multi-coach is the one told to poll slowly.
2. Handoff expiry cannot be a constant; it is twice the holder's recorded interval, or a backed-off holder can lose a role without ever seeing the prompt.
3. One user on two devices is guarded, not supported. Connected coaches are keyed by user id, so two instances collapse to one and both would back off. The user chose to keep user-id keying; TODO.md carries the item.

## The e2e trap this created

Specs that drive "coach B" purely through the API never make B a *connected* coach, so the page under test stays backed off and any assertion about reacting quickly is really measuring discovery latency. That silently broke scenarios 03 and 09. Fix: ping as B and synchronise on `waitForMultiCoachSeen()` in `tests/helpers/controllerApi.ts`. Also, the e2e backend runs `BREAKSIDE_STALE_TIMEOUT=5`, so production's 10 s solo cadence would expire roles every interval there; the cadences are scaled to 1000/200 ms in `tests/helpers/constants.ts` and fed to the backend from `playwright.config.ts`.

Three races were left in the specs that do this. All of them are closed by helpers in the same file:

- **B arrives after the page has its own roles** (`waitForPageRoles()`). The page's first ping goes out 5 s after a game opens, the cadence of a coach without a role, and 5 s is also how long the e2e backend remembers a coach. A B who pinged once before that had 13 to 40 ms to spare in about half of the runs. A little later than that, and the spec waited 20 s for somebody who was gone.
- **A role moves to B in one step** (`takeRoleFrom()`), not by a release and a claim. In between nobody holds it, and a page that pings just then says "You no longer hold ..." and never names the new holder.
- **The server has the page's answer before the next request goes out** (`answerHandoff()`). The page takes the question away at the press of the button and sends the answer then. Until it arrives the hand-off is pending, and the server refuses another one with a 409.

## The ping away from the game screen

Seen 2026-12-31. The ping stops on every screen that is not the game's (`manageControllerPolling`, `screens/navigation.js`), so a coach who opens the roster from the game is away for the others after a while. Two things follow that are easy to miss:

- **One account on two phones: the other phone slows down.** The latch that keeps a phone at the fast interval goes by accounts (`multiCoachSeen`, `game/controllerState.js`). With one account it is never set, and the phone that stays in the game pings every 10 s until the other one is back. Whatever it learns from the ping can take that long.
- **A ping does not mean that the game screen is showing.** A phone that is locked on the roster and taken out again pings there too: the wake recovery starts the ping for the game that is on, whatever the screen, and the next change of screen stops it.

## Tuning knob

If discovery latency (a solo coach is up to one slow interval late noticing an arrival) matters in the field, `BREAKSIDE_PING_INTERVAL_SOLO` tunes it server-side with no client deploy.
