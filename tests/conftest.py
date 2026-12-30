"""Shared fixtures. No test connects to a customer portal."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import store

REPOSITORY = Path(__file__).resolve().parent.parent

MODULE = """
from woob.tools.backend import Module
from woob.capabilities.bill import CapDocument

class DemoModule(Module, CapDocument):
    NAME = "demo"
    DESCRIPTION = "Demo portal"
    MAINTAINER = "Someone"
    EMAIL = "someone@example.invalid"
    LICENSE = "LGPLv3+"
    DEPENDENCIES = ("other",)
"""


def git(directory: Path, *args: str) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    command = ["git", *identity, "-c", "commit.gpgsign=false", *args]
    return subprocess.run(
        command, cwd=directory, check=True, capture_output=True, text=True
    ).stdout.strip()


class Woob:
    """A small git repository standing in for woob's."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir()
        git(directory, "init", "--quiet", "--initial-branch=master")
        git(directory, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.write("__init__.py", "from .module import DemoModule\n")
        self.write("module.py", MODULE)
        self.write("browser.py", "TIMEOUT = 1\nRETRIES = 0\n")
        self.write("requirements.txt", "woob ~= 3.5\n")
        self.write("favicon.png", "not really a picture")
        self.first = self.commit()

    def write(self, name: str, content: str) -> None:
        path = self.directory / "modules" / "demo" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, "utf-8")

    def commit(self) -> str:
        git(self.directory, "add", "--all")
        git(self.directory, "commit", "--quiet", "--message", "change")
        return git(self.directory, "rev-parse", "HEAD")


@pytest.fixture
def woob(tmp_path: Path) -> Woob:
    return Woob(tmp_path / "woob")


@pytest.fixture
def root(tmp_path: Path, woob: Woob) -> Path:
    """A store following the module ``demo`` of the fake woob repository."""
    directory = tmp_path / "store"
    (directory / "modules").mkdir(parents=True)
    (directory / "LICENSES").mkdir()
    (directory / "LICENSES" / "LGPL-3.0.txt").write_text("licence", "utf-8")
    (directory / "store.toml").write_text(
        f"""
[store]
name = "test"
maintainer = "tests"
[upstream]
repository = "file://{woob.directory}"
branch = "master"
official_store = "https://store.example.invalid/"
[modules]
names = ["demo"]
""",
        "utf-8",
    )
    return directory


@pytest.fixture
def add_patch(root: Path) -> Callable[[str, str], None]:
    def add(old: str, new: str, path: str = "modules/demo/browser.py") -> None:
        target = root / "patches" / "demo" / "0001-test.patch"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"A reason.\n\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,2 +1,2 @@\n-{old}\n+{new}\n RETRIES = 0\n",
            "utf-8",
        )

    return add


@pytest.fixture
def locked() -> Callable[[Path], store.Locked]:
    return lambda root: store.load_lock(root)["demo"]
