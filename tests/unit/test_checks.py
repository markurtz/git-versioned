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


"""Unit tests for title, commit, tag and repository checks."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path
from typing import Any, get_args

import pytest

from gitversioned import checks
from gitversioned.checks import (
    Finding,
    check_commits,
    check_repo,
    check_tag,
    check_title,
    worst_exit_code,
)
from gitversioned.config import Config, load_config
from tests.conftest import RepoBuilder


def statuses(findings: list[Finding]) -> list[tuple[str, str]]:
    """List the status and area of each finding."""
    return [(item.status, item.area) for item in findings]


@pytest.mark.smoke
def test_status() -> None:
    """A finding passes, warns or fails."""
    assert get_args(checks.Status) == ("ok", "warn", "fail")


class TestFinding:
    """One line of a check report."""

    @pytest.fixture(
        params=[
            {"status": "ok", "area": "git", "message": "full history"},
            {"status": "fail", "area": "config", "message": "bad", "exit_code": 2},
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Finding, dict[str, Any]]:
        """A passing finding and a failing one with its own exit code."""
        return Finding(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of status, area, message and exit code."""
        assert [item.name for item in dataclasses.fields(Finding)] == [
            "status",
            "area",
            "message",
            "exit_code",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Finding, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; a failure exits with 1 by default."""
        finding, arguments = valid_instances
        assert dataclasses.asdict(finding) == {"exit_code": 1, **arguments}

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Status, area and message are required."""
        with pytest.raises(TypeError):
            Finding("ok", "git")  # ty: ignore[missing-argument]


class TestWorstExitCode:
    """The exit code of a report."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("findings", "expected"),
        [
            ([], 0),
            ([Finding("ok", "a", "m"), Finding("warn", "b", "m", exit_code=3)], 0),
            ([Finding("fail", "a", "m"), Finding("ok", "b", "m")], 1),
            ([Finding("fail", "a", "m"), Finding("fail", "b", "m", exit_code=3)], 3),
        ],
    )
    def test_invocation(self, findings: list[Finding], expected: int) -> None:
        """Only failures count, and the highest code wins."""
        assert worst_exit_code(findings) == expected


class TestCheckTitle:
    """Validating a title."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        "title",
        ["feat: add a thing", "fix(cli)!: mend (#3)", "docs(cli,core): two scopes"],
    )
    def test_invocation(self, tmp_path: Path, title: str) -> None:
        """A valid title gives one passing finding that repeats it."""
        config = Config(root=tmp_path, scopes=["cli", "core"])
        assert check_title(config, title) == [Finding("ok", "title", title)]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("title", "messages"),
        [
            ("Add a thing", ["is not a Conventional Commit title"]),
            ("feature: add", ["unknown type 'feature'. Types: feat, fix"]),
            ("feat(api): add", ["unknown scope 'api'. Scopes: cli, core"]),
            (
                "wip(cli, api): add",
                ["unknown type 'wip'", "unknown scope 'api'"],
            ),
        ],
    )
    def test_invalid(self, tmp_path: Path, title: str, messages: list[str]) -> None:
        """Each problem is its own failing finding under the given area."""
        config = Config(root=tmp_path, scopes=["cli", "core"], types=["feat", "fix"])
        findings = check_title(config, title, area="abc1234")
        assert statuses(findings) == [("fail", "abc1234")] * len(messages)
        for finding, message in zip(findings, messages, strict=True):
            assert message in finding.message

    @pytest.mark.sanity
    def test_any_scope(self, tmp_path: Path) -> None:
        """Without a scopes setting any scope passes."""
        findings = check_title(Config(root=tmp_path), "feat(anything): add")
        assert statuses(findings) == [("ok", "title")]


