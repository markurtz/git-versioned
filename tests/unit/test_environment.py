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


"""Unit tests for the process environment: CI variables, overrides, tools."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gitversioned import environment
from gitversioned.errors import ConfigError


@pytest.mark.smoke
def test_env_prefix() -> None:
    """Every override starts with the one documented prefix."""
    assert environment.ENV_PREFIX == "GITVERSIONED__"


@pytest.mark.smoke
def test_non_setting_overrides() -> None:
    """The run overrides are the two that are not settings."""
    assert environment.NON_SETTING_OVERRIDES == ("bump", "type")


class TestIsCi:
    """Detecting a CI system."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, False),
            ("", False),
            ("0", False),
            ("false", False),
            (" No ", False),
            ("true", True),
            ("1", True),
            ("woodpecker", True),
        ],
    )
    def test_invocation(
        self, monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
    ) -> None:
        """Any value but an empty or false one means CI."""
        if value is not None:
            monkeypatch.setenv("CI", value)
        assert environment.is_ci() is expected


class TestBuildTime:
    """The time of a build."""

    @pytest.mark.smoke
    def test_invocation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """SOURCE_DATE_EPOCH fixes the time; without it the clock is read."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
        assert environment.build_time() == datetime(
            2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc
        )
        monkeypatch.delenv("SOURCE_DATE_EPOCH")
        before = datetime.now(tz=timezone.utc)
        assert environment.build_time() >= before

    @pytest.mark.sanity
    @pytest.mark.parametrize("value", ["", "yesterday", "-5", "1.5"])
    def test_invalid(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        """A value that is not a whole number of seconds is ignored."""
        monkeypatch.setenv("SOURCE_DATE_EPOCH", value)
        before = datetime.now(tz=timezone.utc)
        assert environment.build_time() >= before


class TestCiBranch:
    """The branch a CI system checked out."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("variables", "expected"),
        [
            ({}, None),
            ({"GITHUB_REF_NAME": "main"}, "main"),
            ({"GITHUB_HEAD_REF": "feature", "GITHUB_REF_NAME": "12/merge"}, "feature"),
            ({"GITHUB_HEAD_REF": " ", "GITHUB_REF_NAME": "main"}, "main"),
            ({"CI_COMMIT_REF_NAME": "release/next"}, "release/next"),
            ({"GITHUB_REF_NAME": "main", "CI_COMMIT_REF_NAME": "other"}, "main"),
        ],
    )
    def test_invocation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        variables: dict[str, str],
        expected: str | None,
    ) -> None:
        """GitHub and Gitea Actions are read first, then GitLab CI."""
        for name in ("GITHUB_HEAD_REF", "GITHUB_REF_NAME", "CI_COMMIT_REF_NAME"):
            monkeypatch.delenv(name, raising=False)
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        assert environment.ci_branch() == expected


class TestBumpOverride:
    """The GITVERSIONED__BUMP override."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("value", "expected"),
        [(None, None), ("", None), (" minor ", "minor"), ("2.0.0", "2.0.0")],
    )
    def test_invocation(
        self, monkeypatch: pytest.MonkeyPatch, value: str | None, expected: str | None
    ) -> None:
        """The value is returned trimmed, and empty counts as unset."""
        if value is not None:
            monkeypatch.setenv("GITVERSIONED__BUMP", value)
        assert environment.bump_override() == expected


class TestBuildTypeOverride:
    """The GITVERSIONED__TYPE override."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, None),
            ("", None),
            ("release", "release"),
            (" DEV ", "dev"),
            ("nightly", "nightly"),
        ],
    )
    def test_invocation(
        self, monkeypatch: pytest.MonkeyPatch, value: str | None, expected: str | None
    ) -> None:
        """The three build types are accepted in any letter case."""
        if value is not None:
            monkeypatch.setenv("GITVERSIONED__TYPE", value)
        assert environment.build_type_override() == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize("value", ["final", "rc", "1"])
    def test_invalid(self, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
        """Any other value is a usage error that names the variable."""
        monkeypatch.setenv("GITVERSIONED__TYPE", value)
        with pytest.raises(ConfigError, match="GITVERSIONED__TYPE"):
            environment.build_type_override()


class TestRun:
    """Running a tool without a shell."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path) -> None:
        """Output and exit code are captured, and the folder is honoured."""
        done = environment.run(
            [sys.executable, "-c", "import os; print(os.getcwd())"], tmp_path
        )
        assert done is not None
        assert done.returncode == 0
        assert Path(done.stdout.strip()).resolve() == tmp_path.resolve()

    @pytest.mark.sanity
    def test_env_is_added(self, tmp_path: Path) -> None:
        """Extra variables join the current environment instead of replacing it."""
        code = "import os; print(os.environ['DEMO_VALUE'], 'PATH' in os.environ)"
        done = environment.run(
            [sys.executable, "-c", code], tmp_path, env={"DEMO_VALUE": "seen"}
        )
        assert done is not None
        assert done.stdout.split() == ["seen", "True"]

    @pytest.mark.sanity
    def test_failure_is_returned(self, tmp_path: Path) -> None:
        """A failing tool is reported through its exit code, not an exception."""
        done = environment.run(
            [sys.executable, "-c", "import sys; sys.exit('broken')"], tmp_path
        )
        assert done is not None
        assert done.returncode == 1
        assert "broken" in done.stderr

    @pytest.mark.sanity
    def test_invalid(self, tmp_path: Path) -> None:
        """A tool that is not installed gives None."""
        assert environment.run(["no-such-tool-anywhere", "--version"], tmp_path) is None
