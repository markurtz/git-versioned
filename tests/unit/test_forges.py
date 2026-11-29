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


"""Unit tests for the GitHub, GitLab and Gitea forges."""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from gitversioned import forges
from gitversioned.config import Config
from gitversioned.errors import EnvironmentProblemError
from gitversioned.forges import Forge, Gitea, GitHub, GitLab, PullRequest
from gitversioned.git import Repo
from tests import fake_gh
from tests.conftest import RepoBuilder
from tests.fake_forge import TOKEN, FakeForge

FORGE_VARIABLES = (
    "GITLAB_CI",
    "GITLAB_TOKEN",
    "GITLAB_API_URL",
    "CI_API_V4_URL",
    "CI_PROJECT_PATH",
    "GITEA_ACTIONS",
    "FORGEJO_ACTIONS",
    "GITEA_TOKEN",
    "GITEA_API_URL",
    "GITHUB_SERVER_URL",
    "GITHUB_REPOSITORY",
)


@pytest.fixture(autouse=True)
def no_forge_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the variables a CI system sets to name its forge."""
    for name in FORGE_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def gitlab_server() -> Iterator[FakeForge]:
    """A stand-in GitLab API on localhost."""
    server = FakeForge("gitlab").start()
    yield server
    server.stop()


@pytest.fixture
def gitea_server() -> Iterator[FakeForge]:
    """A stand-in Gitea API on localhost."""
    server = FakeForge("gitea").start()
    yield server
    server.stop()


def exercise(forge: Forge) -> PullRequest:
    """Open, find, read and update a release pull request on any forge."""
    assert forge.available()
    forge.require("release --pr")
    assert forge.find_open("release/next") is None
    opened = forge.create(
        head="release/next",
        base="main",
        title="release: v1.0.0",
        body="notes",
        label="release",
    )
    assert (opened.title, opened.body, opened.labels) == (
        "release: v1.0.0",
        "notes",
        ("release",),
    )
    assert forge.find_open("release/next") == opened
    assert forge.find_open("other") is None
    assert forge.update(opened.number, title="release: v1.0.1", body="more") is None
    read = forge.pull_request(opened.number)
    assert read is not None
    assert (read.number, read.title, read.body) == (
        opened.number,
        "release: v1.0.1",
        "more",
    )
    assert forge.pull_request(9999) is None
    return opened


class TestPullRequest:
    """A pull or merge request."""

    @pytest.fixture(
        params=[
            {"number": 1, "title": "feat: add", "body": "", "labels": ()},
            {
                "number": 2,
                "title": "release: v1.0.0",
                "body": "notes",
                "labels": ("release", "release:rc"),
                "url": "https://example.com/pull/2",
            },
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[PullRequest, dict[str, Any]]:
        """A plain pull request and a labelled one with an address."""
        return PullRequest(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of number, title, body, labels and address."""
        assert [item.name for item in dataclasses.fields(PullRequest)] == [
            "number",
            "title",
            "body",
            "labels",
            "url",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[PullRequest, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; the address defaults to empty."""
        request, arguments = valid_instances
        assert dataclasses.asdict(request) == {"url": "", **arguments}

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Number, title, body and labels are required."""
        with pytest.raises(TypeError):
            PullRequest(1, "feat: add")  # ty: ignore[missing-argument]


class TestForge:
    """The contract every forge fulfils."""

    @pytest.fixture(params=[GitHub, GitLab, Gitea], ids=lambda item: item.__name__)
    def valid_instances(
        self, request: pytest.FixtureRequest, tmp_path: Path
    ) -> tuple[Forge, type[Forge]]:
        """Each forge built for a folder, with nothing set up."""
        return request.param(tmp_path), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """An abstract dataclass whose subclasses share one set of methods."""
        assert inspect.isabstract(Forge)
        expected = {
            "available": ["self"],
            "pull_request": ["self", "number"],
            "find_open": ["self", "head"],
            "create": ["self", "head", "base", "title", "body", "label"],
            "update": ["self", "number", "title", "body"],
            "create_release": ["self", "tag", "notes", "prerelease", "files"],
            "require": ["self", "what"],
        }
        for forge_type in (Forge, GitHub, GitLab, Gitea):
            assert issubclass(forge_type, Forge)
            for name, parameters in expected.items():
                method = getattr(forge_type, name)
                assert list(inspect.signature(method).parameters) == parameters
        assert Forge.__abstractmethods__ == frozenset(expected) - {"require"}
        described = {
            GitHub: ("github", "GitHub", "pull", "#", "compare"),
            GitLab: ("gitlab", "GitLab", "-/merge_requests", "!", "-/compare"),
            Gitea: ("gitea", "Gitea", "pulls", "#", "compare"),
        }
        for forge_type, values in described.items():
            assert (
                forge_type.name,
                forge_type.title,
                forge_type.pr_path,
                forge_type.pr_sign,
                forge_type.compare_path,
            ) == values
            assert forge_type.needs
            assert forge_type.ready
            assert forge_type.missing

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Forge, type[Forge]], tmp_path: Path
    ) -> None:
        """A forge keeps its folder; a REST forge starts without address or token."""
        forge, forge_type = valid_instances
        assert isinstance(forge, forge_type)
        assert (forge.root, forge.web) == (tmp_path, None)
        if not isinstance(forge, GitHub):
            assert (forge.api, forge.project, forge.token) == ("", "", "")  # ty: ignore[unresolved-attribute]

    @pytest.mark.sanity
    def test_invalid_initialization_values(self, tmp_path: Path) -> None:
        """The base class cannot be used as a forge by mistake."""
        with pytest.raises(TypeError, match="abstract"):
            cast("type[GitLab]", Forge)(tmp_path)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The folder is required."""
        for forge_type in (GitHub, GitLab, Gitea):
            with pytest.raises(TypeError):
                forge_type()  # ty: ignore[missing-argument]

    @pytest.mark.sanity
    def test_require(
        self,
        valid_instances: tuple[Forge, type[Forge]],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """A forge that is not set up says what the step needs."""
        forge, forge_type = valid_instances
        monkeypatch.setenv("PATH", str(tmp_path))
        assert forge.available() is False
        with pytest.raises(EnvironmentProblemError) as raised:
            forge.require("release --pr")
        assert str(raised.value) == f"release --pr needs {forge_type.needs}."


class TestGitHub:
    """GitHub through the gh command line tool."""

    @pytest.mark.smoke
    def test_pull_requests(self, tmp_path: Path, github_cli: Path) -> None:
        """A pull request is opened with its label, found, read and updated."""
        opened = exercise(GitHub(tmp_path))
        assert opened.url == "https://github.com/acme/acme/pull/57"
        calls = [call[:2] for call in fake_gh.read_state(github_cli)["calls"]]
        assert ["label", "create"] in calls
        assert ["pr", "edit"] in calls

    @pytest.mark.sanity
    def test_available(
        self, tmp_path: Path, github_cli: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """gh must be installed and signed in."""
        forge = GitHub(tmp_path)
        assert forge.available() is True
        monkeypatch.setenv("FAKE_GH_SIGNED_OUT", "1")
        assert forge.available() is False

    @pytest.mark.sanity
    @pytest.mark.parametrize("prerelease", [False, True])
    def test_create_release(
        self, tmp_path: Path, github_cli: Path, prerelease: bool
    ) -> None:
        """A release is drafted, given its files, then published."""
        wheel = tmp_path / "demo-1.0.0-py3-none-any.whl"
        wheel.write_text("", encoding="utf-8")
        url = GitHub(tmp_path).create_release(
            tag="v1.0.0", notes="notes", prerelease=prerelease, files=[wheel]
        )
        assert url == "https://github.com/acme/acme/releases/tag/v1.0.0"
        assert fake_gh.read_state(github_cli)["releases"]["v1.0.0"] == {
            "tag": "v1.0.0",
            "notes": "notes",
            "draft": False,
            "prerelease": prerelease,
            "assets": [wheel.name],
        }

    @pytest.mark.sanity
    def test_invalid(
        self, tmp_path: Path, github_cli: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failing gh names the command; a missing gh says how to get it."""
        forge = GitHub(tmp_path)
        with pytest.raises(EnvironmentProblemError, match="gh pr edit failed"):
            forge.update(404, title="x", body="y")
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        assert forge.pull_request(1) is None
        with pytest.raises(EnvironmentProblemError, match="`gh` is not installed"):
            forge.find_open("release/next")


