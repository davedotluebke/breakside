/*
 * Unit tests for the sign-in check (auth/captcha.js) and its classic-script
 * twin for the landing pages (landing/captcha.js).
 *
 * The check asks a Cloudflare Turnstile widget for a token right before a
 * sign-in, sign-up or reset request. Two properties matter most and are
 * pinned first:
 *
 *   - with no site key configured it does nothing at all: no script, no
 *     element, no timer, and the answer is undefined at once;
 *   - it is never in the way: whatever goes wrong, the answer is undefined
 *     and the caller's request still goes out.
 *
 * Both copies run through the same cases against a stand-in window and
 * document, so they cannot drift. The page side (the forms, the requests) is
 * tests/scenarios/34-sign-in-check.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { createCaptcha, describeCaptchaError } from '../../auth/captcha.js';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = (path) => readFileSync(join(repoRoot, path), 'utf8');

const SCRIPT_URL = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
const KEY = '1x00000000000000000000AA';

// ── a stand-in page ─────────────────────────────────────────────────────

function makeElement(tag) {
    const listeners = {};
    return {
        tagName: String(tag).toUpperCase(),
        children: [],
        parentNode: null,
        attributes: {},
        textContent: '',
        style: {
            props: {},
            setProperty(name, value) { this.props[name] = value; },
        },
        setAttribute(name, value) { this.attributes[name] = String(value); },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatch(type) { (listeners[type] || []).forEach(fn => fn({ type })); },
        appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
        removeChild(child) {
            child.parentNode = null;
            this.children = this.children.filter(c => c !== child);
            return child;
        },
    };
}

/** A widget API that records what it is asked and answers only when told to. */
function makeTurnstile({ renderThrows = false, renderReturns, executeThrows = false } = {}) {
    const calls = [];
    const widgets = [];
    return {
        calls,
        widgets,
        render(element, params) {
            calls.push('render');
            if (renderThrows) throw new Error('render failed');
            const id = renderReturns === undefined ? `widget-${widgets.length + 1}` : renderReturns;
            widgets.push({ id, element, params });
            return id;
        },
        reset(id) { calls.push(`reset ${id}`); },
        execute(id) {
            calls.push(`execute ${id}`);
            if (executeThrows) throw new Error('execute failed');
        },
    };
}

function makeEnv({ turnstile = null } = {}) {
    const timers = [];
    const warnings = [];
    const head = makeElement('head');
    const body = makeElement('body');
    const win = {
        console: { warn: (...args) => warnings.push(args.join(' ')) },
        setTimeout(fn, ms) { timers.push({ fn, ms, cleared: false }); return timers.length; },
        clearTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
    };
    if (turnstile) win.turnstile = turnstile;
    const doc = { head, body, createElement: makeElement };
    return {
        win, doc, head, body, timers, warnings,
        scripts: () => head.children.filter(el => el.tagName === 'SCRIPT'),
        liveTimers: () => timers.filter(t => !t.cleared),
        /** Fire the live timer that waits `ms`. */
        fire(ms) {
            const timer = timers.find(t => !t.cleared && t.ms === ms);
            assert.ok(timer, `no live ${ms} ms timer`);
            timer.cleared = true;
            timer.fn();
        },
        /** The script has arrived and defined its API. */
        arrive(turnstileApi) {
            win.turnstile = turnstileApi;
            head.children.filter(el => el.tagName === 'SCRIPT').slice(-1)[0].dispatch('load');
        },
    };
}

/** Let every promise callback that is due run. */
const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };

// ── the two copies ──────────────────────────────────────────────────────

const twinSource = read('landing/captcha.js');

const COPIES = {
    'auth/captcha.js': {
        make: (env, siteKey) => createCaptcha({ siteKey, win: env.win, doc: env.doc }),
        describe: describeCaptchaError,
    },
    'landing/captcha.js': {
        // The twin reads the page's globals; give it the stand-ins.
        make: (env, siteKey) => {
            new Function('window', 'document', 'TURNSTILE_SITE_KEY', twinSource)(env.win, env.doc, siteKey);
            return env.win.BREAKSIDE_CAPTCHA;
        },
        describe: (error) => {
            const env = makeEnv();
            new Function('window', 'document', 'TURNSTILE_SITE_KEY', twinSource)(env.win, env.doc, '');
            return env.win.BREAKSIDE_CAPTCHA.describeError(error);
        },
    },
};

