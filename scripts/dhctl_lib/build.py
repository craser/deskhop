"""Builds the firmware in the Docker container.

The build id is computed here on the host, because the build container has no
git binary. It is passed through as a CMake cache variable and reported back
by the firmware's whoami command, which is what lets the flash sequence prove
that the firmware now running is the firmware just built.
"""

import os
import subprocess
import shutil

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
UF2_PATH = os.path.join(REPO_ROOT, "build_debug", "deskhop.uf2")


class BuildError(Exception):
    pass


def format_build_id(sha, dirty):
    return sha + "-dirty" if dirty else sha


def git_build_id():
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()

    dirty = len(subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout) > 0

    return format_build_id(sha, dirty)


def build(debug=True):
    """Runs the Docker build. Returns the build id. Raises BuildError."""
    build_id = git_build_id()

    # Wipe build_debug to avoid stale CMake cache
    build_debug_path = os.path.join(REPO_ROOT, "build_debug")
    if os.path.exists(build_debug_path):
        shutil.rmtree(build_debug_path)
    os.makedirs(build_debug_path, exist_ok=True)

    if debug:
        cmake_flags = "-DDH_DEBUG=ON -DDH_BUILD_ID=%s" % build_id
    else:
        cmake_flags = ""

    cmd = [
        "docker-compose", "-f", "misc/docker.yml", "run", "--rm",
        "build_container", "sh", "-c",
        "cmake -S . -B build_debug %s && cmake --build build_debug" % cmake_flags,
    ]

    result = subprocess.run(cmd, cwd=REPO_ROOT)

    if result.returncode != 0:
        raise BuildError("Docker build failed. Is the Docker daemon running?")

    if not os.path.exists(UF2_PATH):
        raise BuildError("Build reported success but %s is missing" % UF2_PATH)

    return build_id
