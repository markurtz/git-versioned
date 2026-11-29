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


"""Unit tests for target discovery and stamping."""

from __future__ import annotations

import dataclasses
import inspect
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gitversioned import locators, targets
from gitversioned.config import Config, load_config
from gitversioned.errors import ConfigError
from gitversioned.git import Repo
from gitversioned.model import Version
from gitversioned.resolve import Resolved
from gitversioned.targets import (
    Stamped,
    Target,
    all_targets,
    discover,
    module_version,
    only_version_changed,
    python_module,
    render_version_module,
    requires_gitversioned,
    stamp,
)
from tests.conftest import RepoBuilder

DYNAMIC = (
    '[build-system]\nrequires = ["hatchling", "gitversioned>=0.4"]\n'
    'build-backend = "hatchling.build"\n\n'
    '[project]\nname = "Acme-Core.Lib"\ndynamic = ["version"]\n'
)


def resolved_as(text: str, build_type: str = "release") -> Resolved:
    """Build a resolved version without a repository."""
    return Resolved(
        version=Version.parse(text),
        type=build_type,  # ty: ignore[invalid-argument-type]
        source="tag",
        tag="v1.2.0",
        distance=3,
        sha="abc1234def",
        date=datetime(2026, 11, 25, 12, tzinfo=timezone.utc),
    )


def kinds(found: list[Target], root: Path) -> list[tuple[str, str]]:
    """List each target's path from the root and its kind."""
    return [
        (item.path.resolve().relative_to(root.resolve()).as_posix(), item.kind)
        for item in found
    ]


@pytest.mark.smoke
def test_private_classifier() -> None:
    """The classifier PyPI itself rejects marks a project as never released."""
    assert targets.PRIVATE_CLASSIFIER == "Private :: Do Not Upload"


class TestTarget:
    """A file that carries the version."""

    @pytest.fixture(
        params=[
            {
                "path": Path("pyproject.toml"),
                "kind": "pyproject",
                "standard": "pep440",
                "commit": True,
            },
            {
                "path": Path("src/demo/version.py"),
                "kind": "python",
                "standard": "pep440",
                "commit": False,
                "generated": True,
            },
        ]
    )
    def valid_instances(self, request: pytest.FixtureRequest) -> tuple[Target, dict]:
        """A committed manifest and a generated module."""
        return Target(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A dataclass of six fields with current and apply."""
        assert [item.name for item in dataclasses.fields(Target)] == [
            "path",
            "kind",
            "standard",
            "commit",
            "locate",
            "generated",
        ]
        assert list(inspect.signature(Target.current).parameters) == ["self", "text"]
        assert list(inspect.signature(Target.apply).parameters) == [
            "self",
            "text",
            "values",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[Target, dict]) -> None:
        """Arguments land on the fields; by default nothing is located."""
        target, arguments = valid_instances
        for name, value in arguments.items():
            assert getattr(target, name) == value
        assert target.locate is locators.nothing
        assert target.generated is arguments.get("generated", False)
        assert "locate" not in repr(target)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Path, kind, standard and commit are required."""
        with pytest.raises(TypeError):
            Target(Path("a.toml"), "key")  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    def test_current(self, tmp_path: Path) -> None:
        """The first version value is read; requirements and dates are not."""
        chosen = locators.for_file(tmp_path / "CITATION.cff")
        assert chosen is not None
        target = Target(
            tmp_path / "CITATION.cff", chosen[0], chosen[1], True, chosen[2]
        )
        assert target.current("date-released: 2026-01-01\nversion: 1.0.0\n") == "1.0.0"
        assert target.current("date-released: 2026-01-01\n") is None
        assert Target(tmp_path / "a", "key", "semver", True).current("x") is None

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("name", "text", "values", "expected"),
        [
            (
                "Cargo.toml",
                (
                    '[package]\nversion = "1.0.0"  # keep\n\n[dependencies]\n'
                    'core = { path = "../core", version = "^1.0.0" }\n'
                ),
                {"version": "1.1.0+abc", "req": "1.1.0"},
                (
                    '[package]\nversion = "1.1.0+abc"  # keep\n\n[dependencies]\n'
                    'core = { path = "../core", version = "^1.1.0" }\n'
                ),
            ),
            (
                "CITATION.cff",
                "cff-version: 1.2.0\nversion: 1.0.0\ndate-released: 2026-01-01\n",
                {"version": "1.1.0", "date": "2026-11-25"},
                "cff-version: 1.2.0\nversion: 1.1.0\ndate-released: 2026-11-25\n",
            ),
            (
                "CITATION.cff",
                "cff-version: 1.2.0\nversion: 1.0.0\ndate-released: 2026-01-01\n",
                {"version": "1.1.0.dev1"},
                "cff-version: 1.2.0\nversion: 1.1.0.dev1\ndate-released: 2026-01-01\n",
            ),
            (
                "CITATION.cff",
                "cff-version: 1.2.0",
                {"version": "1.1.0", "date": "2026-11-25"},
                'cff-version: 1.2.0\nversion: "1.1.0"\ndate-released: "2026-11-25"\n',
            ),
            (
                "CITATION.cff",
                "cff-version: 1.2.0\n",
                {"version": "1.1.0"},
                'cff-version: 1.2.0\nversion: "1.1.0"\n',
            ),
        ],
        ids=["cargo", "citation", "citation-dev", "citation-insert", "insert-one"],
    )
    def test_apply(
        self,
        tmp_path: Path,
        name: str,
        text: str,
        values: dict[str, str],
        expected: str,
    ) -> None:
        """Only located values change; a requirement keeps its operator."""
        chosen = locators.for_file(tmp_path / name)
        assert chosen is not None
        target = Target(tmp_path / name, chosen[0], chosen[1], True, chosen[2])
        assert target.apply(text, values) == expected


