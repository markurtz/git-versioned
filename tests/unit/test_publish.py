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


"""Unit tests for publishing to registries and the API check before a release."""

from __future__ import annotations

import dataclasses
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from gitversioned import publish as publish_module
from gitversioned.config import Config
from gitversioned.errors import CheckFailedError, EnvironmentProblemError
from gitversioned.publish import Published, publish, registries, semver_breaks

PUBLIC = '[project]\nname = "demo"\nversion = "1.0.0"\n'
PRIVATE = PUBLIC + 'classifiers = ["Private :: Do Not Upload"]\n'


def add_tool(folder: Path, name: str, script: str) -> None:
    """Put an executable Python script on a folder that is on PATH."""
    path = folder / name
    path.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder that is the whole PATH, with a log of every tool call."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setenv("TOOL_LOG", str(tmp_path / "calls.log"))
    return folder


RECORD = (
    "import os, sys\n"
    "with open(os.environ['TOOL_LOG'], 'a') as log:\n"
    "    log.write(' '.join([os.path.basename(sys.argv[0]), *sys.argv[1:]]) + '\\n')\n"
)
BUILD = RECORD + (
    "if sys.argv[1] == 'build':\n"
    "    os.makedirs('dist', exist_ok=True)\n"
    "    open('dist/demo-1.0.0.tar.gz', 'w').close()\n"
    "    open('dist/demo-1.0.0-py3-none-any.whl', 'w').close()\n"
)


def calls(tmp_path: Path) -> list[str]:
    """Read the log of tool calls."""
    log = tmp_path / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []


class TestPublished:
    """What a publish ran."""

    @pytest.fixture(
        params=[
            {},
            {"commands": ["npm publish"], "files": [Path("a.whl")], "dry_run": True},
        ]
    )
    def valid_instances(
        self, request: pytest.FixtureRequest
    ) -> tuple[Published, dict[str, Any]]:
        """An empty result and a filled one."""
        return Published(**request.param), request.param

    @pytest.mark.smoke
    def test_class_signatures(self) -> None:
        """A dataclass of commands, files and the dry-run flag."""
        assert [item.name for item in dataclasses.fields(Published)] == [
            "commands",
            "files",
            "dry_run",
        ]

    @pytest.mark.smoke
    def test_initialization(
        self, valid_instances: tuple[Published, dict[str, Any]]
    ) -> None:
        """Arguments land on the fields; every one has an empty default."""
        published, arguments = valid_instances
        assert dataclasses.asdict(published) == {
            "commands": [],
            "files": [],
            "dry_run": False,
            **arguments,
        }
        assert Published().commands is not Published().commands


