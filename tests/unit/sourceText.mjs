/*
 * Reading a script's, a stylesheet's or a page's source in a test, without
 * its comments.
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
 * one, which is not: such a scan asks for a whole statement on a line of
 * its own, and reads the lines statementLines() gives (below).
 *
 * It would leave code out in three shapes, none of which a served script
 * has, the vendored libraries included, and ./sourceText.test.mjs fails if
 * one gets any of them:
 *   - a line of a template or a string that runs over several lines, where
 *     that line itself begins with // or with slash-star: it is emptied,
 *     or loses its front up to the star-slash;
 *   - a block comment that opens after code and runs past the end of its
 *     line: its later lines are read as code, and where one of them begins
 *     with // or with slash-star, whatever follows the comment's end is
 *     lost with it;
 *   - a line end other than a line feed (a carriage return on its own,
 *     U+2028, U+2029), which ends a // comment for the engine and not for
 *     this reader.
 *
 * A CLOSER READING OF A SCRIPT: readScript(), statementLines()
 *
 * readScript() goes a character at a time and follows quoted strings,
 * templates with their ${ } parts, both kinds of comment, and a pattern
 * between slashes. It says, for each line, whether the line begins inside
 * a template or a string, and which lines begin inside a block comment that
 * opened after code. It is what ./sourceText.test.mjs holds the reader
 * above against, and what statementLines() uses: the lines of
 * scriptLines(), with every line that begins inside a template or a string
 * emptied as well. A scan for something that must be there (a call that has
 * to be made, a registration) reads those, so that neither a comment nor a
 * line of a template that reads like the statement stands in for it.
 *
 * It is not a parser either. Whether a slash divides or opens a pattern
 * depends on what stands before it, and readScript() goes by this: a
 * pattern after an operator, an opening bracket, a word such as return,
 * the closing bracket of an if, while, for or with, and the closing brace
 * of a block; a division after anything else, a name, a number, any other
 * closing bracket, ++ and --, and the closing brace of what was opened
 * where a value stands. A brace opened after a colon is taken for a value,
 * which a block after "case x:" or a label is not; a pattern that begins
 * the statement after such a block would be read as two divisions.
 *
 * STYLESHEETS: stylesheetLines(), stylesheetCode()
 *
 * A stylesheet has one kind of comment, slash-star to star-slash, and a
 * line that begins with // is not one: the browser reads on from there. So
 * a stylesheet is not read with the script reader. This one goes a
 * character at a time, follows quoted strings, an unquoted url() and a
 * backslash (which takes the next character with it, so that an escaped
 * slash opens nothing), and takes out every comment wherever it stands;
 * line numbers are kept.
 *
 * PAGES: pageCode()
 *
 * A page's comments are taken out as a browser takes them: from <!-- to
 * -->, or to --!>, or to the end of the page where neither comes; and
 * <!--> and <!---> are whole comments with nothing in them, which open
 * nothing. Inside a script, a style, a textarea or a title element nothing
 * is a comment, and the text is kept as it stands. Line numbers are kept.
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

/** Marks kept in place of a closing bracket or brace that a statement may follow. */
const HEAD_CLOSED = '\u0001';      // the closing bracket of if (...), while (...), for (...), with (...)
const BLOCK_CLOSED = '\u0002';     // the closing brace of a block

