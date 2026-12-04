# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared state for one verification run."""

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .audit import AuditProbe
from .cognito import TestUser, TestUsers
from .http import Api

ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/")


@dataclass
class Settings:
    stack: str
    region: str
    outputs: Dict[str, str]
    origin: str
    hub_account_id: str
    spoke_stack: str
    spoke_role_arn: str = ""
    audit_wait_s: float = 5.0
    archive_wait_s: float = 180.0
    cloudtrail_wait_s: float = 600.0
    fleet_wait_s: float = 90.0
    update_spoke: bool = True
    spoke_external_id: str = ""     # the id the spoke demo stack was deployed with; the account is registered with it
    organization_id: str = ""       # --organization-id: an AWS organization id (o-...) for the import round trip
    org_reader_role_arn: str = ""   # --org-reader-role-arn: the organization reader role in the discovery account
    org_external_id: str = ""       # --org-external-id: the organization-wide external id of that role (16-64 characters)
    org_sync_wait_s: float = 300.0  # how long a sync of the round trip may take
    workload_wait_s: float = 180.0  # how long a scan may take to show up in a workload dashboard
    metrics_wait_s: float = 300.0   # how long CloudWatch may take to list the Bedrock metrics of the configured model
    test_alarm_notification: bool = False   # --test-alarm-notification: force one alarm into ALARM to prove the alert topic accepts CloudWatch


@dataclass
class Ctx:
    settings: Settings
    session: Any                   # boto3.Session with the operator's credentials
    api: Api
    users: TestUsers
    audit: AuditProbe
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    state: Dict[str, Any] = field(default_factory=dict)
    cleanups: List[Callable[[], None]] = field(default_factory=list)
    _clients: Dict[str, Any] = field(default_factory=dict)

    def client(self, service: str):
        if service not in self._clients:
            self._clients[service] = self.session.client(service, region_name=self.settings.region)
        return self._clients[service]

    def user(self, role: str) -> TestUser:
        return self.users.users[role]

    def token(self, role: str) -> str:
        return self.user(role).id_token

    def output(self, key: str) -> str:
        value = self.settings.outputs.get(key)
        if not value:
            from .framework import CheckSkipped
            raise CheckSkipped(f"stack output {key} is not present")
        return value

    def need(self, key: str, because: str) -> Any:
        """A value an earlier check produced; skip this check when that one did not."""
        if key not in self.state:
            from .framework import CheckSkipped
            raise CheckSkipped(f"needs {because}, which did not complete")
        return self.state[key]

    def lambda_config(self) -> Dict[str, Any]:
        if "lambda_config" not in self.state:
            self.state["lambda_config"] = self.client("lambda").get_function_configuration(
                FunctionName=self.output("AgentFunctionName"))
        return self.state["lambda_config"]


def pick_spoke_role_arn(outputs: Dict[str, str], override: str = "") -> Optional[str]:
    """The role ARN output of the spoke demo stack, unless given explicitly."""
    if override:
        return override
    arns = [v for v in outputs.values() if ROLE_ARN.match(v)]
    return arns[0] if len(arns) == 1 else None