for (const [name, copy] of Object.entries(COPIES)) {
    const t = (title, fn) => test(`${name}: ${title}`, fn);

    // ── inert without a key ─────────────────────────────────────────────

    t('with no site key it does nothing at all', async () => {
        for (const noKey of ['', '   ', undefined, null, 42, {}]) {
            const env = makeEnv();
            const check = copy.make(env, noKey);
            assert.equal(check.enabled, false);
            assert.equal(await check.getToken(), undefined);
            assert.equal(await check.prepare(), false);
            assert.deepEqual(env.head.children, []);
            assert.deepEqual(env.body.children, []);
            assert.deepEqual(env.timers, []);
        }
    });

    // ── the usual path ──────────────────────────────────────────────────

    t('the first token loads the script once and runs the widget', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);
        assert.equal(check.enabled, true);

        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.scripts().map(s => s.src), [SCRIPT_URL]);
        assert.equal(env.scripts()[0].async, true);
        assert.deepEqual(api.calls, [], 'nothing can run before the script arrives');

        env.arrive(api);
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        const { params, element } = api.widgets[0];
        assert.equal(params.sitekey, KEY);
        assert.equal(params.execution, 'execute');
        assert.equal(params.appearance, 'interaction-only');
        assert.equal(params.retry, 'never');
        assert.equal(params['refresh-expired'], 'never');
        assert.equal(params['response-field'], false);
        // The widget sits in an element of the check's own, added to the page.
        assert.equal(env.body.children.length, 1);
        assert.ok(env.body.children[0].children[0].children.includes(element));

        params.callback('token-1');
        assert.equal(await asked, 'token-1');

        // Put away a moment later, not from inside the widget's own callback:
        // reset is what takes a ticked box off the page again.
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), [], 'no timer is left running');
    });

    t('every later token is a fresh run of the same widget', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);

        const first = check.getToken();
        await settle();
        env.arrive(api);
        await settle();
        api.widgets[0].params.callback('token-1');
        assert.equal(await first, 'token-1');
        env.fire(0);

        const second = check.getToken();
        await settle();
        // One script, one widget; the reset after the first run is what lets
        // it run again, and it is not done twice.
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
        env.fire(0);
        assert.deepEqual(api.calls, [
            'render', 'execute widget-1', 'reset widget-1', 'execute widget-1', 'reset widget-1',
        ]);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('requests wait their turn', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);

        const first = check.getToken();
        const second = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1'], 'the second has not started');

        api.widgets[0].params.callback('token-1');
        assert.equal(await first, 'token-1');
        await settle();
        // The second took the widget before the first was put away, so it
        // reset the widget itself.
        const secondRun = ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1'];
        assert.deepEqual(api.calls, secondRun);
        // The first run's putting-away comes due now, and must leave the
        // second run alone: a reset here would stop it.
        env.fire(0);
        assert.deepEqual(api.calls, secondRun);

        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
        env.fire(0);
        assert.deepEqual(api.calls, [...secondRun, 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('a request waiting behind a failed one still gets its run', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);

        const first = check.getToken();
        const second = check.getToken();
        await settle();
        api.widgets[0].params['error-callback']('300030');
        assert.equal(await first, undefined);
        await settle();
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1']);

        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
    });

    t('a script that is already on the page is used as it is', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.scripts(), []);
        env.win.turnstile.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('prepare() gets the widget ready without running it', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);

        const ready = check.prepare();
        await settle();
        env.arrive(api);
        assert.equal(await ready, true);
        assert.deepEqual(api.calls, ['render']);

        const asked = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    // ── never in the way ────────────────────────────────────────────────

    t('a widget error answers undefined, is marked as handled, and the widget is put away', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        const handled = api.widgets[0].params['error-callback']('110200');
        assert.equal(handled, true);
        assert.equal(await asked, undefined);
        assert.match(env.warnings.join('\n'), /110200/);

        // Put away a moment later, not from inside the widget's own callback.
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('an error while nobody is waiting only means the next run starts afresh', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);

        // Reported as the widget comes up: a site key the page's host is not
        // listed for, say.
        api.widgets[0].params['error-callback']('110200');
        assert.deepEqual(env.liveTimers(), []);
        assert.deepEqual(api.calls, ['render']);

        const asked = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('a browser the widget does not support answers undefined', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.win.turnstile.widgets[0].params['unsupported-callback']();
        assert.equal(await asked, undefined);
    });

    t('an empty or odd token answers undefined', async () => {
        for (const odd of ['', undefined, null, 7, {}]) {
            const env = makeEnv({ turnstile: makeTurnstile() });
            const check = copy.make(env, KEY);
            const asked = check.getToken();
            await settle();
            env.win.turnstile.widgets[0].params.callback(odd);
            assert.equal(await asked, undefined);
        }
    });

    t('a widget that neither answers nor asks is given up on after twenty seconds', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [20000]);

        env.fire(20000);
        assert.equal(await asked, undefined);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);

        // An answer that arrives afterwards belongs to nobody.
        api.widgets[0].params.callback('late-token');
        await settle();
        assert.deepEqual(env.liveTimers(), []);

        const next = check.getToken();
        await settle();
        api.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('once the widget asks for a tick, the person has two minutes', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        const { params } = api.widgets[0];
        params['before-interactive-callback']();
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [120000], 'the short wait is over');
        params['after-interactive-callback']();
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [120000]);

        env.fire(120000);
        assert.equal(await asked, undefined);
        assert.equal(env.body.children[0].children[0].children[0].style.props.display, 'none');
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('a tick asked for while nobody is waiting starts no timer', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);
        env.win.turnstile.widgets[0].params['before-interactive-callback']();
        assert.deepEqual(env.liveTimers(), []);
    });

    t('a script that cannot be loaded answers undefined, and the next request tries again', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);

        const asked = check.getToken();
        await settle();
        env.scripts()[0].dispatch('error');
        assert.equal(await asked, undefined);
        assert.deepEqual(env.scripts(), [], 'the failed tag is taken out again');
        assert.deepEqual(env.liveTimers(), []);

        const api = makeTurnstile();
        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        env.arrive(api);
        await settle();
        api.widgets[0].params.callback('token-1');
        assert.equal(await again, 'token-1');
    });

    t('a script that takes more than ten seconds answers undefined', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await asked, undefined);
    });

    t('a script that arrives without its API answers undefined', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.arrive(undefined);
        assert.equal(await asked, undefined);
    });

    t('a widget that cannot be drawn answers undefined and leaves nothing on the page', async () => {
        for (const broken of [{ renderThrows: true }, { renderReturns: null }, { renderReturns: '' }, { renderReturns: 7 }]) {
            const env = makeEnv({ turnstile: makeTurnstile(broken) });
            const check = copy.make(env, KEY);
            assert.equal(await check.getToken(), undefined);
            assert.deepEqual(env.body.children, []);

            // A working widget is drawn the next time.
            env.win.turnstile = makeTurnstile();
            const again = check.getToken();
            await settle();
            env.win.turnstile.widgets[0].params.callback('token-1');
            assert.equal(await again, 'token-1');
        }
    });

    t('a challenge that cannot be started answers undefined', async () => {
        const env = makeEnv({ turnstile: makeTurnstile({ executeThrows: true }) });
        const check = copy.make(env, KEY);
        assert.equal(await check.getToken(), undefined);
        env.fire(0);
        assert.deepEqual(env.liveTimers(), []);
    });

    // ── when a person has to act ────────────────────────────────────────

    t('the caption shows only while the widget needs the person', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        // A strip across the foot of the page that lets clicks through, and
        // in it the panel that holds the caption and the widget.
        const box = env.body.children[0];
        const panel = box.children[0];
        const caption = panel.children[0];
        assert.equal(box.attributes.id, 'signInCheck');
        assert.equal(box.style.props.position, 'fixed');
        assert.equal(box.style.props['pointer-events'], 'none');
        assert.equal(panel.style.props['pointer-events'], 'auto');
        assert.ok(caption.textContent.length > 10);
        assert.equal(caption.style.props.display, 'none');

        const { params } = env.win.turnstile.widgets[0];
        params['before-interactive-callback']();
        assert.equal(caption.style.props.display, 'block');
        params['after-interactive-callback']();
        assert.equal(caption.style.props.display, 'none');

        params['before-interactive-callback']();
        params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(caption.style.props.display, 'none', 'an answer puts the caption away');
    });

    // ── the refusal, in words ───────────────────────────────────────────

    t('a refusal over the check is put in plain words', () => {
        const sentence = copy.describe({ code: 'captcha_failed', message: 'captcha protection: request disallowed (no captcha response (captcha_token) found in request)' });
        assert.match(sentence, /security check/i);
        assert.doesNotMatch(sentence, /captcha/i);
        assert.equal(copy.describe({ error_code: 'captcha_failed' }), sentence);
        assert.equal(copy.describe({ status: 400, message: 'captcha verification process failed' }), sentence);
        assert.equal(copy.describe({ msg: 'Captcha check failed' }), sentence);
    });

    t('any other answer is left to its own words', () => {
        assert.equal(copy.describe({ code: 'invalid_credentials', message: 'Invalid login credentials' }), null);
        assert.equal(copy.describe({ code: 400, message: 'Bad request' }), null);
        assert.equal(copy.describe({}), null);
        assert.equal(copy.describe(null), null);
        assert.equal(copy.describe(undefined), null);
    });
}

