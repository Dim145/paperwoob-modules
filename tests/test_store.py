"""The store tool: following woob's git, building, signing."""

from __future__ import annotations

import configparser
import hashlib
import io
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import store
from conftest import Woob

NOW = datetime(2026, 12, 30, 17, 0, tzinfo=UTC)
LATER = datetime(2027, 1, 15, 5, 17, tzinfo=UTC)

Locked = Callable[[Path], store.Locked]
AddPatch = Callable[..., None]

needs_gpg = pytest.mark.skipif(
    shutil.which("gpg") is None or shutil.which("gpgv") is None, reason="needs gpg and gpgv"
)


# --------------------------------------------------------------------------- following woob


def test_first_sync_locks_the_commit(root: Path, woob: Woob, locked: Locked) -> None:
    commit, changed = store.sync(root, now=NOW)
    assert (commit, changed) == (woob.first, ["demo"])
    assert locked(root).commit == woob.first
    assert locked(root).version == "202612301700"
    assert (root / "modules/demo/browser.py").read_text() == "TIMEOUT = 1\nRETRIES = 0\n"
    store.check(root)


def test_commits_elsewhere_in_woob_change_nothing(root: Path, woob: Woob, locked: Locked) -> None:
    store.sync(root, now=NOW)
    before = locked(root)
    (woob.directory / "README").write_text("unrelated")
    woob.commit()
    _, changed = store.sync(root, now=LATER)
    assert changed == []
    assert locked(root) == before


def test_a_module_change_gives_a_new_version(root: Path, woob: Woob, locked: Locked) -> None:
    store.sync(root, now=NOW)
    before = store.load_lock(root)
    woob.write("browser.py", "TIMEOUT = 9\nRETRIES = 0\n")
    commit = woob.commit()
    _, changed = store.sync(root, now=LATER)
    assert changed == ["demo"]
    assert locked(root).commit == commit
    assert locked(root).version == "202701150517"
    assert f"{before['demo'].commit}...{commit}" in store.summary(root, before, changed)


def test_sync_can_target_one_commit(root: Path, woob: Woob, locked: Locked) -> None:
    woob.write("browser.py", "TIMEOUT = 9\nRETRIES = 0\n")
    woob.commit()
    store.sync(root, commit=woob.first, now=NOW)
    assert locked(root).commit == woob.first
    assert "TIMEOUT = 1" in (root / "modules/demo/browser.py").read_text()


def test_versions_always_increase() -> None:
    assert store.next_version(None, NOW) == "202612301700"
    assert store.next_version("202612301700", NOW) == "202612301701"
    assert store.next_version("202701150517", NOW) == "202701150518"


def test_patches_are_applied_and_checked(
    root: Path, woob: Woob, locked: Locked, add_patch: AddPatch
) -> None:
    store.sync(root, now=NOW)
    add_patch("TIMEOUT = 1", "TIMEOUT = 60")
    with pytest.raises(store.StoreError, match="keep-upstream"):
        store.check(root)
    woob.write("browser.py", "TIMEOUT = 2\nRETRIES = 0\n")
    woob.commit()
    store.sync(root, keep_upstream=True, now=LATER)
    assert locked(root).commit == woob.first
    assert locked(root).version == "202701150517"
    assert "TIMEOUT = 60" in (root / "modules/demo/browser.py").read_text()
    store.check(root)


def test_a_patch_that_no_longer_applies_stops_everything(
    root: Path, woob: Woob, add_patch: AddPatch
) -> None:
    add_patch("TIMEOUT = 1", "TIMEOUT = 60")
    store.sync(root, now=NOW)
    before = (root / "store.lock.json").read_text()
    woob.write("browser.py", "TIMEOUT = 30\nRETRIES = 0\n")
    woob.commit()
    with pytest.raises(store.StoreError, match="no longer applies"):
        store.sync(root, now=LATER)
    assert (root / "store.lock.json").read_text() == before
    assert "TIMEOUT = 60" in (root / "modules/demo/browser.py").read_text()


def test_a_patch_cannot_leave_its_module(root: Path, woob: Woob) -> None:
    patch = root / "patches" / "demo" / "0001-test.patch"
    patch.parent.mkdir(parents=True)
    patch.write_text("--- /dev/null\n+++ b/modules/other/evil.py\n@@ -0,0 +1 @@\n+x = 1\n")
    with pytest.raises(store.StoreError, match="outside modules/demo"):
        store.sync(root, now=NOW)


def test_links_in_woob_are_refused(root: Path, woob: Woob) -> None:
    (woob.directory / "modules/demo/link.py").symlink_to("/etc/passwd")
    woob.commit()
    with pytest.raises(store.StoreError, match="unexpected file"):
        store.sync(root, now=NOW)


def test_a_module_missing_from_woob_is_an_error(root: Path) -> None:
    config = root / "store.toml"
    config.write_text(config.read_text().replace('"demo"', '"demo", "gone"'))
    with pytest.raises(store.StoreError, match="'gone' is not in woob"):
        store.sync(root, now=NOW)


