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
Conventional Commit parsing and the rules that choose the next version.

By default a breaking change raises major, ``feat`` raises minor, any other
change raises patch, and ``chore``, ``ci``, ``test`` and ``release`` commits
alone do not justify a release. The ``levels`` setting replaces the level per
type. Below 1.0 every level shifts down by one unless ``zero_shift`` is off.

Example:
::
    from gitversioned.commits import parse_subject, level_of

    parsed = parse_subject("feat(cli)!: drop the old commands (#12)")
    assert parsed is not None and parsed.breaking and parsed.pull_request == 12
    assert level_of(parsed) == "major"
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Annotated

from gitversioned.errors import ConfigError, NothingToReleaseError
from gitversioned.git import Commit
from gitversioned.model import Level, LevelName, Version

__all__ = [
    "AUTOSQUASH_SUBJECTS",
    "GENERATED_SUBJECTS",
    "LEVEL_RANK",
    "NO_RELEASE_TYPES",
    "BumpPlan",
    "ChangeCommit",
    "ParsedCommit",
    "level_of",
    "level_text",
    "next_version",
    "parse_subject",
    "plan_bump",
    "pr_number",
]

GENERATED_SUBJECTS: Annotated[
    tuple[str, ...], "How subjects that git writes itself start"
] = ("Merge ", 'Revert "')


AUTOSQUASH_SUBJECTS: Annotated[
    tuple[str, ...], "How subjects that a later rebase folds away start"
] = ("fixup! ", "squash! ", "amend! ")


NO_RELEASE_TYPES: Annotated[
    frozenset[str], "Commit types that alone do not justify a release"
] = frozenset({"chore", "ci", "test", "release"})


LEVEL_RANK: Annotated[
    dict[Level, int], "Bump levels ordered from smallest to largest"
] = {"patch": 1, "minor": 2, "major": 3}


_SUBJECT_RE: Annotated[re.Pattern[str], "A Conventional Commit subject"] = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9-]*)"
    r"(?:\((?P<scope>[^()\r\n]+)\))?"
    r"(?P<breaking>!)?: (?P<subject>\S.*)$"
)


_PR_RE: Annotated[
    re.Pattern[str], "The pull request suffix of a squash commit subject"
] = re.compile(r"\s*\([#!](?P<number>\d+)\)\s*$")


_BREAKING_RE: Annotated[
    re.Pattern[str], "A breaking-change footer in a commit body"
] = re.compile(r"^BREAKING[ -]CHANGE: ", re.MULTILINE)


_MERGE_RE: Annotated[
    re.Pattern[str], "A merge commit subject, which never asks for a release"
] = re.compile(r"^Merge (branch|pull request|remote-tracking branch|tag) ")


@dataclass(frozen=True)
class ParsedCommit:
    """
    A commit subject split into its Conventional Commit parts.

    :param type: Commit type in lower case, such as ``feat``.
    :param scope: Scope in parentheses, when present.
    :param breaking: True for a ``!`` marker or a ``BREAKING CHANGE:`` footer.
    :param subject: Description after the colon, without the pull request suffix.
    :param pull_request: Pull request number from a ``(#N)`` suffix, when present.
    :param sha: Commit hash, when the subject came from a commit.
    """

    type: str
    scope: str | None
    breaking: bool
    subject: str
    pull_request: int | None = None
    sha: str | None = None


@dataclass(frozen=True)
class ChangeCommit(Commit):
    """
    A change file, shaped like a commit for the bump rules and the changelog.

    :param sha: Always empty: a change file is not a commit.
    :param subject: The change as a Conventional Commit subject.
    :param body: Always empty.
    :param level: A bump level that replaces the one the subject gives, set by
        the file's ``bump``; ``none`` asks for no release.
    :param path: The change file, relative to the project root.
    """

    level: LevelName | None = None
    path: str = ""


@dataclass(frozen=True)
class BumpPlan:
    """
    The level a set of commits asks for and the reason per commit.

    :param level: The highest level found, or ``None`` when nothing is releasable.
    :param reasons: Each commit with the level it contributes.
    :param shift: Shift levels down one below 1.0.0.
    """

    level: Level | None
    reasons: tuple[tuple[Level | None, Commit], ...]
    shift: bool = True


def parse_subject(
    subject: str, body: str = "", sha: str | None = None
) -> ParsedCommit | None:
    """
    Parse a commit subject or pull request title.

    :param subject: First line of the message.
    :param body: Rest of the message, searched for a breaking-change footer.
    :param sha: Commit hash to carry along.
    :returns: The parsed parts, or ``None`` when the subject is not conventional.
    """
    match = _SUBJECT_RE.match(subject.strip())
    if match is None:
        return None
    text = match["subject"]
    number = pr_number(text)
    if number is not None:
        text = _PR_RE.sub("", text)
    return ParsedCommit(
        type=match["type"].lower(),
        scope=match["scope"].strip() if match["scope"] else None,
        breaking=bool(match["breaking"]) or bool(_BREAKING_RE.search(body)),
        subject=text.strip(),
        pull_request=number,
        sha=sha,
    )


