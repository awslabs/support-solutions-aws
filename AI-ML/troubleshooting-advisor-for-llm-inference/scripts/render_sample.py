# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Render sample emails (with illustrative numbers) into docs/, using the real renderer."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from tal_advisor.handlers.incident_handler import _sample_result  # noqa: E402
from tal_advisor.report import render_incident, render_recovery  # noqa: E402

DOCS = os.path.join(os.path.dirname(__file__), "..", "docs")
LINKS = [("Investigation dashboard", "https://console.aws.amazon.com/cloudwatch/home#dashboards/dashboard/<PREFIX>-investigation"),
         ("Bedrock service quotas", "https://console.aws.amazon.com/servicequotas/home/services/bedrock/quotas")]
inc = {"incident_id": "sample", "subject": "<MODEL_ID>", "opened_at": "2030-01-01T12:00:00+00:00", "recovered_at": "2030-01-01T12:21:00+00:00",
       "duration_s": 1260, "alarms": ["<PREFIX>-<MODEL>-throttles"]}
res = _sample_result()
healthy = {**res, "diagnosis": {**res["diagnosis"], "class": "HEALTHY", "label": "No anomaly detected", "summary": "No anomaly versus the recent baseline.",
                                "ruled_out": [], "candidates": [], "caveats": []}}
out = {"sample-incident-email": render_incident("open", inc, res, res["plan"], LINKS), "sample-recovery-email": render_recovery(inc, res, healthy, LINKS)}
for name, r in out.items():
    for ext, key in (("html", "html"), ("txt", "text")):
        with open(os.path.join(DOCS, f"{name}.{ext}"), "w") as f:
            f.write(r[key] + "\n")
print("wrote", ", ".join(out))
