/**
 * Landing page: "Public games" section.
 *
 * DISABLED since 2026-09-07 — this script is no longer loaded by
 * landing/index.html, and the section it fills was removed from the markup
 * (both are a two-line restore). The API side is off too
 * (config.public_listing_enabled, default false), so loading this would
 * only ever leave the section hidden. Why: any coach could put a game on the
 * site's home page, which is a defacement vector. Kept for a possible
 * admin-only "verified games" listing; see ARCHITECTURE.md § Share Links.
 *
 * Fetches /api/public/games (games whose coaches created a share link with
 * "List publicly" checked) and renders cards linking to the standalone
 * viewer. The section stays hidden unless at least one game comes back —
 * an empty or failed fetch leaves the landing page exactly as it was.
 *
 * Classic script by design: landing/ is the documented exception to the ES
 * module graph (see ARCHITECTURE.md § Module Loading).
 */
(function () {
    'use strict';

    // Same hostname → API mapping as landing/join.js (the static origins
    // have no /api/*; the API lives at api.breakside.pro).
    // The ?api= override is never used as typed: landing/apiOrigin.js
    // (loaded before this script) decides whether a value is honoured on
    // this page and reduces it to an origin. If that script is missing, no
    // override is honoured.
    var API_BASE = (function () {
        var apiParam = new URLSearchParams(window.location.search).get('api');
        if (apiParam && apiParam !== 'reset') {
            var origin = typeof window.BREAKSIDE_API_OVERRIDE_ORIGIN === 'function'
                ? window.BREAKSIDE_API_OVERRIDE_ORIGIN(apiParam, window.location.hostname)
                : null;
            if (origin) return origin;
            console.warn('[publicGames] API override not honoured on this page: ' + apiParam);
        }

        var host = window.location.hostname;
        if (host === 'localhost' || host === '127.0.0.1') return 'http://localhost:8000';
        if (host === 'breakside.pro' || host.endsWith('.breakside.pro') ||
            host === 'breakside.us' || host.endsWith('.breakside.us') ||
            host === 'luebke.us') {
            return 'https://api.breakside.pro';
        }
        return window.location.origin;
    })();

    // A game with no end timestamp only counts as LIVE if it changed
    // recently (mirrors the viewer's rule — abandoned games aren't live).
    var LIVE_RECENCY_MS = 30 * 60 * 1000;

    function esc(s) {
        var div = document.createElement('div');
        div.textContent = s == null ? '' : String(s);
        // textContent→innerHTML escapes & < >, but NOT quotes, so its output is
        // only safe inside an attribute once we finish the job here. Both
        // contexts are used below — the card's href is an attribute. Escaping
        // quotes is inert in text content, so one helper covers both.
        return div.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function gameDateLabel(iso) {
        if (!iso) return '';
        var d = new Date(iso);
        if (isNaN(d)) return '';
        return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    }

    function renderCard(game) {
        var isLive = game.inProgress &&
            (Date.now() - new Date(game.updatedAt).getTime()) < LIVE_RECENCY_MS;
        var badge = isLive
            ? '<span class="pg-live-badge">LIVE</span>'
            : '<span class="pg-date">' + esc(gameDateLabel(game.gameStartTimestamp)) + '</span>';
        var scores = game.scores || {};
        // Same-origin: the app renders share links itself (/view/<hash>,
        // teams/shareGuest.js) on every static origin. On the API host's
        // copy of this page the backend redirects to the canonical URL.
        var viewerUrl = '/view/' + encodeURIComponent(game.hash);
        return '<a class="pg-card" href="' + esc(viewerUrl) + '">' +
            '<div class="pg-card-top">' + badge + '</div>' +
            '<div class="pg-teams">' +
                '<span class="pg-team">' + esc(game.team) + '</span>' +
                '<span class="pg-score">' + esc(scores.team) + ' – ' + esc(scores.opponent) + '</span>' +
                '<span class="pg-team">' + esc(game.opponent) + '</span>' +
            '</div>' +
            '<div class="pg-cta">Watch ' + (isLive ? 'live' : 'the play-by-play') + ' →</div>' +
        '</a>';
    }

    function init() {
        var section = document.getElementById('publicGamesSection');
        var list = document.getElementById('publicGamesList');
        if (!section || !list) return;

        fetch(API_BASE + '/api/public/games')
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
                var games = (data && data.games) || [];
                if (!games.length) return; // section stays hidden
                list.innerHTML = games.map(renderCard).join('');
                section.style.display = '';

                // The hero's "Watch Live Games" button has nowhere to go
                // unless public games exist (there is no browse-all page),
                // so it stays hidden until this section has cards.
                var watchBtn = document.getElementById('watchLiveGamesBtn');
                if (watchBtn) {
                    watchBtn.href = '#publicGamesSection';
                    watchBtn.style.display = '';
                }
            })
            .catch(function () { /* leave hidden — landing must never break */ });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
