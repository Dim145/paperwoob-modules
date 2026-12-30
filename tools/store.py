#!/usr/bin/env python3
"""Follow woob's git repository and build a signed woob module repository.

Only the standard library, ``git`` and GnuPG are used, and **no module code is
ever imported or run here**: the jobs holding a write token or the signing key
only run this file. Module code runs in the tests, without any secret.

Commands:

* ``sync``: take the modules from woob's git, apply ``patches/``, update
  ``modules/`` and ``store.lock.json``;
* ``check``: prove that ``modules/`` is exactly the locked commits + patches;
* ``build DIR``: write the unsigned repository (index, archives, keyring);
* ``sign DIR``: sign every file with the key of ``keyring/trusted.gpg``;
* ``verify DIR``: check the result as a client does;
* ``official``: list modules whose fix is now in the official woob store.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import Final

ROOT: Final = Path(__file__).resolve().parent.parent

INDEX: Final = "modules.list"
KEYRING: Final = "trusted.gpg"
STAMP: Final = "%Y%m%d%H%M"
MAX_DOWNLOAD: Final = 8 * 1024**2

_NAME_RE: Final = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_COMMIT_RE: Final = re.compile(r"[0-9a-f]{40}\Z")
_PATH_RE: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*\Z")
_WOOB_SPEC_RE: Final = re.compile(r"woob\s*([~=<>!][~=<>!0-9.,*\s]*)?\Z")

#: Files of a module: relative POSIX path -> content.
Tree = dict[str, bytes]


class StoreError(Exception):
    """The operation must stop; the message says why."""


@dataclass(frozen=True, slots=True)
class Config:
    name: str
    maintainer: str
    upstream: str
    branch: str
    official: str
    modules: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Locked:
    """Where the published files of a module come from."""

    commit: str
    version: str
    sha256: str


@dataclass(frozen=True, slots=True)
class Metadata:
    description: str
    maintainer: str
    license: str
    capabilities: tuple[str, ...]
    dependencies: tuple[str, ...]
    woob_spec: str


# --------------------------------------------------------------------------- files


def load_config(root: Path) -> Config:
    data = tomllib.loads((root / "store.toml").read_text("utf-8"))
    names = tuple(data["modules"]["names"])
    invalid = [name for name in names if not _NAME_RE.match(name)]
    if invalid or len(set(names)) != len(names):
        raise StoreError(f"store.toml: invalid or duplicate module names {invalid or names}")
    return Config(
        name=data["store"]["name"],
        maintainer=data["store"]["maintainer"],
        upstream=data["upstream"]["repository"],
        branch=data["upstream"]["branch"],
        official=data["upstream"]["official_store"],
        modules=names,
    )


def load_lock(root: Path) -> dict[str, Locked]:
    path = root / "store.lock.json"
    if not path.is_file():
        return {}
    return {name: Locked(**entry) for name, entry in json.loads(path.read_text("utf-8")).items()}


def save_lock(root: Path, lock: dict[str, Locked]) -> None:
    data = {name: asdict(lock[name]) for name in sorted(lock)}
    (root / "store.lock.json").write_text(json.dumps(data, indent=2) + "\n", "utf-8")


def read_tree(directory: Path) -> Tree:
    tree: Tree = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise StoreError(f"{path}: links are refused")
        if path.is_file():
            tree[relative.as_posix()] = path.read_bytes()
    return tree


def write_tree(directory: Path, tree: Tree) -> None:
    if directory.exists():
        shutil.rmtree(directory)
    for name, content in tree.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def digest(tree: Tree) -> str:
    """SHA-256 of the paths and contents of a module."""
    lines = (f"{hashlib.sha256(tree[name]).hexdigest()}  {name}\n" for name in sorted(tree))
    return hashlib.sha256("".join(lines).encode()).hexdigest()


# --------------------------------------------------------------------------- upstream


def _git(*args: str, cwd: Path) -> bytes:
    env = {
        **os.environ,
        # The result must not depend on the configuration of the machine.
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CEILING_DIRECTORIES": str(cwd.parent),
    }
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, check=False)
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise StoreError(f"git {args[0]} failed: {message}")
    return result.stdout


class Upstream:
    """Read-only view of woob's git repository, fetched on demand."""

    def __init__(self, url: str, workdir: Path) -> None:
        self._dir = workdir / "upstream"
        self._dir.mkdir()
        _git("init", "--quiet", cwd=self._dir)
        _git("remote", "add", "origin", url, cwd=self._dir)

    def resolve(self, ref: str) -> str:
        """Fetch a branch or a full commit id; return the commit id."""
        _git("fetch", "--quiet", "--depth=1", "--filter=blob:none", "origin", ref, cwd=self._dir)
        return _git("rev-parse", "FETCH_HEAD^{commit}", cwd=self._dir).decode().strip()

    def module(self, commit: str, name: str) -> Tree:
        prefix = f"modules/{name}/"
        listing = _git("ls-tree", "-r", "-z", commit, prefix, cwd=self._dir).decode("utf-8")
        tree: Tree = {}
        for line in filter(None, listing.split("\0")):
            details, path = line.split("\t", 1)
            mode, _kind, blob = details.split()
            relative = path.removeprefix(prefix)
            if mode not in {"100644", "100755"} or not _PATH_RE.match(relative):
                raise StoreError(f"{path}: unexpected file in woob's repository (mode {mode})")
            tree[relative] = _git("cat-file", "blob", blob, cwd=self._dir)
        if "__init__.py" not in tree:
            raise StoreError(f"module {name!r} is not in woob's repository at {commit}")
        return tree


