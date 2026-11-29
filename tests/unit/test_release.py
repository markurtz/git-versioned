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


"""Unit tests for planning, writing, proposing, tagging and publishing a release."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from gitversioned import release
from gitversioned.changelog import Entry
from gitversioned.commits import BumpPlan
from gitversioned.config import Config, load_config
from gitversioned.errors import (
    CheckFailedError,
    ConfigError,
    EnvironmentProblemError,
    NothingToReleaseError,
)
from gitversioned.model import Version
from gitversioned.release import (
    ReleasePlan,
    changelog_path,
    forge_release,
    maintenance_branch,
    open_release_pr,
    plan_release,
    publish_release,
    tag_release,
    write_release,
)
from tests import fake_gh
from tests.conftest import RepoBuilder

PACKAGES = (
    '[packages.core]\npath = "packages/core"\ntag = "core-v{version}"\n\n'
    '[packages.web]\npath = "packages/web"\n'
)


@pytest.fixture
def project(repo: RepoBuilder, monkeypatch: pytest.MonkeyPatch) -> RepoBuilder:
    """A repository at v1.0.0 with a feature and a fix since, on a fixed day."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
    repo.commit(
        "chore: manifest", {"package.json": '{"name": "demo", "version": "1.0.0"}'}
    )
    repo.tag("v1.0.0")
    repo.commit("feat(cli): add explain (#4)", {"a.txt": "1\n"})
    repo.commit("fix: handle tabs", {"b.txt": "1\n"})
    return repo


@pytest.mark.smoke
def test_release_branch() -> None:
    """The branch a release pull request is opened from."""
    assert release.RELEASE_BRANCH == "release/next"


@pytest.mark.smoke
def test_release_label() -> None:
    """The label every release pull request gets."""
    assert release.RELEASE_LABEL == "release"


@pytest.mark.smoke
def test_rc_label() -> None:
    """The label that turns a release pull request into a candidate."""
    assert release.RC_LABEL == "release:rc"


