"""
Tests for ``frontend/scripts/link-docs.sh``.

The script (run by frontend CI and locally to point the lint/test tooling at
a Docs checkout) checks that ``DOCS_DIR`` is a Docs checkout, links the
plugin's ``frontend/node_modules`` to the one of the Docs frontend
workspace and prints the install/lint/test commands. The tests run a copy of
the script in a temporary repository, never touching this one.

The script is bash; two levels up from ``frontend/scripts/`` it is the
repository root, so these tests use the same host-bash pattern as
``test_docs_images_script.py`` and skip in the backend test container (the
Docs ``app-dev`` image), which has only busybox ``sh``.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_DIR = Path(__file__).resolve().parents[3]
SCRIPT = REPO_DIR / "frontend" / "scripts" / "link-docs.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None,
    reason="frontend/scripts/link-docs.sh needs bash, absent in this container",
)


def make_repo(tmp):
    """A copy of the script in a repository layout under ``tmp``; its frontend dir."""
    scripts = Path(tmp) / "repo" / "frontend" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts / "link-docs.sh")
    return scripts.parent


def make_docs(tmp, name="docs"):
    """A minimal Docs checkout under ``tmp``; its path."""
    frontend = Path(tmp) / name / "src" / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text("{}")
    return frontend.parent.parent


def run_script(frontend_dir, docs_dir):
    """Run the script of ``frontend_dir`` against DOCS_DIR; return code and output."""
    result = subprocess.run(
        ["bash", str(frontend_dir / "scripts" / "link-docs.sh"), str(docs_dir)],
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def test_script_fails_when_docs_dir_is_not_a_docs_checkout():
    """
    A DOCS_DIR lacking ``src/frontend/package.json`` must abort with a
    descriptive error and a non-zero exit code, and link nothing.
    """
    with tempfile.TemporaryDirectory() as tmp:
        frontend = make_repo(tmp)
        empty_dir = Path(tmp) / "empty"
        empty_dir.mkdir()
        code, _stdout, stderr = run_script(frontend, empty_dir)
        assert not (frontend / "node_modules").is_symlink()
    assert code != 0
    assert "does not point at a Docs checkout" in stderr
    assert "package.json" in stderr


def test_script_links_node_modules_to_the_docs_checkout():
    """
    The plugin's ``frontend/node_modules`` becomes a link to the one of the
    Docs frontend workspace, so yarn finds the tools and Node, TypeScript and
    Vite resolve Docs' packages. The guidance is printed.
    """
    with tempfile.TemporaryDirectory() as tmp:
        frontend = make_repo(tmp)
        docs = make_docs(tmp)
        code, stdout, stderr = run_script(frontend, docs)
        link = frontend / "node_modules"
        assert link.is_symlink()
        assert Path(link.readlink()) == docs.resolve() / "src/frontend/node_modules"
    assert code == 0
    assert "yarn install" in stdout
    assert "yarn lint && yarn test" in stdout
    assert stderr == ""


def test_script_relinks_to_another_docs_checkout():
    """Run again, the script points the link at the new DOCS_DIR."""
    with tempfile.TemporaryDirectory() as tmp:
        frontend = make_repo(tmp)
        run_script(frontend, make_docs(tmp, "docs-a"))
        docs_b = make_docs(tmp, "docs-b")
        code, _stdout, _stderr = run_script(frontend, docs_b)
        target = Path((frontend / "node_modules").readlink())
    assert code == 0
    assert target == docs_b.resolve() / "src/frontend/node_modules"


def test_script_leaves_a_real_node_modules_alone():
    """
    A ``node_modules`` directory that is not a link is never replaced: the
    script fails and says so.
    """
    with tempfile.TemporaryDirectory() as tmp:
        frontend = make_repo(tmp)
        real = frontend / "node_modules"
        real.mkdir()
        (real / "kept").write_text("")
        code, _stdout, stderr = run_script(frontend, make_docs(tmp))
        assert (real / "kept").exists()
        assert not real.is_symlink()
    assert code != 0
    assert "node_modules" in stderr
