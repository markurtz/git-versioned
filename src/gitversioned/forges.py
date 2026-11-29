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

"""
The forge a release talks to: GitHub, GitLab or Gitea (and Forgejo).

GitHub goes through the ``gh`` command line tool, signed in with ``GH_TOKEN``.
GitLab and Gitea go through their REST APIs with ``GITLAB_TOKEN`` or
``GITEA_TOKEN``. The API address and project come from the ``origin`` remote;
``GITLAB_API_URL`` and ``GITEA_API_URL`` replace the address, and in CI
``CI_API_V4_URL`` with ``CI_PROJECT_PATH`` (GitLab) or ``GITHUB_SERVER_URL``
with ``GITHUB_REPOSITORY`` (Gitea Actions) fill in when the remote does not.
The ``forge`` setting picks one; ``auto`` reads the ``origin`` remote's host and
the CI environment.

Nothing here is needed to resolve, stamp or check a version. Each caller
degrades or fails with a clear message when the forge cannot be used.

Example:
::
    from gitversioned.config import load_config
    from gitversioned.forges import current

    forge = current(load_config())
    if forge.available():
        print(forge.title, forge.find_open("release/next"))
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, ClassVar

from loguru import logger

from gitversioned import environment, git
from gitversioned.errors import EnvironmentProblemError

if TYPE_CHECKING:
    from gitversioned.config import Config

__all__ = ["Forge", "GitHub", "GitLab", "Gitea", "PullRequest", "current", "remote"]

_REMOTE_RE: Annotated[re.Pattern[str], "An origin remote: scheme, host and path"] = (
    re.compile(
        r"^(?:(?P<scheme>https?)://(?:[^@/]+@)?|git@|ssh://(?:[^@/]+@)?)"
        r"(?P<host>[^/:]+)(?::\d+)?[/:](?P<path>.+?)(?:\.git)?/?$"
    )
)
_GITEA_HOSTS: Annotated[tuple[str, ...], "Host name parts that mean Gitea"] = (
    "gitea",
    "forgejo",
    "codeberg",
)
_PAGE_SIZE: Annotated[int, "Items asked for per page of a REST listing"] = 50
_PULL_REQUEST_FIELDS: Annotated[str, "Fields read from gh's JSON"] = (
    "number,title,body,labels,url"
)


@dataclass(frozen=True)
class PullRequest:
    """
    The parts of a pull request gitversioned reads.

    :param number: Pull request number.
    :param title: Title.
    :param body: Description.
    :param labels: Label names.
    :param url: Web address.
    """

    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    url: str = ""


@dataclass
class Forge(ABC):
    """
    One forge: pull requests, labels and releases.

    :param root: Project root.
    :param web: Web address of the repository, if known.
    :cvar name: ``github``, ``gitlab`` or ``gitea``.
    :cvar title: The name as it is written: GitHub, GitLab or Gitea.
    :cvar pr_path: Path segment of a pull request's address.
    :cvar pr_sign: Sign written before a pull request number.
    :cvar compare_path: Path segment of a comparison between two tags.
    :cvar needs: What has to be set up, for error messages.
    :cvar ready: What is set up when the forge is available.
    :cvar missing: What is not set up when it is not.
    """

    name: ClassVar[str]
    title: ClassVar[str]
    pr_path: ClassVar[str]
    pr_sign: ClassVar[str] = "#"
    compare_path: ClassVar[str] = "compare"
    needs: ClassVar[str]
    ready: ClassVar[str] = "token is set"
    missing: ClassVar[str]

    root: Path
    web: str | None = None

    @abstractmethod
    def available(self) -> bool:
        """
        Tell whether the forge can be used.

        :returns: True when its tool or token is set up.
        """

    @abstractmethod
    def pull_request(self, number: int) -> PullRequest | None:
        """
        Read one pull request.

        :param number: Pull request number.
        :returns: The pull request, or ``None`` when it cannot be read.
        """

    @abstractmethod
    def find_open(self, head: str) -> PullRequest | None:
        """
        Find the open pull request for a head branch.

        :param head: Head branch name.
        :returns: The pull request, or ``None`` when none is open.
        """

    @abstractmethod
    def create(
        self, *, head: str, base: str, title: str, body: str, label: str
    ) -> PullRequest:
        """
        Open a pull request and label it.

        :param head: Head branch.
        :param base: Base branch.
        :param title: Title.
        :param body: Description.
        :param label: Label to add; created when missing.
        :returns: The opened pull request.
        """

    @abstractmethod
    def update(self, number: int, *, title: str, body: str) -> None:
        """
        Replace a pull request's title and description.

        :param number: Pull request number.
        :param title: New title.
        :param body: New description.
        """

    @abstractmethod
    def create_release(
        self, *, tag: str, notes: str, prerelease: bool, files: list[Path]
    ) -> str:
        """
        Create a release for an existing tag.

        :param tag: Tag the release is for; it must already be pushed.
        :param notes: Release notes in Markdown.
        :param prerelease: Mark the release as a pre-release.
        :param files: Files to attach, where the forge takes them.
        :returns: The release's web address.
        """

    def require(self, what: str) -> None:
        """
        Fail when the forge cannot be used.

        :param what: The command that needs it.
        :raises EnvironmentProblemError: If it is not available.
        """
        if not self.available():
            raise EnvironmentProblemError(f"{what} needs {self.needs}.")


class GitHub(Forge):
    """
    GitHub, through the ``gh`` command line tool.

    :param root: Project root.
    :param web: Web address of the repository, if known.
    """

    name = "github"
    title = "GitHub"
    pr_path = "pull"
    needs = "the GitHub CLI `gh`, signed in (GH_TOKEN in CI)"
    ready = "gh is signed in"
    missing = "gh is missing or not signed in"

    def available(self) -> bool:
        return self._gh(["auth", "status"], check=False) is not None

    def pull_request(self, number: int) -> PullRequest | None:
        out = self._gh(
            ["pr", "view", str(number), "--json", _PULL_REQUEST_FIELDS], check=False
        )
        try:
            return self._to_pull_request(json.loads(out)) if out else None
        except (json.JSONDecodeError, KeyError, TypeError):
            return None

    def find_open(self, head: str) -> PullRequest | None:
        out = self._gh(
            ["pr", "list", "--head", head, "--state", "open"]
            + ["--json", _PULL_REQUEST_FIELDS]
        )
        items = json.loads(out or "[]")
        return self._to_pull_request(items[0]) if items else None

    def create(
        self, *, head: str, base: str, title: str, body: str, label: str
    ) -> PullRequest:
        # Without --force an existing label (and its colour) is left as it is.
        self._gh(["label", "create", label], check=False)
        url = self._gh(
            ["pr", "create", "--head", head, "--base", base]
            + ["--title", title, "--body", body, "--label", label]
        )
        return self.find_open(head) or PullRequest(
            number=0, title=title, body=body, labels=(label,), url=url or ""
        )

    def update(self, number: int, *, title: str, body: str) -> None:
        self._gh(["pr", "edit", str(number), "--title", title, "--body", body])

    def create_release(
        self, *, tag: str, notes: str, prerelease: bool, files: list[Path]
    ) -> str:
        # Created as a draft, filled, then published, which also works with
        # immutable releases.
        args = ["release", "create", tag, "--title", tag, "--notes", notes]
        args += ["--verify-tag", "--draft"]
        if prerelease:
            args.append("--prerelease")
        url = self._gh(args) or ""
        if files:
            self._gh(["release", "upload", tag, "--clobber", *map(str, files)])
        published = self._gh(["release", "edit", tag, "--draft=false"])
        return (published or url).strip()

    @staticmethod
    def _to_pull_request(data: dict[str, Any]) -> PullRequest:
        return PullRequest(
            number=int(data["number"]),
            title=data.get("title", ""),
            body=data.get("body", "") or "",
            labels=tuple(label["name"] for label in data.get("labels", [])),
            url=data.get("url", ""),
        )

    def _gh(self, args: list[str], *, check: bool = True) -> str | None:
        done = environment.run(["gh", *args], self.root)
        if done is not None and done.returncode == 0:
            return done.stdout.strip()
        if not check:
            return None
        if done is None:
            raise EnvironmentProblemError(
                "the GitHub CLI `gh` is not installed. Install it from "
                "https://cli.github.com to use release --pr."
            )
        raise EnvironmentProblemError(
            f"gh {' '.join(args[:2])} failed: {done.stderr.strip()}"
        )


@dataclass
class _Rest(Forge):
    """
    A forge reached over its REST API with a token.

    :param root: Project root.
    :param web: Web address of the repository, if known.
    :param api: Address of the API root.
    :param project: The ``owner/name`` path of the repository.
    :param token: Access token.
    """

    api: str = ""
    project: str = ""
    token: str = ""

    def available(self) -> bool:
        return bool(self.api and self.project and self.token)

    def call(self, method: str, path: str, data: dict[str, Any] | None = None) -> Any:
        """
        Call the API.

        :param method: HTTP method.
        :param path: Path below the API root.
        :param data: JSON body.
        :returns: The decoded JSON answer.
        :raises EnvironmentProblemError: If the call fails.
        """
        url = f"{self.api}{path}"
        if not url.startswith(("https://", "http://")):
            raise EnvironmentProblemError(
                f"{self.name} API address must be http or https: {self.api}"
            )
        body = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(  # noqa: S310
            url,
            data=body,
            method=method,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                **self._headers(),
            },
        )
        logger.debug(f"{self.name} {method} {path}")
        try:
            # The scheme is checked above, so file:// and the like never reach here.
            # nosemgrep: dynamic-urllib-use-detected  # noqa: ERA001
            with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
                text = answer.read().decode()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:200]
            raise EnvironmentProblemError(
                f"{self.name} {method} {path} failed: {error.code} {detail}"
            ) from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise EnvironmentProblemError(
                f"{self.name} API at {self.api} is unreachable: {error}"
            ) from error
        return json.loads(text) if text.strip() else None

    @abstractmethod
    def _headers(self) -> dict[str, str]: ...


@dataclass
class GitLab(_Rest):
    """
    GitLab, through its REST API (v4).

    :param root: Project root.
    :param web: Web address of the repository, if known.
    :param api: Address of the API root.
    :param project: The ``group/name`` path of the project.
    :param token: Access token with the ``api`` scope.
    """

    name = "gitlab"
    title = "GitLab"
    pr_path = "-/merge_requests"
    pr_sign = "!"
    compare_path = "-/compare"
    needs = "GITLAB_TOKEN, a token with the api scope"
    missing = "GITLAB_TOKEN is not set"

    def pull_request(self, number: int) -> PullRequest | None:
        try:
            return self._to_pull_request(
                self.call("GET", f"{self._base()}/merge_requests/{number}")
            )
        except EnvironmentProblemError:
            return None

    def find_open(self, head: str) -> PullRequest | None:
        query = urllib.parse.urlencode({"state": "opened", "source_branch": head})
        items = self.call("GET", f"{self._base()}/merge_requests?{query}") or []
        return self._to_pull_request(items[0]) if items else None

    def create(
        self, *, head: str, base: str, title: str, body: str, label: str
    ) -> PullRequest:
        data = {
            "source_branch": head,
            "target_branch": base,
            "title": title,
            "description": body,
            "labels": label,
            "remove_source_branch": True,
        }
        return self._to_pull_request(
            self.call("POST", f"{self._base()}/merge_requests", data)
        )

    def update(self, number: int, *, title: str, body: str) -> None:
        self.call(
            "PUT",
            f"{self._base()}/merge_requests/{number}",
            {"title": title, "description": body},
        )

    def create_release(
        self, *, tag: str, notes: str, prerelease: bool, files: list[Path]
    ) -> str:
        del prerelease  # GitLab infers it from the tag.
        if files:
            logger.warning("release files are attached on GitHub only; skipped")
        data = {"tag_name": tag, "name": tag, "description": notes}
        answer = self.call("POST", f"{self._base()}/releases", data) or {}
        links = answer.get("_links", {})
        return links.get("self", "") or f"{self.web}/-/releases/{tag}"

    @staticmethod
    def _to_pull_request(data: dict[str, Any]) -> PullRequest:
        return PullRequest(
            number=int(data["iid"]),
            title=data.get("title", ""),
            body=data.get("description") or "",
            labels=tuple(data.get("labels") or ()),
            url=data.get("web_url", ""),
        )

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.token}

    def _base(self) -> str:
        return f"/projects/{urllib.parse.quote(self.project, safe='')}"


@dataclass
class Gitea(_Rest):
    """
    Gitea and Forgejo, through their REST API (v1).

    :param root: Project root.
    :param web: Web address of the repository, if known.
    :param api: Address of the API root.
    :param project: The ``owner/name`` path of the repository.
    :param token: Access token with repository access.
    """

    name = "gitea"
    title = "Gitea"
    pr_path = "pulls"
    needs = "GITEA_TOKEN, a token with repository access"
    missing = "GITEA_TOKEN is not set"

    def pull_request(self, number: int) -> PullRequest | None:
        try:
            return self._to_pull_request(
                self.call("GET", f"{self._base()}/pulls/{number}")
            )
        except EnvironmentProblemError:
            return None

    def find_open(self, head: str) -> PullRequest | None:
        return next(
            (
                self._to_pull_request(item)
                for item in self._pages(f"{self._base()}/pulls?state=open")
                if (item.get("head") or {}).get("ref") == head
            ),
            None,
        )

    def create(
        self, *, head: str, base: str, title: str, body: str, label: str
    ) -> PullRequest:
        data = {
            "head": head,
            "base": base,
            "title": title,
            "body": body,
            "labels": [self._label_id(label)],
        }
        return self._to_pull_request(self.call("POST", f"{self._base()}/pulls", data))

    def update(self, number: int, *, title: str, body: str) -> None:
        self.call(
            "PATCH", f"{self._base()}/pulls/{number}", {"title": title, "body": body}
        )

    def create_release(
        self, *, tag: str, notes: str, prerelease: bool, files: list[Path]
    ) -> str:
        if files:
            logger.warning("release files are attached on GitHub only; skipped")
        data = {"tag_name": tag, "name": tag, "body": notes, "prerelease": prerelease}
        answer = self.call("POST", f"{self._base()}/releases", data) or {}
        return answer.get("html_url", "")

    @staticmethod
    def _to_pull_request(data: dict[str, Any]) -> PullRequest:
        return PullRequest(
            number=int(data["number"]),
            title=data.get("title", ""),
            body=data.get("body") or "",
            labels=tuple(label["name"] for label in data.get("labels") or ()),
            url=data.get("html_url", ""),
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"token {self.token}"}

    def _base(self) -> str:
        return f"/repos/{self.project}"

    def _pages(self, path: str) -> Iterator[dict[str, Any]]:
        # A server may cap the page size below the one asked for, so only an
        # empty page ends the listing.
        joiner = "&" if "?" in path else "?"
        page = 1
        while items := self.call(
            "GET", f"{path}{joiner}limit={_PAGE_SIZE}&page={page}"
        ):
            yield from items
            page += 1

    def _label_id(self, name: str) -> int:
        for label in self._pages(f"{self._base()}/labels"):
            if label.get("name") == name:
                return int(label["id"])
        made = self.call(
            "POST", f"{self._base()}/labels", {"name": name, "color": "#ededed"}
        )
        return int(made["id"])


def remote(repo: git.Repo | None) -> tuple[str, str, str] | None:
    """
    Read the ``origin`` remote.

    :param repo: The repository.
    :returns: The scheme, host and ``owner/name`` path, or ``None``.
    """
    url = repo.git("remote", "get-url", "origin", check=False) if repo else None
    match = _REMOTE_RE.match((url or "").strip())
    if match is None:
        return None
    return match["scheme"] or "https", match["host"], match["path"]


def current(config: Config, repo: git.Repo | None = None) -> Forge:
    """
    Build the forge for a repository.

    :param config: The loaded configuration.
    :param repo: The repository, when the caller already opened it.
    :returns: The forge, which may not be available.
    """
    found = remote(repo or git.Repo.open(config.root))
    scheme, host, path = found or ("https", None, "")
    web = f"https://{host}/{path}" if host else None
    kind = _kind(config, host)
    if kind == "gitlab":
        api = (
            os.environ.get("GITLAB_API_URL")
            or os.environ.get("CI_API_V4_URL")
            or (f"{scheme}://{host}/api/v4" if host else "")
        )
        return GitLab(
            root=config.root,
            web=web,
            api=api.rstrip("/"),
            project=path or os.environ.get("CI_PROJECT_PATH", ""),
            token=os.environ.get("GITLAB_TOKEN", ""),
        )
    if kind == "gitea":
        server = os.environ.get("GITHUB_SERVER_URL", "").rstrip("/")
        base = f"{scheme}://{host}" if host else server
        api = os.environ.get("GITEA_API_URL") or (f"{base}/api/v1" if base else "")
        return Gitea(
            root=config.root,
            web=web,
            api=api.rstrip("/"),
            project=path or os.environ.get("GITHUB_REPOSITORY", ""),
            token=os.environ.get("GITEA_TOKEN", ""),
        )
    return GitHub(root=config.root, web=web if host and "github" in host else None)


def _kind(config: Config, host: str | None) -> str:
    if config.forge != "auto":
        return config.forge
    if os.environ.get("GITLAB_CI") or (host and "gitlab" in host):
        return "gitlab"
    if os.environ.get("GITEA_ACTIONS") or os.environ.get("FORGEJO_ACTIONS"):
        return "gitea"
    if host and any(word in host for word in _GITEA_HOSTS):
        return "gitea"
    return "github"
