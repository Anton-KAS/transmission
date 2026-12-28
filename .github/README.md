# Transmission KAS

This fork builds on [Transmission 4.1.5](https://github.com/transmission/transmission/releases/tag/4.1.5). The optional **download folder picker** works with the official daemon. Experimental **topic subscriptions** require this fork’s daemon and a separate worker.

**Looking for a download?** Use the [official Transmission releases](https://github.com/transmission/transmission/releases) for the standard client. Check [fork releases](https://github.com/Anton-KAS/transmission/releases) for custom builds.

## What differs from Transmission 4.1.5

### Download folder picker

| Task | Official Web UI | KAS folder build |
| --- | --- | --- |
| Add torrents or set their location | Type a path in a text field. | Choose a preset with an optional label and icon. Manual entry remains available unless restricted. |
| Drop links onto the torrent list | Add links directly. | Review the destination before submitting. Files and links dropped together share one choice. |
| Require an explicit destination | The dialog starts with the default or current path. | Restricted mode starts with no selection and blocks submission until you choose a valid folder. |
| Change the list of destinations | No shared preset list. | Edit `download-folders.json` in the web root without rebuilding the UI. |

| Official Web UI | KAS folder build |
| --- | --- |
| ![Add Torrents with a text field](https://raw.githubusercontent.com/Anton-KAS/transmission/7fa217b7700d5ca0f08d36d06519c08e18d06e9a/pr-5/before-light.png) | ![Add Torrents with the folder list open](https://raw.githubusercontent.com/Anton-KAS/transmission/7fa217b7700d5ca0f08d36d06519c08e18d06e9a/pr-5/add-light.png) |

[Dark theme, mobile and Set Torrent Location screenshots](https://github.com/Anton-KAS/transmission/pull/5)

The picker works with the standard daemon and RPC API. **Restricted mode only affects this Web UI.** Other RPC clients can still specify any path the daemon accepts. Existing torrents keep their current locations.

### Topic subscriptions (experimental)

Transmission 4.1.5 can recheck existing files when you add a newer torrent. This fork can also monitor a configured topic for new files, such as the next episode of a series, while the browser is closed.

In **Add Torrents**, enter one configured topic URL or choose a torrent file. Select the managed folder and check **Download updates automatically**. The checkbox appears only when the daemon advertises topic support and is off by default.

Select one existing torrent and open **Inspector → Info**. Check **Download updates automatically** below **Labels** to subscribe, or clear it to unsubscribe. This preserves the torrent’s pause state and other labels. You do not need to add the torrent again. The torrent must be in the managed folder. Equivalent bind mount paths work. For a missing URL the worker looks up the exact installed hash in [Atom history or an optional local XML snapshot](../extras/topic-updates/README.md#link-an-existing-torrent). If the lookup fails, paste the exact topic URL and select **Link and subscribe**. A manual link explicitly confirms which release you chose. A fresh revision is still required.

The transfer list and Inspector show the [latest subscription check](../extras/topic-updates/README.md#subscription-status). **Subscription confirmed** means the worker recognizes the installed version. Downloads still depend on a compatible update and available peers.

| Before | After |
| --- | --- |
| ![Add Torrents before topic subscriptions in light mode](https://raw.githubusercontent.com/Anton-KAS/transmission/784af4b32a8346163f198f42d260add5e162f30e/pr-9/before-light.png) | ![Add Torrents with Download updates automatically unchecked in light mode](https://raw.githubusercontent.com/Anton-KAS/transmission/784af4b32a8346163f198f42d260add5e162f30e/pr-9/after-light.png) |
| ![Inspector before in light mode](https://raw.githubusercontent.com/Anton-KAS/transmission/a7bc1de5b82f91c700e64a6b69b5d67b21c82a78/pr-9/inspector-before-light.png) | ![Inspector after in light mode](https://raw.githubusercontent.com/Anton-KAS/transmission/a7bc1de5b82f91c700e64a6b69b5d67b21c82a78/pr-9/inspector-after-light.png) |

With optional Atom feeds the worker can find a topic automatically and fetch verified metadata through Transmission’s magnet support. Choose the [primary source and fallbacks](../extras/topic-updates/README.md#source-order-and-fallback) for each provider. Atom/magnet, a trusted local file and an HTTPS resolver can each run alone or in any order. No tracker or database dump is bundled. [Worker routes](../extras/topic-updates/README.md#separate-metadata-and-payload-routes) let you choose direct or proxied access independently for feeds, HTTPS resolution, magnet discovery and staged downloads. Proxied peer traffic requires a transparent proxy.

The worker updates complete, actively seeding v1 directory torrents when existing paths and contents stay unchanged. Choose [how updates are downloaded](../extras/topic-updates/README.md#update-mode) in the worker configuration. With `"update_mode": "native"`, the main daemon checks the existing directory and downloads missing pieces there, including on NTFS. This saves disk space but offers no byte-level rollback. Existing configurations default to `staged`, which keeps a private copy and requires atomic directory exchange.

[Complete worker example](../extras/topic-updates/topic-worker.example.json) · [Troubleshooting](../extras/topic-updates/README.md#troubleshooting) · [Setup, trusted sources and recovery](../extras/topic-updates/README.md) · [Light and dark screenshots](https://github.com/Anton-KAS/transmission/pull/9)

## Build for Ubuntu

The [Noble amd64 build](../release/README.md) produces unsigned common, daemon and CLI packages with the standard UI, plus a separate folder-enabled Web archive from the same commit.

## Identify a KAS build

KAS versioning is opt-in. The [release manifest](../release/kas.json) pins the upstream tag and commit, KAS release number and packaging revision. A KAS build reports its version and ten-character checkout SHA in the daemon, startup log at info level and RPC. **About** shows the Web UI and daemon builds separately. The RPC protocol version, peer ID prefix and network user agent stay compatible with upstream.

Use a Git checkout with the upstream tag and its history, Node.js 20.10+ and CMake 3.19+ in addition to the [build prerequisites](../docs/Building-Transmission.md). For the current base, fetch the tag if missing.

```sh
git fetch --no-tags https://github.com/transmission/transmission.git refs/tags/4.1.5:refs/tags/4.1.5
node release/version.mjs
cmake -S . -B build/kas -DKAS_BUILD=ON
cmake --build build/kas
npm --prefix web ci
npm --prefix web run build:folders -- --kas
```

CMake writes `build/kas/kas-version.json` and rebuilds the standard UI when installing Web assets. Use `-DKAS_SUITE=noble` (default) or `--suite noble` with the generator to select the Ubuntu suite. Without the KAS flags, ordinary builds keep the upstream version and require no release manifest.

Increment `kas` once per published application release and reset `packaging` to 1. For a packaging-only revision increment just `packaging`. On a new upstream base reset both to 1. Before publishing, run `node release/version.mjs --previous path/to/previous-kas.json` with the last published revision of `release/kas.json` to verify the transition. Run `node --test release/version.test.mjs` with `dpkg` installed to include Debian ordering checks. With tests, daemon and utilities enabled, run `ctest --test-dir build/kas -R ^kas- --output-on-failure` to also check the built daemon, startup log and RPC client on Unix.

## Try the folder picker locally

Install Git, Node.js, npm and the Transmission 4.1.5 daemon. On macOS or Linux, start a local test instance with a temporary configuration directory.

```sh
git clone --branch release/custom https://github.com/Anton-KAS/transmission.git
cd transmission/web
npm ci
npm run build:folders
demo=$(mktemp -d)
cp -R ../build/web-folders "$demo/web"
mkdir -p "$demo/Movies" "$demo/Series"
cat > "$demo/web/download-folders.json" <<EOF
{
  "version": 1,
  "restricted": true,
  "display": "label_and_path",
  "folders": [
    { "label": "Movies", "icon": "🎬", "path": "$demo/Movies" },
    { "label": "Series", "icon": "📺", "path": "$demo/Series" }
  ]
}
EOF
TRANSMISSION_WEB_HOME="$demo/web" transmission-daemon -f -g "$demo/config" -r 127.0.0.1 -p 9092
```

Open [127.0.0.1:9092](http://127.0.0.1:9092/), click **Open** and choose a destination. Press Ctrl+C to stop the test daemon.

The standard `npm run build` still produces the regular Web UI in `web/public_html/`. Only `npm run build:folders` requires the external file. See [configuration and testing](../web/README.md#standalone-web-ui-with-download-folders) for display options, manual entry and updates.

To build the full client, initialize the submodules with `git submodule update --init --recursive` from the repository root and follow the [build guide](../docs/Building-Transmission.md).

## Branches and contributions

| Branch | Purpose |
| --- | --- |
| `release/custom` | Default branch for the fork. Updates to the stable base are reviewed separately. |
| [`main`](https://github.com/Anton-KAS/transmission/tree/main) | Mirror of [upstream main](https://github.com/transmission/transmission/tree/main). [Sync runs](https://github.com/Anton-KAS/transmission/actions/workflows/sync-main.yml) every six hours and stops if the histories diverge. |
| `feat/*`, `fix/*` | Changes for this fork, based on `release/custom`. |
| `upstream/*` | Isolated contributions to Transmission, based on `main`. |

1. Find or open an [issue in this fork](https://github.com/Anton-KAS/transmission/issues).
2. Branch from `release/custom` and test your change. For Web UI changes, run `npm run lint`, `npm run build` and `npm run build:folders` in `web/`.
3. Open a PR against **Anton-KAS/transmission → release/custom**. Include `Closes #123` in the description using the actual issue number. For a partial fix, link the issue in **Development** and re-run the issue check after changing the link.

[Original README](../README.md) · [Upstream contribution guide](../CONTRIBUTING.md) · [License](../COPYING)
