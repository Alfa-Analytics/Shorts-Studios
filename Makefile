# Targets mirror make.ps1 (this Windows PC has no GNU make: use `.\make.ps1 <target>`).
VIDEO ?=
URL ?=

.PHONY: setup doctor run review test update-ytdlp cleanup

setup:
	uv sync
	uv sync --project workers/asr
	uv sync --project workers/tts
	npm install --no-fund --no-audit
	npx hyperframes telemetry disable
	test -d .claude/skills/hyperframes || (mkdir -p .claude/skills && cp -r node_modules/hyperframes/dist/skills/* .claude/skills/)
	deno --version || winget install --id DenoLand.Deno -e --accept-source-agreements --accept-package-agreements
	@test -f .env || cp .env.example .env

doctor:
	uv run python -m pipeline doctor

run:
	uv run python -m pipeline run --url "$(URL)"

review:
	uv run python -m pipeline review --video $(VIDEO)

test:
	uv run python -m pytest

update-ytdlp:
	uv lock --upgrade-package yt-dlp --exclude-newer-package "yt-dlp=$$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	uv sync

cleanup:
	uv run python -m pipeline cleanup
