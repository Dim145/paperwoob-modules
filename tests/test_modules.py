"""Every published module, loaded by the woob version of the paperwoob image."""

from __future__ import annotations

import re
import tomllib
from importlib.metadata import version

import pytest
import store
from conftest import REPOSITORY
from woob.core.modules import LoadedModule, ModulesLoader
from woob.tools.packaging import parse_requirements

CONFIG = store.load_config(REPOSITORY)
MODULES = REPOSITORY / "modules"


@pytest.fixture(scope="module")
def loader() -> ModulesLoader:
    return ModulesLoader(str(MODULES), version("woob"))


def test_modules_match_the_lock() -> None:
    assert set(store.checked_lock(REPOSITORY)) == set(CONFIG.modules)


@pytest.mark.parametrize("name", CONFIG.modules)
def test_module_loads_and_is_described_correctly(name: str, loader: ModulesLoader) -> None:
    module: LoadedModule = loader.get_or_load_module(name)
    info = store.metadata(store.read_tree(MODULES / name))
    assert module.name == name
    assert info.description == module.description
    assert info.maintainer == module.maintainer
    assert info.license == module.license
    assert info.dependencies == tuple(module.dependencies)
    capabilities = {capability.__name__ for capability in module.iter_caps()}
    assert "CapDocument" in info.capabilities
    assert set(info.capabilities) <= capabilities
    assert module.config  # its parameters can be read


@pytest.mark.parametrize("name", CONFIG.modules)
def test_module_runs_in_the_paperwoob_image(name: str) -> None:
    requirements = parse_requirements(MODULES / name / "requirements.txt")
    allowed = tomllib.loads((REPOSITORY / "store.toml").read_text())["modules"]["requirements"]
    assert set(requirements) <= set(allowed), "library missing from the paperwoob image"
    spec = requirements.get("woob")
    assert spec is None or version("woob") in spec
    published = store.metadata(store.read_tree(MODULES / name)).woob_spec
    assert published == str(spec or "")


@pytest.mark.parametrize("name", CONFIG.modules)
def test_dependencies_are_known(name: str) -> None:
    """A dependency must come from this store or from the official one: list it here."""
    from_official: set[str] = set()
    info = store.metadata(store.read_tree(MODULES / name))
    assert set(info.dependencies) <= set(CONFIG.modules) | from_official


@pytest.mark.parametrize("name", CONFIG.modules)
def test_jose_is_only_used_to_read_tokens(name: str) -> None:
    """paperwoob's ``jose`` neither verifies nor signs: refuse a module that would."""
    for path, content in store.read_tree(MODULES / name).items():
        if path.endswith(".py"):
            used = set(re.findall(rb"\bjwt\.(\w+)", content))
            assert used <= {b"get_unverified_claims", b"get_unverified_header"}, path
