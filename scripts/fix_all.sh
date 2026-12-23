#!/bin/bash
# Repairs an existing installation: audio, Python packages, models.
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
SKIP_OLLAMA=1 bash setup.sh
