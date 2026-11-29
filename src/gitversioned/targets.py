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
The files gitversioned stamps: discovery, scoped edits and the generated module.

Every target except the generated ``version.py`` is changed by replacing only the
version value in place. Discovery finds the usual manifests; listed targets add
files it cannot know about.

Example:
::
    from gitversioned.config import load_config
    from gitversioned.resolve import resolve
    from gitversioned.targets import stamp

    config = load_config()
    for change in stamp(config, resolve(config), dry_run=True):
        print(change.path, change.new)
"""

from __future__ import annotations

import dataclasses
import difflib
import fnmatch
import re
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from loguru import logger

from gitversioned import environment, git, locators
from gitversioned.compat import tomllib
from gitversioned.config import Config, TargetConfig
from gitversioned.editors import json_span, read_exact, toml_span, write_exact
from gitversioned.errors import ConfigError
from gitversioned.locators import Locator
from gitversioned.model import Standard

if TYPE_CHECKING:
    from gitversioned.resolve import Resolved
__all__ = [
    "PRIVATE_CLASSIFIER",
    "Stamped",
    "Target",
    "all_targets",
    "discover",
    "module_version",
    "only_version_changed",
    "python_module",
    "render_version_module",
    "requires_gitversioned",
    "stamp",
]

PRIVATE_CLASSIFIER: Annotated[
    str, "Trove classifier of a Python project that is never uploaded"
] = "Private :: Do Not Upload"


_REQUIREMENT: Annotated[re.Pattern[str], "A requirement on gitversioned"] = re.compile(
    r"^gitversioned\b"
)


_MODULE_VERSION: Annotated[
    re.Pattern[str], "The version assignment of a generated module"
] = re.compile(
    r"""(?m)^__version__\s*=\s*(?:version\s*=\s*)?["'](?P<version>[^"']+)["']"""
)


_SKIP_DIRS: Annotated[frozenset[str], "Folder names discovery never looks inside"] = (
    frozenset(
        {
            "node_modules",
            "target",
            ".venv",
            "venv",
            "dist",
            "build",
            ".git",
            "site",
            "examples",
            "tests",
            "test",
            "testdata",
            "fixtures",
            "vendor",
            "third_party",
        }
    )
)


@dataclass
class Target:
    """
    A file that carries the version.

    :param path: Absolute path of the file.
    :param kind: Handler name such as ``cargo``, ``npm`` or ``python``.
    :param standard: Spelling the file expects.
    :param commit: Whether the release pull request commits the file.
    :param locate: Finds the values to replace in the file's text.
    :param generated: True when the whole file is written from the template.
    """

    path: Path
    kind: str
    standard: Standard
    commit: bool
    locate: Locator = field(default=locators.nothing, repr=False)
    generated: bool = False

    def current(self, text: str) -> str | None:
        """
        Read the version the file holds now.

        :param text: File content.
        :returns: The first version value found, or ``None``.
        """
        for span in self.locate(text):
            if span.kind == "version" and not span.insert:
                return text[span.start : span.end]
        return None

    def apply(self, text: str, values: dict[str, str]) -> str:
        """
        Replace each located value, leaving the rest of the text untouched.

        :param text: File content.
        :param values: Replacement per span kind.
        :returns: The new content.
        """
        edits: dict[tuple[int, int], str] = {}
        added: set[tuple[int, int]] = set()
        for span in self.locate(text):
            new = values.get(span.kind)
            if new is None:
                continue
            where = (span.start, span.end)
            if span.insert:
                # Keys added at one place stack up, the last located one first.
                name = "date-released" if span.kind == "date" else span.kind
                edits[where] = f'{name}: "{new}"\n' + edits.get(where, "")
                added.add(where)
            elif span.kind == "req":
                operator = re.match(r"^[\^~=<>\s]*", text[span.start : span.end])
                edits[where] = (operator.group(0) if operator else "") + new
            else:
                edits[where] = new
        for (start, end), new in sorted(edits.items(), reverse=True):
            head = text[:start]
            lead = "\n" if (start, end) in added and head[-1:] not in ("", "\n") else ""
            text = head + lead + new + text[end:]
        return text


@dataclass(frozen=True)
class Stamped:
    """
    The result of stamping one target.

    :param path: Path relative to the project root.
    :param old: Version the file held, when it had one.
    :param new: Version written.
    :param diff: Unified diff of the edit; empty when nothing changed.
    :param commit: Whether the release pull request commits the file.
    :param written: True when the file was changed on disk.
    """

    path: str
    old: str | None
    new: str
    diff: str
    commit: bool
    written: bool


def python_module(pyproject: Path) -> Path | None:
    """Return where the generated ``version.py`` goes for a dynamic project."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project", {})
    backend = str(data.get("build-system", {}).get("build-backend", ""))
    if not (backend.startswith("gitversioned") or requires_gitversioned(data)):
        return None
    if "version" not in project.get("dynamic", []) or not project.get("name"):
        return None
    package = re.sub(r"[-.]+", "_", str(project["name"])).lower()
    for base in (
        pyproject.parent / "src",
        pyproject.parent,
        pyproject.parent / "python",
    ):
        if (base / package).is_dir():
            return base / package / "version.py"
    return None