class TestGitLab:
    """GitLab through its REST API."""

    @pytest.fixture
    def forge(self, tmp_path: Path, gitlab_server: FakeForge) -> GitLab:
        """A GitLab forge that talks to the stand-in server."""
        return GitLab(
            tmp_path,
            web="https://gitlab.example/acme/demo",
            api=gitlab_server.url,
            project="acme/demo",
            token=TOKEN,
        )

    @pytest.mark.smoke
    def test_pull_requests(self, forge: GitLab, gitlab_server: FakeForge) -> None:
        """A merge request is opened with its label, found, read and updated."""
        opened = exercise(forge)
        assert opened.url == "https://gitlab.example/acme/demo/-/merge_requests/57"
        assert gitlab_server.pulls[57]["target_branch"] == "main"
        assert "POST /api/v4/projects/acme/demo/merge_requests" in gitlab_server.calls

    @pytest.mark.sanity
    def test_available(self, tmp_path: Path) -> None:
        """Address, project and token are all needed."""
        assert GitLab(tmp_path, api="https://x/api/v4", project="a/b").available() is (
            False
        )
        assert GitLab(
            tmp_path, api="https://x/api/v4", project="a/b", token="t"
        ).available()

    @pytest.mark.sanity
    def test_create_release(self, forge: GitLab, gitlab_server: FakeForge) -> None:
        """A release is created for the tag; files are left to GitHub."""
        url = forge.create_release(
            tag="v1.0.0", notes="notes", prerelease=True, files=[Path("a.whl")]
        )
        assert url == "https://gitlab.example/acme/demo/-/releases/v1.0.0"
        assert gitlab_server.releases["v1.0.0"] == {
            "tag_name": "v1.0.0",
            "name": "v1.0.0",
            "description": "notes",
        }

    @pytest.mark.sanity
    def test_call(self, forge: GitLab) -> None:
        """A call returns the decoded answer."""
        assert (
            forge.call("GET", "/projects/acme%2Fdemo/merge_requests?state=opened") == []
        )

    @pytest.mark.sanity
    @pytest.mark.parametrize("api", ["file:///etc", "ftp://host/api", "host/api"])
    def test_call_rejects_other_schemes(self, tmp_path: Path, api: str) -> None:
        """An API address that is not http or https never reaches the network."""
        forge = GitLab(tmp_path, api=api, project="a/b", token="t")
        with pytest.raises(EnvironmentProblemError, match="http or https"):
            forge.call("GET", "/projects")

    @pytest.mark.sanity
    def test_invalid(self, forge: GitLab, gitlab_server: FakeForge) -> None:
        """A refused call names the status; a dead server is called unreachable."""
        with pytest.raises(EnvironmentProblemError, match="failed: 404"):
            forge.update(404, title="x", body="y")
        denied = dataclasses.replace(forge, token="wrong")
        with pytest.raises(EnvironmentProblemError, match="failed: 401"):
            denied.find_open("release/next")
        gitlab_server.stop()
        gitlab_server.server = None
        with pytest.raises(EnvironmentProblemError, match="is unreachable"):
            forge.find_open("release/next")


