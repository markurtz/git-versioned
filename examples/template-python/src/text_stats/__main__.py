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

"""Command line entry point: ``text-stats --version`` or ``text-stats FILE``."""

import sys
from pathlib import Path

from text_stats import __version__, count


def main() -> None:
    """Print the version, or the counts for one file."""
    if sys.argv[1:] == ["--version"]:
        print(f"text-stats {__version__}")
        return
    words, lines = count(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(f"{words} words, {lines} lines")


if __name__ == "__main__":
    main()
