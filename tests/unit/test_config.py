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


"""Unit tests for the settings model, its homes and environment overrides."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError

from gitversioned import config as config_module
from gitversioned.config import (
    Config,
    PackageConfig,
    TargetConfig,
    find_homes,
    find_root,
    load_config,
)
from gitversioned.errors import ConfigError
from tests.conftest import RepoBuilder

HOMES = [
    (".config/gitversioned.toml", 'branch = "trunk"\n'),
    ("gitversioned.toml", 'branch = "trunk"\n'),
    ("pyproject.toml", '[tool.gitversioned]\nbranch = "trunk"\n'),
    ("Cargo.toml", '[workspace.metadata.gitversioned]\nbranch = "trunk"\n'),
    ("Cargo.toml", '[package.metadata.gitversioned]\nbranch = "trunk"\n'),
    ("package.json", '{"name": "x", "gitversioned": {"branch": "trunk"}}'),
    ("setup.cfg", "[tool:gitversioned]\nbranch = trunk\nannotated = true\n"),
]


def write_file(root: Path, name: str, text: str) -> Path:
    """Write a file under a folder, creating parent folders."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.smoke
def test_default_types() -> None:
    """The commit types the template allows, features and fixes first."""
    assert config_module.DEFAULT_TYPES[:2] == ("feat", "fix")
    assert {"docs", "chore", "release", "revert"} <= set(config_module.DEFAULT_TYPES)
    assert len(set(config_module.DEFAULT_TYPES)) == len(config_module.DEFAULT_TYPES)


@pytest.mark.smoke
def test_bump_base() -> None:
    """What a development build can be based on."""
    assert get_args(config_module.BumpBase) == ("patch", "minor", "major", "next")


@pytest.mark.smoke
def test_registry() -> None:
    """The registries a release can be published to."""
    assert get_args(config_module.Registry) == ("pypi", "crates", "npm")


