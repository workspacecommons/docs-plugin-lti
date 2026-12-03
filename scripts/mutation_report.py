"""Turn the results of mutmut in the working directory into the mutation report.

The report is ``{"killed": int, "survivors": [{"file", "line", "description",
"covered"}]}``, printed on stdout, for the mutants matching the selectors listed
in the file given as argument (``--survivors`` lists the survivors instead). A
mutant that times out counts as killed.
"""

import fnmatch
import json
import subprocess
import sys

KILLED = {"killed", "timeout", "segfault", "caught by type check"}
SURVIVED = {"survived", "no tests"}


def mutmut(*args):
    """Output of a mutmut command."""
    done = subprocess.run(
        [sys.executable, "-m", "mutmut", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def source_line(file, name, removed):
    """Line of the changed statement: mutmut's diff only counts from the function."""
    function = name.split("__mutmut_")[0].rpartition(".")[2].removeprefix("x_").rpartition("ǁ")[2]
    with open(file, encoding="utf-8") as source:
        lines = [text.strip() for text in source]
    start = next((i for i, text in enumerate(lines) if text.startswith(f"def {function}(")), 0)
    return next((i + 1 for i in range(start, len(lines)) if lines[i] == removed), start + 1)


def survivor(name, status):
    """The file, line and change of a surviving mutant, from its diff."""
    diff = mutmut("show", name).splitlines()
    file = next(l[4:] for l in diff if l.startswith("--- ")).strip()
    removed = next((l[1:].strip() for l in diff if l.startswith("-") and not l.startswith("---")), "")
    added = next((l[1:].strip() for l in diff if l.startswith("+") and not l.startswith("+++")), "")
    return {
        "file": f"backend/{file}",
        "line": source_line(file, name, removed),
        "description": f"`{removed}` became `{added}`" if added else f"`{removed}` removed",
        "covered": status != "no tests",
    }


def results(selectors_file):
    """(name, status) of the mutants matching the selectors listed in the file."""
    with open(selectors_file, encoding="utf-8") as listed:
        selectors = listed.read().split()
    for entry in mutmut("results", "--all", "true").splitlines():
        name, _, status = entry.strip().partition(": ")
        if any(fnmatch.fnmatchcase(name, selector) for selector in selectors):
            yield name, status


def main(selectors_file, survivors_only):
    """Print the report, or just the names of the survivors to test again."""
    if survivors_only:
        for name, status in results(selectors_file):
            if status in SURVIVED:
                print(name)
        return
    killed, survivors = 0, []
    for name, status in results(selectors_file):
        if status in KILLED:
            killed += 1
        elif status in SURVIVED:
            survivors.append(survivor(name, status))
    if not killed and not survivors:
        sys.exit("mutmut produced no result")
    json.dump({"killed": killed, "survivors": survivors}, sys.stdout)


main(sys.argv[1], "--survivors" in sys.argv)
