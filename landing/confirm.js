/**
 * Breakside confirm page: where a link from a sign-in mail is finished.
 *
 * A mail that asks its reader to confirm something carries a link to this
 * site with the sign-in service's one-time token for that step in the
 * fragment (…#token_hash=<hash>&type=<kind>). Whichever page the link comes
 * back to sends it here, and /landing/mailLink.js, the first script of this
 * page, has read it and taken it off the address before this script runs.
 * docs/sign-in-mail-templates.md has the mails; ARCHITECTURE.md § Sign-in
 * mail links has the whole path.
 *
 * What this script holds to:
 *
 *   - The token is used only when the visitor presses the button, never as
 *     the page loads. Mail programs and scanners open the links of a mail
 *     before its reader does; a page that used the token on arrival would
 *     hand them the one use it has.
 *   - The token lives in this function and nowhere else: not on the address,
 *     not in storage, not in a global, not in a log. It goes to one place,
 *     the sign-in service's verify call, with its kind and nothing more.
 *   - Where the visitor goes afterwards is `next`, which mailLink.js has
 *     already cut down to one of this site's own pages.
 *
 * Afterwards the page carries on as the older kind of link did: a new
 * account is signed in and sent to the page that asked for the mail (the
 * app, or the invite it was joining); a reset gets the set-new-password
 * form, here, so that nothing between the press and the new password
 * depends on another page. A link the service refuses (used already, or run
 * out) gets a plain sentence and a form that asks for a new mail.
 *
 * A classic script like the rest of landing/, wrapped in a function so that
 * the token is not a global of the page. `supabaseClient` and
 * MIN_PASSWORD_LENGTH come from supabaseInit.js, the sign-in check from
 * captcha.js, both loaded before this script.
 */
