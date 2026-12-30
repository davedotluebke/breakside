# Sign-in mail templates

Status: written 2026-12-28 with the frontend that handles these links (`landing/confirm.html`), which shipped in 2.34.0 on 2026-12-29. Checked against Supabase's documentation and the source of its Auth server as they stood on 2026-12-28. Last verified 2026-12-29: a reset mail from the template below arrived with its link as written here, in the link and in the line under it, and a reset link was finished end to end on the confirm page. A confirmation mail for a new account has not been tried end to end. That the site no longer takes the links of Supabase's own templates is from the same day, checked against a stand-in for the sign-in service. Whether your project uses the templates below is a setting in your Supabase project, not something this repository can tell.

Breakside signs people in through Supabase Auth, and Supabase sends the mails: the one that confirms a new account's address, the one that resets a password, and four more. Out of the box they carry Supabase's wording and a link to the Supabase project's own address, which then redirects to your site. This page has a subject and a body for each of the six, in Breakside's wording, with a link that points straight at your own site.

**The site needs the first two of them.** A link from Supabase's own templates comes back to the site with a session in its address, and the site takes a session from an address only for a sign-in with Google that was started in the same browser. With Supabase's templates in place a new account is still confirmed, but its owner has to sign in by hand, and a password-reset link leads nowhere.

How the site handles the link is in [ARCHITECTURE.md](../ARCHITECTURE.md) § Sign-in mail links; what it takes from an address, in § Coming back from a sign-in.

## The link

Every template that has a link builds it the same way:

```
{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=<kind>
```