class TestStamped:
    """The result of stamping one target."""

    @pytest.fixture(
        params=[
            {
                "path": "pyproject.toml",
                "old": "1.0.0",
                "new": "1.1.0",
                "diff": "--- a\n+++ b\n",
                "commit": True,
                "written": True,
            },
            {
                "path": "src/demo/version.py",
                "old": None,
                "new": "1.1.0",
                "diff": "",
                "commit": False,
                "written": False,
            },
        ]
    )
    def valid_instances(self, request: pytest.FixtureRequest) -> tuple[Stamped, dict]:
        """A written change and an unchanged one."""
        return Stamped(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of six fields."""
        assert [item.name for item in dataclasses.fields(Stamped)] == [
            "path",
            "old",
            "new",
            "diff",
            "commit",
            "written",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[Stamped, dict]) -> None:
        """Arguments land on the fields."""
        stamped, arguments = valid_instances
        assert dataclasses.asdict(stamped) == arguments

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Every field is required."""
        with pytest.raises(TypeError):
            Stamped("a", None, "1.0.0")  # ty: ignore[missing-argument]


class TestPythonModule:
    """Where the generated module of a dynamic project goes."""

    @pytest.mark.smoke
    @pytest.mark.parametrize("layout", ["src", ".", "python"])
    def test_invocation(self, tmp_path: Path, layout: str) -> None:
        """The package folder is found in each supported layout."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(DYNAMIC, encoding="utf-8")
        package = tmp_path / layout / "acme_core_lib"
        package.mkdir(parents=True)
        assert python_module(pyproject) == package / "version.py"

    @pytest.mark.sanity
    def test_own_backend(self, tmp_path: Path) -> None:
        """The Maturin backend counts as opting in without a requirement."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[build-system]\nbuild-backend = "gitversioned.plugins.maturin"\n'
            '[project]\nname = "demo"\ndynamic = ["version"]\n',
            encoding="utf-8",
        )
        (tmp_path / "python" / "demo").mkdir(parents=True)
        assert python_module(pyproject) == tmp_path / "python" / "demo" / "version.py"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "text",
        [
            None,
            "not toml [",
            '[project]\nname = "acme_core_lib"\ndynamic = ["version"]\n',
            DYNAMIC.replace('dynamic = ["version"]', 'version = "1.0.0"'),
            DYNAMIC.replace('name = "Acme-Core.Lib"\n', ""),
            DYNAMIC.replace("Acme-Core.Lib", "elsewhere"),
        ],
        ids=["absent", "broken", "not-opted-in", "static", "unnamed", "no-folder"],
    )
    def test_invalid(self, tmp_path: Path, text: str | None) -> None:
        """A project that is not dynamic, not opted in or not found gives None."""
        pyproject = tmp_path / "pyproject.toml"
        if text is not None:
            pyproject.write_text(text, encoding="utf-8")
        (tmp_path / "src" / "acme_core_lib").mkdir(parents=True)
        assert python_module(pyproject) is None


