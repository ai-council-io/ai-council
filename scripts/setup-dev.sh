#!/usr/bin/env bash
set -euo pipefail

# Developer environment setup script
echo "Setting up AI Council development environment..."

# Check prerequisites
command -v uv >/dev/null 2>&1 || { echo "uv is required. Install: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "docker is required."; exit 1; }
command -v buf >/dev/null 2>&1 || echo "Warning: buf not installed. Proto generation won't work."

# Install dependencies
echo "Installing Python dependencies..."
uv sync

# Generate proto stubs
if command -v buf >/dev/null 2>&1; then
    echo "Generating proto stubs..."
    bash scripts/gen-proto.sh
fi

# Start infrastructure
echo "Starting infrastructure services..."
docker compose -f infrastructure/docker-compose.infra.yml up -d

echo ""
echo "Development environment ready!"
echo "  Infrastructure: docker compose -f infrastructure/docker-compose.infra.yml ps"
echo "  Run tests: uv run pytest tests/unit/"
echo "  Full stack: docker compose -f infrastructure/docker-compose.yml up"
