# Tests

Three folders, one job each.

| Folder         | What it holds                                                       | Runs with                     |
| -------------- | ------------------------------------------------------------------- | ----------------------------- |
| `unit/`        | One file per source module, one class per public class or function. | `hatch run python:tests-unit` |
| `integration/` | Real builds through Hatchling, setuptools and the Maturin backend.  | `hatch run python:tests-int`  |
| `e2e/`         | One class per user story, run through the command line.             | `hatch run python:tests-e2e`  |

`examples/` has its own tests, which run every example and compare its README
transcript: `pytest examples` (add `--update-examples` after changing an example).

## Tiers

Every test carries one marker, and nothing else decides its tier.

| Marker       | Meaning                                              | Sweep                               |
| ------------ | ---------------------------------------------------- | ----------------------------------- |
| `smoke`      | The main path of a component works.                  | `pytest tests -m smoke`             |
| `sanity`     | Options, edge cases and errors behave as documented. | `pytest tests -m "smoke or sanity"` |
| `regression` | A defect that was fixed stays fixed.                 | `pytest tests`                      |

## Layout of a unit file

`tests/unit/test_<module>.py` mirrors `src/gitversioned/<module>.py`:

- A public constant or type alias gets a function, `test_<name>`.
- A public class gets `Test<ClassName>` with a parametrized `valid_instances`
  fixture, `test_class_signatures`, `test_initialization`,
  `test_invalid_initialization_values` and `test_invalid_initialization_missing`
  where they apply, `test_marshalling` for a Pydantic model, and one
  `test_<method>` per public method or property.
- A public function gets `Test<FunctionName>` with a parametrized
  `test_invocation` and, when it can fail, `test_invalid`.
- The command line is covered by `TestCLIEntrypoint` in `test_cli.py`.
- Private names are never tested directly.

Imports sit at the top of the file after `from __future__ import annotations`,
and names are at least three characters long.

## Shared pieces

- `conftest.py`: `repo` (a scratch git repository with one commit and a
  `RepoBuilder` to commit, tag and run the CLI in it), `remote` (a bare `origin`),
  `github_cli` and `no_gh` (the stand-in `gh`), and `clean_env`, which keeps host
  settings out of every test.
- `fake_gh.py`: a `gh` executable that keeps pull requests and releases in a
  JSON file.
- `fake_forge.py`: GitLab and Gitea REST APIs served on localhost.

No test reaches the network, a registry or a real forge.

## Coverage

`hatch run python:tests-unit-cov` and `tests-func-cov` fail below 90% line
coverage. Builds run in their own processes, so the build plugins are covered by
the in-process tests in `unit/test_plugins.py`, not by `integration/`.