// ── the two copies are one text ─────────────────────────────────────────

/** The source of one top-level function, without its indentation. */
function functionSource(source, name) {
    const start = source.search(new RegExp(`^( *)(?:export )?function ${name}\\(`, 'm'));
    assert.notEqual(start, -1, `function ${name} not found`);
    const indent = source.slice(start).match(/^ */)[0];
    const end = source.indexOf(`\n${indent}}\n`, start);
    assert.notEqual(end, -1, `end of function ${name} not found`);
    return source.slice(start, end + indent.length + 2)
        .split('\n')
        .map(line => line.slice(indent.length))
        .join('\n')
        .replace(/^export /, '');
}

test('the landing twin has the same two functions, word for word', () => {
    const moduleSource = read('auth/captcha.js');
    for (const name of ['createCaptcha', 'describeCaptchaError']) {
        assert.equal(functionSource(twinSource, name), functionSource(moduleSource, name), name);
    }
});

// ── configuration ───────────────────────────────────────────────────────

const appKey = (read('auth/config.js').match(/^const BREAKSIDE_TURNSTILE_SITE_KEY = '([^']*)';$/m) || [])[1];
const landingKey = (read('landing/supabaseInit.js').match(/^const TURNSTILE_SITE_KEY = '([^']*)';$/m) || [])[1];

