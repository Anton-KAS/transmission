# Transmission Web Client

A web interface is built into all Transmission flavors, enabling them to be controlled remotely.

## Notes for Packagers

### Building Without Node

Transmission includes a prebuilt webapp bundle in its releases. This is
done because it's not easy to install the bundling tools on all of the
platforms that Transmission supports. Debian can't use this prebuilt
bundle due to its (understandable) policies that require building from
source. Unfortunately, building with `node run build` is also problematic
because of some of `package.json`'s `devDependencies` aren't available as
Debian packages.

Follow these steps to build the webapp from source on Debian without Node:

```sh
$ sudo apt install rsass perl esbuild
$ cd transmission/web/
$ rsass assets/css/transmission-app.scss > assets/css/transmission-app.css
$ perl -p -i -e 's/transmission-app.scss/transmission-app.css/' src/main.js
$ esbuild \
  --allow-overwrite \
  --bundle \
  --legal-comments=external \
  --loader:.png=dataurl \
  --loader:.svg=dataurl \
  --minify \
  --outfile=public_html/transmission-app.js \
  src/main.js
```

## Notes for Developers

```sh
$ npm install
$ npm run dev
```

Navigate to [localhost:9000](http://localhost:9000/) to run the app.

When you use `npm run dev`, the bundler will stay running in the
background and will rebuild transmission-app.js whenever you change
and save a source file. When it's done, you can reload the page in
your browser to see your changes in action.

## Notes for Testers

Use this bookmarklet to anonymize your torrent names before submitting a screenshot:

`javascript:void%20function(){const%20a=document.getElementsByClassName(%22torrent-name%22);for(const%20b%20of%20a)console.log(b),b.textContent=%22Lorem%20ipsum%20dolor%20sit%20amet.iso%22}();`

You’ll typically have about 3 seconds before the next batch of RPC updates overwrite the text content of any currently-downloading files.

## Standalone Web UI with download folders

From `web/`, run `npm ci` and `npm run build:folders`. The output is
`build/web-folders/` at the repository root. Serve that directory as
`TRANSMISSION_WEB_HOME` with the stock 4.1.5 daemon. The regular
`npm run build` still uses `public_html/` and never requests a folder file.

Provide `download-folders.json` in the standalone web root. For example:

```json
{
  "version": 1,
  "restricted": true,
  "display": "label_and_path",
  "folders": [
    { "label": "Movies", "icon": "🎬", "path": "/media/library/Movies" },
    { "label": "Series", "icon": "📺", "path": "/media/library/Series" }
  ]
}
```

Use absolute paths on the daemon host. Labels and icons are optional.
The last directory name is the default label. Exact duplicates keep the
first entry. Choose `label`, `path`, or `label_and_path` for the display.
Abbreviated paths are for display only. Focus an option with the keyboard
or press and hold it to preview its path. After selection, focus or tap
the abbreviated path or the information button to see the full value.
In `path` mode, numbers distinguish shortened paths that look alike.

With `restricted` enabled, choose a folder each time you add or move
torrents. Dropped files and links share one selection. An empty restricted
list or an invalid or unavailable file blocks both operations until a
successful retry. If the daemon stops responding, the dialog keeps the last
list and selection, but rechecks the file before submission. Retry preserves manual input and restores a selected
folder only if the configuration still allows it. Set `restricted` to
`false` to allow manual paths.
This is a Web UI preference. Other RPC clients can still use arbitrary paths.

Keep the deployment file outside version control and release archives.
Preserve it when replacing the web assets. The folder build leaves it in
place. Anyone with access to the Web UI can read the file. The UI requests
it without caching on dialog open, every 15 seconds while visible, and
before submitting. Changing folders requires no rebuild.

### Tests

Run `node --test tests/download-folders.test.mjs` and `npm run lint`
from `web/`. The optional Chromium suite uses a local RPC fixture and
intercepts all network requests. Run it in a disposable checkout because
the regular build regenerates tracked files.

```sh
npm ci
npm run build
npm run build:folders
npm ci --prefix tests
tests/node_modules/.bin/playwright install chromium --only-shell
node --test tests/folders.browser.mjs
```
