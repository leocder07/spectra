#!/usr/bin/env bash
set -euo pipefail

python -m venv /srv/worker/venv
/srv/worker/venv/bin/pip install httpx
cp worker.py /srv/worker/
