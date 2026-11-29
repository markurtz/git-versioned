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
Locators: where the version sits inside each kind of file.

A locator takes a file's text and returns the spans to replace, so a stamp
changes those characters and nothing else. Manifests known by name have a
locator each; ``[[targets]]`` entries build one from a dotted key or a regular
expression.

Example:
::
    from pathlib import Path

    from gitversioned.locators import for_file

    kind, standard, locate = for_file(Path("Cargo.toml"))
    text = '[package]\nname = "demo"\nversion = "1.2.3"\n'
    span = locate(text)[0]
    assert text[span.start : span.end] == "1.2.3"
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from gitversioned.editors import (
    json_span,
    json_spans,
    toml_span,
    toml_table_spans,
    yaml_span,
)
from gitversioned.errors import ConfigError
from gitversioned.model import Standard

__all__ = [
    "Locator",
    "Span",
    "SpanKind",
    "by_key",
    "by_pattern",
    "cargo_lock",
    "for_file",
    "is_dockerfile",
    "is_known",
    "nothing",
    "npm_workspace",
]

SpanKind = Literal["version", "req", "date"]


_DOCKER_NAMES: Annotated[tuple[str, ...], "Base names of container build files"] = (
    "Dockerfile",
    "Containerfile",
)


_DOCKER_LABEL: Annotated[re.Pattern[str], "A literal OCI version label"] = re.compile(
    r"""org\.opencontainers\.image\.version\s*=\s*(?P<q>["']?)(?P<value>[^"'\s\\]+)(?P=q)"""
)


_NPM_DEPENDENCY_TABLES: Annotated[
    tuple[str, ...], "package.json tables that hold dependencies"
] = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)


