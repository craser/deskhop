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
# Recorded by build() alongside the artifact so `flash --skip-build` can
# read back the id that was actually baked into UF2_PATH, instead of
# re-deriving one from git that may no longer describe the working tree
# (see read_build_id()).
BUILD_ID_PATH = os.path.join(REPO_ROOT, "build_debug", "build_id")


class BuildError(Exception):
    pass


def format_build_id(sha, dirty):
    return sha + "-dirty" if dirty else sha


def git_build_id():
    """Derives the build id from the current git tree. Raises BuildError
    (not subprocess.CalledProcessError) if git itself fails, so every
    caller gets the same clean "BUILD FAILED: ..." / exit 1 contract as
    every other failure in this module, rather than a bare traceback --
    this is reachable directly from `flash --skip-build` outside any
    other try/except."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=True,
        ).stdout.strip()

        dirty = len(subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=True,
        ).stdout) > 0
    except subprocess.CalledProcessError as exc:
        raise BuildError("could not determine the git build id: %s" % exc)
    except OSError as exc:
        raise BuildError("git binary not found or not executable: %s" % exc)

    return format_build_id(sha, dirty)


def read_build_id():
    """Reads the build id build() recorded alongside its artifact.

    `flash --skip-build` uses this instead of calling git_build_id() fresh:
    if the working tree changed since the last build (even one file), a
    freshly-derived id no longer matches what is actually baked into
    UF2_PATH. The board then correctly comes back reporting the OLD
    (matching) id, and a comparison against the freshly-derived (now
    different) id produces a false "the flash did not take effect"
    accusation about a flash that actually worked -- and aborts before the
    second board, leaving the pair mismatched.

    Raises BuildError if the file is missing (e.g. build_debug/ was wiped,
    or nothing has been built yet) rather than silently falling back to
    git_build_id(), which would reintroduce exactly that bug.
    """
    if not os.path.exists(BUILD_ID_PATH):
        raise BuildError(
            "No recorded build id at %s. --skip-build needs a previous "
            "successful build to read the id from -- run `dhctl build` "
            "(or `flash` without --skip-build) first." % BUILD_ID_PATH)

    with open(BUILD_ID_PATH) as fh:
        return fh.read().strip()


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

    # Recorded alongside the artifact so a later `flash --skip-build` can
    # read back the id actually baked into this UF2_PATH -- see
    # read_build_id().
    with open(BUILD_ID_PATH, "w") as fh:
        fh.write(build_id)

    return build_id