class TestReleasePlan:
    """Everything a release would do."""

    @pytest.fixture(
        params=[
            {
                "version": Version(1, 1, 0),
                "previous": Version(1, 0, 0),
                "tag": "v1.1.0",
                "level_note": "minor, from commits, from 1.0.0",
                "section": "## [1.1.0] - 2026-11-25\n",
                "files": ["CHANGELOG.md"],
            },
            {
                "version": Version(0, 1, 0),
                "previous": None,
                "tag": "core-v0.1.0",
                "level_note": "first release",
                "section": "## [0.1.0] - 2026-11-25\n",
                "files": [],
                "entries": [Entry("Added", None, "add")],
                "bump": BumpPlan("minor", ()),
                "package": "core",
                "title": "release(core): core-v0.1.0",
                "branch": "release/next-core",
                "base": "trunk",
                "consumed": [".changes/a.md"],
            },
        ],
        ids=["minimal", "full"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[ReleasePlan, dict[str, Any]]:
        """A plan with defaults and one with every field set."""
        return ReleasePlan(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A dataclass of thirteen fields."""
        assert [item.name for item in dataclasses.fields(ReleasePlan)] == [
            "version",
            "previous",
            "tag",
            "level_note",
            "section",
            "files",
            "entries",
            "bump",
            "package",
            "title",
            "branch",
            "base",
            "consumed",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[ReleasePlan, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; the defaults are the repository's release."""
        plan, arguments = valid_instances
        defaults = {
            "entries": [],
            "bump": BumpPlan(None, ()),
            "package": None,
            "title": "",
            "branch": "release/next",
            "base": "main",
            "consumed": [],
        }
        for name, value in {**defaults, **arguments}.items():
            assert getattr(plan, name) == value

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The first six fields are required."""
        with pytest.raises(TypeError):
            ReleasePlan(Version(1, 0, 0), None, "v1.0.0")  # ty: ignore[missing-argument]


class TestChangelogPath:
    """Which changelog a release edits."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("changelog", "package", "expected"),
        [
            ("CHANGELOG.md", None, "CHANGELOG.md"),
            ("docs/HISTORY.md", "web", "docs/HISTORY.md"),
            ("CHANGELOG.md", "core", "packages/core/CHANGELOG.md"),
            (False, None, None),
            (False, "core", None),
        ],
    )
    def test_invocation(
        self,
        tmp_path: Path,
        changelog: str | bool,
        package: str | None,
        expected: str | None,
    ) -> None:
        """A package with its own tag has its own file; off means none."""
        config = Config.model_validate(
            {
                "root": tmp_path,
                "changelog": changelog,
                "packages": {
                    "core": {"path": "packages/core/", "tag": "core-v{version}"},
                    "web": {"path": "packages/web"},
                },
            }
        )
        assert changelog_path(config, package) == expected


class TestMaintenanceBranch:
    """Whether a branch is a maintenance branch."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("branch", "expected"),
        [
            ("1.x", True),
            ("release/2.1.x", True),
            ("main", False),
            ("1.X", False),
            ("", False),
            (None, False),
        ],
    )
    def test_invocation(
        self, tmp_path: Path, branch: str | None, expected: bool
    ) -> None:
        """Branch names are matched against the patterns, case and all."""
        config = Config(root=tmp_path, branches=["*.x", "release/*"])
        assert maintenance_branch(config, branch) is expected
        assert maintenance_branch(Config(root=tmp_path), branch) is False


class TestPlanRelease:
    """Computing what a release would do."""

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder) -> None:
        """Commits pick the version, fill the section and name the files."""
        plan = plan_release(load_config(project.path), use_forge=False)
        assert (plan.version, plan.previous, plan.tag) == (
            Version(1, 1, 0),
            Version(1, 0, 0),
            "v1.1.0",
        )
        assert plan.level_note == "minor, from commits, from 1.0.0"
        assert plan.section == (
            "## [1.1.0] - 2026-11-18\n\n"
            "### Added\n\n- **cli**: add explain (#4)\n\n"
            "### Fixed\n\n- handle tabs\n"
        )
        assert plan.files == ["CHANGELOG.md", "package.json"]
        assert (plan.title, plan.branch, plan.base, plan.package) == (
            "release: v1.1.0",
            "release/next",
            "main",
            None,
        )
        assert plan.bump.level == "minor"
        assert plan.consumed == []
        assert project.git("status", "--porcelain") == ""

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "version", "note"),
        [
            ({"version": "3.0.0"}, "3.0.0", "set by VERSION, from 1.0.0"),
            ({"bump": "major"}, "2.0.0", "major, from --bump, from 1.0.0"),
            ({"version": "patch"}, "1.0.1", "patch, from VERSION, from 1.0.0"),
            ({"pre": "rc"}, "1.1.0rc1", "minor, from commits, from 1.0.0"),
            ({"post": True}, "1.0.0.post1", "set by --post, from 1.0.0"),
            (
                {"GITVERSIONED__BUMP": "major"},
                "2.0.0",
                "major, from GITVERSIONED__BUMP, from 1.0.0",
            ),
            (
                {"GITVERSIONED__BUMP": "1.5.0"},
                "1.5.0",
                "set by GITVERSIONED__BUMP, from 1.0.0",
            ),
        ],
    )
    def test_overrides(
        self,
        project: RepoBuilder,
        monkeypatch: pytest.MonkeyPatch,
        arguments: dict[str, Any],
        version: str,
        note: str,
    ) -> None:
        """A version, a level, a kind or a variable replaces what commits ask for."""
        options = {name: value for name, value in arguments.items() if name.islower()}
        for name in arguments.keys() - options.keys():
            monkeypatch.setenv(name, arguments[name])
        plan = plan_release(load_config(project.path), use_forge=False, **options)
        assert (plan.version.pep440(), plan.level_note) == (version, note)

    @pytest.mark.sanity
    def test_forge(self, project: RepoBuilder, github_cli: Path) -> None:
        """A pull request's title and labels replace the commit's."""
        pull = {
            "number": 4,
            "title": "feat(cli): explain every decision",
            "body": "",
            "labels": [{"name": "release:major"}],
            "url": "",
        }
        github_cli.write_text(
            json.dumps({"pulls": {"4": pull}, "calls": []}), encoding="utf-8"
        )
        plan = plan_release(load_config(project.path))
        assert "explain every decision (#4)" in plan.section
        assert (plan.version, plan.level_note) == (
            Version(2, 0, 0),
            "major, from label, from 1.0.0",
        )
        skipped = plan_release(load_config(project.path), use_forge=False)
        assert skipped.version == Version(1, 1, 0)

    @pytest.mark.sanity
    def test_packages(self, project: RepoBuilder) -> None:
        """A package with its own tag gets its own version, files and branch."""
        project.commit(
            "feat: core things",
            {
                "gitversioned.toml": PACKAGES,
                "packages/core/Cargo.toml": (
                    '[package]\nname = "core"\nversion = "0.0.0"\n'
                ),
                ".changes/a.md": "---\ntype: fix\npackage: core\n---\nmend core\n",
            },
        )
        plan = plan_release(load_config(project.path), package="core", use_forge=False)
        assert (plan.version, plan.tag, plan.level_note) == (
            Version(0, 1, 0),
            "core-v0.1.0",
            "first release",
        )
        assert (plan.title, plan.branch) == (
            "release(core): core-v0.1.0",
            "release/next-core",
        )
        assert plan.files == [
            "packages/core/CHANGELOG.md",
            "packages/core/Cargo.toml",
            ".changes/a.md",
        ]
        assert plan.consumed == [".changes/a.md"]
        assert "- mend core" in plan.section

    @pytest.mark.sanity
    def test_maintenance(self, project: RepoBuilder) -> None:
        """A maintenance branch releases into itself and stays on its line."""
        project.git("checkout", "-q", "-b", "1.x")
        config = Config(root=project.path, branches=["*.x"])
        plan = plan_release(config, use_forge=False)
        assert (plan.base, plan.branch) == ("1.x", "release/next-1.x")
        with pytest.raises(CheckFailedError, match=r"outside the 1\.x line"):
            plan_release(config, bump="major", use_forge=False)

    @pytest.mark.sanity
    def test_invalid(self, project: RepoBuilder, tmp_path: Path) -> None:
        """Nothing to release, an older version and missing pieces are refused."""
        config = load_config(project.path)
        with pytest.raises(CheckFailedError, match="is not newer than v1.0.0"):
            plan_release(config, version="0.9.0", use_forge=False)
        with pytest.raises(ConfigError, match="unknown package"):
            plan_release(config, package="core", use_forge=False)
        project.write("gitversioned.toml", PACKAGES)
        with pytest.raises(ConfigError, match="has no `tag` of its own"):
            plan_release(load_config(project.path), package="web", use_forge=False)
        outside = tmp_path / "outside"
        outside.mkdir()
        with pytest.raises(EnvironmentProblemError, match="needs a git repository"):
            plan_release(Config(root=outside), use_forge=False)

    @pytest.mark.sanity
    def test_nothing_to_release(self, repo: RepoBuilder) -> None:
        """Maintenance commits alone release nothing, and a post needs a final."""
        with pytest.raises(CheckFailedError, match="needs an earlier final release"):
            plan_release(load_config(repo.path), post=True, use_forge=False)
        repo.tag("v1.0.0")
        repo.commit("chore: tidy")
        with pytest.raises(NothingToReleaseError):
            plan_release(load_config(repo.path), use_forge=False)


class TestWriteRelease:
    """Applying a plan to the working tree."""

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder) -> None:
        """The changelog, the committed targets and used change files change."""
        project.write(".changes/a.md", "---\ntype: feat\n---\nfrom a file\n")
        config = load_config(project.path)
        plan = plan_release(config, use_forge=False)
        assert write_release(config, plan) == [
            "CHANGELOG.md",
            "package.json",
            ".changes/a.md",
        ]
        assert "## [1.1.0] - 2026-11-18" in project.read("CHANGELOG.md")
        assert "- from a file" in project.read("CHANGELOG.md")
        assert project.read("package.json") == '{"name": "demo", "version": "1.1.0"}'
        assert not (project.path / ".changes/a.md").exists()
        assert write_release(config, plan) == []

    @pytest.mark.sanity
    def test_without_changelog(self, project: RepoBuilder) -> None:
        """With the changelog off only the targets change."""
        config = Config(root=project.path, changelog=False)
        plan = plan_release(config, use_forge=False)
        assert write_release(config, plan) == ["package.json"]
        assert not (project.path / "CHANGELOG.md").exists()


class TestOpenReleasePr:
    """Opening or updating the release pull request."""

    @pytest.mark.smoke
    def test_invocation(
        self, project: RepoBuilder, remote: Path, github_cli: Path
    ) -> None:
        """One commit goes to the release branch and the pull request is opened."""
        start = project.git("rev-parse", "HEAD")
        config = load_config(project.path)
        plan, request, opened = open_release_pr(config)
        assert (plan.tag, request.number, opened) == ("v1.1.0", 57, True)
        assert (request.title, request.labels) == ("release: v1.1.0", ("release",))
        assert "Merging this pull request releases `v1.1.0`" in request.body
        assert project.git("rev-parse", "HEAD") == start
        assert project.git("status", "--porcelain") == ""
        pushed = project.git("log", "--format=%s", "origin/main..release/next")
        assert pushed == "release: v1.1.0"
        assert fake_gh.read_state(github_cli)["pulls"]["57"]["base"] == "main"

    @pytest.mark.sanity
    def test_update(self, project: RepoBuilder, remote: Path, github_cli: Path) -> None:
        """A second run updates the open pull request; its rc label is honoured."""
        open_release_pr(load_config(project.path))
        state = fake_gh.read_state(github_cli)
        state["pulls"]["57"]["labels"].append({"name": "release:rc"})
        github_cli.write_text(json.dumps(state), encoding="utf-8")
        project.commit("feat!: break things")
        plan, request, opened = open_release_pr(load_config(project.path))
        assert (plan.tag, request.number, opened) == ("v2.0.0-rc.1", 57, False)
        assert fake_gh.read_state(github_cli)["pulls"]["57"]["title"] == (
            "release: v2.0.0-rc.1"
        )

    @pytest.mark.sanity
    def test_invalid(
        self,
        project: RepoBuilder,
        remote: Path,
        github_cli: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A dirty tree, another branch, an untagged release and no gh are refused."""
        config = load_config(project.path)
        project.write("a.txt", "changed\n")
        with pytest.raises(CheckFailedError, match="uncommitted changes"):
            open_release_pr(config)
        project.git("checkout", "-q", "--", "a.txt")
        project.git("checkout", "-q", "-b", "feature")
        with pytest.raises(CheckFailedError, match="runs on 'main', not 'feature'"):
            open_release_pr(load_config(project.path))
        project.git("checkout", "-q", "main")
        project.commit("release: v1.1.0")
        with pytest.raises(NothingToReleaseError, match="Run release --tag first"):
            open_release_pr(load_config(project.path))
        monkeypatch.setenv("FAKE_GH_SIGNED_OUT", "1")
        with pytest.raises(EnvironmentProblemError, match="release --pr needs"):
            open_release_pr(load_config(project.path))


class TestTagRelease:
    """Tagging the release commit."""

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder, remote: Path) -> None:
        """The merged release commit is tagged with the name in its subject."""
        config = load_config(project.path)
        write_release(config, plan_release(config, use_forge=False))
        sha = project.commit("release: v1.1.0")
        assert tag_release(load_config(project.path)) == ("v1.1.0", sha, True)
        assert project.git("ls-remote", "--tags", "origin", "v1.1.0").startswith(sha)
        assert project.git("cat-file", "-t", "v1.1.0") == "commit"

    @pytest.mark.sanity
    def test_by_hand(self, project: RepoBuilder) -> None:
        """A version tags HEAD by hand; annotated tags carry the section."""
        project.write(
            "CHANGELOG.md", "# Changelog\n\n## [1.1.0] - 2026-11-18\n\n- notes\n"
        )
        sha = project.commit("docs: changelog")
        config = Config(root=project.path, annotated=True)
        assert tag_release(config, version="1.1.0") == ("v1.1.0", sha, False)
        assert project.git("cat-file", "-t", "v1.1.0") == "tag"
        assert "## [1.1.0] - 2026-11-18" in project.git(
            "tag", "-l", "--format=%(contents)", "v1.1.0"
        )

    @pytest.mark.sanity
    def test_not_pushed(self, project: RepoBuilder, remote: Path) -> None:
        """With pushing off the tag stays local."""
        config = Config(root=project.path, changelog=False)
        assert tag_release(config, version="1.1.0", push=False)[2] is False
        assert project.git("ls-remote", "--tags", "origin") == ""

    @pytest.mark.sanity
    def test_invalid(self, project: RepoBuilder) -> None:
        """No release commit, an existing tag, an older one or no section fail."""
        config = Config(root=project.path, changelog=False)
        with pytest.raises(CheckFailedError, match="nothing to tag"):
            tag_release(config)
        with pytest.raises(CheckFailedError, match="tag v1.0.0 already exists"):
            tag_release(config, version="1.0.0")
        with pytest.raises(CheckFailedError, match="is not newer than"):
            tag_release(config, version="0.9.0")
        with pytest.raises(CheckFailedError, match="does not follow the tag template"):
            tag_release(config, version="1.1.0.dev1")
        project.write("CHANGELOG.md", "# Changelog\n")
        with pytest.raises(CheckFailedError, match=r"has no \[1.1.0\] section"):
            tag_release(Config(root=project.path), version="1.1.0")


class TestForgeRelease:
    """Creating the forge release for the tag at HEAD."""

    @pytest.mark.smoke
    def test_invocation(self, project: RepoBuilder, github_cli: Path) -> None:
        """The release carries the changelog section without its heading."""
        project.write(
            "CHANGELOG.md", "# Changelog\n\n## [1.1.0-rc.1] - 2026-11-18\n\n- notes\n"
        )
        project.commit("docs: changelog")
        project.tag("v1.1.0-rc.1")
        config = Config(root=project.path, forge_release=True)
        asset = project.path / "demo.whl"
        url = forge_release(config, files=[asset])
        assert url == "https://github.com/acme/acme/releases/tag/v1.1.0-rc.1"
        assert fake_gh.read_state(github_cli)["releases"]["v1.1.0-rc.1"] == {
            "tag": "v1.1.0-rc.1",
            "notes": "- notes",
            "draft": False,
            "prerelease": True,
            "assets": ["demo.whl"],
        }

    @pytest.mark.sanity
    def test_skipped(self, project: RepoBuilder, no_gh: None) -> None:
        """It is skipped when the setting is off or the forge cannot be used."""
        assert forge_release(Config(root=project.path)) is None
        assert forge_release(Config(root=project.path, forge_release=True)) is None

    @pytest.mark.sanity
    def test_invalid(self, project: RepoBuilder, github_cli: Path) -> None:
        """A commit without a release tag has no release to create."""
        config = Config(root=project.path, forge_release=True)
        with pytest.raises(CheckFailedError, match="HEAD has no release tag"):
            forge_release(config)
        project.tag("v1.1.0")
        assert forge_release(Config(root=project.path, forge_release=True)) == (
            "https://github.com/acme/acme/releases/tag/v1.1.0"
        )
        assert fake_gh.read_state(github_cli)["releases"]["v1.1.0"]["notes"] == "v1.1.0"


class TestPublishRelease:
    """Publishing the release tagged at HEAD."""

    @pytest.mark.smoke
    def test_invocation(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The tag at HEAD is published, with pre-releases marked."""
        seen: dict[str, Any] = {}

        def fake_publish(config: Config, **arguments: Any) -> release.Published:
            seen.update(arguments)
            return release.Published(commands=["npm publish"], dry_run=True)

        monkeypatch.setattr(release, "publish", fake_publish)
        project.tag("v1.1.0-rc.1")
        name, done = publish_release(load_config(project.path), dry_run=True)
        assert (name, done.commands, done.dry_run) == (
            "v1.1.0-rc.1",
            ["npm publish"],
            True,
        )
        assert seen == {"package": None, "prerelease": True, "dry_run": True}

    @pytest.mark.sanity
    def test_invalid(self, project: RepoBuilder) -> None:
        """An untagged commit or a package without its own tag is refused."""
        with pytest.raises(CheckFailedError, match="HEAD has no release tag"):
            publish_release(load_config(project.path))
        project.write("gitversioned.toml", PACKAGES)
        with pytest.raises(ConfigError, match="has no `tag` of its own"):
            publish_release(load_config(project.path), package="web")
