"""A deployment may reach the forge by another address than the manifest spells (an ssh alias that only
works on a developer's machine). It maps one to the other with git's own url.<base>.insteadOf, set in its
environment; the service then follows the manifest's spelling without any address in code."""
import pytest

from app.manifest import ProjectSpec
from app.registry import Registry, RegistryError
from app.writer import edit_file
from tests.test_registry_writer import live, origin, remote_file  # noqa: F401  (origin is a fixture)

ALIAS = "ssh://forge-alias/acme/"


@pytest.fixture()
def mapped(origin, monkeypatch):  # noqa: F811
    """This environment maps the alias onto the folder holding the bare repository."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{origin.parent}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", ALIAS)
    return ALIAS + origin.name


def test_a_cached_clone_follows_the_manifest_to_the_same_repository_by_another_name(tmp_path, origin, mapped):  # noqa: F811
    Registry([ProjectSpec(key="demo", repo=str(origin))], tmp_path / "cache").ensure_clone("demo")
    reg = Registry([ProjectSpec(key="demo", repo=mapped)], tmp_path / "cache")
    project = reg.refresh("demo")
    assert project.git("config", "--get", "remote.origin.url") == mapped
    edit_file(reg, "demo", "PRODUCT.MD", live("1.1.1"), "through the alias")
    assert "| 1.1.1 | Login | Live |" in remote_file(origin, "main")


def test_a_new_clone_uses_the_manifest_spelling(tmp_path, origin, mapped):  # noqa: F811
    project = Registry([ProjectSpec(key="demo", repo=mapped)], tmp_path / "cache").refresh("demo")
    assert project.git("config", "--get", "remote.origin.url") == mapped


def test_a_different_repository_is_still_refused(tmp_path, origin, mapped):  # noqa: F811
    Registry([ProjectSpec(key="demo", repo=str(origin))], tmp_path / "cache").ensure_clone("demo")
    other = Registry([ProjectSpec(key="demo", repo=ALIAS + "elsewhere.git")], tmp_path / "cache")
    with pytest.raises(RegistryError, match="cache clone points"):
        other.ensure_clone("demo")
