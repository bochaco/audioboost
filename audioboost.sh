#!/usr/bin/env bash
# Launch AudioBoost from the project root
cd "$(dirname "$0")/src"
exec python3 main.py "$@"
