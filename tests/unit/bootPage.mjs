/*
 * A stand-in page for boot.js, so the unit tests can run the file as shipped.
 *
 * boot.js is a classic script that reaches the page only through `window`
 * and `document` (see its header). runBoot() evaluates the real source with
 * the stand-ins below in their place and hands back what the script did:
 * where it sent the page, what it set on <html>, which <link> tags it added.
 *
 * Not a test file (the runner's glob is *.test.mjs); used by boot.test.mjs
 * and shortLinkShim.test.mjs.
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

export const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
export const BOOT_SOURCE = readFileSync(join(repoRoot, 'boot.js'), 'utf8');

/** The least of an element that boot.js uses. */
class FakeElement {
    constructor(tagName, attributes = {}) {
        this.tagName = tagName;
        this.attributes = { ...attributes };
        this.children = [];
        this.classes = [];
        this.classList = { add: name => { if (!this.classes.includes(name)) this.classes.push(name); } };
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
    appendChild(child) { this.children.push(child); return child; }
}

/**
 * Run boot.js against a stand-in page.
 *
 * @param {object} [options]
 * @param {string} [options.href] - the address the page was opened at
 * @param {Object<string,string>} [options.storage] - localStorage contents
 * @param {boolean} [options.storageThrows] - localStorage refuses to be read
 * @param {boolean} [options.prefersDark] - the device's colour scheme
 * @param {boolean} [options.matchMedia] - false: the browser has no matchMedia
 * @param {boolean} [options.mutationObserver] - false: no MutationObserver
 * @param {boolean} [options.appTitle] - false: the page has no #appTitle meta
 * @returns the page, with what the script did to it
 */
export function runBoot({
    href = 'https://www.breakside.pro/',
    storage = {},
    storageThrows = false,
    prefersDark = false,
    matchMedia = true,
    mutationObserver = true,
    appTitle = true,
} = {}) {
    const url = new URL(href);
    const html = new FakeElement('html');
    const head = new FakeElement('head');
    const appTitleMeta = appTitle
        ? new FakeElement('meta', { name: 'apple-mobile-web-app-title', id: 'appTitle', content: 'Breakside' })
        : null;

    const page = {
        /** Where the script sent the page, or null if it left it alone. */
        replacedWith: null,
        html,
        head,
        appTitleMeta,
        /** The <body>, once parseBody() has "parsed" it. */
        body: null,
        /** Every element with data-dark-src the parser has added so far. */
        images: [],
        /** Each MutationObserver the script made: { callback, observed, disconnected }. */
        observers: [],
        /** Listeners the script put on the document, by event name. */
        listeners: {},
        /** Listeners the script put on the window, by event name. */
        windowListeners: {},
        window: null,
        document: null,
    };

    const document = {
        documentElement: html,
        head,
        get body() { return page.body; },
        title: 'Breakside - Ultimate Frisbee Tracker',
        createElement: tagName => new FakeElement(tagName),
        getElementById: id => (id === 'appTitle' ? appTitleMeta : null),
        querySelectorAll: selector => {
            if (selector !== '[data-dark-src]') throw new Error(`unexpected selector ${selector}`);
            return page.images.slice();
        },
        addEventListener: (type, listener) => {
            (page.listeners[type] = page.listeners[type] || []).push(listener);
        },
        // No write(): the script must not use it.
    };

    class FakeMutationObserver {
        constructor(callback) {
            this.record = { callback, observed: [], disconnected: false };
            page.observers.push(this.record);
        }
        observe(target, options) { this.record.observed.push({ target, options }); }
        disconnect() { this.record.disconnected = true; }
    }

    const window = {
        location: {
            pathname: url.pathname,
            hostname: url.hostname,
            search: url.search,
            hash: url.hash,
            replace: to => { page.replacedWith = to; },
        },
        URLSearchParams,
        addEventListener: (type, listener) => {
            (page.windowListeners[type] = page.windowListeners[type] || []).push(listener);
        },
    };
    Object.defineProperty(window, 'localStorage', {
        get() {
            if (storageThrows) throw new Error('The operation is insecure.');
            return { getItem: key => (key in storage ? storage[key] : null) };
        },
    });
    if (matchMedia) {
        window.matchMedia = query => ({
            matches: query === '(prefers-color-scheme: dark)' ? prefersDark : false,
        });
    }
    if (mutationObserver) window.MutationObserver = FakeMutationObserver;

    page.window = window;
    page.document = document;

    /**
     * What the parser does next: add the <body> (the first time), then the
     * given images, then let the observers have their say, as the browser
     * does before it paints.
     * @param {Array<Object<string,string>>} [images] - attributes of each <img>
     */
    page.parse = (images = []) => {
        if (!page.body) page.body = new FakeElement('body');
        const added = images.map(attributes => new FakeElement('img', attributes));
        page.images.push(...added);
        page.observers.filter(o => !o.disconnected).forEach(o => o.callback([], o));
        return added;
    };

    /** The parse is over. */
    page.finishParsing = () => {
        (page.listeners.DOMContentLoaded || []).forEach(listener => listener());
    };

    /** The <link> tags the script added to <head>, as plain attribute maps. */
    page.links = () => head.children.filter(el => el.tagName === 'link').map(el => ({ ...el.attributes }));

    new Function('window', 'document', BOOT_SOURCE)(window, document);
    return page;
}
