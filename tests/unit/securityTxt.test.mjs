/*
 * /.well-known/security.txt (RFC 9116): where to report a security problem,
 * and until when that answer holds.
 *
 * The file carries a date after which nobody should go by it, so it has to be
 * renewed about once a year. This test is the reminder: it starts to fail 30
 * days before that date. To renew, set Expires to a date less than a year
 * ahead, check that the Contact lines and SECURITY.md are still right, and
 * push to main, which deploys the file.
 *
 * The file reaches the site only if both deploys publish it, with a header
 * that makes a browser ask before it uses an old copy, and if nothing at the
 * edge answers in its place. That is held here too.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, ...path.split('/')), 'utf8');

const FILE = '.well-known/security.txt';
const TEXT = read(FILE);
const DAY = 24 * 60 * 60 * 1000;
const RENEW_DAYS_AHEAD = 30;

/** The fields of a security.txt, in order, as [name in lower case, value]. */
const fieldsOf = text => text.split('\n')
    .filter(line => line.trim() !== '' && !line.startsWith('#'))
    .map(line => {
        const colon = line.indexOf(':');
        return colon === -1 ? [line, ''] : [line.slice(0, colon).toLowerCase(), line.slice(colon + 1).trim()];
    });

/** The values of one field, in order. */
const valuesOf = (text, name) => fieldsOf(text).filter(([field]) => field === name).map(([, value]) => value);

/** What is wrong with a security.txt read at `now` (a Date); empty when nothing is. */
function problems(text, now) {
    const found = [];
    for (const name of ['contact', 'expires', 'preferred-languages', 'canonical', 'policy']) {
        const values = valuesOf(text, name);
        if (values.length === 0 || values.includes('')) found.push(`${name}: missing`);
        if (values.length > 1 && (name === 'expires' || name === 'preferred-languages')) found.push(`${name}: more than once`);
    }
    for (const contact of valuesOf(text, 'contact')) {
        if (!/^(https:\/\/[^\s/]+\.[^\s/]+(\/\S*)?|mailto:[^\s@]+@[^\s@]+\.[^\s@]+)$/.test(contact)) {
            found.push(`contact: neither an https: nor a mailto: address: ${contact}`);
        }
    }
    for (const name of ['canonical', 'policy']) {
        for (const value of valuesOf(text, name)) {
            if (!/^https:\/\/\S+$/.test(value)) found.push(`${name}: not an https: address: ${value}`);
        }
    }
    const [expires] = valuesOf(text, 'expires');
    if (expires) {
        // An RFC 3339 date and time. Date.parse() alone would take much more,
        // and would turn 31 February into a day in March.
        const parts = expires.match(/^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/i);
        const at = parts ? Date.parse(expires) : NaN;
        const day = parts ? new Date(`${parts[1]}T00:00:00Z`) : null;
        const aYearAhead = new Date(now);
        aYearAhead.setUTCFullYear(aYearAhead.getUTCFullYear() + 1);
        if (Number.isNaN(at) || Number.isNaN(day.getTime()) || day.toISOString().slice(0, 10) !== parts[1]) {
            found.push(`expires: not a date and time: ${expires}`);
        } else if (at <= now.getTime()) {
            found.push(`expires: in the past: ${expires}`);
        } else if (at < now.getTime() + RENEW_DAYS_AHEAD * DAY) {
            found.push(`expires: less than ${RENEW_DAYS_AHEAD} days away, renew it: ${expires}`);
        } else if (at > aYearAhead.getTime()) {
            found.push(`expires: more than a year ahead: ${expires}`);
        }
    }
    return found;
}

test('security.txt has every field, and its date is neither past, nor near, nor too far off', () => {
    assert.deepEqual(problems(TEXT, new Date()), [],
        `${FILE} needs a change (how to renew it is at the top of this test)`);
});

test('security.txt names the private report on GitHub first, and an address the site publishes', () => {
    const [first, ...others] = valuesOf(TEXT, 'contact');
    assert.equal(first, 'https://github.com/davedotluebke/breakside/security/advisories/new');
    assert.ok(others.length > 0, 'no second way to report');
    const policy = read('SECURITY.md');
    assert.ok(policy.includes(first), 'SECURITY.md does not name the first contact');
    for (const contact of others) {
        const address = contact.replace(/^mailto:/, '');
        for (const page of ['SECURITY.md', 'privacy.html']) {
            assert.ok(read(page).includes(address), `${page} does not name ${address}`);
        }
    }
});