class TestRequiresGitversioned:
    """Whether a project lists gitversioned as a build requirement."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("requires", "expected"),
        [
            (["hatchling", "gitversioned>=0.4"], True),
            ([" gitversioned "], True),
            (["gitversioned[cli]~=0.4"], True),
            (["hatchling"], False),
            (["gitversioned-extras"], True),
            (["not-gitversioned"], False),
            ([], False),
        ],
    )
    def test_invocation(self, requires: list[str], expected: bool) -> None:
        """Any requirement that starts with the name counts."""
        data = {"build-system": {"requires": requires}}
        assert requires_gitversioned(data) is expected

    @pytest.mark.sanity
    def test_invalid(self) -> None:
        """A file without a build system does not opt in."""
        assert requires_gitversioned({}) is False
        assert requires_gitversioned({"build-system": {}}) is False


class TestModuleVersion:
    """Reading the version out of a generated module."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('__version__ = version = "1.2.3"\n', "1.2.3"),
            ("__version__ = '0.4.0rc1'\n", "0.4.0rc1"),
            ('"""Doc."""\n\n__version__="1.0.0.dev5+abc"\n', "1.0.0.dev5+abc"),
        ],
    )
    def test_invocation(self, text: str, expected: str) -> None:
        """Both the generated form and a plain assignment are read."""
        assert module_version(text) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "text", ["", "version = '1.0.0'\n", "    __version__ = '1.0.0'\n"]
    )
    def test_invalid(self, text: str) -> None:
        """Text without a top-level assignment gives None."""
        assert module_version(text) is None


