# Contributing Guidelines

This document defines the code style, formatting, testing, and contribution conventions for this repository.

For production runtime details, operating rules, branch strategy, and architecture context, see [AGENTS.md](AGENTS.md).

## Python Version Compatibility

- Local development uses Python 3.12+ (per `pyproject.toml`).
- The production virtualenv runs **Python 3.11**, so avoid 3.12-only syntax.

## Formatting & Code Style

- Follow **Black** and **isort** defaults configured in `pyproject.toml`:
  - 88-character line length
  - 4-space indentation
  - Black profile for isort (`multi_line_output = 3`, trailing commas enabled)
- Run formatting with:
  ```bash
  black . && isort .
  ```
  (`black` and `isort` are not listed in `requirements.txt`; install them separately if needed.)
- Keep imports sorted and grouped.
- Prefer type hints on public functions.
- **No code comments:** Do not write `#` comments in source or test files. Rely on clear naming, small functions, and explicit types instead. Only tool/interpreter directives are allowed (`#!/...`, `# -*- coding: ... -*-`, `# type: ignore`, `# pragma: no cover`, `# noqa`). Avoid redundant docstrings that merely restate the function name or signature.

## Naming Conventions

Name code for the responsibility a maintainer can observe without knowing the
design discussion. Apply this to new code and to names touched during refactors.

| Subject | Convention | Example |
| --- | --- | --- |
| Packages, directories, modules | Descriptive snake_case domain or role | `runtime/task_manager.py` |
| Classes and exceptions | PascalCase noun, error suffix for exceptions | `AgentRuntimeService`, `DeliveryError` |
| Functions and methods | snake_case verb and object | `build_agent_runtime_service` |
| Arguments, locals, attributes | snake_case nouns, plural for collections | `active_reminders` |
| Boolean predicates | A question with is, has, can or should | `is_turn_stale` |
| Constants and environment variables | UPPER_SNAKE_CASE, COKE_ prefix for new app settings | `COKE_QUEUE_MODE` |
| Durations and timestamps | Explicit unit or representation | `timeout_seconds`, `created_at_ms` |
| Internal config and database fields | snake_case, stable domain vocabulary | `reminder_id` |
| Tests | Module by responsibility, function by observable behavior | `test_delete_requires_confirmation` |

Use established abbreviations such as ID and API consistently (`user_id`,
`EcloudApi`). Keep third-party wire keys, framework callbacks and persisted
contracts intact. Translate at the boundary. Changes to stored keys or public
APIs require an explicit compatibility and migration review.

Keep proposal labels, delivery milestones and temporary fixes out of permanent
names. Avoid `plan_b`, `slice5`, `phase2`, `new_service`, `quick_fix`,
`common_utils` and unexplained version suffixes. Use domain stages and published
protocol versions only when they have an independent, documented meaning.
Before merging a prototype, remove temporary labels from code, tests, logging
and living docs. Check string-based imports, mocks and launch commands too.

Run with Python 3.12 and Ruff 0.12.4 from the repository root.

```bash
python3 tools/check_naming.py
ruff check --select N src tools tests evals
```

CI and the optional pre-push hook run both checks. The script inspects Python
paths and identifier tokens. Reviewers check meaning, units, external contracts,
string keys, version suffixes and documentation. Keep protocol literals out of
the identifier blacklist.

## Organization & Cohesiveness

- Group runtime logic in `src/agent/runtime`, prompts in `src/agent/prompt`,
  channel adapters in `src/connector` and data access in `src/dao`.
- Co-locate tests by module area in `tests/<scope>/test_*.py`.

## Testing Conventions

- Mark MongoDB-dependent tests with `@pytest.mark.integration`.
- Registered pytest markers (with `--strict-markers` enabled):
  - `unit`, `integration`, `slow` (`tests/conftest.py`)
  - `e2e` (`pyproject.toml`)
  - `llm` (`tests/e2e/conftest.py`)
  - Any test whose node id contains `integration` is auto-marked `integration`; `e2e` tests are auto-marked `slow`.
  - There is no `pbt` marker.
- `asyncio_mode = "auto"`: async tests do not need an explicit decorator.
- Common commands:
  ```bash
  pytest -m "not integration and not llm"  # Default local/pre-push selection
  pytest -m unit                           # Unit tests only
  pytest -m integration                    # Integration tests (requires MongoDB)
  pytest tests/e2e/ -v                     # E2E tests (or pytest -m e2e -v)
  pytest --cov --cov-report=html           # Coverage report -> htmlcov/ (fail_under = 70)
  ```
- Test safety:
  - Always run tests against an isolated database, never production. Override `conf/config.json` with `COKE_MONGODB_HOST`, `COKE_MONGODB_PORT`, and `COKE_MONGODB_NAME` (see `tests/README.md`).
  - `llm` tests call a real model. Set `SKIP_POST_ANALYZE=1` to skip Phase 3 in E2E runs.
  - `.githooks/pre-push` runs the naming checks and `python3 -m pytest` and blocks push on failure (active only after running `git config core.hooksPath .githooks`).

## Commit & Pull Request Guidelines

- **Commit every change:** Make a clean, focused commit for every logical change instead of leaving completed work uncommitted.
- Follow **Conventional Commits**: `<type>(<scope>): <summary>` (e.g., `fix(reminder): remove time window and add limit`). `<scope>` is optional when a change spans the whole repo.
  - Keep the summary concise, specific, and in the present/imperative tense.
  - Do not mix unrelated changes in the same commit.
  - Only commit changes that have been verified (or state what could not be run in the commit message/PR notes).

| Type | When to use |
| --- | --- |
| `feat` | New user-facing or runtime feature |
| `fix` | Bug fix |
| `refactor` | Code restructuring without changing behavior |
| `perf` | Performance improvement |
| `test` | Adding or updating tests only |
| `docs` | Documentation changes only |
| `style` | Formatting/whitespace changes with no logic change |
| `chore` | Maintenance tasks, dependency bumps, repo housekeeping |
| `build` | Build system or packaging changes |
| `ci` | CI/CD configuration or hook changes |
| `revert` | Reverting a previous commit |

- PRs should include:
  - Concise summary
  - Linked issue or requirement
  - Testing notes (commands run)
  - Any config or data migration steps
  - Logs or screenshots when behavior changes
- Keep changes small and scoped; update relevant docs (`docs/` or `tests/README.md`) when altering workflows, prompts, or reminder logic.
