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

"""
The configuration model, its homes and its environment overrides.

A repository keeps its settings in exactly one home. Unknown keys are errors,
and any root key can be overridden with ``GITVERSIONED__KEY`` in the
environment. Every key has a default, so most repositories set none.

Example:
::
    from pathlib import Path
    from gitversioned.config import load_config

    config = load_config(Path.cwd())
    print(config.home, config.tag, config.scopes)
"""

from __future__ import annotations

import configparser
import difflib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    model_validator,
)

from gitversioned import git
from gitversioned.compat import tomllib
from gitversioned.environment import ENV_PREFIX, NON_SETTING_OVERRIDES
from gitversioned.errors import ConfigError
from gitversioned.model import LevelName, Version

__all__ = [
    "DEFAULT_TYPES",
    "BumpBase",
    "Config",
    "PackageConfig",
    "Registry",
    "TargetConfig",
    "find_homes",
    "find_root",
    "load_config",
]

DEFAULT_TYPES: Annotated[tuple[str, ...], "Commit types the template allows"] = (
    "feat",
    "fix",
    "perf",
    "refactor",
    "docs",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
    "deprecate",
    "release",
)


_FUNCTION_SOURCE: Annotated[
    re.Pattern[str], "A version source that names a function"
] = re.compile(r"python:[^:]+:[^:]+")


BumpBase = Literal["patch", "minor", "major", "next"]


Registry = Literal["pypi", "crates", "npm"]


_RETIRED: Annotated[
    dict[str, str], "Settings removed in 0.4 and what replaces each"
] = {
    "output": "version.py has one fixed home; list other files in [[targets]].",
    "output_strategies": "set `module_template` to shape version.py.",
    "overrides": "most files are discovered; list the rest in [[targets]].",
    "version_type": "pass --type, or set GITVERSIONED__TYPE.",
    "version_standard": "pass --standard; each file gets its own spelling.",
    "regex_tag": 'set `tag`, such as tag = "v{version}".',
    "auto_increment": "set `dev` and `nightly`.",
    "source_type": "set `version`: auto, branch, commit, file:PATH or python:M:F.",
    "dirty_ignore": "stamped files and build folders never count as dirty.",
    "logging": "use -v, -vv or -q.",
}


_RETIRED_PREFIXES: Annotated[
    dict[str, str], "Families of settings removed in 0.4, by prefix"
] = {
    "regex_": 'set `tag`, such as tag = "v{version}".',
    "format_": "set `formats = {dev = ..., nightly = ...}`.",
    "version_source_": "set `version`: auto, branch, commit, file:PATH or python:M:F.",
}


class TargetConfig(BaseModel):
    """
    A file to stamp that discovery cannot find on its own.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        description="File to stamp, relative to the project root.",
    )
    key: str | None = Field(
        default=None,
        description="Dotted path of the value in a TOML, JSON or YAML file.",
    )
    pattern: str | None = Field(
        default=None,
        description="Regular expression with a ``version`` group, for any text file.",
    )
    commit: bool | None = Field(
        default=None,
        description=(
            "Whether the release pull request commits the file; the default depends on"
            " the kind of file."
        ),
    )

    @model_validator(mode="after")
    def _one_locator(self) -> TargetConfig:
        if self.key and self.pattern:
            raise ValueError("a target takes `key` or `pattern`, not both")
        return self


class PackageConfig(BaseModel):
    """
    A package with its own folder and, optionally, its own tag.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        description="Package folder, relative to the project root.",
    )
    tag: str | None = Field(
        default=None,
        description=(
            "Tag template such as ``core-v{version}``; without it the package follows "
            "the repository version."
        ),
    )

    @model_validator(mode="after")
    def _tag_template(self) -> PackageConfig:
        if self.tag is not None and "{version}" not in self.tag:
            raise ValueError("`tag` must contain {version}")
        return self


