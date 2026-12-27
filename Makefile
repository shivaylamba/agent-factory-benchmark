.PHONY: setup test lint smoke bench report replay
setup:
	uv sync
	uv run cnf repo prepare
test:
	uv run pytest -q -n 4
lint:
	uv run ruff check .
smoke:
	uv run cnf smoke
bench:
	uv run cnf matrix
report:
	uv run cnf report --runs runs/ --out reports/
replay:
	uv run cnf replay --runs replay/ --out reports/replay/
