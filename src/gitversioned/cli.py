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
The command line: ``version``, ``check`` and ``release``, plus ``new`` for change
files and the optional ``init``.

Every command accepts ``--root``, ``--package``, ``--json``, ``--verbose`` and
``--quiet``. Exit codes are 0 for success, 1 for a failed check or nothing to
release, 2 for bad usage or configuration and 3 for an environment problem.

Example:
::
    gitversioned version --next --explain
    gitversioned check "feat(cli): add explain"
    gitversioned release --pr
"""

from __future__ import annotations

import dataclasses
import functools
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, cast, get_args

import typer

from gitversioned import __version__, environment
from gitversioned.changes import write_change
from gitversioned.checks import (
    Finding,
    check_commits,
    check_repo,
    check_tag,
    check_title,
    worst_exit_code,
)
from gitversioned.commits import (
    AUTOSQUASH_SUBJECTS,
    GENERATED_SUBJECTS,
    level_text,
    next_version,
)
from gitversioned.config import Config, load_config
from gitversioned.errors import (
    ConfigError,
    EnvironmentProblemError,
    GitVersionedError,
    NothingToReleaseError,
)
from gitversioned.forges import PullRequest
from gitversioned.logging import configure_logging
from gitversioned.model import BuildType, Level, Standard, Version
from gitversioned.release import (
    ReleasePlan,
    changelog_path,
    forge_release,
    open_release_pr,
    plan_release,
    publish_release,
    tag_release,
    write_release,
)
from gitversioned.resolve import Resolved, resolve
from gitversioned.scaffold import scaffold
from gitversioned.targets import Stamped, stamp

__all__ = ["app", "main"]

app = typer.Typer(
    name="gitversioned",
    help="Versions from git tags, stamped into every manifest, checked and released.",
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)


RootOpt = Annotated[
    Path | None,
    typer.Option("--root", "-C", help="Run as if started in DIR.", metavar="DIR"),
]


PackageOpt = Annotated[
    str | None,
    typer.Option(
        "--package", "-p", help="Act on one package from [packages].", metavar="NAME"
    ),
]


JsonOpt = Annotated[
    bool, typer.Option("--json", help="Machine-readable output on stdout.")
]


VerboseOpt = Annotated[
    int,
    typer.Option(
        "--verbose", "-v", count=True, help="More detail on stderr (-vv for debug)."
    ),
]


QuietOpt = Annotated[bool, typer.Option("--quiet", "-q", help="Errors only.")]


_LEVELS: Annotated[tuple[str, ...], "Values --bump takes"] = get_args(Level)


_PRE: Annotated[tuple[str, ...], "Values --pre takes"] = ("rc", "beta", "alpha")


_TYPES: Annotated[tuple[str, ...], "Values --type takes"] = (
    "dev",
    "nightly",
    "release",
)


_STANDARDS: Annotated[tuple[str, ...], "Values --standard takes"] = get_args(Standard)


_MAX_LISTED: Annotated[int, "Dirty paths shown before the rest are counted"] = 5


def _command(function: Callable[..., None]) -> Callable[..., None]:
    # Give a command logging setup and uniform error handling.

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        verbosity = -1 if kwargs.get("quiet") else int(kwargs.get("verbose") or 0)
        configure_logging(verbosity)
        try:
            function(*args, **kwargs)
        except GitVersionedError as error:
            _fail(error, bool(kwargs.get("json_output")))
        except subprocess.CalledProcessError as error:
            command = " ".join(str(part) for part in error.cmd[:3])
            detail = (error.stderr or error.stdout or "").strip().splitlines()
            reason = detail[-1] if detail else f"exit {error.returncode}"
            _fail(
                EnvironmentProblemError(f"{command} failed: {reason}"),
                bool(kwargs.get("json_output")),
            )

    return wrapper


@app.command("version")
@_command
def version_command(
    version: Annotated[
        str | None,
        typer.Argument(
            help="Use this version instead of resolving one.", metavar="[VERSION]"
        ),
    ] = None,
    next_release: Annotated[
        bool, typer.Option("--next", help="The version the next release would get.")
    ] = False,
    bump: Annotated[
        str | None,
        typer.Option(
            "--bump", help="With --next: force major, minor or patch.", metavar="LEVEL"
        ),
    ] = None,
    pre: Annotated[
        str | None,
        typer.Option("--pre", help="With --next: rc, beta or alpha.", metavar="KIND"),
    ] = None,
    build_type: Annotated[
        str | None,
        typer.Option("--type", help="Force dev, nightly or release.", metavar="TYPE"),
    ] = None,
    standard: Annotated[
        str | None,
        typer.Option("--standard", help="Print as pep440 or semver.", metavar="STD"),
    ] = None,
    write: Annotated[
        bool, typer.Option("--write", help="Stamp the version into every target.")
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="With --write: show the diff, change nothing."),
    ] = False,
    explain: Annotated[
        bool, typer.Option("--explain", help="Show how the answer was reached.")
    ] = False,
    root: RootOpt = None,
    package: PackageOpt = None,
    json_output: JsonOpt = False,
    verbose: VerboseOpt = 0,
    quiet: QuietOpt = False,
) -> None:
    """Print the version; --next for the upcoming release; --write to stamp files."""
    _choice(bump, _LEVELS, "--bump")
    _choice(pre, _PRE, "--pre")
    _choice(build_type, _TYPES, "--type")
    _choice(standard, _STANDARDS, "--standard")
    if (bump or pre) and not next_release:
        raise ConfigError("--bump and --pre need --next.")
    if dry_run and not write:
        raise ConfigError("--dry-run needs --write.")
    config = load_config(root)
    template, scope = config.tag_and_scope(package)
    resolved = resolve(
        config,
        pin=version,
        build_type=cast("BuildType | None", build_type),
        tag_template=template,
        path_scope=scope,
    )
    spelling = cast("Standard | None", standard) or _default_standard(config)
    upcoming: Version | None = None
    if next_release:
        upcoming = _next(config, resolved, bump, pre)
        resolved = dataclasses.replace(resolved, version=upcoming, type="release")
    changes = stamp(config, resolved, dry_run=dry_run, package=package) if write else []
    if json_output:
        document = _version_json(resolved, spelling, changes)
        if upcoming is None:
            try:
                document["next"] = _next(config, resolved, None, None).render(spelling)
            except NothingToReleaseError:
                document["next"] = None
        else:
            document["next"] = upcoming.render(spelling)
        _emit(document)
        return
    if explain:
        for line in _explain(config, resolved, upcoming, spelling):
            typer.echo(line)
    else:
        typer.echo(resolved.version.render(spelling))
    if write:
        _print_changes(changes, dry_run)


@app.command("check")
@_command
def check_command(
    title: Annotated[
        str | None,
        typer.Argument(
            help="A pull request title or commit subject to validate.",
            metavar="[TITLE]",
        ),
    ] = None,
    commits: Annotated[
        str | None,
        typer.Option(
            "--commits",
            help="Validate every commit subject in a git range.",
            metavar="RANGE",
        ),
    ] = None,
    tag: Annotated[
        str | None,
        typer.Option("--tag", help="Validate a tag name.", metavar="NAME"),
    ] = None,
    file: Annotated[
        Path | None,
        typer.Option(
            "--file",
            help="Read the message from a file (commit-msg hook).",
            metavar="PATH",
        ),
    ] = None,
    warn: Annotated[
        bool, typer.Option("--warn", help="Report problems but exit 0.")
    ] = False,
    root: RootOpt = None,
    package: PackageOpt = None,
    json_output: JsonOpt = False,
    verbose: VerboseOpt = 0,
    quiet: QuietOpt = False,
) -> None:
    """Validate the repo setup, a pull request title, commits or a tag."""
    if sum(item is not None for item in (title, commits, tag, file)) > 1:
        raise ConfigError("give one of TITLE, --commits, --tag or --file.")
    config = load_config(root)
    if file is not None:
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise ConfigError(f"cannot read {file}: {error}") from error
        title = next(
            (line for line in lines if line.strip() and not line.startswith("#")), ""
        )
        if title.startswith((*GENERATED_SUBJECTS, *AUTOSQUASH_SUBJECTS)):
            _report([Finding("ok", "title", f"skipped: {title}")], json_output, warn)
            return
    if title is not None:
        findings = check_title(config, title)
    elif commits is not None:
        findings = check_commits(config, commits)
    elif tag is not None:
        template, _scope = config.tag_and_scope(package)
        findings = check_tag(
            config, tag, template=template, changelog=changelog_path(config, package)
        )
    else:
        findings = check_repo(config)
    _report(findings, json_output, warn)


@app.command("release")
@_command
def release_command(
    version: Annotated[
        str | None,
        typer.Argument(help="Release exactly this version.", metavar="[VERSION]"),
    ] = None,
    bump: Annotated[
        str | None,
        typer.Option(
            "--bump",
            help="Override the level chosen from commits and labels.",
            metavar="LEVEL",
        ),
    ] = None,
    pre: Annotated[
        str | None,
        typer.Option(
            "--pre", help="Make it a pre-release: rc, beta or alpha.", metavar="KIND"
        ),
    ] = None,
    post: Annotated[
        bool,
        typer.Option("--post", help="Release a post release of the latest release."),
    ] = False,
    write: Annotated[
        bool,
        typer.Option(
            "--write",
            help="Update the changelog and committed targets in the working tree.",
        ),
    ] = False,
    pull_request: Annotated[
        bool,
        typer.Option(
            "--pr",
            help="Commit the release to the release branch and open or update the PR.",
        ),
    ] = False,
    tag: Annotated[
        bool,
        typer.Option(
            "--tag", help="Tag the release commit, push it and create the release."
        ),
    ] = False,
    publish: Annotated[
        bool,
        typer.Option(
            "--publish", help="Build and upload the tagged release to its registries."
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="With --publish: upload nothing."),
    ] = False,
    root: RootOpt = None,
    package: PackageOpt = None,
    json_output: JsonOpt = False,
    verbose: VerboseOpt = 0,
    quiet: QuietOpt = False,
) -> None:
    """Plan a release; --pr opens its pull request; --tag and --publish ship it."""
    _choice(bump, _LEVELS, "--bump")
    _choice(pre, _PRE, "--pre")
    if sum((write, pull_request, tag)) > 1 or (publish and (write or pull_request)):
        raise ConfigError("give one of --write, --pr or --tag (with --publish).")
    if dry_run and not publish:
        raise ConfigError("--dry-run goes with --publish.")
    if post and (bump or pre or version):
        raise ConfigError("--post takes no VERSION, --bump or --pre.")
    config = load_config(root)
    say = (lambda _text: None) if quiet or json_output else typer.echo
    if tag or publish:
        if bump or pre or post:
            raise ConfigError("--tag takes a VERSION, not --bump, --pre or --post.")
        _ship(
            config,
            version,
            package,
            tag=tag,
            publish=publish,
            dry_run=dry_run,
            json_output=json_output,
            say=say,
        )
        return
    if pull_request:
        opened = open_release_pr(
            config, version=version, bump=bump, pre=pre, package=package, post=post
        )
        _report_pull_request(*opened, json_output, say)
        return
    plan = plan_release(
        config, version=version, bump=bump, pre=pre, package=package, post=post
    )
    changed = write_release(config, plan) if write else []
    if json_output:
        _emit(
            {
                "stage": "write" if write else "plan",
                "version": plan.version.pep440(),
                "semver": plan.version.semver(),
                "previous": plan.previous.pep440() if plan.previous else None,
                "tag": plan.tag,
                "level": plan.level_note,
                "files": plan.files,
                "changed": changed,
                "changes": plan.consumed,
                "base": plan.base,
                "changelog": plan.section,
            }
        )
        return
    say(f"release   {plan.version.pep440()}  ({plan.level_note})")
    say(f"tag       {plan.tag}")
    say(f"files     {', '.join(plan.files) or 'none'}")
    say("")
    say(plan.section)
    if write:
        say(f"Wrote {', '.join(changed) or 'nothing (already up to date)'}.")
    else:
        say("Nothing changed. Run with --write, --pr or --tag.")


@app.command("new")
@_command
def new_command(
    message: Annotated[
        str | None,
        typer.Argument(help="What changed, for the changelog.", metavar="[MESSAGE]"),
    ] = None,
    type_: Annotated[
        str | None,
        typer.Option("--type", "-t", help="Commit type, such as feat or fix."),
    ] = None,
    scope: Annotated[
        str | None, typer.Option("--scope", "-s", help="Scope, if any.")
    ] = None,
    breaking: Annotated[
        bool, typer.Option("--breaking", help="Mark the change as breaking.")
    ] = False,
    bump: Annotated[
        str | None,
        typer.Option(
            "--bump", help="Level replacing the type's: major, minor, patch or none."
        ),
    ] = None,
    commit: Annotated[
        bool,
        typer.Option(
            "--commit", help="Commit the staged changes with this title instead."
        ),
    ] = False,
    root: RootOpt = None,
    package: PackageOpt = None,
    json_output: JsonOpt = False,
    verbose: VerboseOpt = 0,
    quiet: QuietOpt = False,
) -> None:
    """Record a change: a change file in .changes/, or a commit with --commit."""
    _choice(bump, (*_LEVELS, "none"), "--bump")
    config = load_config(root)
    if message is None or type_ is None:
        type_, scope, message, breaking = _ask(config, type_, scope, message, breaking)
    title = (
        f"{type_}{f'({scope})' if scope else ''}{'!' if breaking else ''}: {message}"
    )
    problems = [item for item in check_title(config, title) if item.status == "fail"]
    if problems:
        raise ConfigError(problems[0].message)
    if commit:
        if bump or package:
            raise ConfigError("--commit takes no --bump or --package.")
        sha = _commit_change(config, title)
        if json_output:
            _emit({"commit": sha, "title": title})
        elif not quiet:
            typer.echo(f"commit    {sha[:7]}  {title}")
        return
    if package is not None:
        config.package(package)
    path = write_change(
        config,
        type_=type_,
        text=message,
        scope=scope,
        breaking=breaking,
        bump=bump,
        package=package,
    )
    relative = path.relative_to(config.root).as_posix()
    if json_output:
        _emit({"change": relative, "title": title})
    elif not quiet:
        typer.echo(f"wrote     {relative}  {title}")


@app.command("init")
@_command
def init_command(
    root: RootOpt = None,
    json_output: JsonOpt = False,
    verbose: VerboseOpt = 0,
    quiet: QuietOpt = False,
) -> None:
    """Optional: add the archive file and wire up the build backend."""
    config = load_config(root)
    actions = scaffold(config)
    if json_output:
        _emit(
            {
                "actions": [
                    {"action": action, "path": path, "detail": detail}
                    for action, path, detail in actions
                ]
            }
        )
        return
    for action, path, detail in actions:
        typer.echo(
            f"{action:<5}  {path:<22}{('  ' + detail) if detail else ''}".rstrip()
        )
    if not config.keys_set:
        typer.echo(
            "No gitversioned settings needed: defaults and discovery cover this repo."
        )


def main() -> None:
    """Run the command line."""
    app()


def _print_version(value: bool) -> None:
    # Print the version of gitversioned itself and stop.
    if value:
        typer.echo(f"gitversioned v{__version__}")
        raise typer.Exit


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Print the version of gitversioned itself.",
            callback=_print_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Versions from git tags, stamped into every manifest, checked and released."""


