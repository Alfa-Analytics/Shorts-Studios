@echo off
rem Shorts Studio: paste a YouTube URL, get one short, watch it.
cd /d "%~dp0"
uv run python -m pipeline app