def requires_gitversioned(pyproject: dict[str, Any]) -> bool:
    """
    Tell whether a project lists gitversioned as a build requirement.

    :param pyproject: The parsed ``pyproject.toml``.
    :returns: True when ``build-system.requires`` names gitversioned.
    """
    requires = pyproject.get("build-system", {}).get("requires", [])
    return any(_REQUIREMENT.match(str(item).strip()) for item in requires)


def module_version(text: str) -> str | None:
    """
    Read the version out of a generated ``version.py``.

    :param text: The module's source.
    :returns: The value of ``__version__``, or ``None``.
    """
    match = _MODULE_VERSION.search(text)
    return match["version"] if match else None


def discover(config: Config, *, package: str | None = None) -> list[Target]:
    """
    Find every target of the project or of one package.

    Folders of packages that carry their own tag are left out of the repository's
    targets, and are the only folders searched when that package is asked for.

    :param config: The loaded configuration.
    :param package: Name of a package from ``[packages]`` to limit the search to.
    :returns: The targets, discovered ones first, listed ones after.
    :raises ConfigError: If the package is unknown or a listed target is invalid.
    """
    base, excluded = _search_scope(config, package)
    paths = [
        path for path in _candidates(config, base) if _within(path, base, excluded)
    ]
    targets = _discovered(paths, base)
    for entry in config.targets:
        listed = _listed(config, entry)
        if not _within(listed.path, base, excluded):
            continue
        targets = [
            item for item in targets if item.path.resolve() != listed.path.resolve()
        ]
        targets.append(listed)
    return targets


def render_version_module(resolved: Resolved, config: Config | None = None) -> str:
    """
    Render the generated ``version.py`` for a resolved version.

    The module carries the version and git metadata only, so two builds of the
    same commit produce the same file. With ``module_template`` set, that file
    is a ``string.Template`` filled with ``$version``, ``$version_semver``,
    ``$version_tuple``, ``$major``, ``$minor``, ``$patch``, ``$tag``,
    ``$distance``, ``$commit`` and ``$commit_date``.

    :param resolved: The resolved version.
    :param config: The configuration, for ``module_template``.
    :returns: Python source.
    :raises ConfigError: If the template cannot be read or names an unknown
        placeholder.
    """
    version = resolved.version
    parts: list[object] = [version.major, version.minor, version.patch]
    if version.pre is not None:
        parts.append(f"{version.pre[0]}{version.pre[1]}")
    if version.post is not None:
        parts.append(f"post{version.post}")
    if version.dev is not None:
        parts.append(f"dev{version.dev}")
    if version.local:
        parts.append(version.local)
    date = resolved.date.isoformat() if resolved.date else None
    if config is not None and config.module_template:
        return _custom_module(config, resolved, tuple(parts), date)
    return (
        '"""Version information generated by gitversioned. Do not edit or commit."""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "__all__ = [\n"
        '    "__commit__",\n'
        '    "__commit_date__",\n'
        '    "__distance__",\n'
        '    "__tag__",\n'
        '    "__version__",\n'
        '    "__version_semver__",\n'
        '    "__version_tuple__",\n'
        '    "version",\n'
        '    "version_tuple",\n'
        "]\n"
        "\n"
        f"__version__ = version = {version.pep440()!r}\n"
        f"__version_semver__ = {version.semver()!r}\n"
        f"__version_tuple__ = version_tuple = {tuple(parts)!r}\n"
        f"__tag__ = {resolved.tag!r}\n"
        f"__distance__ = {resolved.distance!r}\n"
        f"__commit__ = {resolved.sha!r}\n"
        f"__commit_date__ = {date!r}\n"
    ).replace("'", '"')