def _choice(value: str | None, allowed: tuple[str, ...], flag: str) -> str | None:
    # Validate an option that takes one of a few words.
    if value is not None and value not in allowed:
        raise ConfigError(f"{flag} must be one of: {', '.join(allowed)}.")
    return value


def _emit(data: dict[str, Any]) -> None:
    # Print a JSON document.
    typer.echo(json.dumps(data, indent=2))


def _fail(error: GitVersionedError, as_json: bool) -> None:
    # Report an error and exit with its code.
    if as_json:
        _emit({"ok": False, "error": str(error), "exit_code": error.exit_code})
    else:
        typer.echo(f"fail  {error}", err=True)
    raise typer.Exit(error.exit_code)


def _default_standard(config: Config) -> Standard:
    # Pick PEP 440 for a Python project and SemVer otherwise.
    pyproject = config.root / "pyproject.toml"
    if pyproject.is_file() and "[project]" in pyproject.read_text(encoding="utf-8"):
        return "pep440"
    if (config.root / "setup.py").is_file() or (config.root / "setup.cfg").is_file():
        return "pep440"
    return "semver"


def _next(
    config: Config, resolved: Resolved, bump: str | None, pre: str | None
) -> Version:
    # Compute the next release version for the ``version --next`` path.
    override = bump or environment.bump_override()
    explicit = override if override and override not in _LEVELS else None
    return next_version(
        resolved.base,
        resolved.known,
        resolved.plan,
        fallback=Version.parse(config.fallback),
        explicit=explicit,
        bump=override if explicit is None else None,
        pre=pre,
    )


