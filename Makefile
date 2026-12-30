.DEFAULT_GOAL := help
# Run every Python-backed target in the checkout's uv environment, so plain
# `make` needs no activation. A prepared environment can pass `PYTHON=python`.
UV_RUN ?= uv run --no-sync
PYTHON ?= $(UV_RUN) python
# uv resolves a bare --python name itself and may pick its own managed Python,
# so resolve the absolute path: a bare `python3` from PATH makes
# `sys.executable` relative, which breaks tests that run it from another cwd.
PYTHON_EXE = $(shell $(PYTHON) -c 'import os, sys; print(os.path.abspath(sys.executable))')
# Run the suite with xdist by default so local and CI share scheduling, and a
# parallelism-only failure shows up before the push. Override with
# `make test PYTEST_ARGS=` for a serial run.
PYTEST_ARGS ?= -n auto
ACTIONLINT ?= actionlint
LYCHEE ?= lychee
ZIZMOR ?= zizmor
TAPLO ?= $(UV_RUN) taplo
SOURCES := src/super_bee tests scripts
DOCSTRING_ROOT := src/super_bee
# Prompt templates contain triple-quoted return strings docformatter misreads
# as docstrings. The vendored skills tree is read-only. Enumerate files because
# docformatter's --exclude stops its walk and can skip later subdirectories.
DOCSTRING_SOURCES := $(shell find $(DOCSTRING_ROOT) -type f -name '*.py' -not -path '$(DOCSTRING_ROOT)/prompts.py' -not -path '$(DOCSTRING_ROOT)/skills/*' | sort | tr '\n' ' ')

.PHONY: help install hooks format format-check format-py format-py-check format-md format-md-check format-toml format-toml-check lint lint-fix lint-yaml docstring-check type-check check-docs check-repo audit clean build smoke test test-coverage check check-full

help: ## Show this help
	@echo "Usage: make <target>"
	@echo
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install the package and dev tools with uv
	uv sync --all-extras --locked

hooks: ## Install the git hooks for this repository
	$(PYTHON) -m pre_commit install

format: format-py format-md format-toml ## Format Python, Markdown, and TOML

format-check: format-py-check format-md-check format-toml-check ## Check Python, Markdown, and TOML formatting

# docformatter exits 3 after rewriting a file; 1 and 2 are real failures.
format-py: ## Format Python docstrings and code
	$(PYTHON) -m docformatter --in-place $(DOCSTRING_SOURCES) || test $$? -eq 3
	$(PYTHON) -m ruff format $(SOURCES)

format-py-check: ## Check Python docstring and code formatting
	$(PYTHON) -m docformatter --check $(DOCSTRING_SOURCES)
	$(PYTHON) -m ruff format --check $(SOURCES)

format-md: ## Format and reflow Markdown with mdformat
	@test -z "$$(git ls-files -co --exclude-standard -- '*/.mdformat.toml')" || { echo "nested .mdformat.toml is not allowed" >&2; exit 1; }
	git ls-files -z -- '*.md' ':!:CHANGELOG.md' ':!:src/super_bee/skills/**' | xargs -0 -r $(PYTHON) -m mdformat

format-md-check: ## Check Markdown formatting with mdformat
	@test -z "$$(git ls-files -co --exclude-standard -- '*/.mdformat.toml')" || { echo "nested .mdformat.toml is not allowed" >&2; exit 1; }
	git ls-files -z -- '*.md' ':!:CHANGELOG.md' ':!:src/super_bee/skills/**' | xargs -0 -r $(PYTHON) -m mdformat --check

format-toml: ## Format TOML with taplo
	git ls-files -z -- '*.toml' | xargs -0 -r $(TAPLO) fmt --no-auto-config

format-toml-check: ## Check TOML formatting with taplo
	git ls-files -z -- '*.toml' | xargs -0 -r $(TAPLO) fmt --check --no-auto-config

