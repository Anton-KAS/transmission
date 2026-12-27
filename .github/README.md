# Transmission KAS

A personal fork of [Transmission](https://github.com/transmission/transmission) for developing Web UI improvements against **Transmission 4.1.5**.

**Looking for a download?** Use the [official Transmission releases](https://github.com/transmission/transmission/releases) for the standard client. Check [fork releases](https://github.com/Anton-KAS/transmission/releases) for custom builds.

## What's in development

[Download folder picker](https://github.com/Anton-KAS/transmission/issues/1) — choose a preset destination when adding or moving torrents. The planned standalone Web UI reads a shared folder list and works with the stock daemon. Folder restrictions in the browser only affect that UI. Other RPC clients can still choose their own paths.

## Try the Web UI locally

Install Git, Node.js, npm and the Transmission 4.1.5 daemon. On macOS or Linux, start a local test instance with a temporary configuration directory.

```sh
git clone --branch release/custom https://github.com/Anton-KAS/transmission.git
cd transmission/web
npm ci
npm run build
TRANSMISSION_WEB_HOME="$PWD/public_html" transmission-daemon -f -g "$(mktemp -d)" -r 127.0.0.1 -p 9092
```

Open [127.0.0.1:9092](http://127.0.0.1:9092/). Run `npm run dev` in a second terminal in `web/` to rebuild files as you edit them. Press Ctrl+C to stop the daemon.

To build the full client, initialize the submodules with `git submodule update --init --recursive` from the repository root and follow the [build guide](../docs/Building-Transmission.md).

## Branches and contributions

| Branch | Purpose |
| --- | --- |
| `release/custom` | Default branch for the fork. Updates to the stable base are reviewed separately. |
| [`main`](https://github.com/Anton-KAS/transmission/tree/main) | Mirror of [upstream main](https://github.com/transmission/transmission/tree/main). [Sync runs](https://github.com/Anton-KAS/transmission/actions/workflows/sync-main.yml) every six hours and stops if the histories diverge. |
| `feat/*`, `fix/*` | Changes for this fork, based on `release/custom`. |
| `upstream/*` | Isolated contributions to Transmission, based on `main`. |

1. Find or open an [issue in this fork](https://github.com/Anton-KAS/transmission/issues).
2. Branch from `release/custom` and test your change. For Web UI changes, run `npm run lint` and `npm run build` in `web/`.
3. Open a PR against **Anton-KAS/transmission → release/custom**. Include `Closes #123` in the description using the actual issue number. For a partial fix, link the issue in **Development** and re-run the issue check after changing the link.

[Original README](../README.md) · [Upstream contribution guide](../CONTRIBUTING.md) · [License](../COPYING)