test('the app and the landing pages are configured with the same site key', () => {
    assert.notEqual(appKey, undefined, 'auth/config.js no longer declares BREAKSIDE_TURNSTILE_SITE_KEY');
    assert.notEqual(landingKey, undefined, 'landing/supabaseInit.js no longer declares TURNSTILE_SITE_KEY');
    assert.equal(landingKey, appKey);
    assert.match(read('auth/config.js'), /TURNSTILE_SITE_KEY: BREAKSIDE_TURNSTILE_SITE_KEY,/);
});

test('the site key is empty or looks like one', () => {
    // A site key is public. The widget's secret key is not, and never belongs
    // in this repository: it goes into the Supabase dashboard.
    assert.match(appKey, /^(|[0-9]x[0-9A-Za-z_-]{16,})$/);
});

test('with a site key set, the privacy page says who runs the check', () => {
    if (appKey === '') return;
    assert.match(read('privacy.html'), /Turnstile/, 'privacy.html must name the check once a site key is configured');
});

test('the landing pages load the check before the scripts that use it', () => {
    for (const [page, user] of [['landing/index.html', 'landing.js'], ['landing/join.html', 'join.js']]) {
        const scripts = [...read(page).matchAll(/<script src="([^"]+)"><\/script>/g)].map(m => m[1].replace(/^\/landing\//, ''));
        const at = (file) => scripts.indexOf(file);
        assert.notEqual(at('captcha.js'), -1, `${page} does not load captcha.js`);
        assert.ok(at('supabaseInit.js') < at('captcha.js'), `${page}: captcha.js needs supabaseInit.js first`);
        assert.ok(at('captcha.js') < at(user), `${page}: ${user} needs captcha.js first`);
    }
});
