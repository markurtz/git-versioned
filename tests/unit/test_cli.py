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


"""Unit tests for the command line: five commands and their shared options."""

from __future__ import annotations

import inspect
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.main import get_command
from typer.testing import CliRunner

import gitversioned
from gitversioned import cli
from tests import fake_gh
from tests.conftest import RepoBuilder

SHARED = ["--root", "--package", "--json", "--verbose", "--quiet"]
OPTIONS = {
    "version": [
        "--next",
        "--bump",
        "--pre",
        "--type",
        "--standard",
        "--write",
        "--dry-run",
        "--explain",
        *SHARED,
    ],
    "check": ["--commits", "--tag", "--file", "--warn", *SHARED],
    "release": [
        "--bump",
        "--pre",
        "--post",
        "--write",
        "--pr",
        "--tag",
        "--publish",
        "--dry-run",
        *SHARED,
    ],
    "new": ["--type", "--scope", "--breaking", "--bump", "--commit", *SHARED],
    "init": ["--root", "--json", "--verbose", "--quiet"],
}


@pytest.fixture
def project(repo: RepoBuilder, monkeypatch: pytest.MonkeyPatch) -> RepoBuilder:
    """A Python project at v1.0.0 with a feature and a fix since, on a fixed day."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1795000000")
    repo.commit(
        "chore: manifest", {"package.json": '{"name": "demo", "version": "1.0.0"}'}
    )
    repo.tag("v1.0.0")
    repo.commit("feat(cli): add explain", {"a.txt": "1\n"})
    repo.commit("fix: handle tabs", {"b.txt": "1\n"})
    return repo


class TestCLIEntrypoint:
    """The gitversioned command and its five subcommands."""

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """Five commands, each with its documented options and the shared ones."""
        assert isinstance(cli.app, typer.Typer)
        group = get_command(cli.app)
        commands = group.commands  # ty: ignore[missing-attribute]
        assert list(commands) == ["version", "check", "release", "new", "init"]
        for name, expected in OPTIONS.items():
            found = [
                option
                for parameter in commands[name].params
                for option in parameter.opts
                if option.startswith("--")
            ]
            assert found == expected
            assert commands[name].help
        functions = {
            "version": cli.version_command,
            "check": cli.check_command,
            "release": cli.release_command,
            "new": cli.new_command,
            "init": cli.init_command,
        }
        for name, function in functions.items():
            parameters = inspect.signature(function).parameters
            assert len(parameters) == len(commands[name].params)
            assert function.__doc__
        assert list(inspect.signature(cli.main).parameters) == []

    @pytest.mark.smoke
    def test_main(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The entry point prints the tool's own version and its help."""
        monkeypatch.setattr(sys, "argv", ["gitversioned", "--version"])
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == 0
        assert capsys.readouterr().out == f"gitversioned v{gitversioned.__version__}\n"
        result = CliRunner().invoke(cli.app, ["--help"])
        assert result.exit_code == 0
        for name in OPTIONS:
            assert name in result.stdout

    @pytest.mark.smoke
    def test_version_command(self, project: RepoBuilder) -> None:
        """The version prints alone, in either standard, or as JSON with details."""
        sha = project.git("rev-parse", "HEAD")[:7]
        assert project.run("version").out == f"1.0.1.dev20231118+{sha}\n"
        assert project.run("version", "--standard", "semver").first == (
            f"1.0.1-dev.20231118+{sha}"
        )
        assert project.run("version", "--next").first == "1.1.0"
        assert project.run("version", "--next", "--pre", "rc").first == "1.1.0rc1"
        assert project.run("version", "--next", "--bump", "major").first == "2.0.0"
        assert project.run("version", "--type", "nightly").first == "1.1.0.dev20231118"
        assert project.run("version", "3.0.0rc1").first == "3.0.0rc1"
        data = project.run("version", "--json").json
        assert (data["version"], data["type"], data["next"]) == (
            f"1.0.1.dev20231118+{sha}",
            "dev",
            "1.1.0",
        )
        assert project.run("version", "--next", "--json").json["next"] == "1.1.0"

    @pytest.mark.sanity
    def test_version_command_default_standard(self, repo: RepoBuilder) -> None:
        """A project without Python packaging prints SemVer by default."""
        repo.tag("v1.0.0-rc.1")
        assert repo.run("version").first == "1.0.0rc1"
        repo.git("rm", "-q", "pyproject.toml")
        repo.commit("chore: drop python")
        repo.tag("v1.0.0-rc.2")
        assert repo.run("version").first == "1.0.0-rc.2"
        repo.write("setup.cfg", "[metadata]\nname = demo\n")
        repo.commit("chore: add setup.cfg", {"setup.cfg": "[metadata]\nname = demo\n"})
        repo.tag("v1.0.0-rc.3")
        assert repo.run("version").first == "1.0.0rc3"
        assert repo.run("version", "--json").json["next"] == "1.0.0"
        repo.tag("v1.0.0")
        assert repo.run("version", "--json").json["next"] is None

    @pytest.mark.sanity
    def test_version_command_write(self, project: RepoBuilder) -> None:
        """Writing stamps the targets; a dry run shows the diff and changes nothing."""
        dry = project.run("version", "2.0.0", "--write", "--dry-run")
        assert '+{"name": "demo", "version": "2.0.0"}' in dry.out
        assert '"version": "1.0.0"' in project.read("package.json")
        done = project.run("version", "2.0.0", "--write")
        assert done.out.splitlines() == ["2.0.0", "  package.json  2.0.0"]
        assert '"version": "2.0.0"' in project.read("package.json")
        again = project.run("version", "2.0.0", "--write")
        assert again.out.splitlines()[1] == "  package.json  2.0.0 (unchanged)"
        written = project.run("version", "2.0.0", "--write", "--json").json
        assert written["written"] == [
            {"path": "package.json", "old": "2.0.0", "new": "2.0.0", "changed": False}
        ]
        project.git("rm", "-q", "-f", "package.json", "pyproject.toml")
        empty = project.run("version", "2.0.0", "--write")
        assert "no targets found" in empty.err

    @pytest.mark.sanity
    def test_version_command_explain(self, project: RepoBuilder) -> None:
        """The explanation names the base, the reasons and dirty files."""
        for index in range(7):
            project.write(f"tracked-{index}.txt", "x\n")
        project.git("add", "-A")
        lines = project.run("version", "--explain").out.splitlines()
        assert lines[1] == "type      dev"
        assert lines[2].startswith("current   1.0.0  (tag v1.0.0, ")
        assert lines[2].endswith("2 commits since)")
        assert (
            lines[3] == "why       minor, the highest level of 2 commits since v1.0.0"
        )
        assert lines[4:6] == [
            "  patch   fix: handle tabs",
            "  minor   feat(cli): add explain",
        ]
        assert lines[6].endswith("and 2 more")
        assert lines[7] == "note      base 1.0.0 from tag v1.0.0"
        upcoming = project.run("version", "--next", "--explain").out.splitlines()
        assert upcoming[0] == "next      1.1.0"
        pinned = project.run("version", "5.0.0", "--explain").out.splitlines()
        assert pinned[2] == "current   none (version given by the pin)"

    @pytest.mark.sanity
    def test_version_command_explain_without_tags(self, repo: RepoBuilder) -> None:
        """Without a tag the explanation names the fallback and the reasons."""
        repo.commit("chore: tidy")
        lines = repo.run("version", "--explain").out.splitlines()
        assert lines[2] == "current   none (fallback; fallback 0.1.0)"
        assert lines[3] == "why       no release: none of 2 commits needs one"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            (["--bump", "huge"], "--bump must be one of: major, minor, patch."),
            (["--pre", "gamma"], "--pre must be one of: rc, beta, alpha."),
            (["--type", "final"], "--type must be one of"),
            (["--standard", "calver"], "--standard must be one of: pep440, semver."),
            (["not-a-version"], "not a version"),
            (["--package", "nope"], "unknown package 'nope'"),
        ],
    )
    def test_version_command_invalid(
        self, project: RepoBuilder, arguments: list[str], message: str
    ) -> None:
        """A bad option value is a usage error with exit code 2, also as JSON."""
        result = project.run("version", *arguments)
        assert result.code == 2
        assert result.err.startswith("fail  ")
        assert message in result.err
        failed = project.run("version", *arguments, "--json").json
        assert (failed["ok"], failed["exit_code"]) == (False, 2)
        assert message in failed["error"]

    @pytest.mark.smoke
    def test_check_command(self, project: RepoBuilder) -> None:
        """Setup, a title, a commit range, a tag and a message file are checked."""
        setup = project.run("check")
        assert setup.code == 0
        assert "ok    config" in setup.out
        assert project.run("check", "feat(cli): add a flag").code == 0
        assert project.run("check", "--commits", "v1.0.0..HEAD").code == 0
        assert project.run("check", "--tag", "v1.1.0").code == 0
        message = project.write("MSG", "# a comment\n\nfix: from a file\n\nbody\n")
        assert project.run("check", "--file", str(message)).code == 0
        report = project.run("check", "feat: fine", "--json").json
        assert report["ok"] is True
        assert report["findings"][0]["status"] == "ok"
        assert project.run("check", "feat: fine").out == "ok\n"

    @pytest.mark.sanity
    def test_check_command_invalid(self, project: RepoBuilder) -> None:
        """A failed check exits 1, a warning-only run exits 0, misuse exits 2."""
        failed = project.run("check", "Add a thing")
        assert failed.code == 1
        assert "is not a Conventional Commit title" in failed.out + failed.err
        assert project.run("check", "Add a thing", "--warn").code == 0
        assert project.run("check", "Add a thing", "--json").json["ok"] is False
        assert project.run("check", "--tag", "v0.5.0").code == 1
        both = project.run("check", "feat: a", "--tag", "v1.1.0")
        assert (both.code, "give one of TITLE" in both.err) == (2, True)
        missing = project.run("check", "--file", str(project.path / "missing"))
        assert (missing.code, "cannot read" in missing.err) == (2, True)
        assert project.run("check", "--commits", "nope..HEAD").code == 2

    @pytest.mark.smoke
    def test_release_command(self, project: RepoBuilder) -> None:
        """The plan prints without changing anything; --write applies it."""
        plan = project.run("release")
        assert plan.code == 0
        assert (
            plan.out.splitlines()[0]
            == "release   1.1.0  (minor, from commits, from 1.0.0)"
        )
        assert "## [1.1.0] - 2026-11-18" in plan.out
        assert project.git("status", "--porcelain") == ""
        data = project.run("release", "--bump", "major", "--pre", "beta", "--json").json
        assert (data["version"], data["tag"]) == ("2.0.0b1", "v2.0.0-beta.1")
        assert project.run("release", "--post", "--json").json["version"] == (
            "1.0.0.post1"
        )
        written = project.run("release", "--write")
        assert written.code == 0
        assert "## [1.1.0] - 2026-11-18" in project.read("CHANGELOG.md")
        assert '"version": "1.1.0"' in project.read("package.json")

    @pytest.mark.sanity
    def test_release_command_ship(
        self, project: RepoBuilder, remote: Path, github_cli: Path
    ) -> None:
        """--pr opens the pull request and --tag tags the merged release commit."""
        opened = project.run("release", "--pr", "--json").json
        assert (opened["stage"], opened["tag"], opened["branch"]) == (
            "pr",
            "v1.1.0",
            "release/next",
        )
        assert opened["pr"] == {
            "number": 57,
            "url": "https://github.com/acme/acme/pull/57",
            "opened": True,
        }
        updated = project.run("release", "--pr")
        assert "updated" in updated.out
        project.git("merge", "-q", "--ff-only", "release/next")
        tagged = project.run("release", "--tag", "--json").json
        assert (
            tagged["stage"],
            tagged["tag"],
            tagged["pushed"],
            tagged["release"],
        ) == (
            "tag",
            "v1.1.0",
            True,
            None,
        )
        assert project.git("tag", "--points-at", "HEAD") == "v1.1.0"
        assert fake_gh.read_state(github_cli)["pulls"]["57"]["title"] == (
            "release: v1.1.0"
        )

    @pytest.mark.sanity
    def test_release_command_publish(
        self, project: RepoBuilder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--publish runs the registry tools for the tag at HEAD."""
        folder = tmp_path / "tools"
        folder.mkdir()
        tool = folder / "npm"
        tool.write_text(f"#!{sys.executable}\n", encoding="utf-8")
        tool.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        project.commit("chore: npm only", {"gitversioned.toml": 'publish = ["npm"]\n'})
        project.tag("v1.1.0")
        done = project.run("release", "--publish", "--dry-run")
        assert done.out.splitlines() == [
            "publish   npm publish --dry-run",
            "Dry run: nothing was uploaded.",
        ]
        data = project.run("release", "--publish", "--json").json
        assert data == {
            "stage": "publish",
            "tag": "v1.1.0",
            "published": {"commands": ["npm publish"], "dry_run": False},
            "release": None,
        }

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "code", "message"),
        [
            (["--write", "--pr"], 2, "give one of --write, --pr or --tag"),
            (["--publish", "--write"], 2, "give one of --write, --pr or --tag"),
            (["--dry-run"], 2, "--dry-run goes with --publish."),
            (["--post", "--bump", "minor"], 2, "--post takes no VERSION"),
            (["--tag", "--pre", "rc"], 2, "--tag takes a VERSION"),
            (["--bump", "huge"], 2, "--bump must be one of"),
            (["0.5.0"], 1, "is not newer than"),
            (["--tag"], 1, "nothing to tag"),
            (["--publish"], 1, "HEAD has no release tag"),
        ],
    )
    def test_release_command_invalid(
        self, project: RepoBuilder, arguments: list[str], code: int, message: str
    ) -> None:
        """Options that do not go together are misuse; a refused release exits 1."""
        result = project.run("release", *arguments)
        assert result.code == code
        assert message in result.err

    @pytest.mark.regression
    def test_release_command_git_failure(self, project: RepoBuilder) -> None:
        """A failing git command is reported in one line with exit code 3."""
        fake = project.path.parent / "nowhere.git"
        project.git("remote", "add", "origin", str(fake))
        project.write("CHANGELOG.md", "# Changelog\n\n## [1.1.0] - 2026-11-18\n\n- x\n")
        project.commit("release: v1.1.0")
        result = project.run("release", "--tag")
        assert result.code == 3
        assert result.err.startswith("fail  ")
        assert "git push -q failed:" in result.err

    @pytest.mark.smoke
    def test_new_command(self, project: RepoBuilder) -> None:
        """A change file is written from the options, or a commit is made."""
        wrote = project.run(
            "new", "Add a flag", "--type", "feat", "--scope", "cli", "--breaking"
        )
        assert wrote.out == (
            "wrote     .changes/20261118-add-a-flag.md  feat(cli)!: Add a flag\n"
        )
        assert project.read(".changes/20261118-add-a-flag.md") == (
            "---\ntype: feat\nscope: cli\nbreaking: true\n---\nAdd a flag\n"
        )
        data = project.run("new", "Mend", "-t", "fix", "--bump", "none", "--json").json
        assert data == {"change": ".changes/20261118-mend.md", "title": "fix: Mend"}
        assert project.run("new", "Quiet", "-t", "fix", "--quiet").out == ""
        project.git("add", "-A")
        committed = project.run("new", "add change files", "-t", "docs", "--commit")
        sha = project.git("rev-parse", "HEAD")
        assert committed.out == f"commit    {sha[:7]}  docs: add change files\n"
        project.write("more.txt", "x\n")
        project.git("add", "-A")
        again = project.run("new", "more", "-t", "docs", "--commit", "--json").json
        assert again == {
            "commit": project.git("rev-parse", "HEAD"),
            "title": "docs: more",
        }

    @pytest.mark.sanity
    def test_new_command_prompts(
        self, project: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """In a terminal the missing parts are asked for."""
        terminal = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr(cli, "sys", terminal)
        project.write("gitversioned.toml", 'scopes = ["cli", "core"]\n')
        result = CliRunner().invoke(
            cli.app,
            ["new", "--root", str(project.path)],
            input="fix\ncore\nMend the parser\ny\n",
        )
        assert result.exit_code == 0
        assert "scope (cli, core)" in result.stdout
        assert project.read(".changes/20261118-mend-the-parser.md") == (
            "---\ntype: fix\nscope: core\nbreaking: true\n---\nMend the parser\n"
        )

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("arguments", "message"),
        [
            ([], "give --type and a MESSAGE"),
            (["Add", "-t", "wip"], "unknown type 'wip'"),
            (["Add", "-t", "feat", "--bump", "huge"], "--bump must be one of"),
            (["Add", "-t", "feat", "-p", "nope"], "unknown package 'nope'"),
            (
                ["Add", "-t", "feat", "--commit", "--bump", "none"],
                "--commit takes no --bump or --package.",
            ),
        ],
    )
    def test_new_command_invalid(
        self, project: RepoBuilder, arguments: list[str], message: str
    ) -> None:
        """Missing parts outside a terminal and bad values are usage errors."""
        result = project.run("new", *arguments)
        assert result.code == 2
        assert message in result.err
        assert not (project.path / ".changes").exists()

    @pytest.mark.sanity
    def test_new_command_commit_outside_git(self, tmp_path: Path) -> None:
        """Committing needs a repository."""
        result = CliRunner().invoke(
            cli.app, ["new", "Add", "-t", "feat", "--commit", "--root", str(tmp_path)]
        )
        assert result.exit_code == 3
        assert "--commit needs a git repository." in result.stderr

    @pytest.mark.smoke
    def test_init_command(self, repo: RepoBuilder) -> None:
        """The setup steps are listed, as text or JSON, and run once."""
        first = repo.run("init")
        assert first.code == 0
        assert first.out.splitlines()[:2] == [
            "wrote  .git_archival.txt",
            "edit   .gitattributes          + .git_archival.txt  export-subst",
        ]
        actions = repo.run("init", "--json").json["actions"]
        assert actions[0] == {
            "action": "ok",
            "path": ".git_archival.txt",
            "detail": "already present",
        }

    @pytest.mark.sanity
    def test_init_command_invalid(self, repo: RepoBuilder) -> None:
        """A broken configuration stops init with a usage error."""
        repo.write("gitversioned.toml", 'colour = "blue"\n')
        result = repo.run("init")
        assert result.code == 2
        assert "unknown key `colour`" in result.err

    @pytest.mark.sanity
    def test_verbosity(self, project: RepoBuilder) -> None:
        """-v adds information on stderr and -q leaves errors only."""
        assert project.run("version").err == ""
        verbose = project.run("version", "-v").err
        assert "INFO    settings from defaults" in verbose
        assert "DEBUG" not in verbose
        assert "DEBUG   run git" in project.run("version", "-vv").err
        project.write("gitversioned.toml", "")
        quiet = project.run("version", "-q", env={"GITVERSIONED__BRNCH": "x"})
        assert quiet.err == ""
        loud = project.run("version", env={"GITVERSIONED__BRNCH": "x"})
        assert "WARNING ignoring unknown environment override" in loud.err
