"""Add up mutation reports: ``mutation_merge.py REPORT.json...`` prints the sum."""

import json
import sys

killed, survivors = 0, []
for path in sys.argv[1:]:
    with open(path, encoding="utf-8") as report_file:
        report = json.load(report_file)
    killed += report["killed"]
    survivors += report["survivors"]
json.dump({"killed": killed, "survivors": survivors}, sys.stdout)
