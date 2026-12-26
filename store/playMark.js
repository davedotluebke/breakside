/*
 * A mark of the play a copy of a game holds, so this device can tell whether
 * it has recorded anything since the server last stored or supplied its copy.
 *
 * The server's play token (`basePlay`, ARCHITECTURE.md § Diverged game copies)
 * says which server state a copy grew from; it is computed over the stored
 * JSON and cannot be recomputed here. The mark is this device's own
 * counterpart: taken from the points as this device serializes them at the
 * moment the base is set (`baseMark`, saved with the copy next to `basePlay`),
 * and compared with the same serialization later. Equal: the copy holds no
 * play of its own beyond its base, so replacing it with the server's newer
 * copy loses nothing (store/sync.js holdsUnsyncedPlay).
 *
 * What counts is what the server's rule counts
 * (breakside_server/storage/game_conflict.py _play_items): each point's start,
 * each event, each point's result, in order. Fields that move on their own
 * (the point clock) are left out, so a clock running on this phone is not
 * play it has recorded.
 *
 * Never compared between devices or with the server: only with itself.
 */

/** cyrb53: a 53-bit string hash. Not cryptographic; nothing here needs one. */
function hash53(text) {
    let h1 = 0xdeadbeef;
    let h2 = 0x41c6ce57;
    for (let i = 0; i < text.length; i++) {
        const ch = text.charCodeAt(i);
        h1 = Math.imul(h1 ^ ch, 2654435761);
        h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(16);
}

/**
 * @param {Array} points - a game's points in serialized form
 *     (store/storage.js serializeGame(...).points, or a queued sync's)
 * @returns {string} equal for equal play; the count leads so two marks read
 *     apart at a glance in a log
 */
export function playMark(points) {
    const items = [];
    (Array.isArray(points) ? points : []).forEach((point, i) => {
        if (!point || typeof point !== 'object') return;
        items.push(['start', i, point.startTimestamp ?? null]);
        for (const possession of Array.isArray(point.possessions) ? point.possessions : []) {
            const events = possession && Array.isArray(possession.events) ? possession.events : [];
            for (const event of events) items.push(['event', i, event]);
        }
        if (point.winner) items.push(['result', i, point.winner, point.endTimestamp ?? null]);
    });
    return `${items.length}.${hash53(JSON.stringify(items))}`;
}