class Config(BaseModel):
    """
    Every setting gitversioned has.

    A configuration is a snapshot for one command: it opens its repository once
    and keeps what git answered.
    """

    model_config = ConfigDict(extra="forbid")

    version: str = Field(
        default="auto",
        description=(
            "``auto`` to resolve from git tags, a pinned version, or a source: "
            "``branch`` or ``commit`` (the first ``X.Y.Z`` in the branch name or the "
            "``HEAD`` subject), ``file:PATH`` or ``python:MODULE:FUNCTION``."
        ),
    )
    fallback: str = Field(
        default="0.1.0",
        description="Base version when no tag exists yet.",
    )
    tag: str = Field(
        default="v{version}",
        description="Tag template; also how release tags are recognised.",
    )
    annotated: bool = Field(
        default=False,
        description="Create annotated tags carrying the changelog section.",
    )
    branch: str = Field(
        default="main",
        description="Branch releases are cut from.",
    )
    dev: BumpBase = Field(
        default="patch",
        description="Base of a development build.",
    )
    nightly: BumpBase = Field(
        default="next",
        description="Base of a nightly build.",
    )
    date: Literal["commit", "build"] = Field(
        default="commit",
        description="Date used in development and nightly versions.",
    )
    local: bool = Field(
        default=True,
        description="Add the commit hash to development builds.",
    )
    changelog: str | Literal[False] = Field(
        default="CHANGELOG.md",
        description="Changelog file, or ``False`` to turn it off.",
    )
    types: list[str] = Field(
        default_factory=lambda: list(DEFAULT_TYPES),
        description="Allowed commit types.",
    )
    scopes: list[str] | str = Field(
        default_factory=list,
        description=(
            "Allowed scopes; an entry ending in ``.toml`` names a file whose table "
            "names are scopes."
        ),
    )
    targets: list[TargetConfig] = Field(
        default_factory=list,
        description="Extra files to stamp.",
    )
    packages: dict[str, PackageConfig] = Field(
        default_factory=dict,
        description="Packages with their own folder and optional tag.",
    )
    formats: dict[Literal["dev", "nightly"], str] = Field(
        default_factory=dict,
        description=(
            "PEP 440 templates for ``dev`` and ``nightly`` versions, with ``{next}``, "
            "``{base}``, ``{distance}``, ``{date}``, ``{sha}`` and ``{branch}`` "
            "placeholders."
        ),
    )
    module_template: str | None = Field(
        default=None,
        description=(
            "File holding a ``string.Template`` for the generated ``version.py``."
        ),
    )
    levels: dict[str, LevelName] = Field(
        default_factory=dict,
        description=(
            "Bump level per commit type, replacing the defaults (``feat`` minor, "
            "maintenance types none, others patch). Breaking changes are major."
        ),
    )
    zero_shift: bool = Field(
        default=True,
        description="Below 1.0.0, shift every level down one.",
    )
    changelog_layout: Literal["kind", "scope"] = Field(
        default="kind",
        description=(
            "``kind`` (kinds, then scope in bold) or ``scope`` (a heading per scope, "
            "then kinds)."
        ),
    )
    changelog_sections: dict[str, str | Literal[False]] = Field(
        default_factory=dict,
        description="Changelog heading per commit type; ``false`` hides the type.",
    )
    changelog_template: str | None = Field(
        default=None,
        description="File holding a ``string.Template`` for a release section.",
    )
    changes: str = Field(
        default=".changes",
        description="Folder of change files, each one changelog entry.",
    )
    forge: Literal["auto", "github", "gitlab", "gitea"] = Field(
        default="auto",
        description="``auto``, ``github``, ``gitlab`` or ``gitea``.",
    )
    forge_release: bool = Field(
        default=False,
        description=(
            "Create a release on the forge, with the changelog section as notes, when "
            "``release --tag`` pushes a tag. Off by default, since many release "
            "workflows already create one."
        ),
    )
    branches: list[str] = Field(
        default_factory=list,
        description=(
            "Maintenance branches (glob patterns) releases may also be cut from."
        ),
    )
    exclude: list[str] = Field(
        default_factory=list,
        description="Files discovery leaves alone (glob patterns).",
    )
    semver_checks: bool = Field(
        default=False,
        description=(
            "Raise the level when ``cargo semver-checks`` finds a breaking API change."
        ),
    )
    publish: list[Registry] | None = Field(
        default=None,
        description=(
            "Registries ``release --publish`` uploads to; by default every one with a "
            "package."
        ),
    )

    root: Path = Field(
        default_factory=Path.cwd,
        exclude=True,
        description="Project root the paths are relative to.",
    )
    home: str = Field(
        default="defaults",
        exclude=True,
        description="Where the settings were read from, for messages.",
    )
    keys_set: tuple[str, ...] = Field(
        default=(),
        exclude=True,
        description="Names of the settings the home or the environment set.",
    )
    _repo: list[git.Repo | None] = PrivateAttr(default_factory=list)

    @classmethod
    def key_names(cls) -> list[str]:
        """
        :returns: The names of the settings a home may hold.
        """
        return [name for name, field in cls.model_fields.items() if not field.exclude]

    @property
    def repo(self) -> git.Repo | None:
        """
        :return: The git repository holding the project root, opened once per
            configuration, or ``None`` outside a work tree.
        """
        if not self._repo:
            self._repo.append(git.Repo.open(self.root))
        return self._repo[0]

    def package(self, name: str) -> PackageConfig:
        """
        Look up a package from ``[packages]``.

        :param name: Package name.
        :returns: The package's settings.
        :raises ConfigError: If no package has that name.
        """
        if name not in self.packages:
            raise ConfigError(
                f"unknown package {name!r}. Packages: "
                f"{', '.join(self.packages) or 'none configured'}."
            )
        return self.packages[name]

    def tag_and_scope(self, package: str | None) -> tuple[str, str | None]:
        """
        Work out the tag template and commit scope for the repository or a package.

        A package with its own ``tag`` is versioned from the commits in its own
        folder; any other package follows the repository.

        :param package: Package name from ``[packages]``, or ``None``.
        :returns: The tag template and the folder whose commits count.
        :raises ConfigError: If the package is unknown.
        """
        item = self.package(package) if package is not None else None
        if item is None or item.tag is None:
            return self.tag, None
        return item.tag, item.path

    def own_tag_folders(self) -> list[Path]:
        """
        List the folders of packages that carry their own tags.

        Commits that only touch these folders belong to the package's releases,
        not to the repository's.

        :returns: Absolute package folders.
        """
        return [
            (self.root / item.path).resolve()
            for item in self.packages.values()
            if item.tag
        ]

    def allowed_scopes(self) -> list[str]:
        """
        Resolve the allowed scopes, reading any scopes file that is named.

        A scope ending in ``.toml`` is a file whose table names are scopes, so a
        list can mix a file with extra names. Package names are always allowed
        once any scope is restricted.

        :returns: Scope names; an empty list allows any scope.
        :raises ConfigError: If a scopes file is missing or not valid TOML.
        """
        entries = [self.scopes] if isinstance(self.scopes, str) else self.scopes
        scopes: list[str] = []
        for entry in entries:
            names = self._scopes_file(entry) if entry.endswith(".toml") else [entry]
            scopes += [name for name in names if name not in scopes]
        if scopes:
            scopes += [name for name in self.packages if name not in scopes]
        return scopes

    @model_validator(mode="after")
    def _valid_tag_and_version(self) -> Config:
        if "{version}" not in self.tag:
            raise ValueError("`tag` must contain {version}")
        source = self.version
        if not (
            source in ("auto", "branch", "commit")
            or source.startswith(("file:", "python:"))
            or Version.try_parse(source) is not None
        ):
            raise ValueError(
                "`version` must be auto, branch, commit, file:PATH, "
                f"python:MODULE:FUNCTION or a version, not {source!r}"
            )
        if source.startswith("python:") and not _FUNCTION_SOURCE.fullmatch(source):
            raise ValueError(
                f"`version` {source!r} must name a function: python:MODULE:FUNCTION"
            )
        return self

    def _scopes_file(self, name: str) -> list[str]:
        # Read the table names of one scopes file.
        path = self.root / name
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ConfigError(f"cannot read scopes file {path}: {error}") from error
        return [key for key, value in data.items() if isinstance(value, dict)]


