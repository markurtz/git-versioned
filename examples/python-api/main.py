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

# Copyright 2026 markurtz
# SPDX-License-Identifier: Apache-2.0

"""Resolve, stamp and plan a release through the Python API, checking each answer."""

from __future__ import annotations

import sys
from pathlib import Path

from gitversioned import (
    NothingToReleaseError,
    Version,
    get_version,
    load_config,
    plan_release,
    resolve,
    stamp,
)


def main() -> int:
    """
    Run each API call against this folder and assert what it returns.

    :return: The exit code: 0 when every check holds.
    """
    root = Path(__file__).parent
    # --8<-- [start:resolve]
    config = load_config(root)
    resolved = resolve(config)
    kind = f"{resolved.type}, from {resolved.source}"
    print(f"version  {resolved.version.pep440()} ({kind})")
    print(f"semver   {resolved.version.semver()}")
    since = f"{resolved.distance} commit(s) since"
    print(f"tag      {resolved.tag}, {since}, sha {resolved.short_sha}")
    # --8<-- [end:resolve]
    assert resolved.tag == "v0.8.0"
    assert resolved.base == Version.parse("0.8.0")
    assert get_version(root) == resolved.version.pep440()

    # --8<-- [start:stamp]
    changes = stamp(config, resolved, dry_run=True)
    for change in changes:
        print(f"stamp    {change.path} -> {change.new} (commit={change.commit})")
    # --8<-- [end:stamp]
    assert [change.path for change in changes] == ["src/apidemo/version.py"]
    assert not (root / "src/apidemo/version.py").exists(), "dry run wrote a file"

    # --8<-- [start:plan]
    try:
        plan = plan_release(config, use_forge=False)
    except NothingToReleaseError as error:
        print(f"release  none: {error}")
        return 1
    print(f"release  {plan.version.semver()} as {plan.tag} ({plan.level_note})")
    print(plan.section, end="")
    # --8<-- [end:plan]
    assert plan.tag == "v0.8.1"
    assert "parse empty input" in plan.section
    return 0


if __name__ == "__main__":
    sys.exit(main())
