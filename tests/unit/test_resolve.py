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


"""Unit tests for resolving a version from tags, archives and pins."""

from __future__ import annotations

import dataclasses
import inspect
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from gitversioned.commits import BumpPlan
from gitversioned.config import Config, load_config
from gitversioned.errors import ConfigError, EnvironmentProblemError
from gitversioned.model import Version
from gitversioned.resolve import (
    Resolved,
    latest_tag,
    match_tag,
    release_tags,
    resolve,
    tag_name,
)
from tests.conftest import RepoBuilder

# The second commit of the shared repository is made on this day.
SECOND_DAY = 20231116


class TestResolved:
    """A resolved version and how it was reached."""

    @pytest.fixture(
        params=[
            {"version": Version(1, 2, 3), "type": "release", "source": "tag"},
            {
                "version": Version(1, 2, 4, dev=5),
                "type": "dev",
                "source": "tag",
                "tag": "v1.2.3",
                "base": Version(1, 2, 3),
                "distance": 2,
                "sha": "abc1234def",
                "date": datetime(2026, 11, 25, tzinfo=timezone.utc),
                "dirty": ["a.txt"],
                "branch": "main",
            },
        ],
        ids=["minimal", "full"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Resolved, dict[str, Any]]:
        """A release with defaults and a development build with details."""
        return Resolved(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A dataclass of fourteen fields with a short hash property."""
        assert [item.name for item in dataclasses.fields(Resolved)] == [
            "version",
            "type",
            "source",
            "tag",
            "base",
            "distance",
            "sha",
            "date",
            "dirty",
            "known",
            "plan",
            "notes",
            "warnings",
            "branch",
        ]
        assert isinstance(inspect.getattr_static(Resolved, "short_sha"), property)

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Resolved, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; lists and the plan start empty."""
        resolved, arguments = valid_instances
        defaults = {
            "tag": None,
            "base": None,
            "distance": 0,
            "sha": None,
            "date": None,
            "dirty": [],
            "known": [],
            "plan": BumpPlan(None, ()),
            "notes": [],
            "warnings": [],
            "branch": None,
        }
        for name, value in {**defaults, **arguments}.items():
            assert getattr(resolved, name) == value

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Version, type and source are required."""
        with pytest.raises(TypeError):
            Resolved(version=Version(1, 0, 0))  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("sha", "expected"),
        [
            (None, None),
            ("", None),
            ("abc1234def5678", "abc1234"),
            ("1234567abc", "1234567"),
            ("0123456a89", "0123456a"),
            ("0000000000ab", "0000000000a"),
            ("0123456", "0123456"),
            ("abc", "abc"),
        ],
    )
    def test_short_sha(self, sha: str | None, expected: str | None) -> None:
        """Seven characters, or more until an all-digit hash with a zero has a letter."""
        resolved = Resolved(Version(1, 0, 0), "dev", "tag", sha=sha)
        assert resolved.short_sha == expected


class TestTagName:
    """Building a tag name from a template."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("template", "version", "expected"),
        [
            ("v{version}", "1.2.3", "v1.2.3"),
            ("v{version}", "1.3.0rc1", "v1.3.0-rc.1"),
            ("core-v{version}", "1.2.3.post2", "core-v1.2.3.post2"),
            ("{version}-final", "2.0.0", "2.0.0-final"),
        ],
    )
    def test_invocation(self, template: str, version: str, expected: str) -> None:
        """The placeholder takes the tag spelling of the version."""
        assert tag_name(template, Version.parse(version)) == expected


class TestMatchTag:
    """Reading a version out of a tag name."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("template", "name", "expected"),
        [
            ("v{version}", "v1.2.3", "1.2.3"),
            ("v{version}", "v1.3.0-rc.1", "1.3.0rc1"),
            ("v{version}", "v1.3.0rc1", "1.3.0rc1"),
            ("v{version}", "v1.2.3.post1", "1.2.3.post1"),
            ("core-v{version}", "core-v0.4.0", "0.4.0"),
            ("{version}", "1.0.0", "1.0.0"),
            ("{version}-final", "2.0.0-final", "2.0.0"),
        ],
    )
    def test_invocation(self, template: str, name: str, expected: str) -> None:
        """Both pre-release spellings give the same version."""
        found = match_tag(template, name)
        assert found is not None
        assert found.pep440() == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("template", "name"),
        [
            ("v{version}", "1.2.3"),
            ("v{version}", "core-v1.2.3"),
            ("v{version}", "v"),
            ("v{version}", "vv1.2.3"),
            ("v{version}", "v1.2"),
            ("v{version}", "v1.2.3.dev4"),
            ("v{version}", "v1.2.3+local"),
            ("{version}-final", "2.0.0"),
            ("{version}", "v1.0.0"),
        ],
    )
    def test_invalid(self, template: str, name: str) -> None:
        """Other prefixes, partial versions and development builds are no release tag."""
        assert match_tag(template, name) is None


class TestReleaseTags:
    """Keeping the release tags among tag names."""

    @pytest.mark.smoke
    def test_invocation(self) -> None:
        """Only names that follow the template are kept, in their order."""
        names = ["v1.0.0", "latest", "core-v2.0.0", "v1.1.0-rc.1", "v2"]
        assert release_tags("v{version}", names) == {
            "v1.0.0": Version(1, 0, 0),
            "v1.1.0-rc.1": Version(1, 1, 0, pre=("rc", 1)),
        }
        assert release_tags("core-v{version}", names) == {
            "core-v2.0.0": Version(2, 0, 0)
        }
        assert release_tags("v{version}", []) == {}


class TestLatestTag:
    """Naming the tag with the highest version."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (["v1.0.0", "v1.10.0", "v1.9.0"], "v1.10.0"),
            (["v1.3.0-rc.2", "v1.3.0", "v1.3.0-rc.10"], "v1.3.0"),
            (["v1.3.0-rc.2", "v1.2.9"], "v1.3.0-rc.2"),
            ([], None),
        ],
    )
    def test_invocation(self, names: list[str], expected: str | None) -> None:
        """Versions are compared, not their spellings."""
        assert latest_tag(release_tags("v{version}", names)) == expected