def _explain(
    config: Config, resolved: Resolved, upcoming: Version | None, standard: Standard
) -> list[str]:
    # Build the lines of an ``--explain`` report.
    lines: list[str] = []
    if upcoming is not None:
        lines.append(f"next      {upcoming.render(standard)}")
    else:
        shown = resolved.version.render(standard)
        lines.append(f"version   {shown}")
        lines.append(f"type      {resolved.type}")
    if resolved.base is not None:
        where = f"tag {resolved.tag}" if resolved.tag else resolved.source
        sha = f", {resolved.short_sha}" if resolved.short_sha else ""
        lines.append(
            f"current   {resolved.base.render(standard)}  "
            f"({where}{sha}, "
            f"{_count(resolved.distance, 'commit')} since)"
        )
    elif resolved.source in ("pin", "sdist"):
        lines.append(f"current   none (version given by the {resolved.source})")
    else:
        lines.append(f"current   none ({resolved.source}; fallback {config.fallback})")
    if resolved.plan.reasons:
        counted = _count(len(resolved.plan.reasons), "commit")
        since = f" since {resolved.tag}" if resolved.tag else ""
        if resolved.plan.level:
            level = level_text(
                resolved.plan.level, resolved.base, shift=resolved.plan.shift
            )
            summary = f"{level}, the highest level of {counted}{since}"
        else:
            summary = f"no release: none of {counted}{since} needs one"
        lines.append(f"why       {summary}")
        for level, commit in resolved.plan.reasons[:20]:
            lines.append(f"  {(level or 'none'):<7} {commit.subject}")
    if resolved.dirty:
        shown = ", ".join(resolved.dirty[:_MAX_LISTED])
        extra = len(resolved.dirty) - _MAX_LISTED
        more = f" and {extra} more" if extra > 0 else ""
        lines.append(f"dirty     {shown}{more}")
    for note in resolved.notes:
        lines.append(f"note      {note}")
    total = len(Config.key_names())
    used = len(config.keys_set)
    counts = f"{_count(used, 'key')} set, {_count(total - used, 'default')}"
    lines.append(f"config    {config.home}  ({counts})")
    return lines


