/*
 * Signing out on a landing page clears this device, as signing out inside
 * the app does.
 *
 * The landing page and the invite page each have a button that ends the
 * session (Sign Out, Switch account). What the app keeps on the device for
 * the account goes with it: the copy of teams and games, saved narration
 * clips, cached team icons, an unsent feedback draft. The rules, and the one
 * list of what that is, are the app's own module, /auth/deviceData.js; this
 * file only loads it for a page of classic scripts and puts the page's
 * question in front of it.
 *
 * Loaded when the button is pressed, not with the page: most visits here
 * never sign out. A page that cannot load it does not sign out either, and
 * says so, so that a sign-out never leaves the data behind without a word.
 */
(function () {
    'use strict';

    var loading = null;

    function load() {
        if (!loading) {
            loading = Promise.all([
                import('/auth/deviceData.js'),
                import('/auth/signOutBackup.js'),
                // Moves data kept under the app's older key names onto the
                // current ones, as the app does when it starts: what is
                // counted and copied below goes by the current names.
                import('/store/storageKeyMigration.js'),
            ]).then(function (modules) {
                var deviceData = modules[0];
                var backup = modules[1].makeSignOutBackup({
                    storage: window.localStorage,
                    warn: function () { console.warn.apply(console, arguments); },
                });
                return {
                    leaveQuestion: deviceData.leaveQuestion,
                    device: deviceData.makeDeviceData({
                        storage: window.localStorage,
                        backup: backup,
                        deleteDatabase: function (name) { return window.indexedDB.deleteDatabase(name); },
                        warn: function () { console.warn.apply(console, arguments); },
                    }),
                };
            });
            // A failed load is tried again at the next press.
            loading.catch(function () { loading = null; });
        }
        return loading;
    }

    var CLIP_DELETION_WAIT_MS = 1500;

    /** Thrown when the page could not load what it needs to clear the device. */
    var COULD_NOT_LOAD = "Couldn't sign out just now: this page could not load what it needs to clear this device. Check your connection and try again.";

    /**
     * Sign out and clear the device.
     *
     * @param {object} how
     * @param {string|null} how.userId - the account signed in on this page
     * @param {function} how.signOut - the page's own sign-out call; resolves
     *        to the sign-in library's { error }
     * @param {function} how.signedIn - resolves to whether the sign-in
     *        library still holds a session on this device
     * @param {function} [how.ask] - puts a yes-or-no question; window.confirm
     * @returns {Promise<boolean>} true when signed out and cleared; false
     *          when the visitor chose to stay signed in. Rejects when the
     *          session is still held afterwards, with nothing cleared.
     */
    async function signOutAndLeave(how) {
        var ask = how.ask || function (question) { return window.confirm(question); };
        var loaded;
        try {
            loaded = await load();
        } catch (e) {
            console.warn('Could not load the device clearing module:', e);
            throw new Error(COULD_NOT_LOAD);
        }

        // Unsent changes cannot be sent from here: this page has none of the
        // app's sync. Say how many there are, and let the visitor go and
        // open the app instead.
        var unsynced = loaded.device.unsyncedCount();
        if (unsynced > 0 && !ask(loaded.leaveQuestion(unsynced))) return false;

        var result = await how.signOut();
        // The sign-in library takes its session off this device even when
        // its request to the service did not get through, and reports the
        // failure all the same. So go by whether a session is still here:
        // once it is gone the device is cleared, and while it is here
        // nothing is.
        if (await how.signedIn()) {
            throw (result && result.error) || new Error('Could not sign out. Please try again.');
        }

        // Everything in storage goes at once. Deleting saved clips takes the
        // browser a moment longer and carries on by itself; the page waits
        // for it only so long.
        var clipsGone = loaded.device.leave({ userId: how.userId || null });
        await Promise.race([clipsGone, new Promise(function (resolve) { setTimeout(resolve, CLIP_DELETION_WAIT_MS); })]);
        return true;
    }

    window.BREAKSIDE_LEAVE_DEVICE = { signOutAndLeave: signOutAndLeave, COULD_NOT_LOAD: COULD_NOT_LOAD };
})();