(function (window, document) {
    'use strict';

    // =========================================================================
    // The link
    // =========================================================================

    const mailLink = window.BREAKSIDE_MAIL_LINK || {};

    // { tokenHash, type }, or null. Taken once: mailLink.js no longer has it
    // after this line, and it is dropped here as soon as it has been used.
    let link = typeof mailLink.take === 'function' ? mailLink.take() : null;

    // Where to go once the link is finished: a path on this site.
    const next = typeof mailLink.next === 'string' && mailLink.next ? mailLink.next : '/';

    // The words for each kind of link the sign-in service completes (the
    // same list as KINDS in mailLink.js).
    const KINDS = {
        signup: {
            title: 'Confirm your email address',
            lede: 'Press the button to confirm the email address of your Breakside account and sign in.',
            button: 'Confirm and sign in',
            busy: 'Confirming...',
        },
        recovery: {
            title: 'Reset your password',
            lede: 'Press the button, then choose a new password for your Breakside account.',
            button: 'Continue',
            busy: 'One moment...',
        },
        invite: {
            title: 'Accept your invitation',
            lede: 'Press the button to accept your invitation to Breakside, then choose a password.',
            button: 'Accept the invitation',
            busy: 'One moment...',
        },
        magiclink: {
            title: 'Sign in to Breakside',
            lede: 'Press the button to sign in.',
            button: 'Sign in',
            busy: 'Signing in...',
        },
        email: {
            title: 'Finish signing in',
            lede: 'Press the button to finish and sign in to Breakside.',
            button: 'Continue',
            busy: 'One moment...',
        },
        email_change: {
            title: 'Confirm your new email address',
            lede: 'Press the button to confirm the change of email address on your Breakside account.',
            button: 'Confirm the change',
            busy: 'Confirming...',
        },
    };

    // The mails this page can ask for again, and what it says once it has.
    // Neither sentence says that a mail went out: the sign-in service
    // answers the same way whether or not the address has an account.
    const NEW_MAIL = {
        recovery: {
            lede: 'Enter your email address and we will send a new reset link.',
            button: 'Send a new reset link',
            sent: 'If this email is associated with a Breakside account, a password reset email has been sent.',
        },
        signup: {
            lede: 'Enter your email address and we will send the confirmation mail again.',
            button: 'Send the mail again',
            sent: 'If this email has a Breakside account that is waiting to be confirmed, a new mail from "Breakside" is on its way.',
        },
    };

    const UNREACHABLE = "Couldn't reach the sign-in service. Check your connection and try again.";
    const TOO_MANY = 'Too many attempts. Wait a minute and try again.';
    const NOT_LOADED = 'This page did not load completely. Open the link in your mail again.';

    // The app shows a visitor who has just signed in how to install it, and
    // knows that from this mark in the tab's session storage (main.js reads
    // it and takes it off). A link of the older kind came back to the app
    // itself and needed no mark.
    const JUST_SIGNED_IN_KEY = 'breakside_just_signed_in';

    // =========================================================================
    // The page
    // =========================================================================

    const el = id => document.getElementById(id);

    const STATES = ['loadingState', 'readyState', 'passwordState', 'doneState', 'spentState', 'nothingState'];

    function show(state) {
        STATES.forEach(id => el(id).classList.toggle('hidden', id !== state));
    }

    function say(id, text, type = 'error') {
        const box = el(id);
        box.textContent = text;
        box.className = `auth-message ${type}`;
    }

    function unsay(id) {
        const box = el(id);
        box.textContent = '';
        box.className = 'auth-message hidden';
    }

    // The sign-in service, or null on a page where supabaseInit.js did not
    // load (typeof, so that is said in words and not as a script error).
    function service() {
        return typeof supabaseClient === 'undefined' ? null : supabaseClient.auth;
    }

    // =========================================================================
    // Sign-in check
    // =========================================================================

    // Asking for a new mail is one of the requests a Supabase project with
    // its challenge switch on wants a token for; finishing a link and saving
    // a password are not. The same helpers are in landing.js and join.js;
    // the pages share no script of their own. Written so that a page where
    // captcha.js did not load behaves as if the check were off.

    function signInCheckToken() {
        const check = window.BREAKSIDE_CAPTCHA;
        return check && typeof check.getToken === 'function' ? check.getToken() : Promise.resolve(undefined);
    }

    function prepareSignInCheck() {
        const check = window.BREAKSIDE_CAPTCHA;
        if (check && typeof check.prepare === 'function') check.prepare();
    }

    function authErrorText(error, fallback) {
        const check = window.BREAKSIDE_CAPTCHA;
        const refused = check && typeof check.describeError === 'function' ? check.describeError(error) : null;
        if (refused) return refused;
        if (error && Number(error.status) === 429) return TOO_MANY;
        if (error && (error.name === 'AuthRetryableFetchError' || error.status === 0)) return UNREACHABLE;
        return (error && error.message) || fallback;
    }

    // =========================================================================
    // Finishing the link
    // =========================================================================

    // Did the sign-in service itself refuse the link? Only its own "no" (a
    // 4xx other than "too many requests") says the link is used up or was
    // never good. Anything else (no connection, a server fault, a rate
    // limit) says nothing about the link, and the same press may work in a
    // moment.
    function refusedForGood(error) {
        const status = Number(error && error.status);
        return status >= 400 && status < 500 && status !== 429;
    }

    let busy = false;

    async function finishLink() {
        if (busy || !link) return;
        const auth = service();
        if (!auth) {
            say('readyMessage', NOT_LOADED);
            return;
        }

        const words = KINDS[link.type];
        const button = el('confirmBtn');
        busy = true;
        button.disabled = true;
        button.textContent = words.busy;
        unsay('readyMessage');

        let data = null;
        let error = null;
        try {
            // The token and its kind, and nothing else: the service refuses
            // a request that names an address or a redirect beside them.
            ({ data, error } = await auth.verifyOtp({ token_hash: link.tokenHash, type: link.type }));
        } catch (thrown) {
            error = thrown || {};
        }

        if (error && !refusedForGood(error)) {
            busy = false;
            button.disabled = false;
            button.textContent = words.button;
            say('readyMessage', Number(error.status) === 429 ? TOO_MANY : UNREACHABLE);
            return;
        }

        // Used now, or refused for good. Either way it has done all it can.
        const type = link.type;
        link = null;
        busy = false;

        if (error) {
            showSpent(type);
            return;
        }

        const session = data && data.session;
        if (!session) {
            // Accepted, and no sign-in came with it: the first of the two
            // links of a change of address, where the project asks for both.
            showDone(
                type === 'email_change' ? 'One more step' : 'Confirmed',
                type === 'email_change'
                    ? 'That link is confirmed. To finish the change, open the link in the mail sent to your other address as well.'
                    : 'Sign in to carry on.');
            return;
        }

        if (type === 'recovery' || type === 'invite') {
            showPasswordForm(type, session.user);
        } else if (type === 'email_change') {
            const email = session.user && session.user.email;
            showDone('Your email address is changed', email ? `You're signed in as ${email}.` : "You're signed in.");
        } else {
            goOn();
        }
    }

    // Signed in: carry on where the mail was asked for.
    function goOn() {
        const page = next.split('?')[0];
        if (page === '/' || page === '/index.html') {
            try {
                window.sessionStorage.setItem(JUST_SIGNED_IN_KEY, 'true');
            } catch (e) {
                // No session storage (private mode): the app starts without
                // its install prompt.
            }
        }
        window.location.replace(next);
    }

    function showDone(title, text) {
        el('doneTitle').textContent = title;
        el('doneText').textContent = text;
        show('doneState');
        // The button or field that had the focus is gone with its card. Put
        // it on the heading, so a screen reader says what happened and the
        // next Tab is the way onward.
        el('doneTitle').focus();
    }

    // =========================================================================
    // The new password (a reset link, or an invitation)
    // =========================================================================

    function showPasswordForm(type, user) {
        const invited = type === 'invite';
        el('passwordTitle').textContent = invited ? 'Choose a password' : 'Set a new password';
        el('passwordLede').textContent = invited
            ? "You're signed in through your invitation. Choose a password to finish."
            : "You're signed in through your reset link. Choose a new password to finish.";
        el('accountEmail').value = (user && user.email) || '';
        // An account that is new has no other device to sign out.
        el('signOutOthersRow').classList.toggle('hidden', invited);
        el('signOutOthers').checked = false;
        show('passwordState');
        el('newPassword').focus();
    }

    function passwordProblem(error) {
        const code = error && typeof error.code === 'string' ? error.code : '';
        if (code === 'same_password') return 'Your new password must be different from your current one.';
        if (code === 'session_expired' || code === 'session_not_found' || code === 'refresh_token_not_found') {
            return 'Your sign-in has expired. Ask for a new reset link and try again.';
        }
        return authErrorText(error, 'Failed to set the new password');
    }

    el('passwordForm').addEventListener('submit', async (event) => {
        event.preventDefault();
        unsay('passwordMessage');

        const password = el('newPassword').value;
        const confirm = el('newPasswordConfirm').value;
        // MIN_PASSWORD_LENGTH comes from supabaseInit.js. The form is only
        // ever up after that script's client has finished a link.
        if (password.length < MIN_PASSWORD_LENGTH) {
            say('passwordMessage', `Your new password needs at least ${MIN_PASSWORD_LENGTH} characters.`);
            return;
        }
        if (password !== confirm) {
            say('passwordMessage', "The two passwords don't match.");
            return;
        }

        const auth = service();
        if (!auth) {
            say('passwordMessage', NOT_LOADED);
            return;
        }

        const button = el('passwordBtn');
        const label = button.textContent;
        button.textContent = 'Saving...';
        button.disabled = true;

        try {
            const { error } = await auth.updateUser({ password });
            if (error) throw error;

            let others = '';
            if (el('signOutOthers').checked) {
                // Scope 'others' leaves this device signed in. A failure
                // here is not a failed password change.
                let signedOut = false;
                try {
                    const { error: signOutError } = await auth.signOut({ scope: 'others' });
                    signedOut = !signOutError;
                } catch (e) {
                    signedOut = false;
                }
                others = signedOut
                    ? ' Your other devices have been signed out.'
                    : " Signing out your other devices didn't go through; they stay signed in for now.";
            }

            el('passwordForm').reset();
            showDone('Your new password is set', `You're signed in.${others}`);
        } catch (error) {
            say('passwordMessage', passwordProblem(error));
        } finally {
            button.textContent = label;
            button.disabled = false;
        }
    });

    // =========================================================================
    // A link that can't be used any more
    // =========================================================================

    // The kind of the link that was refused, for the mail to ask for again.
    let spentType = null;

    async function showSpent(type) {
        spentType = type;
        const again = NEW_MAIL[type] || null;
        el('resendForm').classList.toggle('hidden', !again);
        el('spentOther').classList.toggle('hidden', !!again);
        if (again) {
            el('resendLede').textContent = again.lede;
            el('resendBtn').textContent = again.button;
        }
        show('spentState');
        // As in showDone(): the button that was pressed is gone.
        el('spentTitle').focus();

        // The link may have been used on this very device a moment ago. Then
        // its reader is signed in here, which is worth more than a new mail.
        let user = null;
        try {
            const { data } = await service().getSession();
            user = (data && data.session && data.session.user) || null;
        } catch (e) {
            user = null;
        }
        if (user) {
            el('spentEmail').textContent = user.email || 'your account';
            // A new account goes back to where it was joining from.
            if (type === 'signup' || type === 'magiclink' || type === 'email') {
                el('spentOpenLink').setAttribute('href', next);
            }
            el('spentSignedIn').classList.remove('hidden');
            if (again && !el('resendEmail').value) el('resendEmail').value = user.email || '';
        }
        if (again) prepareSignInCheck();
    }

    el('resendForm').addEventListener('submit', async (event) => {
        event.preventDefault();
        unsay('spentMessage');

        const again = NEW_MAIL[spentType];
        const email = el('resendEmail').value.trim();
        if (!again) return;
        if (!email) {
            say('spentMessage', 'Enter your email address.');
            return;
        }
        const auth = service();
        if (!auth) {
            say('spentMessage', NOT_LOADED);
            return;
        }

        const button = el('resendBtn');
        button.textContent = 'Sending...';
        button.disabled = true;

        try {
            const captchaToken = await signInCheckToken();
            // The new mail's link comes back to the page the first one was
            // asked from, on this site, as the first one did.
            const backTo = window.location.origin + next;
            const { error } = spentType === 'recovery'
                ? await auth.resetPasswordForEmail(email, { redirectTo: backTo, captchaToken })
                : await auth.resend({ type: 'signup', email, options: { emailRedirectTo: backTo, captchaToken } });
            if (error) throw error;
            say('spentMessage', again.sent, 'success');
        } catch (error) {
            say('spentMessage', authErrorText(error, 'Failed to send the mail'));
        } finally {
            button.textContent = again.button;
            button.disabled = false;
        }
    });

    // =========================================================================
    // Start
    // =========================================================================

    el('confirmBtn').addEventListener('click', finishLink);

    if (link) {
        const words = KINDS[link.type];
        el('readyTitle').textContent = words.title;
        el('readyLede').textContent = words.lede;
        el('confirmBtn').textContent = words.button;
        show('readyState');
        el('confirmBtn').focus();
    } else {
        show('nothingState');
    }
})(window, document);