def patches(root: Path, name: str) -> list[Path]:
    return sorted((root / "patches" / name).glob("*.patch"))


def patched(root: Path, name: str, tree: Tree) -> Tree:
    """``tree`` with ``patches/<name>/*.patch`` applied, in order."""
    files = patches(root, name)
    if not files:
        return tree
    with tempfile.TemporaryDirectory(prefix="store-patch-") as tmp:
        work = Path(tmp)
        write_tree(work / "modules" / name, tree)
        for patch in files:
            try:
                _git("apply", "--whitespace=nowarn", str(patch.resolve()), cwd=work)
            except StoreError as exc:
                raise StoreError(
                    f"{patch.relative_to(root)} no longer applies: woob changed the same code. "
                    f"Update or remove the patch.\n{exc}"
                ) from None
        everything = read_tree(work)
        result = read_tree(work / "modules" / name)
    if len(everything) != len(result):
        raise StoreError(f"a patch of {name!r} writes outside modules/{name}/")
    return result


@contextmanager
def _upstream(config: Config) -> Iterator[Upstream]:
    with tempfile.TemporaryDirectory(prefix="store-") as tmp:
        yield Upstream(config.upstream, Path(tmp))


def next_version(previous: str | None, now: datetime) -> str:
    """Versions are UTC time stamps, like woob's, and always increase."""
    stamp = now.astimezone(UTC).strftime(STAMP)
    if previous is not None and stamp <= previous:
        later = datetime.strptime(previous, STAMP).replace(tzinfo=UTC) + timedelta(minutes=1)
        return later.strftime(STAMP)
    return stamp


def sync(
    root: Path, *, commit: str | None = None, keep_upstream: bool = False, now: datetime
) -> tuple[str, list[str]]:
    """Update ``modules/`` and the lock; return the commit used and what changed."""
    config, lock = load_config(root), load_lock(root)
    updated: dict[str, Locked] = {}
    trees: dict[str, Tree] = {}
    with _upstream(config) as upstream:
        head = "" if keep_upstream else upstream.resolve(commit or config.branch)
        for name in config.modules:
            previous = lock.get(name)
            if keep_upstream:
                if previous is None:
                    raise StoreError(f"module {name!r} is not in store.lock.json yet")
                source = upstream.resolve(previous.commit)
            else:
                source = head
            tree = trees[name] = patched(root, name, upstream.module(source, name))
            sha256 = digest(tree)
            if previous is not None and previous.sha256 == sha256:
                updated[name] = previous
            else:
                version = next_version(previous.version if previous else None, now)
                updated[name] = Locked(commit=source, version=version, sha256=sha256)
    # Nothing is written before every module succeeded.
    for name, tree in trees.items():
        write_tree(root / "modules" / name, tree)
    for directory in (root / "modules").iterdir():
        if directory.is_dir() and directory.name not in trees:
            shutil.rmtree(directory)
    save_lock(root, updated)
    names = sorted(updated.keys() | lock.keys())
    return head, [name for name in names if updated.get(name) != lock.get(name)]


