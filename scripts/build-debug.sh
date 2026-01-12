#!/bin/bash
set -e

echo "=== Building DeskHop with DEBUG enabled ==="

# Clean build directory to ensure fresh build
rm -rf build
mkdir -p build

# Build with DH_DEBUG flag using docker
docker-compose -f misc/docker.yml run --rm build_container bash -c "\
  cmake -S . -B build -DDH_DEBUG=ON && \
  cmake --build build"

echo "=== Debug build complete ==="
echo "Output: build/deskhop.uf2"
echo "Size: $(ls -lh build/deskhop.uf2 | awk '{print $5}')"
