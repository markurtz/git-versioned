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


"""Unit tests for Conventional Commit parsing and the bump rules."""

from __future__ import annotations

import dataclasses

import pytest

from gitversioned import commits
from gitversioned.commits import (
    BumpPlan,
    ChangeCommit,
    ParsedCommit,
    level_of,
    level_text,
    next_version,
    parse_subject,
    plan_bump,
    pr_number,
)
from gitversioned.errors import ConfigError, NothingToReleaseError
from gitversioned.git import Commit
from gitversioned.model import Version

FALLBACK = Version.parse("0.1.0")


def plan_for(*subjects: str) -> BumpPlan:
    """Plan a bump from commit subjects."""
    return plan_bump(
        [Commit(str(index), subject) for index, subject in enumerate(subjects)]
    )


@pytest.mark.smoke
def test_generated_subjects() -> None:
    """Merge and revert subjects are the ones git writes itself."""
    assert commits.GENERATED_SUBJECTS == ("Merge ", 'Revert "')


@pytest.mark.smoke
def test_autosquash_subjects() -> None:
    """The three prefixes a later rebase folds away."""
    assert commits.AUTOSQUASH_SUBJECTS == ("fixup! ", "squash! ", "amend! ")


@pytest.mark.smoke
def test_no_release_types() -> None:
    """Maintenance types alone do not justify a release."""
    assert {"chore", "ci", "test", "release"} <= commits.NO_RELEASE_TYPES
    assert "fix" not in commits.NO_RELEASE_TYPES


@pytest.mark.smoke
def test_level_rank() -> None:
    """Levels order from patch up to major."""
    assert sorted(commits.LEVEL_RANK, key=commits.LEVEL_RANK.__getitem__) == [
        "patch",
        "minor",
        "major",
    ]


