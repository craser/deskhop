#!/bin/bash
set -e

echo "=== Building DeskHop with DEBUG enabled ==="

# Clean build directory to ensure fresh build
rm -rf build_debug
mkdir -p build_debug

# Compute build ID from git
BUILD_ID="$(git rev-parse --short HEAD)"
if [ -n "$(git status --porcelain)" ]; then
  BUILD_ID="${BUILD_ID}-dirty"
fi
echo "Build ID: ${BUILD_ID}"

# Build with DH_DEBUG flag using docker
docker-compose -f misc/docker.yml run --rm build_container sh -c "\
  cmake -S . -B build_debug -DDH_DEBUG=ON -DDH_BUILD_ID=${BUILD_ID} && \
  cmake --build build_debug"

echo "=== Debug build complete ==="
echo "Output: build_debug/deskhop.uf2"
echo "Size: $(ls -lh build_debug/deskhop.uf2 | awk '{print $5}')"
