# Transmission KAS

This fork adds an optional **download folder picker** to the [Transmission 4.1.5](https://github.com/transmission/transmission/releases/tag/4.1.5) Web UI. Use it with the official daemon to share a list of destinations across browsers and devices.

**Looking for a download?** Use the [official Transmission releases](https://github.com/transmission/transmission/releases) for the standard client. Check [fork releases](https://github.com/Anton-KAS/transmission/releases) for custom builds.

## What differs from Transmission 4.1.5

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

The daemon, native apps and RPC API are unchanged. **Restricted mode only affects this Web UI.** Other RPC clients can still specify any path the daemon accepts. Existing torrents keep their current locations.

## Try the Web UI locally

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
