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


"""Unit tests for the package's public names and its module entry point."""

from __future__ import annotations

import runpy
import subprocess
import sys

import pytest

import gitversioned
from gitversioned import cli
from gitversioned.model import Version
from tests.conftest import RepoBuilder


@pytest.mark.smoke
def test_all() -> None:
    """Everything the package exports exists, and nothing else is promised."""
    assert sorted(gitversioned.__all__) == gitversioned.__all__
    for name in gitversioned.__all__:
        assert hasattr(gitversioned, name)
    assert {"get_version", "load_config", "resolve", "plan_release", "stamp"} <= set(
        gitversioned.__all__
    )


@pytest.mark.smoke
def test_version() -> None:
    """The package's own version is a plain release."""
    assert Version.parse(gitversioned.__version__).is_final


class TestGetVersion:
    """The one-call way to read a project's version."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("standard", "expected"), [("pep440", "1.2.0rc1"), ("semver", "1.2.0-rc.1")]
    )
    def test_invocation(self, repo: RepoBuilder, standard: str, expected: str) -> None:
        """The tagged commit gives the tag's version in either standard."""
        repo.tag("v1.2.0-rc.1")
        assert gitversioned.get_version(repo.path, standard=standard) == expected  # ty: ignore[invalid-argument-type]
        assert gitversioned.get_version(str(repo.path)) == "1.2.0rc1"

    @pytest.mark.sanity
    def test_default_root(
        self, repo: RepoBuilder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a folder, the current one is used."""
        repo.tag("v2.0.0")
        monkeypatch.chdir(repo.path)
        assert gitversioned.get_version() == "2.0.0"

    @pytest.mark.sanity
    def test_invalid(self, repo: RepoBuilder) -> None:
        """A broken configuration is reported as a usage error."""
        repo.write("gitversioned.toml", 'colour = "blue"\n')
        with pytest.raises(gitversioned.ConfigError):
            gitversioned.get_version(repo.path)


class TestModuleEntrypoint:
    """Running the package with ``python -m gitversioned``."""

    @pytest.mark.smoke
    def test_invocation(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The module runs the command line's main function."""
        monkeypatch.setattr(sys, "argv", ["gitversioned", "--version"])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_module("gitversioned", run_name="__main__")
        assert stopped.value.code == 0
        assert gitversioned.__version__ in capsys.readouterr().out

    @pytest.mark.regression
    def test_subprocess(self) -> None:
        """A fresh interpreter prints the same version as the entry point."""
        done = subprocess.run(
            [sys.executable, "-m", "gitversioned", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0
        assert gitversioned.__version__ in done.stdout
        assert callable(cli.main)
