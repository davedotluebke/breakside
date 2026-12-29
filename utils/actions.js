/*
 * Click actions for generated markup.
 *
 * Markup built as a string cannot carry a handler: the page's content
 * security policy does not run inline event-handler attributes
 * (onclick="..."), and only code that builds elements one by one can call
 * addEventListener itself. A template instead marks its control with
 * data-app-action="<name>", and the module that owns the behaviour registers
 * a function under that name:
 *
 *     registerAction('show-connection-info', () => showConnectionInfo());
 *     ... `<div class="sync-status-info" data-app-action="show-connection-info">`
 *
 * One click listener on the document does the dispatch, so it keeps working
 * however often the markup is rebuilt, and inside toasts. A name nobody
 * registered does nothing but a console warning (it is a mistake in the
 * code: a misspelt name, or an owner that was never imported;
 * tests/unit/actions.test.mjs holds the names in markup and the registered
 * ones to each other). The name is fixed text in the template, never a value
 * from data.
 *
 * A control that is not a button or a link (a <span>, a <div>) is clicked
 * through this one listener on the document too. iOS Safari passes a tap on
 * such an element up to the document only if the element looks clickable, so
 * css/base.css gives every [data-app-action] element `cursor: pointer`.
 *
 * The attribute is data-app-action and not data-action on purpose: a screen
 * that delegates clicks within its own container (the mail tab's
 * data-action buttons, the Advanced Settings buttons) keeps that name for
 * itself, and the two never see each other's controls.
 *
 * A leaf: no imports. See ARCHITECTURE.md § Markup and text.
 */
const ATTRIBUTE = 'data-app-action';
const handlers = new Map();

/**
 * Register the function a `data-app-action="<name>"` control runs when
 * clicked. A name belongs to one function: registering a second one under it
 * is a mistake and throws.
 * @param {string} name
 * @param {(event: Event, element: Element) => void} handler
 */
export function registerAction(name, handler) {
    if (typeof name !== 'string' || !name || typeof handler !== 'function') {
        throw new TypeError('registerAction(name, handler): a name and a function are required');
    }
    if (handlers.has(name) && handlers.get(name) !== handler) {
        throw new Error(`registerAction: "${name}" is already registered`);
    }
    handlers.set(name, handler);
}

/**
 * Run the action of the nearest [data-app-action] ancestor of a click, if it
 * names a registered one. A disabled control does nothing.
 * @param {Event} event
 * @returns {boolean} whether an action ran
 */
export function dispatchAction(event) {
    const target = event && event.target;
    const element = (target && typeof target.closest === 'function')
        ? target.closest(`[${ATTRIBUTE}]`)
        : null;
    if (!element) return false;
    const name = element.getAttribute(ATTRIBUTE);
    const handler = handlers.get(name);
    if (!handler) {
        console.warn(`No action is registered for ${ATTRIBUTE}="${name}"`);
        return false;
    }
    if (element.disabled) return false;
    handler(event, element);
    return true;
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('click', dispatchAction);
}