def stamp(
    config: Config,
    resolved: Resolved,
    *,
    dry_run: bool = False,
    package: str | None = None,
    committed_only: bool = False,
) -> list[Stamped]:
    """
    Write the resolved version into every target.

    :param config: The loaded configuration.
    :param resolved: The version to write.
    :param dry_run: Compute the changes and diffs without touching any file.
    :param package: Limit the work to one package from ``[packages]``.
    :param committed_only: Skip targets the release pull request does not commit.
    :returns: One change per target, in discovery order.
    """
    changes: list[Stamped] = []
    for target in discover(config, package=package):
        if committed_only and not target.commit:
            continue
        relative = _relative(target.path, config.root)
        rendered = resolved.version.render(target.standard)
        old_text = read_exact(target.path) if target.path.is_file() else ""
        if target.generated:
            old = module_version(old_text)
            new_text = render_version_module(resolved, config)
        else:
            old = target.current(old_text)
            new_text = target.apply(old_text, _values(target, resolved))
        diff = "".join(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                f"a/{relative}",
                f"b/{relative}",
            )
        )
        changed = new_text != old_text
        logger.info(
            "{} {}: {} -> {}",
            "would stamp" if dry_run else "stamp",
            relative,
            old or "none",
            rendered if changed else "unchanged",
        )
        if changed and not dry_run:
            write_exact(target.path, new_text)
        changes.append(
            Stamped(
                relative, old, rendered, diff, target.commit, changed and not dry_run
            )
        )
    return changes


def all_targets(config: Config) -> list[Target]:
    """
    Find the targets of the repository and of every package.

    :param config: The loaded configuration.
    :returns: The targets, repository first, then each package in order.
    :raises ConfigError: If a listed target is invalid.
    """
    targets = discover(config)
    for name in config.packages:
        targets += discover(config, package=name)
    return targets


def only_version_changed(
    config: Config,
    repo: git.Repo,
    path: str,
    known: list[Target] | None = None,
) -> bool:
    """
    Tell whether a dirty file differs from ``HEAD`` only by stamped values.

    This is what keeps a build from making its own tree dirty: a manifest whose
    only change is the version gitversioned wrote does not count.

    :param config: The loaded configuration.
    :param repo: The repository.
    :param path: Dirty path relative to the repository root.
    :param known: Targets already discovered, to avoid searching again per path.
    :returns: True when the change is only gitversioned's own stamping.
    """
    absolute = (repo.top / path).resolve()
    try:
        targets = all_targets(config) if known is None else known
    except ConfigError:
        return False
    target = next((item for item in targets if item.path.resolve() == absolute), None)
    if target is None:
        return False
    if target.generated:
        return True
    head = repo.show(path)
    if head is None or not absolute.is_file():
        return False
    return _same_but_for_spans(target, head, read_exact(absolute))


def _by_name(path: Path) -> Target | None:
    # Build the target for a file recognised by its name.
    found = locators.for_file(path)
    if found is None:
        return None
    kind, standard, locate = found
    return Target(path, kind, standard, True, locate)


