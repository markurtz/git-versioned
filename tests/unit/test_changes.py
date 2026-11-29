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


"""Unit tests for change files."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path
from typing import Any

import pytest

from gitversioned.changes import Change, change_commits, read_changes, write_change
from gitversioned.commits import ChangeCommit
from gitversioned.config import Config
from gitversioned.errors import ConfigError


@pytest.fixture
def config(tmp_path: Path) -> Config:
    """Settings with one package that has its own tag and one that follows."""
    return Config(
        root=tmp_path,
        packages={
            "core": {"path": "packages/core/", "tag": "core-v{version}"},
            "web": {"path": "packages/web"},
        },
    )  # ty: ignore[invalid-argument-type]


def add_change(config: Config, name: str, text: str) -> None:
    """Write one file into the changes folder."""
    folder = config.root / config.changes
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


class TestChange:
    """One change file."""

    @pytest.fixture(
        params=[
            (
                {"path": ".changes/a.md", "type": "feat", "scope": None, "text": "add"},
                "feat: add",
            ),
            (
                {
                    "path": ".changes/b.md",
                    "type": "fix",
                    "scope": "cli",
                    "text": "mend",
                    "bump": "none",
                    "breaking": True,
                    "package": "core",
                },
                "fix(cli)!: mend",
            ),
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Change, dict[str, Any], str]:
        """A minimal and a complete change with the subject each one gives."""
        arguments, subject = request.param
        return Change(**arguments), arguments, subject

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of seven fields with a subject property."""
        assert [item.name for item in dataclasses.fields(Change)] == [
            "path",
            "type",
            "scope",
            "text",
            "bump",
            "breaking",
            "package",
        ]
        assert isinstance(inspect.getattr_static(Change, "subject"), property)

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Change, dict[str, Any], str]
    ) -> None:
        """Arguments land on the fields; the optional ones have defaults."""
        change, arguments, _subject = valid_instances
        assert dataclasses.asdict(change) == {
            "bump": None,
            "breaking": False,
            "package": None,
            **arguments,
        }

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Path, type, scope and text are required."""
        with pytest.raises(TypeError):
            Change(".changes/a.md", "feat")  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    def test_subject(self, valid_instances: tuple[Change, dict[str, Any], str]) -> None:
        """The change reads as a Conventional Commit subject."""
        change, _arguments, subject = valid_instances
        assert change.subject == subject


class TestReadChanges:
    """Reading the change files of the repository or a package."""

    @pytest.mark.smoke
    def test_invocation(self, config: Config) -> None:
        """Files are read in name order; the readme is not a change."""
        add_change(config, "README.md", "How to write a change file.\n")
        add_change(config, "notes.txt", "not a change\n")
        add_change(
            config,
            "b.md",
            "---\r\n# a comment\r\ntype: FIX\r\nscope: 'cli'  # why\r\n"
            'bump: "none"\r\nbreaking: yes\r\n\r\n---\r\nmend the\r\n  parser\r\n',
        )
        add_change(config, "a.md", "---\ntype: feat\n---\nadd a thing\n")
        assert read_changes(config) == [
            Change(".changes/a.md", "feat", None, "add a thing"),
            Change(
                ".changes/b.md", "fix", "cli", "mend the parser", "none", breaking=True
            ),
        ]

    @pytest.mark.sanity
    def test_packages(self, config: Config) -> None:
        """Only a package with its own tag takes its changes out of the repository's."""
        add_change(config, "a.md", "---\ntype: feat\npackage: core\n---\nfor core\n")
        add_change(config, "b.md", "---\ntype: feat\npackage: web\n---\nfor web\n")
        add_change(config, "c.md", "---\ntype: fix\n---\nfor all\n")
        assert [item.text for item in read_changes(config)] == ["for web", "for all"]
        assert [item.text for item in read_changes(config, "core")] == ["for core"]
        assert read_changes(config, "web") == []

    @pytest.mark.sanity
    def test_no_folder(self, config: Config) -> None:
        """Without the folder there are no changes."""
        assert read_changes(config) == []

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("add a thing\n", "starts with a --- block"),
            ("---\ntype: feat\nauthor: me\n---\nadd\n", "unknown line 'author: me'"),
            ("---\ntype feat\n---\nadd\n", "unknown line 'type feat'"),
            ("---\nscope: cli\n---\nadd\n", "`type` is required"),
            ("---\ntype: feat\n---\n  \n", "entry text after the --- block is empty"),
            ("---\ntype: feat\nbump: huge\n---\nadd\n", "bump must be one of"),
            ("---\ntype: feat\npackage: cli\n---\nadd\n", "unknown package 'cli'"),
        ],
    )
    def test_invalid(self, config: Config, text: str, message: str) -> None:
        """A malformed file is a usage error that names the file."""
        add_change(config, "bad.md", text)
        with pytest.raises(ConfigError, match=rf"\.changes/bad\.md: .*{message}"):
            read_changes(config)


class TestChangeCommits:
    """Change files as commit-like entries."""

    @pytest.mark.smoke
    def test_invocation(self, config: Config) -> None:
        """Each change becomes an entry with its subject, level and file."""
        add_change(
            config, "a.md", "---\ntype: feat\nscope: api\nbump: major\n---\nadd\n"
        )
        add_change(config, "b.md", "---\ntype: fix\npackage: core\n---\nmend\n")
        assert change_commits(config) == [
            ChangeCommit("", "feat(api): add", level="major", path=".changes/a.md")
        ]
        assert change_commits(config, "packages/core") == [
            ChangeCommit("", "fix: mend", path=".changes/b.md")
        ]
        assert change_commits(config, "packages/web") == change_commits(config)

    @pytest.mark.sanity
    def test_invalid(self, config: Config) -> None:
        """A malformed file is reported, not skipped."""
        add_change(config, "bad.md", "nothing\n")
        with pytest.raises(ConfigError):
            change_commits(config)


class TestWriteChange:
    """Writing a new change file."""

    @pytest.mark.smoke
    def test_invocation(self, config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
        """The file is named by date and text, and reads back as written."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
        path = write_change(config, type_="feat", text=" Add the `explain` flag! ")
        assert path == config.root / ".changes" / "20261118-add-the-explain-flag.md"
        assert path.read_text(encoding="utf-8") == (
            "---\ntype: feat\n---\nAdd the `explain` flag!\n"
        )
        full = write_change(
            config,
            type_="fix",
            text="Add the explain flag",
            scope="cli",
            breaking=True,
            bump="minor",
            package="core",
        )
        assert full.name == "20261118-add-the-explain-flag-2.md"
        assert read_changes(config, "core") == [
            Change(
                ".changes/20261118-add-the-explain-flag-2.md",
                "fix",
                "cli",
                "Add the explain flag",
                "minor",
                breaking=True,
                package="core",
            )
        ]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "slug"),
        [
            ("!!!", "change"),
            (
                "a rather long description that keeps going well past the limit",
                "a-rather-long-description-that-keeps",
            ),
            ("x" * 60, "x" * 40),
        ],
    )
    def test_slug(
        self, config: Config, monkeypatch: pytest.MonkeyPatch, text: str, slug: str
    ) -> None:
        """The name stops at a word within forty characters and is never empty."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
        path = write_change(config, type_="docs", text=text)
        assert path.name == f"20261118-{slug}.md"
