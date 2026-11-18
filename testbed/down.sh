#!/usr/bin/env bash
# Stop and remove the testbed (containers, network, Indy volume). Keeps ./local; rm -rf local to reset.
set -euo pipefail
cd "$(dirname "$0")/docker"
# .env may point at an agents.yml that no longer exists; fall back to the base file.
# --remove-orphans also removes agent containers not described by the files in use.
if [ ! -f agents.yml ]; then export COMPOSE_FILE=docker-compose.yml; fi
docker compose down -v --remove-orphans