def _listed(config: Config, entry: TargetConfig) -> Target:
    # Build the target for a ``[[targets]]`` entry.
    path = (config.root / entry.path).resolve()
    if entry.pattern:
        target = Target(
            path, "pattern", "semver", True, locators.by_pattern(path, entry.pattern)
        )
    elif entry.key:
        target = Target(path, "key", "semver", True, locators.by_key(path, entry.key))
    else:
        named = _by_name(path)
        if named is None:
            raise ConfigError(
                f"target {entry.path}: unknown file type. Add `key` or `pattern`."
            )
        target = named
    if path.suffix == ".py" or path.name == "pyproject.toml":
        target.standard = "pep440"
    if entry.commit is not None:
        target.commit = entry.commit
    return target


def _candidates(config: Config, base: Path) -> list[Path]:
    # List the files discovery should look at under a folder.
    repo = config.repo
    if repo is not None:
        files = [repo.top / name for name in repo.tracked_files()]
    else:
        files = [path for path in base.rglob("*") if path.is_file()]
    found: list[Path] = []
    resolved_base = base.resolve()
    for path in files:
        # Only files discovery recognises by name are worth resolving: a large
        # repository lists far more files than it has manifests.
        # A file deleted from the working tree is still listed by git.
        if not locators.is_known(path.name) or not path.is_file():
            continue
        try:
            relative = path.resolve().relative_to(resolved_base)
        except ValueError:
            continue
        if _SKIP_DIRS.intersection(relative.parts[:-1]):
            continue
        if _excluded(config, path):
            continue
        found.append(base / relative)
    return sorted(found)


def _excluded(config: Config, path: Path) -> bool:
    # Tell whether the ``exclude`` setting leaves a file alone.
    if not config.exclude:
        return False
    try:
        name = path.resolve().relative_to(config.root.resolve()).as_posix()
    except ValueError:
        return False
    return any(
        fnmatch.fnmatch(name, pattern) or name.startswith(pattern.rstrip("/") + "/")
        for pattern in config.exclude
    )


def _search_scope(config: Config, package: str | None) -> tuple[Path, list[Path]]:
    # Return the folder to search and the folders to leave out.
    root = config.root.resolve()
    if package is None:
        return root, config.own_tag_folders()
    return (root / config.package(package).path).resolve(), []


def _within(path: Path, base: Path, excluded: list[Path]) -> bool:
    # Tell whether a path is inside the search folder and not left out.
    resolved = path.resolve()
    if any(resolved == folder or folder in resolved.parents for folder in excluded):
        return False
    return resolved == base or base in resolved.parents


def _named_target(path: Path, base: Path) -> Target | None:
    # Build the target for a discovered file that already holds a version.
    # GitHub reads only the citation file at the root; a nested one is a copy.
    if path.name == "CITATION.cff" and path.parent.resolve() != base:
        return None
    target = _by_name(path)
    if target is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if target.kind == "citation":
        found = re.search(r"(?m)^cff-version:", text) is not None
    elif _never_released(target.kind, text):
        found = False
    elif target.kind == "cargo":
        # A crate that inherits the workspace version still pins its path
        # dependencies, and those requirements must follow the release.
        found = bool(target.locate(text))
    else:
        found = target.current(text) is not None
    return target if found else None


def _never_released(kind: str, text: str) -> bool:
    # Tell whether a manifest marks itself as never released.
    #
    # A Python project with the ``Private :: Do Not Upload`` classifier and a
    # cargo-fuzz harness keep their placeholder versions.
    if kind == "pyproject":
        return PRIVATE_CLASSIFIER in text
    if kind == "cargo":
        return re.search(r"(?m)^cargo-fuzz\s*=\s*true", text) is not None
    return False


