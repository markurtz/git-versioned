# Copyright 2026 markurtz
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


"""Unit tests for the Hatchling, setuptools and Maturin integrations."""

from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.version.source.plugin.interface import VersionSourceInterface

from gitversioned import plugins
from gitversioned.config import Config
from gitversioned.plugins import build_package, hatchling, maturin, resolve_for_build
from gitversioned.plugins import setuptools as setuptools_plugin
from gitversioned.plugins.hatchling import (
    GitVersionedBuildHook,
    GitVersionedVersionSource,
)
from gitversioned.targets import module_version
from tests.conftest import RepoBuilder

PYPROJECT = (
    '[build-system]\nrequires = ["hatchling", "gitversioned>=0.4"]\n'
    'build-backend = "hatchling.build"\n\n'
    '[project]\nname = "acme"\ndynamic = ["version"]\n'
)
MODULE = "src/acme/version.py"


@pytest.fixture
def project(repo: RepoBuilder) -> RepoBuilder:
    """A dynamic Python project tagged v1.2.0 with a crate beside it."""
    repo.commit(
        "feat: package",
        {
            "pyproject.toml": PYPROJECT,
            "src/acme/__init__.py": "",
            "Cargo.toml": '[package]\nname = "acme"\nversion = "0.0.0"\n',
            ".gitignore": "version.py\n",
        },
    )
    repo.tag("v1.2.0")
    return repo


class TestBuildPackage:
    """Naming the package a build folder belongs to."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("folder", "expected"),
        [
            (".", None),
            ("packages/core", "core"),
            ("packages/core/python", "core"),
            ("packages/core-extras", None),
            ("packages", None),
        ],
    )
    def test_invocation(
        self, tmp_path: Path, folder: str, expected: str | None
    ) -> None:
        """A folder at or below a package's folder belongs to that package."""
        config = Config(
            root=tmp_path,
            packages={"core": {"path": "packages/core"}, "web": {"path": "web"}},
        )
        assert build_package(config, (tmp_path / folder).resolve()) == expected