class TestTargetConfig:
    """One ``[[targets]]`` entry."""

    @pytest.fixture(
        params=[
            {"path": "Chart.yaml"},
            {"path": "app.toml", "key": "tool.app.version"},
            {"path": "VERSION", "pattern": "(?P<version>.+)", "commit": False},
        ],
        ids=["named", "key", "pattern"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[TargetConfig, dict[str, Any]]:
        """A target found by name, by key and by pattern."""
        return TargetConfig(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A strict model of four described fields."""
        assert issubclass(TargetConfig, BaseModel)
        assert TargetConfig.model_config.get("extra") == "forbid"
        assert list(TargetConfig.model_fields) == ["path", "key", "pattern", "commit"]
        assert all(field.description for field in TargetConfig.model_fields.values())

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[TargetConfig, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; the rest default to None."""
        target, arguments = valid_instances
        assert target.model_dump() == {
            "key": None,
            "pattern": None,
            "commit": None,
            **arguments,
        }

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            ({"path": "a.toml", "key": "a", "pattern": "b"}, "not both"),
            ({"path": 3}, "path"),
            ({"path": "a.toml", "commit": "sometimes"}, "commit"),
            ({"path": "a.toml", "regex": "x"}, "regex"),
        ],
    )
    def test_invalid_initialization_values(
        self, arguments: dict[str, Any], message: str
    ) -> None:
        """A key with a pattern, a wrong type or an unknown field is rejected."""
        with pytest.raises(ValidationError, match=message):
            TargetConfig(**arguments)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The path is required."""
        with pytest.raises(ValidationError, match="path"):
            TargetConfig()  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    def test_marshalling(
        self, valid_instances: tuple[TargetConfig, dict[str, Any]]
    ) -> None:
        """Dumping and validating give the same entry back."""
        target, arguments = valid_instances
        assert TargetConfig.model_validate(target.model_dump()) == target
        assert target.model_dump(exclude_none=True) == arguments
        assert TargetConfig.model_validate_json(target.model_dump_json()) == target


class TestPackageConfig:
    """One ``[packages.<name>]`` entry."""

    @pytest.fixture(
        params=[{"path": "packages/web"}, {"path": "core", "tag": "core-v{version}"}],
        ids=["follows-root", "own-tag"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[PackageConfig, dict[str, Any]]:
        """A package that follows the repository and one with its own tag."""
        return PackageConfig(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A strict model of two described fields."""
        assert issubclass(PackageConfig, BaseModel)
        assert PackageConfig.model_config.get("extra") == "forbid"
        assert list(PackageConfig.model_fields) == ["path", "tag"]
        assert all(field.description for field in PackageConfig.model_fields.values())

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[PackageConfig, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; the tag defaults to None."""
        package, arguments = valid_instances
        assert package.model_dump() == {"tag": None, **arguments}

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            ({"path": "core", "tag": "core-v"}, "version"),
            ({"path": ["core"]}, "path"),
            ({"path": "core", "name": "core"}, "name"),
        ],
    )
    def test_invalid_initialization_values(
        self, arguments: dict[str, Any], message: str
    ) -> None:
        """A tag without the placeholder or an unknown field is rejected."""
        with pytest.raises(ValidationError, match=message):
            PackageConfig(**arguments)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The path is required."""
        with pytest.raises(ValidationError, match="path"):
            PackageConfig()  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    def test_marshalling(
        self, valid_instances: tuple[PackageConfig, dict[str, Any]]
    ) -> None:
        """Dumping and validating give the same entry back."""
        package, arguments = valid_instances
        assert PackageConfig.model_validate(package.model_dump()) == package
        assert package.model_dump(exclude_none=True) == arguments


class TestConfig:
    """The settings of one project."""

    @pytest.fixture(
        params=[
            {},
            {
                "version": "python:tools.version:read",
                "tag": "release-{version}",
                "branch": "trunk",
                "dev": "minor",
                "nightly": "major",
                "date": "build",
                "local": False,
                "changelog": False,
                "scopes": ["core"],
                "levels": {"docs": "none"},
                "publish": ["pypi", "npm"],
            },
            {
                "version": "1.2.3",
                "targets": [{"path": "VERSION", "pattern": "(?P<version>.+)"}],
                "packages": {"core": {"path": "core", "tag": "core-v{version}"}},
                "formats": {"dev": "{base}.dev{distance}"},
                "changelog_sections": {"docs": "Documentation", "chore": False},
                "forge": "gitlab",
            },
        ],
        ids=["defaults", "scalars", "nested"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest, tmp_path: Path
    ) -> tuple[Config, dict[str, Any]]:
        """Default settings, changed scalars and nested tables."""
        return Config(root=tmp_path, **request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A strict model whose every field is described, with its helpers."""
        assert issubclass(Config, BaseModel)
        assert Config.model_config.get("extra") == "forbid"
        assert all(field.description for field in Config.model_fields.values())
        assert [
            name for name, field in Config.model_fields.items() if field.exclude
        ] == ["root", "home", "keys_set"]
        assert isinstance(inspect.getattr_static(Config, "repo"), property)
        expected = {
            "key_names": [],
            "package": ["self", "name"],
            "tag_and_scope": ["self", "package"],
            "own_tag_folders": ["self"],
            "allowed_scopes": ["self"],
        }
        for name, parameters in expected.items():
            assert list(inspect.signature(getattr(Config, name)).parameters) == (
                parameters
            )

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Config, dict[str, Any]], tmp_path: Path
    ) -> None:
        """Arguments land on the fields and everything else keeps its default."""
        config, arguments = valid_instances
        defaults = Config(root=tmp_path).model_dump()
        dumped = config.model_dump()
        for name in Config.key_names():
            if name in ("targets", "packages"):
                continue
            assert dumped[name] == arguments.get(name, defaults[name])
        assert (config.root, config.home, config.keys_set) == (tmp_path, "defaults", ())
        assert defaults["tag"] == "v{version}"
        assert defaults["changelog"] == "CHANGELOG.md"
        assert defaults["types"] == list(config_module.DEFAULT_TYPES)

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            ({"tag": "release"}, "must contain {version}"),
            ({"version": "latest"}, "`version` must be auto"),
            ({"version": "python:tools"}, "must name a function"),
            ({"dev": "weekly"}, "dev"),
            ({"date": "today"}, "date"),
            ({"forge": "bitbucket"}, "forge"),
            ({"levels": {"docs": "huge"}}, "levels"),
            ({"publish": ["conda"]}, "publish"),
            ({"formats": {"release": "x"}}, "formats"),
            ({"output": "x.py"}, "output"),
        ],
    )
    def test_invalid_initialization_values(
        self, arguments: dict[str, Any], message: str
    ) -> None:
        """A value outside its choices or an unknown setting is rejected."""
        with pytest.raises(ValidationError, match=message):
            Config(**arguments)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """No setting is required, but a nested entry's path is."""
        assert Config().version == "auto"
        with pytest.raises(ValidationError, match="path"):
            Config(packages={"core": {}})  # ty: ignore[invalid-argument-type]
        with pytest.raises(ValidationError, match="path"):
            Config(targets=[{"key": "version"}])  # ty: ignore[invalid-argument-type]

    @pytest.mark.sanity
    def test_marshalling(self, valid_instances: tuple[Config, dict[str, Any]]) -> None:
        """A dump holds the settings only and validates back to the same values."""
        config, arguments = valid_instances
        dumped = config.model_dump()
        assert list(dumped) == Config.key_names()
        again = Config.model_validate(dumped)
        assert again.model_dump() == dumped
        assert Config.model_validate_json(config.model_dump_json()).model_dump() == (
            dumped
        )
        if "packages" in arguments:
            assert isinstance(again.packages["core"], PackageConfig)
            assert isinstance(again.targets[0], TargetConfig)

    @pytest.mark.smoke
    def test_key_names(self) -> None:
        """The 28 settings a home may hold, without the three bookkeeping fields."""
        names = Config.key_names()
        assert len(names) == 28
        assert names[:4] == ["version", "fallback", "tag", "annotated"]
        assert not {"root", "home", "keys_set"} & set(names)

    @pytest.mark.sanity
    def test_repo(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """The repository is opened once and is None outside a work tree."""
        config = Config(root=repo.path)
        opened = config.repo
        assert opened is not None
        assert opened.top == repo.path.resolve()
        assert config.repo is opened
        outside = tmp_path / "outside"
        outside.mkdir()
        assert Config(root=outside).repo is None

    @pytest.mark.sanity
    def test_package(self, valid_instances: tuple[Config, dict[str, Any]]) -> None:
        """A known package is returned and an unknown one names the choices."""
        config, arguments = valid_instances
        if "packages" in arguments:
            assert config.package("core").path == "core"
            with pytest.raises(
                ConfigError, match="unknown package 'cli'. Packages: core"
            ):
                config.package("cli")
        else:
            with pytest.raises(ConfigError, match="Packages: none configured"):
                config.package("core")

    @pytest.mark.sanity
    def test_tag_and_scope(self, tmp_path: Path) -> None:
        """Only a package with its own tag has its own template and scope."""
        config = Config(
            root=tmp_path,
            packages={
                "core": {"path": "packages/core", "tag": "core-v{version}"},
                "web": {"path": "packages/web"},
            },
        )  # ty: ignore[invalid-argument-type]
        assert config.tag_and_scope(None) == ("v{version}", None)
        assert config.tag_and_scope("web") == ("v{version}", None)
        assert config.tag_and_scope("core") == ("core-v{version}", "packages/core")
        with pytest.raises(ConfigError, match="unknown package"):
            config.tag_and_scope("cli")

    @pytest.mark.sanity
    def test_own_tag_folders(self, tmp_path: Path) -> None:
        """Only folders of packages with their own tag are listed."""
        config = Config(
            root=tmp_path,
            packages={
                "core": {"path": "packages/core", "tag": "core-v{version}"},
                "web": {"path": "packages/web"},
            },
        )  # ty: ignore[invalid-argument-type]
        assert config.own_tag_folders() == [(tmp_path / "packages/core").resolve()]
        assert Config(root=tmp_path).own_tag_folders() == []

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("scopes", "expected"),
        [
            ([], []),
            (["core"], ["core", "web"]),
            (["web", "core", "web"], ["web", "core"]),
            ("scopes.toml", ["api", "docs", "web"]),
            (["scopes.toml", "extra", "api"], ["api", "docs", "extra", "web"]),
            ("single", ["single", "web"]),
        ],
    )
    def test_allowed_scopes(
        self, tmp_path: Path, scopes: list[str] | str, expected: list[str]
    ) -> None:
        """Names, files of names and package names join without repeats."""
        write_file(
            tmp_path, "scopes.toml", '[api]\npaths = ["src"]\n[docs]\ntitle = 1\n'
        )
        config = Config(
            root=tmp_path, scopes=scopes, packages={"web": {"path": "packages/web"}}
        )  # ty: ignore[invalid-argument-type]
        assert config.allowed_scopes() == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize("text", [None, "[api\n"], ids=["absent", "broken"])
    def test_allowed_scopes_invalid(self, tmp_path: Path, text: str | None) -> None:
        """A scopes file that is missing or not TOML is a usage error."""
        if text is not None:
            write_file(tmp_path, "scopes.toml", text)
        config = Config(root=tmp_path, scopes="scopes.toml")
        with pytest.raises(ConfigError, match="cannot read scopes file"):
            config.allowed_scopes()


class TestFindHomes:
    """The files in a folder that hold settings."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(("name", "text"), HOMES)
    def test_invocation(self, tmp_path: Path, name: str, text: str) -> None:
        """Each supported home is found with a label that names the file."""
        write_file(tmp_path, name, text)
        homes = find_homes(tmp_path)
        assert len(homes) == 1
        label, table = homes[0]
        assert name in label
        assert table["branch"] == "trunk"

    @pytest.mark.sanity
    def test_order(self, tmp_path: Path) -> None:
        """Several homes come back in priority order; files without settings do not."""
        assert find_homes(tmp_path) == []
        write_file(tmp_path, "setup.cfg", "[tool:gitversioned]\nlocal = false\n")
        write_file(tmp_path, "pyproject.toml", '[project]\nname = "demo"\n')
        write_file(tmp_path, "package.json", '{"name": "demo"}')
        write_file(tmp_path, "gitversioned.toml", "")
        assert [label for label, _table in find_homes(tmp_path)] == [
            "gitversioned.toml",
            "setup.cfg [tool:gitversioned]",
        ]
        assert find_homes(tmp_path)[1][1] == {"local": False}

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("name", "text"),
        [
            ("gitversioned.toml", "branch = \n"),
            ("pyproject.toml", "[tool.gitversioned\n"),
            ("package.json", '{"gitversioned": '),
            ("setup.cfg", "no section header\n"),
        ],
    )
    def test_invalid(self, tmp_path: Path, name: str, text: str) -> None:
        """A home that cannot be parsed is a usage error naming the file."""
        write_file(tmp_path, name, text)
        with pytest.raises(ConfigError, match=f"cannot parse .*{name}"):
            find_homes(tmp_path)


class TestFindRoot:
    """The project root for a starting folder."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path) -> None:
        """The nearest folder with a home wins, then the start itself."""
        nested = tmp_path / "packages" / "core" / "src"
        nested.mkdir(parents=True)
        assert find_root(nested) == nested.resolve()
        write_file(tmp_path, "gitversioned.toml", "")
        assert find_root(nested) == tmp_path.resolve()
        write_file(tmp_path / "packages" / "core", "PKG-INFO", "Version: 1.0.0\n")
        assert find_root(nested) == (tmp_path / "packages" / "core").resolve()

    @pytest.mark.sanity
    def test_repository(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """Inside a repository the search stops at its top folder."""
        write_file(tmp_path, "gitversioned.toml", 'branch = "outside"\n')
        nested = repo.path / "src" / "demo"
        nested.mkdir(parents=True)
        assert find_root(nested) == repo.path.resolve()
        write_file(repo.path, "src/gitversioned.toml", "")
        assert find_root(nested) == (repo.path / "src").resolve()


class TestLoadConfig:
    """Loading the settings of a project."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A folder with no home gets every default, also as the current folder."""
        config = load_config(tmp_path)
        assert (config.home, config.keys_set) == ("defaults", ())
        assert config.root == tmp_path.resolve()
        assert config.model_dump() == Config().model_dump()
        assert config.repo is None
        monkeypatch.chdir(tmp_path)
        assert load_config().root == tmp_path.resolve()

    @pytest.mark.smoke
    @pytest.mark.parametrize(("name", "text"), HOMES)
    def test_homes(self, tmp_path: Path, name: str, text: str) -> None:
        """Settings are read from every supported home."""
        write_file(tmp_path, name, text)
        nested = tmp_path / "deep" / "er"
        nested.mkdir(parents=True)
        config = load_config(nested)
        assert config.branch == "trunk"
        assert config.root == tmp_path.resolve()
        assert name.rsplit("/", maxsplit=1)[-1] in config.home
        assert "branch" in config.keys_set

    @pytest.mark.sanity
    def test_repository(self, repo: RepoBuilder) -> None:
        """The repository found while looking for the root is kept."""
        config = load_config(repo.path)
        assert config.repo is not None
        assert config.repo.top == repo.path.resolve()

    @pytest.mark.sanity
    def test_environment(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Environment values win over the home and are typed."""
        write_file(tmp_path, "gitversioned.toml", 'branch = "a"\nlocal = true\n')
        overrides = {
            "GITVERSIONED__BRANCH": "b",
            "GITVERSIONED__LOCAL": "false",
            "GITVERSIONED__SCOPES": '["x", "y"]',
            "GITVERSIONED__VERSION": "1.2.3",
            "GITVERSIONED__FALLBACK": "1.0.0",
            "GITVERSIONED__BUMP": "minor",
            "GITVERSIONED__TYPE": "dev",
            "GITVERSIONED__BRNCH": "ignored",
            "UNRELATED": "value",
        }
        config = load_config(tmp_path, env=overrides)
        assert (config.branch, config.local, config.scopes, config.version) == (
            "b",
            False,
            ["x", "y"],
            "1.2.3",
        )
        assert config.fallback == "1.0.0"
        assert config.keys_set == (
            "branch",
            "local",
            "branch (env)",
            "local (env)",
            "scopes (env)",
            "version (env)",
            "fallback (env)",
        )
        monkeypatch.setenv("GITVERSIONED__BRANCH", "from-process")
        assert load_config(tmp_path).branch == "from-process"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("files", "message"),
        [
            (
                {
                    "gitversioned.toml": 'branch = "a"\n',
                    "pyproject.toml": '[tool.gitversioned]\nbranch = "b"\n',
                },
                r"two homes: gitversioned\.toml and pyproject\.toml",
            ),
            ({"gitversioned.toml": 'brnch = "a"\n'}, "Did you mean `branch`"),
            ({"gitversioned.toml": 'zzzz = "a"\n'}, "unknown key `zzzz`.* Valid keys"),
            (
                {"pyproject.toml": '[tool.gitversioned]\noutput = "x.py"\n'},
                "`output` was removed in 0.4",
            ),
            ({"package.json": '{"gitversioned": ["main"]}'}, "must be a table"),
            ({"gitversioned.toml": 'dev = "weekly"\n'}, "invalid config.*dev"),
            ({"gitversioned.toml": 'tag = "release"\n'}, "must contain {version}"),
            (
                {
                    "gitversioned.toml": (
                        '[[targets]]\npath = "a.toml"\nkey = "a"\npattern = "b"\n'
                    )
                },
                "not both",
            ),
            ({"gitversioned.toml": "branch = \n"}, "cannot parse"),
        ],
        ids=[
            "two-homes",
            "near-miss",
            "unknown",
            "retired",
            "not-a-table",
            "bad-choice",
            "bad-tag",
            "key-and-pattern",
            "unparsable",
        ],
    )
    def test_invalid(self, tmp_path: Path, files: dict[str, str], message: str) -> None:
        """Every mistake in a home is a usage error that says what to change."""
        for name, text in files.items():
            write_file(tmp_path, name, text)
        with pytest.raises(ConfigError, match=message):
            load_config(tmp_path)

    @pytest.mark.sanity
    def test_invalid_environment(self, tmp_path: Path) -> None:
        """A bad override value is an error; an unknown override is ignored."""
        with pytest.raises(ConfigError, match="dev"):
            load_config(tmp_path, env={"GITVERSIONED__DEV": "weekly"})
        assert load_config(tmp_path, env={"GITVERSIONED__BRNCH": "x"}).branch == "main"
