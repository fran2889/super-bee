.DEFAULT_GOAL := help
PYTHON ?= python3
# uv resolves a bare --python name itself and may pick its own managed Python,
# so resolve the path and keep the smoke on the build interpreter.
PYTHON_EXE = $(shell $(PYTHON) -c 'import sys; print(sys.executable)')
ACTIONLINT ?= actionlint
LYCHEE ?= lychee
ZIZMOR ?= zizmor
SOURCES := src/super_bee tests scripts

.PHONY: help install sync format format-check lint lint-fix test coverage build audit workflow-lint workflow-security doc-links check-repo smoke clean check check-full

help: ## Show this help
	@echo "Usage: make <target>"
	@echo
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: sync ## Install the package and development tools with uv

sync: ## Install everything from uv.lock, failing if the lockfile is stale
	uv sync --locked

format: ## Format the code with ruff
	$(PYTHON) -m ruff format $(SOURCES)

format-check: ## Check formatting
	$(PYTHON) -m ruff format --check $(SOURCES)

lint: ## Lint with ruff
	$(PYTHON) -m ruff check $(SOURCES)

lint-fix: ## Lint and apply safe fixes
	$(PYTHON) -m ruff check --fix $(SOURCES)

test: ## Run the test suite
	$(PYTHON) -m pytest

coverage: ## Run tests with a coverage report
	$(PYTHON) -m pytest --cov --cov-report=term-missing --cov-report=xml --cov-report=html

build: ## Build the sdist and wheel
	rm -rf build dist
	$(PYTHON) -m build
	$(PYTHON) -m twine check dist/*

# Two passes, because neither alone is enough. Given a project path, pip-audit
# resolves `[project.dependencies]` only, so every tool installed from the dev
# group is invisible to it. `--local` audits what is actually installed, which
# in CI is this job's own environment. `--strict` is on the project pass alone:
# a dependency that will not resolve there means the project metadata is broken.
audit: ## Audit dependencies for known vulnerabilities
	$(PYTHON) -m pip_audit . --skip-editable --strict --progress-spinner off
	$(PYTHON) -m pip_audit --local --skip-editable --progress-spinner off

workflow-lint: ## Lint the workflow files with actionlint
	$(ACTIONLINT)

workflow-security: ## Audit the workflows with zizmor
	$(ZIZMOR) .

doc-links: ## Check documentation links with lychee
	$(LYCHEE) --config .lychee.toml '*.md' docs .github

check-repo: workflow-lint workflow-security doc-links ## Run the workflow and link checks

# --no-project stops uv from syncing this checkout, so the smoke installs and
# runs only the built wheel and its declared dependencies. The skills check
# catches a wheel that omits the runtime files the agent mounts.
smoke: build ## Run the built wheel's console script in a fresh environment
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl super-bee --version
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl super-bee --help
	uv run --no-project --python "$(PYTHON_EXE)" --with dist/*.whl python -c "from importlib.resources import files; p = files('super_bee') / 'skills' / 'SOURCE.md'; raise SystemExit(0 if p.is_file() else p)"

clean: ## Remove build artifacts and caches
	rm -rf build dist .pytest_cache .ruff_cache htmlcov .coverage coverage.xml

check: format-check lint test ## Run the fast local checks

check-full: format-check lint check-repo coverage smoke audit ## Run the full local CI gate