class TestResolve:
    """Resolving the version of a checkout."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """A clean tagged commit is that release; a later commit is a dev build."""
        repo.tag("v1.2.0")
        tagged = resolve(load_config(repo.path))
        assert (tagged.version, tagged.type, tagged.source, tagged.tag) == (
            Version(1, 2, 0),
            "release",
            "tag",
            "v1.2.0",
        )
        assert (tagged.distance, tagged.dirty, tagged.branch) == (0, [], "main")
        sha = repo.commit("feat: more")
        later = resolve(load_config(repo.path))
        assert later.version == Version(1, 2, 1, dev=SECOND_DAY, local=sha[:7])
        assert (later.type, later.base, later.distance, later.sha) == (
            "dev",
            Version(1, 2, 0),
            1,
            sha,
        )
        assert later.plan.level == "minor"
        assert later.known == [Version(1, 2, 0)]
        assert later.notes == ["base 1.2.0 from tag v1.2.0"]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("settings", "build_type", "expected"),
        [
            ({}, "nightly", "1.3.0-nightly.20231116"),
            ({"nightly": "major"}, "nightly", "2.0.0-nightly.20231116"),
            ({"dev": "next", "local": False}, "dev", "1.3.0-dev.20231116"),
            ({"dev": "minor", "local": False}, None, "1.3.0-dev.20231116"),
            ({}, "release", "1.3.0"),
            (
                {"formats": {"dev": "{next}.dev{distance}+{branch}.{sha}"}},
                None,
                "1.2.1-dev.1+main.SHA",
            ),
            (
                {"formats": {"nightly": "{base}.post{distance}.dev{date}"}},
                "nightly",
                "1.2.0-nightly.20231116+post.1",
            ),
        ],
    )
    def test_build_types(
        self,
        repo: RepoBuilder,
        settings: dict[str, Any],
        build_type: str | None,
        expected: str,
    ) -> None:
        """The build type and the base settings shape the version after a tag."""
        repo.tag("v1.2.0")
        sha = repo.commit("feat: more")
        config = Config(root=repo.path, **settings)
        resolved = resolve(config, build_type=build_type)  # ty: ignore[invalid-argument-type]
        assert resolved.version.semver() == expected.replace("SHA", sha[:7])
        assert resolved.type == (build_type or "dev")

    @pytest.mark.sanity
    def test_type_override(
        self, repo: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GITVERSIONED__TYPE picks the build type when no argument does."""
        repo.tag("v1.2.0")
        monkeypatch.setenv("GITVERSIONED__TYPE", "nightly")
        config = load_config(repo.path)
        assert resolve(config).type == "nightly"
        assert resolve(config, build_type="dev").type == "dev"

    @pytest.mark.sanity
    def test_after_a_candidate(self, repo: RepoBuilder) -> None:
        """A build after a candidate is based on the next candidate number."""
        repo.tag("v1.3.0-rc.1")
        repo.commit("fix: more")
        resolved = resolve(Config(root=repo.path, local=False))
        assert resolved.version.pep440() == f"1.3.0rc2.dev{SECOND_DAY}"
        assert resolve(Config(root=repo.path), build_type="release").version == (
            Version(1, 3, 0)
        )

    @pytest.mark.sanity
    def test_dirty(self, repo: RepoBuilder) -> None:
        """A changed tracked file makes a dev build marked dirty."""
        repo.tag("v1.2.0")
        repo.write("README.md", "# changed\n")
        resolved = resolve(load_config(repo.path))
        assert resolved.dirty == ["README.md"]
        assert resolved.type == "dev"
        assert resolved.version.local is not None
        assert resolved.version.local.endswith(".dirty")

    @pytest.mark.sanity
    def test_without_tags(self, repo: RepoBuilder) -> None:
        """Without a release tag the fallback is the base, and lookalikes are named."""
        repo.git("tag", "release-1.0.0")
        repo.git("tag", "1.1.0")
        resolved = resolve(Config(root=repo.path, fallback="0.5.0", local=False))
        assert (resolved.source, resolved.tag, resolved.base) == (
            "fallback",
            None,
            None,
        )
        assert resolved.version.pep440() == "0.5.0.dev20231115"
        assert resolved.distance == 1
        assert (
            "tags 1.1.0, release-1.0.0 look like versions but do not match"
            in (resolved.warnings[0])
        )
        assert resolve(
            Config(root=repo.path, fallback="0.5.0"), build_type="release"
        ).version == Version(0, 5, 0)

    @pytest.mark.sanity
    def test_packages(self, repo: RepoBuilder) -> None:
        """A package with its own tag counts only commits in its own folder."""
        repo.commit("feat: core", {"core/a.txt": "1\n"})
        repo.tag("core-v0.2.0")
        repo.tag("v1.0.0")
        repo.commit("fix: root", {"b.txt": "1\n"})
        config = Config(
            root=repo.path,
            packages={"core": {"path": "core", "tag": "core-v{version}"}},
        )  # ty: ignore[invalid-argument-type]
        template, scope = config.tag_and_scope("core")
        package = resolve(config, tag_template=template, path_scope=scope)
        assert (package.version, package.type, package.distance) == (
            Version(0, 2, 0),
            "release",
            0,
        )
        assert resolve(config).distance == 1
        repo.commit("fix: core", {"core/a.txt": "2\n"})
        assert resolve(config).distance == 1
        assert resolve(config, tag_template=template, path_scope=scope).distance == 1

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("setting", "expected", "source"),
        [
            ("2.5.0", "2.5.0", "pin"),
            ("branch", "3.1.0", "branch"),
            ("commit", "4.0.1", "commit"),
            ("file:VERSION", "5.0.0", "file"),
            ("python:tools.version:read", "6.0.0rc1", "function"),
        ],
    )
    def test_sources(
        self, repo: RepoBuilder, setting: str, expected: str, source: str
    ) -> None:
        """The version setting can name a pin, the branch, the commit, a file or a function."""
        repo.write("VERSION", "version 5.0.0\n")
        repo.write("tools/__init__.py", "")
        repo.write("tools/version.py", "def read():\n    return '6.0.0rc1'\n")
        repo.git("checkout", "-q", "-b", "release/3.1.0")
        repo.commit("chore: prepare 4.0.1")
        resolved = resolve(Config(root=repo.path, version=setting))
        assert (resolved.version.pep440(), resolved.source) == (expected, source)
        assert resolved.type == "release"
        assert expected.split("rc")[0] in resolved.notes[0]

    @pytest.mark.sanity
    def test_pin_argument(self, repo: RepoBuilder) -> None:
        """A pin passed in wins over every other source."""
        resolved = resolve(Config(root=repo.path, version="2.5.0"), pin="9.0.0.dev1")
        assert (resolved.version.pep440(), resolved.type, resolved.source) == (
            "9.0.0.dev1",
            "dev",
            "pin",
        )

    @pytest.mark.sanity
    def test_source_without_a_version(self, repo: RepoBuilder) -> None:
        """A branch or commit that names no version leaves the choice to tags."""
        repo.tag("v1.2.0")
        for setting in ("branch", "commit"):
            resolved = resolve(Config(root=repo.path, version=setting))
            assert (resolved.version, resolved.source) == (Version(1, 2, 0), "tag")

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("files", "expected", "source", "build_type"),
        [
            (
                {".git_archival.txt": "node: abc1234def\nref-names: tag: v1.4.0\n"},
                "1.4.0",
                "archive",
                "release",
            ),
            (
                {
                    ".git_archival.txt": (
                        "node: abc1234def\nnode-date: 2026-11-25T10:00:00+00:00\n"
                        "describe-name: v1.4.0-2-gabc1234\n"
                    )
                },
                "1.4.1.dev20261125+abc1234",
                "archive",
                "dev",
            ),
            (
                {
                    ".git_archival.txt": (
                        "node: abc1234def\nnode-date: 2026-11-25T10:00:00+00:00\n"
                    )
                },
                "0.1.0.dev20261125+abc1234",
                "archive",
                "dev",
            ),
            ({"PKG-INFO": "Version: 1.5.0rc1\n"}, "1.5.0rc1", "sdist", "release"),
            ({"PKG-INFO": "Version: 1.5.1.dev3\n"}, "1.5.1.dev3", "sdist", "dev"),
        ],
        ids=["archive-tag", "archive-ahead", "archive-untagged", "sdist", "sdist-dev"],
    )
    def test_without_git(
        self,
        tmp_path: Path,
        files: dict[str, str],
        expected: str,
        source: str,
        build_type: str,
    ) -> None:
        """Outside a repository an archive file or sdist metadata gives the version."""
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding="utf-8")
        resolved = resolve(load_config(tmp_path))
        assert (resolved.version.pep440(), resolved.source, resolved.type) == (
            expected,
            source,
            build_type,
        )

    @pytest.mark.sanity
    def test_fallback(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """With nothing to read, the fallback is used with a warning, or CI fails."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
        resolved = resolve(load_config(tmp_path))
        assert (resolved.version.pep440(), resolved.source) == (
            "0.1.0.dev20261118",
            "fallback",
        )
        assert "Set GITVERSIONED__VERSION" in resolved.warnings[0]
        monkeypatch.setenv("CI", "true")
        with pytest.raises(EnvironmentProblemError, match="cannot be resolved"):
            resolve(load_config(tmp_path))

    @pytest.mark.regression
    def test_sdist_inside_another_repository(self, repo: RepoBuilder) -> None:
        """An unpacked sdist in someone else's repository ignores that history."""
        repo.tag("v9.0.0")
        folder = repo.path / "vendor" / "demo-1.0.0"
        folder.mkdir(parents=True)
        (folder / "PKG-INFO").write_text("Version: 1.0.0\n", encoding="utf-8")
        resolved = resolve(load_config(folder))
        assert (resolved.version, resolved.source) == (Version(1, 0, 0), "sdist")

    @pytest.mark.regression
    def test_broken_change_file(self, repo: RepoBuilder) -> None:
        """A broken change file is ignored by a build."""
        repo.tag("v1.0.0")
        repo.commit("feat: more", {".changes/bad.md": "no front matter\n"})
        assert resolve(load_config(repo.path)).version.release == Version(1, 0, 1)

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("settings", "message"),
        [
            ({"version": "file:MISSING"}, "cannot read version file"),
            ({"version": "file:README.md"}, "holds no X.Y.Z version"),
            ({"version": "python:nowhere:read"}, "version function .* failed"),
            ({"version": "python:helper:text"}, "returned 'soon', not a version"),
            ({"formats": {"dev": "{next}.dev{nope}"}}, "unknown placeholder"),
            ({"formats": {"dev": "build-{distance}"}}, "not a PEP 440 version"),
        ],
    )
    def test_invalid(
        self, repo: RepoBuilder, settings: dict[str, Any], message: str
    ) -> None:
        """A source or format that gives no version is a usage error."""
        repo.write("helper.py", "def text():\n    return 'soon'\n")
        with pytest.raises(ConfigError, match=message):
            resolve(Config(root=repo.path, **settings))
