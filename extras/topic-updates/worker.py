#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
"""Optional local topic coordinator. All piece I/O and transfers use Transmission."""

import argparse
import base64
import contextlib
import ctypes
import fcntl
import hashlib
import http.client
import json
import logging
import os
import re
import secrets
import select
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from urllib.parse import urlencode, urlsplit

logger = logging.getLogger(__name__)
MAX_META = 6 * 1024**2
OPTIONS = [
    "labels",
    "queue_position",
    "bandwidth_priority",
    "peer_limit",
    "download_limit",
    "download_limited",
    "upload_limit",
    "upload_limited",
    "honors_session_limits",
    "seed_idle_limit",
    "seed_idle_mode",
    "seed_ratio_limit",
    "seed_ratio_mode",
    "sequential_download",
    "group",
]
FIELDS = OPTIONS + [
    "hash_string",
    "is_private",
    "download_dir",
    "name",
    "status",
    "files",
    "wanted",
    "priorities",
    "error",
    "error_string",
    "topic_verified",
    "left_until_done",
    "torrent_file",
    "tracker_list",
    "webseeds",
    "downloaded_ever",
]


class Hold(Exception):
    """No automatic decision is safe."""


class VerificationFailed(Hold):
    """Transmission completed a recheck and found missing data."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def encoded(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_META + 1)
    require(0 < len(raw) <= MAX_META, "invalid metadata length")
    return base64.b64encode(raw).decode("ascii")


def connect_proxy(url):
    require(isinstance(url, str) and url, "missing CONNECT proxy")
    proxy = urlsplit(url)
    require(
        proxy.scheme == "http"
        and proxy.hostname
        and proxy.port
        and not proxy.username
        and not proxy.password
        and not proxy.query
        and not proxy.fragment
        and proxy.path in ("", "/"),
        "invalid CONNECT proxy",
    )
    return proxy


def validate_bind(bind, *, allow_wildcard=True):
    require(
        isinstance(bind, dict) and set(bind) == {"bind_ipv4", "bind_ipv6"},
        "expected both helper bind addresses",
    )
    try:
        for key, family in (
            ("bind_ipv4", socket.AF_INET),
            ("bind_ipv6", socket.AF_INET6),
        ):
            packed = socket.inet_pton(family, bind[key])
            require(allow_wildcard or any(packed), "wildcard proxy bind")
    except (TypeError, ValueError, OSError) as exc:
        raise Hold("invalid helper bind address") from exc


def configure_routes(settings):
    """Expand explicit worker routes before creating the index or any helpers."""
    if "routes" not in settings:
        return
    routes = settings["routes"]
    require(
        isinstance(routes, dict)
        and set(routes) == {"atom", "resolver", "magnet", "payload"}
        and all(value in ("direct", "proxy") for value in routes.values()),
        "invalid worker routes",
    )
    if "proxy" in routes.values():
        connect_proxy(settings.get("proxy_url"))
    if routes["magnet"] == "proxy" or routes["payload"] == "proxy":
        # HTTP CONNECT alone cannot carry all native peer and UDP traffic.
        validate_bind(settings.get("proxy_bind"), allow_wildcard=False)
    for group, kind in (("atom", "atom"), ("sources", "resolver")):
        for provider in settings.get(group, {}).values():
            provider["proxy"] = (
                settings["proxy_url"] if routes[kind] == "proxy" else None
            )
            if group == "atom":
                provider.pop("magnet_bind", None)


def fetch_topic(settings, topic):
    return fetch(
        settings, settings["url_prefix"] + topic, "application/x-bittorrent", MAX_META
    )


def fetch(settings, url, accept, limit):
    # Only an administrator can choose the origin and route. No automatic
    # redirects, cookies, proxy discovery or fallback to a direct connection.
    endpoint = urlsplit(url)
    require(
        endpoint.scheme == "https"
        and endpoint.hostname
        and not endpoint.username
        and not endpoint.password
        and not endpoint.fragment,
        "invalid trusted topic endpoint",
    )
    require("proxy" in settings, "explicit topic route required")
    if settings["proxy"] is None:
        conn = http.client.HTTPSConnection(
            endpoint.hostname, endpoint.port or 443, timeout=15
        )
    else:
        proxy = connect_proxy(settings["proxy"])
        conn = http.client.HTTPSConnection(proxy.hostname, proxy.port, timeout=15)
        conn.set_tunnel(endpoint.hostname, endpoint.port or 443)
    path = (endpoint.path or "/") + ("?" + endpoint.query if endpoint.query else "")
    headers = {"Accept": accept}
    if accept == "application/atom+xml":
        headers["User-Agent"] = settings.get("user_agent", "Transmission")
    if name := settings.get("token_env"):
        require(
            name.startswith("TR_TOPIC_SOURCE_") and os.getenv(name),
            "missing source credential",
        )
        headers["Authorization"] = "Bearer " + os.environ[name]
    with contextlib.closing(conn):
        conn.request("GET", path, headers=headers)
        reply = conn.getresponse()
        require(reply.status == 200, "topic source unavailable")
        data = reply.read(limit + 1)
        require(0 < len(data) <= limit, "invalid topic response length")
        return data


class RPC:
    def __init__(self, address, auth=None):
        self.auth = auth
        self.address = address
        self.session = ""
        self.key = None

    def __call__(self, method, **params):
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        if self.key:
            payload["topic_commit"] = self.key
        for _ in range(2):
            headers = {
                "Content-Type": "application/json",
                "X-Transmission-Session-Id": self.session,
            }
            client = http.client.HTTPConnection("127.0.0.1", self.address, timeout=15)
            if self.auth:
                headers["Authorization"] = (
                    "Basic " + base64.b64encode(self.auth.encode()).decode()
                )
            with contextlib.closing(client):
                client.request(
                    "POST", "/transmission/rpc", json.dumps(payload), headers
                )
                reply = client.getresponse()
                if reply.status == 409:
                    self.session = reply.getheader("X-Transmission-Session-Id")
                    continue
                require(reply.status == 200, "RPC unavailable")
                result = json.load(reply)
                require("result" in result, method + " rejected")
                return result["result"]
        raise Hold("RPC session changed")

    def get(self, digest):
        rows = self("torrent_get", ids=[digest], fields=FIELDS)["torrents"]
        return rows[0] if rows else None

    def add(self, meta, directory, digest, labels):
        result = self(
            "torrent_add",
            metainfo=meta,
            download_dir=str(directory),
            paused=True,
            labels=labels,
        )
        require(
            result.get("torrent_added", {}).get("hash_string") == digest,
            "unexpected add result",
        )

    def wait(self, digest, timeout, downloading=False, budget=None):
        deadline = time.monotonic() + timeout
        while True:
            row = self.get(digest)
            require(
                row and row["error"] != 3 and (not downloading or row["error"] == 0),
                "torrent missing or errored",
            )
            if budget is not None:
                require(row["downloaded_ever"] <= budget, "download budget exceeded")
            if (
                downloading
                and not row["left_until_done"]
                and row["status"] not in (1, 2)
            ):
                return row
            if not downloading and row["status"] == 0:
                return row
            # A fenced native verification can outlast the staging deadline.
            # Stay attached through the queue and completion notification.
            if time.monotonic() >= deadline and not (
                self.key and row["status"] in (1, 2)
            ):
                raise Hold("timed out waiting for Transmission")
            time.sleep(0.2)


def supervise(owner, command):
    # EOF also arrives on SIGKILL of the worker. Keep the staging lock until
    # the downloader has actually exited, even if shutdown needs a signal.
    with subprocess.Popen(
        command, pass_fds=(owner,), stdin=subprocess.DEVNULL
    ) as child:
        while child.poll() is None:
            if select.select([sys.stdin], [], [], 0.25)[0]:
                child.terminate()
                try:
                    child.wait(10)
                except subprocess.TimeoutExpired:
                    child.kill()
                return


@contextlib.contextmanager
def isolated(settings, owner, discovery=None):
    # The helper has its own resume store, no scripts and a private RPC password.
    with tempfile.TemporaryDirectory(
        prefix="tr-stage-", dir=Path(owner.name).parent
    ) as name:
        folder = Path(name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            address = sock.getsockname()[1]
        password = secrets.token_hex(32)
        config = {
            "rpc_authentication_required": True,
            "rpc_username": "stage",
            "rpc_password": password,
            "torrent_added_verify_mode": "full",
            "pex_enabled": False,
            "rename_partial_files": False,
            "download_dir": name,
            "speed_limit_down_enabled": True,
            "speed_limit_down": settings["limit_kbps"],
        }
        if discovery:
            config["pex_enabled"] = discovery.get("pex", False)
            config["preallocation"] = 0
            (folder / "topic-metadata.url").write_text(discovery["url"])
            if original := discovery.get("original"):
                (folder / "topic-original.torrent").write_bytes(original)
        bind = discovery.get("magnet_bind", settings) if discovery else settings
        if "routes" in settings:
            route = settings["routes"]["magnet" if discovery else "payload"]
            config["proxy_url"] = settings["proxy_url"] if route == "proxy" else ""
            bind = settings["proxy_bind"] if route == "proxy" else settings
        (folder / "settings.json").write_text(json.dumps(config))
        command = [
            settings["daemon"],
            "-f",
            "-g",
            name,
            "-o" if discovery and discovery.get("dht") else "-O",
            "-Y",
            "-M",
            "-r",
            "127.0.0.1",
            "-p",
            str(address),
            "-P",
            str(settings["peer_port"]),
            "-i",
            bind["bind_ipv4"],
            "-I",
            bind["bind_ipv6"],
        ]
        guardian = [
            sys.executable,
            "-I",
            __file__,
            "--supervise",
            str(owner.fileno()),
            *command,
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith("TR_TOPIC_")}
        if "routes" in settings:
            # libcurl also reads no_proxy and scheme-specific proxy variables.
            env = {k: v for k, v in env.items() if not k.lower().endswith("_proxy")}
        with subprocess.Popen(
            guardian,
            pass_fds=(owner.fileno(),),
            stdin=subprocess.PIPE,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                for _ in range(100):
                    require(process.poll() is None, "staging daemon stopped")
                    rpc = RPC(address, "stage:" + password)
                    try:
                        rpc("session_get")
                        break
                    except ConnectionRefusedError:
                        time.sleep(0.05)
                require(
                    rpc("session_get")["config_dir"] == name, "wrong staging daemon"
                )
                yield rpc
            finally:
                process.stdin.close()
                process.wait()


def identity(path):
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode), "not a private directory")
    return [st.st_dev, st.st_ino]


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
        if sys.platform == "darwin" and stat.S_ISREG(os.fstat(fd).st_mode):
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    finally:
        os.close(fd)


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rc = libc.renamex_np(os.fsencode(a), os.fsencode(b), 2)  # RENAME_SWAP
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rc = libc.renameat2(
            -100, os.fsencode(a), -100, os.fsencode(b), 2
        )  # RENAME_EXCHANGE
    else:
        raise Hold("atomic directory exchange unavailable")
    if rc:
        raise OSError(ctypes.get_errno(), "directory exchange failed")
    sync(a.parent)
    sync(b.parent)


def paths(row):
    root = row["name"]
    result = {}
    for entry in row["files"]:
        parts = entry["name"].split("/")
        require(
            len(parts) > 1
            and parts[0] == root
            and all(x not in ("", ".", "..") for x in parts),
            "unsafe layout",
        )
        result[Path(*parts[1:])] = entry["length"]
    require(result and len(result) == len(row["files"]), "ambiguous layout")
    return result


def inspect(root, expected, flush=False):
    """Reject links, aliases, unexpected files and unowned subdirectories."""
    identity(root)
    directories = {p for name in expected for p in name.parents}
    result = {}

    def failed(error):
        raise error

    for directory, dirs, files in os.walk(root, topdown=False, onerror=failed):
        parent = Path(directory)
        for name in dirs:
            child = parent / name
            require(
                child.relative_to(root) in directories
                and identity(child)[0] == identity(root)[0],
                "unexpected directory",
            )
        for name in files:
            path = parent / name
            rel = path.relative_to(root)
            st = path.lstat()
            require(
                stat.S_ISREG(st.st_mode)
                and st.st_nlink == 1
                and st.st_size == expected.get(rel),
                "unowned or incomplete file",
            )
            result[rel] = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
            if flush:
                sync(path)
        if flush:
            sync(parent)
    require(result.keys() == expected.keys(), "missing file")
    return result


def compare_retained(old, new, files):
    for rel in files:
        with (old / rel).open("rb") as a, (new / rel).open("rb") as b:
            while chunk := a.read(1024**2):
                require(
                    chunk == b.read(len(chunk)), "candidate changed retained content"
                )
            require(not b.read(1), "candidate changed retained length")


def stage(settings, old, plan, meta, directory):
    digest = plan["hash_string"]
    original = Path(old["download_dir"]) / old["name"]
    target = directory / old["name"]
    expected = paths(old)
    require(
        shutil.disk_usage(directory).free > sum(expected.values()) + plan["size_bytes"],
        "insufficient staging space",
    )
    shutil.copytree(original, target, symlinks=True)
    inspect(target, expected)
    with (directory / ".owner").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        new = download(settings, directory, digest, meta, old, plan, owner)
    inspect(target, paths(new), flush=True)
    compare_retained(original, target, expected)
    sync(directory)
    return target, paths(new)


def download(settings, directory, digest, meta, old, plan, owner):
    timeout = settings["timeout_seconds"]
    with isolated(settings, owner) as rpc:
        rpc.add(meta, directory, digest, [])
        new = rpc.wait(digest, timeout)
        require(
            new["tracker_list"] == old["tracker_list"]
            and new["webseeds"] == old["webseeds"],
            "transfer sources changed",
        )
        require(
            new["left_until_done"] == plan["estimated_download_bytes"],
            "unexpected recheck result",
        )
        rpc("torrent_start", ids=[digest])
        rpc.wait(digest, timeout, True, settings["max_download_bytes"])
        rpc("torrent_stop", ids=[digest])
        rpc.wait(digest, timeout)
        rpc("torrent_verify", ids=[digest])
        new = rpc.wait(digest, timeout)
        require(not new["left_until_done"], "staged verification failed")
    return new


def safe_session(rpc, config):
    session = rpc("session_get")
    require(
        Path(session["config_dir"]).resolve() == config
        and session.get("topic_updates"),
        "wrong daemon or topic support disabled",
    )
    require(
        not session["incomplete_dir_enabled"]
        and not any(
            session["script_torrent_" + event + "_enabled"]
            for event in ("added", "done", "done_seeding")
        ),
        "disable scripts and incomplete directories on the managed daemon",
    )


def active_seed(row):
    return (
        row["status"] == 6
        and (
            not row["error"]
            or (
                row["error"] == 2
                and row.get("error_string") == "Torrent not registered"
            )
        )
        and row["left_until_done"] == 0
        and all(row["wanted"])
        and not any(row["priorities"])
    )


def options(row):
    return {key: row[key] for key in OPTIONS}


SOURCE_ERRORS = (
    Hold,
    OSError,
    http.client.HTTPException,
    ValueError,
    subprocess.TimeoutExpired,
)


def publish(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(raw)
    os.replace(tmp.name, path)


def resolve_magnet(settings, feed, url, digest, trackers, original):
    # Rebuild a minimal magnet exclusively from the allowlisted parameters.
    query = urlencode(
        {"xt": "urn:btih:" + digest, "tr": trackers}, doseq=True, safe=":"
    )
    with (
        tempfile.TemporaryDirectory(prefix="tr-metadata-") as tmp,
        (Path(tmp) / ".owner").open("a") as owner,
    ):
        discovery = dict(feed, url=url, original=original)
        with isolated(settings, owner, discovery) as rpc:
            session = rpc("session_get")
            require(session.get("topic_metadata_only"), "incompatible magnet helper")
            folder = Path(session["config_dir"])
            output = folder / "topic-result.torrent"
            result = rpc("torrent_add", filename="magnet:?" + query, paused=False)
            require(
                result["torrent_added"]["hash_string"] == digest,
                "unexpected magnet hash",
            )
            deadline = time.monotonic() + feed["timeout_seconds"]
            while not output.exists():
                require(time.monotonic() < deadline, "magnet timeout")
                time.sleep(0.25)
            return encoded(output)


def retry_schedule(settings, previous, first_delay):
    attempts = min(previous[0] + 1 if previous else 1, 10)
    delay = first_delay * 2 ** (attempts - 1)
    return attempts, min(settings.get("max_backoff_seconds", 86400), delay)


class Sources:
    """One feed index and retry schedule per worker, shared across subscriptions."""

    def __init__(self, monitor):
        self.monitor = monitor
        self.db = monitor.db
        self.config = monitor.config
        self.settings = monitor.settings
        self.orders = self.settings.get("source_order", {})
        require(isinstance(self.orders, dict), "invalid source_order")
        feeds = self.settings.get("atom", {})
        resolvers = self.settings.get("sources", {})
        self.prefixes = {}
        if feeds or self.orders:
            rules = json.loads((self.config / "topic-providers.json").read_text())
            self.prefixes = {
                x["provider_id"]: x["topic_prefix"] for x in rules["providers"]
            }
        for provider, order in self.orders.items():
            require(
                provider in self.prefixes
                and isinstance(order, list)
                and order
                and all(source in ("inbox", "magnet", "https") for source in order)
                and len(set(order)) == len(order)
                and ("magnet" not in order or provider in feeds)
                and (
                    "https" not in order
                    or (
                        provider in resolvers
                        and resolvers[provider].get("url_prefix")
                        and "proxy" in resolvers[provider]
                    )
                ),
                "invalid or unconfigured source_order",
            )
        self.feeds = {
            p: f
            for p, f in feeds.items()
            if p not in self.orders or "magnet" in self.orders[p]
        }
        self.request_ttls = {
            p: f.get("request_ttl_seconds", 300) for p, f in self.feeds.items()
        }
        for provider, order in self.orders.items():
            if "https" in order and provider not in self.feeds:
                self.request_ttls[provider] = self.settings.get(
                    "request_ttl_seconds", 300
                )
        self.request_interval = (
            self.settings.get("request_seconds", 2)
            if self.request_ttls
            else self.settings["poll_seconds"]
        )
        require(
            type(self.request_interval) is int
            and self.request_interval > 0
            and type(self.settings.get("max_backoff_seconds", 86400)) is int
            and self.settings.get("max_backoff_seconds", 86400) > 0,
            "invalid request interval",
        )
        self.base = self.config / "topic-requests"
        for provider, ttl in self.request_ttls.items():
            require(
                provider in self.prefixes
                and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", provider)
                and type(ttl) is int
                and ttl > self.request_interval,
                "invalid topic request settings",
            )
            (self.base / provider).mkdir(parents=True, exist_ok=True)
        self.generation = {}
        self.history_days = self.settings.get("history_days", 365)
        require(
            type(self.history_days) is int and 0 < self.history_days <= 3650,
            "invalid history_days",
        )
        self.dumps = self.settings.get("history_dumps", {})
        require(
            isinstance(self.dumps, dict)
            and all(
                p in self.feeds and isinstance(path, str) and Path(path).is_absolute()
                for p, path in self.dumps.items()
            ),
            "invalid history_dumps",
        )
        self.dump_cache = {}
        self.matches = {}
        self.history_complete = True
        for provider, feed in self.feeds.items():
            require(
                isinstance(feed["feeds"], list)
                and all(isinstance(url, str) for url in feed["feeds"])
                and 0 < len(feed["feeds"]) <= 64
                and isinstance(feed["trackers"], list)
                and feed["trackers"]
                and all(
                    isinstance(t, str)
                    and urlsplit(t).scheme in ("https", "http", "udp")
                    and urlsplit(t).hostname
                    for t in feed["trackers"]
                )
                and all(type(feed.get(k, False)) is bool for k in ("pex", "dht"))
                and all(
                    type(feed[k]) is int and feed[k] > 0
                    for k in ("timeout_seconds", "max_age_seconds")
                ),
                "invalid Atom settings",
            )
            if "magnet_bind" in feed:
                validate_bind(feed["magnet_bind"])
            self.generation[provider] = hashlib.sha256(
                json.dumps([self.prefixes[provider], feed], sort_keys=True).encode()
            ).hexdigest()
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS observation (generation TEXT,topic TEXT,stamp INTEGER,digest TEXT,trackers TEXT,seen REAL,PRIMARY KEY(generation,topic,stamp,digest))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cooldown (source TEXT PRIMARY KEY, attempts INTEGER, due REAL)"
        )

        self.db.execute(
            "CREATE TABLE IF NOT EXISTS history (provider TEXT,prefix TEXT,digest TEXT,topic TEXT,seen REAL,"
            "PRIMARY KEY(provider,prefix,digest,topic))"
        )

    def dump_matches(self, provider, wanted):
        path = Path(self.dumps[provider])

        def identity():
            st = path.lstat()
            require(stat.S_ISREG(st.st_mode), "expected a regular XML snapshot")
            return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

        key = identity()
        previous, covered, hits = self.dump_cache.get(provider, (None, set(), {}))
        if previous != key:
            covered, hits = set(), {}
        missing = wanted - covered
        if missing:
            parsed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("topic_dump.py")),
                    str(path),
                ],
                check=False,
                input=json.dumps(sorted(missing)).encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=600,
                env={},
            )
            require(parsed.returncode == 0, "snapshot parse failed")
            require(identity() == key, "snapshot changed during scan")
            hits.update(json.loads(parsed.stdout))
        self.dump_cache[provider] = (
            key,
            wanted,
            {k: v for k, v in hits.items() if k in wanted},
        )
        return self.dump_cache[provider][2]

    def index_installed(self, rows):
        wanted = {r["hash_string"] for r in rows}
        self.matches = {}
        self.history_complete = True
        for provider in self.feeds:
            prefix = self.prefixes[provider]
            dump = {}
            if provider in self.dumps and wanted:
                try:
                    dump = self.dump_matches(provider, wanted)
                except SOURCE_ERRORS:
                    # Unavailable evidence may have disambiguated another
                    # provider or conflicted with an otherwise unique match.
                    logger.warning(
                        "Automatic linking deferred: unavailable snapshot for %s",
                        provider,
                    )
                    self.history_complete = False
            for digest in wanted:
                topics = self.db.execute(
                    "SELECT topic FROM history WHERE provider=? AND prefix=? AND digest=? LIMIT 2",
                    (provider, prefix, digest),
                )
                ids = {topic for (topic,) in topics}
                ids.update(dump.get(digest, []))
                if ids:
                    self.matches.setdefault(digest, set()).update(
                        (provider, topic) for topic in ids
                    )
        links = self.config / "topic-links"
        for path in links.glob("*"):
            if re.fullmatch("[0-9a-f]{40}", path.name) and (
                not self.history_complete or len(self.matches.get(path.name, ())) != 1
            ):
                path.unlink(missing_ok=True)
        expires = int(time.time()) + 2 * self.settings["poll_seconds"]
        for digest, matches in self.matches.items():
            if self.history_complete and len(matches) == 1:
                ((provider, topic),) = matches
                url = self.prefixes[provider] + topic
                publish(
                    links / digest,
                    f"{self.monitor.generation}\n{expires}\n{url}".encode(),
                )

    def attempt(self, key, fn):
        old = self.db.execute(
            "SELECT attempts,due FROM cooldown WHERE source=?", (key,)
        ).fetchone()
        if old and old[1] > time.time():
            return None
        try:
            result = fn()
        except SOURCE_ERRORS as error:
            count, delay = retry_schedule(
                self.settings, old, self.settings["poll_seconds"]
            )
            self.db.execute(
                "INSERT OR REPLACE INTO cooldown VALUES (?,?,?)",
                (key, count, time.time() + delay),
            )
            logger.warning(
                "%s unavailable (%s), retry in %ds",
                key.split(":")[0],
                str(error) if isinstance(error, Hold) else type(error).__name__,
                delay,
            )
            return None
        self.db.execute("DELETE FROM cooldown WHERE source=?", (key,))
        return result

    def parse(self, provider, url):
        feed = self.feeds[provider]
        raw = fetch(feed, url, "application/atom+xml", 2 * 1024**2)
        parsed = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("topic_feed.py"))],
            check=False,
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            env={},
        )
        require(parsed.returncode == 0, "invalid Atom feed")
        updated, records = json.loads(parsed.stdout)
        now = time.time()
        require(
            now - feed["max_age_seconds"] <= updated <= now + 300, "stale Atom feed"
        )
        entries = []
        prefix = self.prefixes[provider]
        for page, stamp, digest, trackers in records:
            topic = page.removeprefix(prefix)
            if not page.startswith(prefix) or not re.fullmatch(
                r"[1-9][0-9]{0,18}", topic
            ):
                continue
            require(
                stamp <= updated + 300 and re.fullmatch("[0-9a-f]{40}", digest),
                "invalid Atom entry",
            )
            allowed = [t for t in feed["trackers"] if t in trackers]
            entries.append(
                (
                    self.generation[provider],
                    topic,
                    stamp,
                    digest,
                    json.dumps(allowed),
                    now,
                )
            )
        return entries

    def refresh(self):
        for provider, feed in self.feeds.items():
            entries = []
            for url in dict.fromkeys(feed["feeds"]):
                key = "feed:" + self.generation[provider] + ":" + url
                entries.extend(
                    self.attempt(key, partial(self.parse, provider, url)) or []
                )
            for _, topic, stamp, digest, _, _ in entries:
                ready = self.base / provider / (topic + ".ready")
                if (
                    ready.exists()
                    and not self.db.execute(
                        "SELECT 1 FROM observation WHERE generation=? AND topic=? AND stamp=? AND digest=?",
                        (self.generation[provider], topic, stamp, digest),
                    ).fetchone()
                ):
                    ready.unlink(missing_ok=True)
            self.db.execute("BEGIN")
            try:
                # Import the previous worker's observations before expiry.
                self.db.execute(
                    "INSERT OR REPLACE INTO history SELECT ?,?,digest,topic,MAX(seen) FROM observation "
                    "WHERE generation=? GROUP BY digest,topic",
                    (provider, self.prefixes[provider], self.generation[provider]),
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO history VALUES (?,?,?,?,?)",
                    (
                        (provider, self.prefixes[provider], digest, topic, seen)
                        for _, topic, _, digest, _, seen in entries
                    ),
                )
                self.db.execute(
                    "DELETE FROM history WHERE seen<=?",
                    (time.time() - self.history_days * 86400,),
                )
                self.db.execute(
                    "DELETE FROM observation WHERE generation=? AND seen<=?",
                    (self.generation[provider], time.time() - feed["max_age_seconds"]),
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO observation VALUES (?,?,?,?,?,?)", entries
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def observation(self, provider, topic):
        age = self.feeds[provider]["max_age_seconds"]
        rows = self.db.execute(
            "SELECT stamp,digest,trackers,seen FROM observation WHERE generation=? AND topic=? AND seen>? ORDER BY stamp DESC LIMIT 2",
            (self.generation[provider], topic, time.time() - age),
        ).fetchall()
        if not rows:
            return None
        stamp, digest, trackers, seen = rows[0]
        expires = seen + age
        require(len(rows) == 1 or rows[1][0] != stamp, "conflicting Atom hashes")
        return digest, json.loads(trackers), expires

    def verify(self, provider, topic, meta, expected=None):
        hint = self.monitor.rpc("torrent_topic_preview", metainfo=meta)
        require(
            hint.get("provider_id") == provider and hint.get("topic_id") == topic,
            "incorrect source binding",
        )
        require(
            not expected or hint.get("hash_string") == expected,
            "unexpected source hash",
        )
        return hint["hash_string"]

    def resolve(self, provider, topic, row=None, label=None):
        local = self.config / "topic-inbox" / provider / (topic + ".torrent")
        feed = self.feeds.get(provider)
        remote = self.settings.get("sources", {}).get(provider)
        observation = self.observation(provider, topic) if feed else None
        expected, trackers, expires = observation or (None, [], float("inf"))
        current = row["hash_string"] if row else None
        generation = self.generation.get(provider, provider)
        original = None
        if current and feed:
            matches = self.matches.get(current)
            require(
                not matches or (provider, topic) in matches,
                "conflicting topic history",
            )
            unique = self.history_complete and matches == {(provider, topic)}
            if current != expected:
                installed = encoded(Path(row["torrent_file"]))
                preview = self.monitor.rpc("torrent_topic_preview", metainfo=installed)
                if preview["status"] == "unrecognized":
                    # Never use a label alone as authority for a URL-less torrent.
                    # Apply this to cache hits and alternate sources too.
                    require(
                        observation and (unique or row.get("topic_verified")),
                        "waiting for a confirmed external binding and a fresh revision",
                    )
                    check = self.monitor.rpc(
                        "torrent_update_preview",
                        hash_string=current,
                        metainfo=installed,
                    )
                    require(
                        check["status"] == "unchanged", "installed metadata changed"
                    )
                else:
                    require(
                        preview.get("provider_id") == provider
                        and preview.get("topic_id") == topic
                        and preview.get("hash_string") == current,
                        "installed topic changed",
                    )
                original = base64.b64decode(installed)
            if unique and observation and expected != current:
                self.monitor.bind(label, current)
        if current and expected == current:
            self.monitor.bind(label, current)
            return None
        order = self.orders.get(provider)
        # Preserve the old resolver-first policy during a feed gap unless
        # the administrator has explicitly selected a source order.
        sources = order or ("inbox", "magnet", "https")
        cache_dir = (
            self.config / "topic-cache" / self.monitor.generation / provider / topic
        )

        def checked(meta):
            self.verify(provider, topic, meta, expected)
            return meta

        def magnet():
            return checked(
                resolve_magnet(
                    self.settings,
                    feed,
                    self.prefixes[provider] + topic,
                    expected,
                    trackers,
                    original,
                )
            )

        def https():
            return checked(base64.b64encode(fetch_topic(remote, topic)).decode("ascii"))

        for source in sources:
            if source == "inbox":
                if not local.exists():
                    continue
                try:
                    meta = encoded(local)
                    digest = self.verify(provider, topic, meta)
                except SOURCE_ERRORS:
                    logger.warning("Rejected inbox entry for %s/%s", provider, topic)
                    continue
                if digest == current:
                    self.monitor.bind(label, current)
                if expected and digest != expected:
                    continue
                if not expected:
                    if not order and remote:
                        continue
                    if feed and current and digest != current:
                        if "https" in sources and remote:
                            continue
                        raise Hold("waiting for a fresh Atom revision")
                    if digest == current:
                        return None
                return local, meta, expires
            if source == "magnet":
                if not trackers or (
                    row
                    and (
                        row["is_private"]
                        or not active_seed(row)
                        or not self.monitor.bound(label, current)
                    )
                ):
                    continue
                fetch_meta = magnet
                key = f"magnet:{generation}:{topic}:{expected}"
            else:
                if not remote:
                    continue
                fetch_meta = https
                key = f"https:{self.monitor.generation}:{provider}:{topic}:{expected}"
            # Keep each verified cache entry at its source's priority.
            cache = cache_dir / source / ((current or "new") + ".torrent")
            if expected and cache.exists():
                try:
                    return cache, checked(encoded(cache)), expires
                except SOURCE_ERRORS:
                    pass
            meta = self.attempt(key, fetch_meta)
            if meta:
                publish(cache, base64.b64decode(meta))
                return cache, meta, expires
        raise Hold("no matching metadata available")

    def requests(self):
        for provider, ttl in self.request_ttls.items():
            for path in (self.base / provider).glob("*.request"):
                topic = path.stem
                if not re.fullmatch(r"[1-9][0-9]{0,18}", topic):
                    continue
                try:
                    deadline = path.stat().st_mtime + ttl
                    if time.time() >= deadline:
                        path.unlink()
                        continue
                    _, meta, expires = self.resolve(provider, topic)
                    deadline = int(min(expires, deadline))
                    require(deadline > time.time(), "expired URL resolution")
                    header = f"{self.monitor.generation}\n{deadline}\n".encode()
                    publish(path.with_suffix(".ready"), header + base64.b64decode(meta))
                    path.unlink()
                except SOURCE_ERRORS:
                    logger.debug("URL request held for %s/%s", provider, topic)


class Monitor:
    def __init__(self, config):
        self.config = config.resolve(strict=True)
        raw_settings = (config / "topic-worker.json").read_bytes()
        self.generation = hashlib.sha1(raw_settings).hexdigest()
        self.settings = json.loads(raw_settings)
        configure_routes(self.settings)
        self.mode = self.settings.get("update_mode", "staged")
        require(self.mode in ("staged", "native"), "invalid update_mode")
        if self.mode == "native":
            require(
                self.settings.get("routes", {}).get("payload", "direct") == "direct",
                "native updates use the main daemon network",
            )
        self.root = Path(self.settings["download_dir"]).resolve(strict=True)
        require(
            not self.root.is_relative_to(self.config)
            and not self.config.is_relative_to(self.root),
            "configuration must be outside downloads",
        )
        for field in (
            "rpc_port",
            "peer_port",
            "limit_kbps",
            "max_download_bytes",
            "timeout_seconds",
            "poll_seconds",
            "max_backups",
        ):
            require(
                type(self.settings[field]) is int and self.settings[field] > 0,
                "invalid " + field,
            )
        retention = self.settings.get("retention_seconds", 0)
        require(type(retention) is int and retention >= 0, "invalid retention")
        self.rpc = RPC(self.settings["rpc_port"], os.getenv("TR_TOPIC_RPC_AUTH"))
        self.lock = self.config / "topic-commit.lock"
        self.owner = (config / "topic-worker.lock").open("a")
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db = sqlite3.connect(config / "topic-state.sqlite", isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA fullfsync=ON")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY, phase TEXT, data TEXT)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS retry (label TEXT PRIMARY KEY, digest TEXT, attempts INTEGER, due REAL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS backups (path TEXT PRIMARY KEY, expires REAL, manifest TEXT)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS binding (label TEXT PRIMARY KEY, digest TEXT)"
        )

        self.db.execute(
            "CREATE TABLE IF NOT EXISTS held (path TEXT PRIMARY KEY, directory_id TEXT)"
        )

        self.sources = Sources(self)

    def backup_count(self):
        # Unpublished staging left for manual inspection is not a backup.
        held = dict(self.db.execute("SELECT path,directory_id FROM held"))
        return sum(
            1
            for path in self.root.glob(".topic-*")
            if str(path) not in held or json.dumps(identity(path)) != held[str(path)]
        )

    def close(self):
        self.db.close()
        self.owner.close()

    def checkpoint(self, phase, job):
        self.db.execute(
            "INSERT OR REPLACE INTO journal VALUES (1, ?, ?)", (phase, json.dumps(job))
        )

    @staticmethod
    def lock_value(job):
        # A reservation excludes RPC writes but matches neither torrent at
        # startup. Until preflight succeeds the daemon owns the pause state.
        return job["key"] + (
            "-" * 80 if job.get("reserving") else job["old"] + job["new"]
        )

    def fence(self, job):
        self.rpc.key = job["key"]
        expected = self.lock_value(job)
        if not self.lock.exists() or (
            job.get("promoting") and self.lock.read_text() == job["key"] + "-" * 80
        ):
            tmp = self.lock.with_suffix(".tmp")
            tmp.write_text(expected)
            sync(tmp)
            os.replace(tmp, self.lock)
            sync(self.config)
        require(self.lock.read_text() == expected, "unexpected publication lock")
        safe_session(self.rpc, self.config)

    def finish(self, job, phase):
        # A terminal record is durable before lifting the fence. Replaying a
        # terminal record must never undo a later user action.
        self.checkpoint(phase, job)
        if phase == "rolled-back" and "folder" in job and self.lock.exists():
            self.discard_rollback(job)
        self.unlock(job)
        self.db.execute("DELETE FROM journal WHERE id=1")

    def unlock(self, job):
        if self.lock.exists():
            require(
                self.lock.read_text() == self.lock_value(job),
                "unexpected publication lock",
            )
            self.lock.unlink()
            sync(self.config)
        self.rpc.key = None

    def discard_rollback(self, job):
        try:
            folder = Path(job["folder"])
            if folder.exists():
                require(
                    identity(Path(job["visible"])) == job["identities"][0]
                    and folder.parent == self.root
                    and folder.name.startswith(".topic-")
                    and identity(folder) == job["folder_id"],
                    "unrecognized rollback directory",
                )
                private = Path(job["private"])
                if private.exists():
                    require(
                        identity(private) == job["identities"][1],
                        "unrecognized candidate",
                    )
                shutil.rmtree(folder)
        except (Hold, OSError):
            logger.warning("Leaving unrecognized or busy rollback copy for inspection")

    def guard(self, row, digest):
        require(
            row
            and row["hash_string"] == digest
            and self.root.samefile(row["download_dir"]),
            "unexpected torrent identity or destination",
        )

    def verify(self, digest):
        current = self.rpc.get(digest)
        self.guard(current, digest)
        if current["status"] not in (1, 2):
            self.rpc("torrent_stop", ids=[digest])
            self.rpc.wait(digest, self.settings["timeout_seconds"])
            self.rpc("torrent_verify", ids=[digest])
        # Do not keep cancelling a long queued recheck on each recovery.
        row = self.rpc.wait(digest, self.settings["timeout_seconds"])
        if row["left_until_done"] or not all(row["wanted"]):
            raise VerificationFailed("published verification failed")
        self.guard(row, digest)
        return row

    def resume(self, digest):
        path = Path(self.rpc("torrent_start", ids=[digest])["path"])
        require(
            self.rpc.get(digest)["error"] != 3 and path.stat().st_size,
            "active resume not persisted",
        )
        sync(path)
        sync(path.parent)

    def detach(self, digest):
        self.rpc("torrent_remove", ids=[digest], delete_local_data=False)
        require(self.rpc.get(digest) is None, "could not detach torrent")

    def recover(self):
        saved = self.db.execute("SELECT phase,data FROM journal WHERE id=1").fetchone()
        if not saved:
            require(not self.lock.exists(), "orphan publication fence")
            return
        phase, raw = saved
        job = json.loads(raw)
        if phase == "reserved":
            self.finish(job, phase)
            return
        if phase == "held":
            self.finish(job, phase)
            return
        if phase in ("staging", "preparing", "discarded"):
            # A stale phase after storage failure must never delete the old
            # tree. Fail closed even if the private parent still matches.
            folder = Path(job["folder"])
            if folder.exists():
                require(
                    folder.parent == self.root
                    and folder.name.startswith(".topic-")
                    and identity(folder) == job["folder_id"],
                    "unrecognized staging directory",
                )
                visible = Path(job["visible"])
                require(visible.parent == self.root, "unexpected original directory")
                if not visible.exists() or identity(visible) != job.get("original_id"):
                    # Before promotion, a move or removal can invalidate the
                    # snapshot. Never remove an ambiguous tree or clear a
                    # publication fence on the strength of a stale journal.
                    require(
                        (phase == "staging" and not self.lock.exists())
                        or (
                            phase == "preparing"
                            and job.get("reserving")
                            and (
                                not self.lock.exists()
                                or self.lock.read_text() == self.lock_value(job)
                            )
                        ),
                        "original no longer published",
                    )
                    logger.warning(
                        "Original moved, retaining %s for inspection", folder.name
                    )
                    self.db.execute(
                        "INSERT OR REPLACE INTO held VALUES (?,?)",
                        (str(folder), json.dumps(job["folder_id"])),
                    )
                    self.finish(job, "held")
                    return
                if "identities" in job and Path(job["private"]).exists():
                    require(
                        identity(Path(job["private"])) == job["identities"][1],
                        "unexpected staging identity",
                    )
                with (folder / ".owner").open("a") as owner:
                    fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(folder)
            self.finish(job, "discarded")
            return
        if phase in ("complete", "rolled-back"):
            if self.lock.exists():
                self.fence(job)
                self.resume(job["new"] if phase == "complete" else job["old"])
            self.finish(job, phase)
            return
        if phase in ("starting", "transferring"):
            self.transfer_native(job, phase == "starting")
            return
        if phase == "adding":
            require(self.lock.exists(), "missing publication lock during add")
        self.fence(job)
        old = job["old"]
        if job.get("native"):
            self.recover_native(job, phase)
            return
        visible, private = Path(job["visible"]), Path(job["private"])
        require(
            visible.parent == self.root and private.parent.parent == self.root,
            "managed directory changed",
        )
        pair = [identity(visible), identity(private)]
        original = job["identities"]
        require(
            pair == original or pair == original[::-1], "ambiguous directory identity"
        )
        if phase == "verified":
            require(pair == original[::-1], "published directory changed")
            self.complete(job)
            return
        # Before the durable decision the old torrent is never detached.
        self.guard(self.rpc.get(old), old)
        self.remove_candidate(job, phase, pair == original[::-1])
        if pair != original:
            self.rpc("torrent_stop", ids=[old])
            self.rpc.wait(old, self.settings["timeout_seconds"])
            exchange(visible, private)
        self.verify(old)
        self.resume(old)
        self.finish(job, "rolled-back")

    def remove_candidate(self, job, phase, allowed):
        new = job["new"]
        if candidate := self.rpc.get(new):
            require(allowed, "unexpected candidate")
            if phase == "adding" and not candidate["labels"]:
                # A crash can persist .torrent before the first .resume. The
                # fenced add was exclusive. Require the exact stored payload.
                require(
                    candidate["hash_string"] == new
                    and candidate["status"] == 0
                    and Path(candidate["download_dir"]).resolve()
                    in (
                        self.root,
                        Path(self.rpc("session_get")["download_dir"]).resolve(),
                    )
                    and hashlib.sha256(
                        encoded(Path(candidate["torrent_file"])).encode()
                    ).hexdigest()
                    == job["metadata_digest"],
                    "unrecognized incomplete add",
                )
            else:
                self.guard(candidate, new)
                require(
                    candidate["labels"] == job["options"]["labels"],
                    "candidate ownership changed",
                )
            self.rpc("torrent_stop", ids=[new])
            self.detach(new)

    def complete(self, job, *, verified=False):
        old, new = job["old"], job["new"]
        self.guard(self.rpc.get(new), new)
        if not verified:
            self.verify(new)
        self.rpc("torrent_set", ids=[new], **job["options"])
        if previous := self.rpc.get(old):
            self.guard(previous, old)
            self.detach(old)
        self.resume(new)
        self.bind(job["label"], new)
        self.db.execute("DELETE FROM retry WHERE label=?", (job["label"],))
        if (backup := job.get("backup")) and backup["retention_seconds"] > 0:
            self.db.execute(
                "INSERT OR IGNORE INTO backups VALUES (?,?,?)",
                (
                    job["folder"],
                    time.time() + backup["retention_seconds"],
                    json.dumps(backup),
                ),
            )
        self.finish(job, "complete")

    def preflight(self, old, new):
        safe_session(self.rpc, self.config)
        digest = old["hash_string"]
        row = self.rpc.get(digest)
        self.guard(row, digest)
        require(
            active_seed(row)
            and options(row) == options(old)
            and paths(row) == paths(old)
            and row["tracker_list"] == old["tracker_list"],
            "only unchanged, fully selected active seeds are eligible",
        )
        self.unique_destination(row, new)

    @staticmethod
    def overlaps(root, path):
        # resolve() does not collapse bind mounts. Compare existing ancestors
        # by filesystem identity, including nested destinations.
        return root.exists() and any(
            root.samefile(p) for p in (path, *path.parents) if p.exists()
        )

    def unique_destination(self, row, new, *, installed=False):
        for item in self.rpc(
            "torrent_get", fields=["hash_string", "download_dir", "name"]
        )["torrents"]:
            if item["hash_string"] == row["hash_string"] or (
                installed and item["hash_string"] == new
            ):
                continue
            parent = Path(item["download_dir"]).resolve()
            other = (parent / item["name"]).resolve()
            current = self.root / row["name"]
            require(
                new != item["hash_string"]
                and not other.is_relative_to(current)
                and not current.is_relative_to(other)
                and not self.overlaps(current, other)
                and not self.overlaps(other, current),
                "shared destination or duplicate candidate",
            )

    def bind(self, label, digest):
        self.db.execute("INSERT OR REPLACE INTO binding VALUES (?,?)", (label, digest))

    def bound(self, label, digest):
        _, provider, topic, initial = label.split("/")
        bound = self.db.execute(
            "SELECT digest FROM binding WHERE label=?", (label,)
        ).fetchone()
        # A re-subscription may now use a pending label after the inbox
        # advanced. Reuse only an exact observation for this provider and ID.
        if initial == "pending" and bound != (digest,):
            bound = self.db.execute(
                "SELECT digest FROM binding WHERE label GLOB ? AND digest=?",
                (f"topic/{provider}/{topic}/*", digest),
            ).fetchone()
        return (bound or (initial,)) == (digest,)

    def require_binding(self, label, digest):
        require(
            self.bound(label, digest),
            "waiting for a trusted observation of the installed hash",
        )

    def track_attempt(self, label, new, previous):
        attempts, delay = retry_schedule(
            self.settings, previous, self.settings["poll_seconds"] * 2
        )
        self.db.execute(
            "INSERT OR REPLACE INTO retry VALUES (?,?,?,?)",
            (
                label,
                new,
                attempts,
                time.time() + delay,
            ),
        )

    def update(self, row, label):
        _, provider, topic, _ = label.split("/")
        digest = row["hash_string"]
        result = self.sources.resolve(provider, topic, row, label)
        if result is None:
            return
        source, meta, expires = result
        require(time.time() < expires, "expired source")
        plan = self.rpc("torrent_update_preview", hash_string=digest, metainfo=meta)
        if plan["status"] == "unchanged":
            self.bind(label, digest)
            return
        self.require_binding(label, digest)
        require(
            plan["status"] == "additional_files"
            and plan["estimated_download_bytes"] <= self.settings["max_download_bytes"],
            "manual review or additional download budget required",
        )
        new = plan["hash_string"]
        previous = self.db.execute(
            "SELECT attempts,due FROM retry WHERE label=? AND digest=?", (label, new)
        ).fetchone()
        if previous and previous[1] > time.time():
            return
        self.preflight(row, new)
        if self.mode == "native":
            self.track_attempt(label, new, previous)
            self.update_native(row, label, plan, source, meta, expires)
            return
        require(
            self.backup_count() < self.settings["max_backups"],
            "backup limit reached",
        )
        visible = self.root / row["name"]
        old_identity = identity(visible)
        snapshot = inspect(visible, paths(row))
        directory = Path(tempfile.mkdtemp(dir=self.root, prefix=".topic-"))
        job = {
            "old": digest,
            "new": new,
            "visible": str(visible),
            "original_id": old_identity,
            "folder": str(directory),
            "folder_id": identity(directory),
            "options": options(row),
            "label": label,
            "key": secrets.token_hex(32),
        }
        if self.settings.get("retention_seconds"):
            job["backup"] = {
                "retention_seconds": self.settings["retention_seconds"],
                "name": row["name"],
                "folder_id": job["folder_id"],
                "identity": old_identity,
                "layout": {str(k): v for k, v in paths(row).items()},
                "snapshot": {str(k): v for k, v in snapshot.items()},
            }
        self.track_attempt(label, new, previous)
        self.checkpoint("staging", job)
        try:
            private, layout = stage(self.settings, row, plan, meta, directory)
            job.update(
                private=str(private), identities=[old_identity, identity(private)]
            )
            staged = inspect(private, layout)
            job["reserving"] = True
            self.checkpoint("preparing", job)
            self.fence(job)
            self.preflight(row, new)
            require(
                encoded(source) == meta
                and identity(visible) == old_identity
                and inspect(visible, paths(row)) == snapshot,
                "source or original changed",
            )
            del job["reserving"]
            job["promoting"] = True
            self.checkpoint("prepared", job)
            self.fence(job)
            del job["promoting"]
            self.rpc("torrent_stop", ids=[digest])
            self.rpc.wait(digest, self.settings["timeout_seconds"])
            require(
                identity(visible) == old_identity
                and inspect(visible, paths(row)) == snapshot,
                "original changed during stop",
            )
            require(
                identity(private) == job["identities"][1]
                and inspect(private, layout) == staged
                and encoded(source) == meta,
                "staging or source changed during stop",
            )
            require(time.time() < expires, "source expired during staging")
            exchange(visible, private)
            job["metadata_digest"] = hashlib.sha256(meta.encode()).hexdigest()
            self.checkpoint("adding", job)
            self.rpc.add(meta, Path(row["download_dir"]), new, row["labels"])
            self.rpc.wait(new, self.settings["timeout_seconds"])
            current = self.verify(new)
            self.commit_candidate(job, current, meta)
            logger.info("Updated %s, retained backup in %s", label, directory.name)
        except Exception:
            self.recover()
            raise

    def commit_candidate(self, job, current, meta):
        new = job["new"]
        require(
            encoded(Path(current["torrent_file"])) == meta,
            "new metadata not persisted",
        )
        sync(Path(current["torrent_file"]))
        sync(Path(current["torrent_file"]).parent)
        self.rpc("torrent_set", ids=[new], **job["options"])
        resume = Path(self.rpc("torrent_stop", ids=[new])["path"])
        require(
            not self.rpc.get(new)["error"] and resume.stat().st_size > 0,
            "resume state not saved",
        )
        sync(resume)
        sync(resume.parent)
        self.checkpoint("verified", job)
        self.complete(job, verified=True)

    def native_owner(self, job):
        old = self.rpc.get(job["old"])
        self.guard(old, job["old"])
        require(
            old["status"] == 0
            and old["labels"] == job["options"]["labels"]
            and self.root / old["name"] == Path(job["visible"])
            and identity(Path(job["visible"])) == job["original_id"],
            "original changed during native update",
        )
        return old

    def check_pair(self, job):
        # The user may have moved, removed or unsubscribed either entry while
        # RPC writes were available. Never undo that decision or leave a
        # session-wide fence behind on a conflict.
        try:
            old = self.native_owner(job)
            self.unique_destination(old, job["new"], installed=True)
            candidate = self.rpc.get(job["new"])
            self.guard(candidate, job["new"])
            require(
                candidate["labels"] == job["options"]["labels"]
                and self.root / candidate["name"] == Path(job["visible"]),
                "candidate changed during transfer",
            )
            meta = encoded(Path(candidate["torrent_file"]))
            require(
                hashlib.sha256(meta.encode()).hexdigest() == job["metadata_digest"],
                "candidate metadata changed",
            )
            return meta
        except (Hold, OSError):
            self.finish(job, "held")
            raise

    def transfer_native(self, job, starting):
        new = job["new"]
        if starting:
            self.fence(job)
            self.check_pair(job)
            try:
                self.resume(new)
            except Hold:
                if self.rpc.get(new)["status"] == 0:
                    self.checkpoint("adding", job)
                    self.recover_native(job, "adding")
                raise
            self.checkpoint("transferring", job)
            self.unlock(job)

        # Keep a single deadline across worker restarts. A recovered fence
        # can be a pending stop. Never restart blindly.
        while not self.lock.exists() and time.time() < job["deadline"]:
            candidate = self.rpc.get(new)
            try:
                self.native_owner(job)
                self.guard(candidate, new)
            except (Hold, OSError):
                break
            if (
                candidate["labels"] != job["options"]["labels"]
                or candidate["downloaded_ever"] > job["budget"]
                or candidate["error"] == 3
                or candidate["status"] == 0
                or not candidate["left_until_done"]
            ):
                break
            time.sleep(0.5)

        try:
            self.fence(job)
        except SOURCE_ERRORS:
            if self.lock.exists() and self.lock.read_text() == self.lock_value(job):
                self.unlock(job)
            raise
        meta = self.check_pair(job)
        candidate = self.rpc.get(new)
        if candidate["status"] == 0 and candidate["error"] != 3:
            self.finish(job, "held")
            raise Hold("candidate paused")
        if (
            candidate["downloaded_ever"] > job["budget"]
            or candidate["error"] == 3
            or (candidate["left_until_done"] and time.time() >= job["deadline"])
        ):
            self.checkpoint("aborting", job)
            self.recover_native(job, "aborting")
            raise Hold("native transfer failed, timed out or exceeded budget")
        if candidate["left_until_done"]:
            self.unlock(job)
            raise Hold("native download still in progress")
        self.checkpoint("checking", job)
        self.check_native(job, meta)

    def check_native(self, job, meta):
        try:
            current = self.verify(job["new"])
            # Shared pieces can include the end of an existing episode.
            # Check both sets of hashes before retiring the original.
            self.verify(job["old"])
        except VerificationFailed:
            self.finish(job, "held")
            raise
        self.commit_candidate(job, current, meta)
        logger.info("Updated %s in place", job["label"])

    def recover_native(self, job, phase):
        require(
            Path(job["visible"]).parent == self.root
            and identity(Path(job["visible"])) == job["original_id"],
            "native destination changed",
        )
        if phase == "verified":
            self.complete(job)
            return
        old = job["old"]
        if phase == "checking":
            self.rpc.wait(old, self.settings["timeout_seconds"])
            self.check_native(job, self.check_pair(job))
            return
        if phase in ("prepared", "aborting"):
            self.guard(self.rpc.get(old), old)
            self.rpc("torrent_stop", ids=[old])
            self.rpc.wait(old, self.settings["timeout_seconds"])
        self.native_owner(job)
        self.remove_candidate(job, phase, phase in ("adding", "aborting"))
        # No filesystem rollback. Never start an incomplete old torrent.
        try:
            self.verify(old)
        except VerificationFailed:
            self.finish(job, "held")
            raise
        self.resume(old)
        self.finish(job, "rolled-back")

    def update_native(self, row, label, plan, source, meta, expires):
        old, new = row["hash_string"], plan["hash_string"]
        visible = self.root / row["name"]
        original = paths(row)
        snapshot = inspect(visible, original)
        timeout = self.settings["timeout_seconds"]
        job = {
            "native": True,
            "budget": self.settings["max_download_bytes"],
            "old": old,
            "new": new,
            "visible": str(visible),
            "original_id": identity(visible),
            "options": options(row),
            "label": label,
            "key": secrets.token_hex(32),
            "metadata_digest": hashlib.sha256(meta.encode()).hexdigest(),
            "reserving": True,
        }
        self.checkpoint("reserved", job)
        try:
            self.fence(job)
            self.preflight(row, new)
            require(encoded(source) == meta and time.time() < expires, "source changed")
            del job["reserving"]
            job["promoting"] = True
            self.checkpoint("prepared", job)
            self.fence(job)
            del job["promoting"]
            self.rpc("torrent_stop", ids=[old])
            self.rpc.wait(old, timeout)
            self.native_owner(job)
            require(inspect(visible, paths(row)) == snapshot, "original changed")
            self.checkpoint("adding", job)
            self.rpc.add(meta, Path(row["download_dir"]), new, row["labels"])
            candidate = self.rpc.wait(new, timeout)
            self.guard(candidate, new)
            layout = paths(candidate)
            require(
                candidate["name"] == row["name"]
                and all(layout.get(k) == v for k, v in original.items())
                and len({str(p).casefold() for p in layout}) == len(layout)
                and not any(p.name.casefold().endswith(".part") for p in layout)
                and candidate["tracker_list"] == row["tracker_list"]
                and candidate["webseeds"] == row["webseeds"]
                and candidate["left_until_done"] == plan["estimated_download_bytes"],
                "unexpected layout, sources or recheck result",
            )
            self.rpc("torrent_set", ids=[new], **job["options"])
            job["deadline"] = time.time() + timeout
            self.checkpoint("starting", job)
        except Exception:
            self.recover()
            raise
        self.transfer_native(job, True)

    def expire_backups(self):
        for folder, raw in self.db.execute(
            "SELECT path,manifest FROM backups WHERE expires <= ?", (time.time(),)
        ):
            directory = Path(folder)
            saved = json.loads(raw)
            if directory.exists():
                try:
                    require(
                        directory.parent == self.root
                        and directory.name.startswith(".topic-")
                        and identity(directory) == saved["folder_id"],
                        "unexpected backup identity",
                    )
                    tree = directory / saved["name"]
                    require(
                        identity(tree) == saved["identity"]
                        and {p.name for p in directory.iterdir()}
                        == {tree.name, ".owner"},
                        "unexpected backup contents",
                    )
                    snapshot = inspect(
                        tree, {Path(k): v for k, v in saved["layout"].items()}
                    )
                    require(
                        {str(k): list(v) for k, v in snapshot.items()}
                        == saved["snapshot"],
                        "backup contents changed",
                    )
                    shutil.rmtree(directory)
                except (Hold, OSError):
                    logger.warning(
                        "Leaving changed or inaccessible backup %s untouched",
                        directory.name,
                    )
                    continue
            self.db.execute("DELETE FROM backups WHERE path=?", (folder,))

    def publish_status(self, digest, label, held):
        # The label is a stable binding key, not a live status indicator.
        if not self.bound(label, digest):
            status = "waiting"
        else:
            status = "held" if held else "confirmed"
        expires = int(time.time()) + 2 * self.settings["poll_seconds"]
        try:
            publish(
                self.config / "topic-status" / digest,
                f"{expires}\n{label}\n{status}".encode(),
            )
        except OSError:
            logger.warning("Cannot publish subscription status for %s", label)

    def poll(self):
        safe_session(self.rpc, self.config)
        self.recover()
        self.expire_backups()
        self.sources.refresh()
        self.sources.requests()
        rows = self.rpc("torrent_get", fields=["labels", "hash_string"])["torrents"]
        self.sources.index_installed(rows)
        installed = {row["hash_string"] for row in rows if row["labels"]}
        for path in (self.config / "topic-status").glob("*"):
            if path.name not in installed and re.fullmatch("[0-9a-f]{40}", path.name):
                with contextlib.suppress(OSError):
                    path.unlink()
        for row in rows:
            labels = [
                x
                for x in row["labels"]
                if re.fullmatch(
                    r"topic/[A-Za-z0-9_-]{1,64}/[1-9][0-9]{0,18}/(?:pending|[0-9a-f]{40})",
                    x,
                )
            ]
            if len(labels) != 1:
                continue
            try:
                current = self.rpc.get(row["hash_string"])
                if current and current["labels"] == row["labels"]:
                    self.update(current, labels[0])
                    self.publish_status(row["hash_string"], labels[0], False)
            except SOURCE_ERRORS as error:
                self.publish_status(row["hash_string"], labels[0], True)
                logger.warning(
                    "%s held (%s)",
                    labels[0],
                    error if isinstance(error, Hold) else type(error).__name__,
                )
                if self.db.execute("SELECT 1 FROM journal").fetchone():
                    break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config_dir", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    with contextlib.closing(Monitor(args.config_dir)) as monitor:
        while True:
            try:
                monitor.poll()
            except SOURCE_ERRORS as error:
                if args.once:
                    raise
                logger.warning(
                    "Monitor held (%s)",
                    error if isinstance(error, Hold) else type(error).__name__,
                )
            if args.once:
                return
            deadline = time.monotonic() + monitor.settings["poll_seconds"]
            while time.monotonic() < deadline:
                time.sleep(
                    min(
                        monitor.sources.request_interval,
                        max(0, deadline - time.monotonic()),
                    )
                )
                if (
                    monitor.sources.request_ttls
                    and not monitor.lock.exists()
                    and not monitor.db.execute("SELECT 1 FROM journal").fetchone()
                ):
                    try:
                        monitor.sources.requests()
                    except SOURCE_ERRORS:
                        logger.warning("URL resolution deferred")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--supervise"]:
        supervise(int(sys.argv[2]), sys.argv[3:])
    else:
        main()
