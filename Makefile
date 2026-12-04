IMAGE ?= yubi-bond-engine
PY ?= python3

.PHONY: run test local bench serve clean

# One command: build (tests gate the build) and run end-to-end on the sample data.
run:
	docker build -t $(IMAGE) . && docker run --rm $(IMAGE)

# Same without Docker (Python 3.12).
local: .venv
	.venv/bin/python -m pytest -q
	PYTHONPATH=src .venv/bin/python -m bondengine run --data data/sample --out out

test: .venv
	.venv/bin/python -m pytest -q

bench: .venv
	PYTHONPATH=src .venv/bin/python -m bondengine bench --size 50000

serve: .venv
	PYTHONPATH=src .venv/bin/python -m bondengine serve --port 8080

.venv: requirements.lock
	$(PY) -m venv .venv
	.venv/bin/pip install --require-hashes --no-deps -r requirements.lock
	touch .venv

clean:
	rm -rf .venv out .pytest_cache .hypothesis
