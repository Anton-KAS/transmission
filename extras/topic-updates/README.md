# Topic update worker

Experimental companion for this fork's daemon and Web UI. Use a separate,
single-writer session on a private local filesystem. Do not enable it on a
shared downloads tree. Administrators control the configuration, metadata
inbox, network route and RPC clients. The worker can replace directories and
remove obsolete torrent entries. It never requests deletion of payload data
through RPC.

## Choose a setup

| Starting point | What to configure |
| --- | --- |
| Local trusted publisher | Use the base settings below and publish the current file in the [inbox](#trusted-sources). No feed or network resolver is required. |
| Topic URL with automatic discovery | Start with the [complete worker example](topic-worker.example.json). Configure the feeds and tracker allowlist. If you have no HTTPS resolver, remove `sources` and `"https"` from the [source order](#source-order-and-fallback). |
| Existing torrent or local file | Use either setup. For a missing URL, add the file normally and [link the installed torrent](#link-an-existing-torrent). |

The complete example uses provider `alpha` from the
[provider rules example](../../docs/topic-subscriptions.md#configuring-the-offline-preview).
For `https://forum.example/topics?id=42`, the provider is `alpha`, the topic
ID is `42` and the optional inbox file is `topic-inbox/alpha/42.torrent`.
The worker never needs to open the forum page. The worker never matches torrents by title.

## Setup

1. Build the daemon and Web UI from the same commit. Use Python 3.11 or newer
   on macOS or Linux. Only staged updates require atomic directory exchange. The daemon must
   listen on loopback at the configured RPC port with the default RPC path.
   Keep the configuration and download directories separate. Disable scripts,
   the incomplete directory and watch directory. The daemon suppresses the
   watch directory when the worker configuration is present.
2. Install [topic-providers.json](../../docs/topic-subscriptions.md#configuring-the-offline-preview)
   and either the base settings below or the complete example as
   `topic-worker.json` in the daemon configuration directory. Keep each file
   within 64 KiB. Create the download directory first and use absolute paths.
   Keep the worker keys in snake_case, separate from daemon `settings.json`.
   Set `CONFIG_DIR` to the absolute path of this dedicated configuration
   directory for the commands below.
   Replace all example values. Only the daemon user and administrator should
   have access to configuration, journals and backup directories.

```json
{
  "daemon": "/example/bin/transmission-daemon",
  "download_dir": "/example/downloads",
  "rpc_port": 9091,
  "peer_port": 51415,
  "bind_ipv4": "127.0.0.1",
  "bind_ipv6": "::1",
  "poll_seconds": 900,
  "timeout_seconds": 7200,
  "limit_kbps": 2048,
  "max_download_bytes": 2147483648,
  "max_backups": 4,
  "retention_seconds": 0
}
```

3. Restart the dedicated daemon. Run the worker under the same account with
   `python3 extras/topic-updates/worker.py "$CONFIG_DIR"`. Supervise it as a
   separate service. Set `TR_TOPIC_RPC_AUTH` to `user:password` in its private
   environment when using RPC authentication. The worker checks the daemon
   configuration path before managing torrents. Keep the worker and daemon
   in the same network namespace. The staging daemon needs its own peer port.
   For direct payload downloads keep both the managed daemon and staging
   helper on the ordinary network. Set the top-level `bind_ipv4` and
   `bind_ipv6` to the staging helper's direct source addresses. The managed
   daemon retains its own network settings. The loopback example above is
   for local testing only.
4. In Add Torrents, select the managed destination, choose one topic URL or
   file and check **Download updates automatically**. For an existing torrent
   in that directory, select it alone and use the same checkbox in
   **Inspector → Info**. The daemon reads the saved metadata and keeps the
   current pause state. Clear the checkbox to unsubscribe. A previously
   verified binding can be reused for the same provider, topic and hash.
5. Start the torrent when ready. Updates wait until the download is
   complete and actively seeding. After saving the subscription, you can close
   the browser. The worker must stay running.

### Link an existing torrent

In **Inspector → Info**, check **Download updates automatically**. If the
saved file lacks a topic URL, the daemon checks a short-lived suggestion
for this exact info hash. The worker refreshes suggestions each poll and
retains observed provider, prefix, hash and topic associations in SQLite.
History lasts 365 days by default. Change `history_days` (1–3650) in
`topic-worker.json` to adjust this window. This setting does not extend
the lifetime of a live revision. Only a unique association is suggested.
An older installation can import observations still present for the same
feed configuration. It cannot reconstruct unseen revisions.

If no match appears, paste the exact configured URL and click **Link and
subscribe**. This explicitly confirms the installed hash belongs to that
topic. Check release group, season and quality first. The daemon rejects
unconfigured URLs and conflicting recognized hints. It never navigates to
the URL. A URL-less torrent needs a fresh matching Atom observation to
upgrade, including after a manual link. A URL cannot add an unmonitored
section to the feed list. If the desired topic is missing, check feed
coverage and wait for a new observation. The subscription survives restart.

**Optional historical snapshot.** Install `topic_dump.py` next to `worker.py`
and merge these keys into the worker configuration only if you have a
trusted, locally maintained XML snapshot. Keys are configured Atom provider
IDs. No download or extraction service is enabled.

```json
{
  "history_days": 365,
  "history_dumps": { "alpha": "/example/index/history.xml" }
}
```

Use a regular uncompressed file outside the download tree. Restrict writes to
the administrator. The snapshot is trusted to associate an old hash with a
topic, so verify its provenance. Replace it atomically. The parser reads
`<torrent id="42">` records with direct children `<torrent hash="…"/>` and
`<old hash="…"/>`. It ignores deleted records, rejects DTDs and keeps only
installed hash matches. The worker scans on restart, file changes or
when new installed hashes appear. Large scans can delay a poll for up to
600 seconds. An unavailable configured snapshot defers new automatic links to avoid
missing conflicting evidence. Remove the setting to use Atom history alone.
The snapshot never selects a new revision, tracker or network route.

The managed directory may be visible through multiple bind mounts. The
worker keeps the torrent’s existing path and rejects overlapping destinations.
A complete active seed reporting the exact tracker error `Torrent not registered`
can still be checked for an update. Other tracker errors and local errors
remain blocked. The error by itself is never evidence of a replacement.

### Update mode

Set `update_mode` in `topic-worker.json` before starting the worker.

| Value | Behavior |
| --- | --- |
| `native` (complete example) | The managed daemon checks and downloads into the existing directory. Works without directory exchange, including on NTFS. |
| `staged` (default when omitted) | A helper downloads into a private copy. Requires space for the copy and support for atomic directory exchange. |

There is no automatic switch between modes. Finish any pending job before
changing settings. Both modes use the same subscription, source order,
preflight checks and download budget. The worker accepts additions to a
fully selected, actively seeding v1 directory torrent with a unique destination.
Keep unrelated files and links out of the directory.

In native mode the original entry stays paused while the new torrent
downloads. You will temporarily see both entries. Transmission reuses verified
pieces and may download a piece shared with an older episode. The main daemon
controls queueing, bandwidth and network access. Set `routes.payload` to
`direct` and configure the daemon itself for direct connectivity. The worker
rejects a payload proxy in this mode. Feed, resolver and magnet routes remain
independent. Helper limits and backup settings do not govern native downloads.

During transfer RPC writes are available. Avoid editing the pair or adding a
third torrent in the same folder. The worker reserves RPC writes during
preparation and final verification, which can take time on large torrents.
After both torrents verify, the worker removes only the old entry, keeps
the files and starts the new entry. Torrent IDs and lifetime statistics change.

**Recovery.** Restart the worker with its original configuration and journal.
A failed add rolls back to the original after verification. The transfer deadline
uses `timeout_seconds` and survives restarts. On timeout, local error or excess
traffic the worker detaches the candidate without deleting data and restarts
the original only if it verifies. Inspect any leftover additions or partial
files before retrying. Unexpected files prevent automatic updates. The worker
processes one update at a time. If ownership changes, a user pauses the
candidate, or verification fails, inspect both entries before resuming.
Never delete local data when removing either entry. A changed shared piece
can overwrite bytes in a previous episode. If the original no longer verifies,
restore affected files from an independent backup or recheck and repair the
desired version with Transmission. Native mode has no copy of the original
bytes. Use staged mode when that guarantee matters.

### Verify the setup

1. Check both JSON files with `python3 -m json.tool "$CONFIG_DIR/topic-providers.json"`
   and `python3 -m json.tool "$CONFIG_DIR/topic-worker.json"`. This checks
   syntax only. Keep the output private.
2. Start the dedicated daemon, then one worker. Check its logs for startup
   errors. The [offline RPC preview](../../docs/rpc-spec.md#39-recognizing-a-topic-fork-extension)
   should return `matched`, `alpha` and `42` for the example URL. A match
   verifies only the rule. It does not check feed coverage or network access.
3. On an isolated session with a trusted test topic, uncheck **Start when
   added** and enable automatic updates. Keep the dialog open until the
   torrent appears. Check the subscription in **Inspector → Info** after
   reloading. A paused add can still fetch metadata from peers.
4. To test publication, start a synthetic torrent, wait for seeding and
   publish a compatible revision. Look for `Updated` and the backup folder
   in worker logs. The [isolated suite](#isolated-tests) exercises this flow.

The optional `--once` flag runs a full poll and exits. It can recover a
transaction, expire backups and replace torrents. Use it only with the
continuous worker stopped. URL requests submitted after it exits must
wait for the next run.

## Subscription status

The transfer list and Inspector show the provider, topic number and latest worker result. The checkbox controls enrollment independently.

| Display | RPC `torrent_get` field `topic_status` | Meaning |
| --- | --- | --- |
| Awaiting monitor check | `unknown` | No matching report, or the last check expired after two polling intervals. |
| Awaiting confirmation | `waiting` | The worker has no trusted binding for this hash. |
| Subscription confirmed | `confirmed` | The installed hash is bound to this topic. This does not guarantee a new revision or reachable peers. |
| Update deferred | `held` | The binding exists but the check encountered a problem. See the worker log. |

Unsubscribed torrents return an empty string. The worker atomically publishes a short-lived report under `topic-status/<hash>` in the daemon configuration directory. These reports never authorize updates. The raw label ending in `/pending` remains a stable key in RPC and the label editor. Do not edit it to confirm a subscription.

## Trusted sources

A trusted publisher can atomically replace
`$CONFIG_DIR/topic-inbox/<provider_id>/<topic_id>.torrent`. Match the URL
inside the metadata to a configured rule. A URL subscription needs an inbox entry unless Atom or
an explicit HTTPS source order enables worker resolution. A local file with a unique hint can start without
one. In that case the worker must observe its exact hash from a trusted source before
accepting a newer version. A missing historical hash leaves it pending.
There is no dependency on a database dump.

Optionally add a `sources` object to the worker settings. Each configured
provider must serve the complete current .torrent at a trusted HTTPS prefix
followed by the decimal topic ID. This is a by-ID resolver contract. No HTML
scraping or provider API is assumed.

```json
{
  "sources": {
    "alpha": {
      "url_prefix": "https://resolver.example/download?id=",
      "proxy": "http://proxy.example:3128",
      "token_env": "TR_TOPIC_SOURCE_ALPHA"
    }
  }
}
```

For private endpoints, set the environment variable named by `token_env`
on the worker. Its name must start with `TR_TOPIC_SOURCE_`. The Web UI
does not collect forum credentials or reuse browser sessions. RPC credentials
are separate from provider credentials.

Without a global `routes` block, each feed provider and resolver needs
its own `proxy` field. Supply an HTTP proxy with CONNECT support or set
`proxy` to JSON null for a direct route. Omit `token_env` for public endpoints. Other endpoints receive
the named bearer token over TLS. Redirects and proxy fallback are disabled.
An unavailable endpoint falls through to the next enabled source. Only use publishers
authorized to select the payload. Matching a metadata comment alone gives
no assurance of provenance. The source proxy covers metadata only.

### Source order and fallback

Use `source_order` in `topic-worker.json` to choose metadata sources per
provider. The first entry is primary. Remaining entries are fallbacks,
in order. Restart the worker after changing the file. The separate
[`routes` settings](#separate-metadata-and-payload-routes) control how
each source connects.

```json
{
  "source_order": {
    "alpha": ["magnet", "inbox", "https"]
  }
}
```

| Example for `alpha` | Behavior |
| --- | --- |
| `["magnet"]` | Discover the hash through Atom and request metadata from peers. |
| `["inbox"]` | Use only the trusted local file. No feed, resolver or discovery swarm. |
| `["https"]` | Request the file by topic ID, including on URL add. No feed is needed. |
| `["inbox", "https"]` | Prefer the local file. Try HTTPS if the file is absent or invalid. |
| `["https", "inbox"]` | Prefer HTTPS. Use the local file if the resolver fails. |
| `["https", "magnet", "inbox"]` | Try HTTPS, then peer metadata, then the trusted local file. |

You can use any of the 15 combinations and orderings. Omitted sources are disabled
for that provider, even if configured elsewhere. The worker rejects empty
lists, duplicate or unknown sources and missing provider rules. Include
`atom.alpha` for `magnet` and `sources.alpha` for `https`. When removing a
source from the complete example, remove its name from the list as well.

- When `magnet` is enabled, Atom polling runs independently of the order.
  A fresh unambiguous hash constrains **every** source, including those
  before magnet. The order controls metadata retrieval. An installed match
  needs no retrieval. Without `magnet`, that provider's feeds are not polled.
- A missing, failed, ineligible or cooling-down source lets the worker try
  the next one. Cached metadata is checked at its own source's position.
  A valid result ends the search, even if unchanged. For example, an
  unchanged inbox placed first without Atom can mask a newer HTTPS revision.
  Put the authoritative publisher first.
- Conflicting fresh Atom hashes hold the update. During a feed gap an
  installed Atom subscription cannot change hashes from an old inbox alone.
  HTTPS can independently supply the revision if enabled. A private installed
  torrent skips magnet. A failed transfer or unsafe layout follows the
  normal recovery rules and cannot trigger publication from another source.
- For providers without an explicit order, the original behavior applies.
  A pinned revision uses a matching inbox first, then magnet and HTTPS.
  Without a pin, a configured HTTPS resolver has priority for updates.
  One-time URL adds use only the inbox and require it to be enabled.

### Optional Atom discovery

For a public provider, merge these keys into `topic-worker.json`. Use the
same provider ID as in `topic-providers.json`. Restart the worker and daemon
after changing settings. Install `topic_feed.py` next to `worker.py`.

```json
{
  "request_seconds": 2,
  "max_backoff_seconds": 86400,
  "atom": {
    "alpha": {
      "feeds": ["https://feed.example/section.atom"],
      "proxy": "http://proxy.example:3128",
      "trackers": ["https://tracker.example/announce"],
      "timeout_seconds": 45,
      "max_age_seconds": 172800,
      "request_ttl_seconds": 300,
      "dht": false,
      "pex": false
    }
  }
}
```

- Configure 1–64 trusted HTTPS feeds per provider. The worker polls them
  every `poll_seconds` and shares one SQLite index across subscriptions.
  Only covered topics can be discovered. No section selection is required
  when the topic is in the index. The HTTPS route, optional `token_env`
  and optional `user_agent` are per provider. Feed requests accept at most
  2 MiB. The UTF-8 XML decoder runs in a separate Python process with a
  timeout and no inherited environment. It rejects DTDs. It has no OS sandbox.
- Each Atom entry needs a unique alternate topic URL matching a configured
  prefix and a magnet enclosure with one 40-digit hexadecimal BTIH. Use
  timezone-aware Atom `updated` values. Entry dates order revisions. The
  worker rejects feeds older than `max_age_seconds`. Each accepted
  observation expires that many seconds after retrieval. A feed already near
  the age limit can therefore supply a revision for almost twice that limit
  from its publication date. Conflicting hashes at the latest timestamp
  hold the topic.
- A fresh observation pins the hash. An installed match confirms the binding
  without contacting the swarm. Otherwise the worker tries the enabled
  sources in the [configured order](#source-order-and-fallback).
  All candidates must match the topic and pinned hash.
- Without fresh Atom evidence a configured HTTPS resolver can independently
  supply a new hash for that topic. Without a resolver the inbox can supply
  a new subscription, but an installed Atom subscription waits for fresh
  feed evidence before changing hashes. Network results never overwrite the
  administrator's inbox.
- Magnet discovery uses only the exact intersection of enclosure trackers
  and `trackers`. All other magnet parameters are discarded. Configure public
  trackers only. The worker uses the same supervised Transmission binary for
  metadata and staging. Its metadata-only mode checks BEP 9 data and stops
  before payload transfer. Existing private torrents skip magnet. New hashes
  can disclose swarm interest before the private flag is known. Enable this
  only for trusted public feeds. DHT and PEX default to off.
- URL subscriptions wait for the worker. The Web UI retries every
  `request_seconds` until `request_ttl_seconds` expires. Only the client can
  finish the add. Closing the dialog stops retries, though metadata discovery
  may finish. A long staging operation can delay requests. Failed sources
  back off exponentially up to `max_backoff_seconds`. Keep the index, cache
  and request directory private. Monitor disk usage as subscriptions grow.

### Timing and limits

| Setting | Meaning |
| --- | --- |
| `poll_seconds` | Delay after a full poll, in seconds. One busy staging job can extend the interval. |
| `request_seconds` | URL request check and client retry interval, default 2 seconds when URL resolution is enabled. |
| `request_ttl_seconds` | URL request lifetime, default 300 seconds. Set inside `atom.<id>` when magnet is enabled or at the top level for explicit HTTPS resolution without magnet. Must exceed `request_seconds`. |
| `atom.<id>.timeout_seconds` | Wait for magnet metadata, in seconds. Allow extra time in the URL request lifetime for HTTPS fallback. |
| `timeout_seconds` | Timeout for individual transfer and verification waits. A fenced recheck can take longer. |
| `max_backoff_seconds` | Cap for exponential retry delays, default 86400 seconds. |
| `limit_kbps` | Transmission helper download speed limit in kB/s. |
| `max_download_bytes` | Per-update payload budget. Include [pieces shared with old files](../../docs/topic-subscriptions.md#what-transmission-downloads). |
| `max_backups`, `retention_seconds` | Staging stops at the backup limit. Automatic backup deletion is disabled by default. See [recovery](#publication-and-recovery). |

Use positive integers for these settings, except that `retention_seconds`
can be zero. Restart the worker after changing its configuration. Restart
the daemon as well if provider rules or managed-session settings change.

### Separate metadata and payload routes

Merge the following optional settings into `topic-worker.json` and restart
the worker. Replace the example addresses with local deployment values.

```json
{
  "routes": {
    "atom": "proxy",
    "resolver": "proxy",
    "magnet": "proxy",
    "payload": "direct"
  },
  "proxy_url": "http://proxy.example:3128",
  "proxy_bind": {
    "bind_ipv4": "192.0.2.10",
    "bind_ipv6": "2001:db8::10"
  }
}
```

Each route accepts `direct` or `proxy`. Specify all four when enabling
`routes`. The worker rejects unknown keys, missing routes and invalid modes.

| Route | Traffic |
| --- | --- |
| `atom` | HTTPS feed requests |
| `resolver` | HTTPS requests for a complete torrent by topic ID |
| `magnet` | Metadata-only helper, including discovery trackers and peers |
| `payload` | Staging helper, including trackers, web seeds and piece transfers |

- Any `proxy` route requires `proxy_url`, an HTTP proxy with CONNECT support.
  Atom and resolver requests use that proxy or open a direct TLS connection
  according to their respective settings. A proxy error never switches that
  request to direct. Each fallback source follows its own route.
- For either helper, `direct` disables the native HTTP proxy and uses the
  top-level `bind_ipv4` and `bind_ipv6`. The `proxy` mode sets Transmission's
  HTTP(S) proxy and requires both non-wildcard local addresses in `proxy_bind`.
  Explicit routes override inherited proxy and proxy bypass variables.
- **Peer and UDP traffic needs a transparent proxy.** Transmission's HTTP
  proxy covers HTTP(S) trackers and web seeds. For peers, UDP trackers and DHT,
  configure host or container policy to route the `proxy_bind` addresses
  through a transparent proxy and block direct egress from those addresses.
  Binding alone cannot enforce that policy. Verify DNS, IPv4 and IPv6 routes
  before deployment. For direct payloads keep the default network direct.
- This setting controls only the worker. Initial downloads and seeding on the
  managed daemon keep its existing network settings. Without `routes`, the
  existing per-provider `proxy` and optional `magnet_bind` settings still
  apply. With `routes`, the choices above take precedence for all providers.

For an HTTP proxy without transparent peer routing, set `atom` and
`resolver` to `proxy`, set `magnet` and `payload` to `direct` and omit
`proxy_bind`. This exposes magnet discovery to the direct network.
To keep metadata on the proxy network and content direct, use the complete
example with separate local addresses for the two routes.

Verify the split in an isolated deployment. Check proxy logs for feed
and resolver requests. Check the network policy counters for metadata
peers when adding a new, uncached topic on pause. Then trigger a synthetic
update and verify that the staging helper transfers pieces via the direct
network. Check the managed daemon separately for initial downloads and
seeding. The local test suite cannot establish a deployment's VPN route.

## Troubleshooting

| Symptom or worker message | What to check |
| --- | --- |
| Checkbox missing or disabled | Use matching fork builds. Check provider rules, the worker config file and `session_get.topic_updates`. In Inspector select exactly one torrent and wait for metadata. |
| `No unique configured topic found` | Try [linking the installed torrent](#link-an-existing-torrent). Check the full URL against the configured prefix and decimal ID. For a file, check the [supported metadata fields](../../docs/topic-subscriptions.md#configuring-the-offline-preview). |
| `Waiting for topic metadata…` | Check the running worker, feed coverage, tracker intersection, proxy and resolver logs. Retry after the timeout. A cancelled request cannot add a torrent by itself. |
| Checked, but waiting for confirmation | A subscription can be pending. If the feed already moved to a newer hash, the worker needs proof of the installed hash, for example a trusted inbox copy of that revision. |
| `conflicting Atom hashes` | Two fresh entries disagree at the newest timestamp. Wait for a corrected feed or expiry. The resolver cannot override this conflict. |
| `manual review or additional download budget required` | Check the layout and estimated bytes with [update preview](../../docs/rpc-spec.md#38-previewing-an-updated-torrent-fork-extension). Renames and changed retained data need manual review. |
| `backup limit reached` | Inspect retained backups and retention settings before freeing space. Preserve any active journal and staging trees. |
| RPC writes stay blocked after a crash | Follow [publication and recovery](#publication-and-recovery). Keep the original configuration and both directory trees. |

## Publication and recovery

The following describes staged mode. For native recovery see [Update mode](#update-mode).

- Only complete, actively seeding v1 directory torrents with all files wanted,
  normal file priorities and a unique directory are eligible. Added files must
  preserve all old paths, lengths and contents. Tracker and web seed lists must
  remain unchanged. No renames, shared directories, symlinks or hardlinks.
- Private staging requires space for another full copy. The helper uses native
  Transmission verification and transfers with its own speed limit, no scripts,
  DHT, PEX, LPD or port forwarding. The payload budget is checked before and
  during transfer. It is not a wire-level quota. Failed candidates back off
  exponentially. A foreground helper is supervised through a pipe so that it
  terminates if the worker dies.
- The worker serializes transactions using SQLite and a process lock. During
  publication, mutating RPC requests are fenced for the session. Reads remain
  available. The worker stops the original, exchanges the directories, checks
  the new torrent and persists its metadata and resume state before detaching
  the old entry. The old entry remains registered until this durable decision.
  Replacing a torrent changes its ID and resets lifetime statistics.
- Restart the same worker and daemon to recover. Before the verified decision
  the worker restores the original. Afterwards it finishes the update. The
  worker first reserves RPC writes while the daemon retains control of the
  pause state. Only after a second eligibility check does the lock identify
  the two hashes to pause on startup. If a crash leaves a new torrent without
  resume labels, rollback checks the journal, lock, directory identities and
  exact stored metainfo before detaching it without deleting local files.
  If ownership or identity is unclear, stop both services and preserve the
  configuration, journal, fence and both directories for investigation.
  Never remove the fence to force progress. A blocked recovery can keep
  session writes unavailable. Power-loss behavior has not been validated.
- Moving or removing the original before publication cancels the update.
  The worker leaves ambiguous staging directories in place, logs their names
  and records them in the SQLite `held` table. They consume disk space until
  manually inspected and removed. They do not count toward `max_backups` or
  expire automatically. Other subscriptions continue polling.
- Successful backups remain under `.topic-*/` in the managed directory.
  The default retention of zero disables automatic deletion. A positive
  `retention_seconds` explicitly permits deleting unchanged recorded backups
  after expiry. At `max_backups` the worker pauses new staging until space is
  released. Keep an independent backup of important data.

## Isolated tests

```sh
TR_TEST_DAEMON="$PWD/build/daemon/transmission-daemon" python3 -B extras/topic-updates/test_worker.py -v
```

The suite uses ephemeral configuration directories, a local web seed,
synthetic private metadata and loopback RPC. No existing daemon is required.