class TestDiscover:
    """Finding the targets of a project."""

    @pytest.fixture
    def project(self, repo: RepoBuilder) -> RepoBuilder:
        """A repository with manifests of several kinds and folders to skip."""
        repo.commit(
            "feat: add manifests",
            {
                "pyproject.toml": DYNAMIC,
                "src/acme_core_lib/__init__.py": "",
                "Cargo.toml": '[package]\nname = "app"\nversion = "0.0.0"\n',
                "Cargo.lock": '[[package]]\nname = "app"\nversion = "0.0.0"\n',
                "web/package.json": '{"name": "web", "version": "0.0.0"}',
                "ui/package.json": '{"name": "ui", "version": "0.0.0"}',
                "private/package.json": '{"name": "tool"}',
                "examples/demo/package.json": '{"name": "demo", "version": "9.9.9"}',
                "tools/pyproject.toml": (
                    '[project]\nname = "tools"\nversion = "0.0.0"\n'
                    'classifiers = ["Private :: Do Not Upload"]\n'
                ),
                "fuzz/Cargo.toml": (
                    '[package]\nname = "fuzz"\nversion = "0.0.0"\n\n'
                    "[package.metadata]\ncargo-fuzz = true\n"
                ),
                "CITATION.cff": "cff-version: 1.2.0\ntitle: demo\n",
                "docs/CITATION.cff": "cff-version: 1.2.0\nversion: 1.0.0\n",
                "core/Cargo.toml": '[package]\nname = "core"\nversion = "0.0.0"\n',
                "VERSION": "0.0.0\n",
            },
        )
        return repo

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder) -> None:
        """Known manifests are found; skipped folders and private ones are not."""
        found = discover(load_config(project.path))
        assert kinds(found, project.path) == [
            ("CITATION.cff", "citation"),
            ("Cargo.toml", "cargo"),
            ("core/Cargo.toml", "cargo"),
            ("src/acme_core_lib/version.py", "python"),
            ("ui/package.json", "npm"),
            ("web/package.json", "npm"),
            ("Cargo.lock", "cargo-lock"),
        ]
        generated = next(item for item in found if item.kind == "python")
        assert (generated.generated, generated.commit) == (True, False)

    @pytest.mark.sanity
    def test_listed_targets(self, project: RepoBuilder) -> None:
        """Listed targets come last, replace a discovered one and can be local."""
        project.write(
            "gitversioned.toml",
            '[[targets]]\npath = "VERSION"\npattern = "(?P<version>.+)"\n'
            "commit = false\n\n"
            '[[targets]]\npath = "examples/demo/package.json"\n\n'
            '[[targets]]\npath = "web/package.json"\nkey = "version"\n\n'
            '[[targets]]\npath = "src/acme_core_lib/__init__.py"\n'
            "pattern = \"__version__ = '(?P<version>.+)'\"\n",
        )
        found = discover(load_config(project.path))
        assert kinds(found, project.path)[-4:] == [
            ("VERSION", "pattern"),
            ("examples/demo/package.json", "npm"),
            ("web/package.json", "key"),
            ("src/acme_core_lib/__init__.py", "pattern"),
        ]
        assert [item.commit for item in found[-4:]] == [False, True, True, True]
        assert [item.standard for item in found[-4:]] == [
            "semver",
            "semver",
            "semver",
            "pep440",
        ]
        assert ("web/package.json", "npm") not in kinds(found, project.path)

    @pytest.mark.sanity
    def test_packages(self, project: RepoBuilder) -> None:
        """A package with its own tag has its own targets, kept out of the root's."""
        project.write(
            "gitversioned.toml",
            'exclude = ["ui/*"]\n\n'
            '[packages.core]\npath = "core"\ntag = "core-v{version}"\n\n'
            '[packages.web]\npath = "web"\n',
        )
        config = load_config(project.path)
        root_kinds = kinds(discover(config), project.path)
        assert ("core/Cargo.toml", "cargo") not in root_kinds
        assert ("web/package.json", "npm") in root_kinds
        assert ("ui/package.json", "npm") not in root_kinds
        assert kinds(discover(config, package="core"), project.path) == [
            ("core/Cargo.toml", "cargo")
        ]
        assert kinds(all_targets(config), project.path) == [
            *root_kinds,
            ("core/Cargo.toml", "cargo"),
            ("web/package.json", "npm"),
        ]

    @pytest.mark.sanity
    def test_without_git(self, tmp_path: Path) -> None:
        """Outside a repository the folder itself is searched."""
        (tmp_path / "package.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
        nested = tmp_path / "node_modules" / "dep"
        nested.mkdir(parents=True)
        (nested / "package.json").write_text('{"version": "5.0.0"}', encoding="utf-8")
        found = discover(load_config(tmp_path))
        assert kinds(found, tmp_path) == [("package.json", "npm")]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("settings", "message"),
        [
            ('[[targets]]\npath = "VERSION"\n', "unknown file type"),
            ('[[targets]]\npath = "VERSION"\nkey = "version"\n', "Use `pattern`"),
            ('[[targets]]\npath = "VERSION"\npattern = "(.+)"\n', "needs a"),
        ],
    )
    def test_invalid(self, project: RepoBuilder, settings: str, message: str) -> None:
        """A listed target that cannot be located is a usage error."""
        project.write("gitversioned.toml", settings)
        config = load_config(project.path)
        with pytest.raises(ConfigError, match=message):
            discover(config)
        with pytest.raises(ConfigError, match="core"):
            discover(load_config(project.path), package="core")