- `{{ .RedirectTo }}` is the page of your site that asked for the mail: the app at `/`, the landing page, or an invite's join page. Supabase fills it in from the request, and falls back to the project's **Site URL** when the request named no page it accepts. So a mail asked for from a staging or local copy of the site leads back to that copy, and one sent from the Supabase dashboard leads to the Site URL.
- `{{ .TokenHash }}` is the one-time token for this step, and `type` says which step. Both travel in the fragment (after the `#`), which a browser keeps to itself: it is not sent to the web server and does not appear in a `Referer` header. A fragment can also be written after any page address, whether or not that address has a query of its own (an invite's join page does), which a `?token_hash=` could not.
- Whichever page the link lands on sends it to `/landing/confirm.html`, which takes the token off the address, shows a button, and completes the step only when the button is pressed. Mail programs and security scanners open the links of a mail before its reader does; with the default templates that uses the link up. Here they find a page with a button and nothing has happened.

The token works once and runs out after the project's **Email OTP expiration** (Authentication → Sign In / Providers → Email). The bodies below say "one hour", which is what a new hosted project was set to when this was written. Look at yours, and if it says something else, change that sentence in each body to match.

## Before you paste

1. **The frontend first, the templates right after it.** The site must already serve `landing/confirm.html` and the scripts that go with it: a link from these templates that lands on an older copy of the site does nothing there. Between the two steps a reset link does not work (see above), so do them on the same day.

   The page can be tried before any template is changed. The link in a mail from Supabase's own template carries the same token, as `token=` in its address. Ask for a reset, copy that link's address without opening it, and open `https://<your site>/#token_hash=<the value of token=>&type=recovery` instead.
2. **Site URL** (Authentication → URL Configuration) is your site's own `https://` address. A page on the same scheme and host as the Site URL is always accepted as `{{ .RedirectTo }}`.
3. **Redirect URLs** (same screen) lists every other copy of the site a mail may be asked from, with its paths, for example `https://staging.example.org/**` and `http://localhost:3000/**`. A page that is not accepted is replaced by the Site URL, and the link then leads to the production site whatever copy asked for it. Keep the `/**` at the end: the site also signs people in with Google by an address that has a query of its own (`/?signin=…`), and an entry without it does not cover that.
4. **Link tracking is off** at your mail provider. Click tracking rewrites the link to go through the provider, which is exactly what these templates are meant to avoid, and may drop the fragment.
5. Keep a copy of what is in each template now, so that you can put it back.

## The six templates

In the Supabase dashboard they are on the Email Templates page (Authentication → Emails), one entry each. Paste the subject into the subject field and the body into the source view of the body. The Management API names are given for anyone who sets them that way.

Breakside itself can cause only the first two to be sent. Nothing in the app or its server asks for a magic link, changes an account's address, invites a user or asks for a reauthentication code. The other four are here so that a mail sent by hand from the dashboard (inviting a user, sending a magic link) is in the same voice and its link works on the site.

| Template in Supabase | Sent when | `type` in the link |
|---|---|---|
| Confirm sign up | someone creates an account (the app's sign-up form, the landing page's, an invite's join page), or asks the confirm page to send the mail again | `signup` |
| Reset password | someone uses "Forgot password?" (the app, the landing page), or asks the confirm page for a new reset link | `recovery` |
| Invite user | only from the dashboard | `invite` |
| Magic link or OTP | only from the dashboard | `magiclink` |
| Change email address | never by Breakside | `email_change` |
| Reauthentication | never by Breakside | none: a code, no link |

### 1. Confirm sign up

Management API: `mailer_subjects_confirmation`, `mailer_templates_confirmation_content`.

Subject:

```text
Confirm your Breakside account
```

Body:

```html
<h2>Confirm your Breakside account</h2>
<p>This email address was used to create an account on Breakside, the stats tracker for ultimate frisbee teams. To confirm the address and sign in, open the link below and press the button on the resulting page.</p>
<p><a href="{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=signup">Confirm my email address</a></p>
<p>If the link does not open, copy this address into your browser:</p>
<p>{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=signup</p>
<p>The link works once, for one hour. If you did not create a Breakside account, you can ignore this mail.</p>
```

### 2. Reset password

Management API: `mailer_subjects_recovery`, `mailer_templates_recovery_content`.

Subject:

```text
Reset your Breakside password
```

Body:

```html
<h2>Reset your Breakside password</h2>
<p>A password reset was requested for the Breakside account with this email address. To choose a new password, open the link below and press the button on the page it brings up.</p>
<p><a href="{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=recovery">Reset my password</a></p>
<p>If the link does not open, copy this address into your browser:</p>
<p>{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=recovery</p>
<p>The link works once, for one hour. If you did not ask for it, you can ignore this mail and your password will remain unchanged.</p>
```

### 3. Invite user

Management API: `mailer_subjects_invite`, `mailer_templates_invite_content`.

This is Supabase's own invitation to create an account, sent from the dashboard. It is not a Breakside team invite: those are links a coach shares, and no mail is involved.

Subject:

```text
You have been invited to Breakside
```

Body:

```html
<h2>You have been invited to Breakside</h2>
<p>You have been invited to create an account on Breakside, the stats tracker for ultimate frisbee teams. To accept, open the link below, press the button on the resulting page, and choose a password.</p>
<p><a href="{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=invite">Accept the invitation</a></p>
<p>If the link does not open, copy this address into your browser:</p>
<p>{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=invite</p>
<p>The link works once, for one hour. If you were not expecting an invitation, you can ignore this mail.</p>
```

### 4. Magic link or OTP

Management API: `mailer_subjects_magic_link`, `mailer_templates_magic_link_content`.

Subject:

```text
Your Breakside sign-in link
```

Body:

```html
<h2>Your Breakside sign-in link</h2>
<p>A link to sign in to Breakside was requested for this email address. To sign in, open the link below and press the button on the resulting page.</p>
<p><a href="{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=magiclink">Sign in to Breakside</a></p>
<p>If the link does not open, copy this address into your browser:</p>
<p>{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=magiclink</p>
<p>The link works once, for one hour. If you did not ask for it, you can ignore this mail.</p>
```

### 5. Change email address

Management API: `mailer_subjects_email_change`, `mailer_templates_email_change_content`.

Where the project asks both the old and the new address to confirm a change, this mail goes to each with its own link, and the change takes effect when both have been used.

Subject:

```text
Confirm your new email address for Breakside
```

Body:

```html
<h2>Confirm your new email address for Breakside</h2>
<p>A change of email address was requested for a Breakside account: from {{ .Email }} to {{ .NewEmail }}. To confirm the change, open the link below and press the button on the resulting page.</p>
<p><a href="{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=email_change">Confirm the change</a></p>
<p>If the link does not open, copy this address into your browser:</p>
<p>{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=email_change</p>
<p>The link works once, for one hour. If you did not ask for this change, you can ignore this mail and the email address will remain unchanged.</p>
```

### 6. Reauthentication

Management API: `mailer_subjects_reauthentication`, `mailer_templates_reauthentication_content`.

This template is given a code and nothing else: no token hash and no page to return to, so there is no link to write. The code is typed into the page that asked for it.

Subject:

```text
Your Breakside confirmation code
```

Body:

```html
<h2>Your Breakside confirmation code</h2>
<p>A change to your Breakside account needs to be confirmed with a code. Enter this code on the page that asked for it:</p>
<p><strong>{{ .Token }}</strong></p>
<p>The code works once, for one hour. If you did not ask for it, you can ignore this mail.</p>
```

## What the templates leave out, and why

- **No images and no tracking.** Nothing in a body is loaded from anywhere, so opening a mail tells nobody that it was opened, and a mail program has nothing to block.
- **No address but your own.** The only link is to the site the reader knows. A mail from one name with a link to another is what both people and spam filters are taught to distrust.
- **The address is written out as well.** Some mail programs switch links off in a message they are unsure of. The line under the link is the same address as text, to copy into a browser. The confirm page tells a reader whose copy was incomplete to copy all of it.

## If you change a template

- Supabase runs each subject and body through Go's `html/template`, which escapes what it inserts by where it stands. In the `href`, `{{ .RedirectTo }}` is left as an address and `{{ .TokenHash }}` is percent-encoded; in the written-out line both are escaped as text. The two come out as the same address. Keep the attribute in double quotes, and keep `&amp;` for the `&` between the two parts.
- A subject is escaped as text too. An apostrophe, a quotation mark, `&`, `<`, `>` or `+` in a subject arrives as a character code (`&#39;`), so the subjects here have none.
- `{{ .RedirectTo }}` must come first in the link, and the fragment must be `token_hash=...` and `type=...`. The `type` must be one of `signup`, `recovery`, `invite`, `magiclink`, `email` or `email_change`, and must be the one the token was made for: a reset token sent with `type=signup` is refused as expired.
- `{{ .ConfirmationURL }}`, the variable the default templates use, is the link through the Supabase project's own address. Do not use it: it comes back with a session in the address, which the site does not take from a mail link.
- `tests/unit/mailLink.test.mjs` reads this file and holds each body to the points above.

## Going back

Paste the earlier subjects and bodies back, and deploy an earlier version of the site with them, from before it stopped taking the links those templates make (`git log -- utils/signInReturn.js` shows the commit). That version handles both kinds of link, so a mail that is already in someone's inbox keeps working until its token runs out. The site as it is now, with the earlier templates, cannot finish a password reset.