test('security.txt names its own address, and a policy that is in this repository', () => {
    assert.deepEqual(valuesOf(TEXT, 'canonical'), [`https://www.breakside.pro/${FILE}`]);
    const [policy] = valuesOf(TEXT, 'policy');
    const [, path] = policy.match(/^https:\/\/github\.com\/davedotluebke\/breakside\/blob\/main\/(.+)$/) || [];
    assert.ok(path && existsSync(join(repoRoot, path)), `no such file in this repository: ${policy}`);
});

test('security.txt is plain ASCII, and every line ends with a line break', () => {
    // The deploys send it as text/plain without a charset, so it holds
    // nothing that could be read in two ways.
    assert.match(TEXT, /^[\x20-\x7e\n]+$/);
    assert.ok(TEXT.endsWith('\n'));
    for (const [name, value] of fieldsOf(TEXT)) assert.ok(value, `not a field: ${name}`);
});

test('the check sees each thing that can be wrong', () => {
    const now = new Date('2027-01-15T12:00:00Z');
    const good = [
        'Contact: https://example.com/report',
        'Contact: mailto:help@example.com',
        'Expires: 2027-12-01T00:00:00Z',
        'Preferred-Languages: en',
        'Canonical: https://example.com/.well-known/security.txt',
        'Policy: https://example.com/policy',
    ];
    const check = lines => problems(`# a comment\n${lines.join('\n')}\n`, now);
    /** `good` with the lines of one field replaced by `lines`. */
    const having = (name, ...lines) => [...good.filter(line => !line.startsWith(`${name}:`)), ...lines];
    assert.deepEqual(check(good), []);

    for (const name of ['Contact', 'Expires', 'Preferred-Languages', 'Canonical', 'Policy']) {
        assert.deepEqual(check(having(name)), [`${name.toLowerCase()}: missing`]);
        assert.deepEqual(check(having(name, `# ${good.find(line => line.startsWith(name))}`)), [`${name.toLowerCase()}: missing`]);
        assert.match(check(having(name, `${name}:`))[0], /missing/);
    }
    for (const contact of ['help@example.com', 'http://example.com/report', 'mailto:help', 'https://', 'tel:+1-201-555-0123']) {
        assert.match(check(having('Contact', good[0], `Contact: ${contact}`)).join(), /^contact: neither/, contact);
    }
    assert.match(check(having('Policy', 'Policy: http://example.com/policy')).join(), /^policy: not an https/);
    assert.deepEqual(check([...good, good[2]]), ['expires: more than once']);

    for (const [value, says] of [
        ['next year', /not a date/],
        ['2027-12-01', /not a date/],
        ['2027-12-01T00:00:00', /not a date/],
        ['2027-13-01T00:00:00Z', /not a date/],
        ['2027-02-31T00:00:00Z', /not a date/],
        ['2027-01-15T11:59:59Z', /in the past/],
        ['2026-12-01T00:00:00Z', /in the past/],
        ['2027-02-14T11:59:59Z', /less than 30 days away/],
        ['2028-01-15T12:00:01Z', /more than a year ahead/],
    ]) {
        const said = check(having('Expires', `Expires: ${value}`));
        assert.equal(said.length, 1, value);
        assert.match(said[0], says, value);
    }
    for (const value of ['2027-02-14T12:00:00Z', '2028-01-15T12:00:00Z', '2027-12-01T00:00:00+02:00']) {
        assert.deepEqual(check(having('Expires', `Expires: ${value}`)), [], value);
    }
});

test('both deploys publish it, and with the header that makes a browser ask first', () => {
    // The filter rule of the AWS CLI (deployRevalidate.test.mjs has it whole):
    // * is any run of characters, "/" included, and ? is any one.
    const patternsOf = path => read(path).split('\n').filter(line => line !== '' && !line.startsWith('#'));
    const matching = path => patternsOf(path).filter(glob => new RegExp(
        `^${glob.replace(/[.+^$(){}|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.')}$`).test(FILE));
    assert.deepEqual(matching('scripts/deploy-excludes.txt'), [], 'the deploys would leave it out');
    assert.notDeepEqual(matching('scripts/deploy-revalidate.txt'), [], 'a browser would keep an old copy');
});

test('the edge function for short links lets it through untouched', () => {
    const context = vm.createContext({});
    vm.runInContext(read('scripts/cloudfront-short-links-function.js'), context);
    // The function does answer what it is for.
    assert.equal(context.handler({ request: { uri: '/view/a8f3e2b1c9d4', querystring: {} } }).statusCode, 302);
    const request = { uri: `/${FILE}`, querystring: {}, headers: {} };
    assert.equal(context.handler({ request }), request);
    assert.deepEqual(request, { uri: `/${FILE}`, querystring: {}, headers: {} });
});