def find_homes(root: Path) -> list[tuple[str, dict[str, Any]]]:
    """
    Find every config home in a folder that holds settings.

    :param root: Folder to look in.
    :returns: A label and settings table per home, in priority order.
    """
    found = (_read_home(root, relative) for relative in _HOMES)
    return [home for home in found if home is not None]


def find_root(start: Path) -> Path:
    """
    Find the project root for a starting folder.

    The root is the nearest parent holding a config home or an unpacked source
    distribution (``PKG-INFO``), searching no higher than the repository root;
    failing that the repository root, then the start.

    :param start: Folder the command was started in.
    :returns: The project root.
    """
    return _locate(start)[0]


def load_config(
    start: Path | None = None, *, env: dict[str, str] | None = None
) -> Config:
    """
    Load the configuration for a project.

    :param start: Folder the command was started in; defaults to the current one.
    :param env: Environment to read overrides from; defaults to ``os.environ``.
    :returns: The validated configuration.
    :raises ConfigError: For two homes, an unknown key or an invalid value.
    """
    environment = os.environ if env is None else env
    root, repo = _locate(start or Path.cwd())
    homes = find_homes(root)
    if len(homes) > 1:
        names = " and ".join(label for label, _ in homes)
        raise ConfigError(
            f"settings found in two homes: {names}. Keep them in one file."
        )
    label, table = homes[0] if homes else ("defaults", {})
    if not isinstance(table, dict):
        raise ConfigError(f"{label} must be a table")
    data: dict[str, Any] = dict(table)
    valid = Config.key_names()
    for name in data:
        if name not in valid:
            raise ConfigError(
                f"unknown key `{name}` in {label}.{_suggest(name, valid)} "
                f"Valid keys: {', '.join(valid)}."
            )
    keys_set = sorted(data)
    for name, value in environment.items():
        if not name.startswith(ENV_PREFIX):
            continue
        key = name[len(ENV_PREFIX) :].lower()
        if key in NON_SETTING_OVERRIDES:
            continue
        if key not in valid:
            # The environment is shared with other tools and older gitversioned
            # releases, so a stale variable warns instead of stopping a build.
            logger.warning(
                "ignoring unknown environment override {}.{}",
                name,
                _suggest(key, valid),
            )
            continue
        data[key] = _coerce(value) if key not in ("version", "fallback") else value
        keys_set.append(f"{key} (env)")
    try:
        config = Config(**data)
    except ValidationError as error:
        problems = "; ".join(
            (f"{'.'.join(str(part) for part in item['loc'])}: " if item["loc"] else "")
            + str(item["msg"]).removeprefix("Value error, ")
            for item in error.errors()
        )
        raise ConfigError(f"invalid config in {label}: {problems}") from error
    config.root = root
    config._repo.append(repo)  # noqa: SLF001
    config.home = label
    config.keys_set = tuple(keys_set)
    logger.info(f"settings from {label}: {', '.join(keys_set) or 'all defaults'}")
    return config