class TestCheckCommits:
    """Validating the commits of a range."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """Valid commits and the ones git writes itself give one passing finding."""
        repo.tag("v1.0.0")
        repo.commit("feat: one")
        repo.commit("Merge branch 'side' into main")
        repo.commit('Revert "feat: one"')
        config = load_config(repo.path)
        assert check_commits(config, "v1.0.0..HEAD") == [
            Finding("ok", "commits", "3 commits")
        ]
        assert check_commits(config, "HEAD~1") == [Finding("ok", "commits", "1 commit")]

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """Each bad commit fails under its short hash; a bad range is a usage error."""
        repo.tag("v1.0.0")
        bad = repo.commit("added things")
        repo.commit("fix: fine")
        worse = repo.commit("wip: more")
        config = load_config(repo.path)
        findings = check_commits(config, "v1.0.0..HEAD")
        assert statuses(findings) == [("fail", worse[:7]), ("fail", bad[:7])]
        unknown = check_commits(config, "v9.9.9..HEAD")
        assert (unknown[0].message, unknown[0].exit_code) == (
            "unknown revision 'v9.9.9'.",
            2,
        )
        outside = tmp_path / "outside"
        outside.mkdir()
        missing = check_commits(Config(root=outside), "a..b")
        assert (missing[0].message, missing[0].exit_code) == (
            "not a git repository.",
            3,
        )


class TestCheckTag:
    """Validating a tag name."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """A first release, a newer one and an existing tag at HEAD all pass."""
        config = load_config(repo.path)
        assert check_tag(config, "v1.0.0") == [
            Finding("ok", "tag", "1.0.0, first release")
        ]
        repo.tag("v1.0.0")
        repo.commit("feat: more")
        config = load_config(repo.path)
        assert check_tag(config, "v1.1.0-rc.1") == [
            Finding("ok", "tag", "1.1.0rc1, newer than v1.0.0")
        ]
        repo.tag("v1.1.0")
        assert check_tag(load_config(repo.path), "v1.1.0") == [
            Finding("ok", "tag", "1.1.0 at HEAD, newer than v1.0.0")
        ]

    @pytest.mark.sanity
    def test_template_and_changelog(self, repo: RepoBuilder) -> None:
        """A package's template is honoured and the changelog section is looked for."""
        repo.write("CHANGELOG.md", "# Changelog\n\n## [0.2.0] - 2026-01-01\n\n- x\n")
        config = load_config(repo.path)
        passed = check_tag(
            config, "core-v0.2.0", template="core-v{version}", changelog="CHANGELOG.md"
        )
        assert statuses(passed) == [("ok", "tag"), ("ok", "changelog")]
        failed = check_tag(config, "v0.3.0", changelog="CHANGELOG.md")
        assert statuses(failed) == [("ok", "tag"), ("fail", "changelog")]
        assert "gitversioned release 0.3.0 --write" in failed[1].message
        absent = check_tag(config, "v0.3.0", changelog="docs/HISTORY.md")
        assert statuses(absent) == [("ok", "tag")]

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder) -> None:
        """A wrong name, an older version or a tag elsewhere fails."""
        repo.tag("v1.0.0")
        repo.commit("feat: more")
        repo.tag("v1.1.0")
        repo.commit("fix: later")
        config = load_config(repo.path)
        for name, message in [
            ("1.2.0", "is not a release tag. Expected vX.Y.Z"),
            ("v1.0.5", "1.0.5 is not newer than v1.1.0."),
            ("v1.1.0", "v1.1.0 already exists at"),
        ]:
            findings = check_tag(config, name)
            assert statuses(findings) == [("fail", "tag")]
            assert message in findings[0].message

    @pytest.mark.regression
    def test_maintenance_branches(self, repo: RepoBuilder) -> None:
        """With maintenance branches, a backport may follow a newer major elsewhere."""
        repo.tag("v1.0.0")
        first = repo.git("rev-parse", "HEAD")
        repo.commit("feat!: next major")
        repo.tag("v2.0.0")
        repo.git("checkout", "-q", "-b", "1.x", first)
        repo.commit("fix: backport")
        strict = Config(root=repo.path)
        assert statuses(check_tag(strict, "v1.0.1")) == [("fail", "tag")]
        relaxed = Config(root=repo.path, branches=["*.x"])
        assert check_tag(relaxed, "v1.0.1") == [
            Finding("ok", "tag", "1.0.1, newer than v1.0.0")
        ]
        repo.tag("v1.0.2")
        conflict = check_tag(Config(root=repo.path, branches=["*.x"]), "v1.0.1")
        assert conflict[0].message == (
            "1.0.1 is older than v1.0.2 on the same 1.0 line."
        )


