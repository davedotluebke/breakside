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
        // How long the widget has to answer, or to ask the person for a tick: a
        // widget that does neither must not hold a sign-in for long.
        const ANSWER_TIMEOUT_MS = 20000;
        // Once it has asked: long enough for a person to notice the box and tick it.
        const TICK_TIMEOUT_MS = 120000;

        let scriptLoading = null;   // the load in flight or done; null after a failure
        let box = null;             // this check's element at the foot of the page
        let panel = null;           // what shows in it when the widget asks for a tick
        let caption = null;
        let widgetId = null;
        let fresh = false;          // drawn or reset since its last run, so execute() gives a new token
        let runs = 0;               // token requests started so far
        let finishRequest = null;   // ends the token request in flight
        let allowForTick = null;    // gives the request in flight the longer wait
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
            scriptLoading = new Promise(function (resolve, reject) {
                const script = doc.createElement('script');
                let timer = null;
                let done = false;
                function finish(problem) {
                    if (done) return;
                    done = true;
                    win.clearTimeout(timer);
                    if (!problem) {
                        resolve();
                        return;
                    }
                    // Forget this attempt, so the next request starts a new one.
                    scriptLoading = null;
                    if (script.parentNode) script.parentNode.removeChild(script);
                    reject(new Error(problem));
                }
                script.src = SCRIPT_URL;
                script.async = true;
                script.addEventListener('load', function () {
                    finish(apiReady() ? null : 'the script arrived without its API');
                });
                script.addEventListener('error', function () {
                    finish('the script could not be loaded');
                });
                timer = win.setTimeout(function () {
                    finish('the script took too long to load');
                }, LOAD_TIMEOUT_MS);
                doc.head.appendChild(script);
            });
            return scriptLoading;
        }

        function showCaption(on) {
            if (!box) return;
            caption.style.setProperty('display', on ? 'block' : 'none');
            panel.style.setProperty('padding', on ? '10px' : '0');
            panel.style.setProperty('background', on ? 'rgba(17, 24, 39, 0.95)' : 'transparent');
            panel.style.setProperty('box-shadow', on ? '0 8px 30px rgba(0, 0, 0, 0.35)' : 'none');
        }

        function answer(token) {
            if (finishRequest) finishRequest(token);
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
            const text = styled('p', { 'margin': '0 0 8px', 'display': 'none' });
            text.setAttribute('role', 'status');
            text.textContent = 'One more step: tick the box below to continue.';
            const slot = doc.createElement('div');
            inner.appendChild(text);
            inner.appendChild(slot);
            element.appendChild(inner);
            doc.body.appendChild(element);
            box = element;
            panel = inner;
            caption = text;

            let id = null;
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
                    'before-interactive-callback': function () {
                        showCaption(true);
                        if (allowForTick) allowForTick();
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
                throw new Error('the widget could not be drawn');
            }
            widgetId = id;
            fresh = true;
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
                    allowForTick = null;
                    win.clearTimeout(timer);
                    showCaption(false);
                    putAway();
                    resolve(token);
                };
                allowForTick = function () { giveUpAfter(TICK_TIMEOUT_MS); };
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
    function describeCaptchaError(error) {
        if (!error) return null;
        const code = typeof error.code === 'string' ? error.code : (error.error_code || '');
        const text = String(error.message || error.msg || '');
        if (code === 'captcha_failed' || /captcha/i.test(text)) {
            return 'The security check for this form did not go through. Check your connection, '
                + 'switch off any content blocker for this page, and try again.';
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
        describeError: describeCaptchaError,
    };
})();