class TestGitea:
    """Gitea and Forgejo through their REST API."""

    @pytest.fixture
    def forge(self, tmp_path: Path, gitea_server: FakeForge) -> Gitea:
        """A Gitea forge that talks to the stand-in server."""
        return Gitea(tmp_path, api=gitea_server.url, project="acme/demo", token=TOKEN)

    @pytest.mark.smoke
    def test_pull_requests(self, forge: Gitea, gitea_server: FakeForge) -> None:
        """A pull request is opened with a label made on demand, found and updated."""
        opened = exercise(forge)
        assert opened.url == "https://gitea.example/acme/demo/pulls/57"
        assert gitea_server.labels == {"release": 1}
        again = forge.create(
            head="other", base="main", title="t", body="b", label="release"
        )
        assert again.labels == ("release",)
        assert gitea_server.labels == {"release": 1}

    @pytest.mark.regression
    def test_find_open_reads_every_page(
        self, forge: Gitea, gitea_server: FakeForge
    ) -> None:
        """The open pull request is found beyond the first page of the listing."""
        for number in range(1, 121):
            gitea_server.pulls[number] = {
                "number": number,
                "title": f"feat: {number}",
                "body": "",
                "labels": [],
                "head": {"ref": f"branch-{number}"},
                "state": "open",
            }
        found = forge.find_open("branch-117")
        assert found is not None
        assert found.number == 117
        listings = [call for call in gitea_server.calls if "pulls?state=open" in call]
        assert [call.rsplit("&", 1)[1] for call in listings] == [
            "page=1",
            "page=2",
            "page=3",
        ]
        assert forge.find_open("missing") is None

    @pytest.mark.sanity
    def test_create_release(self, forge: Gitea, gitea_server: FakeForge) -> None:
        """A release is created for the tag with its pre-release flag."""
        url = forge.create_release(
            tag="v1.0.0-rc.1", notes="notes", prerelease=True, files=[Path("a.whl")]
        )
        assert url == "https://gitea.example/acme/demo/releases/tag/v1.0.0-rc.1"
        assert gitea_server.releases["v1.0.0-rc.1"]["prerelease"] is True


