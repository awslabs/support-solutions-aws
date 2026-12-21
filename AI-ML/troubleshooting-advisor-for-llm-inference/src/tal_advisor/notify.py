# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Email delivery through Amazon SES. One message per recipient so one unverified address cannot block the rest."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

_ADDR = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


@dataclass
class SendResult:
    sent: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def mask(addr: str) -> str:
    """j***@example.com: enough to recognise a recipient in logs and tool output without writing the full address."""
    local, at, domain = addr.partition("@")
    return f"{local[:1]}***@{domain}" if at else "***"


def redact(text: str) -> str:
    """Mask every address inside free text, for example an SES error that names the unverified identity."""
    return _ADDR.sub(lambda m: mask(m.group(0)), text)


def masked(res: "SendResult") -> dict:
    """A SendResult that is safe to log or return to a tool caller."""
    return {"sent": [mask(a) for a in res.sent], "failed": {mask(a): redact(e) for a, e in res.failed.items()}}


def get_recipients(ssm, param: str) -> list[str]:
    try:
        v = json.loads(ssm.get_parameter(Name=param)["Parameter"]["Value"])
        return [x.strip() for x in v if isinstance(x, str) and "@" in x]
    except Exception:  # noqa: BLE001
        return []


def set_recipients(ssm, param: str, recipients: list[str]) -> None:
    ssm.put_parameter(Name=param, Type="String", Overwrite=True, Value=json.dumps(sorted(set(recipients))))


def send(sesv2, sender: str, recipients: list[str], rendered: dict) -> SendResult:
    res = SendResult()
    for to in recipients:
        try:
            sesv2.send_email(FromEmailAddress=sender, Destination={"ToAddresses": [to]},
                             Content={"Simple": {"Subject": {"Data": rendered["subject"], "Charset": "UTF-8"},
                                                 "Body": {"Html": {"Data": rendered["html"], "Charset": "UTF-8"},
                                                          "Text": {"Data": rendered["text"], "Charset": "UTF-8"}}}})
            res.sent.append(to)
        except Exception as e:  # noqa: BLE001 - report, never raise: email failure must not lose the incident
            res.failed[to] = f"{type(e).__name__}: {e}"[:300]
    return res
