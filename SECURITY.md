# Security Policy

Breakside is free beta software, maintained by one person in their spare time.
There is no security team and no bug bounty. Reports are very welcome all the
same.

## Reporting a vulnerability

**Please do not open a public GitHub issue for a security problem.** Everyone
can read an issue from the moment it is filed, before there is a fix.

Use one of these instead, the first if you can:

1. **[Report it privately on GitHub](https://github.com/davedotluebke/breakside/security/advisories/new).**
   Only you and the maintainer can see the report. You need a GitHub account.
2. **Email** help@breakside.pro.

Say what you did, at which address, what you got back, and why you believe it
is a problem. The request itself or a short screen recording helps a lot. Leave
other people's data out of the report: describe it, do not attach it.

## What to expect

- **An answer:** in days, not hours, usually within a week. If a week goes by,
  please send a reminder.
- **A fix:** no promised date. Anything that exposes other people's data comes
  before all other work.
- **Credit:** in the fix's commit or the release notes if you want it, and none
  if you don't.
- **Bounty:** none. There is no money in this project.

## Supported version

Only the version now running at `www.breakside.pro`, which is deployed from the
`main` branch of this repository. Fixes go there; older tagged versions get
none. If you run a copy of your own, update it from `main`.

## Scope

In scope:

- The site and the app at `www.breakside.pro`, and the staging copy at
  `staging.breakside.pro`
- The API at `api.breakside.pro`
- Share links to a game or an event (`/view/...`), which open without an
  account, and team invite links (`/join/...`)
- Team email lists: who can write to a list, and who receives it
- The code in this repository, including the deploy scripts under `scripts/`
  and the GitHub Actions workflows

Out of scope:

- **The services Breakside is built on**: Supabase (accounts and sign-in),
  Amazon Web Services (hosting and mail), Google (sign-in, Google Sheets
  export, and fonts on the pages outside the app), OpenAI and Anthropic (voice
  narration) and GitHub. Please report a problem in one of them to the company
  that runs it. A mistake in how Breakside sets one up or uses it is in scope.
- Denial of service by volume, and load testing. Coaches use the app during
  games.
- Social engineering of the maintainer or of anyone who uses Breakside.
- Attacks that need a device, browser or account that is already compromised.
- Reports from automated scanners with no demonstrated effect.

## Testing rules

Breakside holds the names of real people, children among them. When you test:

- Use your own account, a test team you made yourself, made-up player names,
  and only email addresses that are yours.
- Do not open, change or download anyone else's teams, players or games. If a
  bug shows you someone else's data, stop there, keep no copy, and report it.
- Do not delete or damage data you did not create.
- Staging is not a separate system. It talks to the **production API**, so a
  test there reaches the same server and the same data as one on
  `www.breakside.pro`.
- Much can be tried on your own machine instead: `./scripts/dev-server.sh`
  serves the app and `./scripts/dev-backend.sh --fresh` runs the server with an
  empty data store. That server runs with sign-in switched off, so it does not
  show who may do what.

Testing that follows these rules will not be treated as an attack.

## Working as intended

- Anyone who has a share link can see that game, or that event and its games,
  without signing in. The code in the link is random, the link expires, and a
  coach can revoke it at any time. What it shows is listed on the
  [privacy page](https://www.breakside.pro/privacy.html#shares).

Last updated: 2026-12-30
