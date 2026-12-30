# Breakside Comms — Roadmap

> **Status**: design draft. **Phase 0 (team mailing lists) shipped to production on 2026-09-11** (branch `team-mail`, merged as 71de777); the DNS records and the box environment are the last two steps, tracked in the private ops runbook. Everything from [Vision](#vision) down is the larger plan for a fresh session to take on **team communications** as a major new pillar of Breakside, separate from the stats-tracking core.
>
> The main [TODO.md](TODO.md) tracks the existing stats app. Comms is large enough — and orthogonal enough — to live in its own doc until a meaningful MVP ships. When the first v1 milestones land, the headline items will be backported to TODO.md and this doc will become the canonical detail reference.

---

## Phase 0 — Team mailing lists (`@team.breakside.pro`)

> A deliberately small first step toward the Comms vision: admin-managed email
> lists that replace Google Groups for a youth team. Google Groups fails us
> twice over — some parents refuse Google tools, and some school-district
> addresses reject Google Groups mail outright. Plain email lists on our own
> domain sidestep both. Everything here is email; nothing in the app changes
> for players or parents, who keep using whatever mail client they have.

### What it is

- Every team gets a set of list addresses under **`team.breakside.pro`**, keyed by a coach-chosen team slug (`cudo`): `cudo@`, `parents-cudo@`, `coaches-cudo@`, `staff-cudo@`, optionally `players-cudo@`.
- Every player gets an alias address, `alice-cudo@`, disambiguated as needed. Mail to it goes to the player (if they have an address), **all** of that player's guardians, and **all** coaches — the email form of the pseudo-DM rule.
- Only addresses in the team's directory may post. Mail from anyone else is **quarantined**, never bounced (bouncing to unknown senders is backscatter), and coaches get a digest with release/discard links.
- A coach-only admin screen in the PWA (reached from Team Settings) manages the slug, the directory, per-list policy, the quarantine queue, and a delivery log.

### Why a subdomain

The apex `breakside.pro` MX points at Google Workspace, which is how `help@breakside.pro` works; DNS allows one MX per name, so the apex cannot be split between Google and a list relay by recipient. Lists therefore live at `team.breakside.pro`: one additive MX record, zero risk to the support address, DMARC reports keep flowing. Moving to the apex later (with `help@` becoming a one-member open list relayed by the same code) is possible once the relay has proven itself for a season. That move is now designed as [Phase 0.5](#phase-05--per-team-subdomains-and-the-apex-teamcudobreaksidepro-cudobreaksidepro).

### Architecture

- **Inbound**: SES email receiving (us-east-1). A receipt rule for `team.breakside.pro` stores the raw MIME in S3 and notifies an SNS topic; an SQS queue subscribes. The API box **long-polls the queue** from a background task in the FastAPI lifespan, fetches the object, applies policy, relays. No inbound webhook, no port 25 on the box; SES does spam/virus scanning first; if the box is down, mail waits in the queue.
- **Outbound**: SES `SendRawEmail` from the box. `team.breakside.pro` verified with Easy DKIM and a custom MAIL FROM (`bounce.team.breakside.pro`) so SPF aligns too. Bounces and complaints flow as identity notifications to the same queue and are recorded per contact; SES's feedback *emails* are off, since a DSN is addressed to the From (the list address) and would come back as a post.
- **From rewriting** (the non-obvious part): Yahoo/AOL/Apple publish DMARC `p=reject`, so relaying `From: parent@yahoo.com` unchanged gets rejected everywhere. Like Google Groups, we rewrite:

  ```
  From: "Bob Smith via Parents CUDO" <parents-cudo@team.breakside.pro>
  Reply-To: <per list policy: original author, or the list — plus the author when they are not on the list>
  List-Unsubscribe: <mailto:coaches-cudo@team.breakside.pro?subject=unsubscribe%20parents-cudo>
  Subject: [CUDO Parents] Carpool for Saturday
  List-Id: <parents-cudo.team.breakside.pro>
  X-Breakside-List: parents-cudo
  Precedence: list
  ```

  `Message-ID`, `In-Reply-To`, `References`, attachments and HTML pass through untouched so threads stay intact.
- **Policy, in order**: drop loops (our own `X-Breakside-List`, `Precedence: list`/`bulk`, `Auto-Submitted`) and automated mail (delivery reports, `mailer-daemon`/`postmaster`, the null sender); resolve the slug → team; look up the sender's address in the directory (unknown → quarantine); check the list's post policy (forbidden → quarantine, different reason); expand recipients (the author included, as on any list), dedupe, honor per-contact opt-outs; relay; log with the SES auth verdicts.
- **Loop/abuse guards**: never relay from a list address; recipient cap; per-sender hourly cap; oversize (SES limits) → notify the (known) sender.
- **Transport abstraction** so nothing needs AWS locally: `ses` in production, `file` (writes `.eml` to an outbox dir) for dev and tests, plus a dev-only endpoint that accepts a raw MIME body as if it had arrived from the queue.

### Data (server-side, coach-only, under the data dir so backups cover it)

```
data/mail/_slugs.json                      # slug → teamId (global, for inbound routing)
data/mail/{teamId}/directory.json          # slug, contacts, lists, settings
data/mail/{teamId}/log/{YYYY-MM}.jsonl     # one line per relayed/quarantined message
data/mail/{teamId}/delivery/{YYYY-MM}.jsonl  # per-recipient delivery facts per send, kept ~3 months
data/mail/{teamId}/quarantine/{id}.json    # pending items (raw stays in S3, 30-day lifecycle)
```

- **Contact**: `{id, kind: coach|guardian|player|manager|other, name, email, playerIds[], alias, status: active|paused|alumni, optOut[], bounce: {at, kind}|null}`. Coaches are **derived live from team memberships** (never entered), so that list is never stale.
- **List**: `{slug, kind, enabled, postPolicy, subjectTag, replyTo: author|list}`. Defaults below.
- **Slug**: `[a-z0-9]+(-[a-z0-9]+)*`, 2–24 chars, globally unique, reserved words blocked (`help`, `admin`, `postmaster`, `abuse`, `noreply`, `www`, `mail`, `bounce`, and every list prefix). Player aliases: ASCII-folded first name, disambiguated `alice-b` / `alice2`, coach-editable, may not equal a list prefix.

| Address | Delivers to | May post (default; settable) | Reply-To default |
|---|---|---|---|
| `<slug>@` | everyone | coaches, managers, guardians | the coaches list |
| `parents-<slug>@` | guardians + coaches | guardians, coaches | the list |
| `coaches-<slug>@` | coaches | anyone on the team | the list |
| `staff-<slug>@` | coaches + managers | anyone on the team | the list |
| `players-<slug>@` | players + coaches (always copied) | players, coaches | the list |
| `<alias>-<slug>@` | player + their guardians + all coaches | anyone on the team | the list |

`players-<slug>@` is **off by default** (team toggle) — the same age-gating call as the in-app players channel. `<slug>@` replies go to the coaches list on purpose: reply-all storms are the top complaint about team lists, and a parent's reply to an announcement is almost always a question for the coaches.

### Erasure and privacy

- `erase_player` gains a hook: remove the player's contact and alias, remove guardians linked **only** to that player, scrub alias/address from the log lines and the delivery records.
- `privacy.html` gains a line: coaches may enter player and guardian email addresses; only coaches see them; player erasure deletes them.
- Directory endpoints are coach-only (`require_team_coach`); nothing mail-related is ever returned to viewers.

### Ops (breakside-ops, never here)

SES identity + DKIM + MAIL FROM, S3 bucket, SNS topic, SQS queue, receipt rule set, IAM policy additions for the box's instance role, the env vars in `/etc/breakside/env`, and the DNS records at PairNIC. Set up by `scripts/setup-mail-aws.sh` (parameterized; no identifiers in the public repo) and recorded in `breakside-ops` (`INVENTORY.md`, `runbooks/team-mail.md`).

### Work list

- [x] Storage: `storage/mail_storage.py` (slug index, directory, lists, log, quarantine) + tests
- [x] Policy + rewrite engine: `mail/policy.py`, `mail/rewrite.py`, `mail/addresses.py` (pure, fixture-tested with `.eml` files)
- [x] Transports: `mail/transport.py` (`ses`, `file`, `none`)
- [x] Inbound: `mail/inbound.py` (SQS poller in the lifespan, S3 fetch, bounce/complaint handling)
- [x] API: `routers/mail.py` — directory CRUD, lists, quarantine release/discard, log, "send test message"; dev-only raw-inbound endpoint
- [x] Erasure hook + privacy line
- [x] PWA: `teams/teamMail.js` screen (slug, directory with "import from team members", lists, quarantine, log, bounces) + Team Settings entry point
- [x] `scripts/setup-mail-aws.sh` + DNS record list; ops notes to breakside-ops
- [x] ARCHITECTURE.md § Team mailing lists; `boto3` in requirements
- [x] Directory search on the admin screen + `…/mail/lookup` (2026-10-27, branch `mail-search`; asked by POST since 2026-12-30): finds a person by any address, linked player or note, and says what the relay would do with mail from an address, event lists included; log senders click through to it. The text filter does not reach inside event cards
- [x] Publish the DNS records and set the box environment (ops runbook checklist, 2026-09-12); field-tested through the fall season. The apex cutover is Phase 0.5 below
- [x] Event lists (`<slug>-<event>@`, 2026-11-02, branch `event-mail`): a roster subset plus pickup players with any number of parent addresses, linked to a tournament event to copy its roster; see ARCHITECTURE.md § Team mailing lists "Event lists"
- [x] Delivery tracking (2026-11-10, branch `mail-delivery`): each message's delivery per recipient (delivered and how long it took, delayed, bounced, no report) from SES delivery and delay events, on the activity rows; every send id of a list over 50 is logged; see ARCHITECTURE.md § Team mailing lists "Delivery tracking". Needs the configuration set's event types widened (`setup-mail-aws.sh apply`). Shipped as 2.23.0 on 2026-11-11
- [ ] Held messages, many at once: a way to discard several held messages together, and in the held list the ones from people in the directory first (`knownSender` on the item). One by one is fine for the few a team usually has; a team that strangers write to can have up to 500 waiting
- [ ] The activity log on a phone: six columns side by side, so that dates, list names and subjects break in the middle of words. Two lines for each message would read better
- [ ] With the next backend release, in `mail/relay.py`, what it writes to coaches:
  - three sentences say "Contacts" where the screen says "Directory": the refusals for a list with no working address and for "Add & deliver" (`RELEASE_REFUSALS`, `_release`), and the notice that there is no room for more held messages (`_notify_full`)
  - the notice of a message held for some other reason does not say that its sender is not in the directory, or that it could not be confirmed who sent it, as the screen does (`_about`)
  - the notice of a paused contact's message says that the address is not in the team directory (`REASON_TEXT`, `unknown-sender`); it is there, but not active
  - the notice that there is no room says that the activity log lists what was discarded, which it does only while the day's rows last (`MAX_UNSENT_ROWS_DAILY`): give these rows a count of their own, or say it as it is
- [ ] Strip the author's stale authentication headers on relay (`ARC-*`, `Authentication-Results`, `Received-SPF`, `X-Google-DKIM-Signature`, `X-Gm-*`, `X-SES-*`): they are passed through today and no longer verify once From and Subject are rewritten. Not shown to hurt delivery, but a strict filter has no reason to see a broken signature chain (`STRIP_HEADERS` in `mail/rewrite.py`)
- [ ] One Message-ID per message for a list over 50: SES replaces the Message-ID with its own on every send call, so recipients past the fiftieth get a different id from the first fifty and replies thread inconsistently for them. Options: a `References`-safe workaround is not obvious; measure whether it matters before building anything

### Later (not Phase 0)

- `captains-<slug>@` (needs a captain flag), per-coach list-address override, SES suppression-list management from the admin page, an archive with retention beyond 30 days. (`help@` on the apex is now Phase 0.5.)

---

## Phase 0.5 — Per-team subdomains and the apex (`team@cudo.breakside.pro`, `cudo@breakside.pro`)

> Designed 2026-11-07, shipped as 2.21.0 and cut over in production on 2026-11-08 (branch `mail-subdomains`). Phase 0's addresses put the team's slug in
> the local part (`parents-cudo@team.breakside.pro`) because one subdomain
> needed one MX record and the apex was Google's. Both constraints can go:
> a wildcard MX gives every team its own subdomain, and verifying the apex in
> SES lets the relay own `breakside.pro` itself, `help@` included. The old
> spellings keep working forever; the new ones are added, then preferred.

### Addresses

| Today | New form (both accepted) |
|---|---|
| `cudo@team.breakside.pro` | `team@cudo.breakside.pro`, and `cudo@breakside.pro` |
| `parents-cudo@`, `coaches-cudo@`, `staff-cudo@`, `players-cudo@` | `parents@cudo.…`, `coaches@cudo.…`, `staff@cudo.…`, `players@cudo.…` |
| `alice-cudo@team.breakside.pro` (player alias) | `alice@cudo.breakside.pro` |
| `cudo-states@team.breakside.pro` (event list) | `states@cudo.breakside.pro` |
| (none; Google) | `help@breakside.pro`, `postmaster@`, `abuse@` → system forwards |

The subdomain form is less ambiguous than the current one: the team is named
by the domain, so the longest-suffix slug match in `parse_local_part` and the
cross-team event-versus-alias check are only needed for the legacy spelling.
The one new rule is **within a team**: a player alias, an event name and the
word `team` share one namespace, so an alias may not equal an event name
(storage refuses both directions; check live directories for an existing
clash before switching the display). `cudo@cudo.breakside.pro` may as well
resolve to "everyone" too, since people will guess it.

### Code (small, because the legacy local part stays the internal key)

The activity log, quarantine records, `X-Breakside-List`, the release path
and the slug index all store `parents-cudo`. Leave that alone and translate at
the edges:

- **Inbound**, `relay.target_locals`: accept three recipient domains — the
  list domain (`team.breakside.pro`), `<slug>.<base>` and the bare base — and
  turn each into the canonical local part. A new `BREAKSIDE_MAIL_BASE_DOMAIN`
  (default empty) switches the extra shapes on, so a self-hoster with only a
  `team.` subdomain is unaffected.
- **System forwards**: `BREAKSIDE_MAIL_FORWARDS="help=<addr>,postmaster=<addr>,abuse=<addr>"`,
  resolved on the base domain before the slug rules. Policy is "open, one
  member": no directory check, no quarantine (strangers writing in is the
  point), From rewritten to `"Name via Breakside Help" <help@…>` with
  Reply-To the author and the To header preserved (Gmail picks the "send as"
  identity from To, so replying from the support address keeps working).
  Drop DMARC failures outright rather than hold them (nobody reviews a
  quarantine for `help@`); skip the `Precedence: bulk` loop check for
  forwards (DMARC aggregate reports are addressed here and some carry it);
  log a bounce of the forward target without suppressing delivery, since it
  has no contact record. RFC 2142 wants `postmaster@` and `abuse@` to work
  for a sending domain; with the apex on SES they would otherwise be dropped
  as unknown.
- **Outbound**, `addresses.address`: render the preferred spelling. Every
  `directory.py` view (`addresses`, `playerPattern`, `eventPattern`, per-list
  `address`), From, Reply-To, `List-Unsubscribe` and the test message follow.
  **Keep `List-Id` as it is** (`parents-cudo.team.breakside.pro`): it is an
  identifier, not an address, and parents filter on it.
- **Loop guard**, `policy.loop_reason`: "From is at our domain" becomes
  "From resolves to one of our lists", or a note from `help@` to a list would
  look like a loop.
- **Reserved words**: add every hostname that exists in the zone (`api`,
  `staging`, …), since the wildcard will not cover them; from now on any
  mailbox or alias created on the apex elsewhere must be reserved here too,
  because slugs compete with it at `@breakside.pro`.
- **PWA / docs**: the slug-creation preview and pattern hints in
  `teams/teamMail.js`, the Email Lists paragraph in `docs.html`, README.
- **Tests**: parse and render tables in `test_mail_rules.py`; an end-to-end
  envelope case per new shape and one forward case in `test_mail.py`.
- **Switching the display** is a deploy-time decision once the DNS below is
  live; both forms resolve forever, so nothing a parent saved stops working.

### Infrastructure (the real work; identifiers and the checklist live in breakside-ops)

1. **Wildcard MX**: `*.<base>  MX 10 inbound-smtp.<region>.amazonaws.com.` —
   one record for every present and future team. The zone's DNS provider must
   accept `*` as a host; if it does not, the fallbacks are one MX per team by
   hand (fine for a few teams, not self-serve) or moving the zone to Route 53.
   A wildcard means SES accepts mail for any typo subdomain; the relay already
   drops those as `unknown-address` at a tenth of a cent per thousand.
2. **SES identity for the base domain**: Easy DKIM (three CNAMEs at
   `<token>._domainkey.<base>`, which do not clash with a Workspace key at
   `google._domainkey`) and a MAIL FROM of `bounce.<base>` (its own MX and SPF
   TXT); the apex SPF record is untouched. SES documents that subdomains
   inherit the parent identity's verification and settings, so
   `team@cudo.<base>` is signed `d=<base>` and relaxed DMARC alignment
   accepts it — confirm with a DMARC checker before switching the display.
   Bounce and complaint notification topics on the new identity, feedback
   emails off, exactly as for the list domain. `scripts/setup-mail-aws.sh`
   grows a second identity.
3. **Receipt rule**: add the recipient `.<base>` (SES: a leading dot matches
   every subdomain and not the parent) and `<base>` itself.
4. **The apex MX moves from Google to SES.** This is what makes
   `cudo@breakside.pro` native and puts `help@` on the relay. Trade-offs,
   accepted 2026-11-07: Google's inbound spam filter no longer sits in front
   of the support address (SES scanning plus the recipient's own filter
   remain), and `help@` now depends on the API box — mail waits in the queue
   for up to 14 days during an outage, which is exactly when people write to
   it. The Workspace alias stays in place so flipping the MX back is the
   rollback. The alternative considered was a Workspace default-routing rule
   sending non-recognized apex addresses to SES's inbound endpoint; rejected
   because it hides a load-bearing setting in a console outside the repos
   and leaves `help@` as a fact about one Workspace rather than a feature.
5. Later, with the base domain verified in SES, replies from `help@` can be
   sent through SES SMTP, closing the known `Return-Path` mismatch noted in
   the ops runbook.

### Work list

- [x] DNS provider accepts a wildcard MX host (2026-11-08); TTL is zone-wide there, lowered for the cutover
- [x] `addresses.py`: multi-domain parse + preferred render; in-team alias/event/`team` uniqueness; zone hostnames reserved; tests (branch `mail-subdomains`)
- [x] `relay.py` / `policy.py`: three recipient shapes, system forwards, loop guard by resolution
- [x] `config.py`: `BREAKSIDE_MAIL_BASE_DOMAIN`, `BREAKSIDE_MAIL_ADDRESS_STYLE`, `BREAKSIDE_MAIL_FORWARDS`; `breakside_server/README.md` env table
- [x] `directory.py` views, `teams/teamMail.js` previews, `docs.html`, README, ARCHITECTURE.md § Team mailing lists
- [x] `scripts/setup-mail-aws.sh`: second identity, receipt-rule recipients, DNS printout (`MAIL_BASE_DOMAIN=…`)
- [x] Ops (2026-11-08): base identity verified, wildcard MX, DMARC PASS on the subdomain From, forwards in the env, apex MX flipped (runbook checklist in breakside-ops)
- [x] Field test on the maintainer's team in both spellings, display switched to the new form, help@ and <slug>@breakside.pro relayed (2026-11-08)

---

## Vision

Breakside today is a stats app. Comms turns it into the **single tool a youth ultimate team uses** for everything: stats, scheduling, surveys, carpools, emergency alerts, and the day-to-day chat that today is fragmented across Slack, Discord, GroupMe, group SMS, email, and TeamSnap.

The pitch isn't "another chat app." It's:

- **Opinionated and safe by default.** SafeSport-aligned rules are baked in — no coach can have a private 1:1 conversation with a youth player or a parent. Channels and audit logs are structured so that the *right* adults see the *right* messages without any setup.
- **First-class for the team's actual workflow.** Seasons, events, rosters, carpools, RSVPs, polls — all native, not bolted on with bots.
- **Integrated with Breakside stats.** Live game scores in `#announcements`, player stat-line chips in chat, post-game auto-summaries, eventual video highlights per player.
- **Privacy-respecting.** Parents who refuse to use Google tools (real cohort) get a system that doesn't depend on Google. Phone-number onboarding. Photo opt-out enforced. Audit logs immutable.

## Non-goals (explicit)

- **No true DMs in v1.** No player↔player, no parent↔parent, no coach↔coach private chat. The only "DM-like" surfaces are pseudo-DMs that auto-include the right adults.
- **No cross-team / cross-organization messaging.** Captain-of-our-team chatting with captain-of-their-team is out of scope. Stays within one team.
- **No user-created channels in v1.** Channel taxonomy is system-managed.
- **No federation, no public channels, no share-by-link.** Membership is always explicit and identity-verified.
- **No native iOS/Android wrapper in v1.** PWA only. This caps emergency-alert delivery (no Critical Alerts on iOS, no full-screen intent on Android) — SMS is the override channel for true emergencies. Native apps are a v2 conversation.

---

## User & identity model

Three user types in the system:

| Type | Account | Role on a team |
|---|---|---|
| **Coach** | Existing (Supabase auth) | Coach on team membership |
| **Player** | **New for v1**: first-class user account. Folds in the long-deferred [player↔user linking](TODO.md#player-features) work. | Player on team membership |
| **Guardian** | **New for v1**: first-class user account. Linked to one or more players on a team. | Guardian on team membership |

**Per-team sub-roles** layered on top:

- `head_coach` — moderation powers, audit log access
- `assistant_coach` — regular coach
- `parent_coordinator` — guardian promoted to coach-level posting on `#announcements` (settable)
- `team_captain` — player promoted to coach-level posting on `#announcements` (settable)

**Multiple guardians per player** is fully supported. A player can have any number of guardian accounts linked (divorced parents, grandparent, godparent, etc.). All linked guardians receive coach↔player pseudo-DM copies.

**Onboarding**: phone-number-based.
- Phone is the primary identifier (Twilio Verify or Supabase Phone Auth on the verification leg).
- Email captured for echo/recovery, optional but recommended.
- Display name + avatar in profile; coaches can set a placeholder display name for players who don't have accounts yet.
- An invited user gets an SMS with a join link → app open → phone verify → joins the team in their assigned role.

**COPPA punt**: player accounts are 13+. Under-13 players are represented in the roster but cannot have their own account — their guardian(s) act on their behalf. The `#players` channel is hidden (or read-only — TBD) for teams where any active player is under 13, unless the head coach has explicitly enabled it.

## Hard rules (non-negotiable, server-enforced)

These live in the server's authorization layer (Postgres RLS policies if Supabase, or FastAPI middleware), **never** trusted to the client:

1. **No true 1:1 DMs exist in the app.** No private channel can have exactly two members. The minimum-membership rule is enforced on channel creation.
2. **No coach↔player private channel.** Any coach-initiated message to a player creates (or reuses) a pseudo-DM channel that *automatically* includes:
   - The player
   - **All** of the player's guardian accounts
   - **All** coaches on the team
3. **No coach↔parent private channel.** A coach-initiated message to a guardian creates a pseudo-DM channel that automatically includes:
   - The guardian
   - **All** coaches on the team
   - (NOT the other guardians of that guardian's player by default — see Open Q1)
4. **Coaches can read any channel on their team.** `#players` looks player-only to the players, but coaches see it. This is surfaced *prominently* in the channel description ("Coaches can read this channel").
5. **Coaches can post to any channel.** No channel is coach-restricted on the write side.
6. **Audit log is immutable.** Captures every message (including edits and deletes with full diff), photo upload, channel membership change, role grant/revoke, emergency broadcast (with delivery roster), survey response, and login event. Head coaches and Breakside admins can view; nobody can purge. Soft-delete only.
7. **Photo opt-out is honored at upload time.** Three states per player (set by guardian):
   - `allow` — photos OK in any team-visible channel
   - `watermark` — photos containing this player are auto-watermarked "Do Not Post / Do Not Share" before delivery
   - `block` — photos containing this player cannot be uploaded to team channels at all
   v1 enforcement is honor-system on which photos contain which player; the uploader is shown the warning and must confirm. The override is audit-logged. (v2: ML-based face detection.)
8. **No share-by-link for channels.** Every join is by explicit invite to an identified phone number.

These rules apply uniformly to all coaches, including head coaches and Breakside admins. A coach who is also a parent of a player on the team operates in whichever role the action invokes; the audit log tags it.

---

## Channel taxonomy

System-managed channel set. v1 has no user-created channels.

### Permanent team channels

Created at team creation; enable/disable per channel by head coach (some are non-disableable).

| Channel | Who's in it | Who can post | Notes |
|---|---|---|---|
| `#announcements` | Everyone on team | Coaches by default; team setting toggles captains and parent_coordinators to coach-level posting (default ON in v1; approval-queue flow deferred to v1.1+) | Cannot be disabled |
| `#coaches` | Coaches only | Coaches | Replaces the need for coach↔coach DMs in v1 |
| `#parents` | Coaches + all guardians | Coaches + guardians | |
| `#team-chat` | Everyone | Everyone in channel | |
| `#players` | Coaches (read) + players | Players + coaches | Disabled by default. Head coach enables. **Always coach-readable** — surfaced in description. |
| `#carpool` | Coaches + guardians | Coaches + guardians | |
| `#emergency-alerts` | Everyone | Coaches only | Cannot be disabled. Cannot be muted by recipients. See [Emergency broadcast](#emergency-broadcast) below. |

### Pseudo-DM channels (auto-created on first message)

These look like DMs in the UI but have ≥3 members enforced server-side. Header always shows full membership (e.g. "Coach Dave, Alice, Alice's guardians Bob & Carol, Coaches Eve, Frank, Grace").

- **Coach → Player pseudo-DM** (or player → any coach): coach + player + **all** of player's guardians + **all** coaches on the team
- **Coach → Guardian pseudo-DM** (or guardian → any coach): guardian + **all** coaches on the team
- **No coach↔coach pseudo-DM**: use `#coaches`
- **No player↔player or guardian↔guardian pseudo-DM**: use `#team-chat` or appropriate group channel

Pseudo-DM "subject lines" are optional but encouraged (e.g. "About Alice's travel for Saturday").

### Per-event channels

When an Event is scheduled (game, practice, tournament, team dinner, fundraiser), an event channel auto-spawns:

- Naming: `#sat-aug-12-vs-flying-circus` (event date + label, slugified)
- Members: everyone on the team by default; head coach can restrict (e.g. tournament travel squad only)
- Posting: open to all members
- Carpool/hotel sub-threads or sign-up surveys can be pinned in the channel header
- **Auto-archive 96 hours after event end** — channel becomes read-only but remains visible and searchable
- Head coach can un-archive at any time (for "the photos are finally posted, a month late" scenarios)

### Season archive

When a season ends, all that season's channels become read-only. Members can still read; nothing new can be posted. Starting a new season **does not** copy message history (see [Seasons](#seasons-and-the-season-copy-flow) below).

---

## Threading

Slack-style, one level of nesting:

- Thread view opens in a side panel.
- Each thread reply has a "Also post to channel" checkbox (default off).
- No nested threads.
- Reactions on individual messages, in-thread or in-main.
- Edit/delete: soft-only. Audit log holds the full diff. Edited messages show an "edited" tag in the UI.

---

## Notifications

Push delivery: **web push (VAPID)** to PWA installs on iOS 16.4+ and Android. Email and SMS echo as alternate paths (see [Echo](#echo-to-email-and-sms) below).

### Defaults

| Channel | Default | Tunable by user? |
|---|---|---|
| `#emergency-alerts` | Push + sound + vibrate; SMS + email forced ON | **No — cannot be muted** |
| `#announcements` | Push + sound on every message | Yes (mute), but a "you've muted announcements" banner appears in-app until unmuted |
| `#coaches`, `#parents`, `#team-chat`, `#carpool` | Push for @-mention, badge-only otherwise | Yes |
| `#players` | Badge-only | Yes |
| Per-event channels | Push on first message, badge-only after | Yes |
| Pseudo-DM channels | Push to all parties on every message | Yes (per-channel mute) |
| Surveys/polls targeted at you | Push on creation, push reminder T-24h if unresponded | Yes (reminders only) |

### Quiet hours

Per-user quiet hours setting (e.g. 10pm–7am) that suppresses push notifications for non-emergency channels. `#emergency-alerts` ignores quiet hours. Default off in v1; settable per user.

---

## Emergency broadcast

The "lightning is here, come get your kids" / "your kid sprained an ankle, meet me at UrgentCare" surface. The single most-important youth-team feature.

### UI

Distinct red "Emergency Alert" button on the coach UI, separate from the regular message composer. Tapping it opens a sheet:

1. **Template picker**: Weather / Injury / Travel disruption / Logistics / Custom
2. **Audience scope**:
   - All guardians (default for Weather, Logistics)
   - Guardians of a specific player (default for Injury — coach taps player)
   - Everyone on the team
3. **Free-text body** (optional; templates have sensible defaults)
4. **Send confirmation step** — see [Butt-dial protection](#butt-dial-protection)

### Delivery fan-out (server-side)

For each member of the resolved audience:

1. Web push to all their active sessions
2. SMS to their phone number — **regardless** of their normal SMS echo preference (this is the override)
3. Email — belt-and-suspenders, also overrides preference

Delivered as a single audit-logged event with per-recipient delivery status ("delivered: 14, push-only: 2, SMS-only: 1, failed: 0").

### Butt-dial protection

Must work with a **single coach** present, but resistant to accidental pocket taps. Mechanism:

1. The Emergency Alert button requires a **long-press of 1.5 seconds** to open the sheet (prevents inadvertent taps).
2. The send confirmation step shows a **4-digit code** generated client-side (e.g. "7392") and an empty number-pad. The coach must type the code to send. This defeats butt-dial / pocket-tap end-to-end without needing a second human.
3. **Rate limit**: max 3 emergency broadcasts per team per hour, server-enforced. Returns a clear error if hit.
4. (Optional, v1.1) **Second-coach approval** for non-emergency-template messages: if a coach selects "Custom" template and another active coach is online, the second coach gets a 60-second approval prompt before send. Skipped if only one coach is online.

---

## Surveys, polls, and sign-ups

First-class object type, not "a message with reactions." Stored separately, queryable.

### Survey types

- **Single-choice poll** ("Practice Tuesday at 6 or 7pm?")
- **Multi-choice** ("Which weeks can you attend the summer clinic?")
- **Yes/No** (RSVP — special-cased)
- **Free-text** ("Anything we should know for travel?")
- **Sign-up slots** (driver: 4 slots × 4 passengers, hotel: room slots) — first-come-first-served with optional waitlist
- **Date/time picker** ("When does weekly practice work? Pick all that apply.")

### Audience targeting

Audience is a **query**, not a static list, so members joining mid-season auto-included in active recurring surveys:

- Roles: any combination of `coaches`, `players`, `guardians`, `captains`, `parent_coordinators`
- Saved groups: e.g. "starters," "travel squad" (head-coach-managed)
- Individual ad-hoc additions
- Filter expressions: "guardians of [player X]," "anyone who hasn't responded to [other survey]"
- **Explicit `target_guardian` flag**: even for player-related questions, this flag routes the question to the guardian instead of the player. Coach picks at survey creation.

### Recurrence

- One-shot
- Weekly recurring (e.g. "Tuesday practice attendance?")
- Auto-reminder at T-24h to unresponded users (push, with optional email/SMS echo per their settings)

### Response visibility

- `coach_only` — coach sees individual responses; nobody else
- `anonymous` — channel sees aggregate counts only; coach sees individuals
- `public` — channel sees individual responses

Coach always sees individual responses regardless of setting.

### Carpool / hotel sign-ups

These are surveys with `sign_up_slots` type and a UI template:

- **Carpool**: each driver creates their own slot ("Bob, mini-van, 4 seats, departing 6:45am") with passenger sub-slots. Guardians sign up their player(s) into any open passenger slot. Waitlist if all full.
- **Hotel rooms**: head coach defines rooms (e.g. "Room 217: 2 beds"). Guardians sign players in. Coach approval optional.

---

## Echo to email and SMS

Per-user × per-channel-category preferences:

| Channel category | Default email echo | Default SMS echo |
|---|---|---|
| `#emergency-alerts` | Forced ON (cannot disable) | Forced ON (cannot disable) |
| `#announcements` | ON | OFF |
| Pseudo-DMs to me | ON | OFF |
| `#parents`, `#carpool` | OFF | OFF |
| `#team-chat`, `#players` | OFF | OFF |
| Per-event channels | OFF | OFF |
| Surveys/polls targeted at me | ON | OFF |

**SMS replies**: not supported in v1 (cost + complexity). Outbound SMS includes a deep link to open the app and reply, plus an option to "Reply by email if configured."

**Email replies**: supported. Inbound email goes to a unique `team-<id>+channel-<id>+user-<id>@reply.breakside.pro` address baked into outbound mail; replies post as a message attributed to the verified sender. Quote-stripping required.

**Cost note**: SMS at scale is material (~$0.008/segment via Twilio). For one team (current state) this is rounding error. Plan for tiering: free tier gets emergency-only SMS; paid tier gets full SMS echo. Not blocking for v1.

---

## Audit log & moderation

### What's logged

Every:
- Message (post, edit, soft-delete) — with full content + diff history
- Photo/file upload (with opt-out warnings shown + overrides)
- Channel membership change
- Role grant or revoke
- Emergency broadcast (with full delivery roster + per-recipient status)
- Survey creation + response
- Login event (timestamp, IP, user agent)
- Mute / suspend / unsuspend actions

### Access

- **Head coach** of the team: full read access via an in-app audit log viewer (filter by user, channel, action type, date range).
- **Breakside admin**: full read access across all teams (for safety incidents, support).
- **All other coaches**: no audit access. (Open Q2 — confirm.)
- **Players, guardians**: no audit access.

### Retention

- Forever during active team life.
- On team deletion: exportable as JSON by head coach; then purged after a 90-day grace window.
- On user-account deletion: their messages remain (replaced with "User removed" placeholders in UI); audit log retains original content under retention rules.

### Moderation tools (head coach)

- Soft-delete a message (visible in audit; visible to other moderators)
- Mute a member from a specific channel (timed or permanent)
- Suspend a member from the entire team (revokes access; can be reinstated)
- Edit channel permissions (within allowed bounds — can't break the [hard rules](#hard-rules-non-negotiable-server-enforced))

### SafeSport alignment

The hard rules are explicitly designed to satisfy SafeSport's no-1:1-electronic-communication standard for youth participants. Document this prominently in the team-creation flow so coaches understand. (Verify SafeSport documentation references during implementation — they update periodically.)

---

## Photos and media

- Upload to channel: photo, video clip, document
- Storage: Supabase Storage (or S3 via the existing AWS account) — TBD architecture decision
- Per-player photo flag (`allow` / `watermark` / `block`) set by guardian in player profile, visible to all coaches
- **At upload time**: uploader is shown a checklist of players in the channel audience with their flags, and a confirmation step. Watermarked photos get a server-side watermark applied before delivery. Blocked-player uploads are refused.
- v2: integrate with external photo services (Google Photos, Shutterfly, UltiPhotos) — pull-in albums, post album links, with the same opt-out enforcement.

---

## Teams, Seasons, and Events

### Promotion to first-class concepts

Today, Breakside has Team and `TournamentEvent`. For Comms, both need to compose with a new **Season** concept:

- **Team** (existing): the persistent organization. One messaging surface.
- **Season** (new): a time-bounded chapter of the team. Has start/end dates, an active roster (subset of all-time players), a coaching staff, channel enablement settings, recurring schedule (e.g. "practices Tue/Thu 6–8pm at Field 3"). Exactly one season is "active" per team at a time.
- **Event** (existing `TournamentEvent`, extended): expand beyond tournaments to all event types — practice, scrimmage, game, tournament, dinner, fundraiser, travel. Each event optionally spawns a per-event channel (default ON for tournaments and trips, OFF for routine practices).

### Season copy flow

New Season → "Start from prior season" → wizard:

- **Copy**: coach list, roster (with checkboxes to drop departing players), channel enablement state, notification defaults, recurring schedule template, saved groups
- **Do NOT copy**: message history (archived in previous season), archived events, audit log, photo uploads

Implementation note: existing TournamentEvent + Game data model already supports the event side. Season is the new model object that owns roster snapshots + channel state.

---

## Breakside-specific integrations (the "we're not just Slack" pitch)

In priority order — v1.3+, but worth designing toward from day one:

1. **Live game feed in `#announcements`**: when a game starts, an auto-message appears with live score, updating in place. Tap → opens the spectator view. Final score auto-posts on game end with key stats (breaks, top performers).
2. **Player stat-line chips**: `@alice` in chat renders as a chip; tap → mini-card with season-to-date stats. Coaches see a fuller card than guardians/players (per privacy levels from existing stats screens).
3. **Roster-aware audience targeting**: surveys can target "guardians of starters," "U14 players," "anyone who hasn't RSVPed yet." Uses the same query layer as the survey audience.
4. **Auto-event-channel population**: when an Event is created, its channel is born with the right people and stays alive through the event (then archives 96h later).
5. **Post-game auto-summary**: when a game ends, auto-post `[Game vs X — final 13-11, breaks: 3]` to `#announcements` with tap-through to box score and game log.
6. **Player highlight reels** (v2+): folds in the [video sync] major feature. Each player gets a per-game (or per-week) auto-generated highlight-reel channel drop with their throws/Ds/scores clipped from the game video.
7. **Animated playbook**: separate feature; integration is that plays render inline in chat with scrub bars.

---

## Architecture sketch

Two real options:

### Option A — Supabase Realtime + Postgres (recommended)

- Leverages existing Supabase tenancy (already used for auth)
- Postgres tables: `channels`, `channel_members`, `messages`, `message_edits`, `surveys`, `survey_responses`, `audit_log`, `photo_uploads`, `player_photo_flags`, `seasons`
- Row-level security (RLS) policies enforce the hard rules. RLS is the *correct* place for "no 1:1 channels" because it's the only layer the client can't bypass.
- Realtime subscriptions for message delivery, presence (typing indicators), and survey responses
- Supabase Storage for photos, with bucket policies aligned to channel access
- Pros: fastest path; auth already there; RLS is purpose-built for these constraints; realtime is solved
- Cons: introduces a Postgres dependency Breakside doesn't have today (currently file-based JSON on EC2). New operational surface.

### Option B — Stay on EC2 with FastAPI + JSON files

- Consistent with the existing backend
- Would require building: real-time delivery (Server-Sent Events or WebSocket layer), presence tracking, authorization middleware that approximates RLS, file-based message storage with reasonable performance
- Pros: no new infra
- Cons: significant reinvention of solved problems. Chat-shaped workloads are not great for JSON-file storage.

**Recommendation**: **Option A**. The hard rules are easier to verify on RLS than on hand-written middleware, and the realtime layer is non-negotiable for chat UX. Treat this as the moment Breakside grows a real database. The stats side can stay on JSON files indefinitely or migrate later.

### Other infrastructure

- **Push notifications**: web push via VAPID, sent from FastAPI (or Supabase Edge Functions). Subscription tokens stored per device per user.
- **SMS**: Twilio (programmable SMS for outbound; SMS verify for onboarding). Free trial credit for development; production tier required at launch.
- **Email**: Postmark (transactional) or AWS SES (cheaper at scale). Postmark recommended for v1 due to easier deliverability story.
- **Inbound email** (for email replies): Postmark inbound webhook → FastAPI → message-create.

---

## Phasing

### Phase 0 — Team mailing lists

See [Phase 0](#phase-0--team-mailing-lists-teambreaksidepro) at the top of this doc. Shipped 2026-09-11 (branch `team-mail`).

### Phase 0.5 — Per-team subdomains and the apex

See [Phase 0.5](#phase-05--per-team-subdomains-and-the-apex-teamcudobreaksidepro-cudobreaksidepro). Shipped as 2.21.0 and cut over 2026-11-08: lists at `<slug>.breakside.pro`, the apex MX on SES, `help@` as a relay forward.

### v1.0 — Comms MVP

Ship when these work end-to-end:

- [ ] User types: Coach (existing), Player (new account model, folded in from deferred player↔user linking), Guardian (new). Phone-number onboarding via Supabase Phone Auth + Twilio Verify.
- [ ] Permanent channels: `#announcements`, `#parents`, `#team-chat`, `#coaches`, `#players` (disabled by default), `#carpool`, `#emergency-alerts`
- [ ] Pseudo-DM creation and membership rules (server-enforced)
- [ ] [Hard rules 1–6](#hard-rules-non-negotiable-server-enforced) enforced via RLS or middleware
- [ ] Threading (one level, with "also post to channel" option)
- [ ] Web push notifications with the [default notification matrix](#defaults)
- [ ] Emergency broadcast with long-press + 4-digit-code confirm + rate limit; SMS + email + push fan-out
- [ ] Email echo (outbound) for announcements and pseudo-DMs to me
- [ ] Inbound email replies via Postmark
- [ ] Audit log (write side) — all event types captured
- [ ] Audit log viewer for head coach (basic filter UI)
- [ ] Photo upload with per-player opt-out flag enforcement (block + watermark + allow)
- [ ] Soft-delete + edit on messages, with audit
- [ ] Mute / suspend moderation tools
- [ ] Onboarding: invite-by-phone flow, SMS join links, profile setup

### v1.1 — Events and Seasons

- [ ] Season model + active-season selection
- [ ] Season-copy flow (roster, coaches, channel state, recurring schedule)
- [ ] Event model expanded beyond TournamentEvent (practice, scrimmage, dinner, fundraiser)
- [ ] Per-event channels with 96h auto-archive + head-coach un-archive
- [ ] Recurring practice schedule in season settings
- [ ] Surveys and polls (single-choice, multi-choice, yes/no, free-text)
- [ ] RSVP as a special-cased yes/no survey on Events
- [ ] Carpool sign-up template
- [ ] Hotel room sign-up template

### v1.2 — Polish + photo features

- [ ] SMS echo (beyond emergency) for opted-in users — tiering model decided
- [ ] Quiet hours per user
- [ ] Reactions
- [ ] Pinned messages per channel
- [ ] Search across a season's channels
- [ ] Read-receipts on `#announcements` and emergency broadcasts ("seen by 12 of 18")
- [ ] Approval queue for parent_coordinator / captain posts to `#announcements` (when team setting is "approval required")
- [ ] Photo gallery view per channel
- [ ] Animated playbook integration (renders inline if posted)

### v1.3 — Breakside integrations

- [ ] Live game feed message in `#announcements` (auto-update during game)
- [ ] Player stat-line chips on `@mention`
- [ ] Post-game auto-summary message
- [ ] Roster-aware survey audience targeting
- [ ] Game-log tap-through from chat

### v2 — Bigger asks

- [ ] Native iOS/Android wrapper (unlocks Critical Alerts on iOS, full-screen-intent on Android — real DND bypass)
- [ ] Video highlight reels per player (folds in the time-synced-video major feature)
- [ ] External photo service integration (Google Photos, Shutterfly, UltiPhotos)
- [ ] Free tier vs paid premium plan
- [ ] Cross-season search / archive browser
- [ ] ML-based photo opt-out enforcement (face detection)

---

## Open questions

1. **Coach↔parent pseudo-DM membership**: confirmed to *not* include other guardians of the same player by default? A parent asking a coach about dues shouldn't necessarily loop in the ex-spouse. Current default in this doc: no, only coaches are auto-CCed. Revisit if uncomfortable.
2. **Audit log read access for non-head-coach coaches**: this doc says head coach + Breakside admin only. Confirm assistant coaches don't need visibility (e.g. for "did the head coach really say that?" disputes).
3. **`#players` for under-13 teams**: doc says "hidden or read-only by default." Pick one. Lean: hidden entirely — under-13 teams just don't get a `#players` channel until they age up.
4. **Coach-multi-player nudge** ("you three, lock in travel"): doc assumes `#team-chat` with @-mentions. Confirm, or add a "create group" affordance.
5. **Player accounts and parental consent**: COPPA implications for the 13–17 cohort still need legal review. Probably: require guardian to approve player account creation up through age 17. Defer to legal review during v1 implementation.
6. **Phone number changes**: a guardian's phone changes — how is account recovery / re-verification handled? Need a real flow, not "ask Breakside admin."
7. **Multiple teams per user**: one user can be a coach on Team A and a guardian on Team B. Confirm UI shows team-scoped channels cleanly. (Should be straightforward, but worth verifying onboarding.)
8. **Photo opt-out granularity**: doc has 3 levels (`allow`/`watermark`/`block`). Are there sub-cases — e.g. "OK in `#parents` but not `#team-chat`"? Lean: no, three levels is enough; add granularity only if asked.
9. **Database migration plan**: introducing Postgres alongside the existing file-based JSON storage — does the stats data also migrate eventually, or do they coexist permanently? Out of scope for Comms v1 but worth a head-coach decision.
10. **GDPR/COPPA/SafeSport compliance documentation**: needs explicit written policy at MVP launch (consent flow, data residency, retention). Treat as v1 launch-blocker, not a v1 build-blocker.

---

## Implementation references (existing code that will be touched)

- **Auth & user model**: `auth/` (frontend Supabase auth), `breakside_server/auth/` (JWT validation), `breakside_server/storage/users.py` and `memberships.py` (existing membership model — new types added here)
- **Player ↔ user linking** (currently deferred): see [`memory/project_player_elevation.md`](../.claude/projects/-Users-luebke-src-ultistats/memory/project_player_elevation.md) and TODO.md "Player Features → Player ↔ User account linking." Fold this into Comms MVP.
- **Team model**: `store/models.js` (Team), `breakside_server/storage/teams.py`. Will need to gain Season + Channel concepts.
- **Event model**: `store/models.js` (TournamentEvent), needs expansion to non-game event types.
- **Existing notification surface**: there isn't one yet — push notifications are net-new infrastructure.
- **Existing sync layer**: `store/sync.js`. The realtime delivery for chat is parallel infrastructure; don't try to bolt chat onto the game-sync polling loop.

---

## Suggested kickoff sequence for the implementing session

1. **Read this doc and TODO.md** — get full context on existing app and where Comms fits.
2. **Decide architecture** (Option A vs B above). I recommend Option A. Document the decision in `ARCHITECTURE.md`.
3. **Scaffold the data model** — channels, members, messages, audit log, photo flags, seasons. Get RLS policies right for the hard rules **first**, before any UI work.
4. **Build the onboarding flow** — phone verify, role assignment, guardian↔player linking. Test with 1–2 dummy users.
5. **Build the channel list + message view + composer** — bare-bones, no fancy features, but the hard rules visible on the channel header.
6. **Build pseudo-DM creation** — verify the auto-membership rules end-to-end.
7. **Add web push notifications** with the default matrix.
8. **Add audit log** — write path first, viewer later.
9. **Build the emergency broadcast** with butt-dial protection + SMS/email fan-out.
10. **Photo upload + opt-out enforcement.**
11. **Onboard one real team** (yours) and iterate.

Phasing details for v1.1+ in the [Phasing](#phasing) section above.
