"""Select the functions a change touches, as mutmut selectors.

``changes FILE...`` (on the host) prints, as JSON, the lines each file has
changed since MUTATION_BASE, HEAD by default (null for an untracked file, which counts as changed
whole). ``select CHANGES.json [--all]`` (in the container, whose interpreter
reads Docs' syntax) prints the selector of every function that has a changed
line, or of every function with ``--all``. mutmut names the mutants of
``lti/x.py`` ``lti.x.x_<function>__mutmut_<n>``, and those of a method
``lti.x.xǁ<Class>ǁ<method>__mutmut_<n>``.
"""

import ast
import json
import os
import subprocess
import sys


def changed_lines(file):
    """Line numbers changed in ``file`` since MUTATION_BASE (HEAD), or None when untracked."""
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", file], capture_output=True, check=False
    )
    if tracked.returncode:
        return None
    diff = subprocess.run(
        ["git", "diff", "-U0", os.environ.get("MUTATION_BASE", "HEAD"), "--", file],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    lines = set()
    for text in diff.splitlines():
        if text.startswith("@@"):
            start, _, count = text.split("+")[1].split(" ")[0].partition(",")
            lines.update(range(int(start), int(start) + int(count or 1)))
    return sorted(lines)


def functions(tree):
    """(selector, first line, last line) of the functions mutmut mutates."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield f"x_{node.name}", node.lineno, node.end_lineno
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"xǁ{node.name}ǁ{sub.name}", sub.lineno, sub.end_lineno


def select(changes, everything):
    """Print the selectors; the files are read relative to ``backend/``."""
    for file, lines in changes.items():
        path = file.removeprefix("backend/")
        module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
        with open(path, encoding="utf-8") as source:
            tree = ast.parse(source.read())
        for selector, first, last in functions(tree):
            if everything or lines is None or any(first <= n <= last for n in lines):
                print(f"{module}.{selector}__mutmut_*")


if sys.argv[1] == "changes":
    json.dump({file: changed_lines(file) for file in sys.argv[2:]}, sys.stdout)
else:
    with open(sys.argv[2], encoding="utf-8") as changes_file:
        select(json.load(changes_file), "--all" in sys.argv)
