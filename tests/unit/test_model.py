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


"""Unit tests for the version value."""

from __future__ import annotations

import dataclasses
import inspect
import re
from typing import get_args

import pytest

from gitversioned import model
from gitversioned.errors import ConfigError
from gitversioned.model import Version

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)


@pytest.mark.smoke
def test_build_type() -> None:
    """The three kinds of build."""
    assert get_args(model.BuildType) == ("release", "dev", "nightly")


@pytest.mark.smoke
def test_level() -> None:
    """The three bump levels, and the fourth name that means no release."""
    assert get_args(model.Level) == ("major", "minor", "patch")
    assert get_args(model.LevelName) == ("major", "minor", "patch", "none")


@pytest.mark.smoke
def test_pre_kind() -> None:
    """The three pre-release kinds."""
    assert get_args(model.PreKind) == ("alpha", "beta", "rc")


@pytest.mark.smoke
def test_standard() -> None:
    """The two version standards."""
    assert get_args(model.Standard) == ("pep440", "semver")


class TestVersion:
    """Parsing, printing, bumping and ordering."""

    @pytest.fixture(
        params=[
            ({"major": 1, "minor": 2, "patch": 3}, "1.2.3", "1.2.3"),
            (
                {"major": 1, "minor": 3, "patch": 0, "pre": ("rc", 1)},
                "1.3.0rc1",
                "1.3.0-rc.1",
            ),
            (
                {"major": 0, "minor": 1, "patch": 1, "dev": 20261125, "local": "abc12"},
                "0.1.1.dev20261125+abc12",
                "0.1.1-dev.20261125+abc12",
            ),
            (
                {"major": 2, "minor": 0, "patch": 0, "dev": 20261125, "nightly": True},
                "2.0.0.dev20261125",
                "2.0.0-nightly.20261125",
            ),
            (
                {"major": 1, "minor": 2, "patch": 3, "post": 2},
                "1.2.3.post2",
                "1.2.3+post.2",
            ),
        ],
        ids=["final", "candidate", "dev", "nightly", "post"],
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Version, dict, str, str]:
        """A version of each kind with its arguments and both spellings."""
        arguments, pep440, semver = request.param
        return Version(**arguments), arguments, pep440, semver

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of eight parts with the documented methods."""
        assert dataclasses.is_dataclass(Version)
        assert [item.name for item in dataclasses.fields(Version)] == [
            "major",
            "minor",
            "patch",
            "pre",
            "dev",
            "local",
            "nightly",
            "post",
        ]
        for name in ("release", "is_final", "build_type"):
            assert isinstance(inspect.getattr_static(Version, name), property)
        assert list(inspect.signature(Version.parse).parameters) == ["text"]
        assert list(inspect.signature(Version.try_parse).parameters) == ["text"]
        assert list(inspect.signature(Version.bump).parameters) == ["self", "level"]
        assert list(inspect.signature(Version.render).parameters) == [
            "self",
            "standard",
        ]
        for name in ("pep440", "semver", "tag_spelling", "sort_key"):
            assert list(inspect.signature(getattr(Version, name)).parameters) == [
                "self"
            ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Version, dict, str, str]
    ) -> None:
        """Arguments land on the fields, the rest keep their defaults."""
        version, arguments, pep440, _semver = valid_instances
        defaults = {
            "pre": None,
            "dev": None,
            "local": None,
            "nightly": False,
            "post": None,
        }
        for name, value in {**defaults, **arguments}.items():
            assert getattr(version, name) == value
        assert str(version) == pep440
        with pytest.raises(dataclasses.FrozenInstanceError):
            version.major = 9  # ty: ignore[invalid-assignment]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "text", ["", "1.2", "abc", "v1", "1.2.3.4", "release-1.2.3"]
    )
    def test_invalid_initialization_values(self, text: str) -> None:
        """Text that is not a version is rejected with a usage error."""
        assert Version.try_parse(text) is None
        with pytest.raises(ConfigError, match="not a version"):
            Version.parse(text)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The three release numbers are required."""
        with pytest.raises(TypeError):
            Version()  # ty: ignore[missing-argument]
        with pytest.raises(TypeError):
            Version(1, 2)  # ty: ignore[missing-argument]

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("text", "pep440", "semver"),
        [
            ("1.2.3", "1.2.3", "1.2.3"),
            ("v1.2.3", "1.2.3", "1.2.3"),
            ("v1.3.0-rc.1", "1.3.0rc1", "1.3.0-rc.1"),
            ("v1.3.0rc2", "1.3.0rc2", "1.3.0-rc.2"),
            ("1.3.0-beta.4", "1.3.0b4", "1.3.0-beta.4"),
            ("1.3.0a1", "1.3.0a1", "1.3.0-alpha.1"),
            ("1.3.0-preview.2", "1.3.0rc2", "1.3.0-rc.2"),
            (
                "1.2.1.dev20261125+abc1234",
                "1.2.1.dev20261125+abc1234",
                "1.2.1-dev.20261125+abc1234",
            ),
            ("1.3.0-nightly.20261125", "1.3.0.dev20261125", "1.3.0-nightly.20261125"),
            ("1.3.0rc1.dev5", "1.3.0rc1.dev5", "1.3.0-rc.1.dev.5"),
            ("1.2.3.post1", "1.2.3.post1", "1.2.3+post.1"),
            ("1.2.3+post.1", "1.2.3.post1", "1.2.3+post.1"),
            ("1.2.3+post.1.abc", "1.2.3.post1+abc", "1.2.3+post.1.abc"),
        ],
    )
    def test_parse(self, text: str, pep440: str, semver: str) -> None:
        """Both spellings parse to one value that prints in either standard."""
        version = Version.parse(text)
        assert version.pep440() == pep440
        assert version.semver() == semver

    @pytest.mark.sanity
    def test_try_parse(self, valid_instances: tuple[Version, dict, str, str]) -> None:
        """SemVer parses back to the same value; PEP 440 cannot mark a nightly."""
        version, _arguments, pep440, semver = valid_instances
        parsed = Version.try_parse(pep440)
        assert parsed is not None
        assert parsed.pep440() == pep440
        assert Version.try_parse(f"  v{semver}\n") == version

    @pytest.mark.sanity
    def test_release(self, valid_instances: tuple[Version, dict, str, str]) -> None:
        """The release is the plain X.Y.Z without any other part."""
        version, arguments, _pep440, _semver = valid_instances
        assert version.release == Version(
            arguments["major"], arguments["minor"], arguments["patch"]
        )

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1.2.3", True),
            ("1.2.3.post1", True),
            ("1.2.3rc1", False),
            ("1.2.3.dev4", False),
        ],
    )
    def test_is_final(self, text: str, expected: bool) -> None:
        """Releases and their post releases are final."""
        assert Version.parse(text).is_final is expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1.2.3", "release"),
            ("1.2.3rc1", "release"),
            ("1.2.3.dev4", "dev"),
            ("1.2.3-nightly.4", "nightly"),
        ],
    )
    def test_build_type(self, text: str, expected: str) -> None:
        """A development number makes a dev or nightly build."""
        assert Version.parse(text).build_type == expected

    @pytest.mark.sanity
    def test_bump(self) -> None:
        """Bumping resets the lower parts and drops pre-release parts."""
        version = Version.parse("1.2.3rc1")
        assert version.bump("patch").pep440() == "1.2.4"
        assert version.bump("minor").pep440() == "1.3.0"
        assert version.bump("major").pep440() == "2.0.0"

    @pytest.mark.smoke
    def test_pep440(self, valid_instances: tuple[Version, dict, str, str]) -> None:
        """The PEP 440 spelling."""
        version, _arguments, pep440, _semver = valid_instances
        assert version.pep440() == pep440

    @pytest.mark.regression
    def test_pep440_local_label(self) -> None:
        """Characters PEP 440 forbids in a local label become dots."""
        assert Version(1, 0, 0, local="fix-me_now").pep440() == "1.0.0+fix.me.now"

    @pytest.mark.smoke
    def test_semver(self, valid_instances: tuple[Version, dict, str, str]) -> None:
        """The SemVer spelling."""
        version, _arguments, _pep440, semver = valid_instances
        assert version.semver() == semver

    @pytest.mark.regression
    @pytest.mark.parametrize(
        "text",
        [
            "1.3.0-nightly.20261125",
            "1.2.1.dev20261125+abc1234",
            "1.3.0rc1.dev5",
            "1.3.0",
            "1.2.3.post4",
        ],
    )
    def test_semver_is_valid(self, text: str) -> None:
        """Every kind of version follows the SemVer grammar."""
        assert SEMVER_RE.match(Version.parse(text).semver())

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1.2.3", "1.2.3"),
            ("1.3.0rc1", "1.3.0-rc.1"),
            ("1.2.3.post2", "1.2.3.post2"),
        ],
    )
    def test_tag_spelling(self, text: str, expected: str) -> None:
        """Tags use SemVer, except that a post release keeps its .postN."""
        assert Version.parse(text).tag_spelling() == expected

    @pytest.mark.sanity
    def test_render(self, valid_instances: tuple[Version, dict, str, str]) -> None:
        """Rendering picks the spelling by the standard's name."""
        version, _arguments, pep440, semver = valid_instances
        assert version.render("pep440") == pep440
        assert version.render("semver") == semver

    @pytest.mark.regression
    def test_sort_key(self) -> None:
        """A final sorts after its pre-releases, which sort after dev builds."""
        ordered = [
            "1.3.0.dev1",
            "1.3.0a1",
            "1.3.0b1",
            "1.3.0rc1.dev5",
            "1.3.0rc1",
            "1.3.0rc2",
            "1.3.0",
            "1.3.0.post1",
            "1.3.1",
        ]
        versions = [Version.parse(text) for text in reversed(ordered)]
        assert [
            item.pep440() for item in sorted(versions, key=Version.sort_key)
        ] == ordered