def pr_number(subject: str) -> int | None:
    """
    Read the pull request number a squash commit subject ends with.

    :param subject: Commit subject, conventional or not.
    :returns: The number from a ``(#N)`` or ``(!N)`` suffix, or ``None``.
    """
    found = _PR_RE.search(subject)
    return int(found["number"]) if found else None


def level_of(
    parsed: ParsedCommit | None,
    subject: str = "",
    levels: Mapping[str, LevelName] | None = None,
) -> Level | None:
    """
    Decide the level one commit asks for.

    :param parsed: The parsed commit, or ``None`` for an unconventional subject.
    :param subject: The raw subject, used to skip merge commits.
    :param levels: Level per commit type from the ``levels`` setting; ``none``
        means no release.
    :returns: ``major``, ``minor``, ``patch`` or ``None`` for no release.
    """
    if parsed is None:
        return None if _MERGE_RE.match(subject) else "patch"
    if parsed.breaking:
        return "major"
    chosen = (levels or {}).get(parsed.type)
    if chosen is not None:
        return None if chosen == "none" else chosen
    if parsed.type == "feat":
        return "minor"
    if parsed.type in NO_RELEASE_TYPES:
        return None
    return "patch"


def plan_bump(
    commits: Sequence[Commit],
    levels: Mapping[str, LevelName] | None = None,
    *,
    shift: bool = True,
) -> BumpPlan:
    """
    Find the highest level a list of commits asks for.

    :param commits: Commits since the last release, and entries from change
        files.
    :param levels: Level per commit type from the ``levels`` setting.
    :param shift: Shift levels down one below 1.0.0.
    :returns: The level and the per-commit reasons.
    """
    reasons: list[tuple[Level | None, Commit]] = []
    best: Level | None = None
    for commit in commits:
        if isinstance(commit, ChangeCommit) and commit.level is not None:
            level = None if commit.level == "none" else commit.level
        else:
            level = level_of(
                parse_subject(commit.subject, commit.body), commit.subject, levels
            )
        reasons.append((level, commit))
        if level is not None and (best is None or LEVEL_RANK[level] > LEVEL_RANK[best]):
            best = level
    return BumpPlan(level=best, reasons=tuple(reasons), shift=shift)


def level_text(level: Level, current: Version | None, *, shift: bool = True) -> str:
    """
    Name a commit-derived level, noting the shift below 1.0.

    :param level: Level the commits ask for.
    :param current: Version the release starts from, if any.
    :param shift: Whether levels shift below 1.0.0.
    :returns: ``minor``, or ``minor, a patch below 1.0.0`` when it shifts.
    """
    if current is None or _shift(level, current, shift=shift) == level:
        return level
    return f"{level}, a {_shift(level, current, shift=shift)} below 1.0.0"


def next_version(
    current: Version | None,
    known: list[Version],
    plan: BumpPlan,
    *,
    fallback: Version,
    explicit: str | None = None,
    bump: str | None = None,
    pre: str | None = None,
) -> Version:
    """
    Choose the next release version.

    Overrides win in this order: an explicit version, an explicit level, then the
    commits. A pre-release numbers itself after the existing tags of its kind.

    :param current: The latest released version, or ``None`` before the first tag.
    :param known: Every version already tagged, used to number pre-releases.
    :param plan: What the commits ask for.
    :param fallback: First version of a repository with no tags.
    :param explicit: A version to release exactly, or a level name.
    :param bump: A level that replaces the one chosen from commits.
    :param pre: Make the result a pre-release of this kind.
    :returns: The version to release.
    :raises NothingToReleaseError: If no override is given and no commit is
        releasable.
    :raises ConfigError: If an override is neither a level nor a version.
    """
    if explicit and explicit not in LEVEL_RANK:
        target = Version.parse(explicit)
        if pre is None:
            return target
        target = target.release
    else:
        level_name = explicit or bump
        if level_name is not None and level_name not in LEVEL_RANK:
            raise ConfigError(
                f"not a bump level: {level_name!r}. Use major, minor or patch."
            )
        if current is None:
            target = fallback.release
        elif current.pre is not None and level_name is None:
            target = current.release
        elif level_name is not None and current.pre is not None:
            # A level after a pre-release counts from the last final release,
            # and never lands below the release the candidate is for.
            floor = current.release.sort_key()
            finals = [
                item for item in known if item.is_final and item.sort_key() < floor
            ]
            last = max(finals, key=Version.sort_key) if finals else None
            bumped = last.bump(level_name) if last else current.release
            target = bumped if bumped.sort_key() > floor else current.release
        elif level_name is not None:
            target = current.release.bump(level_name)
        elif plan.level is None:
            raise NothingToReleaseError(
                f"Nothing to release since {current.semver()}: no commit since "
                "is a feat, a fix or another releasable type."
            )
        else:
            target = current.bump(_shift(plan.level, current, shift=plan.shift))
    if pre is None:
        return target
    numbers = [
        version.pre[1]
        for version in known
        if version.pre is not None
        and version.dev is None
        and version.pre[0] == pre
        and version.release == target
    ]
    return replace(target, pre=(pre, max(numbers, default=0) + 1))


def _shift(level: Level, current: Version, *, shift: bool = True) -> Level:
    # Shift a commit-derived level down by one for a version below 1.0.
    if current.major > 0 or not shift:
        return level
    return "minor" if level == "major" else "patch"
