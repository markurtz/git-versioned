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

"""Unit tests for the scoped value locators."""

from __future__ import annotations

from pathlib import Path

import pytest

from gitversioned.editors import (
    json_span,
    json_spans,
    read_exact,
    toml_span,
    toml_table_spans,
    write_exact,
    yaml_span,
)

TOML = """# comment
name = "root"

[package]
name = "demo"   # the name
version = "1.0.0"  # keep me

[workspace.package]
version = '2.0.0'

[tool]
poetry.version = "3.0.0"

[dependencies]
serde = { version = "1" }
"""

JSON = """{
  "name": "demo",
  "nested": {"version": "9.0.0", "list": [1, {"version": "7.0.0"}]},
  "escaped": "a \\" quote",
  "version": "1.2.3"
}
"""

YAML = """apiVersion: v2
name: chart
# a comment
version: 0.1.0 # trailing
appVersion: "1.0.0"
catalog:
  react: ^18.0.0
  acme-core: 1.0.0
other:
  acme-core: 5.0.0
"""


def cut(source: str, span: tuple[int, int] | None) -> str | None:
    """Give the text a span covers, or None without a span."""
    return source[span[0] : span[1]] if span else None


class TestTomlTableSpans:
    """TOML text split into its tables."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Each table is named with the span of its body; the root has no name."""
        found = toml_table_spans(TOML)
        assert [name for name, _start, _end in found] == [
            "",
            "package",
            "workspace.package",
            "tool",
            "dependencies",
        ]
        bodies = {name: TOML[start:end] for name, start, end in found}
        assert bodies["workspace.package"].strip() == "version = '2.0.0'"
        assert bodies[""].startswith("# comment")

    @pytest.mark.sanity
    def test_empty(self) -> None:
        """Text without a header is one unnamed table."""
        assert toml_table_spans("") == [("", 0, 0)]
        assert toml_table_spans('name = "x"\n') == [("", 0, 11)]


class TestTomlSpan:
    """TOML values are found by table and key."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (["package", "version"], "1.0.0"),
            (["workspace", "package", "version"], "2.0.0"),
            (["tool", "poetry", "version"], "3.0.0"),
            (["name"], "root"),
        ],
    )
    def test_invocation(self, path: list[str], expected: str) -> None:
        """Each path resolves to the value between its quotes."""
        assert cut(TOML, toml_span(TOML, path)) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "path", [["package", "missing"], ["missing", "version"], ["missing"]]
    )
    def test_invalid(self, path: list[str]) -> None:
        """A key or table that is not there gives no span."""
        assert toml_span(TOML, path) is None

    @pytest.mark.regression
    def test_replace_keeps_everything_else(self) -> None:
        """Replacing a span changes only the value."""
        span = toml_span(TOML, ["package", "version"])
        assert span is not None
        start, end = span
        changed = TOML[:start] + "9.9.9" + TOML[end:]
        assert changed == TOML.replace('version = "1.0.0"', 'version = "9.9.9"')
        assert "# keep me" in changed


class TestJsonSpan:
    """JSON values are found by key path."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (["version"], "1.2.3"),
            (["nested", "version"], "9.0.0"),
            (["nested", "list", "1", "version"], "7.0.0"),
            (["escaped"], 'a \\" quote'),
        ],
    )
    def test_invocation(self, path: list[str], expected: str) -> None:
        """Nested keys and list indexes resolve; escaped quotes do not confuse it."""
        assert cut(JSON, json_span(JSON, path)) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "path"),
        [
            (JSON, ["missing"]),
            (JSON, ["nested"]),
            ('{"version": "1.0', ["version"]),
            ("", ["version"]),
        ],
    )
    def test_invalid(self, text: str, path: list[str]) -> None:
        """A missing key, a value that is not a string or a broken file gives None."""
        assert json_span(text, path) is None


class TestJsonSpans:
    """Every string value of a JSON document."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """String values are listed by path; numbers and containers are not."""
        found = json_spans(JSON)
        assert {path: JSON[start:end] for path, (start, end) in found.items()} == {
            ("name",): "demo",
            ("nested", "version"): "9.0.0",
            ("nested", "list", "1", "version"): "7.0.0",
            ("escaped",): 'a \\" quote',
            ("version",): "1.2.3",
        }

    @pytest.mark.sanity
    @pytest.mark.parametrize("text", ["", '{"a": ', "[1, 2", "nonsense"])
    def test_invalid(self, text: str) -> None:
        """A broken document gives no spans instead of an exception."""
        assert json_spans(text) == {}


class TestYamlSpan:
    """YAML scalars are found by mapping path."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (["version"], "0.1.0"),
            (["appVersion"], "1.0.0"),
            (["catalog", "acme-core"], "1.0.0"),
            (["other", "acme-core"], "5.0.0"),
        ],
    )
    def test_invocation(self, path: list[str], expected: str) -> None:
        """Top-level and nested keys resolve; comments and quotes are left out."""
        assert cut(YAML, yaml_span(YAML, path)) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "path"),
        [
            (YAML, ["missing"]),
            (YAML, ["catalog", "missing"]),
            (YAML, ["catalog"]),
            ("version: |\n  block\n", ["version"]),
            ("version: [1, 2]\n", ["version"]),
            ("version: 'open\n", ["version"]),
            ("version:\n", ["version"]),
        ],
        ids=["no-key", "no-nested-key", "mapping", "block", "flow", "open", "empty"],
    )
    def test_invalid(self, text: str, path: list[str]) -> None:
        """Keys that are missing or hold no plain scalar give no span."""
        assert yaml_span(text, path) is None


class TestReadExact:
    """Reading text without touching its line endings."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        "text", ["a\r\nb\r\n", "a\nb\n", "a\rb", "", "caf\u00e9\n"]
    )
    def test_invocation(self, tmp_path: Path, text: str) -> None:
        """Every line ending comes back as written."""
        path = tmp_path / "file.txt"
        path.write_bytes(text.encode())
        assert read_exact(path) == text

    @pytest.mark.sanity
    def test_invalid(self, tmp_path: Path) -> None:
        """A file that is not there raises the usual error."""
        with pytest.raises(FileNotFoundError):
            read_exact(tmp_path / "missing.txt")


class TestWriteExact:
    """Writing text without touching its line endings."""

    @pytest.mark.smoke
    @pytest.mark.parametrize("text", ["a\r\nb\r\n", "a\nb\n", "a\rb", ""])
    def test_invocation(self, tmp_path: Path, text: str) -> None:
        """Every line ending survives, and missing folders are created."""
        path = tmp_path / "nested" / "file.txt"
        write_exact(path, text)
        assert path.read_bytes() == text.encode()
