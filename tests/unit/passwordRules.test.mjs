/*
 * Unit tests for auth/passwordRules.js — the pure half of the change-password
 * dialog (teams/accountPassword.js): field validation, "does this account
 * even have a password", and the Supabase error → sentence mapping.
 *
 * Also holds every copy of the minimum length to the module's: the password
 * inputs in the four pages, and the constant the landing pages' classic
 * scripts use (they cannot import a module).
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import {
    MIN_PASSWORD_LENGTH,
    validatePasswordChange,
    userProviders,
    userHasPasswordIdentity,
    describeProviders,
    describePasswordError,
} from '../../auth/passwordRules.js';

// ── validatePasswordChange ──────────────────────────────────────────────

test('accepts a well-formed change', () => {
    assert.equal(validatePasswordChange({ current: 'old-one', next: 'new-one-1', confirm: 'new-one-1' }), null);
});

test('change mode needs the current password first', () => {
    assert.match(validatePasswordChange({ current: '', next: 'new-one-1', confirm: 'new-one-1' }), /current password/i);
});

test('recovery mode skips the current password', () => {
    assert.equal(validatePasswordChange({ next: 'new-one-1', confirm: 'new-one-1', requireCurrent: false }), null);
});

test('a new password needs eight characters', () => {
    assert.equal(MIN_PASSWORD_LENGTH, 8);
    assert.match(validatePasswordChange({ current: 'x', next: 'seven-7', confirm: 'seven-7' }), /at least 8 characters/);
    assert.equal(validatePasswordChange({ current: 'x', next: 'eight-88', confirm: 'eight-88' }), null);
});

test('rejects an empty or short new password', () => {
    assert.match(validatePasswordChange({ current: 'x', next: '', confirm: '' }), /enter a new password/i);
    const short = 'a'.repeat(MIN_PASSWORD_LENGTH - 1);
    assert.match(validatePasswordChange({ current: 'x', next: short, confirm: short }), /at least/);
    const exact = 'a'.repeat(MIN_PASSWORD_LENGTH);
    assert.equal(validatePasswordChange({ current: 'x', next: exact, confirm: exact }), null);
});

test('the current password has no minimum', () => {
    // An account made under an older rule keeps a shorter password until its
    // owner changes it, and has to be able to type it here.
    assert.equal(validatePasswordChange({ current: 'old-1', next: 'new-one-1', confirm: 'new-one-1' }), null);
});

test('rejects a mismatched confirmation', () => {
    assert.match(validatePasswordChange({ current: 'x', next: 'new-one-1', confirm: 'new-two-2' }), /don't match/);
});

test('rejects reusing the current password (change mode only)', () => {
    assert.match(validatePasswordChange({ current: 'same-one-1', next: 'same-one-1', confirm: 'same-one-1' }), /different/);
    // In recovery mode there is no current password to compare against.
    assert.equal(validatePasswordChange({ current: 'same-one-1', next: 'same-one-1', confirm: 'same-one-1', requireCurrent: false }), null);
});

// ── every copy of the minimum ───────────────────────────────────────────

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = (path) => readFileSync(join(repoRoot, path), 'utf8');

/** Every <input type="password"> in a page: its id, minlength and placeholder. */
function passwordInputs(path) {
    const tags = read(path).match(/<input\b[^>]*\btype="password"[^>]*>/g) || [];
    const attr = (tag, name) => (tag.match(new RegExp(`\\b${name}="([^"]*)"`)) || [])[1];
    return tags.map(tag => ({
        id: attr(tag, 'id'),
        minlength: attr(tag, 'minlength'),
        placeholder: attr(tag, 'placeholder'),
    }));
}

// The inputs that take a NEW password, page by page. Every other password
// input (sign-in, current password, the confirmation of a new one) carries
// no minimum of its own.
const NEW_PASSWORD_INPUTS = {
    'index.html': ['signupPassword'],
    'landing/index.html': ['signupPassword', 'newPassword', 'changeNewPassword'],
    'landing/join.html': ['signupPassword'],
    'landing/confirm.html': ['newPassword'],
};

test('the password inputs in the pages carry the same minimum', () => {
    for (const [path, ids] of Object.entries(NEW_PASSWORD_INPUTS)) {
        const inputs = passwordInputs(path);
        assert.ok(inputs.length >= ids.length, `${path}: found only ${inputs.length} password inputs`);
        for (const id of ids) {
            const input = inputs.find(i => i.id === id);
            assert.ok(input, `${path}: no password input #${id}`);
            assert.equal(input.minlength, String(MIN_PASSWORD_LENGTH), `${path} #${id} minlength`);
            assert.equal(input.placeholder, `At least ${MIN_PASSWORD_LENGTH} characters`, `${path} #${id} placeholder`);
        }
        const others = inputs.filter(i => !ids.includes(i.id));
        for (const input of others) {
            assert.equal(input.minlength, undefined,
                `${path} #${input.id} asks for an existing password or a confirmation and must not set a minimum`);
        }
    }
});

