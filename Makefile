# Pipeline entry points. On Windows without make, run the commands directly
# using the project environment directly: .venv\Scripts\python.exe -m pipeline.<module>.
# (In a new PowerShell window `python` may be Anaconda, which has no uv.)
PY := uv run python
TIER ?= 2
ARGS ?=

.PHONY: setup snapshot archive archive-status archive-check backup reference parse merge score build test

setup:
	uv sync
	uv run python -m playwright install chromium

snapshot:            ## tier 1: open data full snapshot
	$(PY) -m pipeline.snapshot_opendata

archive:             ## tiers 2-5: make archive TIER=3 ARGS="--max-records 100"
	$(PY) -m pipeline.archive_accela --tier $(TIER) $(ARGS)

archive-status:
	$(PY) -m pipeline.archive_accela --status

archive-check:       ## 0c: writes docs/ARCHIVE_CHECK.md
	$(PY) -m pipeline.archive_check

backup:              ## copy data/raw to BACKUP_DIR and verify checksums (run daily)
	$(PY) -m pipeline.backup

reference:           ## one-time: boundaries + CPI into pipeline/reference (committed)
	$(PY) -m pipeline.fetch_reference

parse:               ## Phase 1: archive -> data/parsed/*.parquet, logs/field_inventory.md
	$(PY) -m pipeline.parse

merge:               ## Phase 1: -> data/permits.parquet + .duckdb, logs/merge_report.md (geocodes via Census, cached)
	$(PY) -m pipeline.merge

score:               ## Phase 2: -> data/scores/, docs/VALIDATION.md
	$(PY) -m pipeline.score

build: parse merge score

test:
	uv run pytest -q
