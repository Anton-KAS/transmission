"""Inspect final Noble artifacts in the disposable builder, then record provenance."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile


def run(*command):
    return subprocess.check_output(command, text=True).strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


out = Path("../artifacts")
identity = json.loads(Path("../identity.json").read_text())
version = identity["debianVersion"]
tag = identity["tag"]


def check_web(root):
    files = {"index.html", "transmission-app.js.LEGAL.txt", "images/apple-touch-icon.png", "images/favicon.ico", "images/favicon.svg"}
    for ext in ("js", "css"):
        name = f"transmission-app.{ext}"
        files.update([name, name + ".map"])
        sources = json.loads((root / (name + ".map")).read_text())["sources"]
        assert all(not s.startswith("/") and ":" not in s for s in sources), sources
    actual = set()
    for path in root.rglob("*"):
        assert not path.is_symlink(), path
        if not path.is_dir():
            actual.add(str(path.relative_to(root)))
    assert files == actual, files ^ actual
    js = (root / "transmission-app.js").read_text()
    assert identity["display"] in js
    return js


programs = {"daemon": ["daemon"], "cli": ["cli", "create", "edit", "remote", "show"], "common": []}
assert len(list(out.glob("*.deb"))) == len(programs)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for name, tools in programs.items():
        package = f"transmission-{name}"
        deb = out / f"{package}_{version}_amd64.deb"
        assert run("dpkg-deb", "-f", deb, "Package") == package
        assert run("dpkg-deb", "-f", deb, "Version") == version
        assert run("dpkg-deb", "-f", deb, "Architecture") == "amd64"
        if tools:
            depends = run("dpkg-deb", "-f", deb, "Depends").split(", ")
            assert f"transmission-common (= {version})" in depends, depends
        run("dpkg-deb", "-x", deb, root)
        for tool in tools:
            binary = root / f"usr/bin/transmission-{tool}"
            assert (root / f"usr/share/man/man1/{binary.name}.1.gz").is_file()
            libs = run("ldd", binary)
            assert "not found" not in libs and "libQt" not in libs and "libgtk" not in libs, libs
            if tool == "daemon":
                assert "libsystemd.so" in libs
                run("dpkg-deb", "-e", deb, root / "control")
                assert set((root / "control/conffiles").read_text().splitlines()) == {
                    "/etc/default/transmission-daemon", "/etc/init.d/transmission-daemon",
                    "/etc/transmission-daemon/settings.json", "/etc/transmission-daemon/README.config",
                }
    assert (root / "usr/share/doc/transmission-common/copyright").is_file()
    standard = check_web(root / "usr/share/transmission/public_html")
    with tarfile.open(out / f"transmission-web-{tag}.tar.gz") as archive:
        archive.extractall(root / "standalone", filter="data")
    assert check_web(root / "standalone") != standard
    rpc = run("node", "release/check-build.mjs", "../identity.json",
              root / "usr/bin/transmission-daemon", root / "usr/bin/transmission-remote")

manifest = {
    **identity,
    "target": "ubuntu-24.04-amd64",
    "tested": {"daemon": identity["display"], "rpc": int(rpc)},
    "builder": os.environ["BUILD_IMAGE"],
    "sourceDateEpoch": int(os.environ["SOURCE_DATE_EPOCH"]),
    "node": run("node", "--version"),
    "npm": run("npm", "--version"),
    "npmLockSha256": digest(Path("web/package-lock.json")),
    "packages": dict(line.split("\t") for line in run("dpkg-query", "-W").splitlines()),
    "submodules": {path: sha for sha, path in
                   (line.split(" ", 1) for line in Path("/modules").read_text().splitlines())},
    "sha256": {p.name: digest(p) for p in out.iterdir()},
}
(out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