class TestParsedCommit:
    """A subject split into its parts."""

    @pytest.fixture(
        params=[
            {"type": "feat", "scope": None, "breaking": False, "subject": "add"},
            {
                "type": "fix",
                "scope": "cli",
                "breaking": True,
                "subject": "drop",
                "pull_request": 12,
                "sha": "abc",
            },
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[ParsedCommit, dict]:
        """A minimal and a complete parsed commit."""
        return ParsedCommit(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass with the six documented fields."""
        assert [item.name for item in dataclasses.fields(ParsedCommit)] == [
            "type",
            "scope",
            "breaking",
            "subject",
            "pull_request",
            "sha",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[ParsedCommit, dict]) -> None:
        """Arguments land on the fields; number and hash default to None."""
        parsed, arguments = valid_instances
        assert dataclasses.asdict(parsed) == {
            "pull_request": None,
            "sha": None,
            **arguments,
        }

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Type, scope, breaking and subject are required."""
        with pytest.raises(TypeError):
            ParsedCommit(type="feat")  # ty: ignore[missing-argument]


class TestChangeCommit:
    """A change file shaped like a commit."""

    @pytest.fixture(
        params=[
            {"sha": "", "subject": "feat: add"},
            {"sha": "", "subject": "fix: mend", "level": "none", "path": ".changes/a"},
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[ChangeCommit, dict]:
        """Change commits with and without their own level."""
        return ChangeCommit(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A commit with a level and a path added."""
        assert issubclass(ChangeCommit, Commit)
        assert [item.name for item in dataclasses.fields(ChangeCommit)] == [
            "sha",
            "subject",
            "body",
            "level",
            "path",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[ChangeCommit, dict]) -> None:
        """Arguments land on the fields; level and path have empty defaults."""
        change, arguments = valid_instances
        assert change.subject == arguments["subject"]
        assert change.level == arguments.get("level")
        assert change.path == arguments.get("path", "")

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """The commit's own required fields stay required."""
        with pytest.raises(TypeError):
            ChangeCommit(level="minor")  # ty: ignore[missing-argument]


class TestBumpPlan:
    """The level a set of commits asks for."""

    @pytest.fixture(
        params=[
            {"level": None, "reasons": ()},
            {
                "level": "minor",
                "reasons": (("minor", Commit("abc", "feat: add")),),
                "shift": False,
            },
        ]
    )
    def valid_instances(self, request: pytest.FixtureRequest) -> tuple[BumpPlan, dict]:
        """An empty plan and one with a reason."""
        return BumpPlan(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A frozen dataclass of level, reasons and the shift flag."""
        assert [item.name for item in dataclasses.fields(BumpPlan)] == [
            "level",
            "reasons",
            "shift",
        ]

    @pytest.mark.smoke
    def test_initialization(self, valid_instances: tuple[BumpPlan, dict]) -> None:
        """Arguments land on the fields; shifting is on by default."""
        plan, arguments = valid_instances
        assert plan.level == arguments["level"]
        assert plan.reasons == arguments["reasons"]
        assert plan.shift is arguments.get("shift", True)

    @pytest.mark.sanity
    def test_invalid_initialization_missing(self) -> None:
        """Level and reasons are required."""
        with pytest.raises(TypeError):
            BumpPlan()  # ty: ignore[missing-argument]


class TestParseSubject:
    """Conventional Commit subjects split into their parts."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("subject", "body", "expected"),
        [
            (
                "feat(cli)!: drop the old commands (#12)",
                "",
                ("feat", "cli", True, "drop the old commands", 12),
            ),
            ("FIX: handle tabs", "", ("fix", None, False, "handle tabs", None)),
            (
                "fix: tighten parsing",
                "body\n\nBREAKING CHANGE: stricter",
                ("fix", None, True, "tighten parsing", None),
            ),
            ("docs(api): add page (!7)", "", ("docs", "api", False, "add page", 7)),
        ],
    )
    def test_invocation(
        self, subject: str, body: str, expected: tuple[object, ...]
    ) -> None:
        """Type, scope, breaking marker, subject and pull request are read."""
        parsed = parse_subject(subject, body, sha="abc")
        assert parsed is not None
        assert (
            parsed.type,
            parsed.scope,
            parsed.breaking,
            parsed.subject,
            parsed.pull_request,
        ) == expected
        assert parsed.sha == "abc"

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "subject", ["added a thing", "feat add", "feat:missing space", ": empty", ""]
    )
    def test_invalid(self, subject: str) -> None:
        """Subjects without the type and colon form do not parse."""
        assert parse_subject(subject) is None


class TestPrNumber:
    """The pull request number a squash commit subject ends with."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("subject", "expected"),
        [("feat(cli): add explain (#41)", 41), ("Add explain (!7) ", 7)],
    )
    def test_invocation(self, subject: str, expected: int) -> None:
        """A suffix counts on conventional and plain subjects alike."""
        assert pr_number(subject) == expected

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        "subject", ["fix: handle (#3) in the middle", "docs: no suffix", "(#x)", ""]
    )
    def test_invalid(self, subject: str) -> None:
        """Anything but a numeric suffix gives None."""
        assert pr_number(subject) is None


class TestLevelOf:
    """The level one commit asks for."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("subject", "level"),
        [
            ("feat: a", "minor"),
            ("fix: a", "patch"),
            ("docs: a", "patch"),
            ("refactor!: a", "major"),
            ("chore: a", None),
            ("ci: a", None),
            ("test: a", None),
            ("release: v1.0.0", None),
            ("chore!: drop python 3.9", "major"),
            ("Merge branch 'x' into main", None),
            ("plain message", "patch"),
        ],
    )
    def test_invocation(self, subject: str, level: str | None) -> None:
        """Each kind of commit maps to its level."""
        assert level_of(parse_subject(subject), subject) == level

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("subject", "level"),
        [
            ("docs: a", None),
            ("chore: a", "patch"),
            ("feat: a", "major"),
            ("fix: a", "patch"),
            ("docs!: a", "major"),
        ],
    )
    def test_levels_setting(self, subject: str, level: str | None) -> None:
        """The levels setting replaces a type's level, but never a breaking one."""
        levels = {"docs": "none", "chore": "patch", "feat": "major"}
        assert level_of(parse_subject(subject), subject, levels) == level  # ty: ignore[invalid-argument-type]


class TestPlanBump:
    """The highest level among commits."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("subjects", "level"),
        [
            (("fix: a", "feat: b", "chore: c"), "minor"),
            (("chore: a", "ci: b"), None),
            (("fix: a", "fix!: b", "feat: c"), "major"),
            ((), None),
        ],
    )
    def test_invocation(self, subjects: tuple[str, ...], level: str | None) -> None:
        """The plan carries the highest level and one reason per commit."""
        plan = plan_for(*subjects)
        assert plan.level == level
        assert [commit.subject for _level, commit in plan.reasons] == list(subjects)
        assert plan.shift is True

    @pytest.mark.sanity
    def test_change_files(self) -> None:
        """A change file's own level replaces the one its subject gives."""
        plan = plan_bump(
            [
                ChangeCommit("", "feat: quiet", level="none"),
                ChangeCommit("", "docs: loud", level="major"),
                ChangeCommit("", "fix: plain"),
            ],
            shift=False,
        )
        assert [level for level, _commit in plan.reasons] == [None, "major", "patch"]
        assert plan.level == "major"
        assert plan.shift is False

    @pytest.mark.sanity
    def test_levels_setting(self) -> None:
        """The levels setting reaches every commit."""
        plan = plan_bump([Commit("abc", "docs: a")], {"docs": "none"})
        assert plan.level is None


class TestLevelText:
    """Naming a level, with the shift below 1.0."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("level", "current", "shift", "expected"),
        [
            ("minor", "1.2.0", True, "minor"),
            ("minor", None, True, "minor"),
            ("major", "0.4.0", True, "major, a minor below 1.0.0"),
            ("minor", "0.4.0", True, "minor, a patch below 1.0.0"),
            ("patch", "0.4.0", True, "patch"),
            ("major", "0.4.0", False, "major"),
        ],
    )
    def test_invocation(
        self, level: str, current: str | None, shift: bool, expected: str
    ) -> None:
        """The shift is spelled out only when it changes the level."""
        version = Version.parse(current) if current else None
        assert level_text(level, version, shift=shift) == expected  # ty: ignore[invalid-argument-type]


class TestNextVersion:
    """Choosing the next release."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("current", "subject", "expected"),
        [
            ("1.2.0", "feat: a", "1.3.0"),
            ("1.2.0", "fix: a", "1.2.1"),
            ("1.2.0", "feat!: a", "2.0.0"),
            ("0.4.0", "feat!: a", "0.5.0"),
            ("0.4.0", "feat: a", "0.4.1"),
            (None, "feat: a", "0.1.0"),
        ],
    )
    def test_invocation(self, current: str | None, subject: str, expected: str) -> None:
        """Commits pick the level, shifted down by one below 1.0."""
        version = Version.parse(current) if current else None
        found = next_version(version, [], plan_for(subject), fallback=FALLBACK)
        assert found.pep440() == expected

    @pytest.mark.sanity
    def test_overrides(self) -> None:
        """An explicit version wins, then an explicit level, then the commits."""
        current = Version.parse("0.4.0")
        plan = plan_for("fix: a")
        assert next_version(
            current, [], plan, fallback=FALLBACK, explicit="3.1.4"
        ) == Version(3, 1, 4)
        assert next_version(
            current, [], plan, fallback=FALLBACK, explicit="minor"
        ) == Version(0, 5, 0)
        assert next_version(
            current, [], plan, fallback=FALLBACK, bump="major"
        ) == Version(1, 0, 0)
        assert next_version(
            current, [], plan, fallback=FALLBACK, explicit="2.0.0rc4", pre="beta"
        ) == Version(2, 0, 0, pre=("beta", 1))

    @pytest.mark.sanity
    def test_unshifted(self) -> None:
        """With shifting off, levels below 1.0 are taken as they are."""
        plan = plan_bump([Commit("abc", "feat!: a")], shift=False)
        found = next_version(Version.parse("0.4.0"), [], plan, fallback=FALLBACK)
        assert found == Version(1, 0, 0)

    @pytest.mark.sanity
    def test_invalid(self) -> None:
        """Maintenance commits release nothing, and a bad level is a usage error."""
        current = Version.parse("1.0.0")
        with pytest.raises(NothingToReleaseError, match=r"since 1\.0\.0"):
            next_version(current, [], plan_for("chore: a"), fallback=FALLBACK)
        with pytest.raises(ConfigError, match="not a bump level"):
            next_version(current, [], plan_for(), fallback=FALLBACK, bump="huge")
        with pytest.raises(ConfigError, match="not a version"):
            next_version(current, [], plan_for(), fallback=FALLBACK, explicit="soon")

    @pytest.mark.regression
    @pytest.mark.parametrize(
        ("pre", "expected"),
        [("rc", "1.3.0rc3"), ("beta", "1.3.0b2"), ("alpha", "1.3.0a1")],
    )
    def test_pre_release_numbering(self, pre: str, expected: str) -> None:
        """Pre-releases number themselves after existing tags of the same kind."""
        known = [
            Version.parse(text)
            for text in ("1.2.0", "1.3.0rc1", "1.3.0rc2", "1.3.0b1", "1.3.0rc9.dev1")
        ]
        found = next_version(
            Version.parse("1.2.0"),
            known,
            plan_for("feat: a"),
            fallback=FALLBACK,
            pre=pre,
        )
        assert found.pep440() == expected

    @pytest.mark.regression
    def test_after_a_candidate(self) -> None:
        """After a candidate the next final is the release it belongs to."""
        current = Version.parse("1.3.0rc2")
        known = [Version.parse("1.2.0"), Version.parse("1.3.0rc1"), current]
        plan = plan_for("fix: a")
        assert next_version(current, known, plan, fallback=FALLBACK) == Version(1, 3, 0)
        assert next_version(
            current, known, plan, fallback=FALLBACK, pre="rc"
        ) == Version(1, 3, 0, pre=("rc", 3))
        assert next_version(
            current, known, plan, fallback=FALLBACK, bump="patch"
        ) == Version(1, 3, 0)
        assert next_version(
            current, known, plan, fallback=FALLBACK, bump="major"
        ) == Version(2, 0, 0)
        assert next_version(
            current, [current], plan, fallback=FALLBACK, bump="major"
        ) == Version(1, 3, 0)