class TestRenderVersionModule:
    """The generated version module."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """The module is valid Python carrying the version and git details."""
        text = render_version_module(resolved_as("1.2.1rc2.post3.dev20261125+abc1234"))
        names: dict[str, object] = {}
        exec(compile(text, "version.py", "exec"), names)  # noqa: S102
        assert (
            names["__version__"]
            == names["version"]
            == ("1.2.1rc2.post3.dev20261125+abc1234")
        )
        assert names["__version_semver__"] == "1.2.1-rc.2.dev.20261125+post.3.abc1234"
        assert names["__version_tuple__"] == (
            1,
            2,
            1,
            "rc2",
            "post3",
            "dev20261125",
            "abc1234",
        )
        assert names["__tag__"] == "v1.2.0"
        assert names["__distance__"] == 3
        assert names["__commit__"] == "abc1234def"
        assert names["__commit_date__"] == "2026-11-25T12:00:00+00:00"
        assert sorted(names["__all__"]) == names["__all__"]  # ty: ignore[invalid-argument-type]
        assert "'" not in text

    @pytest.mark.sanity
    def test_without_git_details(self) -> None:
        """A version from a pin has no tag, commit or date."""
        resolved = Resolved(version=Version(1, 0, 0), type="release", source="pin")
        text = render_version_module(resolved)
        assert "__tag__ = None\n" in text
        assert "__commit_date__ = None\n" in text
        assert "__version_tuple__ = version_tuple = (1, 0, 0)\n" in text

    @pytest.mark.sanity
    def test_module_template(self, tmp_path: Path) -> None:
        """A template file is filled with the documented placeholders."""
        (tmp_path / "version.tmpl").write_text(
            'VERSION = "$version"\nSEMVER = "$version_semver"\nPARTS = $version_tuple\n'
            'XYZ = ($major, $minor, $patch)\nTAG = "$tag"\nAHEAD = $distance\n'
            'COMMIT = "$commit"\nDATE = "$commit_date"\n',
            encoding="utf-8",
        )
        config = Config(root=tmp_path, module_template="version.tmpl")
        assert render_version_module(resolved_as("1.2.1.dev5"), config) == (
            'VERSION = "1.2.1.dev5"\nSEMVER = "1.2.1-dev.5"\n'
            "PARTS = (1, 2, 1, 'dev5')\nXYZ = (1, 2, 1)\nTAG = \"v1.2.0\"\nAHEAD = 3\n"
            'COMMIT = "abc1234def"\nDATE = "2026-11-25T12:00:00+00:00"\n'
        )

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("template", "message"),
        [
            (None, "cannot read module_template"),
            ("V = $verison\n", "unknown placeholder"),
            ("V = $ {broken\n", "unknown placeholder"),
        ],
    )
    def test_invalid(self, tmp_path: Path, template: str | None, message: str) -> None:
        """A missing template or an unknown placeholder is a usage error."""
        if template is not None:
            (tmp_path / "version.tmpl").write_text(template, encoding="utf-8")
        config = Config(root=tmp_path, module_template="version.tmpl")
        with pytest.raises(ConfigError, match=message):
            render_version_module(resolved_as("1.0.0"), config)


class TestStamp:
    """Writing the version into every target."""

    @pytest.fixture
    def project(self, repo: RepoBuilder) -> RepoBuilder:
        """A repository with a generated module, a crate and a citation file."""
        repo.commit(
            "feat: add manifests",
            {
                "pyproject.toml": DYNAMIC,
                "src/acme_core_lib/__init__.py": "",
                "Cargo.toml": (
                    '[package]\nname = "app"\nversion = "0.0.0"\n\n[dependencies]\n'
                    'core = { path = "core", version = "0.0.0" }\n'
                ),
                "CITATION.cff": "cff-version: 1.2.0\nversion: 0.0.0\n"
                "date-released: 2020-01-01\n",
            },
        )
        return repo

    @pytest.mark.smoke
    def test_invocation(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each target gets the version in its own spelling, and a release date."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
        config = load_config(project.path)
        changes = stamp(config, resolved_as("1.2.0rc1.post1+abc"))
        assert [(item.path, item.old, item.new, item.commit) for item in changes] == [
            ("CITATION.cff", "0.0.0", "1.2.0-rc.1+post.1.abc", True),
            ("Cargo.toml", "0.0.0", "1.2.0-rc.1+post.1.abc", True),
            ("src/acme_core_lib/version.py", None, "1.2.0rc1.post1+abc", False),
        ]
        assert all(item.written and item.diff for item in changes)
        assert changes[1].diff.startswith("--- a/Cargo.toml\n+++ b/Cargo.toml\n")
        assert 'core = { path = "core", version = "1.2.0-rc.1" }' in project.read(
            "Cargo.toml"
        )
        assert "date-released: 2026-11-18\n" in project.read("CITATION.cff")
        assert module_version(project.read("src/acme_core_lib/version.py")) == (
            "1.2.0rc1.post1+abc"
        )
        again = stamp(config, resolved_as("1.2.0rc1.post1+abc"))
        assert [(item.written, item.diff) for item in again] == [(False, "")] * 3
        assert again[2].old == "1.2.0rc1.post1+abc"

    @pytest.mark.sanity
    def test_dry_run_and_filters(self, project: RepoBuilder) -> None:
        """A dry run shows the diff and writes nothing; dev builds keep the date."""
        config = load_config(project.path)
        before = project.read("Cargo.toml")
        changes = stamp(
            config, resolved_as("1.2.1.dev5", "dev"), dry_run=True, committed_only=True
        )
        assert [item.path for item in changes] == ["CITATION.cff", "Cargo.toml"]
        assert all(item.diff and not item.written for item in changes)
        assert "-date-released" not in changes[0].diff
        assert project.read("Cargo.toml") == before
        assert not (project.path / "src/acme_core_lib/version.py").exists()

    @pytest.mark.sanity
    def test_invalid(self, project: RepoBuilder) -> None:
        """An unknown package is a usage error."""
        with pytest.raises(ConfigError, match="nope"):
            stamp(load_config(project.path), resolved_as("1.0.0"), package="nope")


class TestAllTargets:
    """The targets of the repository and of every package."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """Repository targets come first, then each package's."""
        repo.commit(
            "feat: add",
            {
                "package.json": '{"name": "root", "version": "0.0.0"}',
                "core/Cargo.toml": '[package]\nname = "core"\nversion = "0.0.0"\n',
                "gitversioned.toml": (
                    '[packages.core]\npath = "core"\ntag = "core-v{version}"\n'
                ),
            },
        )
        assert kinds(all_targets(load_config(repo.path)), repo.path) == [
            ("package.json", "npm"),
            ("core/Cargo.toml", "cargo"),
        ]

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder) -> None:
        """A listed target that cannot be located is a usage error."""
        repo.write("gitversioned.toml", '[[targets]]\npath = "VERSION"\n')
        with pytest.raises(ConfigError, match="unknown file type"):
            all_targets(load_config(repo.path))


