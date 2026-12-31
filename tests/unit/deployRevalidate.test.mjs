/*
 * Which files a deploy sends with "Cache-Control: no-cache"
 * (scripts/deploy-revalidate.txt; ARCHITECTURE.md § CI/CD, "Browser caching").
 *
 * A browser told nothing keeps a file by its own rule of thumb, so after a
 * deploy it can show an old page, or a new page with an old script. Where
 * the app's service worker is in control it fetches past that cache; the
 * header is for a browser without one. Pages, scripts and stylesheets are
 * what must fit together, so the list is held to this: every one of them
 * that a deploy publishes is sent with the header, with whatever else a
 * page loads from this site, and nothing else is but security.txt, which
 * says until when it holds (securityTxt.test.mjs).
 *
 * The filter rule is the AWS CLI's, written out below: the filters are read
 * in order, the last one that matches decides, and * also matches "/". The
 * deploys use each line of a list as it is written, so the lists are read
 * the same way here, and a line the deploys would misread fails a test.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { dirname, join, posix } from 'node:path';
import { fileURLToPath } from 'node:url';
import { pageCode } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, ...path.split('/')), 'utf8');

const LIST = 'scripts/deploy-revalidate.txt';
const EXCLUDE_LIST = 'scripts/deploy-excludes.txt';
/** A list's patterns as the deploys read them: each line whole, but for empty lines and lines that begin with #. */
const patternsOf = path => read(path).split('\n').filter(line => line !== '' && !line.startsWith('#'));
const REVALIDATE = patternsOf(LIST);
const EXCLUDES = patternsOf(EXCLUDE_LIST);

/** An AWS CLI pattern as a RegExp: * is any run of characters, "/" included, and ? is any one. */
const asRegExp = glob => new RegExp(`^${glob.replace(/[.+^$(){}|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.')}$`);
const matches = (patterns, path) => patterns.some(pattern => asRegExp(pattern).test(path));

/** Whether the sync of a deploy publishes `path` (a path from the top of the site). */
const published = path => !matches(EXCLUDES, path);

/**
 * Whether the second upload of a deploy sends `path`: everything out, the
 * listed files back in, then the shared exclude list.
 */
function sent(path) {
    const filters = [
        ['exclude', '*'],
        ...REVALIDATE.map(pattern => ['include', pattern]),
        ...EXCLUDES.map(pattern => ['exclude', pattern]),
    ];
    let verdict = true; // a file that no filter matches is sent
    for (const [kind, pattern] of filters) {
        if (asRegExp(pattern).test(path)) verdict = kind === 'include';
    }
    return verdict;
}

/** Every file a deploy publishes, as paths from the top of the site. */
function publishedFiles(dir = '') {
    const found = [];
    for (const entry of readdirSync(join(repoRoot, ...dir.split('/').filter(Boolean)), { withFileTypes: true })) {
        const path = dir ? `${dir}/${entry.name}` : entry.name;
        if (entry.isDirectory()) {
            // A folder the exclude list drops whole is not walked.
            if (published(`${path}/a-file`)) found.push(...publishedFiles(path));
        } else if (entry.isFile() && published(path)) {
            found.push(path);
        }
    }
    return found;
}

const FILES = publishedFiles();
const PAGES = FILES.filter(path => path.endsWith('.html')).sort();

