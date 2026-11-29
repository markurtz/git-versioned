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


"""Unit tests for the git wrapper, archive files and sdist metadata."""

from __future__ import annotations

import dataclasses
import inspect
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gitversioned import environment, git
from gitversioned.git import ArchiveInfo, Commit, Repo, read_archive, read_sdist_version
from tests.conftest import RepoBuilder


@pytest.mark.smoke
def test_archive_file() -> None:
    """The export file has the name setuptools-scm made common."""
    assert git.ARCHIVE_FILE == ".git_archival.txt"


class TestRun:
    """Running one git command."""

    @pytest.mark.smoke
    def test_invocation(self, repo: RepoBuilder) -> None:
        """Output comes back without the trailing newline."""
        assert git.run(["rev-parse", "--abbrev-ref", "HEAD"], repo.path) == "main"

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder) -> None:
        """A failing command raises when checked and gives None otherwise."""
        assert git.run(["rev-parse", "nope"], repo.path, check=False) is None
        with pytest.raises(subprocess.CalledProcessError):
            git.run(["rev-parse", "nope"], repo.path)

    @pytest.mark.sanity
    def test_missing_git(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without git, a checked call names it and an unchecked one gives None."""
        monkeypatch.setattr(environment, "run", lambda *_args, **_kwargs: None)
        assert git.run(["status"], tmp_path, check=False) is None
        with pytest.raises(FileNotFoundError, match="git"):
            git.run(["status"], tmp_path)


class TestCommit:
    """One commit."""

    @pytest.fixture(
        params=[
            {"sha": "abc", "subject": "feat: one"},
            {"sha": "def", "subject": "fix: two", "body": "BREAKING CHANGE: gone"},
        ]
    )
    def valid_instances(self, request: pytest.FixtureRequest) -> tuple[Commit, dict]:
        """Commits with and without a body."""
        return Commit(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of hash, subject and body."""
        assert [item.name for item in dataclasses.fields(Commit)] == [
            "sha",
            "subject",
            "body",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[Commit, dict]) -> None:
        """Arguments land on the fields and the body defaults to empty."""
        commit, arguments = valid_instances
        assert commit.sha == arguments["sha"]
        assert commit.subject == arguments["subject"]
        assert commit.body == arguments.get("body", "")
        with pytest.raises(dataclasses.FrozenInstanceError):
            commit.sha = "other"  # ty: ignore[invalid-assignment]

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The hash and the subject are required."""
        with pytest.raises(TypeError):
            Commit()  # ty: ignore[missing-argument]
        with pytest.raises(TypeError):
            Commit("abc")  # ty: ignore[missing-argument]


class TestArchiveInfo:
    """What an export file says."""

    @pytest.fixture(
        params=[
            {"sha": "abc", "tags": ("v1.0.0",), "distance": 0, "date": None},
            {
                "sha": None,
                "tags": (),
                "distance": 3,
                "date": datetime(2026, 11, 25, tzinfo=timezone.utc),
            },
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[ArchiveInfo, dict]:
        """A tagged export and an untagged one."""
        return ArchiveInfo(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of hash, tags, distance and date."""
        assert [item.name for item in dataclasses.fields(ArchiveInfo)] == [
            "sha",
            "tags",
            "distance",
            "date",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[ArchiveInfo, dict]) -> None:
        """Arguments land on the fields."""
        info, arguments = valid_instances
        assert dataclasses.asdict(info) == arguments

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Every field is required."""
        with pytest.raises(TypeError):
            ArchiveInfo(sha="abc")  # ty: ignore[missing-argument]


class TestRepo:
    """A repository and its cached answers."""

    @pytest.fixture(params=["root", "subfolder"])
    def valid_instances(
        self, request: pytest.FixtureRequest, repo: RepoBuilder
    ) -> tuple[Repo, RepoBuilder]:
        """The repository opened from its root and from a folder inside it."""
        start = repo.path
        if request.param == "subfolder":
            start = repo.path / "src"
            start.mkdir()
        opened = Repo.open(start)
        assert opened is not None
        return opened, repo

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A dataclass of the top folder and the shallow flag, with its methods."""
        assert [item.name for item in dataclasses.fields(Repo)] == [
            "top",
            "shallow",
            "_cache",
        ]
        expected = {
            "open": ["cwd"],
            "git": ["self", "args", "check"],
            "head": ["self"],
            "head_date": ["self"],
            "subject": ["self", "ref"],
            "branch": ["self"],
            "origin": ["self"],
            "tags_merged": ["self", "ref"],
            "all_tags": ["self"],
            "distance": ["self", "since", "ref"],
            "commits": ["self", "since", "ref", "path", "exclude"],
            "dirty_paths": ["self"],
            "show": ["self", "path", "ref"],
            "tracked_files": ["self"],
            "tracks": ["self", "folder"],
            "relative": ["self", "path"],
        }
        for name, parameters in expected.items():
            assert list(inspect.signature(getattr(Repo, name)).parameters) == parameters
        assert not hasattr(Repo, "is_shallow")

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """Opening finds the top folder from anywhere inside it."""
        opened, builder = valid_instances
        assert opened.top == builder.path.resolve()
        assert opened.shallow is False

    @pytest.mark.sanity
    def test_invalid_initialization_values(self, tmp_path: Path) -> None:
        """A folder outside any repository, or no folder at all, opens nothing."""
        assert Repo.open(tmp_path) is None
        assert Repo.open(tmp_path / "missing") is None

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The top folder is required."""
        with pytest.raises(TypeError):
            Repo()  # ty: ignore[missing-argument]

    @pytest.mark.regression
    def test_open_shallow(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """A shallow clone is recognised when it is opened."""
        repo.commit("feat: second")
        clone = tmp_path / "clone"
        subprocess.run(
            ["git", "clone", "-q", "--depth", "1", repo.path.as_uri(), str(clone)],
            check=True,
        )
        opened = Repo.open(clone)
        assert opened is not None
        assert opened.shallow is True

    @pytest.mark.sanity
    def test_git(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """Commands run from the top folder; failures follow the check flag."""
        opened, _builder = valid_instances
        assert opened.git("rev-parse", "--show-prefix") == ""
        assert opened.git("rev-parse", "nope", check=False) is None
        with pytest.raises(subprocess.CalledProcessError):
            opened.git("rev-parse", "nope")

    @pytest.mark.regression
    def test_git_drops_the_cache(self, repo: RepoBuilder) -> None:
        """Answers are read once, until a command changes the repository."""
        opened = Repo.open(repo.path)
        assert opened is not None
        first = opened.head()
        assert opened.all_tags() == []
        repo.commit("feat: behind the cache's back")
        repo.tag("v9.9.9")
        assert opened.head() == first
        assert opened.all_tags() == []
        opened.git("tag", "v1.0.0")
        assert opened.head() != first
        assert opened.all_tags() == ["v1.0.0", "v9.9.9"]

    @pytest.mark.smoke
    def test_head(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """The head is the full hash of the checked-out commit."""
        opened, builder = valid_instances
        assert opened.head() == builder.git("rev-parse", "HEAD")

    @pytest.mark.sanity
    def test_head_without_commits(self, tmp_path: Path) -> None:
        """A repository with no commit has no head, date or subject."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        opened = Repo.open(tmp_path)
        assert opened is not None
        assert opened.head() is None
        assert opened.head_date() is None
        assert opened.subject() == ""
        assert opened.commits(None) == []
        assert opened.distance(None) == 0

    @pytest.mark.sanity
    def test_head_date(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """The head date is the committer date in UTC."""
        opened, _builder = valid_instances
        assert opened.head_date() == datetime.fromtimestamp(
            1_700_086_400, tz=timezone.utc
        )

    @pytest.mark.sanity
    def test_subject(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """The subject of a commit, or nothing for a ref that does not exist."""
        opened, _builder = valid_instances
        assert opened.subject() == "chore: initial commit"
        assert opened.subject("no-such-ref") == ""

    @pytest.mark.sanity
    def test_branch(self, repo: RepoBuilder) -> None:
        """The branch name, or None on a detached head."""
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.branch() == "main"
        opened.git("checkout", "-q", "--detach")
        assert opened.branch() is None

    @pytest.mark.sanity
    def test_origin(self, repo: RepoBuilder) -> None:
        """The address of the origin remote, or None without one."""
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.origin() is None
        repo.git("remote", "add", "origin", "https://example.com/acme/demo.git")
        fresh = Repo.open(repo.path)
        assert fresh is not None
        assert fresh.origin() == "https://example.com/acme/demo.git"

    @pytest.mark.sanity
    def test_tags_merged(self, repo: RepoBuilder) -> None:
        """Reachable tags map to commits, with annotated tags peeled."""
        first = repo.git("rev-parse", "HEAD")
        repo.tag("v1.0.0")
        second = repo.commit("feat: more")
        repo.tag("v1.1.0", annotated=True)
        repo.git("checkout", "-q", "-b", "side", first)
        repo.commit("feat: elsewhere")
        repo.tag("v2.0.0")
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.tags_merged("main") == {"v1.0.0": first, "v1.1.0": second}
        assert set(opened.tags_merged()) == {"v1.0.0", "v2.0.0"}

    @pytest.mark.sanity
    def test_all_tags(self, repo: RepoBuilder) -> None:
        """Every tag is listed, reachable or not."""
        repo.tag("v1.0.0")
        repo.tag("core-v0.1.0")
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.all_tags() == ["core-v0.1.0", "v1.0.0"]

    @pytest.mark.sanity
    def test_distance(self, repo: RepoBuilder) -> None:
        """Commits are counted from a starting point or from the beginning."""
        repo.tag("v1.0.0")
        repo.commit("feat: one")
        repo.commit("feat: two")
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.distance("v1.0.0") == 2
        assert opened.distance(None) == 3
        assert opened.distance("no-such-tag") == 0

    @pytest.mark.sanity
    def test_commits(self, repo: RepoBuilder) -> None:
        """Commits come newest first and can be limited to or kept out of a folder."""
        repo.tag("v1.0.0")
        repo.commit("feat: core change\n\nBREAKING CHANGE: gone", {"core/a.txt": "1\n"})
        repo.commit("fix: root change", {"b.txt": "1\n"})
        opened = Repo.open(repo.path)
        assert opened is not None
        found = opened.commits("v1.0.0")
        assert [item.subject for item in found] == [
            "fix: root change",
            "feat: core change",
        ]
        assert found[1].body == "BREAKING CHANGE: gone"
        assert len(opened.commits(None)) == 3
        core = repo.path / "core"
        assert [item.subject for item in opened.commits("v1.0.0", path=core)] == [
            "feat: core change"
        ]
        assert [item.subject for item in opened.commits("v1.0.0", exclude=[core])] == [
            "fix: root change"
        ]

    @pytest.mark.sanity
    def test_dirty_paths(self, repo: RepoBuilder) -> None:
        """Changed and renamed tracked files count; untracked files do not."""
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.dirty_paths() == []
        repo.write("untracked.txt", "new\n")
        assert opened.dirty_paths() == []
        repo.write("README.md", "# changed\n")
        assert opened.dirty_paths() == ["README.md"]
        repo.git("mv", "pyproject.toml", "moved.toml")
        assert sorted(opened.dirty_paths()) == ["README.md", "moved.toml"]

    @pytest.mark.sanity
    def test_show(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """A file is read as committed, whatever the working tree holds."""
        opened, builder = valid_instances
        builder.write("README.md", "# edited\n")
        assert opened.show("README.md") == "# demo"
        assert opened.show("missing.txt") is None

    @pytest.mark.sanity
    def test_tracked_files(self, repo: RepoBuilder) -> None:
        """Tracked and new files are listed; ignored files are not."""
        repo.write(".gitignore", "build/\n")
        repo.write("build/out.txt", "x\n")
        repo.write("new.txt", "x\n")
        opened = Repo.open(repo.path)
        assert opened is not None
        assert sorted(opened.tracked_files()) == [
            ".gitignore",
            "README.md",
            "new.txt",
            "pyproject.toml",
        ]

    @pytest.mark.sanity
    def test_tracks(self, repo: RepoBuilder) -> None:
        """A folder is tracked once git holds a file in it."""
        repo.write("scratch/note.txt", "x\n")
        repo.commit("docs: add", {"docs/index.md": "# docs\n"})
        repo.git("rm", "-q", "--cached", "scratch/note.txt")
        opened = Repo.open(repo.path)
        assert opened is not None
        assert opened.tracks(repo.path) is True
        assert opened.tracks(repo.path / "docs") is True
        assert opened.tracks(repo.path / "scratch") is False

    @pytest.mark.sanity
    def test_relative(self, valid_instances: tuple[Repo, RepoBuilder]) -> None:
        """Paths are given from the top folder with forward slashes."""
        opened, builder = valid_instances
        assert opened.relative(builder.path / "src" / "pkg" / "mod.py") == (
            "src/pkg/mod.py"
        )
        assert opened.relative(builder.path) == "."

    @pytest.mark.sanity
    def test_relative_invalid(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """A path outside the repository cannot be expressed."""
        opened = Repo.open(repo.path)
        assert opened is not None
        with pytest.raises(ValueError, match="is not in the subpath"):
            opened.relative(tmp_path / "elsewhere")


class TestReadArchive:
    """Reading a git archive export file."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (
                (
                    "node: abc123\nnode-date: 2026-11-25T10:00:00+02:00\n"
                    "describe-name: v1.2.0-3-gabc123\nref-names: HEAD -> main\n"
                ),
                ArchiveInfo(
                    "abc123",
                    ("v1.2.0",),
                    3,
                    datetime(2026, 11, 25, 8, tzinfo=timezone.utc),
                ),
            ),
            (
                (
                    "node: abc123\ndescribe-name: v1.2.0-3-gabc123\n"
                    "ref-names: HEAD -> main, tag: v1.3.0, tag: latest\n"
                ),
                ArchiveInfo("abc123", ("v1.3.0", "latest", "v1.2.0"), 0, None),
            ),
            (
                "commit_sha: def456\ncommit_date: not a date\nref_names: tag: v2.0.0\n",
                ArchiveInfo("def456", ("v2.0.0",), 0, None),
            ),
            (
                "node: abc123\ndescribe-name: v1.2.0\n",
                ArchiveInfo("abc123", ("v1.2.0",), 0, None),
            ),
        ],
        ids=["scm-layout", "exact-tag-wins", "own-layout", "describe-is-a-tag"],
    )
    def test_invocation(self, tmp_path: Path, text: str, expected: ArchiveInfo) -> None:
        """Both layouts are read, and an exact tag resets the distance."""
        (tmp_path / git.ARCHIVE_FILE).write_text(text, encoding="utf-8")
        assert read_archive(tmp_path) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "text",
        [
            None,
            "",
            "node: $Format:%H$\nnode-date: $Format:%cI$\n",
            "describe-name: %(describe)\n",
            "node-date: 2026-11-25T10:00:00+00:00\n",
            "no separator here\n",
        ],
        ids=["absent", "empty", "unexpanded", "percent", "no-commit", "garbage"],
    )
    def test_invalid(self, tmp_path: Path, text: str | None) -> None:
        """A missing, unexpanded or useless file gives nothing."""
        if text is not None:
            (tmp_path / git.ARCHIVE_FILE).write_text(text, encoding="utf-8")
        assert read_archive(tmp_path) is None


class TestReadSdistVersion:
    """Reading PKG-INFO of an unpacked source distribution."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Metadata-Version: 2.4\nName: demo\nVersion: 1.2.3\n\nBody\n", "1.2.3"),
            ("Version:   0.4.0rc1  \n", "0.4.0rc1"),
        ],
    )
    def test_invocation(self, tmp_path: Path, text: str, expected: str) -> None:
        """The Version header is returned trimmed."""
        (tmp_path / "PKG-INFO").write_text(text, encoding="utf-8")
        assert read_sdist_version(tmp_path) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "text",
        [None, "", "Name: demo\n\nVersion: 9.9.9\n", "Version:\n"],
        ids=["absent", "empty", "after-headers", "blank-value"],
    )
    def test_invalid(self, tmp_path: Path, text: str | None) -> None:
        """No file, no header, or a header after the blank line gives nothing."""
        if text is not None:
            (tmp_path / "PKG-INFO").write_text(text, encoding="utf-8")
        assert read_sdist_version(tmp_path) is None
