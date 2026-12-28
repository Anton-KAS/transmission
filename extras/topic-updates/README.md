# Topic update worker

Experimental companion for this fork's daemon and Web UI. Use a separate,
single-writer session on a private local filesystem. Do not enable it on a
shared downloads tree. Administrators control the configuration, metadata
inbox, network route and RPC clients. The worker can replace directories and
remove obsolete torrent entries. It never requests deletion of payload data
through RPC.

## Setup

1. Build the daemon and Web UI from the same commit. Use Python 3.11 or newer
   on macOS or Linux with atomic directory exchange support. The daemon must
   listen on loopback at the configured RPC port with the default RPC path.
   Keep the configuration and download directories separate. Disable scripts,
   the incomplete directory and watch directory. The daemon suppresses the
   watch directory when the worker configuration is present.
2. Install [topic-providers.json](../../docs/topic-subscriptions.md#configuring-the-offline-preview)
   and the following `topic-worker.json` in the daemon configuration directory.
   Replace all example values. Only the daemon user and administrator should
   have access to configuration, journals and backup directories.

```json
{
  "daemon": "/example/bin/transmission-daemon",
  "download_dir": "/example/downloads",
  "rpc_port": 9091,
  "peer_port": 51414,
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
5. Start the torrent when ready. A paused or incomplete subscription waits until it is actively
   seeding. Closing the browser
   has no effect on polling. Inspect worker logs for held updates.

## Trusted sources

A trusted publisher can atomically replace
`$CONFIG_DIR/topic-inbox/<provider_id>/<topic_id>.torrent`. Match the URL
inside the metadata to a configured rule. Without Atom, a topic URL requires
an existing inbox entry. A local file with a unique hint can start without one. In that
case the worker must observe its exact hash from a trusted source before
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

The proxy must support CONNECT. Set `proxy` to JSON null only for an explicitly
direct route. Omit `token_env` for public endpoints. Other endpoints receive
the named bearer token over TLS. Redirects and proxy fallback are disabled.
An unavailable endpoint holds the update. Only use publishers
authorized to select the payload. Matching a metadata comment alone gives
no assurance of provenance. The source proxy covers metadata only.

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
  without contacting the swarm. Otherwise the worker checks the trusted inbox
  and verified cache, then tries magnet, then the optional HTTPS resolver.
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

## Publication and recovery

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
