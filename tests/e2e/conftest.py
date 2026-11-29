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

"""Fixtures shared by the end-to-end stories: a remote and a stand-in GitHub CLI."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests import fake_gh
from tests.conftest import RepoBuilder

__all__ = ["github_cli", "no_gh", "remote"]


@pytest.fixture
def remote(repo: RepoBuilder, tmp_path: Path) -> Path:
    """Give the repository a bare ``origin`` on disk and push ``main`` to it."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    repo.git("remote", "add", "origin", str(bare))
    repo.git("push", "-q", "origin", "main")
    return bare


@pytest.fixture
def github_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake GitHub CLI and return its state file."""
    state = tmp_path / "gh-state.json"
    folder = fake_gh.install(tmp_path / "bin", state)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_STATE", str(state))
    return state


@pytest.fixture
def no_gh(github_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the GitHub CLI look signed out."""
    del github_cli
    monkeypatch.setenv("FAKE_GH_SIGNED_OUT", "1")
