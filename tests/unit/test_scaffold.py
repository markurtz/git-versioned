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


"""Unit tests for the one-time setup that init performs."""

from __future__ import annotations

from pathlib import Path

import pytest

from gitversioned import scaffold as scaffold_module
from gitversioned.config import Config
from gitversioned.git import read_archive
from gitversioned.scaffold import scaffold

HATCH = (
    '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n\n'
    '[project]\nname = "demo"\ndynamic = ["version"]'
)


@pytest.mark.smoke
def test_archive_template() -> None:
    """The template is unexpanded, so it reads as no archive until git fills it."""
    assert "$Format:%H$" in scaffold_module.ARCHIVE_TEMPLATE
    assert scaffold_module.ARCHIVE_TEMPLATE.endswith("\n")


class TestScaffold:
    """Setting a project up."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path) -> None:
        """The archive file, its attribute and the Hatchling tables are added once."""
        (tmp_path / "pyproject.toml").write_text(HATCH, encoding="utf-8")
        (tmp_path / ".gitattributes").write_text("*.png binary", encoding="utf-8")
        config = Config(root=tmp_path)
        assert scaffold(config) == [
            ("wrote", ".git_archival.txt", ""),
            ("edit", ".gitattributes", "+ .git_archival.txt  export-subst"),
            (
                "edit",
                "pyproject.toml",
                '+ [tool.hatch.version] source = "gitversioned"',
            ),
            ("edit", "pyproject.toml", "+ [tool.hatch.build.hooks.gitversioned]"),
            (
                "todo",
                "pyproject.toml",
                'add "gitversioned>=0.4" to [build-system] requires',
            ),
        ]
        assert read_archive(tmp_path) is None
        assert (tmp_path / ".gitattributes").read_text(encoding="utf-8") == (
            "*.png binary\n.git_archival.txt  export-subst\n"
        )
        assert (tmp_path / "pyproject.toml").read_text(encoding="utf-8") == (
            HATCH + '\n\n[tool.hatch.version]\nsource = "gitversioned"\n'
            "\n[tool.hatch.build.hooks.gitversioned]\n"
        )
        assert scaffold(config) == [
            ("ok", ".git_archival.txt", "already present"),
            ("ok", ".gitattributes", "already marks the archive file"),
            (
                "todo",
                "pyproject.toml",
                'add "gitversioned>=0.4" to [build-system] requires',
            ),
        ]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (None, []),
            (
                HATCH.replace('"hatchling"]', '"hatchling", "gitversioned>=0.4"]'),
                ["edit", "edit"],
            ),
            (
                '[build-system]\nrequires = ["setuptools", "gitversioned"]\n',
                [],
            ),
            ('[build-system]\nrequires = ["setuptools"]\n', ["todo"]),
            ("not toml [", ["todo"]),
        ],
        ids=["no-pyproject", "hatch-opted-in", "setuptools-opted-in", "todo", "broken"],
    )
    def test_pyproject(
        self, tmp_path: Path, text: str | None, expected: list[str]
    ) -> None:
        """Only a Hatchling project is edited; a missing requirement is left to do."""
        if text is not None:
            (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
        actions = scaffold(Config(root=tmp_path))
        assert [
            action for action, path, _detail in actions if path == "pyproject.toml"
        ] == expected
