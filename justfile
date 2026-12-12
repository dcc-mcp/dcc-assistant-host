set windows-shell := ["pwsh", "-NoProfile", "-Command"]

default:
    @just --list

test:
    python -m unittest discover -s tests -v

lint:
    ruff check .
    ruff format --check .

check: lint test

package:
    python -m build