class TestRemote:
    """Reading the origin remote."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://github.com/acme/demo.git", ("https", "github.com", "acme/demo")),
            ("git@github.com:acme/demo.git", ("https", "github.com", "acme/demo")),
            (
                "ssh://git@gitlab.example:2222/group/sub/demo/",
                ("https", "gitlab.example", "group/sub/demo"),
            ),
            (
                "http://token@gitea.local:3000/acme/demo",
                ("http", "gitea.local", "acme/demo"),
            ),
        ],
    )
    def test_invocation(
        self, repo: RepoBuilder, url: str, expected: tuple[str, str, str]
    ) -> None:
        """Web and SSH addresses give the scheme, host and project path."""
        repo.git("remote", "add", "origin", url)
        assert forges.remote(Repo.open(repo.path)) == expected

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder, tmp_path: Path) -> None:
        """No repository, no remote or a path on disk gives None."""
        assert forges.remote(None) is None
        assert forges.remote(Repo.open(repo.path)) is None
        repo.git("remote", "add", "origin", str(tmp_path / "origin.git"))
        assert forges.remote(Repo.open(repo.path)) is None


class TestCurrent:
    """Choosing the forge of a repository."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("url", "setting", "variables", "expected"),
        [
            ("https://github.com/acme/demo.git", "auto", {}, GitHub),
            (None, "auto", {}, GitHub),
            ("https://gitlab.com/acme/demo.git", "auto", {}, GitLab),
            ("https://git.example/acme/demo.git", "auto", {"GITLAB_CI": "1"}, GitLab),
            ("https://codeberg.org/acme/demo.git", "auto", {}, Gitea),
            ("https://git.example/acme/demo", "auto", {"FORGEJO_ACTIONS": "1"}, Gitea),
            ("https://github.com/acme/demo.git", "gitea", {}, Gitea),
            ("https://git.example/acme/demo.git", "gitlab", {}, GitLab),
            ("https://gitlab.com/acme/demo.git", "github", {}, GitHub),
        ],
    )
    def test_invocation(
        self,
        repo: RepoBuilder,
        monkeypatch: pytest.MonkeyPatch,
        url: str | None,
        setting: str,
        variables: dict[str, str],
        expected: type[Forge],
    ) -> None:
        """The setting wins, then CI variables, then the host name."""
        if url:
            repo.git("remote", "add", "origin", url)
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        forge = forges.current(Config(root=repo.path, forge=setting))  # ty: ignore[invalid-argument-type]
        assert type(forge) is expected
        assert forge.root == repo.path

    @pytest.mark.sanity
    def test_addresses(
        self, repo: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Addresses come from the remote, and tokens from the environment."""
        repo.git("remote", "add", "origin", "http://gitlab.local:8080/acme/demo.git")
        monkeypatch.setenv("GITLAB_TOKEN", "secret")
        gitlab = forges.current(Config(root=repo.path))
        assert isinstance(gitlab, GitLab)
        assert (gitlab.web, gitlab.api, gitlab.project, gitlab.token) == (
            "https://gitlab.local/acme/demo",
            "http://gitlab.local/api/v4",
            "acme/demo",
            "secret",
        )
        monkeypatch.setenv("GITLAB_API_URL", "https://api.example/v4/")
        assert forges.current(Config(root=repo.path)).api == "https://api.example/v4"  # ty: ignore[unresolved-attribute]
        repo.git("remote", "set-url", "origin", "git@codeberg.org:acme/demo.git")
        monkeypatch.setenv("GITEA_TOKEN", "other")
        gitea = forges.current(Config(root=repo.path))
        assert isinstance(gitea, Gitea)
        assert (gitea.api, gitea.project, gitea.token) == (
            "https://codeberg.org/api/v1",
            "acme/demo",
            "other",
        )
        repo.git("remote", "set-url", "origin", "git@github.com:acme/demo.git")
        assert forges.current(Config(root=repo.path)).web == (
            "https://github.com/acme/demo"
        )

    @pytest.mark.sanity
    def test_without_a_remote(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a remote, CI variables name the project and the server."""
        monkeypatch.setenv("CI_API_V4_URL", "https://gitlab.example/api/v4")
        monkeypatch.setenv("CI_PROJECT_PATH", "acme/demo")
        gitlab = forges.current(Config(root=tmp_path, forge="gitlab"))
        assert isinstance(gitlab, GitLab)
        assert (gitlab.web, gitlab.api, gitlab.project) == (
            None,
            "https://gitlab.example/api/v4",
            "acme/demo",
        )
        monkeypatch.setenv("GITHUB_SERVER_URL", "https://forgejo.example/")
        monkeypatch.setenv("GITHUB_REPOSITORY", "acme/demo")
        gitea = forges.current(Config(root=tmp_path, forge="gitea"))
        assert isinstance(gitea, Gitea)
        assert (gitea.api, gitea.project) == (
            "https://forgejo.example/api/v1",
            "acme/demo",
        )
        assert forges.current(Config(root=tmp_path)).web is None
