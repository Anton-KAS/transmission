# Architecture decision for topic updates

Proposed for #6. Draft #9 includes read-only previews and an [experimental local worker](../extras/topic-updates/README.md) for an exclusively managed session. This review compares code and published behavior. The recovery experiments used an isolated prototype.

The worker now indexes configured Atom feeds and reuses Transmission’s
magnet exchange, metadata validation and supervised staging process.
A fresh feed selects the expected hash. Local metadata, magnet and HTTPS
supply candidates in that order. The separate XML process is a first step
toward the sandboxing described below.

## Native download and verification

The preview uses Transmission’s file-to-piece map to estimate the bytes in
pieces affected by additions. The normal recheck and the strict validation
of independent readers share a single piece hashing loop in `tr_verify_worker`.
A recheck records each result and continues past missing files. Strict
validation stops on the first failure and reports cancellation separately.

For automatic updates, the coordinator must isolate the candidate and suppress
publication and user scripts until commit. Run a full native recheck there.
Use Transmission’s completion state, piece picker, transfer queues, limits
and retry behavior to fetch missing data. Keep the existing torrent intact.
The coordinator must never request individual ranges or maintain a second
completion bitmap. The experimental worker runs a private staging daemon and fences RPC writes
during publication. This deployment depends on a dedicated, single-writer
directory, trusted RPC clients and controlled sources. General-purpose use
still needs engine-level coordination with every possible writer.

## Alternatives

| Design | Operation with browser closed | Failure boundary | Decision |
| --- | --- | --- | --- |
| External scheduler using existing RPC | Yes | Can add, stop or remove, but cannot fence an active writer or run before session autostart | Allow discovery integrations only |
| Site-specific clients in libtransmission | Yes | A provider change can affect the core, and parsing untrusted feeds shares the session process | Keep provider behavior outside the engine |
| Daemon coordinator, replaceable sources, native commit | Yes | Providers can fail independently. Only the engine controls publication and recovery | Preferred |

Bundle the feed adapter as a supervised, unprivileged helper with the daemon. No separate service installation or snapshot is required. Use a private, versioned IPC channel with bounded messages, timeouts and cancellation. The daemon owns the schedule. A dedicated background transport enforces administrator policy and gives each response a request ID, provider generation and digest. Only that transport can fetch provider data. Feed and archive parsing run in the helper. Send bounded bytes or a read-only input handle. Deny the helper network access, download-directory access, RPC credentials and arbitrary commands. Spawning a child alone does not enforce isolation. Enforce file and network restrictions through OS isolation. A dedicated account alone cannot enforce routing. If the boundary cannot be enforced, disable that adapter and retain offline preview. A helper outage affects discovery only.

## Lessons from other implementations

