.PHONY: install test lint clean

install:
	pip install -e ".[dev]"

test:
	pytest -v --tb=short

lint:
	python -m py_compile git_ghost/*.py

clean:
	rm -rf build/ dist/ *.egg-info git_ghost/__pycache__ tests/__pycache__
	find . -name "*.pyc" -delete
