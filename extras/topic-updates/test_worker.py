# SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
"""End-to-end tests with a private daemon and synthetic loopback web seed."""

import hashlib
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

import worker

URL = "https://forum.example/topics?id=42"
OLD = {"one": b"a" * 36500, "two": b"b" * 36500}
NEW = {**OLD, "three": b"c" * 25304}
PIECE = 16384


def encode(value):
    if isinstance(value, str):
        return encode(value.encode())
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, list):
        return b"l" + b"".join(map(encode, value)) + b"e"
    return b"d" + b"".join(encode(k) + encode(value[k]) for k in sorted(value)) + b"e"


class Seed(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        # A forward proxy receives an absolute request target.
        if self.path.startswith("http://"):
            self.path = "/" + self.path.split("/", 3)[3]
            if self.path.startswith("/season/"):
                self.server.proxied = True
        if self.path.startswith("/announce"):
            data = encode(
                {"failure reason": "Torrent not registered"}
                if getattr(self.server, "unregistered", False)
                else {"interval": 600, "peers": b""}
            )
            self.send_response(200)
        elif self.path.startswith("/season/"):
            if gate := getattr(self.server, "gate", None):
                gate.set()
                self.server.release.wait(10)
                return
            content = self.server.files[self.path.split("/")[-1]]
            start, end = map(
                int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups()
            )
            data = content[start : end + 1]
            self.server.sent += len(data)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(content)}")
        else:
            self.send_error(404)
            return
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


ROUTES = {"atom": "proxy", "resolver": "direct", "magnet": "proxy", "payload": "direct"}


