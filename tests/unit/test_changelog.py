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


"""Unit tests for changelog entries, sections and files."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path
from typing import Any

import pytest

from gitversioned import changelog
from gitversioned.changelog import (
    Entry,
    Style,
    carried_entries,
    entries_from_commits,
    insert_section,
    read_section,
    render_section,
)
from gitversioned.config import Config
from gitversioned.errors import ConfigError
from gitversioned.forges import PullRequest
from gitversioned.git import Commit
from gitversioned.model import Version

ENTRIES = [
    Entry("Added", "cli", "add explain", 41),
    Entry("Added", None, "add json output"),
    Entry("Fixed", "core", "handle tabs", 40, breaking=True),
    Entry("Migrations", "core", "tabs are now errors", 40),
]

CHANGELOG = """# Changelog

Intro text.

## [Unreleased]

### Added

- **cli**: a hand-written note ([#7](https://example.com/acme/demo/pull/7))

### cli

#### Fixed

- **Breaking:** scoped by its heading (#8)

## [1.3.0-rc.1] - 2026-11-01

### Fixed

- from the candidate

## [1.2.0] - 2026-10-01

### Added

- an old feature
"""


@pytest.mark.smoke
def test_kinds() -> None:
    """The Keep a Changelog headings, in the order they are printed."""
    assert changelog.KINDS == (
        "Added",
        "Changed",
        "Deprecated",
        "Removed",
        "Fixed",
        "Security",
    )


@pytest.mark.smoke
def test_migrations() -> None:
    """The heading for breaking-change notes."""
    assert changelog.MIGRATIONS == "Migrations"


class TestEntry:
    """One line of a changelog section."""

    @pytest.fixture(
        params=[
            {"kind": "Added", "scope": None, "text": "add a thing"},
            {
                "kind": "Fixed",
                "scope": "cli",
                "text": "mend",
                "pull_request": 3,
                "breaking": True,
            },
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Entry, dict[str, Any]]:
        """A plain entry and a complete one."""
        return Entry(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of five fields."""
        assert [item.name for item in dataclasses.fields(Entry)] == [
            "kind",
            "scope",
            "text",
            "pull_request",
            "breaking",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Entry, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; number and breaking have defaults."""
        entry, arguments = valid_instances
        assert dataclasses.asdict(entry) == {
            "pull_request": None,
            "breaking": False,
            **arguments,
        }

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Kind, scope and text are required."""
        with pytest.raises(TypeError):
            Entry("Added")  # ty: ignore[missing-argument]


class TestStyle:
    """How sections are laid out."""

    @pytest.fixture(
        params=[
            {},
            {
                "layout": "scope",
                "sections": {"docs": "Documentation", "perf": False},
                "template": "## [$version]\n",
                "pr_path": "-/merge_requests",
                "pr_sign": "!",
                "compare_path": "-/compare",
            },
        ],
        ids=["defaults", "custom"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Style, dict[str, Any]]:
        """The default style and one with every field set."""
        return Style(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of six fields with its helpers."""
        assert [item.name for item in dataclasses.fields(Style)] == [
            "layout",
            "sections",
            "template",
            "pr_path",
            "pr_sign",
            "compare_path",
        ]
        assert isinstance(inspect.getattr_static(Style, "kinds"), property)
        assert list(inspect.signature(Style.from_config).parameters) == ["config"]
        assert list(inspect.signature(Style.kind_of).parameters) == [
            "self",
            "commit_type",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Style, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; the defaults are GitHub's."""
        style, arguments = valid_instances
        assert dataclasses.asdict(style) == {
            "layout": "kind",
            "sections": {},
            "template": None,
            "pr_path": "pull",
            "pr_sign": "#",
            "compare_path": "compare",
            **arguments,
        }

    @pytest.mark.sanity
    def test_from_config(self, tmp_path: Path) -> None:
        """Layout, sections and the template's text come from the settings."""
        (tmp_path / "section.md").write_text("## [$version]\n", encoding="utf-8")
        config = Config(
            root=tmp_path,
            changelog_layout="scope",
            changelog_sections={"docs": "Documentation", "perf": False},
            changelog_template="section.md",
        )
        assert Style.from_config(config) == Style(
            layout="scope",
            sections={"docs": "Documentation", "perf": False},
            template="## [$version]\n",
        )
        assert Style.from_config(Config(root=tmp_path)) == Style()

    @pytest.mark.sanity
    def test_from_config_invalid(self, tmp_path: Path) -> None:
        """A template file that cannot be read is a usage error."""
        config = Config(root=tmp_path, changelog_template="missing.md")
        with pytest.raises(ConfigError, match="cannot read changelog_template"):
            Style.from_config(config)

    @pytest.mark.sanity
    def test_kinds(self, valid_instances: tuple[Style, dict[str, Any]]) -> None:
        """Headings named in the settings follow the standard ones."""
        style, arguments = valid_instances
        extra = ("Documentation",) if arguments else ()
        assert style.kinds == (*changelog.KINDS, *extra)

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("commit_type", "default", "custom"),
        [
            ("feat", "Added", "Added"),
            ("fix", "Fixed", "Fixed"),
            ("docs", "Changed", "Documentation"),
            ("perf", "Changed", None),
            ("chore", None, None),
            ("deprecate", "Deprecated", "Deprecated"),
            ("unheard-of", "Changed", "Changed"),
        ],
    )
    def test_kind_of(
        self, commit_type: str, default: str | None, custom: str | None
    ) -> None:
        """A type maps to its heading, a renamed one, or None when hidden."""
        assert Style().kind_of(commit_type) == default
        style = Style(sections={"docs": "Documentation", "perf": False})
        assert style.kind_of(commit_type) == custom


class TestEntriesFromCommits:
    """Turning commits into entries."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Entries come oldest first, hidden types are left out, breaking ones kept."""
        commits = [
            Commit(
                "d", "chore!: drop python 3.9\n", "BREAKING CHANGE: use 3.10\nor newer"
            ),
            Commit("c", "Merge branch 'side'"),
            Commit("b", "chore: tidy"),
            Commit("a", "feat(cli): add explain (#41)"),
        ]
        assert entries_from_commits(commits) == [
            Entry("Added", "cli", "add explain", 41),
            Entry("Migrations", None, "use 3.10 or newer"),
            Entry("Changed", None, "drop python 3.9", breaking=True),
        ]
        assert entries_from_commits([]) == []

    @pytest.mark.sanity
    def test_pull_requests(self) -> None:
        """A pull request's title replaces the subject, and its block replaces both."""
        commits = [
            Commit("c", "Update things (#3)"),
            Commit("b", "fix: typo in subject (#2)"),
            Commit("a", "feat: squashed (#1)"),
        ]
        requests = {
            1: PullRequest(
                1,
                "feat(api): add search",
                "Intro\r\n\r\n## Changelog\r\n\r\n- add `search`\r\n### fixed\r\n"
                "* mend paging\r\n#### Unknown heading\r\n- still fixed\r\n\r\n"
                "## Notes\r\n- not an entry\r\n",
                (),
            ),
            2: PullRequest(
                2, "fix(cli)!: reject tabs", "BREAKING CHANGE: tabs fail now", ()
            ),
            3: PullRequest(3, "not conventional", "", ()),
        }
        assert entries_from_commits(commits, requests) == [
            Entry("Added", "api", "add `search`", 1),
            Entry("Fixed", "api", "mend paging", 1),
            Entry("Fixed", "api", "still fixed", 1),
            Entry("Migrations", "cli", "tabs fail now", 2),
            Entry("Fixed", "cli", "reject tabs", 2, breaking=True),
        ]

    @pytest.mark.sanity
    def test_style(self) -> None:
        """The style's sections rename and hide types."""
        style = Style(sections={"docs": "Documentation", "fix": False})
        commits = [Commit("b", "fix: hidden"), Commit("a", "docs: add a page")]
        assert entries_from_commits(commits, style=style) == [
            Entry("Documentation", None, "add a page")
        ]


class TestRenderSection:
    """Rendering one release section."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Kinds in order, breaking and scoped entries first, then migrations."""
        text = render_section(
            Version.parse("1.3.0rc1"),
            ENTRIES,
            day="2026-11-25",
            repo_url="https://example.com/acme/demo",
        )
        assert text == (
            "## [1.3.0-rc.1] - 2026-11-25\n\n"
            "### Added\n\n"
            "- **cli**: add explain ([#41](https://example.com/acme/demo/pull/41))\n"
            "- add json output\n\n"
            "### Fixed\n\n"
            "- **core**: **Breaking:** handle tabs "
            "([#40](https://example.com/acme/demo/pull/40))\n\n"
            "### Migrations\n\n"
            "- **core**: tabs are now errors "
            "([#40](https://example.com/acme/demo/pull/40))\n"
        )

    @pytest.mark.sanity
    def test_empty(self) -> None:
        """A release without entries says so."""
        assert render_section(Version(1, 0, 0), [], day="2026-11-25") == (
            "## [1.0.0] - 2026-11-25\n\nNo notable changes.\n"
        )

    @pytest.mark.sanity
    def test_scope_layout(self) -> None:
        """The scope layout nests kinds under scopes, unscoped entries last."""
        style = Style(layout="scope", pr_sign="!")
        text = render_section(
            Version(1, 3, 0),
            [*ENTRIES, Entry("Docs", None, "odd kind")],
            day="D",
            style=style,
        )
        assert text == (
            "## [1.3.0] - D\n\n"
            "### cli\n\n#### Added\n\n- add explain (!41)\n\n"
            "### core\n\n#### Fixed\n\n- **Breaking:** handle tabs (!40)\n\n"
            "### General\n\n#### Added\n\n- add json output\n\n"
            "#### Docs\n\n- odd kind\n\n"
            "### Migrations\n\n- **core**: tabs are now errors (!40)\n"
        )

    @pytest.mark.sanity
    def test_template(self) -> None:
        """A template is filled with every placeholder and tidied."""
        style = Style(
            template=(
                "## [$version] - $date\n\n\n\n[$pep440]($compare) $tag after $previous"
                "\n\n$entries\n\n$migrations\n"
            ),
            compare_path="-/compare",
        )
        text = render_section(
            Version.parse("1.3.0rc1"),
            ENTRIES[:1],
            day="2026-11-25",
            repo_url="https://example.com/acme/demo",
            style=style,
            tag="v1.3.0-rc.1",
            previous="v1.2.0",
        )
        assert text == (
            "## [1.3.0-rc.1] - 2026-11-25\n\n"
            "[1.3.0rc1](https://example.com/acme/demo/-/compare/v1.2.0...v1.3.0-rc.1) "
            "v1.3.0-rc.1 after v1.2.0\n\n"
            "### Added\n\n"
            "- **cli**: add explain ([#41](https://example.com/acme/demo/pull/41))\n"
        )
        bare = render_section(Version(1, 0, 0), [], day="D", style=style)
        assert bare == "## [1.0.0] - D\n\n[1.0.0]()  after \n\nNo notable changes.\n"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("template", "message"),
        [
            ("## [$version] $nope\n", "unknown placeholder"),
            ("## [$version] $\n", "unknown placeholder"),
            ("# $version\n", "must start with"),
        ],
    )
    def test_invalid(self, template: str, message: str) -> None:
        """A template with a bad placeholder or another heading is a usage error."""
        with pytest.raises(ConfigError, match=message):
            render_section(
                Version(1, 0, 0), [], day="D", style=Style(template=template)
            )


class TestCarriedEntries:
    """Entries a new section takes over from the changelog."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Unreleased notes and earlier candidates of the same release are carried."""
        assert carried_entries(CHANGELOG, Version(1, 3, 0)) == [
            Entry("Added", "cli", "a hand-written note", 7),
            Entry("Fixed", "cli", "scoped by its heading", 8, breaking=True),
            Entry("Fixed", None, "from the candidate"),
        ]

    @pytest.mark.sanity
    def test_other_releases(self) -> None:
        """Another release carries the unreleased notes only; a rebuild skips itself."""
        assert len(carried_entries(CHANGELOG, Version(2, 0, 0))) == 2
        assert len(carried_entries(CHANGELOG, Version(1, 3, 0, pre=("rc", 1)))) == 2
        assert carried_entries("", Version(1, 0, 0)) == []
        assert carried_entries("## [Unreleased]", Version(1, 0, 0)) == []

    @pytest.mark.sanity
    def test_kinds(self) -> None:
        """A custom heading is a kind only when it is passed in."""
        text = "## Unreleased\n\n### Documentation\n\n- add a page\n"
        assert carried_entries(text, Version(1, 0, 0)) == [
            Entry("Changed", "Documentation", "add a page")
        ]
        kinds = (*changelog.KINDS, "Documentation")
        assert carried_entries(text, Version(1, 0, 0), kinds) == [
            Entry("Documentation", None, "add a page")
        ]


class TestInsertSection:
    """Putting a release section into a changelog."""

    SECTION = "## [1.3.0] - 2026-11-25\n\n### Added\n\n- new\n"

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """A new file gets the header; a release goes above the earlier ones."""
        created = insert_section("", Version(1, 3, 0), self.SECTION)
        assert created.startswith("# Changelog\n\nAll notable changes")
        assert created.endswith("\n\n" + self.SECTION)
        text = "# Changelog\n\n## [1.2.0] - 2026-10-01\n\n- old\n"
        assert insert_section(text, Version(1, 3, 0), self.SECTION) == (
            "# Changelog\n\n" + self.SECTION + "\n## [1.2.0] - 2026-10-01\n\n- old\n"
        )

    @pytest.mark.sanity
    def test_replaces(self) -> None:
        """Unreleased is emptied, candidates of the release go, the rest stays."""
        text = insert_section(CHANGELOG, Version(1, 3, 0), self.SECTION)
        assert text == (
            "# Changelog\n\nIntro text.\n\n## [Unreleased]\n\n"
            + self.SECTION
            + "\n## [1.2.0] - 2026-10-01\n\n### Added\n\n- an old feature\n"
        )
        assert insert_section(text, Version(1, 3, 0), self.SECTION) == text

    @pytest.mark.sanity
    def test_without_releases(self) -> None:
        """A changelog with no release yet gets the section at its end."""
        assert insert_section("# Changelog", Version(1, 3, 0), self.SECTION) == (
            "# Changelog\n\n" + self.SECTION
        )


class TestReadSection:
    """Reading one version's section back."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path) -> None:
        """The section runs to the next heading, in either spelling of the version."""
        path = tmp_path / "CHANGELOG.md"
        path.write_text(CHANGELOG, encoding="utf-8")
        assert read_section(path, Version(1, 2, 0)) == (
            "## [1.2.0] - 2026-10-01\n\n### Added\n\n- an old feature\n"
        )
        assert read_section(path, Version.parse("1.3.0rc1")) == (
            "## [1.3.0-rc.1] - 2026-11-01\n\n### Fixed\n\n- from the candidate\n"
        )

    @pytest.mark.sanity
    def test_invalid(self, tmp_path: Path) -> None:
        """A missing file or version gives None."""
        path = tmp_path / "CHANGELOG.md"
        assert read_section(path, Version(1, 2, 0)) is None
        path.write_text(CHANGELOG, encoding="utf-8")
        assert read_section(path, Version(9, 9, 9)) is None
