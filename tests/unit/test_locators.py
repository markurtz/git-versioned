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


"""Unit tests for the locators that find versions inside files."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import get_args

import pytest

from gitversioned import locators
from gitversioned.errors import ConfigError
from gitversioned.locators import (
    Span,
    by_key,
    by_pattern,
    cargo_lock,
    for_file,
    is_dockerfile,
    is_known,
    nothing,
    npm_workspace,
)

CARGO = """[package]
name = "app"
version = "1.0.0"

[dependencies]
core = { path = "../core", version = "1.0.0" }
serde = { version = "1.0.200" }
plain = "2.0.0"

[dev-dependencies.helper]
path = "../helper"
version = "1.0.0"

[dependencies.remote]
version = "3.0.0"
"""


def found(locate: locators.Locator, text: str) -> list[tuple[str, str]]:
    """List the kind and text of every span a locator finds."""
    return [(span.kind, text[span.start : span.end]) for span in locate(text)]


@pytest.mark.smoke
def test_span_kind() -> None:
    """A span holds a version, a requirement or a date."""
    assert get_args(locators.SpanKind) == ("version", "req", "date")


class TestSpan:
    """One value to replace inside a file."""

    @pytest.fixture(
        params=[
            {"kind": "version", "start": 3, "end": 8},
            {"kind": "date", "start": 9, "end": 9, "insert": True},
        ]
    )
    def valid_instances(self, request: pytest.FixtureRequest) -> tuple[Span, dict]:
        """A replacing span and an inserting one."""
        return Span(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of kind, start, end and the insert flag."""
        assert [item.name for item in dataclasses.fields(Span)] == [
            "kind",
            "start",
            "end",
            "insert",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[Span, dict]) -> None:
        """Arguments land on the fields; a span replaces by default."""
        span, arguments = valid_instances
        assert dataclasses.asdict(span) == {"insert": False, **arguments}

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Kind, start and end are required."""
        with pytest.raises(TypeError):
            Span("version", 1)  # ty: ignore[missing-argument]


class TestForFile:
    """Choosing a locator by file name."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("name", "described", "text", "expected"),
        [
            (
                "pyproject.toml",
                ("pyproject", "pep440"),
                '[project]\nname = "demo"\nversion = "1.0.0"\n',
                [("version", "1.0.0")],
            ),
            (
                "Cargo.toml",
                ("cargo", "semver"),
                CARGO,
                [("version", "1.0.0"), ("req", "1.0.0"), ("req", "1.0.0")],
            ),
            (
                "Cargo.toml",
                ("cargo", "semver"),
                '[workspace.package]\nversion = "2.0.0"\n',
                [("version", "2.0.0")],
            ),
            (
                "package.json",
                ("npm", "semver"),
                '{"name": "demo", "version": "1.0.0"}',
                [("version", "1.0.0")],
            ),
            (
                "tauri.conf.json",
                ("tauri", "semver"),
                '{"version": "2.0.0"}',
                [("version", "2.0.0")],
            ),
            (
                "tauri.conf.json",
                ("tauri", "semver"),
                '{"package": {"version": "1.5.0"}}',
                [("version", "1.5.0")],
            ),
            (
                "Chart.yaml",
                ("helm", "semver"),
                'name: chart\nversion: 0.1.0\nappVersion: "1.0.0"\n',
                [("version", "0.1.0"), ("version", "1.0.0")],
            ),
            (
                "CITATION.cff",
                ("citation", "semver"),
                "title: demo\nversion: 1.0.0\ndate-released: 2026-01-01\n",
                [("version", "1.0.0"), ("date", "2026-01-01")],
            ),
            (
                "Dockerfile",
                ("dockerfile", "semver"),
                (
                    'LABEL org.opencontainers.image.version="1.0.0"\n'
                    "LABEL org.opencontainers.image.version=$VERSION\n"
                ),
                [("version", "1.0.0")],
            ),
        ],
    )
    def test_invocation(
        self,
        tmp_path: Path,
        name: str,
        described: tuple[str, str],
        text: str,
        expected: list[tuple[str, str]],
    ) -> None:
        """Each known file gets its kind, its spelling and a working locator."""
        chosen = for_file(tmp_path / name)
        assert chosen is not None
        assert chosen[:2] == described
        assert found(chosen[2], text) == expected

    @pytest.mark.sanity
    def test_citation_inserts_missing_keys(self, tmp_path: Path) -> None:
        """A citation file without the keys gets both added at its end."""
        chosen = for_file(tmp_path / "CITATION.cff")
        assert chosen is not None
        text = "title: demo\n"
        assert chosen[2](text) == [
            Span("date", len(text), len(text), insert=True),
            Span("version", len(text), len(text), insert=True),
        ]

    @pytest.mark.sanity
    @pytest.mark.parametrize("name", ["setup.py", "README.md", "cargo.toml"])
    def test_invalid(self, tmp_path: Path, name: str) -> None:
        """A name discovery does not know gives None."""
        assert for_file(tmp_path / "folder" / name) is None