class TestSource(unittest.TestCase):
    def test_explicit_source_routes(self):
        settings = {
            "routes": dict(ROUTES, magnet="direct"),
            "proxy_url": "http://proxy.example:3128",
            "atom": {"alpha": {"proxy": None}},
            "sources": {"alpha": {"proxy": "http://old.example:3128"}},
        }
        for atom, resolver in [("proxy", "direct"), ("direct", "proxy")]:
            settings["routes"].update(atom=atom, resolver=resolver)
            worker.configure_routes(settings)
            for section, route in [("atom", atom), ("sources", resolver)]:
                self.assertEqual(
                    settings[section]["alpha"]["proxy"],
                    settings["proxy_url"] if route == "proxy" else None,
                )

    def test_invalid_routes_do_not_fall_back(self):
        for settings in [
            {"routes": {"atom": "direct"}},
            {"routes": dict(ROUTES, payload="default")},
            {"routes": dict(ROUTES, magnet="direct")},
            {"routes": ROUTES, "proxy_url": "http://proxy.example:3128"},
            {
                "routes": ROUTES,
                "proxy_url": "http://proxy.example:3128",
                "proxy_bind": {"bind_ipv4": "0.0.0.0", "bind_ipv6": "::"},
            },
        ]:
            with self.subTest(settings=settings), self.assertRaises(worker.Hold):
                worker.configure_routes(settings)

    def test_proxy_does_not_follow_redirect_or_fallback(self):
        options = {
            "url_prefix": "https://source.example/files/",
            "proxy": "http://proxy.example:1234",
        }
        with patch.object(http.client, "HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value.status = 302
            with self.assertRaises(worker.Hold):
                worker.fetch_topic(options, "42")
            connect.assert_called_once_with("proxy.example", 1234, timeout=15)
            connect.return_value.set_tunnel.assert_called_once_with(
                "source.example", 443
            )
            connect.return_value.request.assert_called_once_with(
                "GET", "/files/42", headers={"Accept": "application/x-bittorrent"}
            )


class Interrupted(BaseException):
    pass


@unittest.skipUnless(
    os.getenv("TR_TEST_DAEMON"), "set TR_TEST_DAEMON to the built daemon"
)
class TestWorker(unittest.TestCase):
    def setUp(self):
        self.binary = str(Path(os.environ["TR_TEST_DAEMON"]).resolve(strict=True))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.config = base / "config"
        self.dest = base / "downloads"
        if parent := os.getenv("TR_TEST_PAYLOAD_DIR"):
            payload = tempfile.TemporaryDirectory(dir=parent)
            self.addCleanup(payload.cleanup)
            self.dest = Path(payload.name).resolve()
        self.inbox = self.config / "topic-inbox" / "alpha" / "42.torrent"
        self.inbox.parent.mkdir(parents=True)
        self.live = self.dest / "season"
        self.live.mkdir(parents=True)
        for k, v in OLD.items():
            (self.live / k).write_bytes(v)
        self.original = worker.identity(self.live)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Seed)
        self.server.sent = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.publish(OLD)
        self.port = port()
        self.settings = {
            "rpc_port": self.port,
            "download_dir": str(self.dest),
            "daemon": self.binary,
            "limit_kbps": 256,
            "max_download_bytes": 50000,
            "bind_ipv4": "127.0.0.1",
            "bind_ipv6": "::1",
            "peer_port": port(),
            "timeout_seconds": 15,
            "poll_seconds": 1,
            "max_backups": 4,
            "retention_seconds": 3600,
        }
        for name, value in {
            "topic-providers": {
                "version": 1,
                "providers": [{"provider_id": "alpha", "topic_prefix": URL[:-2]}],
            },
            "topic-worker": self.settings,
            "settings": {
                "torrent_added_verify_mode": "full",
                "pex_enabled": False,
                "download_dir": str(self.dest),
            },
        }.items():
            (self.config / (name + ".json")).write_text(json.dumps(value))
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        command = [
            self.binary,
            "-f",
            "-g",
            str(self.config),
            "-O",
            "-Y",
            "-M",
            "-i",
            "127.0.0.1",
            "-I",
            "::1",
            "-r",
            "127.0.0.1",
            "-p",
            str(self.port),
            "-P",
            str(port()),
        ]
        self.proc = subprocess.Popen(
            command, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL
        )
        self.monitor = worker.Monitor(self.config)
        self.rpc = self.monitor.rpc
        for _ in range(100):
            self.assertIsNone(self.proc.poll())
            try:
                worker.safe_session(self.rpc, self.config)
                return
            except ConnectionRefusedError:
                time.sleep(0.05)
        self.fail("daemon failed to start")

    def stop(self):
        self.monitor.close()
        self.proc.terminate()
        self.proc.wait(10)

    def publish(self, files, url=URL, *, private=True):
        self.server.files = files
        data = b"".join(files.values())
        info = {
            "name": "season",
            "files": [{"length": len(v), "path": [k]} for k, v in files.items()],
            "private": int(private),
            "piece length": PIECE,
            "pieces": b"".join(
                hashlib.sha1(data[i : i + PIECE]).digest()
                for i in range(0, len(data), PIECE)
            ),
        }
        base = f"http://127.0.0.1:{self.server.server_port}/"
        self.inbox.write_bytes(
            encode(
                {
                    "comment": url,
                    "info": info,
                    "url-list": [base],
                    "announce": base + "announce",
                }
            )
        )

    def subscribe(self, upload=False):
        args = {"metainfo": worker.encoded(self.inbox)} if upload else {"filename": URL}
        self.old = self.rpc(
            "torrent_topic_add", **args, download_dir=str(self.dest), paused=True
        )["torrent_added"]["hash_string"]
        row = self.rpc.wait(self.old, 10)
        self.assertEqual(row["left_until_done"], 0)
        self.assertTrue(row["labels"])
        self.rpc("torrent_start", ids=[self.old])
        for _ in range(50):
            if self.rpc.get(self.old)["status"] == 6:
                return
            time.sleep(0.1)
        self.fail("original not seeding")

    def assert_version(self, files):
        self.assertEqual({x.name: x.read_bytes() for x in self.live.iterdir()}, files)
        self.assertEqual(worker.identity(self.live) == self.original, files == OLD)
        self.assertFalse(self.monitor.lock.exists())
        rows = self.rpc(
            "torrent_get", fields=["hash_string", "labels", "download_dir"]
        )["torrents"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["hash_string"] == self.old, files == OLD)
        self.assertTrue(rows[0]["labels"])
        self.assertEqual(Path(rows[0]["download_dir"]), self.dest)

    def add_existing(self):
        self.old = self.rpc(
            "torrent_add",
            metainfo=worker.encoded(self.inbox),
            download_dir=str(self.dest),
            paused=True,
            labels=["Series", "topic/personal"],
        )["torrent_added"]["hash_string"]
        return self.rpc.wait(self.old, 10)

    def toggle(self, enabled):
        return self.rpc(
            "torrent_topic_set", hash_string=self.old, topic_updates=enabled
        )

    def enable_feed(self):
        self.tracker = "https://tracker.example/announce"
        self.settings["atom"] = {
            "alpha": {
                "feeds": ["https://feed.example/index"],
                "trackers": [self.tracker],
                "proxy": None,
                "max_age_seconds": 3600,
                "timeout_seconds": 5,
            }
        }
        self.settings["sources"] = {
            "alpha": {"url_prefix": "https://source.example/", "proxy": None}
        }
        self.monitor.close()
        (self.config / "topic-worker.json").write_text(json.dumps(self.settings))
        self.monitor = worker.Monitor(self.config)
        self.rpc = self.monitor.rpc
        self.sources = self.monitor.sources
        self.raw = self.inbox.read_bytes()
        self.meta = worker.encoded(self.inbox)
        self.digest = self.rpc("torrent_topic_preview", metainfo=self.meta)[
            "hash_string"
        ]

    def index(self, *hashes, age=0, feed_age=0):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - feed_age))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        entries = "".join(
            f'<entry><updated>{stamp}</updated><link href="{URL}"/>'
            f'<link rel="enclosure" href="magnet:?xt=urn:btih:{digest.upper()}'
            f'&amp;tr={self.tracker}&amp;tr=http://bad.example/&amp;ws=https://bad.example/"/></entry>'
            for digest in hashes
        )
        feed = f'<feed xmlns="http://www.w3.org/2005/Atom"><updated>{now}</updated>{entries}</feed>'
        with patch.object(worker, "fetch", return_value=feed.encode()):
            self.sources.refresh()

    def test_source_order_permutations(self):
        names = ("inbox", "magnet", "https")
        for size in range(1, 4):
            for order in permutations(names, size):
                self.settings["source_order"] = {"alpha": list(order)}
                self.enable_feed()
                self.assertEqual("alpha" in self.sources.feeds, "magnet" in order)
                if "magnet" in order:
                    self.index(self.digest)
                # The first available source wins. Include complete failure.
                for failures in range(size + 1):
                    calls = []

                    def receive(source, calls=calls, failures=failures):
                        calls.append(source)
                        if len(calls) <= failures:
                            raise worker.Hold("offline")
                        return self.raw if source == "https" else self.meta

                    self.monitor.db.execute("DELETE FROM cooldown")
                    with (
                        self.subTest(order=order, failures=failures),
                        patch.object(
                            worker, "encoded", side_effect=lambda path: receive("inbox")
                        ),
                        patch.object(
                            worker,
                            "fetch_topic",
                            side_effect=lambda *_: receive("https"),
                        ),
                        patch.object(
                            worker,
                            "resolve_magnet",
                            side_effect=lambda *_: receive("magnet"),
                        ),
                        patch.object(worker, "publish"),
                        patch.object(worker.logger, "warning"),
                    ):
                        if failures == size:
                            with self.assertRaises(worker.Hold):
                                self.sources.resolve("alpha", "42")
                        else:
                            self.assertEqual(
                                self.sources.resolve("alpha", "42")[1], self.meta
                            )
                        self.assertEqual(calls, list(order[: failures + 1]))

    def test_source_order_rejects_invalid_settings(self):
        for order in ([], ["inbox", "inbox"], ["bad"], ["https"], ["magnet"], "inbox"):
            self.monitor.settings["source_order"] = {"alpha": order}
            with self.subTest(order=order), self.assertRaises(worker.Hold):
                worker.Sources(self.monitor)

    def test_source_order_magnet_only_update(self):
        self.settings["source_order"] = {"alpha": ["magnet"]}
        self.publish(OLD, private=False)
        self.enable_feed()
        self.subscribe(upload=True)
        row = self.rpc.get(self.old)
        label = row["labels"][0]
        self.assertTrue(label.endswith("/pending"))
        self.index(self.old, age=60)
        self.monitor.update(row, label)
        self.assertTrue(self.monitor.bound(label, self.old))
        self.publish(NEW, private=False)
        meta = worker.encoded(self.inbox)
        digest = self.rpc("torrent_topic_preview", metainfo=meta)["hash_string"]
        self.index(digest)
        with (
            patch.object(worker, "resolve_magnet", return_value=meta) as magnet,
            patch.object(worker, "fetch_topic") as https,
        ):
            self.monitor.update(row, label)
            magnet.assert_called_once()
            https.assert_not_called()
        self.assert_version(NEW)
        self.assertEqual(self.server.sent, 32768)

    def test_source_order_https_only_url(self):
        self.settings["source_order"] = {"alpha": ["https"]}
        self.settings["request_ttl_seconds"] = 90
        self.enable_feed()
        self.publish(NEW)
        params = {"filename": URL, "download_dir": str(self.dest), "paused": True}
        with (
            patch.object(worker, "fetch_topic", return_value=self.raw) as https,
            patch.object(worker, "fetch") as feed,
        ):
            self.assertEqual(
                self.rpc("torrent_topic_add", **params)["timeout_seconds"], 90
            )
            self.monitor.poll()
            result = self.rpc("torrent_topic_add", **params)
            self.assertEqual(result["torrent_added"]["hash_string"], self.digest)
            feed.assert_not_called()
            https.assert_called_once()

    def test_source_order_inbox_only_url(self):
        self.settings["source_order"] = {"alpha": ["inbox"]}
        self.enable_feed()
        with patch.object(worker, "fetch") as network:
            result = self.rpc(
                "torrent_topic_add",
                filename=URL,
                download_dir=str(self.dest),
                paused=True,
            )
            self.assertEqual(result["torrent_added"]["hash_string"], self.digest)
            self.monitor.poll()
            network.assert_not_called()

    def test_source_order_fallback_cache_does_not_override_primary(self):
        self.settings["source_order"] = {"alpha": ["https", "magnet"]}
        self.enable_feed()
        self.index(self.digest)
        with (
            patch.object(
                worker, "fetch_topic", side_effect=[worker.Hold("offline"), self.raw]
            ) as https,
            patch.object(worker, "resolve_magnet", return_value=self.meta) as magnet,
        ):
            self.assertEqual(
                self.sources.resolve("alpha", "42")[0].parent.name, "magnet"
            )
            self.monitor.db.execute("DELETE FROM cooldown")
            self.assertEqual(
                self.sources.resolve("alpha", "42")[0].parent.name, "https"
            )
            self.assertEqual(https.call_count, 2)
            magnet.assert_called_once()

    def test_atom_url_wait_and_cache(self):
        self.enable_feed()
        self.index(self.digest)
        self.inbox.unlink()

        def add(dest):
            return self.rpc(
                "torrent_topic_add", filename=URL, download_dir=str(dest), paused=True
            )

        with self.assertRaises(worker.Hold):
            add(self.config)
        folder = self.sources.base / "alpha"
        self.assertFalse(list(folder.iterdir()))
        self.assertEqual(add(self.dest)["status"], "resolving")
        with (
            patch.object(worker, "resolve_magnet", return_value=self.meta) as magnet,
            patch.object(worker, "fetch_topic") as remote,
        ):
            self.sources.requests()
            self.assertEqual(
                magnet.call_args.args[2:], (URL, self.digest, [self.tracker], None)
            )
            self.sources.resolve("alpha", "42")
            magnet.assert_called_once()
            remote.assert_not_called()
        self.assertFalse(self.rpc("torrent_get", fields=["id"])["torrents"])
        self.assertEqual(add(self.dest)["torrent_added"]["hash_string"], self.digest)

    def test_atom_inbox_and_conflict(self):
        self.enable_feed()
        self.index(self.digest)
        with (
            patch.object(worker, "resolve_magnet") as magnet,
            patch.object(worker, "fetch_topic") as remote,
        ):
            self.assertEqual(self.sources.resolve("alpha", "42")[0], self.inbox)
            self.index(self.digest, "e" * 40)
            with self.assertRaisesRegex(worker.Hold, "conflicting"):
                self.sources.resolve("alpha", "42")
            self.monitor.db.execute(
                "UPDATE observation SET seen=0 WHERE digest=?", ("e" * 40,)
            )
            self.assertEqual(self.sources.observation("alpha", "42")[0], self.digest)
            magnet.assert_not_called()
            remote.assert_not_called()

    def test_atom_timeout_then_https(self):
        self.enable_feed()
        self.index(self.digest)
        self.inbox.unlink()
        with (
            patch.object(worker, "resolve_magnet", side_effect=worker.Hold("timeout")),
            patch.object(worker, "fetch_topic", return_value=self.raw),
        ):
            self.assertEqual(self.sources.resolve("alpha", "42")[1], self.meta)

    def test_atom_mismatch_and_cooldown(self):
        self.enable_feed()
        self.index("e" * 40)
        self.inbox.unlink()
        with (
            patch.object(worker, "resolve_magnet", return_value=self.meta) as magnet,
            patch.object(worker, "fetch_topic", return_value=self.raw) as remote,
        ):
            for topic in ["42", "42", "43"]:
                with self.assertRaises(worker.Hold):
                    self.sources.resolve("alpha", topic)
            magnet.assert_called_once()
            self.assertEqual(remote.call_count, 2)

    def test_atom_expired_falls_back_to_https(self):
        self.enable_feed()
        self.index("e" * 40, age=7200)
        self.assertIsNotNone(self.sources.observation("alpha", "42"))
        self.monitor.db.execute("UPDATE observation SET seen=0")
        with (
            patch.object(worker, "resolve_magnet") as magnet,
            patch.object(worker, "fetch_topic", return_value=self.raw) as remote,
        ):
            self.assertEqual(self.sources.resolve("alpha", "42")[1], self.meta)
            remote.assert_called_once()
            magnet.assert_not_called()

    def test_atom_gap_does_not_replay_inbox(self):
        self.enable_feed()
        self.sources.settings.pop("sources")
        self.index(self.digest, age=3600, feed_age=3500)
        self.assertGreater(
            self.sources.observation("alpha", "42")[2], time.time() + 3400
        )
        self.monitor.db.execute("UPDATE observation SET seen=0")
        row = self.add_existing()
        self.publish(NEW)
        with self.assertRaisesRegex(worker.Hold, "fresh Atom revision"):
            self.sources.resolve("alpha", "42", row, "topic/alpha/42/pending")
        self.inbox.write_bytes(self.raw)
        self.assertIsNone(
            self.sources.resolve("alpha", "42", row, "topic/alpha/42/pending")
        )

    def test_magnet_route_is_scoped_to_discovery(self):
        self.enable_feed()
        feed = self.settings["atom"]["alpha"]
        route = {"bind_ipv4": "192.0.2.1", "bind_ipv6": "2001:db8::1"}
        feed.update(magnet_bind=route, proxy="http://proxy.example:3128")
        discovery = dict(feed, url=URL)
        with (self.config / "test.owner").open("a") as owner:
            explicit = dict(
                self.settings, routes=ROUTES, proxy_url=feed["proxy"], proxy_bind=route
            )
            for settings, request, expected in [
                (self.settings, discovery, route),
                (self.settings, None, self.settings),
                (explicit, discovery, route),
                (explicit, None, self.settings),
                (
                    dict(explicit, routes=dict(ROUTES, magnet="direct")),
                    discovery,
                    self.settings,
                ),
            ]:
                with (
                    patch.object(subprocess, "Popen", side_effect=Interrupted) as start,
                    self.assertRaises(Interrupted),
                    worker.isolated(settings, owner, request),
                ):
                    self.fail("unexpected helper startup")
                guardian = start.call_args.args[0]
                command = guardian[guardian.index(self.binary) :]
                self.assertEqual(
                    command[command.index("-i") + 1], expected["bind_ipv4"]
                )
                self.assertEqual(
                    command[command.index("-I") + 1], expected["bind_ipv6"]
                )
                self.assertNotIn(feed["proxy"], command)

    def test_invalid_magnet_route(self):
        self.enable_feed()
        for bind in [
            {"bind_ipv4": "192.0.2.1"},
            {"bind_ipv4": "::1", "bind_ipv6": "::1"},
        ]:
            self.monitor.settings["atom"]["alpha"]["magnet_bind"] = bind
            with self.assertRaises(worker.Hold):
                worker.Sources(self.monitor)

    def test_atom_private_update_uses_https(self):
        self.subscribe()
        old = self.inbox.read_bytes()
        self.publish(NEW)
        self.enable_feed()
        # The staging helper must still reach the loopback web seed.
        self.monitor.settings["atom"]["alpha"]["magnet_bind"] = {
            "bind_ipv4": "192.0.2.1",
            "bind_ipv6": "2001:db8::1",
        }
        self.index(self.digest)
        self.inbox.write_bytes(old)
        with (
            patch.object(worker, "resolve_magnet") as magnet,
            patch.object(worker, "fetch_topic", return_value=self.raw) as remote,
        ):
            self.monitor.update(
                self.rpc.get(self.old), self.rpc.get(self.old)["labels"][0]
            )
            self.assert_version(NEW)
            self.assertEqual(self.inbox.read_bytes(), old)
            remote.assert_called_once()
            magnet.assert_not_called()

    def test_atom_rejects_doctype(self):
        self.enable_feed()
        with (
            patch.object(
                worker,
                "fetch",
                return_value=b'<!DOCTYPE feed><feed xmlns="http://www.w3.org/2005/Atom"><updated>2025-01-01T00:00:00Z</updated></feed>',
            ),
            self.assertRaisesRegex(worker.Hold, "invalid Atom feed"),
        ):
            self.sources.parse("alpha", "https://feed.example/index")

    def test_inspector_save_failure(self):
        before = self.add_existing()
        resume = next(
            path for path in self.config.iterdir() if path.name.lower() == "resume"
        )
        backup = resume.rename(self.config / "backup")
        try:
            resume.touch()
            with self.assertRaises(worker.Hold):
                self.toggle(True)
            self.assertEqual(self.rpc.get(self.old)["labels"], before["labels"])
        finally:
            resume.unlink()
            backup.rename(resume)
        self.publish(NEW)
        self.assertEqual(self.toggle(True)["status"], "pending")

    def test_inspector_toggle(self):
        def subscribed():
            return self.rpc("torrent_get", ids=[self.old], fields=["topic_updates"])[
                "torrents"
            ][0]["topic_updates"]

        before = self.add_existing()
        labels = self.toggle(True)["labels"]
        self.assertTrue(subscribed())
        self.assertIn("topic/alpha/42/" + self.old, labels)
        self.assertEqual(self.toggle(True)["labels"], labels)
        self.proc.kill()
        self.proc.wait()
        self.stop()
        self.start()
        self.assertEqual(self.rpc.get(self.old)["labels"], labels)
        self.inbox.unlink()
        for _ in range(2):
            self.assertEqual(self.toggle(False)["labels"], before["labels"])
        self.assertFalse(subscribed())
        self.assertEqual(self.rpc.get(self.old)["status"], 0)
        self.assertEqual(self.server.sent, 0)
        self.assert_version(OLD)

    def test_inspector_rejects_mismatch(self):
        before = self.add_existing()
        self.publish(NEW, URL + "1")
        for enabled in (True, "false", 1, None):
            with self.assertRaises(worker.Hold):
                self.toggle(enabled)
        with self.assertRaises(worker.Hold):
            self.rpc("torrent_topic_set", hash_string="0" * 40, topic_updates=True)
        self.publish(NEW)
        Path(before["torrent_file"]).write_bytes(self.inbox.read_bytes())
        with self.assertRaises(worker.Hold):
            self.toggle(True)
        self.assertEqual(self.rpc.get(self.old)["labels"], before["labels"])
        self.assert_version(OLD)

    def test_inspector_newer_source_requires_proof(self):
        self.add_existing()
        self.publish(NEW)
        result = self.toggle(True)
        self.assertEqual(result["status"], "pending")
        self.assertTrue(result["topic_updates"])
        self.assertEqual(result["hash_string"], self.old)
        self.monitor.poll()
        self.assertIsNone(
            self.monitor.db.execute("SELECT digest FROM binding").fetchone()
        )
        self.assert_version(OLD)

    def test_inspector_subscription_download(self):
        self.add_existing()
        self.toggle(True)
        self.toggle(False)
        self.stop()
        self.start()
        self.publish(NEW)
        self.assertIn("topic/alpha/42/" + self.old, self.toggle(True)["labels"])
        self.rpc("torrent_start", ids=[self.old])
        for _ in range(50):
            if self.rpc.get(self.old)["status"] == 6:
                break
            time.sleep(0.1)
        self.publish(NEW)
        self.monitor.poll()
        self.assert_version(NEW)
        self.assertEqual(self.server.sent, 32768)
        self.old = self.rpc("torrent_get", fields=["hash_string"])["torrents"][0][
            "hash_string"
        ]
        self.assertEqual(
            sorted(self.toggle(False)["labels"]), ["Series", "topic/personal"]
        )

    def test_explicit_payload_routes(self):
        self.subscribe(upload=True)
        settings = self.monitor.settings
        settings.update(
            routes=dict(ROUTES),
            proxy_url=f"http://127.0.0.1:{self.server.server_port}",
            proxy_bind={"bind_ipv4": "127.0.0.1", "bind_ipv6": "::1"},
        )
        self.server.proxied = False
        for mode, files in [("direct", NEW), ("proxy", {**NEW, "four": b"d" * 1024})]:
            settings["routes"]["payload"] = mode
            worker.configure_routes(settings)
            self.publish(files)
            with patch.dict(
                os.environ, {"http_proxy": "http://127.0.0.1:1", "NO_PROXY": "*"}
            ):
                self.monitor.poll()
            self.assert_version(files)
            self.assertEqual(self.server.proxied, mode == "proxy")

    def native(self):
        self.monitor.close()
        self.settings["update_mode"] = "native"
        (self.config / "topic-worker.json").write_text(json.dumps(self.settings))
        self.monitor = worker.Monitor(self.config)
        self.rpc = self.monitor.rpc

    def binding_setup(self, *, dump=None, alias=False):
        self.publish(OLD, url="", private=False)
        self.add_existing()
        self.settings["source_order"] = {"alpha": ["magnet"]}
        self.settings["update_mode"] = "native"
        if dump:
            self.settings["history_dumps"] = {"alpha": str(dump)}
        if alias:
            self.settings["download_dir"] = str(
                Path(os.environ["TR_TEST_ALIAS"]) / self.dest.name
            )
        self.publish(NEW, private=False)
        self.enable_feed()
        self.rows = [{"hash_string": self.old}]
        self.label = "topic/alpha/42/pending"

    def link(self, url):
        return self.rpc(
            "torrent_topic_set", hash_string=self.old, topic_updates=True, topic_url=url
        )

    def finish_binding(self, unregistered=False):
        self.server.unregistered = unregistered
        self.rpc("torrent_start", ids=[self.old])
        for _ in range(60):
            row = self.rpc.get(self.old)
            if row["status"] == 6 and (not unregistered or row["error"] == 2):
                break
            time.sleep(0.1)
        if unregistered:
            self.assertEqual(row["error"], 2)
            self.assertEqual(row["error_string"], "Torrent not registered")
            self.assertFalse(worker.active_seed(dict(row, error=3)))
            self.assertFalse(
                worker.active_seed(dict(row, error_string="access denied"))
            )
        self.server.unregistered = False
        with (
            patch.object(worker, "resolve_magnet", return_value=self.meta) as magnet,
            patch.object(self.sources, "refresh"),
            patch.object(worker, "fetch_topic", side_effect=AssertionError),
        ):
            self.monitor.poll()
            magnet.assert_called_once()
        self.assertIsNone(self.rpc.get(self.old))
        self.assertEqual(self.server.sent, 32768)
        self.assertEqual({x.name: x.read_bytes() for x in self.live.iterdir()}, NEW)
        self.assertEqual(Path(self.rpc.get(self.digest)["download_dir"]), self.dest)

    def test_binding_history(self):
        self.binding_setup()
        self.index(self.old, age=60)
        self.monitor.db.execute("DELETE FROM observation")
        self.enable_feed()
        self.index(self.digest)
        self.sources.index_installed(self.rows)
        self.assertIn(self.label, self.toggle(True)["labels"])
        self.finish_binding(unregistered=True)

    @unittest.skipUnless(os.getenv("TR_TEST_ALIAS"), "needs two bind mounts")
    def test_binding_bind_mount(self):
        self.binding_setup(alias=True)
        self.assertNotEqual(self.monitor.root, self.dest)
        self.assertTrue(self.monitor.root.samefile(self.dest))
        self.index(self.old, age=60)
        self.index(self.digest)
        self.sources.index_installed(self.rows)
        self.toggle(True)
        self.finish_binding(unregistered=True)

    def test_binding_manual(self):
        self.binding_setup()
        self.index(self.digest)
        self.sources.index_installed(self.rows)
        with self.assertRaises(worker.Hold):
            self.toggle(True)
        for url in ["", "http://localhost", URL + "#wrong", URL + "&other=3"]:
            with self.assertRaises(worker.Hold):
                self.link(url)
        self.assertIn("topic/alpha/42/" + self.old, self.link(URL)["labels"])
        self.stop()
        self.start()
        self.sources = self.monitor.sources
        self.finish_binding()

    def test_binding_unverified_label(self):
        self.binding_setup()
        self.index(self.digest)
        row = self.rpc.get(self.old)
        self.assertFalse(row["topic_verified"])
        with self.assertRaisesRegex(worker.Hold, "confirmed external binding"):
            self.sources.resolve("alpha", "42", row, "topic/alpha/42/" + self.old)
        self.link(URL)
        self.assertTrue(self.rpc.get(self.old)["topic_verified"])
        self.toggle(False)
        self.assertFalse(self.rpc.get(self.old)["topic_verified"])

    def test_binding_expiration(self):
        self.binding_setup()
        self.index(self.old)
        self.sources.index_installed(self.rows)
        link = self.config / "topic-links" / self.old
        generation, _, url = link.read_text().splitlines()
        for header in (f"{generation}\n0", f"wrong\n{int(time.time()) + 600}"):
            link.write_text(f"{header}\n{url}")
            with self.assertRaises(worker.Hold):
                self.toggle(True)
        self.monitor.db.execute("UPDATE history SET seen=0")
        self.monitor.db.execute("DELETE FROM observation")
        self.index(self.digest)
        self.sources.index_installed(self.rows)
        self.assertFalse(link.exists())

    def test_binding_snapshot(self):
        dump = self.config / "history.xml"
        self.binding_setup(dump=dump)
        dump.write_text(
            f'<root><torrent id="42"><torrent hash="{self.digest}"/><old hash="{self.old.upper()}"/></torrent></root>'
        )
        self.sources.index_installed(self.rows)
        self.assertIn(self.label, self.toggle(True)["labels"])
        with self.assertRaises(worker.Hold):
            self.sources.resolve("alpha", "42", self.rpc.get(self.old), self.label)
        self.index(self.digest)
        self.finish_binding()

    def test_binding_no_guess(self):
        dump = self.config / "history.xml"
        self.binding_setup(dump=dump)
        dump.write_text("<root/>")
        self.index(self.old)
        self.sources.index_installed(self.rows)
        with self.assertRaises(worker.Hold):
            self.link(URL + "1")
        dump.write_text(
            f'<root><torrent id="43"><old hash="{self.old}"/></torrent></root>'
        )
        self.sources.index_installed(self.rows)
        with self.assertRaises(worker.Hold):
            self.toggle(True)
        dump.unlink()
        self.sources.index_installed(self.rows)
        with self.assertRaises(worker.Hold):
            self.toggle(True)
        with self.assertRaisesRegex(worker.Hold, "conflicting topic history"):
            self.sources.resolve(
                "alpha", "43", self.rpc.get(self.old), "topic/alpha/43/pending"
            )
        self.monitor.db.execute("DELETE FROM history")
        for raw in [
            f'<root><torrent id="42"><old hash="{self.old}"/><del/></torrent></root>',
            "<broken>",
            f'<!DOCTYPE root><root><torrent id="42"><old hash="{self.old}"/></torrent></root>',
        ]:
            dump.write_text(raw)
            self.sources.index_installed(self.rows)
            with self.assertRaises(worker.Hold):
                self.toggle(True)
        self.assertEqual(self.server.sent, 0)

    def test_native_existing(self):
        self.native()
        self.add_existing()
        self.toggle(True)
        self.rpc("torrent_start", ids=[self.old])
        for _ in range(50):
            if self.rpc.get(self.old)["status"] == 6:
                break
            time.sleep(0.1)
        self.publish(NEW)
        with patch.object(worker, "stage", side_effect=AssertionError):
            self.monitor.poll()
        self.assertEqual(self.server.sent, 32768)
        self.assertEqual(worker.identity(self.live), self.original)
        self.assertFalse(list(self.dest.glob(".topic-*")))
        self.assertEqual({x.name: x.read_bytes() for x in self.live.iterdir()}, NEW)
        self.assertIsNone(self.rpc.get(self.old))
        self.assertFalse(self.monitor.lock.exists())
        self.stop()
        self.start()
        (row,) = self.rpc("torrent_get", fields=worker.FIELDS)["torrents"]
        self.assertIn("Series", row["labels"])
        self.assertEqual(row["left_until_done"], 0)
        self.assertNotEqual(row["status"], 0)

    def test_native_rollback(self):
        self.native()
        self.subscribe()
        self.publish(NEW)
        resume = self.monitor.resume

        def fail_new(digest):
            if digest != self.old:
                raise worker.Hold("failed")
            resume(digest)

        with patch.object(self.monitor, "resume", side_effect=fail_new):
            self.monitor.poll()
        self.assert_version(OLD)

    def test_native_interrupted_add(self):
        self.native()
        self.subscribe()
        self.publish(NEW)
        add = self.rpc.add

        def interrupted(*args):
            add(*args)
            raise Interrupted

        with (
            patch.object(self.rpc, "add", side_effect=interrupted),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.restart()
        self.assert_version(OLD)

    def interrupt_unlock(self, job):
        worker.Monitor.unlock(self.monitor, job)
        raise Interrupted

    def test_native_worker_restart(self):
        self.native()
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.monitor, "unlock", side_effect=self.interrupt_unlock),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.assertFalse(self.monitor.lock.exists())
        self.native()
        self.monitor.recover()
        self.monitor.recover()
        self.assertIsNone(self.rpc.get(self.old))
        self.assertEqual(self.server.sent, 32768)
        self.assertEqual(worker.identity(self.live), self.original)

    def test_native_timeout_after_restart(self):
        self.native()
        self.subscribe()
        self.publish(NEW)
        self.server.gate = threading.Event()
        self.server.release = threading.Event()
        self.addCleanup(self.server.release.set)
        with (
            patch.object(self.monitor, "unlock", side_effect=self.interrupt_unlock),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.native()
        with (
            patch.object(worker.time, "time", return_value=time.time() + 60),
            self.assertRaisesRegex(worker.Hold, "timed out"),
        ):
            self.monitor.recover()
        self.server.release.set()
        self.assertFalse(self.monitor.lock.exists())
        self.assertFalse(self.monitor.db.execute("SELECT 1 FROM journal").fetchone())
        self.assertIsNotNone(self.rpc.get(self.old))
        self.assertNotEqual(self.rpc.get(self.old)["status"], 0)
        self.assertEqual(len(self.rpc("torrent_get", fields=["id"])["torrents"]), 1)

    def test_native_user_intervention(self):
        self.native()
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.monitor, "unlock", side_effect=self.interrupt_unlock),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.toggle(False)
        with self.assertRaises(worker.Hold):
            self.monitor.recover()
        self.assertFalse(self.monitor.lock.exists())
        self.assertFalse(self.rpc.get(self.old)["labels"])
        self.assertEqual(len(self.rpc("torrent_get", fields=["id"])["torrents"]), 2)

    def test_native_changed_shared_piece(self):
        self.native()
        self.subscribe()
        self.publish({**NEW, "two": OLD["two"][:-1] + b"x"})
        self.monitor.poll()
        self.assertFalse(self.monitor.lock.exists())
        rows = self.rpc("torrent_get", fields=["status"])["torrents"]
        self.assertEqual([row["status"] for row in rows], [0, 0])
        self.assertTrue(self.rpc.get(self.old)["left_until_done"])

    def test_native_aligned(self):
        self.native()
        aligned = {"one": b"a" * (PIECE * 2)}
        (self.live / "two").unlink()
        (self.live / "one").write_bytes(aligned["one"])
        self.publish(aligned)
        self.subscribe()
        self.publish({**aligned, "three": NEW["three"]})
        self.monitor.poll()
        self.assertIsNone(self.rpc.get(self.old))
        self.assertEqual(self.server.sent, len(NEW["three"]))

    def test_native_changed_content(self):
        self.native()
        self.subscribe()
        self.publish({**NEW, "one": b"x" * len(OLD["one"])})
        self.monitor.poll()
        self.assert_version(OLD)
        self.assertEqual(self.server.sent, 0)

    def test_download(self):
        self.subscribe(upload=True)
        self.publish(NEW)
        self.monitor.poll()
        self.monitor.poll()
        self.assert_version(NEW)
        self.assertEqual(self.server.sent, 32768)
        (backup,) = self.dest.glob(".topic-*/season")
        self.assertEqual(worker.identity(backup), self.original)
        self.assertEqual({x.name: x.read_bytes() for x in backup.iterdir()}, OLD)

        self.monitor.db.execute("UPDATE backups SET expires=0")
        self.monitor.expire_backups()
        self.assertFalse(backup.exists())
        self.proc.kill()
        self.proc.wait()
        self.stop()
        self.start()
        self.assert_version(NEW)
        rows = self.rpc("torrent_get", fields=["status"])["torrents"]
        self.assertNotEqual(rows[0]["status"], 0)

    def test_pending_file(self):
        meta = worker.encoded(self.inbox)
        self.inbox.unlink()
        self.old = self.rpc(
            "torrent_topic_add", metainfo=meta, download_dir=str(self.dest), paused=True
        )["torrent_added"]["hash_string"]
        row = self.rpc.wait(self.old, 10)
        self.assertTrue(row["labels"][0].endswith("/pending"))

        def status():
            return self.rpc("torrent_get", fields=["topic_status"])["torrents"][0][
                "topic_status"
            ]

        self.assertEqual(status(), "unknown")
        self.publish(NEW)
        self.monitor.poll()
        self.assertIsNone(
            self.monitor.db.execute("SELECT digest FROM binding").fetchone()
        )
        self.assertEqual(status(), "waiting")
        self.publish(OLD)
        self.monitor.poll()
        self.assertEqual(
            self.monitor.db.execute("SELECT digest FROM binding").fetchone(),
            (self.old,),
        )

        self.assertEqual(status(), "confirmed")
        self.assertEqual(self.rpc.get(self.old)["labels"], row["labels"])
        self.monitor.publish_status(self.old, row["labels"][0], True)
        self.assertEqual(status(), "held")
        path = self.config / "topic-status" / self.old
        path.write_text(path.read_text().replace("/42/", "/43/"))
        self.assertEqual(status(), "unknown")
        path.write_text("1\n" + row["labels"][0] + "\nconfirmed")
        self.assertEqual(status(), "unknown")

    def test_wrong_destination(self):
        with self.assertRaises(worker.Hold):
            self.rpc(
                "torrent_topic_add",
                filename=URL,
                download_dir=str(self.config),
                paused=True,
            )

    def test_reject(self):
        with self.assertRaises(worker.Hold):
            self.rpc("torrent_topic_add", filename=URL + "3")
        self.subscribe()
        self.publish(NEW, URL + "1")
        self.monitor.poll()
        self.publish({**NEW, "one": b"x" * 36500})
        self.monitor.poll()
        self.assertEqual(list(self.dest.glob(".topic-*")), [])
        self.assert_version(OLD)
        self.assertEqual(self.server.sent, 0)

    def test_worker_killed_during_download(self):
        self.subscribe()
        self.publish(NEW)
        self.server.gate = threading.Event()
        self.server.release = threading.Event()
        self.monitor.close()
        child = subprocess.Popen(
            [sys.executable, worker.__file__, str(self.config), "--once"]
        )
        try:
            self.assertTrue(self.server.gate.wait(15))
        finally:
            child.kill()
            child.wait()
            self.server.release.set()
        self.monitor = worker.Monitor(self.config)
        self.rpc = self.monitor.rpc
        for _ in range(150):
            try:
                self.monitor.recover()
                break
            except BlockingIOError:
                time.sleep(0.1)
        self.assertEqual(list(self.dest.glob(".topic-*")), [])
        self.assert_version(OLD)

    def test_unsubscribe(self):
        self.subscribe()
        with self.assertRaises(worker.Hold):
            self.rpc(
                "torrent_set", ids=[self.old], labels=["topic/alpha/55/" + self.old]
            )
        self.rpc("torrent_set", ids=[self.old], labels=[])
        self.publish(NEW)
        self.monitor.poll()
        self.assertEqual(self.server.sent, 0)
        self.assertFalse(self.rpc.get(self.old)["labels"])
        self.assertEqual(worker.identity(self.live), self.original)

    def test_rpc_failure(self):
        self.subscribe()
        self.publish(NEW)
        with patch.object(
            self.rpc, "add", side_effect=worker.Hold("simulated RPC failure")
        ):
            self.monitor.poll()
        self.assert_version(OLD)
        self.assertEqual(list(self.dest.glob(".topic-*")), [])

    def restart(self):
        with self.assertRaises(worker.Hold):
            worker.RPC(self.port)("torrent_start", ids=[self.old])
        self.proc.kill()
        self.proc.wait()
        self.stop()
        self.start()
        self.monitor.recover()
        self.monitor.recover()

    def test_kill_during_candidate_add(self):
        self.subscribe()
        self.publish(NEW)
        orig = self.rpc.add

        def kill(*a):
            orig(*a)
            self.proc.kill()
            self.proc.wait()
            raise Interrupted

        with (
            patch.object(self.rpc, "add", side_effect=kill),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.stop()
        self.start()
        self.monitor.recover()
        self.monitor.recover()
        self.rpc("torrent_stop", ids=[self.old])
        self.assert_version(OLD)

    def test_interrupt_reservation_promotion(self):
        self.subscribe()
        self.publish(NEW)
        fence = self.monitor.fence

        def interrupt(job):
            if job.get("promoting"):
                raise Interrupted
            fence(job)

        with (
            patch.object(self.monitor, "fence", side_effect=interrupt),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.restart()
        self.assert_version(OLD)

    def test_unrecognized_add_keeps_both_trees(self):
        self.subscribe()
        self.publish(NEW)
        add = self.rpc.add

        def interrupt(*args):
            add(*args)
            raise Interrupted

        with (
            patch.object(self.rpc, "add", side_effect=interrupt),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        get = self.rpc.get

        def unrecognized(digest):
            row = get(digest)
            if digest != self.old:
                row.update(
                    labels=[], status=0, torrent_file=get(self.old)["torrent_file"]
                )
            return row

        with (
            patch.object(self.rpc, "get", side_effect=unrecognized),
            self.assertRaisesRegex(worker.Hold, "unrecognized incomplete add"),
        ):
            self.monitor.recover()
        self.assertTrue(self.monitor.lock.exists())
        (backup,) = self.dest.glob(".topic-*/season")
        self.assertEqual(worker.identity(backup), self.original)
        self.assertTrue((self.live / "three").exists())
        self.monitor.recover()
        self.assert_version(OLD)

    def test_move_during_staging(self):
        self.check_move("stage")

    def test_move_before_reservation(self):
        self.check_move("fence")

    def check_move(self, step):
        self.subscribe()
        self.publish(NEW)

        self.monitor.settings["max_backups"] = 1
        fence = self.monitor.fence

        def move(*args):
            self.rpc(
                "torrent_set_location",
                ids=[self.old],
                location=str(self.dest / "other"),
                move=True,
            )
            for _ in range(50):
                if not self.live.exists():
                    break
                time.sleep(0.1)
            self.assertFalse(self.live.exists())
            if step == "fence":
                return fence(*args)
            raise worker.Hold("cancel")

        with patch.object(
            worker if step == "stage" else self.monitor, step, side_effect=move
        ):
            self.monitor.poll()
        self.assertFalse(self.monitor.lock.exists())
        self.assertEqual(self.monitor.backup_count(), 0)
        moved = self.dest / "other" / "season"
        self.assertEqual({x.name: x.read_bytes() for x in moved.iterdir()}, OLD)
        for _ in range(2):
            self.monitor.poll()
        self.assertEqual(
            self.monitor.db.execute("select phase from journal").fetchall(), []
        )

    def test_daemon_restart_during_preparation(self):
        self.subscribe()
        self.publish(NEW)
        orig = self.monitor.fence

        def crash(job):
            orig(job)
            self.proc.kill()
            self.proc.wait()
            raise Interrupted

        with (
            patch.object(self.monitor, "fence", side_effect=crash),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()

        self.proc = subprocess.Popen(
            self.proc.args, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL
        )
        for _ in range(100):
            try:
                worker.safe_session(self.rpc, self.config)
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        self.monitor.recover()
        for _ in range(50):
            if self.rpc.get(self.old)["status"] == 6:
                break
            time.sleep(0.1)
        self.assertEqual(self.rpc.get(self.old)["status"], 6)
        self.assert_version(OLD)

    def test_pause_before_reservation(self):
        self.subscribe()
        self.publish(NEW)
        orig = self.monitor.fence

        def pause(job):
            self.rpc("torrent_stop", ids=[self.old])
            self.rpc.wait(self.old, 10)
            orig(job)
            raise Interrupted

        with (
            patch.object(self.monitor, "fence", side_effect=pause),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.assertEqual(self.rpc.get(self.old)["status"], 0)
        self.monitor.close()
        self.monitor = worker.Monitor(self.config)
        self.rpc = self.monitor.rpc
        self.monitor.recover()
        self.assertEqual(self.rpc.get(self.old)["status"], 0)
        self.assert_version(OLD)

    def test_interrupted_exchange(self):
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.rpc, "add", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.restart()
        self.assert_version(OLD)

    def test_interrupted_before_resume(self):
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.monitor, "verify", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.restart()
        self.assert_version(OLD)

    def test_stale_journal_preserves_both_versions(self):
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.rpc, "add", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.monitor.db.execute("UPDATE journal SET phase='preparing'")
        with self.assertRaises(worker.Hold):
            self.monitor.recover()
        (backup,) = self.dest.glob(".topic-*/season")
        self.assertEqual(worker.identity(backup), self.original)
        self.assertTrue((self.live / "three").exists())
        self.monitor.db.execute("UPDATE journal SET phase='prepared'")
        self.monitor.recover()
        self.assert_version(OLD)

    def test_rejoin_recheck(self):
        monitor = worker.Monitor.__new__(worker.Monitor)
        monitor.root = self.dest
        monitor.settings = self.settings
        with patch.object(worker, "RPC") as rpc:
            monitor.rpc = rpc
            rpc.get.return_value = {
                "hash_string": "a",
                "download_dir": str(self.dest),
                "status": 2,
            }
            rpc.wait.return_value = {
                **rpc.get.return_value,
                "status": 0,
                "left_until_done": 0,
                "wanted": [True],
            }
            monitor.verify("a")
            rpc.assert_not_called()
            rpc.wait.assert_called_once()

    def test_interrupted_commit(self):
        self.subscribe()
        self.publish(NEW)
        with (
            patch.object(self.monitor, "complete", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.monitor.poll()
        self.restart()
        self.assert_version(NEW)


if __name__ == "__main__":
    unittest.main()