class TestResolveForBuild:
    """Resolving the version for a build and writing the generated module."""

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder) -> None:
        """The module is written once and the tree stays clean."""
        resolved, changes = resolve_for_build(project.path)
        assert (resolved.version.pep440(), resolved.type) == ("1.2.0", "release")
        assert [(item.path, item.new, item.written) for item in changes] == [
            (MODULE, "1.2.0", True)
        ]
        assert module_version(project.read(MODULE)) == "1.2.0"
        again, unchanged = resolve_for_build(str(project.path))
        assert again.version == resolved.version
        assert [(item.written, item.diff) for item in unchanged] == [(False, "")]

    @pytest.mark.sanity
    def test_without_writing(self, project: RepoBuilder) -> None:
        """With writing off, or without a module, nothing is written."""
        _resolved, changes = resolve_for_build(project.path, write=False)
        assert changes == []
        assert not (project.path / MODULE).exists()
        project.write("pyproject.toml", '[project]\nname = "acme"\nversion = "1"\n')
        assert resolve_for_build(project.path)[1] == []

    @pytest.mark.sanity
    def test_packages(self, project: RepoBuilder) -> None:
        """A build folder under a package with its own tag follows that tag."""
        project.commit(
            "feat: core",
            {
                "gitversioned.toml": (
                    '[packages.core]\npath = "packages/core"\ntag = "core-v{version}"\n'
                ),
                "packages/core/pyproject.toml": PYPROJECT.replace("acme", "core"),
                "packages/core/src/core/__init__.py": "",
            },
        )
        project.tag("core-v0.3.0")
        resolved, changes = resolve_for_build(project.path / "packages" / "core")
        assert resolved.version.pep440() == "0.3.0"
        assert [item.path for item in changes] == ["src/core/version.py"]
        assert not (project.path / MODULE).exists()

    @pytest.mark.regression
    def test_sdist_keeps_its_module(self, tmp_path: Path) -> None:
        """An unpacked sdist keeps the module it ships while the version matches."""
        (tmp_path / "PKG-INFO").write_text("Version: 1.2.0\n", encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
        module = tmp_path / MODULE
        module.parent.mkdir(parents=True)
        shipped = '__version__ = version = "1.2.0"\n__tag__ = "v1.2.0"\n'
        module.write_text(shipped, encoding="utf-8")
        resolved, changes = resolve_for_build(tmp_path)
        assert resolved.source == "sdist"
        assert changes[0].written is False
        assert module.read_text(encoding="utf-8") == shipped
        module.write_text('__version__ = "0.9.0"\n', encoding="utf-8")
        assert resolve_for_build(tmp_path)[1][0].written is True
        assert module_version(module.read_text(encoding="utf-8")) == "1.2.0"


class TestGitVersionedVersionSource:
    """The Hatchling version source."""

    @pytest.fixture
    def valid_instances(self, project: RepoBuilder) -> GitVersionedVersionSource:
        """A version source for the project."""
        return GitVersionedVersionSource(str(project.path), {})

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A Hatchling version source registered under the project's name."""
        assert issubclass(GitVersionedVersionSource, VersionSourceInterface)
        assert GitVersionedVersionSource.PLUGIN_NAME == "gitversioned"
        assert list(
            inspect.signature(GitVersionedVersionSource.get_version_data).parameters
        ) == ["self"]
        assert list(
            inspect.signature(GitVersionedVersionSource.set_version).parameters
        ) == ["self", "version", "version_data"]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: GitVersionedVersionSource, project: RepoBuilder
    ) -> None:
        """Hatchling hands over the project folder and the plugin's settings."""
        assert valid_instances.root == str(project.path)
        assert valid_instances.config == {}

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The folder and the settings are required."""
        with pytest.raises(TypeError):
            GitVersionedVersionSource()  # ty: ignore[missing-argument]

    @pytest.mark.smoke
    def test_get_version_data(
        self, valid_instances: GitVersionedVersionSource, project: RepoBuilder
    ) -> None:
        """The version is given in PEP 440 form and the module is written."""
        assert valid_instances.get_version_data() == {"version": "1.2.0"}
        assert module_version(project.read(MODULE)) == "1.2.0"

    @pytest.mark.sanity
    def test_set_version(self, valid_instances: GitVersionedVersionSource) -> None:
        """Setting a version is refused, since tags are the source of truth."""
        with pytest.raises(NotImplementedError, match="create a tag instead"):
            valid_instances.set_version("2.0.0", {})


class TestGitVersionedBuildHook:
    """The Hatchling build hook."""

    @pytest.fixture
    def valid_instances(self, project: RepoBuilder) -> GitVersionedBuildHook:
        """A build hook for the project's wheel."""
        return GitVersionedBuildHook(
            str(project.path), {}, cast("Any", None), cast("Any", None), "dist", "wheel"
        )

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A Hatchling build hook registered under the project's name."""
        assert issubclass(GitVersionedBuildHook, BuildHookInterface)
        assert GitVersionedBuildHook.PLUGIN_NAME == "gitversioned"
        assert list(inspect.signature(GitVersionedBuildHook.initialize).parameters) == [
            "self",
            "version",
            "build_data",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: GitVersionedBuildHook, project: RepoBuilder
    ) -> None:
        """Hatchling hands over the project folder and the build target."""
        assert valid_instances.root == str(project.path)
        assert valid_instances.target_name == "wheel"

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Hatchling's own arguments are required."""
        with pytest.raises(TypeError):
            GitVersionedBuildHook("folder", {})  # ty: ignore[missing-argument]

    @pytest.mark.smoke
    def test_initialize(
        self, valid_instances: GitVersionedBuildHook, project: RepoBuilder
    ) -> None:
        """The ignored module is written and added to the build once."""
        build_data: dict[str, Any] = {}
        valid_instances.initialize("standard", build_data)
        assert build_data == {"artifacts": [MODULE]}
        assert module_version(project.read(MODULE)) == "1.2.0"
        valid_instances.initialize("standard", build_data)
        assert build_data == {"artifacts": [MODULE]}


class TestHatchRegisterVersionSource:
    """Registering the version source."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Hatchling is given the version source class."""
        assert hatchling.hatch_register_version_source() is GitVersionedVersionSource


class TestHatchRegisterBuildHook:
    """Registering the build hook."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Hatchling is given the build hook class."""
        assert hatchling.hatch_register_build_hook() is GitVersionedBuildHook


def distribution(version: str | None = None) -> Any:
    """Build a stand-in for a setuptools distribution."""
    return SimpleNamespace(metadata=SimpleNamespace(version=version))