/** What a slash opens a pattern after (./sourceText.mjs's header says the rule). */
const PATTERN_FOLLOWS = /(?:^|[(,=:[!&|?{;+\-*%<>~^\u0001\u0002]|(?<![.\w$])(?:return|typeof|case|in|of|delete|void|throw|new|else|do|instanceof|yield|await))$/;
/** Where a brace opens a value and not a block. */
const VALUE_FOLLOWS = /(?:[(,:[!&|?+\-*%<~^]|(?<![=])[=>]|(?<![.\w$])(?:return|typeof|case|in|of|delete|void|throw|new|yield|await))$/;
const STATEMENT_HEAD = /(?<![.\w$])(?:if|while|with|for(?:\s+await)?)$/;

/**
 * A script read a character at a time. Gives, for each line, whether it
 * begins inside a template or a string (`inText`), and the numbers of the
 * lines that begin inside a block comment which opened after code on its
 * own line (`pastCode`).
 */
export function readScript(text) {
    const source = String(text);
    const inText = [];
    const pastCode = [];
    const templates = [];      // for each template being read, the braces that were open around it
    const heads = [];          // for each bracket open: whether it is the head of if, while, for or with
    let braces = [];           // for each brace open: whether it opened a value
    let tail = '';             // the code read last: comments left out, a string or pattern as its last mark
    let state = 'code', quote = '';
    let codeOnLine = false;    // something other than a comment or a space has been read on this line
    let blockAfterCode = false;
    const keep = (c) => { tail = (tail + c).slice(-24); };
    for (let i = 0, lineStart = true; i <= source.length; i++) {
        if (lineStart) {
            inText.push(state === 'template' || state === 'string');
            if (state === 'block' && blockAfterCode) pastCode.push(inText.length);
            codeOnLine = false;
            lineStart = false;
        }
        if (i === source.length) break;
        const c = source[i], d = source[i + 1];
        if (c === '\n') lineStart = true;
        if (state === 'line') { if (c === '\n') state = 'code'; continue; }
        if (state === 'block') { if (c === '*' && d === '/') { state = 'code'; i++; } continue; }
        if (state === 'code' && c === '/' && d === '*') { state = 'block'; blockAfterCode = codeOnLine; keep(' '); i++; continue; }
        if (state === 'code' && c === '/' && d === '/') { state = 'line'; keep(' '); i++; continue; }
        if (!/\s/.test(c)) codeOnLine = true;
        if (state === 'string') {
            if (c === '\\') { i++; if (d === '\n') lineStart = true; continue; }
            if (c === quote || c === '\n') { state = 'code'; keep(quote); }
            continue;
        }
        if (state === 'pattern') {
            if (c === '\\') { i++; continue; }
            if (c === '[') { while (i < source.length && source[i] !== ']' && source[i] !== '\n') { if (source[i] === '\\') i++; i++; } continue; }
            if (c === '/' || c === '\n') { state = 'code'; keep('/'); }
            continue;
        }
        if (state === 'template') {
            if (c === '\\') { i++; if (d === '\n') lineStart = true; continue; }
            if (c === '`') { state = 'code'; keep('`'); continue; }
            if (c === '$' && d === '{') { templates.push(braces); braces = []; state = 'code'; keep('{'); i++; }
            continue;
        }
        if (/\s/.test(c)) { if (!tail.endsWith(' ')) keep(' '); continue; }
        const before = tail.trimEnd();
        if (c === '"' || c === "'") { state = 'string'; quote = c; continue; }
        if (c === '`') { state = 'template'; continue; }
        if (c === '(') { heads.push(STATEMENT_HEAD.test(before)); keep(c); continue; }
        if (c === ')') { keep(heads.pop() ? HEAD_CLOSED : c); continue; }
        if (c === '{') { braces.push(VALUE_FOLLOWS.test(before)); keep(c); continue; }
        if (c === '}') {
            if (braces.length === 0 && templates.length) { braces = templates.pop(); state = 'template'; continue; }
            keep(braces.pop() ? c : BLOCK_CLOSED);
            continue;
        }
        if (c === '/' && !/(?:\+\+|--)$/.test(before) && PATTERN_FOLLOWS.test(before)) { state = 'pattern'; continue; }
        keep(c);
    }
    return { inText, pastCode };
}

/**
 * The lines of a script that can hold a statement: its comment lines
 * emptied, and every line that begins inside a template or a string.
 */
export function statementLines(text) {
    const { inText } = readScript(text);
    return scriptLines(text).map((line, i) => (inText[i] ? '' : line));
}

/** url( and what is not a quote after it, however much space lies between. */
const UNQUOTED_ADDRESS = /url\(\s*[^'"\s)]/iy;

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
        if (c === '\\') {
            // An escape takes the next character with it: \/* opens nothing.
            out += source.slice(i, i + 2);
            i += 2;
            continue;
        }
        if ((c === 'u' || c === 'U') && !/[\w-]/.test(source[i - 1] || '')) {
            UNQUOTED_ADDRESS.lastIndex = i;
            if (UNQUOTED_ADDRESS.test(source)) {
                // An unquoted address: nothing inside it opens a comment.
                const end = source.indexOf(')', i);
                const stop = end === -1 ? source.length : end + 1;
                out += source.slice(i, stop);
                i = stop;
                continue;
            }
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

/** An element whose text is not markup, whole; or a comment. */
const RAW_TEXT_OR_COMMENT = /(<(script|style|textarea|title)\b[^>]*>[\s\S]*?<\/\2\s*>)|<!--(?:-?>|[\s\S]*?(?:--!?>|$))/gi;

/** A page's source with its comments taken out, as one text. */
export function pageCode(text) {
    return String(text).replace(RAW_TEXT_OR_COMMENT, (found, rawText) => (rawText ? found : found.replace(/[^\n]/g, '')));
}
