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


"""Unit tests for the logging setup."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from loguru import logger

from gitversioned import logging as gv_logging
from gitversioned.logging import configure_build_logging, configure_logging


@pytest.fixture(autouse=True)
def restore_logger(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Leave loguru without handlers and gitversioned silent after each test."""
    monkeypatch.setattr(gv_logging, "_build_handler", [])
    yield
    logger.remove()
    logger.disable("gitversioned")


def emit() -> None:
    """Log one message at each level under the gitversioned name."""
    bound = logger.patch(lambda record: record.update(name="gitversioned.demo"))
    bound.debug("debug line")
    bound.info("info line")
    bound.warning("warning line")
    bound.error("error line")


class TestConfigureLogging:
    """The command line's logging."""

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        ("verbosity", "shown"),
        [
            (-1, ["error"]),
            (0, ["warning", "error"]),
            (1, ["info", "warning", "error"]),
            (2, ["debug", "info", "warning", "error"]),
        ],
    )
    def test_invocation(
        self, capsys: pytest.CaptureFixture[str], verbosity: int, shown: list[str]
    ) -> None:
        """Each verbosity shows its level and everything more severe."""
        configure_logging(verbosity)
        emit()
        lines = capsys.readouterr().err.splitlines()
        assert [line.split()[1] for line in lines] == shown
        assert lines[-1] == "ERROR   error line"

    @pytest.mark.sanity
    @pytest.mark.parametrize(("verbosity", "count"), [(-7, 1), (9, 4)])
    def test_out_of_range(
        self, capsys: pytest.CaptureFixture[str], verbosity: int, count: int
    ) -> None:
        """A verbosity outside the range is clamped to its nearest end."""
        configure_logging(verbosity)
        emit()
        assert len(capsys.readouterr().err.splitlines()) == count


class TestConfigureBuildLogging:
    """The build plugins' logging."""

    @pytest.mark.smoke
    def test_invocation(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A build shows warnings and errors from gitversioned only."""
        logger.remove()
        configure_build_logging()
        emit()
        logger.warning("from another library")
        lines = capsys.readouterr().err.splitlines()
        assert lines == ["WARNING warning line", "ERROR   error line"]

    @pytest.mark.regression
    def test_once_per_process(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A second call adds no second handler, so nothing prints twice."""
        logger.remove()
        configure_build_logging()
        configure_build_logging()
        emit()
        assert len(capsys.readouterr().err.splitlines()) == 2