_NPM_SINGLE_VERSION: Annotated[
    re.Pattern[str], "An npm range that names one version"
] = re.compile(r"^[\^~=]?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


_DEPENDENCY_DEPTH: Annotated[int, "JSON depth of a dependency entry"] = 2


_CARGO_DEPENDENCY_TABLE: Annotated[
    re.Pattern[str], "A Cargo table that holds dependencies"
] = re.compile(r"(^|\.)(dev-|build-)?dependencies$")


_INLINE_VERSION: Annotated[
    re.Pattern[str], "The version of an inline Cargo dependency table"
] = re.compile(r"""\bversion\s*=\s*(?P<q>["'])(?P<value>[^"']*)(?P=q)""")


_INLINE_PATH: Annotated[re.Pattern[str], "The path key of an inline table"] = (
    re.compile(r"\bpath\s*=")
)


_TABLE_VERSION: Annotated[
    re.Pattern[str], "The version line of a Cargo dependency table"
] = re.compile(r"""(?m)^\s*version\s*=\s*(["'])(?P<value>[^"']*)\1""")


_TABLE_PATH: Annotated[re.Pattern[str], "The path line of a Cargo dependency table"] = (
    re.compile(r"(?m)^\s*path\s*=")
)


_LOCK_ENTRY: Annotated[re.Pattern[str], "One package entry of a Cargo.lock"] = (
    re.compile(
        r'\[\[package\]\]\s*\nname = "(?P<name>[^"]+)"\s*\nversion = "(?P<value>[^"]+)"'
    )
)


@dataclass(frozen=True)
class Span:
    """
    One value to replace inside a file.

    :param kind: ``version`` for a version, ``req`` for a dependency requirement
        whose operator is kept, ``date`` for a release date.
    :param start: First character of the value.
    :param end: One past the last character.
    :param insert: True when the key is missing and a ``key: "value"`` line is
        added at ``start`` instead of a value being replaced.
    """

    kind: SpanKind
    start: int
    end: int
    insert: bool = False


def for_file(path: Path) -> tuple[str, Standard, Locator] | None:
    """
    Choose the locator for a file recognised by its name.

    :param path: The file.
    :returns: The kind of file, the version spelling it expects and its
        locator, or ``None`` when the name is not known.
    """
    if is_dockerfile(path.name):
        return "dockerfile", "semver", _docker
    return _NAMED.get(path.name)


def is_known(name: str) -> bool:
    """
    Tell whether discovery recognises a file name.

    :param name: File name without its folder.
    :returns: True for a known manifest or a Dockerfile.
    """
    return name in _NAMED or is_dockerfile(name)


def is_dockerfile(name: str) -> bool:
    """
    Tell whether a file name is a Dockerfile or Containerfile.

    :param name: File name without its folder.
    :returns: True for ``Dockerfile``, ``Dockerfile.dev``, ``app.Dockerfile``
        and the same spellings of ``Containerfile``.
    """
    return any(
        name == base or name.startswith(f"{base}.") or name.endswith(f".{base}")
        for base in _DOCKER_NAMES
    )


def nothing(text: str) -> list[Span]:  # noqa: ARG001
    """
    Locate nothing; the locator of a file that is written whole.

    :param text: File content.
    :returns: An empty list.
    """
    return []


def by_key(path: Path, key: str) -> Locator:
    """
    Build a locator for a dotted key in a TOML, JSON or YAML file.

    :param path: The file, whose suffix picks the format.
    :param key: Dotted path of the value, such as ``tool.demo.version``.
    :returns: The locator.
    :raises ConfigError: If the file's format has no keys.
    """
    parts = key.split(".")
    suffix = path.suffix.lower()
    if suffix == ".toml":
        return lambda text: _spans("version", toml_span(text, parts))
    if suffix == ".json":
        return lambda text: _spans("version", json_span(text, parts))
    if suffix in (".yaml", ".yml", ".cff"):
        return lambda text: _spans("version", yaml_span(text, parts))
    raise ConfigError(
        f"target {path.name}: `key` works for .toml, .json, .yaml and .yml files. "
        "Use `pattern` for other files."
    )


def by_pattern(path: Path, pattern: str) -> Locator:
    """
    Build a locator from a regular expression with a ``version`` group.

    :param path: The file, named in error messages.
    :param pattern: Regular expression; every match is a value to replace.
    :returns: The locator.
    :raises ConfigError: If the pattern is invalid or has no ``version`` group.
    """
    try:
        compiled = re.compile(pattern, re.MULTILINE)
    except re.error as error:
        raise ConfigError(f"target {path.name}: invalid pattern: {error}") from error
    if "version" not in compiled.groupindex:
        raise ConfigError(f"target {path.name}: pattern needs a (?P<version>...) group")
    return lambda text: [
        Span("version", match.start("version"), match.end("version"))
        for match in compiled.finditer(text)
    ]


def cargo_lock(names: set[str]) -> Locator:
    """
    Build a locator for the lock entries of the workspace's own crates.

    :param names: Names of the crates in the workspace.
    :returns: The locator.
    """
    return lambda text: [
        Span("version", match.start("value"), match.end("value"))
        for match in _LOCK_ENTRY.finditer(text)
        if match["name"] in names
    ]


def npm_workspace(names: set[str]) -> Locator:
    """
    Build a locator for a package.json in a repository with several packages.

    Besides the package's own version it finds dependencies on the other
    packages of the repository that name a single version (``1.2.0``,
    ``^1.2.0``, ``~1.2.0``), so they follow a release as Cargo path
    dependencies do. ``workspace:`` and ``*`` ranges are left alone.

    :param names: Names of the npm packages in the repository.
    :returns: The locator.
    """
    return lambda text: (
        _npm(text)
        + [
            Span("req", start, end)
            for path, (start, end) in json_spans(text).items()
            if len(path) == _DEPENDENCY_DEPTH
            and path[0] in _NPM_DEPENDENCY_TABLES
            and path[1] in names
            and _NPM_SINGLE_VERSION.match(text[start:end])
        ]
    )


def _spans(kind: SpanKind, *found: tuple[int, int] | None) -> list[Span]:
    return [Span(kind, span[0], span[1]) for span in found if span is not None]


def _pyproject(text: str) -> list[Span]:
    return _spans("version", toml_span(text, ["project", "version"]))


def _cargo(text: str) -> list[Span]:
    spans = _spans(
        "version",
        toml_span(text, ["package", "version"]),
        toml_span(text, ["workspace", "package", "version"]),
    )
    # Path dependencies pin the crates of the same workspace, inline
    # (`core = { path = "../core", version = "1.2.3" }`) or as a table.
    for name, start, end in toml_table_spans(text):
        parent, _, leaf = name.rpartition(".")
        if _CARGO_DEPENDENCY_TABLE.search(name):
            offset = start
            for line in text[start:end].splitlines(keepends=True):
                match = _INLINE_VERSION.search(line)
                if match and _INLINE_PATH.search(line):
                    spans += _spans(
                        "req",
                        (offset + match.start("value"), offset + match.end("value")),
                    )
                offset += len(line)
        elif leaf and _CARGO_DEPENDENCY_TABLE.search(parent):
            body = text[start:end]
            match = _TABLE_VERSION.search(body)
            if match and _TABLE_PATH.search(body):
                spans += _spans(
                    "req", (start + match.start("value"), start + match.end("value"))
                )
    return spans


def _npm(text: str) -> list[Span]:
    return _spans("version", json_span(text, ["version"]))


def _tauri(text: str) -> list[Span]:
    # Tauri 2 keeps the version at the top, Tauri 1 under `package`.
    return _npm(text) or _spans("version", json_span(text, ["package", "version"]))


def _helm(text: str) -> list[Span]:
    return _spans(
        "version", yaml_span(text, ["version"]), yaml_span(text, ["appVersion"])
    )


def _citation(text: str) -> list[Span]:
    spans = _spans("version", yaml_span(text, ["version"])) + _spans(
        "date", yaml_span(text, ["date-released"])
    )
    kinds = {span.kind for span in spans}
    # A citation file may leave both keys to the release: they are added at the
    # end, version first, so GitHub's citation names the latest release.
    end = len(text)
    if "date" not in kinds:
        spans.append(Span("date", end, end, insert=True))
    if "version" not in kinds:
        spans.append(Span("version", end, end, insert=True))
    return spans


def _docker(text: str) -> list[Span]:
    # A label that refers to a build argument is filled at build time.
    return [
        Span("version", match.start("value"), match.end("value"))
        for match in _DOCKER_LABEL.finditer(text)
        if not match["value"].startswith("$")
    ]


Locator = Callable[[str], list[Span]]


# Defined last: the table refers to the locators above.
_NAMED: Annotated[
    dict[str, tuple[str, Standard, Locator]],
    "Kind, version spelling and locator per manifest file name",
] = {
    "pyproject.toml": ("pyproject", "pep440", _pyproject),
    "Cargo.toml": ("cargo", "semver", _cargo),
    "package.json": ("npm", "semver", _npm),
    "tauri.conf.json": ("tauri", "semver", _tauri),
    "Chart.yaml": ("helm", "semver", _helm),
    "CITATION.cff": ("citation", "semver", _citation),
}