def _pyproject_table(name: str, text: str) -> tuple[str, dict[str, Any]] | None:
    # Read ``[tool.gitversioned]`` from a pyproject file.
    table = tomllib.loads(text).get("tool", {}).get("gitversioned")
    return (f"{name} [tool.gitversioned]", table) if table is not None else None


def _cargo_table(name: str, text: str) -> tuple[str, dict[str, Any]] | None:
    # Read the gitversioned metadata table from a Cargo manifest.
    data = tomllib.loads(text)
    for section in ("workspace", "package"):
        table = data.get(section, {}).get("metadata", {}).get("gitversioned")
        if table is not None:
            return f"{name} [{section}.metadata.gitversioned]", table
    return None


def _npm_table(name: str, text: str) -> tuple[str, dict[str, Any]] | None:
    # Read the ``gitversioned`` key from a package.json file.
    table = json.loads(text).get("gitversioned")
    return (f'{name} "gitversioned"', table) if table is not None else None


def _setup_cfg_table(name: str, text: str) -> tuple[str, dict[str, Any]] | None:
    # Read ``[tool:gitversioned]`` from a setup.cfg file.
    parser = configparser.ConfigParser()
    parser.read_string(text)
    if not parser.has_section("tool:gitversioned"):
        return None
    table = {key: _coerce(value) for key, value in parser["tool:gitversioned"].items()}
    return f"{name} [tool:gitversioned]", table


def _own_file_table(name: str, text: str) -> tuple[str, dict[str, Any]] | None:
    # Read a gitversioned.toml file, which is settings from top to bottom.
    return name, tomllib.loads(text)


def _read_home(root: Path, relative: str) -> tuple[str, dict[str, Any]] | None:
    # Return the label and settings table of a home file, if it holds one.
    path = root / relative
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        return _HOMES[relative](relative, text)
    except (tomllib.TOMLDecodeError, json.JSONDecodeError, configparser.Error) as error:
        raise ConfigError(f"cannot parse {path}: {error}") from error


def _coerce(value: str) -> Any:
    # Turn an environment or INI string into a typed value when it is JSON.
    text = value.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _locate(start: Path) -> tuple[Path, git.Repo | None]:
    start = start.resolve()
    repo = git.Repo.open(start)
    top = repo.top if repo is not None else None
    current = start
    while True:
        if find_homes(current) or (current / "PKG-INFO").is_file():
            return current, repo
        if current in (top, current.parent):
            break
        current = current.parent
    return (top if top is not None and start.is_relative_to(top) else start), repo


def _suggest(name: str, valid: list[str]) -> str:
    # Return a hint naming the nearest valid key, or the 0.3 key's replacement.
    retired = _RETIRED.get(name) or next(
        (hint for prefix, hint in _RETIRED_PREFIXES.items() if name.startswith(prefix)),
        None,
    )
    if retired:
        return f" `{name}` was removed in 0.4: {retired}"
    close = difflib.get_close_matches(name, valid, n=1)
    return f" Did you mean `{close[0]}`?" if close else ""


_HOMES: Annotated[
    dict[str, Callable[[str, str], tuple[str, dict[str, Any]] | None]],
    "Reader per config home, in priority order",
] = {
    ".config/gitversioned.toml": _own_file_table,
    "gitversioned.toml": _own_file_table,
    "pyproject.toml": _pyproject_table,
    "Cargo.toml": _cargo_table,
    "package.json": _npm_table,
    "setup.cfg": _setup_cfg_table,
}
