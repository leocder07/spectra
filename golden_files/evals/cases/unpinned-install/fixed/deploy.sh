#!/usr/bin/env bash
set -euo pipefail

python -m venv /srv/worker/venv
/srv/worker/venv/bin/pip install "httpx==0.28.1"
cp worker.py /srv/worker/