def _version_json(
    resolved: Resolved, spelling: Standard, changes: list[Stamped]
) -> dict[str, Any]:
    # Build the JSON document for the version command.
    shown = resolved.version
    return {
        "version": shown.render(spelling),
        "pep440": shown.pep440(),
        "semver": shown.semver(),
        "type": resolved.type,
        "prerelease": not shown.is_final,
        "source": resolved.source,
        "tag": resolved.tag,
        "distance": resolved.distance,
        "sha": resolved.short_sha,
        "dirty": bool(resolved.dirty),
        "warnings": resolved.warnings,
        "written": [
            {
                "path": change.path,
                "old": change.old,
                "new": change.new,
                "changed": bool(change.diff),
            }
            for change in changes
        ],
    }


def _print_changes(changes: list[Stamped], dry_run: bool) -> None:
    # Print what stamping did, or the diffs for a dry run.
    if dry_run:
        for change in changes:
            if change.diff:
                typer.echo(change.diff, nl=False)
        return
    width = max((len(change.path) for change in changes), default=0)
    for change in changes:
        state = change.new if change.diff else f"{change.new} (unchanged)"
        typer.echo(f"  {change.path:<{width}}  {state}")
    if not changes:
        typer.echo("  no targets found", err=True)


def _report(findings: list[Finding], as_json: bool, warn_only: bool) -> None:
    # Print findings and exit with the right code.
    code = worst_exit_code(findings)
    # Problems go to stderr; --warn reports them without failing, labelled so.
    to_err = [item.status == "fail" for item in findings]
    if warn_only:
        findings = [
            dataclasses.replace(item, status="warn") if item.status == "fail" else item
            for item in findings
        ]
    if as_json:
        _emit(
            {
                "ok": code == 0,
                "findings": [
                    {"status": item.status, "area": item.area, "message": item.message}
                    for item in findings
                ],
            }
        )
    else:
        simple = (
            len(findings) == 1
            and findings[0].status == "ok"
            and findings[0].area == "title"
        )
        if simple:
            typer.echo("ok")
        else:
            width = max(len(item.area) for item in findings)
            for item, err in zip(findings, to_err, strict=True):
                typer.echo(
                    f"{item.status:<5} {item.area:<{width}}  {item.message}", err=err
                )
    if code and not warn_only:
        raise typer.Exit(code)