class TestRegistries:
    """Which registries a release publishes to."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("files", "expected"),
        [
            ({}, []),
            ({"pyproject.toml": PUBLIC}, ["pypi"]),
            ({"pyproject.toml": PRIVATE}, []),
            ({"pyproject.toml": "[tool.ruff]\n"}, []),
            ({"pyproject.toml": "broken ["}, []),
            ({"Cargo.toml": "[package]\n"}, ["crates"]),
            ({"package.json": '{"name": "demo"}'}, ["npm"]),
            ({"package.json": '{"private": true}'}, []),
            ({"package.json": '{"private": true, "workspaces": ["a"]}'}, ["npm"]),
            ({"package.json": "[1]"}, []),
            ({"package.json": "{broken"}, []),
            (
                {
                    "package.json": "{}",
                    "Cargo.toml": "[package]\n",
                    "pyproject.toml": PUBLIC,
                },
                ["pypi", "crates", "npm"],
            ),
        ],
    )
    def test_invocation(
        self, tmp_path: Path, files: dict[str, str], expected: list[str]
    ) -> None:
        """Public manifests at the release's folder name the registries."""
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding="utf-8")
        assert registries(Config(root=tmp_path)) == expected

    @pytest.mark.sanity
    def test_setting_and_packages(self, tmp_path: Path) -> None:
        """The setting wins over manifests, and a package is read from its folder."""
        (tmp_path / "pyproject.toml").write_text(PUBLIC, encoding="utf-8")
        core = tmp_path / "core"
        core.mkdir()
        (core / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
        packages = {"core": {"path": "core", "tag": "core-v{version}"}}
        config = Config(root=tmp_path, packages=packages)
        assert registries(config) == ["pypi"]
        assert registries(config, "core") == ["crates"]
        chosen = Config(root=tmp_path, packages=packages, publish=["npm"])
        assert registries(chosen, "core") == ["npm"]
        assert registries(Config(root=tmp_path, publish=[])) == []


class TestPublish:
    """Building and uploading a release."""

    @pytest.mark.smoke
    def test_invocation(self, tmp_path: Path, tools: Path) -> None:
        """Each registry's tool runs, PyPI last, and the built files are returned."""
        for name in ("cargo", "npm"):
            add_tool(tools, name, RECORD)
        add_tool(tools, "uv", BUILD)
        (tmp_path / "pyproject.toml").write_text(PUBLIC, encoding="utf-8")
        (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
        (tmp_path / "package.json").write_text(
            '{"workspaces": ["packages/*"]}', encoding="utf-8"
        )
        stale = tmp_path / "dist" / "demo-0.9.0.tar.gz"
        stale.parent.mkdir()
        stale.write_text("", encoding="utf-8")
        done = publish(Config(root=tmp_path), prerelease=True)
        expected = [
            "cargo publish --workspace --locked",
            "npm publish --workspaces --include-workspace-root --tag next",
            "uv build --out-dir dist",
            "uv publish dist/demo-1.0.0-py3-none-any.whl dist/demo-1.0.0.tar.gz",
        ]
        assert done.commands == expected
        assert calls(tmp_path) == expected
        assert [path.name for path in done.files] == [
            "demo-1.0.0-py3-none-any.whl",
            "demo-1.0.0.tar.gz",
        ]
        assert done.dry_run is False
        assert not stale.exists()

    @pytest.mark.sanity
    def test_dry_run(self, tmp_path: Path, tools: Path) -> None:
        """A dry run passes each tool's own dry-run flag."""
        for name in ("cargo", "npm"):
            add_tool(tools, name, RECORD)
        add_tool(tools, "uv", BUILD)
        (tmp_path / "package.json").write_text(
            '{"private": true, "workspaces": ["a"]}', encoding="utf-8"
        )
        config = Config(root=tmp_path, publish=["pypi", "crates", "npm"])
        done = publish(config, dry_run=True)
        assert done.dry_run is True
        assert done.commands == [
            "cargo publish --workspace --locked --dry-run",
            "npm publish --workspaces --dry-run",
            "uv build --out-dir dist",
            (
                "uv publish --dry-run dist/demo-1.0.0-py3-none-any.whl "
                "dist/demo-1.0.0.tar.gz"
            ),
        ]

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("dry_run", "upload"),
        [
            (False, "python -m twine upload dist/demo-1.0.0.tar.gz"),
            (True, "python -m twine check dist/demo-1.0.0.tar.gz"),
        ],
    )
    def test_without_uv(
        self,
        tmp_path: Path,
        tools: Path,
        monkeypatch: pytest.MonkeyPatch,
        dry_run: bool,
        upload: str,
    ) -> None:
        """Without uv, build and twine run through the current interpreter."""
        ran: list[list[str]] = []

        def fake_run(command: list[str], cwd: Path, **_options: Any) -> Any:
            ran.append(command)
            if "build" in command:
                (cwd / "dist").mkdir(exist_ok=True)
                (cwd / "dist" / "demo-1.0.0.tar.gz").write_text("", encoding="utf-8")
            return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        monkeypatch.setattr(publish_module.environment, "run", fake_run)
        config = Config(root=tmp_path, publish=["pypi"])
        done = publish(config, dry_run=dry_run)
        assert done.commands == ["python -m build --outdir dist", upload]
        assert ran[0][0] == sys.executable

    @pytest.mark.sanity
    def test_invalid(self, tmp_path: Path, tools: Path) -> None:
        """Nothing to publish, a missing tool and a failing tool are reported."""
        with pytest.raises(CheckFailedError, match="nothing to publish"):
            publish(Config(root=tmp_path))
        config = Config(root=tmp_path, publish=["crates"])
        with pytest.raises(EnvironmentProblemError, match="needs `cargo` on PATH"):
            publish(config)
        add_tool(tools, "cargo", "import sys\nsys.exit('error: no token found')\n")
        with pytest.raises(
            CheckFailedError, match=r"`cargo publish .*` failed \(1\): error: no token"
        ):
            publish(config)


class TestSemverBreaks:
    """Running cargo semver-checks against a release tag."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("script", "expected"),
        [
            ("print('no semver update required')\n", False),
            (
                (
                    "import sys\nprint('Summary semver requires new major version')\n"
                    "sys.exit(1)\n"
                ),
                True,
            ),
        ],
    )
    def test_invocation(
        self, tmp_path: Path, tools: Path, script: str, expected: bool
    ) -> None:
        """A failing check that asks for a major version means a break."""
        (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
        add_tool(tools, "cargo", RECORD + script)
        assert semver_breaks(Config(root=tmp_path), "v1.0.0") is expected
        assert calls(tmp_path) == [
            "cargo semver-checks --workspace --baseline-rev v1.0.0"
        ]

    @pytest.mark.sanity
    def test_without_a_crate(self, tmp_path: Path, tools: Path) -> None:
        """A project without a Cargo manifest is never checked."""
        assert semver_breaks(Config(root=tmp_path), "v1.0.0") is False

    @pytest.mark.sanity
    @pytest.mark.parametrize(
        ("script", "error", "message"),
        [
            (None, EnvironmentProblemError, "needs `cargo` on PATH"),
            (
                "import sys\nsys.exit('error: no such command: `semver-checks`')\n",
                EnvironmentProblemError,
                "cargo install cargo-semver-checks",
            ),
            (
                "import sys\nsys.exit('error: could not compile `demo`')\n",
                CheckFailedError,
                "cargo semver-checks failed: error: could not compile",
            ),
        ],
    )
    def test_invalid(
        self,
        tmp_path: Path,
        tools: Path,
        script: str | None,
        error: type[Exception],
        message: str,
    ) -> None:
        """A missing tool or subcommand, or a failure of another kind, is reported."""
        (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
        if script is not None:
            add_tool(tools, "cargo", script)
        with pytest.raises(error, match=message):
            semver_breaks(Config(root=tmp_path), "v1.0.0")
