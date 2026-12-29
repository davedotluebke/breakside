// CloudFront Function (viewer-response): the content security policy for the
// static sites, which are the PWA, the landing pages and the docs and privacy
// pages. It adds one header to every response it is run on and changes
// nothing else. CloudFront does not run it on an error answer, which is how
// the static origin answers a path it has no file for (with the app's page);
// the app does not start from such a page (utils/appAddress.js).
//
// What each directive is for, and the rule for changing the list, is in
// ARCHITECTURE.md § Content security policy. Two things read this file:
//   - tests/unit/contentSecurityPolicy.test.mjs writes out the hosts of each
//     directive (so a change here is a change there), holds the pages and
//     the addresses scripts write out against them, and fails if a page
//     grows an inline script;
//   - tests/scenarios/35-content-security-policy.spec.ts serves the app under
//     this policy, enforced, and expects nothing to be blocked.
// So a new outside host is added HERE, in the same change as the code that
// uses it, and then published.
//
// Publishing is a manual step and is not part of any deploy: editing this
// file changes nothing until the function is published (breakside-ops
// runbooks). Published report-only it is harmless at any time. ENFORCE it on
// a host only AFTER the frontend that goes with it is live there: the policy
// allows no inline script, and a page from before that change still carries
// some.
//
// Runtime: cloudfront-js-2.0. Keep it to plain ES5; an error thrown here is
// an error page for the whole site.

// The hosts on which the browser must OBEY the policy. On every other host
// it is sent report-only: the browser logs what it would have blocked, in
// the console, and blocks nothing. Empty means report-only everywhere.
// To enforce, list the site's host, staging first:
//   var ENFORCE_ON = ['staging.breakside.pro'];
//   var ENFORCE_ON = ['staging.breakside.pro', 'www.breakside.pro'];
var ENFORCE_ON = [];

var POLICY = [
  // Anything not named below: this site only.
  "default-src 'self'",
  "base-uri 'self'",
  "object-src 'none'",
  "form-action 'self'",
  // Nobody may frame the site.
  "frame-ancestors 'none'",

  // Script: the site's own files, and the two outside scripts it loads on
  // demand: the sign-in check (Cloudflare Turnstile, auth/captcha.js) and
  // Google's sign-in for the Sheets export (utils/sheetsExport.js).
  // No 'unsafe-inline' and no 'unsafe-eval': script written into a page, or
  // an on...= attribute in generated markup, does not run.
  "script-src 'self' https://challenges.cloudflare.com https://accounts.google.com/gsi/client",

  // Frames: only the ones those two scripts open.
  "frame-src https://challenges.cloudflare.com https://accounts.google.com/gsi/",

  // Where script may send data. The API, the sign-in service, the narration
  // socket, and Google for the Sheets export. This is the list that stops a
  // page from talking to a host nobody chose.
  "connect-src 'self' https://api.breakside.pro https://mfuziqztsfqaqnnxjcrr.supabase.co wss://api.openai.com https://sheets.googleapis.com https://accounts.google.com/gsi/",

  // Styles: inline style attributes are used throughout the app, so
  // 'unsafe-inline' stays here. Google Fonts is for the landing, docs and
  // privacy pages; the app itself serves its own fonts.
  "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://accounts.google.com/gsi/style",
  "font-src 'self' https://fonts.gstatic.com",

  // Images: the site's own, and team icons, which are stored inline (data:).
  "img-src 'self' data:",
  "media-src 'self'",
  "worker-src 'self'",
  "manifest-src 'self'"
].join('; ');

function handler(event) {
  var response = event.response;
  var host = '';
  if (event.request && event.request.headers && event.request.headers.host) {
    host = event.request.headers.host.value || '';
  }
  var name = ENFORCE_ON.indexOf(host.toLowerCase()) === -1
    ? 'content-security-policy-report-only'
    : 'content-security-policy';
  response.headers[name] = { value: POLICY };
  return response;
}