def check(root: Path) -> None:
    config, lock = load_config(root), checked_lock(root)
    with _upstream(config) as upstream:
        for name in config.modules:
            entry = lock[name]
            source = upstream.resolve(entry.commit)
            expected = patched(root, name, upstream.module(source, name))
            if digest(expected) != entry.sha256:
                raise StoreError(
                    f"modules/{name} is not woob's commit {entry.commit} with patches/{name}: "
                    "change the patches, then run 'sync --keep-upstream'"
                )


def summary(root: Path, before: dict[str, Locked], changed: Sequence[str]) -> str:
    """Markdown for the pull request: what to review, and where it comes from."""
    config, lock = load_config(root), load_lock(root)
    web = config.upstream.removesuffix(".git")
    lines = []
    for name in changed:
        new, old = lock.get(name), before.get(name)
        if new is None:
            lines.append(f"- **{name}**: removed from the store")
            continue
        origin = f"[woob history]({web}/-/commits/{new.commit}/modules/{name})"
        if old is not None and old.commit != new.commit:
            origin += f", [compare]({web}/-/compare/{old.commit}...{new.commit})"
        ours = len(patches(root, name))
        lines.append(f"- **{name}** `{new.version}`: {origin}; {ours} patch(es) of ours applied")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- metadata


def _assignments(node: ast.ClassDef) -> dict[str, object]:
    values: dict[str, object] = {}
    for item in node.body:
        if isinstance(item, ast.Assign) and len(item.targets) == 1:
            target = item.targets[0]
            if isinstance(target, ast.Name):
                try:
                    values[target.id] = ast.literal_eval(item.value)
                except ValueError:
                    continue
    return values


def metadata(tree: Tree) -> Metadata:
    """Read a module's description from its source, without importing it."""
    for node in ast.parse(tree["module.py"]).body:
        if not isinstance(node, ast.ClassDef):
            continue
        values = _assignments(node)
        if "NAME" not in values:
            continue
        bases = [base.id for base in node.bases if isinstance(base, ast.Name)]
        dependencies = values.get("DEPENDENCIES", ())
        if not isinstance(dependencies, tuple | list):
            raise StoreError(f"{values['NAME']}: unreadable DEPENDENCIES")
        email = values.get("EMAIL")
        return Metadata(
            description=str(values.get("DESCRIPTION", "")),
            maintainer=str(values.get("MAINTAINER", "")) + (f" <{email}>" if email else ""),
            license=str(values.get("LICENSE", "")),
            capabilities=tuple(sorted(name for name in bases if name.startswith("Cap"))),
            dependencies=tuple(str(item) for item in dependencies),
            woob_spec=_woob_spec(tree.get("requirements.txt", b"").decode("utf-8")),
        )
    raise StoreError("no module class found in module.py")


def _woob_spec(requirements: str) -> str:
    for line in requirements.splitlines():
        if match := _WOOB_SPEC_RE.match(line.split("#", 1)[0].strip()):
            return "".join((match[1] or "").split())
    return ""


# --------------------------------------------------------------------------- repository


def checked_lock(root: Path) -> dict[str, Locked]:
    """The lock, once ``modules/`` has been compared with it."""
    config, lock = load_config(root), load_lock(root)
    if set(lock) != set(config.modules):
        raise StoreError("store.lock.json and store.toml list different modules: run 'sync'")
    for name, entry in lock.items():
        if not _COMMIT_RE.match(entry.commit):
            raise StoreError(f"{name}: invalid commit in store.lock.json")
        if digest(read_tree(root / "modules" / name)) != entry.sha256:
            raise StoreError(
                f"modules/{name} differs from store.lock.json: never edit it by hand, "
                "change patches/ and run 'sync --keep-upstream'"
            )
    return lock