| Reference | Adopt | Constraint |
| --- | --- | --- |
| [Upstream #911](https://github.com/transmission/transmission/issues/911#issuecomment-497490357), [#718](https://github.com/transmission/transmission/issues/718#issuecomment-431760086), [#4562](https://github.com/transmission/transmission/issues/4562#issuecomment-1374947971) | Separate subscription logic from generally useful file reuse | Upstream expressed interest in reviewing reuse. This does not imply acceptance of a subscription feature. |
| [FlexGet RSS](https://github.com/Flexget/Flexget/blob/faae2637f1300583e7bf0b8cb28a559d7a30aa82/flexget/plugins/input/rss.py#L263-L350) | Per-source conditional requests and invalidation on configuration changes | A 304 cannot establish that an absent topic is current. Commit validators with parsed observations. |
| [Marauder](https://marauder.cc/trackers/rutracker/) and [torrt](https://github.com/idlesign/torrt/blob/fb3a210934257199ebb7a501af7608e64f795343/src/torrt/toolbox.py#L425-L529) | Track one topic over time, cache lookups, compare hashes | Page access can fail. The direct torrt path can remove the old entry after add without waiting for full payload verification. |
| [torrt pending magnets](https://github.com/idlesign/torrt/blob/fb3a210934257199ebb7a501af7608e64f795343/src/torrt/incomplete.py#L247-L320) and [emupdate](https://mdevaev.github.io/emonoda/emupdate/) | Persist pending work, old metainfo and selection intent | Metadata readiness and a backup torrent alone cannot prove data integrity. |
| [cross-seed partial matching](https://www.cross-seed.org/docs/tutorials/partial-matching) | Recheck and enforce download budgets before resuming | Separate expected new content from boundary overhead. Never share writable inodes with a candidate. |
| [Upstream PR #7373](https://github.com/transmission/transmission/pull/7373/files) at `93b8f7c` | Detect path conflicts before writes and protect shared files from deletion | Both calls to `calculateFileHash` can read the same physical path. Matching disk reads cannot prove the candidate expects those bytes. |
| [Upstream PR #8875](https://github.com/transmission/transmission/pull/8875/files) at `fad3c93` | Queue blocking work and return completion to the session thread | The move worker drops queued jobs on shutdown. Recover subscriptions from durable intent, independent of in-memory queue order. |

## Gaps in our draft

- [Topic recognition](../libtransmission/topic-discovery.cc) accepts literal HTTPS prefixes and decimal IDs. Keep this deterministic parser as one versioned rule type. Treat extracted links as hints. A different source format needs a separate tested parser.
- [Update verification](../libtransmission/torrent-update.cc) currently recomputes a path-only plan. Add a validated, one-to-one mapping for renamed files before claiming rename support. Retain the conservative preview for callers without byte evidence.
- [Normal torrent initialization](../libtransmission/torrent.cc) can run an added script and take a seed shortcut. Verification completion can rename files. Use an isolated candidate lifecycle without public registration, hooks or unsolicited tracker traffic. A paused add alone is insufficient.
- [Daemon startup](../daemon/daemon.cc) loads existing torrents and enables other mutation paths. Install a recovery fence before RPC writes, watch-directory imports and autostart for affected paths. If ownership cannot be reconstructed, protect the affected paths until reconciled.

## Decision rules

1. **Keep identity stable.** A subscription has a durable ID and a unique provider/topic pair. A section is a routing hint. A torrent hash denotes one revision. Bump a generation on removal, user edits and provider changes. Recheck it before accepting any asynchronous result, including after restart. A disabled or missing provider must not rebind the topic to a provider with the same name.
2. **Discover without a mandatory database download.** Share feed requests across subscriptions. Keep separate feed and optional snapshot generations. If history has a gap, try a configured trusted lookup by ID, then await future observations with a visible reason. Never require section selection. A local file still downloads normally. A URL may remain unresolved indefinitely. Never treat a missing row as a deletion.
3. **Bound trust.** Accept only typed observations for an outstanding request with source identity, generation, topic, revision, timestamps and optional bounded metainfo. Discard arbitrary returned URLs. A recognition prefix is never a network endpoint. Apply network policy independently to every request, including redirects and remote DNS. Reject credentials, local destinations and unexpected trackers or web seeds. Require explicit permission before swarm contact. Recompute the candidate hash. Treat the helper, metadata and source as untrusted even after a successful fetch.
4. **Do not oscillate.** Persist accepted revision history. Repeated observations of the installed hash are no-ops. Never auto-replay a superseded revision. Hold divergent fresh hashes without trustworthy ordering. A snapshot cannot override a feed or establish trust. A new hash alone cannot authorize replacement. Require a verified binding and a trusted update source, or explicit approval. Start with append-only updates that preserve every retained byte.
   For unsigned feeds, the administrator can explicitly trust a configured source and the user must opt into that subscription. A small independent validator must check the topic and hash together within the same entry of the authenticated response, using a supported strict format. Reject duplicate or ambiguous fields. Never trust a parser-supplied digest as proof of that relationship. A signed provider assertion or an independent trusted by-ID response can also establish the binding. When the evidence is insufficient, continue monitoring and hold publication. A compromised trusted publisher remains a risk even when the feed is authentic.
5. **Protect the user's directory.** Authorize a single writer per subscription and overlapping path set, including aliases. Use pinned directory and file handles, check identity and mutation at commit, and require exclusive control of the published tree. Hold ambiguous case, normalization, symlink or hardlink collisions and external writers. Cap new payload, extra boundary traffic, retries and staging space independently. On insufficient capacity stop before touching the original.
6. **Keep the commit short.** Copy, hash and verify in cancellable background jobs. Return a result by stable ID and generation. Never wait for a long copy on the session thread. Before publication persist and flush intent and the verified manifest. Use an atomic directory exchange only on a tested filesystem with a stable visible path. Preserve the old directory through the rollback window. No safe exchange means preview and monitoring remain available, with publication on hold. Do not silently substitute two renames.
7. **Recover deterministically.** Before exchange, cancellation leaves the old version active. After exchange, reconcile from the verified published identity and durable intent before processing queued user operations. Never run two writers. Both directories normally exist after exchange. Hold both paths if their identities conflict with the journal or the published version cannot be established. Do not infer success from RPC or issue a second blind exchange. See the [recovery matrix](topic-subscriptions.md#recovery-checkpoints).

## Implementation and test order

- Build the offline observation reducer first. Replay duplicated, late and contradictory updates, moves, missing snapshots, a revived old hash and cancellation during lookup. Assert no data-plane action from a hint alone.
- Add the restricted parser, scheduler and transport with mock sources. Exercise process death, invalid IPC, forged topic/hash associations, XML limits, proxy outages, stale validators and interrupted snapshot promotion. Verify zero direct fallback requests.
- Implement a recovery fence and isolated candidate lifecycle before enabling any background writes. Exercise mutation between verification and exchange, concurrent rename or removal, insufficient capacity, permission failures and interrupted recovery on every supported filesystem.
- Connect the Web UI to the same daemon operations and typed reasons. Expose separate discovery, verification and publication capabilities. Leave automatic publication disabled until all applicable gates pass.