class TestOnlyVersionChanged:
    """Whether a dirty file differs only by stamped values."""

    @pytest.fixture
    def project(self, repo: RepoBuilder) -> tuple[RepoBuilder, Config, Repo]:
        """A repository with a crate, a citation file and a generated module."""
        repo.commit(
            "feat: add",
            {
                "pyproject.toml": DYNAMIC,
                "src/acme_core_lib/__init__.py": "",
                "Cargo.toml": '[package]\nname = "app"\nversion = "0.0.0"\n',
                "CITATION.cff": "cff-version: 1.2.0\ntitle: demo\n",
                "notes.txt": "hello\n",
            },
        )
        config = load_config(repo.path)
        assert config.repo is not None
        return repo, config, config.repo

    @pytest.mark.smoke
    def test_invocation(self, project: tuple[RepoBuilder, Config, Repo]) -> None:
        """A stamped manifest, citation file or generated module does not count."""
        builder, config, opened = project
        stamp(config, resolved_as("1.2.0"))
        for name in ("Cargo.toml", "CITATION.cff", "src/acme_core_lib/version.py"):
            assert only_version_changed(config, opened, name) is True
        builder.write(
            "Cargo.toml", '[package]\r\nname = "app"\r\nversion = "9.9.9"\r\n'
        )
        assert only_version_changed(config, opened, "Cargo.toml", all_targets(config))

    @pytest.mark.sanity
    def test_other_changes(self, project: tuple[RepoBuilder, Config, Repo]) -> None:
        """Any other edit, a file that is no target or a new file counts."""
        builder, config, opened = project
        builder.write("Cargo.toml", '[package]\nname = "renamed"\nversion = "1.0.0"\n')
        builder.write("CITATION.cff", "cff-version: 1.2.0\ntitle: other\n")
        builder.write("notes.txt", "changed\n")
        builder.write("web/package.json", '{"version": "1.0.0"}')
        for name in ("Cargo.toml", "CITATION.cff", "notes.txt", "web/package.json"):
            assert only_version_changed(config, opened, name) is False
        builder.write("Cargo.toml", '[package]\nname = "app"\n')
        assert only_version_changed(config, opened, "Cargo.toml") is False
        (builder.path / "Cargo.toml").unlink()
        assert only_version_changed(config, opened, "Cargo.toml") is False

    @pytest.mark.sanity
    def test_invalid(self, project: tuple[RepoBuilder, Config, Repo]) -> None:
        """With a broken target list nothing is taken for a stamp."""
        builder, _config, opened = project
        builder.write("gitversioned.toml", '[[targets]]\npath = "VERSION"\n')
        config = load_config(builder.path)
        assert only_version_changed(config, opened, "Cargo.toml") is False
