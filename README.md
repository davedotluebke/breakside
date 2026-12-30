<div align="center">
  <img src="images/logo.wordmark.png" alt="Breakside" width="480">

  <p><strong>A real-time Progressive Web App for tracking play-by-play statistics in ultimate frisbee games.</strong></p>

  <p>
    <a href="https://www.breakside.pro"><img src="https://img.shields.io/badge/live%20app-breakside.pro-EB8232" alt="Live app: breakside.pro"></a>
    <img src="https://img.shields.io/badge/status-beta-8B5CF6" alt="Status: beta">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-1F2937" alt="License: MIT"></a>
  </p>
</div>

## Overview

Breakside is a comprehensive ultimate frisbee statistics tracker designed to help coaches and teams track detailed game metrics, manage team rosters and subbing strategies, and analyze player performance. The app provides real-time tracking of gameplay events, comprehensive player statistics, and team management features across multiple games and teams.

> **⚠️ Beta Software Notice**
> 
> Breakside is currently in beta. This software may contain bugs, and backwards/forwards compatibility is not guaranteed between versions. Please export your team data regularly as a backup.
> 
> 💬 **Give Feedback** from the app's menu, or email [help@breakside.pro](mailto:help@breakside.pro), to report a bug or share an idea. Developers are welcome to [open an issue](https://github.com/davedotluebke/breakside/issues/new?labels=beta_feedback) too; issues are public, so leave player names out.

<details open>
<summary><h2>Quickstart</h2></summary>