test('the landing pages\' copy of the minimum is the same number', () => {
    const declared = read('landing/supabaseInit.js').match(/^const MIN_PASSWORD_LENGTH = (\d+);$/m);
    assert.ok(declared, 'landing/supabaseInit.js no longer declares MIN_PASSWORD_LENGTH');
    assert.equal(Number(declared[1]), MIN_PASSWORD_LENGTH);
});

test('no form script compares a password length with a number of its own', () => {
    // Every check goes through the constant, so a change of the minimum is
    // one edit per copy and this file notices a copy that was missed.
    for (const path of ['auth/loginScreen.js', 'landing/landing.js', 'landing/join.js', 'landing/confirm.js', 'teams/accountPassword.js']) {
        const literal = read(path).match(/\b(?:\w*password\w*|next)\.length\s*<\s*\d+/gi) || [];
        assert.deepEqual(literal, [], `${path} compares a password's length with a literal: ${literal.join(', ')}`);
        if (path !== 'teams/accountPassword.js') {
            assert.match(read(path), /\.length < MIN_PASSWORD_LENGTH/, `${path} no longer checks the minimum`);
        }
    }
});

// ── providers / identity ────────────────────────────────────────────────

const emailUser = { identities: [{ provider: 'email' }] };
const googleUser = { identities: [{ provider: 'google' }], app_metadata: { providers: ['google'] } };
const linkedUser = { identities: [{ provider: 'email' }, { provider: 'google' }] };

test('reads providers from identities, then app_metadata', () => {
    assert.deepEqual(userProviders(emailUser), ['email']);
    assert.deepEqual(userProviders(googleUser), ['google']);
    assert.deepEqual(userProviders({ app_metadata: { providers: ['google'] } }), ['google']);
    assert.deepEqual(userProviders({ identities: [], app_metadata: { providers: ['email'] } }), ['email']);
    assert.deepEqual(userProviders(null), []);
});

test('a password identity is required for the change-password link', () => {
    assert.equal(userHasPasswordIdentity(emailUser), true);
    assert.equal(userHasPasswordIdentity(linkedUser), true);
    assert.equal(userHasPasswordIdentity(googleUser), false);
    assert.equal(userHasPasswordIdentity(null), false);
});

test('an unknown user shape counts as a password account', () => {
    // The test-mode fake user (auth/auth.js enableTestMode) has neither
    // identities nor app_metadata; hiding the link there would just hide it
    // from every local preview.
    assert.equal(userHasPasswordIdentity({ id: 'test-user', email: 'test-user@breakside.test' }), true);
});

test('describes the non-password providers', () => {
    assert.equal(describeProviders(googleUser), 'Google');
    assert.equal(describeProviders(emailUser), '');
    assert.equal(describeProviders({ identities: [{ provider: 'zzz' }] }), 'Zzz');
});

// ── describePasswordError ───────────────────────────────────────────────

test('maps the GoTrue codes the dialog can trigger', () => {
    assert.match(describePasswordError({ code: 'invalid_credentials', message: 'Invalid login credentials' }), /incorrect/);
    assert.match(describePasswordError({ code: 'same_password', message: 'x' }), /different/);
    assert.match(describePasswordError({ code: 'reauthentication_needed', message: 'x' }), /reset link/);
    assert.match(describePasswordError({ code: 'over_request_rate_limit', message: 'x' }), /Too many/);
    assert.match(describePasswordError({ code: 'session_expired', message: 'x' }), /expired/);
});

test('weak_password shows the server reason verbatim', () => {
    const msg = 'Password should be at least 8 characters.';
    assert.equal(describePasswordError({ code: 'weak_password', message: msg }), msg);
});

test('falls back on status and name when there is no code', () => {
    assert.match(describePasswordError({ status: 429, message: 'x' }), /Too many/);
    assert.match(describePasswordError({ name: 'AuthRetryableFetchError', status: 0, message: 'Failed to fetch' }), /connection/);
    assert.equal(describePasswordError({ message: 'Server said no' }), 'Server said no');
    assert.equal(describePasswordError({}), 'Something went wrong. Please try again.');
    assert.equal(describePasswordError(null, 'nope'), 'nope');
});

test('ignores a numeric code (GoTrue puts the HTTP status there)', () => {
    assert.equal(describePasswordError({ code: 400, message: 'Bad request' }), 'Bad request');
});
