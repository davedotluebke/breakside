/*
 * Tables keyed by an id or a name that came from a document.
 *
 * An id is whatever a synced document, a server reply or localStorage says
 * it is, and it may be spelled like one of the names every JavaScript object
 * has ("constructor", "toString", "__proto__", ...). An ordinary object ({})
 * used as a table answers to those names as well as to its own entries.
 *
 * A table made here has no prototype, so an id of any spelling is only a
 * key: it is absent until it is added, and adding it, or writing through
 * `table[id]`, changes nothing else.
 * Object.keys / entries / values, `in`, `for...in`, `delete` and
 * JSON.stringify work on such a table as on any object. It has no methods of
 * its own (no table.hasOwnProperty(), no string form).
 *
 * For a table that has to stay a plain object (one handed to code that
 * compares or copies it), ownEntry() reads it without the inherited names.
 *
 * A leaf: no imports and no DOM. See ARCHITECTURE.md § Markup and text.
 */

/** An empty table. */
export function newIdTable() {
    return Object.create(null);
}

/**
 * A table holding the own entries of `source`: for one that came out of
 * JSON.parse or a server reply. Anything that is not a record (null, an
 * array, a string) gives an empty table.
 * @param {*} source
 * @returns {Object}
 */
export function toIdTable(source) {
    const table = Object.create(null);
    if (source && typeof source === 'object' && !Array.isArray(source)) {
        for (const key of Object.keys(source)) table[key] = source[key];
    }
    return table;
}

/**
 * `items` grouped into arrays by `keyOf(item)`, each group in the order the
 * items came. A key that is not a string is filed under the string it turns
 * into, as on a plain object (null under "null").
 * @param {Iterable|null|undefined} items
 * @param {(item: *) => *} keyOf
 * @returns {Object<string, Array>}
 */
export function groupById(items, keyOf) {
    const table = Object.create(null);
    for (const item of items || []) {
        (table[keyOf(item)] ||= []).push(item);
    }
    return table;
}

/**
 * `table[id]` if the table itself holds an entry under `id`, otherwise
 * undefined: for reading a plain object that is keyed by ids.
 * @param {*} table
 * @param {*} id
 * @returns {*}
 */
export function ownEntry(table, id) {
    if (!table || (typeof table !== 'object' && typeof table !== 'function')) return undefined;
    return Object.prototype.hasOwnProperty.call(table, id) ? table[id] : undefined;
}
