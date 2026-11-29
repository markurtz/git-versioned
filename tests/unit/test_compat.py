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


"""Unit tests for the imports that differ between Python versions."""

from __future__ import annotations

import pytest

from gitversioned import compat


@pytest.mark.smoke
def test_tomllib() -> None:
    """The shared TOML reader parses text and rejects malformed input."""
    assert compat.__all__ == ["tomllib"]
    assert compat.tomllib.loads('name = "demo"') == {"name": "demo"}
    with pytest.raises(compat.tomllib.TOMLDecodeError):
        compat.tomllib.loads("name = ")