def _discovered(paths: list[Path], base: Path) -> list[Target]:
    # Build the targets found by file name among candidate paths.
    targets: list[Target] = []
    crate_names: set[str] = set()
    lock_dirs: list[Path] = []
    for path in paths:
        if path.name == "Cargo.toml":
            text = path.read_text(encoding="utf-8")
            name_span = toml_span(text, ["package", "name"])
            if name_span:
                crate_names.add(text[name_span[0] : name_span[1]])
            if (path.parent / "Cargo.lock").is_file():
                lock_dirs.append(path.parent)
        if path.name == "pyproject.toml":
            module = python_module(path)
            if module is not None:
                targets.append(
                    Target(module, "python", "pep440", False, generated=True)
                )
        target = _named_target(path, base)
        if target is not None:
            targets.append(target)
    _link_npm_packages(targets)
    if crate_names and any(target.kind == "cargo" for target in targets):
        targets.extend(
            Target(
                folder / "Cargo.lock",
                "cargo-lock",
                "semver",
                True,
                locators.cargo_lock(crate_names),
            )
            for folder in lock_dirs
        )
    return targets


def _link_npm_packages(targets: list[Target]) -> None:
    # Let the package.json targets of a multi-package repository pin each other.
    names = {
        name
        for target in targets
        if target.kind == "npm"
        for name in [_npm_name(target.path)]
        if name
    }
    if len(names) > 1:
        for target in targets:
            if target.kind == "npm":
                target.locate = locators.npm_workspace(names)


def _npm_name(path: Path) -> str | None:
    # Read the ``name`` of a package.json file.
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    span = json_span(text, ["name"])
    return text[span[0] : span[1]] if span else None


def _custom_module(
    config: Config, resolved: Resolved, parts: tuple[object, ...], date: str | None
) -> str:
    # Fill the ``module_template`` file.
    name = str(config.module_template)
    try:
        template = string.Template((config.root / name).read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read module_template {name}: {error}") from error
    version = resolved.version
    values = {
        "version": version.pep440(),
        "version_semver": version.semver(),
        "version_tuple": repr(parts),
        "major": str(version.major),
        "minor": str(version.minor),
        "patch": str(version.patch),
        "tag": resolved.tag or "",
        "distance": str(resolved.distance),
        "commit": resolved.sha or "",
        "commit_date": date or "",
    }
    try:
        return template.substitute(values)
    except (KeyError, ValueError) as error:
        raise ConfigError(
            f"module_template {name} uses an unknown placeholder {error}. "
            f"Placeholders: {', '.join('$' + key for key in values)}."
        ) from error


def _values(target: Target, resolved: Resolved) -> dict[str, str]:
    # Build the replacement values for a target.
    rendered = resolved.version.render(target.standard)
    # Requirements never carry build metadata: Cargo ignores it with a warning.
    requirement = dataclasses.replace(resolved.version, local=None, post=None)
    values = {"version": rendered, "req": requirement.render(target.standard)}
    if resolved.type == "release":
        day = environment.build_time()
        values["date"] = day.strftime("%Y-%m-%d")
    return values


def _relative(path: Path, root: Path) -> str:
    # Express a path relative to the project root when it is inside it.
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _same_but_for_spans(target: Target, head: str, work: str) -> bool:
    # Tell whether two versions of a file differ only inside located values.
    head_spans = sorted(target.locate(head), key=lambda item: item.start)
    if any(span.insert for span in head_spans):
        # Keys the stamp added to a citation file are the only allowed change.
        added = re.compile(r'(?m)^(?:version|date-released): "[^"\n]*"\n?')
        return added.sub("", work).rstrip("\n") == head.rstrip("\n")
    work_spans = sorted(target.locate(work), key=lambda item: item.start)
    if len(head_spans) != len(work_spans) or not head_spans:
        return False
    rebuilt = head
    for head_span, work_span in reversed(
        list(zip(head_spans, work_spans, strict=True))
    ):
        rebuilt = (
            rebuilt[: head_span.start]
            + work[work_span.start : work_span.end]
            + rebuilt[head_span.end :]
        )
    return rebuilt.replace("\r\n", "\n").rstrip("\n") == work.replace(
        "\r\n", "\n"
    ).rstrip("\n")