lint: ## Lint with ruff
	$(PYTHON) -m ruff check $(SOURCES)

lint-fix: ## Lint and apply safe fixes
	$(PYTHON) -m ruff check --fix $(SOURCES)

lint-yaml: ## Lint YAML with yamllint
	git ls-files -z -- '*.yml' '*.yaml' | xargs -0 -r $(PYTHON) -m yamllint --strict -c .yamllint.yml

# Repeat the floor so a config that is not discovered cannot fall back to
# interrogate's 80 percent default.
docstring-check: ## Check docstring coverage on the public surface
	$(PYTHON) -m interrogate --fail-under 100 --exclude $(DOCSTRING_ROOT)/skills $(DOCSTRING_ROOT)

type-check: ## Type check with pyright (strict)
	$(PYTHON) -m pyright --pythonpath "$(PYTHON_EXE)"

# check-docs overlaps format-check on Markdown and TOML. It is a convenience
# target for docs-only runs, and make builds each shared target once.
check-docs: format-md-check format-toml-check lint-yaml ## Check docs and config files only

# Install shellcheck to match CI's actionlint pass. CI always runs zizmor
# online; pass a token to match it.
check-repo: ## Run the workflow and link checks
	$(ACTIONLINT)
	$(ZIZMOR) .
	$(LYCHEE) --config .lychee.toml '*.md' docs .github

# Two passes, because neither alone is enough. Given a project path, pip-audit
# resolves `[project.dependencies]` only, so every tool installed from the extras
# is invisible to it. `--local` audits what is actually installed, which in CI
# is this job's own `.[audit]` extra. `--strict` is on the project pass alone: a
# dependency that will not resolve there means the project metadata is broken and
# that should fail, while `--local` legitimately skips anything already installed
# from elsewhere.
#
# TEMPORARY (2026-12-13): orjson 3.13.0, a transitive dependency of langsmith
# and langgraph-sdk, carries four OSV advisories published on 2026-12-10. They
# affect every release up to and including 3.13.0, which is the newest on PyPI,
# so there is no version to upgrade to. Delete AUDIT_IGNORED once a fixed
# release exists and the lock is bumped; see issue #15.
AUDIT_IGNORED := \
	--ignore-vuln PYSEC-2026-4403 \
	--ignore-vuln PYSEC-2026-4404 \
	--ignore-vuln PYSEC-2026-4405 \
	--ignore-vuln PYSEC-2026-4406

audit: ## Audit dependencies for known vulnerabilities
	$(PYTHON) -m pip_audit . --skip-editable --strict --progress-spinner off
	$(PYTHON) -m pip_audit --local --skip-editable $(AUDIT_IGNORED) --progress-spinner off

clean: ## Remove build artifacts and caches
	rm -rf build dist .pytest_cache .ruff_cache htmlcov .coverage .coverage.* coverage.xml src/*.egg-info
	find $(SOURCES) -name __pycache__ -type d -prune -exec rm -rf {} +

build: ## Build the sdist and wheel
	rm -rf build dist
	$(PYTHON) -m build
	$(PYTHON) -m twine check dist/*

# --no-project stops uv from syncing this checkout, so the smoke installs and
# runs only the built wheel and its declared dependencies. The skills check
# catches a wheel that omits the runtime files the agent mounts.
smoke: build ## Run the built wheel's console script in a fresh environment
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl super-bee --version
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl super-bee --help
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl python scripts/check_wheel_skills.py

test: ## Run the test suite
	$(PYTHON_EXE) -m pytest $(PYTEST_ARGS)

test-coverage: ## Run tests with a coverage report
	$(PYTHON_EXE) -m pytest $(PYTEST_ARGS) --cov --cov-report=term-missing --cov-report=xml --cov-report=html

check: format-check lint lint-yaml docstring-check type-check test ## Run the fast local checks

check-full: format-check lint lint-yaml docstring-check type-check check-repo audit smoke test-coverage ## Run the full local CI gate
