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

"""Unit tests for the REST forge clients."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from gitversioned.errors import EnvironmentProblemError
from gitversioned.forges import Forge, GitHub, GitLab


class TestRestCall:
    """Calls to a forge API go over http or https only."""

    @pytest.mark.sanity
    @pytest.mark.parametrize("api", ["file:///etc", "ftp://host/api", "host/api"])
    def test_rejects_other_schemes(self, tmp_path: Path, api: str) -> None:
        """An API address that is not http or https never reaches the network."""
        forge = GitLab(tmp_path, name="gitlab", api=api, project="a/b", token="t")
        with pytest.raises(EnvironmentProblemError, match="http or https"):
            forge.call("GET", "/projects")

    @pytest.mark.sanity
    def test_title(self, tmp_path: Path) -> None:
        """A forge names itself the way it is written in messages."""
        assert GitLab(tmp_path, name="gitlab").title == "GitLab"
        assert GitHub(tmp_path).title == "GitHub"

    @pytest.mark.sanity
    def test_base_is_abstract(self, tmp_path: Path) -> None:
        """The base class cannot be used as a forge by mistake."""
        with pytest.raises(TypeError):
            cast("type[GitLab]", Forge)(tmp_path)
