/*
 * Reading a script's or a stylesheet's source in a test, without its
 * comments.
 *
 * Several tests scan the files the site serves for something that must not
 * be there (a handler written into markup, a hop made without its helper),
 * or for something that must be (a control's registration). An example in a
 * comment is not the code doing it, so comments are left out first.
 *
 * SCRIPTS: scriptLines(), scriptCode()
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
 * Everything else is kept whole: a comment at the end of a line of code,
 * and a block comment that opens after code. Line numbers are kept: a line
 * left out is an empty line.
 *
 * The reader does not follow strings, and it looks only at how a line
 * begins. So it is wrong in both directions, and each way matters to a
 * different kind of scan.
 *
 * It keeps text that is comment: a comment after code on a line. A scan for
 * something that must not be there may then fail on a comment, which is the
 * safe side. A scan for something that must be there may be satisfied by
 * one, which is not: such a scan should ask for more than a word a comment
 * could hold.
 *
 * It would leave code out in three shapes, none of which a served script
 * has, and ./sourceText.test.mjs fails if one gets any of them:
 *   - a line of a template or a string that runs over several lines, where
 *     that line itself begins with // or with slash-star;
 *   - a block comment that opens after code and runs past the end of its
 *     line: its later lines are read as code, and where one of them begins
 *     with // or with slash-star, whatever follows the comment's end is
 *     lost with it;
 *   - a line end other than a line feed (a carriage return on its own,
 *     U+2028, U+2029), which ends a // comment for the engine and not for
 *     this reader.
 *
 * STYLESHEETS: stylesheetLines(), stylesheetCode()
 *
 * A stylesheet has one kind of comment, slash-star to star-slash, and a
 * line that begins with // is not one: the browser reads on from there. So
 * a stylesheet is not read with the script reader. This one goes a
 * character at a time, follows quoted strings and an unquoted url(), and
 * takes out every comment wherever it stands; line numbers are kept.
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

/** A stylesheet's source with its comments taken out, as one text. */
export function stylesheetCode(text) {
    const source = String(text);
    let out = '';
    let i = 0;
    while (i < source.length) {
        const c = source[i];
        if (c === '/' && source[i + 1] === '*') {
            const end = source.indexOf('*/', i + 2);
            const comment = source.slice(i, end === -1 ? source.length : end + 2);
            out += comment.replace(/[^\n]/g, '');       // the line ends stay
            i += comment.length;
            continue;
        }
        if (c === '"' || c === "'") {
            // A string runs to its quote; a line end closes one left open.
            let j = i + 1;
            while (j < source.length && source[j] !== c && source[j] !== '\n') j += source[j] === '\\' ? 2 : 1;
            out += source.slice(i, Math.min(j + 1, source.length));
            i = j + 1;
            continue;
        }
        if (/^url\(\s*[^'"\s)]/i.test(source.slice(i, i + 12)) && !/[\w-]/.test(source[i - 1] || '')) {
            // An unquoted address: nothing inside it opens a comment.
            const end = source.indexOf(')', i);
            const stop = end === -1 ? source.length : end + 1;
            out += source.slice(i, stop);
            i = stop;
            continue;
        }
        out += c;
        i += 1;
    }
    return out;
}

/** The lines of a stylesheet's source, comments taken out. */
export function stylesheetLines(text) {
    return stylesheetCode(text).split('\n');
}
