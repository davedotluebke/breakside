/*
 * docs.js: the docs page's clips and table-of-contents highlight.
 *
 * A classic script, loaded at the end of docs.html and by no other page. It
 * is a file and not an inline <script> so that the page runs under a content
 * security policy that allows no inline script (ARCHITECTURE.md § Content
 * security policy).
 */

/*
 * Clips are built from the data-clip slugs rather than written out inline, so
 * adding a clip is one attribute and the markup can't drift from the file names.
 * A slug with no recorded mp4 leaves an empty slot, which collapses to a
 * text-only entry — see the error handler below.
 *
 * Every clip is recorded twice, light and dark (see DEMO_VIDEOS.md), and the
 * pair lives at /docs/clips/<theme>/<slug>.mp4. The theme is chosen here at
 * runtime from prefers-color-scheme and re-chosen if the OS setting changes
 * while the page is open, so the phone in the frame matches the app the reader
 * will actually see.
 */
(function () {
    var darkQuery = window.matchMedia('(prefers-color-scheme: dark)');

    function themeDir() {
        return darkQuery.matches ? 'dark' : 'light';
    }

    function clipUrl(slot, ext) {
        var override = ext === 'mp4' ? slot.dataset.src : slot.dataset.poster;
        if (override) return override.replace('{theme}', themeDir());
        return '/docs/clips/' + themeDir() + '/' + slot.dataset.clip + '.' + ext;
    }

    var built = [];

    document.querySelectorAll('.docs-clip[data-clip]').forEach(function (slot) {
        var frame = document.createElement('div');
        frame.className = 'device-frame';
        var screen = document.createElement('div');
        screen.className = 'device-screen';

        var video = document.createElement('video');
        video.src = clipUrl(slot, 'mp4');
        video.poster = clipUrl(slot, 'jpg');
        video.muted = true;              // property AND attribute — autoplay policies want both
        video.setAttribute('muted', '');
        video.playsInline = true;
        video.setAttribute('playsinline', '');
        video.preload = 'metadata';
        // No native controls: the bar sits over the bottom of the phone screen
        // and hides the very UI the clip is about.
        video.setAttribute('aria-label', slot.dataset.clip.replace(/-/g, ' '));

        // A missing clip shouldn't leave a broken-media box: drop the slot and
        // let the entry reflow to full width.
        video.addEventListener('error', function () {
            var entry = slot.closest('.docs-entry');
            if (entry) entry.classList.add('no-clip');
            slot.remove();
        });

        // The shade is what makes a restart read as a restart rather than as a
        // glitch: the clip rests on its payoff, the screen dips to black, and it
        // comes back at the top. Black rather than the page colour, because the
        // thing going dark is a phone screen — which is also why it works
        // unchanged in both themes.
        var shade = document.createElement('div');
        shade.className = 'device-shade';

        screen.appendChild(video);
        screen.appendChild(shade);
        frame.appendChild(screen);
        slot.appendChild(frame);
        built.push({ slot: slot, video: video, shade: shade });
    });

    // Swap both sources if the OS flips light/dark while the page is open.
    var onThemeChange = function () {
        built.forEach(function (b) {
            var wasPlaying = !b.video.paused;
            b.video.poster = clipUrl(b.slot, 'jpg');
            b.video.src = clipUrl(b.slot, 'mp4');
            if (wasPlaying) b.video.play().catch(function () {});
        });
    };
    if (typeof darkQuery.addEventListener === 'function') {
        darkQuery.addEventListener('change', onThemeChange);
    } else if (typeof darkQuery.addListener === 'function') {
        darkQuery.addListener(onThemeChange);   // Safari < 14
    }

    /*
     * Playback: loop while on screen, resting on the last frame between passes.
     *
     * The rest matters — the last frame is the payoff each clip was choreographed
     * to end on, and a clip that snaps straight back to the start reads as a
     * glitch. Looping means a reader who arrives mid-clip doesn't have to hunt
     * for a replay control, which is why there isn't one.
     *
     * Only clips actually on screen play; everything else is paused, so the page
     * costs about one video at a time no matter how many are on it. Under
     * prefers-reduced-motion nothing plays at all and the posters stand in.
     */
    var REST_MS = 1600;    // how long the payoff frame holds before the dip
    var FADE_MS = 640;     // must match .device-shade's transition in docs.css
    // Time held at FULL black, between the fade finishing and the fade back up.
    // The first version had none — it faded down and immediately back up, so
    // "black" was one instant at the crossover. The rewind happens in here.
    var BLACK_MS = 640;

    var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (!reduce && 'IntersectionObserver' in window) {
        var io = new IntersectionObserver(function (entries) {
            entries.forEach(function (e) {
                var v = e.target;
                if (e.isIntersecting) {
                    v.dataset.onScreen = 'true';
                    if (v.paused && !v.dataset.resting) {
                        v.play().catch(function () { /* autoplay refused — poster stands in */ });
                    }
                } else {
                    v.dataset.onScreen = '';
                    v.pause();
                }
            });
        }, { threshold: 0.55 });

        built.forEach(function (b) {
            var v = b.video, shade = b.shade, timers = [];

            function cancel() {
                timers.forEach(clearTimeout);
                timers = [];
                v.dataset.resting = '';
                shade.classList.remove('on');
            }

            // rest on the last frame -> dip to black -> rewind unseen -> come back up
            v.addEventListener('ended', function () {
                cancel();
                v.dataset.resting = 'true';
                timers.push(setTimeout(function () {
                    if (v.dataset.onScreen !== 'true') return cancel();
                    shade.classList.add('on');
                    timers.push(setTimeout(function () {
                        v.currentTime = 0;      // rewind while nothing is visible
                        timers.push(setTimeout(function () {
                            shade.classList.remove('on');
                            v.dataset.resting = '';
                            if (v.dataset.onScreen === 'true') v.play().catch(function () {});
                        }, BLACK_MS));
                    }, FADE_MS));
                }, REST_MS));
            });

            // Scrolling away mid-dip would otherwise leave the screen black.
            v.addEventListener('pause', function () {
                if (v.dataset.onScreen !== 'true') cancel();
            });

            io.observe(v);
        });
    }

    // Highlight the rail entry for whatever section is on screen.
    var rail = document.querySelector('.docs-rail');
    if (rail && 'IntersectionObserver' in window) {
        var links = {};
        rail.querySelectorAll('a[href^="#"]').forEach(function (a) {
            links[a.getAttribute('href').slice(1)] = a;
        });
        var spy = new IntersectionObserver(function (entries) {
            entries.forEach(function (e) {
                var a = links[e.target.id];
                if (a) a.style.color = e.isIntersecting ? 'var(--brand-orange)' : '';
            });
        }, { rootMargin: '-80px 0px -70% 0px' });
        document.querySelectorAll('.docs-entry[id], .docs-section[id]').forEach(function (el) {
            spy.observe(el);
        });
    }
})();
