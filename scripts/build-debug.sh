#!/bin/bash
set -e

echo "=== Building DeskHop with DEBUG enabled ==="

# Clean build directory to ensure fresh build
rm -rf build
mkdir -p build

# Compute build ID from git
BUILD_ID="$(git rev-parse --short HEAD)"
if ! git diff-index --quiet HEAD --; then
  BUILD_ID="${BUILD_ID}-dirty"
fi
echo "Build ID: ${BUILD_ID}"

# Build with DH_DEBUG flag using docker
docker-compose -f misc/docker.yml run --rm build_container sh -c "\
  cmake -S . -B build -DDH_DEBUG=ON -DDH_BUILD_ID=${BUILD_ID} && \
  cmake --build build"

echo "=== Debug build complete ==="
echo "Output: build/deskhop.uf2"
echo "Size: $(ls -lh build/deskhop.uf2 | awk '{print $5}')"