def make_archive(name: str, version: str, tree: Tree) -> bytes:
    """Reproducible ``<name>.tar.gz``. Clients compare the file times with the version."""
    mtime = int(datetime.strptime(version, STAMP).replace(tzinfo=UTC).timestamp())
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        directories = {PurePosixPath(name)}
        for path in tree:
            directories.update((PurePosixPath(name) / path).parents)
        for directory in sorted(directories - {PurePosixPath(".")}):
            info = tarfile.TarInfo(str(directory))
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, mtime
            tar.addfile(info)
        for path in sorted(tree):
            if path.endswith(".png"):
                continue  # like woob: the icon is served next to the archive
            info = tarfile.TarInfo(f"{name}/{path}")
            info.size, info.mode, info.mtime = len(tree[path]), 0o644, mtime
            tar.addfile(info, io.BytesIO(tree[path]))
    return gzip.compress(plain.getvalue(), mtime=0)


def build(root: Path, out: Path, *, now: datetime) -> None:
    config, lock = load_config(root), checked_lock(root)
    keyring = root / "keyring" / KEYRING
    if not keyring.is_file():
        raise StoreError("keyring/trusted.gpg is missing: run scripts/new-signing-key.sh first")
    if out.exists():
        raise StoreError(f"{out} already exists")
    out.mkdir(parents=True)
    index = configparser.RawConfigParser()
    index["DEFAULT"] = {
        "name": config.name,
        "update": now.astimezone(UTC).strftime(STAMP),
        "maintainer": config.maintainer,
        "signed": "1",
        "key_update": (root / "keyring" / "key_update").read_text("ascii").strip(),
    }
    for name in sorted(lock):
        tree = read_tree(root / "modules" / name)
        info = metadata(tree)
        index[name] = {
            "version": lock[name].version,
            "capabilities": " ".join(info.capabilities),
            "dependencies": " ".join(info.dependencies),
            "description": info.description,
            "maintainer": info.maintainer,
            "license": info.license,
            "icon": "",
            "woob_spec": info.woob_spec,
        }
        (out / f"{name}.tar.gz").write_bytes(make_archive(name, lock[name].version, tree))
        if "favicon.png" in tree:
            (out / f"{name}.png").write_bytes(tree["favicon.png"])
    with (out / INDEX).open("w", encoding="utf-8") as file:
        index.write(file)
    shutil.copyfile(keyring, out / KEYRING)
    shutil.copytree(root / "LICENSES", out / "licenses")


# --------------------------------------------------------------------------- signatures


def _tool(*command: str) -> str:
    try:
        result = subprocess.run(command, capture_output=True, check=False)
    except FileNotFoundError:
        raise StoreError(f"{command[0]} is not installed") from None
    if result.returncode != 0:
        raise StoreError(f"{command[0]}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8", "replace")


def key_fingerprint(keyring: Path) -> str:
    """Fingerprint of the only key of the store's keyring."""
    listing = _tool("gpg", "--batch", "--show-keys", "--with-colons", str(keyring))
    rows = [line.split(":") for line in listing.splitlines()]
    keys = [following[9] for row, following in pairwise(rows) if row[0] == "pub"]
    if len(keys) != 1:
        raise StoreError(f"{keyring}: exactly one key expected, {len(keys)} found")
    return keys[0]


def signed_files(out: Path) -> list[Path]:
    return [out / KEYRING, out / INDEX, *sorted(out.glob("*.tar.gz"))]


def sign(root: Path, out: Path) -> None:
    fingerprint = key_fingerprint(root / "keyring" / KEYRING)
    for path in signed_files(out):
        _tool(
            "gpg", "--batch", "--yes", "--local-user", fingerprint,
            "--output", f"{path}.sig", "--detach-sign", str(path),
        )  # fmt: skip