def _report_pull_request(
    plan: ReleasePlan,
    request: PullRequest,
    opened: bool,
    json_output: bool,
    say: Callable[[str], None],
) -> None:
    # Print what ``release --pr`` did.
    if json_output:
        _emit(
            {
                "stage": "pr",
                "version": plan.version.pep440(),
                "tag": plan.tag,
                "branch": plan.branch,
                "base": plan.base,
                "title": plan.title,
                "files": plan.files,
                "pr": {
                    "number": request.number,
                    "url": request.url,
                    "opened": opened,
                },
            }
        )
    say(f"release   {plan.version.pep440()}")
    say(f"branch    {plan.branch}  (rebuilt from {plan.base})")
    say(f"commit    {plan.title}")
    done = "opened" if opened else "updated"
    say(f"pr        #{request.number} {done}  {request.url}")


def _ship(
    config: Config,
    version: str | None,
    package: str | None,
    *,
    tag: bool,
    publish: bool,
    dry_run: bool,
    json_output: bool,
    say: Callable[[str], None],
) -> None:
    # Run ``release --tag`` and ``--publish``: tag, upload, forge release.
    data: dict[str, Any] = {"stage": "tag" if tag else "publish"}
    pushed = False
    if tag:
        name, sha, pushed = tag_release(config, version=version, package=package)
        data |= {"tag": name, "sha": sha, "pushed": pushed}
        where = "pushed" if pushed else "created locally"
        say(f"tag       {name} at {sha[:7]}, {where}")
    files: list[Path] = []
    if publish:
        name, done = publish_release(config, package=package, dry_run=dry_run)
        files = [] if dry_run else done.files
        data |= {
            "tag": name,
            "published": {"commands": done.commands, "dry_run": dry_run},
        }
        for command in done.commands:
            say(f"publish   {command}")
        if dry_run:
            say("Dry run: nothing was uploaded.")
    url = None
    if pushed and not dry_run:
        url = forge_release(config, package=package, files=files)
    data["release"] = url
    if url:
        say(f"release   {url}")
    if json_output:
        _emit(data)