/** The scripts and stylesheets of this site that a page loads, as paths from the top of the site. */
function loadedFiles(page) {
    const found = [];
    for (const [, tag] of pageCode(read(page)).matchAll(/<((?:script|link)\b[^>]*)>/gi)) {
        const isScript = /^script/i.test(tag);
        if (!isScript && !/\brel\s*=\s*["']?[^"'>]*\bstylesheet\b/i.test(tag)) continue;
        const address = (tag.match(isScript ? /(?:^|\s)src\s*=\s*["']([^"']+)["']/i : /(?:^|\s)href\s*=\s*["']([^"']+)["']/i) || [])[1];
        if (!address || /^([a-z][a-z0-9+.-]*:|\/\/)/i.test(address)) continue; // inline, or another site's
        const path = address.split(/[?#]/)[0];
        found.push(path.startsWith('/') ? path.slice(1) : posix.join(posix.dirname(page), path));
    }
    return found;
}

test('both lists are written as the deploys read them', () => {
    assert.ok(REVALIDATE.length > 0, `${LIST} holds no pattern`);
    assert.ok(EXCLUDES.length > 10, 'the exclude list was not read');
    for (const path of [LIST, EXCLUDE_LIST]) {
        const text = read(path);
        // The deploys read a list line by line and use each line whole: a
        // last line with no line break after it is dropped, and a blank or a
        // carriage return at the end of a pattern makes it match nothing (in
        // the exclude list, the file it names would then be published).
        assert.ok(text.endsWith('\n'), `${path} must end with a line break`);
        assert.ok(!text.includes('\r'), `${path} holds a carriage return`);
        for (const line of text.split('\n')) {
            assert.equal(line, line.trim(), `${path}: blanks around ${JSON.stringify(line)}`);
        }
    }
    // A [set] would mean something to the AWS CLI that asRegExp() above does not give it.
    for (const pattern of [...REVALIDATE, ...EXCLUDES]) {
        assert.ok(!/[[\]]/.test(pattern), `${pattern}: a [set] is not understood by this test`);
    }
});

test('every page, script and stylesheet a deploy publishes is sent with the header', () => {
    // The walk did find the site.
    for (const path of ['index.html', 'privacy.html', 'landing/index.html', 'main.js', 'boot.js', 'landing/landing.js',
        'vendor/supabase-js.min.js', 'store/models.js', 'landing/landing.css', 'docs.css']) {
        assert.ok(FILES.includes(path), `${path} was not found among the published files`);
    }
    const kinds = FILES.filter(path => /\.(html|js|css)$/.test(path));
    assert.ok(kinds.length > 150, `only ${kinds.length} pages, scripts and stylesheets were found`);
    for (const path of kinds) assert.ok(sent(path), `${path} is published without the header`);
    // And one that does not exist yet, wherever it is put.
    for (const path of ['a-page.html', 'help/index.html', 'a/b/c/module.js', 'css/deeper/a.css']) {
        assert.ok(sent(path), `${path} would be published without the header`);
    }
});

test('whatever a page loads from this site is sent with the header too', () => {
    let count = 0;
    for (const page of PAGES) {
        for (const file of loadedFiles(page)) {
            count += 1;
            assert.ok(existsSync(join(repoRoot, ...file.split('/'))), `${page} loads ${file}, which does not exist`);
            // A page that loaded a script under some other kind of name would
            // be asked about while that script is not.
            assert.ok(sent(file), `${page} loads ${file}, which no line of ${LIST} covers`);
        }
    }
    // The reader of the pages does find what they load.
    assert.ok(count >= 40, `only ${count} scripts and stylesheets were found in the pages`);
    assert.ok(loadedFiles('index.html').includes('main.js'));
    assert.ok(loadedFiles('landing/index.html').includes('landing/landing.js'));
    assert.ok(loadedFiles('landing/join.html').includes('vendor/supabase-js.min.js'));
    assert.ok(loadedFiles('privacy.html').includes('docs.css'));
});

test('nothing else is sent: not what a deploy does not publish, and not pictures, fonts or video', () => {
    for (const path of [
        'tests/playwright-report/index.html', 'tests/node_modules/a-package/index.html',
        'tests/unit/a.test.js', 'node_modules/a-package/docs.html', 'node_modules/a-package/index.js',
        'scripts/a-page.html', 'scripts/cloudfront-csp-function.js', 'breakside_server/a-page.html',
        '.worktrees/a-branch/index.html', '.worktrees/a-branch/landing/landing.js',
        '.claude/worktrees/a-branch/landing/landing.css', '.git/a-page.html',
        'README.md',
    ]) {
        assert.ok(!published(path), `${path} would be published`);
        assert.ok(!sent(path), `${path} would be sent`);
    }
    // These two are uploaded by themselves, with a stronger header.
    for (const path of ['service-worker.js', 'version.json']) assert.ok(!sent(path), `${path} would be sent`);
    // Everything published that is not a page, a script or a stylesheet, but
    // for the one text file the list names.
    const others = FILES.filter(path => !/\.(html|js|css)$/.test(path) && path !== '.well-known/security.txt');
    assert.ok(others.some(path => path.endsWith('.png')) && others.some(path => path.endsWith('.woff2')),
        'the pictures and fonts were not found');
    for (const path of others) assert.ok(!sent(path), `${path} would be sent`);
});

test('under the service worker the header costs nothing: it fetches past the browser\'s cache whatever the header says', () => {
    const worker = read('service-worker.js');
    assert.match(worker, /fetch\(reloadRequest\(e\.request\)\)/);
    assert.match(worker, /function reloadRequest\(request\)\s*\{\s*try\s*\{\s*return new Request\(request, \{ cache: 'reload' \}\);/);
});

test('both deploys send the list the same way, after the sync and before the invalidation', () => {
    for (const path of ['scripts/deploy-staging.sh', '.github/workflows/main.yml']) {
        const text = read(path);
        const at = pattern => text.search(pattern);
        const readsTheList = at(/^\s*done < \S*scripts\/deploy-revalidate\.txt"?$/m);
        const sync = at(/^\s*aws s3 sync /m);
        // The second upload goes from the same place to the same place as the sync.
        const [, from, to] = text.match(/^\s*aws s3 sync (\S+) (\S+) "\$\{EXCLUDES\[@\]\}" --delete$/m) || [];
        assert.ok(from && to, `${path}: the sync is not in the agreed form`);
        const lines = [
            `aws s3 cp ${from} ${to} --recursive \\`,
            '--exclude "*" "${REVALIDATE[@]}" "${EXCLUDES[@]}" \\',
            '--cache-control "no-cache" \\',
            '|| echo ',
        ];
        const second = text.split('\n').findIndex((line, i, all) => lines.every((want, n) => {
            const have = (all[i + n] || '').trim();
            return n === lines.length - 1 ? have.startsWith(want) : have === want;
        }));
        const secondAt = second === -1 ? -1 : text.split('\n').slice(0, second).join('\n').length;
        const invalidation = at(/^\s*aws cloudfront create-invalidation/m);
        assert.ok(readsTheList > 0, `${path} does not read ${LIST}`);
        assert.ok(secondAt > 0, `${path} does not send the listed files with the header, or not in the agreed form`);
        // Both lists are looked for before anything is uploaded: a loop that
        // cannot open its file reads nothing and the shell goes on, so a
        // missing list is asked about by name and stops the deploy before it
        // starts. There must be no sync without the exclude list.
        const looksForBoth = at(/^\s*for list in deploy-excludes\.txt deploy-revalidate\.txt; do\n\s*\[\[ -f "\S*scripts\/\$list" \]\] \|\| \{ echo [^\n]*; exit 1; \}\n\s*done$/m);
        assert.ok(looksForBoth > 0, `${path} does not stop when one of the two lists is missing`);
        assert.ok(looksForBoth < at(/^\s*EXCLUDES=\(\)$/m) && looksForBoth < sync, `${path} looks for the lists too late`);
        assert.ok(readsTheList < sync, `${path} reads the list after the sync`);
        // The sync replaces a file together with its headers, so it comes first.
        assert.ok(sync < secondAt && secondAt < invalidation, `${path}: the order is sync, the listed files, the invalidation`);
        // A failure to set the header must not fail a deploy whose files are
        // up already: the stamped version file and the invalidation follow.
        assert.equal((text.match(/--cache-control "no-cache" \\\n\s*\|\| echo /g) || []).length, 1, path);
    }
});
