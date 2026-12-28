/**
 * The sign-in check for the landing pages: the classic-script twin of
 * auth/captcha.js.
 *
 * The landing pages are classic scripts and share no files with the app
 * (ARCHITECTURE.md § Module Loading), so they cannot import the app's copy.
 * The two functions below are that file's, word for word;
 * tests/unit/captcha.test.mjs fails if they differ and runs both copies
 * through the same cases. Read auth/captcha.js for what the check is, why it
 * does nothing until a site key is set, and why it is never in the way of a
 * request.
 *
 * Load after supabaseInit.js, which holds the site key (TURNSTILE_SITE_KEY),
 * and before landing.js / join.js, which use:
 *
 *   window.BREAKSIDE_CAPTCHA.getToken()        -> Promise<string|undefined>
 *   window.BREAKSIDE_CAPTCHA.prepare()         -> Promise<boolean>
 *   window.BREAKSIDE_CAPTCHA.describeError(e)  -> string|null
 *   window.BREAKSIDE_CAPTCHA.enabled           -> boolean
 */
(function () {
    // auth/captcha.js's createCaptcha(), as it stands there.
    function createCaptcha(options) {
        const win = options.win;
        const doc = options.doc;
        const siteKey = typeof options.siteKey === 'string' ? options.siteKey.trim() : '';
        const enabled = siteKey !== '';

        const SCRIPT_URL = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
        const LOAD_TIMEOUT_MS = 10000;
        // How long a script that ran out of time still counts as on its way.
        const LATE_SCRIPT_MS = 30000;
        // How long the widget has to answer, or to ask the person for a tick: a
        // widget that does neither must not hold a sign-in for long.
        const ANSWER_TIMEOUT_MS = 20000;
        // Once it has asked: long enough for a person to notice the box and tick it.
        const TICK_TIMEOUT_MS = 120000;
        const CAPTION = 'One more step: tick the box below to continue.';

        let scriptLoading = null;   // the load in flight or done; null after a failure
        let lateTag = null;         // a script tag that ran out of time and is still loading
        let box = null;             // this check's element at the foot of the page
        let panel = null;           // what shows in it when the widget asks for a tick
        let caption = null;
        let widgetId = null;
        let drawnBy = null;         // the API object that drew the widget
        let fresh = false;          // drawn or reset since its last run, so execute() gives a new token
        let runs = 0;               // token requests started so far
        let finishRequest = null;   // ends the token request in flight
        let whenAsked = null;       // what the request in flight does when the widget asks for a tick
        let cameFrom = null;        // where the focus was when it was moved to the panel
        let queue = Promise.resolve();

        function warn(what, detail) {
            if (win.console && typeof win.console.warn === 'function') {
                win.console.warn('[sign-in check] ' + what + (detail ? ': ' + detail : ''));
            }
        }

        function apiReady() {
            return !!(win.turnstile && typeof win.turnstile.render === 'function');
        }

        function loadScript() {
            if (apiReady()) return Promise.resolve();
            if (scriptLoading) return scriptLoading;
            // An earlier attempt ran out of time and its tag is still in the
            // page, still loading. For now no second tag (two copies of the
            // script would both run) and no second wait: this request goes
            // without a token, and the script, if it does arrive, is there for
            // the one after.
            if (lateTag) return Promise.reject(new Error('the script is still loading'));
            scriptLoading = new Promise(function (resolve, reject) {
                const script = doc.createElement('script');
                let timer = null;
                let lateTimer = null;
                let done = false;
                function finish(problem) {
                    if (done) return;
                    done = true;
                    win.clearTimeout(timer);
                    if (!problem) {
                        resolve();
                        return;
                    }
                    // Forget this attempt, so a later request starts a new one.
                    scriptLoading = null;
                    reject(new Error(problem));
                }
                function notLateAnyMore() {
                    win.clearTimeout(lateTimer);
                    if (lateTag === script) lateTag = null;
                }
                function takeOut() {
                    notLateAnyMore();
                    if (script.parentNode) script.parentNode.removeChild(script);
                }
                script.src = SCRIPT_URL;
                script.async = true;
                script.addEventListener('load', function () {
                    if (apiReady()) {
                        // In time, or late: either way the API is there now.
                        notLateAnyMore();
                        finish(null);
                        return;
                    }
                    takeOut();
                    finish('the script arrived without its API');
                });
                script.addEventListener('error', function () {
                    takeOut();
                    finish('the script could not be loaded');
                });
                timer = win.setTimeout(function () {
                    // The API is there all the same: an earlier tag, no longer
                    // waited for, brought it while this one was on its way.
                    if (apiReady()) {
                        finish(null);
                        return;
                    }
                    // The tag stays in the page: taking it out would not stop
                    // the download, and the script would still run on arrival.
                    lateTag = script;
                    // A download can hang for as long as the browser lets it,
                    // and the page must not be without its check for that long.
                    // After a while this tag is no longer waited for, and the
                    // next request starts a new load beside it. The script
                    // copes with arriving twice (the copy that comes second
                    // keeps what is there and says so on the console), and
                    // drawWidget() copes if one day it does not.
                    lateTimer = win.setTimeout(notLateAnyMore, LATE_SCRIPT_MS);
                    finish('the script took too long to load');
                }, LOAD_TIMEOUT_MS);
                doc.head.appendChild(script);
            });
            return scriptLoading;
        }

        // The caption is a live region that is always in the page: its text is
        // set when the widget asks for the person and taken away afterwards, and
        // a change of text is what a screen reader announces. (Text that is
        // already in an element when it is un-hidden is not reliably read out.)
        function showCaption(on) {
            if (!box) return;
            caption.textContent = on ? CAPTION : '';
            caption.style.setProperty('margin', on ? '0 0 8px' : '0');
            panel.style.setProperty('padding', on ? '10px' : '0');
            panel.style.setProperty('background', on ? 'rgba(17, 24, 39, 0.95)' : 'transparent');
            panel.style.setProperty('box-shadow', on ? '0 8px 30px rgba(0, 0, 0, 0.35)' : 'none');
        }

        function answer(token) {
            if (finishRequest) finishRequest(token);
        }

        function focusIsInTheBox() {
            const active = doc.activeElement;
            return !!(active && box && typeof box.contains === 'function' && box.contains(active));
        }

        // The widget wants the person. They have usually just typed a password,
        // so on a phone the keyboard is up and covers the foot of the page. The
        // focus goes from the field they were in to the panel: that closes the
        // keyboard, and it puts a keyboard's next Tab, and a screen reader, at
        // the box to tick. To the panel and not to the widget's frame: the
        // widget keeps its frame where the page cannot reach it.
        function bringToTheWidget() {
            if (focusIsInTheBox()) return;
            const active = doc.activeElement;
            cameFrom = active && active !== doc.body ? active : null;
            try {
                panel.focus({ preventScroll: true });
            } catch (error) { /* the fallback below */ }
            // A panel that would not take the focus: the keyboard is closed all
            // the same.
            if (!focusIsInTheBox() && cameFrom && typeof cameFrom.blur === 'function') cameFrom.blur();
        }

        // The run is over. Focus that is still in the panel or the widget goes
        // back to the field it was taken from, or to nothing if that field
        // cannot have it; focus the person has moved somewhere else stays there.
        function giveTheFocusBack() {
            const from = cameFrom;
            cameFrom = null;
            if (!focusIsInTheBox()) return;
            try {
                if (from && typeof from.focus === 'function') from.focus({ preventScroll: true });
            } catch (error) { /* the fallback below */ }
            if (focusIsInTheBox() && typeof doc.activeElement.blur === 'function') doc.activeElement.blur();
        }

        // Back to its resting state: out of sight, ready to run again. A widget
        // that has run keeps its last token, and one that asked for a tick stays
        // on the page showing the outcome, so every run ends here. Done a moment
        // later, never from inside one of the widget's own callbacks, and not at
        // all if the next request has taken the widget by then (it resets the
        // widget itself, and a second reset would stop its run).
        function putAway() {
            const after = runs;
            win.setTimeout(function () {
                if (runs !== after || fresh) return;
                try {
                    win.turnstile.reset(widgetId);
                    fresh = true;
                } catch (error) { /* the next request tries the reset again */ }
            }, 0);
        }

        function drawWidget() {
            // A widget belongs to the API object that drew it. If the page's API
            // object is another one by now (a second copy of the script that did
            // not keep the first), the widget's id means nothing to it: the
            // widget is taken off the page and drawn again. Not while a request
            // is waiting on it; the call after that one does it.
            if (widgetId !== null && drawnBy !== win.turnstile && !finishRequest) {
                if (box && box.parentNode) box.parentNode.removeChild(box);
                box = null;
                panel = null;
                caption = null;
                widgetId = null;
            }
            if (widgetId !== null) return;

            // Styled from here, through the style object, because the app and
            // the landing pages share no stylesheet. A strip across the foot of
            // the page that lets clicks through, with a panel centred in it. At
            // rest the panel is empty and takes no room. It sits above every
            // dialog: when the widget does ask for a tick, it must be reachable.
            function styled(tag, look) {
                const made = doc.createElement(tag);
                Object.keys(look).forEach(function (name) {
                    made.style.setProperty(name, look[name]);
                });
                return made;
            }
            const element = styled('div', {
                'position': 'fixed',
                'left': '0',
                'right': '0',
                'bottom': '16px',
                'z-index': '2147483000',
                'display': 'flex',
                'justify-content': 'center',
                'pointer-events': 'none',
            });
            element.setAttribute('id', 'signInCheck');
            const inner = styled('div', {
                'pointer-events': 'auto',
                // The widget is 300 wide; with the padding this still fits the
                // narrowest phones.
                'max-width': '100vw',
                'box-sizing': 'border-box',
                'border-radius': '10px',
                'text-align': 'center',
                'font': '14px/1.4 system-ui, sans-serif',
                'color': '#ffffff',
            });
            // It can be given the focus from here (bringToTheWidget()), and is
            // never a stop of its own on the way through the page with Tab.
            inner.setAttribute('tabindex', '-1');
            inner.setAttribute('role', 'group');
            inner.setAttribute('aria-label', 'Security check');
            // Empty at rest, so it takes no room; see showCaption().
            const text = styled('p', { 'margin': '0' });
            text.setAttribute('role', 'status');
            text.setAttribute('aria-live', 'polite');
            const slot = doc.createElement('div');
            inner.appendChild(text);
            inner.appendChild(slot);
            element.appendChild(inner);
            doc.body.appendChild(element);
            box = element;
            panel = inner;
            caption = text;

            let id = null;
            // Set before render(): an error the widget reports from inside it
            // clears this again, and the first run then starts with a reset.
            fresh = true;
            try {
                id = win.turnstile.render(slot, {
                    'sitekey': siteKey,
                    // Nothing runs until execute(); the widget stays out of
                    // sight unless the person has to act.
                    'execution': 'execute',
                    'appearance': 'interaction-only',
                    // One attempt per request. A failed one is reported and the
                    // person's next try starts a new one; a retry behind their
                    // back would produce a token nobody is waiting for.
                    'retry': 'never',
                    'refresh-expired': 'never',
                    // A box nobody ticks in time: the widget says so (below) and
                    // stops. Left to itself it would start over and ask again,
                    // for a request nobody is waiting on any more.
                    'refresh-timeout': 'never',
                    'response-field': false,
                    'callback': function (token) {
                        answer(typeof token === 'string' && token !== '' ? token : undefined);
                    },
                    'error-callback': function (code) {
                        warn('the challenge failed', String(code));
                        fresh = false;
                        answer(undefined);
                        // Tells the widget the error has been dealt with.
                        return true;
                    },
                    'unsupported-callback': function () { answer(undefined); },
                    'timeout-callback': function () {
                        warn('the challenge was not answered in time');
                        fresh = false;
                        answer(undefined);
                    },
                    'before-interactive-callback': function () {
                        // Nobody is waiting: no caption for a box that answers
                        // nothing. If the run this belongs to is over and
                        // putting the widget away did not take, one more try.
                        if (!finishRequest) {
                            if (!fresh) putAway();
                            return;
                        }
                        showCaption(true);
                        if (whenAsked) whenAsked();
                    },
                    'after-interactive-callback': function () { showCaption(false); },
                });
            } catch (error) {
                id = null;
            }
            if (typeof id !== 'string' || id === '') {
                doc.body.removeChild(element);
                box = null;
                panel = null;
                caption = null;
                fresh = false;
                throw new Error('the widget could not be drawn');
            }
            widgetId = id;
            drawnBy = win.turnstile;
        }

        function requestToken() {
            return new Promise(function (resolve) {
                let timer = null;
                function giveUpAfter(ms) {
                    win.clearTimeout(timer);
                    timer = win.setTimeout(function () {
                        if (finishRequest) finishRequest(undefined);
                    }, ms);
                }
                runs += 1;
                finishRequest = function (token) {
                    finishRequest = null;
                    whenAsked = null;
                    win.clearTimeout(timer);
                    giveTheFocusBack();
                    showCaption(false);
                    putAway();
                    resolve(token);
                };
                // The longer wait starts once, the first time the widget asks:
                // a widget that asks again must not win the person more time
                // each time, or a sign-in could hang for as long as it kept
                // asking.
                let asked = false;
                whenAsked = function () {
                    if (asked) return;
                    asked = true;
                    giveUpAfter(TICK_TIMEOUT_MS);
                    bringToTheWidget();
                };
                giveUpAfter(ANSWER_TIMEOUT_MS);
                try {
                    // A widget gives one token per run; reset() is what lets
                    // execute() run it again for a new one.
                    if (!fresh) win.turnstile.reset(widgetId);
                    fresh = false;
                    win.turnstile.execute(widgetId);
                } catch (error) {
                    warn('the challenge could not be started', error && error.message);
                    if (finishRequest) finishRequest(undefined);
                }
            });
        }

        /**
         * A fresh token for one request, or undefined when there is none to be
         * had. Never rejects.
         */
        function getToken() {
            if (!enabled) return Promise.resolve(undefined);
            const run = queue.then(function () {
                return loadScript().then(function () {
                    drawWidget();
                    return requestToken();
                }).catch(function (error) {
                    warn('no token for this request', error && error.message);
                    return undefined;
                });
            });
            queue = run;
            return run;
        }

        /**
         * Load the script and draw the widget ahead of the first request, so the
         * request itself only has to wait for the challenge. Call it when a
         * sign-in form comes up. Resolves true when the widget is ready.
         */
        function prepare() {
            if (!enabled) return Promise.resolve(false);
            return loadScript().then(function () {
                drawWidget();
                return true;
            }).catch(function () {
                return false;
            });
        }

        return { enabled: enabled, prepare: prepare, getToken: getToken };
    }

    // auth/captcha.js's describeCaptchaError(), as it stands there.
    function describeCaptchaError(error, checkIsOn) {
        const DID_NOT_GO_THROUGH = 'The security check for this form did not go through. Check your connection, '
            + 'switch off any content blocker for this page, and try again. If it keeps failing, reload the page.';
        const OUT_OF_DATE = 'This page is out of date and cannot run the security check for this form. '
            + 'Reload it and try again.';
        if (!error) return null;
        const code = typeof error.code === 'string' ? error.code : (error.error_code || '');
        const text = String(error.message || error.msg || '');
        // Already one of the two sentences (put in words closer to the request,
        // where the page's state was known): leave it as it is.
        if (text === DID_NOT_GO_THROUGH || text === OUT_OF_DATE) return text;
        if (code === 'captcha_failed' || /captcha/i.test(text)) {
            return checkIsOn === false ? OUT_OF_DATE : DID_NOT_GO_THROUGH;
        }
        return null;
    }

    const check = createCaptcha({
        // typeof, so a page where supabaseInit.js did not load has the check
        // off and not a script error.
        siteKey: typeof TURNSTILE_SITE_KEY === 'undefined' ? '' : TURNSTILE_SITE_KEY,
        win: window,
        doc: document,
    });

    window.BREAKSIDE_CAPTCHA = {
        enabled: check.enabled,
        prepare: check.prepare,
        getToken: check.getToken,
        // A page without a site key gets the "out of date, reload" advice.
        describeError: function (error) { return describeCaptchaError(error, check.enabled); },
    };
})();
