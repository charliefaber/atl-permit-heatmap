# Pipeline entry points. Uses the project venv directly (in a new PowerShell window
# `python` may be Anaconda, which has no uv). Recipes work under both cmd and sh.
ifeq ($(OS),Windows_NT)
PY := ".venv/Scripts/python.exe"
else
PY := .venv/bin/python
endif
TIER ?= 2
ARGS ?=

.PHONY: setup snapshot archive archive-status archive-check backup reference parse merge score export dev web-build docker build test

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

export:              ## Phase 3: -> web/public/data/, logs/export_report.md
	$(PY) -m pipeline.export

web/node_modules/.package-lock.json: web/package.json
	cd web && npm install

web/public/data/manifest.json:
	$(PY) -m pipeline.export

dev: web/node_modules/.package-lock.json web/public/data/manifest.json   ## Phase 4: local map at http://localhost:5173/
	cd web && npm run dev

web-build: web/node_modules/.package-lock.json export   ## static site in web/dist/, component in web/dist/lib/
	cd web && npm run build

site: web/node_modules/.package-lock.json web/public/data/manifest.json   ## public site (no builder) in web/dist-public/: make site BASE_PATH=/atl-permits/
	cd web && npm run build:public

docker: web/public/data/manifest.json   ## static build served by nginx at http://localhost:8080/
	docker compose up --build -d

build: parse merge score export

test:
	$(PY) -m pytest -q
