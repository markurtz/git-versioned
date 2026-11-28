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

"""Unit tests for the resolved version record."""

from __future__ import annotations

import pytest

from gitversioned.model import Version
from gitversioned.resolve import Resolved, latest_tag, release_tags


def _resolved(sha: str | None) -> Resolved:
    return Resolved(
        version=Version.parse("1.0.0"),
        type="dev",
        source="tag",
        tag="v1.0.0",
        base=Version.parse("1.0.0"),
        distance=1,
        sha=sha,
        date=None,
        dirty=[],
    )


class TestShortSha:
    """The commit hash as it appears in the local part of a version."""

    @pytest.mark.smoke
    def test_seven_characters(self) -> None:
        """A hash is shortened to seven characters."""
        assert _resolved("abc1234def5678").short_sha == "abc1234"
        assert _resolved("1234567def5678").short_sha == "1234567"
        assert _resolved(None).short_sha is None

    @pytest.mark.regression
    def test_leading_zero_digits_are_lengthened(self) -> None:
        """An all-digit value with a leading zero would be renumbered by pip."""
        assert _resolved("0123456789abcdef").short_sha == "0123456789a"
        assert _resolved("0123456f").short_sha == "0123456f"
        assert _resolved("0abc1234").short_sha == "0abc123"


class TestLatestTag:
    """The tag that carries the highest version."""

    @pytest.mark.sanity
    def test_invocation(self) -> None:
        """Versions decide, not names; no tags give ``None``."""
        tags = release_tags("v{version}", ["v1.9.0", "v1.10.0", "v1.10.0-rc.1", "x"])
        assert latest_tag(tags) == "v1.10.0"
        assert latest_tag({}) is None
