# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Text shared by the notifier plug-ins."""

from typing import List

from .base import Finding, sort_findings


def finding_line(finding: Finding) -> str:
    line = (f'[{finding.severity}] {finding.title} - account {finding.account_id}, {finding.region}, '
            f'{finding.service_code} {finding.quota_code}, {finding.utilization:.1f}% used')
    if finding.workloads:
        line += f' (workloads: {", ".join(finding.workloads)})'
    return line


def subject(findings: List[Finding]) -> str:
    top = sort_findings(findings)[0].severity
    return f'Multi-Account Quota Agent: {len(findings)} quota finding(s), highest {top}'


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3] + '...'
