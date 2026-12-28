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
from pathlib import Path
from urllib.parse import urlsplit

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
    "download_dir",
    "name",
    "status",
    "files",
    "wanted",
    "priorities",
    "error",
    "left_until_done",
    "torrent_file",
    "tracker_list",
    "webseeds",
    "downloaded_ever",
]


class Hold(Exception):
    """No automatic decision is safe."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def encoded(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_META + 1)
    require(0 < len(raw) <= MAX_META, "invalid metadata length")
    return base64.b64encode(raw).decode("ascii")


def fetch_topic(settings, topic):
    # Only an administrator can choose the origin and route. No automatic
    # redirects, cookies, proxy discovery or fallback to a direct connection.
    endpoint = urlsplit(settings["url_prefix"])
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
        proxy = urlsplit(settings["proxy"])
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
        conn = http.client.HTTPSConnection(proxy.hostname, proxy.port, timeout=15)
        conn.set_tunnel(endpoint.hostname, endpoint.port or 443)
    path = (endpoint.path or "/") + ("?" + endpoint.query if endpoint.query else "")
    headers = {"Accept": "application/x-bittorrent"}
    if name := settings.get("token_env"):
        require(
            name.startswith("TR_TOPIC_SOURCE_") and os.getenv(name),
            "missing source credential",
        )
        headers["Authorization"] = "Bearer " + os.environ[name]
    with contextlib.closing(conn):
        conn.request("GET", path + topic, headers=headers)
        reply = conn.getresponse()
        require(reply.status == 200, "topic source unavailable")
        data = reply.read(MAX_META + 1)
        require(0 < len(data) <= MAX_META, "invalid topic response length")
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
def isolated(settings, owner):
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
        (folder / "settings.json").write_text(json.dumps(config))
        command = [
            settings["daemon"],
            "-f",
            "-g",
            name,
            "-O",
            "-Y",
            "-M",
            "-r",
            "127.0.0.1",
            "-p",
            str(address),
            "-P",
            str(settings["peer_port"]),
            "-i",
            settings["bind_ipv4"],
            "-I",
            settings["bind_ipv6"],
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


def options(row):
    return {key: row[key] for key in OPTIONS}


class Monitor:
    def __init__(self, config):
        self.config = config.resolve(strict=True)
        self.settings = json.loads((config / "topic-worker.json").read_text())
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
        if phase == "rolled-back" and self.lock.exists():
            self.discard_rollback(job)
        if self.lock.exists():
            require(
                self.lock.read_text() == self.lock_value(job),
                "unexpected publication lock",
            )
            self.lock.unlink()
            sync(self.config)
        self.rpc.key = None
        self.db.execute("DELETE FROM journal WHERE id=1")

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
            and Path(row["download_dir"]).resolve(strict=True) == self.root,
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
        require(
            row["left_until_done"] == 0 and all(row["wanted"]),
            "published verification failed",
        )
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
        if phase == "adding":
            require(self.lock.exists(), "missing publication lock during add")
        self.fence(job)
        old, new = job["old"], job["new"]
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
        if candidate := self.rpc.get(new):
            require(pair == original[::-1], "unexpected candidate")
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
        if pair != original:
            self.rpc("torrent_stop", ids=[old])
            self.rpc.wait(old, self.settings["timeout_seconds"])
            exchange(visible, private)
        self.verify(old)
        self.resume(old)
        self.finish(job, "rolled-back")

    def complete(self, job):
        old, new = job["old"], job["new"]
        self.guard(self.rpc.get(new), new)
        self.verify(new)
        self.rpc("torrent_set", ids=[new], **job["options"])
        if previous := self.rpc.get(old):
            self.guard(previous, old)
            self.detach(old)
        self.resume(new)
        self.db.execute(
            "INSERT OR REPLACE INTO binding VALUES (?,?)", (job["label"], new)
        )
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
            row["status"] == 6
            and not row["error"]
            and row["left_until_done"] == 0
            and all(row["wanted"])
            and not any(row["priorities"])
            and options(row) == options(old)
            and paths(row) == paths(old)
            and row["tracker_list"] == old["tracker_list"],
            "only unchanged, fully selected active seeds are eligible",
        )
        for item in self.rpc(
            "torrent_get", fields=["hash_string", "download_dir", "name"]
        )["torrents"]:
            if item["hash_string"] == digest:
                continue
            other = (Path(item["download_dir"]) / item["name"]).resolve()
            current = self.root / row["name"]
            require(
                new != item["hash_string"]
                and not other.is_relative_to(current)
                and not current.is_relative_to(other),
                "shared destination or duplicate candidate",
            )

    def update(self, row, label):
        _, provider, topic, initial = label.split("/")
        source = self.config / "topic-inbox" / provider / (topic + ".torrent")
        remote = self.settings.get("sources", {}).get(provider)
        if remote is not None:
            raw = fetch_topic(remote, topic)
            meta = base64.b64encode(raw).decode("ascii")
        else:
            meta = encoded(source)
        hint = self.rpc("torrent_topic_preview", metainfo=meta)
        require(
            hint.get("provider_id") == provider and hint.get("topic_id") == topic,
            "incorrect source binding",
        )
        digest = row["hash_string"]
        plan = self.rpc("torrent_update_preview", hash_string=digest, metainfo=meta)
        if remote is not None and plan["status"] in ("unchanged", "additional_files"):
            source.parent.mkdir(parents=True, exist_ok=True)
            if not source.exists() or encoded(source) != meta:
                with tempfile.NamedTemporaryFile(
                    dir=source.parent, delete=False
                ) as tmp:
                    tmp.write(raw)
                os.replace(tmp.name, source)
        if plan["status"] == "unchanged":
            self.db.execute(
                "INSERT OR REPLACE INTO binding VALUES (?,?)", (label, digest)
            )
            return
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
        require(
            (bound or (initial,)) == (digest,),
            "waiting for a trusted observation of the installed hash",
        )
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
        attempts = min(previous[0] + 1 if previous else 1, 10)
        self.db.execute(
            "INSERT OR REPLACE INTO retry VALUES (?,?,?,?)",
            (
                label,
                new,
                attempts,
                time.time() + self.settings["poll_seconds"] * 2**attempts,
            ),
        )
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
            exchange(visible, private)
            job["metadata_digest"] = hashlib.sha256(meta.encode()).hexdigest()
            self.checkpoint("adding", job)
            self.rpc.add(meta, self.root, new, row["labels"])
            self.rpc.wait(new, self.settings["timeout_seconds"])
            current = self.verify(new)
            require(
                encoded(Path(current["torrent_file"])) == meta,
                "new metadata not persisted",
            )
            sync(Path(current["torrent_file"]))
            sync(Path(current["torrent_file"]).parent)
            self.rpc("torrent_set", ids=[new], **options(row))
            resume = Path(self.rpc("torrent_stop", ids=[new])["path"])
            require(
                not self.rpc.get(new)["error"] and resume.stat().st_size > 0,
                "resume state not saved",
            )
            sync(resume)
            sync(resume.parent)
            self.checkpoint("verified", job)
            self.complete(job)
            logger.info("Updated %s, retained backup in %s", label, directory.name)
        except Exception:
            self.recover()
            raise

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

    def poll(self):
        safe_session(self.rpc, self.config)
        self.recover()
        self.expire_backups()
        for row in self.rpc("torrent_get", fields=["labels", "hash_string"])[
            "torrents"
        ]:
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
            except (Hold, OSError, http.client.HTTPException) as error:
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
            except (Hold, OSError, http.client.HTTPException) as error:
                if args.once:
                    raise
                logger.warning(
                    "Monitor held (%s)",
                    error if isinstance(error, Hold) else type(error).__name__,
                )
            if args.once:
                return
            time.sleep(monitor.settings["poll_seconds"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--supervise"]:
        supervise(int(sys.argv[2]), sys.argv[3:])
    else:
        main()
