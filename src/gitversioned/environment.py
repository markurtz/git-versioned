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
What gitversioned reads from its environment, and the one way it runs tools.

Everything that depends on environment variables lives here: the ``CI`` switch,
the reproducible build time, the branch a CI system checked out and the two
overrides that are not settings (``GITVERSIONED__BUMP`` and
``GITVERSIONED__TYPE``). :func:`run` is the only place a subprocess is started,
and it never invokes a shell.

Example:
::
    from pathlib import Path

    from gitversioned.environment import build_time, is_ci, run

    print(is_ci(), build_time().date())
    done = run(["git", "status", "--short"], Path.cwd())
    print(done.stdout if done else "git is not installed")
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, cast, get_args

from loguru import logger

from gitversioned.errors import ConfigError
from gitversioned.model import BuildType

__all__ = [
    "ENV_PREFIX",
    "NON_SETTING_OVERRIDES",
    "build_time",
    "build_type_override",
    "bump_override",
    "ci_branch",
    "is_ci",
    "run",
]

ENV_PREFIX: Annotated[str, "Prefix of every environment override"] = "GITVERSIONED__"


NON_SETTING_OVERRIDES: Annotated[
    tuple[str, ...], "Overrides that steer one run and are not settings"
] = ("bump", "type")


_CI_BRANCH_VARIABLES: Annotated[
    tuple[str, ...], "Where CI systems name the branch of a detached checkout"
] = ("GITHUB_HEAD_REF", "GITHUB_REF_NAME", "CI_COMMIT_REF_NAME")


def is_ci() -> bool:
    """
    Tell whether a CI system is running the command.

    :returns: True when the ``CI`` variable is set to anything but a false value.
    """
    return os.environ.get("CI", "").strip().lower() not in ("", "0", "false", "no")


def build_time() -> datetime:
    """
    Give the time of this build, for build dates and release dates.

    ``SOURCE_DATE_EPOCH`` (https://reproducible-builds.org/specs/source-date-epoch/)
    fixes it, so a rebuild of the same source gives the same version and changelog.

    :returns: The current time in UTC, or the time ``SOURCE_DATE_EPOCH`` names.
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if epoch.isdigit():
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc)
    return datetime.now(tz=timezone.utc)


def ci_branch() -> str | None:
    """
    Name the branch a CI system checked out, for a detached ``HEAD``.

    GitHub Actions, Gitea Actions and GitLab CI are read, in that order.

    :returns: The branch name, or ``None`` when no CI variable names one.
    """
    found = (os.environ.get(name, "").strip() for name in _CI_BRANCH_VARIABLES)
    return next((name for name in found if name), None)


def bump_override() -> str | None:
    """
    Read the ``GITVERSIONED__BUMP`` override.

    :returns: A level or a version, or ``None`` when unset.
    """
    return os.environ.get(f"{ENV_PREFIX}BUMP", "").strip() or None


def build_type_override() -> BuildType | None:
    """
    Read the ``GITVERSIONED__TYPE`` override, which build plugins honour too.

    :returns: ``release``, ``dev`` or ``nightly``, or ``None`` when unset.
    :raises ConfigError: When the variable holds another value.
    """
    value = os.environ.get(f"{ENV_PREFIX}TYPE", "").strip().lower()
    if not value:
        return None
    if value not in get_args(BuildType):
        raise ConfigError(
            f"{ENV_PREFIX}TYPE must be release, dev or nightly, not {value!r}."
        )
    return cast("BuildType", value)


def run(
    command: list[str], cwd: Path, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str] | None:
    """
    Run a tool without a shell and capture its output.

    A failing command is not an error here: callers read ``returncode`` and
    decide what a failure means for them.

    :param command: The tool's name and its arguments.
    :param cwd: Folder to run in.
    :param env: Variables added to the current environment.
    :returns: The finished process, or ``None`` when the tool is not installed.
    """
    tool = shutil.which(command[0])
    if tool is None:
        return None
    logger.debug("run {}", " ".join(command))
    return subprocess.run(  # noqa: S603
        [tool, *command[1:]],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **env} if env else None,
    )
