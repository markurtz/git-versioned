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


"""Unit tests for the error types and their exit codes."""

from __future__ import annotations

import pytest

from gitversioned.errors import (
    CheckFailedError,
    ConfigError,
    EnvironmentProblemError,
    GitVersionedError,
    NothingToReleaseError,
)

ERROR_TYPES = [
    (GitVersionedError, 1),
    (CheckFailedError, 1),
    (NothingToReleaseError, 1),
    (ConfigError, 2),
    (EnvironmentProblemError, 3),
]


class TestGitVersionedError:
    """The base error and the four errors that derive from it."""

    @pytest.fixture(params=ERROR_TYPES, ids=lambda item: item[0].__name__)
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[GitVersionedError, int]:
        """Each error type built with a message, and its exit code."""
        error_type, exit_code = request.param
        return error_type("something went wrong"), exit_code

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """Every error derives from the base, which is a plain exception."""
        assert issubclass(GitVersionedError, Exception)
        for error_type, exit_code in ERROR_TYPES:
            assert issubclass(error_type, GitVersionedError)
            assert error_type.exit_code == exit_code
            assert error_type.__doc__

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[GitVersionedError, int]
    ) -> None:
        """An error carries its message and the exit code of its type."""
        error, exit_code = valid_instances
        assert str(error) == "something went wrong"
        assert error.exit_code == exit_code

    @pytest.mark.sanity
    def test_raise_and_catch(
        self, valid_instances: tuple[GitVersionedError, int]
    ) -> None:
        """Catching the base type catches every gitversioned error."""
        error, _exit_code = valid_instances
        with pytest.raises(GitVersionedError, match="something went wrong"):
            raise error