class TestCheckRepo:
    """Checking that a repository can give a trustworthy version."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """A set-up repository passes every area."""
        repo.commit(
            "chore: set up",
            {
                ".git_archival.txt": "node: $Format:%H$\n",
                ".gitattributes": ".git_archival.txt export-subst\n",
                "package.json": '{"name": "demo", "version": "0.0.0"}',
                "gitversioned.toml": 'scopes = ["cli"]\nforge = "gitea"\n',
                ".changes/a.md": "---\ntype: feat\nscope: cli\n---\nadd\n",
            },
        )
        repo.tag("v1.0.0")
        findings = check_repo(load_config(repo.path))
        assert statuses(findings) == [
            ("ok", "config"),
            ("ok", "git"),
            ("ok", "targets"),
            ("ok", "scopes"),
            ("ok", "changes"),
            ("ok", "archive file"),
            ("warn", "gitea"),
        ]
        messages = {item.area: item.message for item in findings}
        assert messages["config"] == "gitversioned.toml"
        assert messages["git"] == "full history, 1 release tag, latest v1.0.0"
        assert messages["targets"] == "package.json"
        assert messages["changes"] == "1 change file"
        assert "release --pr, Gitea releases" in messages["gitea"]

    @pytest.mark.sanity
    def test_warnings(self, repo: RepoBuilder) -> None:
        """A fresh repository warns about tags, targets and the archive file."""
        repo.git("rm", "-q", "pyproject.toml")
        repo.commit("chore: no manifest")
        findings = check_repo(load_config(repo.path))
        assert statuses(findings)[:4] == [
            ("ok", "config"),
            ("warn", "git"),
            ("warn", "targets"),
            ("warn", "archive file"),
        ]
        assert "no release tags match 'v{version}'" in findings[1].message
        assert worst_exit_code(findings) == 0

    @pytest.mark.sanity
    def test_failures(self, repo: RepoBuilder) -> None:
        """A broken target list and bad change files fail with a usage code."""
        repo.write("gitversioned.toml", '[[targets]]\npath = "VERSION"\n')
        repo.write(".changes/a.md", "---\ntype: wip\n---\nadd\n")
        findings = check_repo(load_config(repo.path))
        assert ("fail", "targets") in statuses(findings)
        assert ("fail", ".changes/a.md") in statuses(findings)
        repo.write(".changes/b.md", "nothing\n")
        findings = check_repo(load_config(repo.path))
        assert ("fail", "changes") in statuses(findings)
        assert worst_exit_code(findings) == 2

    @pytest.mark.sanity
    def test_shallow(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """A shallow clone warns with a tag in reach and fails in CI without one."""
        repo.commit("feat: second")
        clone = tmp_path / "clone"
        subprocess.run(
            ["git", "clone", "-q", "--depth", "1", repo.path.as_uri(), str(clone)],
            check=True,
        )
        finding = check_repo(load_config(clone))[1]
        assert (finding.status, finding.exit_code) == ("warn", 3)
        assert "shallow clone, no tags reachable" in finding.message
        subprocess.run(["git", "tag", "v1.0.0"], cwd=clone, check=True)
        finding = check_repo(load_config(clone))[1]
        assert finding.status == "warn"
        assert "latest reachable tag v1.0.0" in finding.message

    @pytest.mark.sanity
    def test_without_git(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Outside a repository a pin or metadata passes; nothing at all fails in CI."""
        findings = check_repo(load_config(tmp_path))
        assert statuses(findings) == [
            ("ok", "config"),
            ("warn", "git"),
            ("warn", "targets"),
        ]
        monkeypatch.setenv("CI", "1")
        failed = check_repo(load_config(tmp_path))
        assert (failed[1].status, worst_exit_code(failed)) == ("fail", 3)
        (tmp_path / "PKG-INFO").write_text("Version: 1.0.0\n", encoding="utf-8")
        assert check_repo(load_config(tmp_path))[1].status == "ok"
        assert check_repo(Config(root=tmp_path / "x", version="1.0.0"))[1].status == (
            "ok"
        )
