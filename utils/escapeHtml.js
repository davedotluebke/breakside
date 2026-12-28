/*
 * Escaping for values placed into markup.
 *
 * Much of the UI is built as HTML strings (template literals assigned to
 * innerHTML). Every value in such a string that is not itself markup (a
 * name, a jersey number, a score, an id, a URL, a string from the server)
 * goes through escapeHtml() at the point it is interpolated, so it shows as
 * typed and can never become an element or an attribute.
 *
 * One function serves both positions, element content and a quoted
 * attribute value: it escapes both quote characters as well as & < >.
 * escapeAttr is the same function under the name that reads right inside an
 * attribute. Attribute values in templates are always quoted; an unquoted
 * one is not protected by any escaping.
 *
 * This is the only escaper in the app modules (tests/unit/escapeHtml.test.mjs
 * keeps it that way). It is a leaf: no imports and no DOM, so the field
 * renderer and the node unit tests can load it. ARCHITECTURE.md § Markup and
 * text has the rules for the code that calls it.
 */
const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

/**
 * `value` as text that is safe in element content and in a quoted attribute.
 * null and undefined become ''; anything else is turned into a string first
 * (a number, or a value of an unexpected type from a synced document). A
 * value that cannot be turned into a string at all (a record whose own
 * `toString` is not a function) becomes '' too: one odd field must not stop
 * the screen that shows it from being drawn.
 * @param {*} value
 * @returns {string}
 */
export function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    let text;
    try {
        text = String(value);
    } catch (e) {
        return '';
    }
    return text.replace(/[&<>"']/g, ch => ENTITIES[ch]);
}

/** escapeHtml, for an attribute value: `title="${escapeAttr(name)}"`. */
export const escapeAttr = escapeHtml;

/**
 * A number for markup: a count, a score, a coordinate. A value that is not
 * a finite number (a string or an object where a number belongs) becomes
 * `fallback`, so what is written is always digits.
 * @param {*} value
 * @param {number} [fallback=0]
 * @returns {number}
 */
export function safeNumber(value, fallback = 0) {
    return (typeof value === 'number' && Number.isFinite(value)) ? value : fallback;
}

/**
 * A team icon address for an <img>: icons are stored as `data:image/...`
 * URLs (the server fetches the picture a coach names and hands it back
 * inline), so that is the only form an icon is drawn from. Anything else
 * yields '' and the caller falls back to the team's symbol or name.
 * @param {*} url
 * @returns {string}
 */
export function safeIconUrl(url) {
    if (typeof url !== 'string') return '';
    return /^data:image\/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+=*$/i.test(url) ? url : '';
}

/**
 * An address for a link (`href`) that came from outside the app: returned
 * only if it parses as an absolute https: URL, otherwise ''. The caller
 * still escapes it for the attribute it goes into.
 * @param {*} url
 * @returns {string}
 */
export function safeHttpsUrl(url) {
    if (typeof url !== 'string') return '';
    try {
        return new URL(url).protocol === 'https:' ? url : '';
    } catch (e) {
        return '';
    }
}
