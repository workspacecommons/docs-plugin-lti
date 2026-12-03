"""
Tests for ``scripts/build-docs-images.sh``'s own input-validation logic.

The script (`make docs-images`) packs this repo's packages and builds Docs'
``impress:frontend-lti`` / ``impress:backend-lti`` images; the plan for that
target explicitly runs no build in this pass, so the full happy path (npm
pack, uv build, HTTP server, docker build) is not exercised by tests. What
the script can be tested on without touching the network or a Docker daemon
is the fail-fast validation it performs *before* any of those steps: it
requires several environment variables and a DOCS_DIR that looks like a Docs
checkout, and must exit non-zero with a clear message instead of running a
build command.

The script is bash (shebang ``#!/usr/bin/env bash``, ``${BASH_SOURCE[0]}``);
``make docs-images`` invokes it on the host, so these tests run it with the
host's bash and skip in the backend test container (the Docs ``app-dev``
image), which has only busybox ``sh`` and cannot run the script.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parents[3]
SCRIPT = BASE_DIR / "scripts" / "build-docs-images.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None,
    reason="scripts/build-docs-images.sh needs bash, absent in this container",
)


def run_script(env):
    """Run the build script with only the given environment; return exit + stderr."""
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.returncode, result.stderr


def test_script_fails_when_docs_dir_is_not_set():
    """
    Without DOCS_DIR the script must fail fast (before any build step) with a
    message pointing at the variable, rather than pack or build anything.
    """
    code, stderr = run_script({})
    assert code != 0
    assert "DOCS_DIR" in stderr


def test_script_fails_when_docs_dir_is_not_a_docs_checkout():
    """
    A DOCS_DIR that lacks the ``src/frontend/Dockerfile`` a Docs checkout has
    must abort with a descriptive error and a non-zero exit code, still
    without reaching the pack/build commands.
    """
    with tempfile.TemporaryDirectory() as empty_dir:
        env = {
            "DOCS_DIR": empty_dir,
            "COMPOSE": "docker compose -f /nonexistent --project-directory /nonexistent",
            "BACKEND_DIR": "/nonexistent/backend",
            "MOUNT_TARGET": "/plugins/backend",
            "DIST_DIR": "/nonexistent/dist",
        }
        code, stderr = run_script(env)
    assert code != 0
    assert "does not point at a Docs checkout" in stderr