* [Install Breakside](#installation) by navigating to the Breakside website on a phone and choosing `Add to home screen`
* Launch Breakside from the icon on the home screen
* Sign up for a free account (email/password or Google). Breakside requires an account — teams and games live in your account so they survive a lost phone and can be shared with your other coaches
* Create a new team and give it a name
* Add a bunch of players (tap the `Add player` box and enter their name, then hit enter or tap the `+` button)
* Start a game! Enter the opponent name and indicate whether your team is starting on Offense or Defense
  * Select 7 players and tap `Start Point`
  * Enter a few points! 
    * Try out the `We Score`, `They Score`, and `Key Play` buttons, changing the lineup between points
    * Notice the roster screen updates the time and points played by each player
  * Tap the `Log` tab to see a summary of the game events you've entered
  * Tap the `Full` tab and try out the every-event play-by-play UI (player rows, action buttons, modifier chips, mini log)
  * Tap the `End Game` button and admire your team's statistics!
* Tap `Export` to save the stats as an Excel workbook or a Google Sheet, copy the game log to the clipboard for pasting in other apps, download the game, or start a new game

</details>

<details>
<summary><h2>📋 Features</h2></summary>

### Team Management
- **Multi-team support** - Create and manage multiple teams with different rosters
- **Cloud-first team/game selection** - Teams and games stored in the cloud with automatic 10-second refresh; unified bidirectional sync (push local changes + pull cloud updates in a single button)
- **Recent and pinned teams** - The teams list shows the teams you opened most recently first. Pin any team (the pin next to its settings gear) to keep it in a group at the top; the most recently pinned team sits highest. Pins and recency are per device.
- **Roster management** - Add, remove, and edit player information including nicknames. Keyboard-friendly entry: after +FMP / +MMP the cursor returns to the name field, and on a wide screen the add-player row also sets Position (Handler / Cutter / Hybrid) and Default line (O / D / Crossover)
- **Team Email Lists** - Each team can have email addresses (`cudo@team.breakside.pro`, or `team@cudo.breakside.pro` once per-team subdomains are switched on; both spellings always work) that relay to the right people: everyone, parents, coaches, staff, optionally players, and one alias per player (reaching the player, all of their guardians, and every coach). Coaches manage the directory (several addresses per contact) from Team Settings → Email Lists; only people who are active in the directory can post (and pickup players and their parents to the list of their own event), and mail from anyone else, or mail that cannot be confirmed to come from the person it names, is held for a coach to deliver or discard
- **Team data export/import** - Download team data as JSON files for backup or sharing
- **Tournament Events** - Group games under an event (tournament/league) for aggregate stats and a shared event roster. Tag games with free-form **phases** (Day 1, Day 2, Pool Play, Bracket, …) retroactively — or auto-label by day — then filter and group stats by phase
- **Intrasquad Scrimmages** - **New Scrimmage** on a team card deals the roster onto two squads (balanced by gender, position and O/D line the way the Line tab's Auto picks; tap to move a player, untick an absentee, Clear then Auto for a fresh deal), names them, and starts both squads' games at once. One coach tracks each squad with the full in-game toolkit — the other coach opens the team and taps **Track** on their squad — and the card shows the score as the two halves report it. A squad can have two coaches of its own (play-by-play and lines), with the usual role buttons, so four coaches can staff one scrimmage. Squads can be changed after the start — from the card or from inside a game, even mid-point — and every coach's phone follows with a toast saying what changed; a late arrival can be added to the roster from the same dialog. Scrimmage stats stay out of the team's games, events and all-time stats; the team card's **Scrimmages** group — a collapsible section like an event, one sub-card per scrimmage — carries **Scrimmage stats** over every practice or one, with Connections and an Excel / Google Sheets export, and ending a scrimmage, from the card's **End Scrimmage** or from **End Game** inside either squad's game, ends both squads' games at once. Events and scrimmages fold to one line each; the newest, and any being coached right now, start open
- **Multi-coach collaboration** - Role-based coach handoffs (Active Coach / Line Coach) with real-time sync
- **Three team roles** - Invite people as a **Coach** (runs the team: roster, settings, invites, members and their email addresses, email lists, share links), a **Stat Keeper** (starts, tracks and ends games, holds the Active/Line Coach roles, but sees none of the team's administration or contact details; the role for a sidelined player or a parent keeping stats on a scrimmage) or a **Viewer** (watches live, reads stats). Coach and stat keeper codes are single-use and expire in a week; a viewer link can be shared with everyone
- **Lineup Ready ping** - Line Coach taps a button to signal the Active Coach that the next line is set; the indicator turns green on both screens until the point starts. Lineup edits sync continuously regardless — the ping is a notification, not a commit gate.
- **Rejoin Game** - When the PWA loses its connection (e.g. backgrounded long enough that controller pings expired), a "Rejoin Game" item appears in the in-game menu to re-establish polling without leaving the screen.

### Game Tracking Modes
- **Simple Mode** - Streamlined We Score / They Score / Key Play buttons; the Key Play modal captures granular event detail when you want it
- **Full Play-by-Play** - Dedicated tab for every-event entry: player rows with contextual action buttons (drop, score, throwaway, break, block, interception), a horizontal modifier-chip strip ("Last pass/catch was a: break / huck / layout / sky / hammer / reset / swing"), an O/D pill that flips state with one tap (and inserts an inferred turnover/Defense if you tap to indicate an unobserved possession change), and a flex-sized mini log at the bottom
- **Field Mode (Spatial Play-by-Play)** - Record plays *on a field diagram*: tap a player then tap the field to place each throw, catch, turnover, or D exactly where it happened (or tap an empty spot for a player picker, or drag a player onto the field). Includes the in-field pull flow (time the hang, tap the landing, or call a brick), Offense/Defense modes with contextual actions, and tap-to-toggle last-play modifier chips. **Auto-classified throws:** geometry sets the huck (≥ a settable fraction of the field), reset (backwards), and swing (travels a settable fraction of the field width laterally) modifiers as each throw lands — always overridable via the chips, and re-derived if you drag a placed marker to fine-tune its location. The field stays readable in long possessions: the newest few icons stay solid while older ones fade away. **Phone-first:** rotate to landscape for a full-screen field takeover — the app chrome drops away to maximize the playing surface; long-press the Home / Away / Attack / Defend labels (or use the menu) to flip sides, and the attacking direction auto-flips each point. Shares its possession core with Full Play-by-Play, so the two tabs always agree on who has the disc.
- **AI Speech Narration** - Tap a mic button and describe plays out loud ("Alice throws to Bob, deep huck to Carla for the score") — speech is transcribed live and converted to structured events on stop. Powered by OpenAI Realtime + Claude Haiku. Optional, opt-in per session; Advanced Settings can limit the mic button to lineups only or hide it altogether.

### Real-Time Statistics
- **Player Performance Metrics** - Track goals, assists, hockey assists (incl. huck hockey assists), turnovers, completed passes, completion/huck percentages, defensive plays, and (at the Full stats level) pull catches and dropped pulls
- **Team Metrics** - Breaks (scoring on defense), clean holds (scoring on offense untouched), and dirty holds (scoring on offense after a turnover), reported per D-point and per D-possession
- **Set Tracking (zone, vert, ho-stack…)** - Opt in per team, name your own sets, then tag each possession with the set you played. The stats screens and every Excel export gain a **By set** breakdown answering "is it working?" on each set's own terms — `Zone (D): 8/12 stops, 4 breaks`, `Ho-stack (O): 5/8 scored`. Entirely invisible for teams that don't turn it on
- **Playing Time Tracking** - Monitor exact time on field for each player
- **Point-by-Point Analysis** - See which players were active in each point, with per-point break/hold badges in the game log
- **Game Flow** - The Review screen charts the score margin point by point: every point coloured by how it went (break, hold, broken, their hold), the biggest run of each side marked, halftime and timeouts on the axis, and headline lines above it — biggest run, lead changes and ties, largest lead, the score at half, longest point. Tap a point for its line and jump to it in the log
- **Connections** - Who throws to whom: the top thrower→receiver pairs with completions, attempts, goals and hucks, or the full thrower × receiver matrix shaded by volume. On the game Review screen and across an event's games on Event Roster + Stats
- **Game vs. Season Stats** - Toggle between current game and cumulative statistics

### Advanced Game Features
- **Line Management** - Select active players for each point, or sub in entire lines. A grey controls row at the top of the line table holds a **Wholesale** icon (over the checkbox column, clears the whole line in one tap) and the **Game/Event** time toggle.
- **Wholesale & Auto** - **Wholesale** clears the current line; **Auto** fills the empty slots to complete the line, picking the players who've played the fewest points so far (and respecting the gender ratio). Lock in your key handlers, then tap Auto to round out the line and spread playing time. Players tied on every priority are picked at random, so Wholesale then Auto can give a different line. Auto on an already-full line just warns — it never replaces your picks.
- **Next-line Selection** - Select line for the next point during the current point. The Line tab has its own Start Point and Lineup Ready buttons — feedback colors warn about wrong player count or gender ratio without blocking, so the Active Coach can always start the point with whatever's currently selected.
- **Combined or Separate Lines** - A **Combined / Separate** control sets how you plan lines. In **Combined** mode you manage a single **Next** line plus an **On Deck** line. In **Separate** mode you keep distinct **O** and **D** lines, and the next point automatically fields the right one based on who scored; a separate O or D line persists across points (used several points later if needed) until you change it. The Start Point button labels itself with which line will be used (`Start Point (O-line)`, `Start Point (Defense)`, etc.).
- **On Deck Line** - In **Combined** mode, prepare the line *two points ahead* while the current point is still in progress. Tap the line toggle to the **On Deck** view and pick the ~7 players for the point *after* the next one — useful when the Line Coach has already set the next line and would otherwise be idle. When the next point starts, the On Deck line is automatically promoted to become the next line (regardless of whether that point is offense or defense), and the On Deck view clears so you can plan the one after. The On Deck view also shows a read-only "On Deck" column — each player's projected points-played count going into the on-deck point — colored by that point's gender ratio (which is known in advance), so you can balance playing time and field a legal line.
- **Possession Sets** - For teams that enable **Set Tracking** in Team Settings, a `Set:` control sits on the top line of the Full tab and in the Field tab's action row. It offers the sets for whichever side you're on — your offensive list while you have the disc, your defensive list while you don't. Tap to cycle, long-press for the full list. The "Last turnover was a:" / "Last D was a:" row carries a second copy showing the set that possession was played in, so you can name the D you were running after the fact. **One set per possession:** switching from zone to man partway through a defensive possession (a "Fire!" call) overwrites the tag rather than recording the change — the possession reads as man
- **Score Attribution** - Attribute goals and assists to specific players
- **Game Events** - Reachable from every tab (Simple, Full, Field, and Line), during points and between them: **Timeout** with a "Who called it?" dialog (logged by team name), **Halftime** (records the break, flips the drawn field's ends, and applies the opening-puller-receives rule to the next point), a confirmed **Swap O & D** correction (force-swap which team pulls next — for stats started mid-game or a game entered starting on the wrong side), **Injury Sub**, and **End Game**. Between-points events appear in the log in real-world order, after the score line
- **Pull Reception** - On offense, before the pull is received, the Full tab offers **Drops Pull / Catches Pull / Picks Up** on each player row (a plain name tap is Picks Up) and the Field tab offers **Drops Pull / Catches Pull**. A catch or pickup is logged as a Pickup event naming the player; a dropped pull is a turnover with no thrower. The same Pickup is recorded whenever your team picks up a loose disc after a block, stall, or opponent error
- **Pull Hang-Time Stopwatch** - Optional stopwatch in both pull flows (the pull dialog and Field mode): tap on release, tap on landing; the hang time rides the event and shows in the game log ("Pull by Frank (1.9s hang)")
- **Point & Between-Point Timers** - Automatic timing of points with visual indicators, plus a "Next Point" countdown between points (length configurable per game). The point clock measures actual play, so point time and each player's playing time leave out the wait for the pull: a defensive point's clock starts when the pull is thrown (at the stopwatch's first tap if you timed the hang, otherwise when the pull is recorded), and an offensive point recorded on Full or Field starts on the first touch. Simple mode starts an offensive point's clock at Start Point. The pause button starts an armed clock by hand
- **Undo Capability** - Correct mistakes with real-time undo from the play-by-play tabs or the Line tab; a double-tap backs out an accidentally started point or reopens the point that just ended. To fix something further back, press and hold the last correct line in the Log tab: after a confirm (which you can switch off), everything after it is undone, across points, and the game picks up from there. The toast that follows has a Redo button in case that was more than you meant
- **Event Logging** - Detailed logging of all throws, turnovers, defensive plays, and violations

### Data & Export
- **Game Summary** - Review completed games with sortable player stats table, the Game Flow chart and Connections, and full event log. Each section collapses from its heading; Game Flow starts collapsed, and the app remembers what you open
- **Export dialog** - Every Export button (game Review, Event Roster + Stats, Team Roster + Stats) opens one dialog that starts from what's on screen: pick the **format**, the **scope** (all-time, event, phase, or one game) with an optional sheet per event / phase / game, the **stats level**, and **all players or just one** (a one-player export still carries the team totals). The choices never change the table on screen. Viewers of a shared game link can export too
- **Excel (.xlsx) and Google Sheets** - Player + team statistics as an .xlsx download or as a new Google Sheet in your own Drive (Google asks for permission the first time; Breakside can see only the sheets it creates, and Sheets exports freeze the name columns and header rows). Real number/percent types and sortable columns. A single game's export also carries a Game Flow sheet (one row per point) and a Connections sheet (one row per pair)
- **Game JSON and game log text** - For a single game, the Export dialog also downloads the complete game as JSON or copies the game log as plain text; the Review screen's footer copies the game log to the clipboard (**Copy Game Log (text)**) or downloads that game (**Download Game (JSON)**)
- **QR Codes** - Every share link and team invite can be shown as a QR code, so a parent on the sideline or a new coach scans the coach's phone instead of receiving a link. Generated in the app with no third-party code
- **Local Storage** - Automatic saving of all team and game data
- **Resume Games** - Pick up where you left off with in-progress games
- **Game History** - View and manage past games for each team

### User Interface
- **Tabbed In-Game View** - Switch between Simple PBP, Full PBP, Field, Line, Log, and the combined panel layout (All) via a segmented control in the header. A game opens on the Line tab, and Start Point takes you to whichever tracking tab you used last time (Simple the first time, with a hint about Full and Field)
- **Resizable Panel Layout** - In the All tab, drag-to-resize panels let you balance Play-by-Play, Next Line, and Game Log to your preference
- **Responsive Design** - Optimized for both mobile and desktop use
- **Touch-Optimized** - Large buttons and gestures designed for sideline use
- **Offline Capability** - Once you're signed in, record a whole tournament with no signal; everything syncs when you reconnect. Signing in itself needs a connection
- **Dark Theme** - The default. True black, so on an OLED phone the unlit pixels draw no power — a battery strategy as much as a look. Switch to Light, or to Auto to follow the phone, in Advanced Settings
- **Standby Screen** - Tap ☀ in the game header for a true-black screen that shows only the score, plus the next-point countdown between points; tap anywhere to come back. On an OLED phone unlit pixels draw no power, so this is the cheapest way to keep the app up for a whole game. It also comes on by itself after a minute with no taps (adjustable): a 5-second warning counts down first, and any tap cancels it. Never mid-point for the Active Coach, with a dialog open, or while the mic is on. Press and hold ☀ to turn the idle timer off or on

</details>

<details>
<summary><h2>📱 Installation</h2></summary>

Breakside is a Progressive Web App (PWA) hosted at [https://www.breakside.pro](https://www.breakside.pro).

### Installing on Mobile Devices

**For iOS (iPhone/iPad):**
1. Open Safari and navigate to [https://www.breakside.pro](https://www.breakside.pro)
2. Tap the Share button (square with arrow pointing up)
3. Scroll down and tap "Add to Home Screen"
4. Tap "Add" to install the app on your home screen

**For Android:**
1. Open Chrome and navigate to [https://www.breakside.pro](https://www.breakside.pro)
2. Tap the three-dot menu (⋮) in the top-right corner
3. Tap "Add to Home screen" or "Install app"
4. Tap "Install" to add the app to your device

### Installing on Desktop

**For Chrome/Edge:**
1. Navigate to [https://www.breakside.pro](https://www.breakside.pro)
2. Click the install icon in the address bar (or menu → Install Breakside)
3. Click "Install" when prompted

**For Safari:**
1. Navigate to [https://www.breakside.pro](https://www.breakside.pro)
2. Go to File → Add to Desktop (or use Develop menu → Add to Dock)

Once installed, the app will work offline and provide a native app-like experience across all platforms.

</details>

<details>
<summary><h2>🗂️ Data Structure</h2></summary>

The app uses a hierarchical data model to track comprehensive game statistics:

### Teams
- Team name and roster management
- Collection of all games played
- Aggregate player statistics across all games
- Team-specific settings and configurations

### Games
- Team vs. opponent matchup with score tracking
- Starting position (offense/defense)
- Collection of individual points played
- Game start/end timestamps

### Points
- Active players selected for the point
- Starting position (offense/defense)
- Point winner (team/opponent)
- Collection of possessions within the point
- Point duration timestamps

### Possessions
- Offensive or defensive status
- Collection of all events during the possession
- Possession duration tracking
- Automatic possession switching on turnovers
- Optional **set** label (zone, vert, ho-stack…) for teams using Set Tracking — a single label per possession, so a mid-possession switch between sets overwrites rather than records the transition

### Events
- **Throw Events** - Completed passes with flags for hucks, hammers, dumps, break marks, layouts, and scores
- **Turnover Events** - Incomplete throws, drops, stalls, and throwaways
- **Defense Events** - Blocks, interceptions, defensive plays, and Callahans
- **Violation Events** - Travels, picks, and other rule violations
- Player references (thrower, receiver, defender)
- Precise timestamps for all events

</details>

<details>
<summary><h2>⚙️ Technical Implementation</h2></summary>

### Architecture
- **Progressive Web App (PWA)** - Modern web app with native app features
- **Vanilla JavaScript** - No external frameworks for optimal performance and reliability
- **Service Worker** - Offline functionality and caching for uninterrupted use
- **Cloud Sync** - FastAPI backend with JSON file storage
- **AI Narration Pipeline** - OpenAI Realtime API for streaming transcription, Claude Haiku for structured event extraction, with an audio-driven regression test suite

### Key Features
- **Network-First Strategy** - Optimized loading with fallback to cached content
- **Automatic Updates** - Service worker checks for updates on load and every 5 minutes; tap Online status to see version and manually trigger update
- **Responsive CSS** - Mobile-first design with touch-optimized interactions
- **Offline-First** - Games record to local storage first and sync when connected, so a dropped signal never interrupts recording. Requires a signed-in account; there is currently no account-free local mode
- **Sleep/Wake Recovery** - Seamless game session recovery when the phone sleeps, the user switches apps, or takes a phone call. Uses the Page Visibility API to detect wake events, re-claim expired controller roles, and refresh game state automatically. Detects if the game was ended by another coach while away, or if the game has been idle for 6+ hours.

### Browser Support
- **Full Support** - Chrome, Safari, Firefox, Edge on desktop and mobile
- **PWA Features** - Home screen installation, offline mode, and app-like experience
- **Touch Gestures** - Swipe navigation and touch-optimized controls for mobile use

### Documentation

For detailed technical documentation including:
- Complete file structure
- Server architecture
- Data model and sync strategy
- Deployment mechanism (the production instance itself is documented in a private ops repo)

See **[ARCHITECTURE.md](ARCHITECTURE.md)**

</details>

#### License
This project is licensed under the MIT License — see the LICENSE file for details.