def test_a_module_can_leave_the_store(root: Path) -> None:
    store.sync(root, now=NOW)
    config = root / "store.toml"
    config.write_text(config.read_text().replace('["demo"]', "[]"))
    before = store.load_lock(root)
    _, changed = store.sync(root, now=LATER)
    assert changed == ["demo"]
    assert not (root / "modules/demo").exists()
    assert "removed" in store.summary(root, before, changed)


# --------------------------------------------------------------------------- building


@pytest.fixture
def keyring(root: Path) -> Path:
    path = root / "keyring" / "trusted.gpg"
    path.parent.mkdir()
    path.write_bytes(b"public key")
    (path.parent / "key_update").write_text("202612301200\n")
    return path


def test_build_writes_a_woob_repository(root: Path, keyring: Path, tmp_path: Path) -> None:
    store.sync(root, now=NOW)
    out = tmp_path / "site"
    store.build(root, out, now=LATER)
    index = configparser.RawConfigParser()
    index.read(out / "modules.list")
    assert index.defaults()["update"] == "202701150517"
    assert index.defaults()["key_update"] == "202612301200"
    assert index.sections() == ["demo"]
    entry = index["demo"]
    assert entry["version"] == "202612301700"
    assert entry["capabilities"] == "CapDocument"
    assert entry["dependencies"] == "other"
    assert entry["maintainer"] == "Someone <someone@example.invalid>"
    assert entry["woob_spec"] == "~=3.5"
    assert (out / "demo.png").read_text() == "not really a picture"
    assert (out / "licenses" / "LGPL-3.0.txt").is_file()


def test_archives_are_reproducible_and_dated(root: Path) -> None:
    store.sync(root, now=NOW)
    tree = store.read_tree(root / "modules/demo")
    archive = store.make_archive("demo", "202612301700", tree)
    assert archive == store.make_archive("demo", "202612301700", tree)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = tar.getmembers()
    assert members[0].name == "demo"
    assert {member.mtime for member in members} == {int(NOW.timestamp())}
    assert all(member.isreg() or member.isdir() for member in members)
    names = {member.name for member in members}
    assert "demo/module.py" in names
    assert "demo/favicon.png" not in names


def test_edited_modules_are_refused(root: Path, keyring: Path, tmp_path: Path) -> None:
    store.sync(root, now=NOW)
    (root / "modules/demo/browser.py").write_text("TIMEOUT = 3\n")
    with pytest.raises(store.StoreError, match="never edit it by hand"):
        store.build(root, tmp_path / "site", now=NOW)


def test_nothing_is_built_without_a_key(root: Path, tmp_path: Path) -> None:
    store.sync(root, now=NOW)
    with pytest.raises(store.StoreError, match="new-signing-key"):
        store.build(root, tmp_path / "site", now=NOW)


# --------------------------------------------------------------------------- signing


@pytest.fixture
def new_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], bytes]]:
    """Creates a signing key in a new GnuPG home; returns the public key."""
    homes = []

    def create() -> bytes:
        # Short name: gpg-agent sockets live in the home directory.
        home = tempfile.mkdtemp(prefix="k")
        homes.append(home)
        monkeypatch.setenv("GNUPGHOME", home)
        base = ["gpg", "--batch", "--quiet", "--passphrase", ""]
        subprocess.run([*base, "--quick-gen-key", "Test", "ed25519", "sign", "never"], check=True)
        return subprocess.run([*base, "--export"], check=True, capture_output=True).stdout

    yield create
    for home in homes:
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], check=False)
        shutil.rmtree(home, ignore_errors=True)


@needs_gpg
def test_signed_store(
    root: Path, keyring: Path, tmp_path: Path, new_key: Callable[[], bytes]
) -> None:
    keyring.write_bytes(new_key())
    store.sync(root, now=NOW)
    out = tmp_path / "site"
    store.build(root, out, now=NOW)
    store.sign(root, out)
    assert store.verify(root, out) == hashlib.sha256(keyring.read_bytes()).hexdigest()
    signatures = {path.name for path in out.glob("*.sig")}
    assert signatures == {"modules.list.sig", "trusted.gpg.sig", "demo.tar.gz.sig"}

    archive = out / "demo.tar.gz"
    original = archive.read_bytes()
    archive.write_bytes(original + b"x")
    with pytest.raises(store.StoreError):
        store.verify(root, out)
    archive.write_bytes(original)

    # Another key, even with valid signatures, is not the store's.
    new_key()
    subprocess.run(
        ["gpg", "--batch", "--yes", "--output", f"{archive}.sig", "--detach-sign", str(archive)],
        check=True,
    )
    with pytest.raises(store.StoreError):
        store.verify(root, out)


# --------------------------------------------------------------------------- official store


def test_modules_published_by_woob_can_leave(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store.sync(root, now=NOW)
    tree = store.read_tree(root / "modules/demo")
    archive = store.make_archive("demo", "202701010000", tree)
    answers = {"https://store.example.invalid/demo.tar.gz": archive}
    monkeypatch.setattr("urllib.request.urlopen", lambda url, timeout: io.BytesIO(answers[url]))
    assert store.redundant(root) == ["demo"]
    answers["https://store.example.invalid/demo.tar.gz"] = store.make_archive(
        "demo", "202701010000", {**tree, "browser.py": b"TIMEOUT = 0\n"}
    )
    assert store.redundant(root) == []