def _commit_change(config: Config, title: str) -> str:
    # Commit the staged changes with a checked title.
    repo = config.repo
    if repo is None:
        raise EnvironmentProblemError("--commit needs a git repository.")
    repo.git("commit", "-q", "-m", title)
    return repo.head() or ""


def _ask(
    config: Config,
    type_: str | None,
    scope: str | None,
    message: str | None,
    breaking: bool,
) -> tuple[str, str | None, str, bool]:
    # Prompt for the parts of a change that were not given as options.
    if not sys.stdin.isatty():
        raise ConfigError(
            "give --type and a MESSAGE, or run in a terminal to be asked."
        )
    if type_ is None:
        type_ = typer.prompt(f"type ({', '.join(config.types)})", default="feat")
    if scope is None:
        scopes = config.allowed_scopes()
        hint = f" ({', '.join(scopes)})" if scopes else ""
        scope = typer.prompt(f"scope{hint}", default="", show_default=False) or None
    if message is None:
        message = typer.prompt("message")
    if not breaking:
        breaking = typer.confirm("breaking change?", default=False)
    return str(type_), scope, str(message), breaking


def _count(number: int, noun: str) -> str:
    # Spell a count with its noun, such as ``1 commit`` or ``3 commits``.
    return f"{number} {noun}{'' if number == 1 else 's'}"
