.PHONY: test lint
test:
	PYTHONPATH=src python3 -m unittest discover -s tests -t .
lint:
	ruff check src tests && mypy src