def verify(root: Path, out: Path) -> str:
    """Check a signed repository against ``keyring/``; return the keyring's SHA-256."""
    keyring = root / "keyring" / KEYRING
    if (out / KEYRING).read_bytes() != keyring.read_bytes():
        raise StoreError("the published keyring is not keyring/trusted.gpg")
    fingerprint = key_fingerprint(keyring)
    with tempfile.TemporaryDirectory(prefix="store-gpgv-") as home:
        for path in signed_files(out):
            status = _tool(
                "gpgv", "--homedir", home, "--status-fd", "1",
                "--keyring", str(keyring.resolve()), f"{path}.sig", str(path),
            )  # fmt: skip
            if f"VALIDSIG {fingerprint} " not in status:
                raise StoreError(f"{path.name}: not signed by {fingerprint}")
    lock = checked_lock(root)
    index = configparser.RawConfigParser()
    index.read(out / INDEX, "utf-8")
    archives = {path.name.removesuffix(".tar.gz") for path in out.glob("*.tar.gz")}
    if not set(index.sections()) == archives == set(lock):
        raise StoreError("the index, the archives and store.lock.json list different modules")
    for name, entry in lock.items():
        if index[name]["version"] != entry.version:
            raise StoreError(f"{name}: the index announces another version than store.lock.json")
    return hashlib.sha256(keyring.read_bytes()).hexdigest()


# --------------------------------------------------------------------------- official store


def _official_tree(base: str, name: str) -> Tree | None:
    """The module published by woob. Unsigned reading: only used to inform."""
    if not base.startswith("https://"):
        raise StoreError("the official store must be an https:// address")
    try:
        with urllib.request.urlopen(f"{base}{name}.tar.gz", timeout=30) as response:
            data = response.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise StoreError(f"official store: HTTP {exc.code} for {name}") from None
    except OSError as exc:
        raise StoreError(f"official store unreachable ({exc})") from None
    if len(data) > MAX_DOWNLOAD:
        raise StoreError(f"official store: the archive of {name} is too large")
    tree: Tree = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            content = tar.extractfile(member) if member.isreg() else None
            if content is not None and not member.name.endswith(".pyc"):
                tree[member.name.removeprefix(f"{name}/")] = content.read(MAX_DOWNLOAD)
    return tree


def redundant(root: Path) -> list[str]:
    """Modules whose official version is now the same as ours."""
    config, result = load_config(root), []
    for name in config.modules:
        ours = read_tree(root / "modules" / name)
        ours = {path: data for path, data in ours.items() if not path.endswith(".png")}
        if _official_tree(config.official, name) == ours:
            result.append(name)
    return result


# --------------------------------------------------------------------------- command line


def _output(**values: str) -> None:
    """Outputs of a GitHub Actions step, when there is one."""
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as file:
            file.writelines(f"{name}={value}\n" for name, value in values.items())


def _run(args: argparse.Namespace) -> None:
    root: Path = args.root
    now = datetime.now(UTC)
    if args.command == "sync":
        if args.commit and not _COMMIT_RE.match(args.commit):
            raise StoreError("--commit needs a full commit id")
        before = load_lock(root)
        commit, changed = sync(root, commit=args.commit, keep_upstream=args.keep_upstream, now=now)
        text = summary(root, before, changed)
        if args.summary:
            args.summary.write_text(text, "utf-8")
        print(text if changed else "Nothing changed.")
        _output(commit=commit, changed=str(bool(changed)).lower())
    elif args.command == "check":
        check(root)
        print("modules/ matches the locked woob commits and patches/.")
    elif args.command == "build":
        build(root, args.directory, now=now)
    elif args.command == "sign":
        sign(root, args.directory)
    elif args.command == "verify":
        print(f"Valid. SHA-256 of the keyring: {verify(root, args.directory)}")
    elif args.command == "official":
        names = redundant(root)
        print("\n".join(names) if names else "No module can leave the store yet.")
        _output(modules=" ".join(names))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the paperwoob module store.")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("sync", help="update modules/ from woob's git and patches/")
    source = command.add_mutually_exclusive_group()
    source.add_argument("--commit", help="woob commit to use instead of the branch")
    source.add_argument(
        "--keep-upstream", action="store_true", help="same woob commits: after changing a patch"
    )
    command.add_argument("--summary", type=Path, help="write the changes to this Markdown file")
    commands.add_parser("check", help="compare modules/ with woob's git and patches/")
    for name, text in (
        ("build", "write the unsigned repository"),
        ("sign", "sign a built repository"),
        ("verify", "check a signed repository"),
    ):
        commands.add_parser(name, help=text).add_argument("directory", type=Path)
    commands.add_parser("official", help="list modules the official store now provides")
    try:
        _run(parser.parse_args(argv))
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
