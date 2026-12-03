"""Turn the Stryker report of the frontend into the mutation report.

Usage: mutation_front_report.py STRYKER_REPORT.json (from ``frontend/``)

The report is ``{"killed": int, "survivors": [{"file", "line", "description",
"covered"}]}``, printed on stdout. A mutant that times out counts as killed;
the ones Stryker ignored or could not build are left out.
"""

import json
import sys

KILLED = {"Killed", "Timeout"}
SURVIVED = {"Survived", "NoCoverage"}


def original(lines, location):
    """The text a mutant replaces."""
    start, end = location["start"], location["end"]
    if start["line"] == end["line"]:
        return lines[start["line"] - 1][start["column"] - 1 : end["column"] - 1].strip()
    return lines[start["line"] - 1][start["column"] - 1 :].strip()


def main(report_path):
    with open(report_path, encoding="utf-8") as report_file:
        files = json.load(report_file)["files"]
    killed, survivors = 0, []
    for file, data in files.items():
        with open(file, encoding="utf-8") as source:
            lines = source.read().split("\n")
        for mutant in data["mutants"]:
            if mutant["status"] in KILLED:
                killed += 1
            elif mutant["status"] in SURVIVED:
                was = original(lines, mutant["location"])
                became = (mutant.get("replacement") or "").replace("\n", " ")
                survivors.append(
                    {
                        "file": f"frontend/{file}",
                        "line": mutant["location"]["start"]["line"],
                        "description": f"`{was[:80]}` became `{became[:80]}`",
                        "covered": mutant["status"] != "NoCoverage",
                    }
                )
    json.dump({"killed": killed, "survivors": survivors}, sys.stdout)


main(sys.argv[1])
