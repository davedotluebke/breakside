# Font Awesome Free 5.15.3, vendored

The icon font behind every `fas` / `far` icon in the app. `index.html` loads
`css/all.min.css` from here, and that stylesheet loads `../webfonts/*.woff2`.

## Why it is vendored

Do not revert to cdnjs. `service-worker.js` caches only same-origin responses,
so a CDN copy is never in the offline cache. Offline, or on a signal too weak to
fetch it within the worker's 5 s timeout, every icon-only button (menu, mic,
undo, and the rest) rendered blank whenever the browser's own HTTP cache had let
the cdnjs copy go. Served from here, the files are in the deploy-time precache
with the rest of the app shell (`increment-version.py stamp`; VERSIONING.md).

## What is here

- `css/all.min.css`: byte-identical to both the npm package
  `@fortawesome/fontawesome-free@5.15.3` and
  `https://cdnjs.cloudflare.com/ajax/libs/font-awesome/5.15.3/css/all.min.css`
  (checked with `cmp` on 2026-12-03).
- `webfonts/fa-{solid-900,regular-400,brands-400}.woff2`: the same three files
  from the package, also identical to cdnjs. Brands is unused today but costs
  77 KB and keeps `fab` icons working if one is ever added.
- `LICENSE.txt`: the package's licence (fonts SIL OFL 1.1, CSS MIT).

**Only the woff2 fonts are shipped.** The CSS's `src` list also names `.eot`,
`.woff`, `.ttf` and `.svg` files. Browsers skip the `.eot` by its format hint
and take woff2, the first format every supported browser reads, so the others
are never requested. Shipping them would add 2.8 MB to the deploy, and the
`.woff` and `.svg` files (2.0 MB) to the precache that every install downloads,
for no gain.

## To update

```bash
npm pack @fortawesome/fontawesome-free@<version>
tar xzf fortawesome-fontawesome-free-<version>.tgz
cp package/css/all.min.css vendor/fontawesome/css/
cp package/webfonts/*.woff2 vendor/fontawesome/webfonts/
cp package/LICENSE.txt vendor/fontawesome/
```

A major version (6+) renames icon classes, so it is a migration, not an update.
Check a game screen and the menus afterwards.
