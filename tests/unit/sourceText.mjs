/*
 * Reading a script's source in a test, without its comments.
 *
 * Several tests scan the scripts the site serves for something that must not
 * be there (a handler written into markup, a hop made without its helper).
 * An example in a comment is not the code doing it, so comments are left out
 * first.
 *
 * Comments are left out a line at a time and never by a pattern that runs
 * across lines. A pattern for block comments takes the slash-star in a line
 * comment such as "// same-origin /api/* and ..." for the start of one, and
 * removes everything up to the next star-slash: an earlier remover of that
 * kind hid about 250 lines of four served scripts, most of landing/join.js
 * among them, from every scan that used it.
 *
 * What is left out:
 *   - a line that begins with //
 *   - a block comment that begins at the start of a line, to its end, on
 *     whichever line that is; anything after the end on that line is kept
 *
 * Everything else is kept whole: a comment at the end of a line of code, a
 * block comment that opens after code, and whatever follows such an opening
 * on later lines. There the reader reads too much, and a scan may fail on a
 * comment. Line numbers are kept: a line left out is an empty line.
 *
 * One thing it would leave out that is not a comment: a line of a template
 * or a string that runs over several lines, where that line itself begins
 * with // or with slash-star. The reader does not follow strings, so it
 * cannot tell. ./sourceText.test.mjs follows them, and fails if a served
 * script has such a line.
 */

/** The lines of a script's source, comment lines emptied. */
export function scriptLines(text) {
    let inBlock = false;
    return String(text).split('\n').map((line) => {
        let rest = line;
        if (inBlock) {
            const end = rest.indexOf('*/');
            if (end === -1) return '';
            inBlock = false;
            rest = rest.slice(end + 2);
            if (!rest.trim()) return '';
        }
        // More than one block comment may open a line: /* a */ /* b */ code
        for (;;) {
            const trimmed = rest.trimStart();
            if (trimmed.startsWith('//')) return '';
            if (!trimmed.startsWith('/*')) return rest;
            const end = trimmed.indexOf('*/', 2);
            if (end === -1) { inBlock = true; return ''; }
            rest = trimmed.slice(end + 2);
            if (!rest.trim()) return '';
        }
    });
}

/** A script's source with its comment lines emptied, as one text. */
export function scriptCode(text) {
    return scriptLines(text).join('\n');
}