class TestIsKnown:
    """Whether discovery recognises a file name."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("pyproject.toml", True),
            ("Cargo.toml", True),
            ("package.json", True),
            ("tauri.conf.json", True),
            ("Chart.yaml", True),
            ("CITATION.cff", True),
            ("Containerfile", True),
            ("Cargo.lock", False),
            ("setup.cfg", False),
        ],
    )
    def test_invocation(self, name: str, expected: bool) -> None:
        """The six manifests and container files are known."""
        assert is_known(name) is expected


class TestIsDockerfile:
    """Recognising container build files."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Dockerfile", True),
            ("Dockerfile.dev", True),
            ("app.Dockerfile", True),
            ("Containerfile", True),
            ("api.Containerfile", True),
            ("dockerfile", False),
            ("Dockerfiles", False),
            ("docker-compose.yml", False),
        ],
    )
    def test_invocation(self, name: str, expected: bool) -> None:
        """The base name may carry a prefix or a suffix after a dot."""
        assert is_dockerfile(name) is expected


class TestNothing:
    """The locator of a file that is written whole."""

    @pytest.mark.smoke
    @pytest.mark.parametrize("text", ["", 'version = "1.0.0"\n'])
    def test_invocation(self, text: str) -> None:
        """Nothing is ever located."""
        assert nothing(text) == []


class TestByKey:
    """A locator for a dotted key."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("name", "key", "text"),
        [
            ("app.toml", "tool.app.version", '[tool.app]\nversion = "1.0.0"\n'),
            ("app.json", "meta.version", '{"meta": {"version": "1.0.0"}}'),
            ("app.yaml", "meta.version", "meta:\n  version: 1.0.0\n"),
            ("app.YML", "version", "version: '1.0.0'\n"),
            ("codemeta.cff", "version", "version: 1.0.0\n"),
        ],
    )
    def test_invocation(self, tmp_path: Path, name: str, key: str, text: str) -> None:
        """TOML, JSON and YAML files resolve the key to its value."""
        locate = by_key(tmp_path / name, key)
        assert found(locate, text) == [("version", "1.0.0")]
        assert locate("") == []

    @pytest.mark.sanity
    @pytest.mark.parametrize("name", ["version.txt", "setup.py", "Makefile"])
    def test_invalid(self, tmp_path: Path, name: str) -> None:
        """A format without keys is a usage error that points at pattern."""
        with pytest.raises(ConfigError, match="Use `pattern`"):
            by_key(tmp_path / name, "version")


class TestByPattern:
    """A locator from a regular expression."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path) -> None:
        """Every match of the version group is located, line by line."""
        locate = by_pattern(tmp_path / "a.txt", r'^VERSION = "(?P<version>[^"]+)"$')
        text = 'NAME = "x"\nVERSION = "1.0.0"\nVERSION = "2.0.0"\n'
        assert found(locate, text) == [("version", "1.0.0"), ("version", "2.0.0")]
        assert locate("nothing here") == []

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("pattern", "message"),
        [
            ("(unclosed", "invalid pattern"),
            (r"VERSION = (\S+)", "needs a"),
            (r"(?P<other>\d+)", "needs a"),
        ],
    )
    def test_invalid(self, tmp_path: Path, pattern: str, message: str) -> None:
        """A broken pattern or one without the group is a usage error."""
        with pytest.raises(ConfigError, match=message):
            by_pattern(tmp_path / "a.txt", pattern)


class TestCargoLock:
    """A locator for the workspace's own lock entries."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Only the named crates are located."""
        text = (
            '[[package]]\nname = "app"\nversion = "1.0.0"\n\n'
            '[[package]]\nname = "serde"\nversion = "1.0.200"\nsource = "registry"\n\n'
            '[[package]]\nname = "core"\nversion = "1.0.0"\n'
        )
        assert found(cargo_lock({"app", "core"}), text) == [
            ("version", "1.0.0"),
            ("version", "1.0.0"),
        ]
        assert cargo_lock(set())(text) == []


class TestNpmWorkspace:
    """A locator for a package.json among several packages."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """The own version and single-version sibling dependencies are located."""
        text = (
            '{"name": "@acme/app", "version": "1.0.0",'
            ' "dependencies": {"@acme/core": "^1.0.0", "react": "^18.0.0",'
            ' "@acme/ui": "workspace:*"},'
            ' "devDependencies": {"@acme/ui": "~1.0.0", "@acme/core": ">=1 <2"},'
            ' "scripts": {"@acme/core": "1.0.0"}}'
        )
        locate = npm_workspace({"@acme/core", "@acme/ui"})
        assert found(locate, text) == [
            ("version", "1.0.0"),
            ("req", "^1.0.0"),
            ("req", "~1.0.0"),
        ]

    @pytest.mark.sanity
    def test_invalid(self) -> None:
        """A broken manifest locates nothing."""
        assert npm_workspace({"a"})('{"version": ') == []
