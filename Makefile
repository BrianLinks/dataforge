.PHONY: test lint check check-strict
test:
	PYTHONPATH=src python3 -m unittest discover -s tests -t .
lint:
	ruff check src tests && mypy src
check:            # everything runnable here; skipped tools are reported, not hidden
	python3 scripts/release_check.py
check-strict:     # use before releasing: a missing tool counts as a failure
	python3 scripts/release_check.py --strict