class TestSetupKeyword:
    """The ``setup(gitversioned=True)`` keyword."""

    @pytest.mark.smoke
    def test_invocation(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A true value sets the version from git and writes the module."""
        monkeypatch.chdir(project.path)
        dist = distribution()
        setuptools_plugin.setup_keyword(dist, "gitversioned", True)
        assert dist.metadata.version == "1.2.0"
        assert module_version(project.read(MODULE)) == "1.2.0"

    @pytest.mark.sanity
    @pytest.mark.parametrize("value", [False, None, 0, ""])
    def test_invalid(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch, value: object
    ) -> None:
        """A false value leaves the distribution alone."""
        monkeypatch.chdir(project.path)
        dist = distribution()
        setuptools_plugin.setup_keyword(dist, "gitversioned", value)
        assert dist.metadata.version is None


class TestFinalizeDistributionOptions:
    """The setuptools hook that runs for every build."""

    @pytest.mark.smoke
    @pytest.mark.parametrize("version", [None, "0.0.0"])
    def test_invocation(
        self,
        project: RepoBuilder,
        monkeypatch: pytest.MonkeyPatch,
        version: str | None,
    ) -> None:
        """A project that lists gitversioned gets its version from git."""
        monkeypatch.chdir(project.path)
        dist = distribution(version)
        setuptools_plugin.finalize_distribution_options(dist)
        assert dist.metadata.version == "1.2.0"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("pyproject", "version", "expected"),
        [
            (PYPROJECT, "3.0.0", "3.0.0"),
            ('[build-system]\nrequires = ["setuptools"]\n', None, None),
            ("broken [", None, None),
            (None, None, None),
        ],
        ids=["static-version", "not-opted-in", "broken", "no-pyproject"],
    )
    def test_invalid(
        self,
        project: RepoBuilder,
        monkeypatch: pytest.MonkeyPatch,
        pyproject: str | None,
        version: str | None,
        expected: str | None,
    ) -> None:
        """A set version or a project that did not opt in is left alone."""
        monkeypatch.chdir(project.path)
        if pyproject is None:
            (project.path / "pyproject.toml").unlink()
        else:
            project.write("pyproject.toml", pyproject)
        dist = distribution(version)
        setuptools_plugin.finalize_distribution_options(dist)
        assert dist.metadata.version == expected


class FakeMaturin:
    """A stand-in for maturin's backend that records the manifest it sees."""

    def __init__(self, manifest: Path) -> None:
        self.manifest = manifest
        self.seen: list[tuple[str, str]] = []

    def __getattr__(self, name: str) -> Any:
        def hook(*arguments: object) -> Any:
            self.seen.append((name, self.manifest.read_text(encoding="utf-8")))
            return ["maturin>=1.0"] if name.startswith("get_requires") else name

        return hook


class TestStamped:
    """Stamping every target for the length of a build."""

    @pytest.mark.smoke
    def test_invocation(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Inside the context files hold the version; tracked ones are restored."""
        before = project.read("Cargo.toml")
        monkeypatch.chdir(project.path)
        with maturin.stamped() as version:
            assert version == "1.2.0"
            assert 'version = "1.2.0"' in project.read("Cargo.toml")
            assert module_version(project.read(MODULE)) == "1.2.0"
        assert project.read("Cargo.toml") == before
        assert module_version(project.read(MODULE)) == "1.2.0"

    @pytest.mark.sanity
    def test_restores_after_a_failure(self, project: RepoBuilder) -> None:
        """A failing build still gets its manifest back."""
        before = project.read("Cargo.toml")
        with pytest.raises(RuntimeError), maturin.stamped(project.path):
            raise RuntimeError("build failed")
        assert project.read("Cargo.toml") == before

    @pytest.mark.sanity
    def test_packages(self, project: RepoBuilder) -> None:
        """A package with its own tag stamps only its own folder."""
        project.commit(
            "feat: core",
            {
                "gitversioned.toml": (
                    '[packages.core]\npath = "core"\ntag = "core-v{version}"\n'
                ),
                "core/Cargo.toml": '[package]\nname = "core"\nversion = "0.0.0"\n',
            },
        )
        project.tag("core-v0.3.0")
        with maturin.stamped(project.path / "core") as version:
            assert version == "0.3.0"
            assert 'version = "0.3.0"' in project.read("core/Cargo.toml")
            assert 'version = "0.0.0"' in project.read("Cargo.toml")


class TestBackendHooks:
    """The PEP 517 and PEP 660 hooks that delegate to maturin."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        "name",
        [
            "get_requires_for_build_wheel",
            "get_requires_for_build_sdist",
            "get_requires_for_build_editable",
        ],
    )
    def test_requirements(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Requirement hooks pass straight through, without stamping."""
        fake = FakeMaturin(project.path / "Cargo.toml")
        monkeypatch.setattr(maturin, "maturin", fake)
        assert getattr(maturin, name)({"key": "value"}) == ["maturin>=1.0"]
        assert [(hook, "0.0.0" in text) for hook, text in fake.seen] == [(name, True)]

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        "name",
        [
            "prepare_metadata_for_build_wheel",
            "build_wheel",
            "build_sdist",
            "build_editable",
        ],
    )
    def test_builds(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Build hooks run maturin while the version is stamped, then restore it."""
        fake = FakeMaturin(project.path / "Cargo.toml")
        monkeypatch.setattr(maturin, "maturin", fake)
        monkeypatch.chdir(project.path)
        assert getattr(maturin, name)("dist") == name
        assert [(hook, 'version = "1.2.0"' in text) for hook, text in fake.seen] == [
            (name, True)
        ]
        assert 'version = "0.0.0"' in project.read("Cargo.toml")

    @pytest.mark.sanity
    def test_invalid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without maturin installed the backend says what to add."""
        monkeypatch.setattr(maturin, "maturin", None)
        with pytest.raises(ImportError, match="add it to"):
            maturin.get_requires_for_build_wheel()


@pytest.mark.smoke
def test_all() -> None:
    """The plugin package exports its two helpers."""
    assert plugins.__all__ == ["build_package", "resolve_for_build"]
