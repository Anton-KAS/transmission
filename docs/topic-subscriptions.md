# Follow updates to a torrent topic

Tracking issue #6. PR #9 introduced offline preview and an experimental
opt-in [worker and Web UI](../extras/topic-updates/README.md) for a dedicated
daemon. The worker supports trusted local metadata, configured Atom feeds,
native magnet metadata discovery and an optional HTTPS resolver. The [update mode](../extras/topic-updates/README.md#update-mode) selects native in-place downloads or staged directory exchange.
See the linked setup guide for the implemented scope and deployment limits.
The architecture and user experience below describe the longer-term design.

## What Transmission downloads

The preview reports new file sizes separately from the estimated download.
For example, with 16 KiB pieces, adding a 25,304-byte episode after two
36,500-byte episodes needs 32,768 bytes when starting from verified copies.
The first shared piece contains 7,464 bytes of the previous episode.
With two 32,768-byte episodes the addition starts on a piece boundary and
only 25,304 bytes are needed. Both cases were tested with an isolated daemon
and a local web seed. The preview itself performs no transfers.

## Target architecture

See the [comparison and design decision](topic-update-architecture.md) for alternatives, upstream references, failure boundaries and release gates.

- The daemon owns scheduling, subscription state, trust decisions and recovery. The Web UI stays a client.
- A background transport enforces provider and proxy policy. A bundled offline helper parses untrusted data without access to torrents or user files. Independently validate the topic and hash against trusted evidence. Feeds work without a snapshot. A snapshot may assist discovery only.
- The engine alone controls file reuse, verification, publication and rollback. Separate monitoring support from publication support on each platform.

## Target user experience

Paste a topic link or select a torrent in Add. Show the provider, topic, destination, start option and an unchecked **Download updates automatically** box per eligible item. Support one-time adds. Never ask for a forum ID. An unknown link remains pending until resolved, with an explicit reason and cancellation. Retry on new feed generations and manual check. Offer to supply a matching file without losing the subscription. Some topics may never appear. A file can start immediately. Preserve a requested subscription even when discovery is pending. Allow binding, checking, pausing and removing a subscription from the inspector without deleting data. Never match by title.

## Configuring the offline preview

Create `topic-providers.json` in the session configuration directory and restart the daemon. The file is optional. Manage it outside RPC, restrict writes to the administrator and keep the configuration directory separate from download destinations. Do not include passwords, tokens or private URLs. RPC callers can learn configured provider IDs and recognized topic IDs. No feed or dump is needed for [topic preview](rpc-spec.md#39-recognizing-a-topic-fork-extension).

```json
{
  "version": 1,
  "providers": [
    {
      "provider_id": "alpha",
      "topic_prefix": "https://forum.example/topics?id="
    }
  ]
}
```

- Limit the file to 64 KiB and 64 rules. Use unique IDs and prefixes. A missing file or an empty list disables discovery. Invalid rules disable the rule set to prevent partial matches. Version 1 accepts only the fields above.
- IDs and query keys use 1–64 ASCII letters, digits, underscores or hyphens. Prefixes use up to 2048 bytes, lowercase HTTPS host labels, a literal ASCII path and a single query key followed by `=`. Omit ports, user information, dot segments, escapes, fragments and extra parameters.
- Match the whole input, byte for byte. The suffix must be a positive decimal integer up to 9223372036854775807 without leading zeros. Preserve it as a string in RPC.
- For a file, inspect root `comment` and `publisher-url`, and `info.publisher-url`, including the respective `.utf-8` variants. Each field must contain the entire URL. Ignore long free text over 4096 bytes. Reject more than six collected fields. Normal file imports are unaffected.

## Delivery order

1. **Read-only discovery and preview.** Add a separate `torrent_topic_preview` RPC for Add. Load admin-owned rules at session startup. Match exact HTTPS origin, path and topic parameter. Extract a positive decimal ID from the full URL, a comment or a publisher URL, including UTF-8 variants and publisher URLs inside info. Hold ambiguous inputs. No operator settings means disabled. Return only provider ID, topic ID and status. Keep structural preview separate from byte verification.
2. **Feed-first index.** Test the offline reducer against duplicate, conflicting and superseded observations before adding network I/O. Apply the transport rules below before the first network request. Pin validated addresses or enforce equivalent policy at the trusted remote resolver. When a proxy is mandatory require remote DNS and fail closed. Use a provider-scoped SQLite index with stable topic keys, many forum observations per topic, timestamps, provenance and separate installed, observed and committed hashes. Support a cold start with feeds alone. Poll configured general and section Atom feeds, coalesce requests and track moves across sections. Treat missing entries as unknown. Validate topic links and magnet hashes, reject conflicting observations, disable XML external entities and bound parsing. Keep ETag and Last-Modified with the corresponding committed rows. Detect gaps after outages and stale caches. Retry with jitter, backoff and Retry-After. Persist pending subscriptions across restart. Configure endpoints, limits, polling and proxy policy outside the repo.
3. **Optional snapshot adapter.** This can ship independently after feed-only monitoring. No required dump, vendor, account or manual forum selection. Allow disabled, local and configured remote snapshots. Use a snapshot for discovery and backfill only. Never authorize replacement from a dump alone. Maintain independent feed and snapshot generations. Validate schema, freshness, provider, integrity, row uniqueness, counts and resource limits before atomic promotion. Reject unsafe archive paths, links, huge expansion, malformed rows and downgrades. Never run supplied code or open untrusted DB files directly. Keep last good data on failure. A checksum supplied by the same host cannot authenticate the publisher. Support independent trust anchors.
4. **Transport, subscriptions and UI.** Build outgoing requests only from admin templates. Enforce TLS, allowlists, DNS and redirect checks, no ambient cookies or direct fallback when proxy is required. Keep secrets out of settings, logs and RPC responses. Public feeds need no login. Initial delivery uses public feeds. Keep any credentials in deployment-managed secrets until admin authorization and secure transport exist. Later support sign-in on first add and reuse scoped sessions. Require explicit consent before any swarm or DHT contact. Isolate magnet metadata retrieval, validate the computed hash and review changes to trackers and web seeds. Treat file hints as untrusted. Bind only on an exact installed hash observed for this topic from a trusted source. Require an explicit provider trust policy for automatic updates, independent confirmation or manual approval otherwise. Hold unexpected sources, tracker changes and stale or conflicting evidence. Invalidate stale jobs on edits and removal.
5. **Isolated staging.** Start with complete v1 torrents. Preflight permissions, free space, symlinks, path collisions, incomplete files and ownership of the entire directory. Hold shared roots, unrelated files, unsupported layouts and ambiguous mappings. Validate an explicit one-to-one mapping independently of path-only preview. Match renamed files by unique internal piece evidence at candidate offsets, then verify every retained byte including shared boundaries against the staged candidate. Stage privately on the same filesystem. Try reflink and fall back to independent copies after checking capacity. Avoid writable hardlinks. Never expose a normal live candidate during verification. Preserve selections, limits, labels, queue and paused intent. Monitor stalled progress even when RPC reports no error.
6. **Commit and recovery.** Serialize per subscription and destination, exclude conflicting user operations and recheck generation, hashes, paths and policy. Quiesce writers and persist metainfo, resume data, intent and directory identities before publication. Reverify staged bytes on disk. Flush files and directories. Use a single atomic directory exchange where supported. Hold when safe publication is unavailable. Journal each phase in durable SQLite. Recover before autostart, reconcile the actual directory identities with the journal and RPC by hash, restore paths without moving data and reverify. Roll back before exchange or finish forward after verified exchange. Hold uncertain states with both copies intact. Use the journal for original intent and expected identities, and verified contents at the published path to determine whether the exchange took effect. RPC and resume data can be stale. Retain the previous copy for a configured rollback window. Only remove known owned data after durable commit and retention expiry. No cross-system transaction is assumed.

## Recovery checkpoints

Use a durable transaction ID and stable subscription ID. Associate each with expected torrent hashes, provider generation, original file selection and both directory identities. Keep the candidate private until verification. A successful RPC reply alone is insufficient proof of a durable write.

| Interruption | Recovery action |
| --- | --- |
| Journal insert interrupted | Ignore uncommitted state. Preserve any unidentified directory for inspection. |
| Prepared, original still published | Verify original and restore its settings and pause state. |
| Exchanged, RPC still references old paths | Keep both paused, identify the published version and restore paths without moving data. |
| New path registered, both entries present | Verify on-disk bytes and persist new resume data before detaching the old entry. |
| Old entry detached before journal commit | Reconcile by hash and verified directory identity, then finish the binding. |
| Committed, backup present | Honor retention. Retry cleanup only for the recorded backup. |
| Cleanup finished | Replaying recovery must leave one binding and unchanged data. |

Test a second interruption during recovery, concurrent unsubscribe, two writers, full disk, unsupported exchange, moved destinations and any discrepancy between recorded and observed state. Pause on ambiguity. A single exchange cannot guarantee a consistent multi-file view for a reader that reopens the path between files.

## Evidence and release gates

Isolated experiments informed this design. They exercised a separate RPC controller. Repeat them against the integrated daemon before enabling updates.

- A community snapshot missed topics and disagreed with feeds on sections and hashes. A finite feed can miss updates. A missing snapshot must not interrupt feed checks.
- A prototype retained the previous index across timeout, invalid schema, duplicate, truncated or stale input and process interruption.
- Renamed, reordered files with shared boundaries reused verified pieces. A boundary can require extra bytes. The tested ext4 volume rejected reflink. Independent copies preserved originals. A failed transfer could leave RPC error zero.
- Two renames exposed a gap. A Linux directory exchange passed 5,000 swaps with a pinned directory reader. Separate path opens can observe different versions. Seven crash states converged after repeated forced restarts. A lost download path required restoration. Power loss and other filesystems remain untested.

Keep general-purpose automatic publication disabled until integrated tests cover feed-only startup, outage and recovery, provider changes, untrusted inputs, race conditions, disk full, rollback, forced termination at each transition, repeated recovery, script suppression and a browser-closed end-to-end update. Use synthetic fixtures in public CI. No live credentials, routes, production paths or provider-specific defaults.
