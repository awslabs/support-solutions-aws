# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Names the model, organization, workload and scale checks share with the backend and the stack: routes, field names, audit actions,
metric names and stack outputs. Constants only; nothing here imports AWS or HTTP code.

A test (tests/test_r2_checks.py) proves every route below is in the Lambda route table and every
audit action is in the backend's audit/events.py, so a rename in the backend cannot leave a check calling something gone.
"""

# Selector values of POST /accounts/resolve, GET /accounts?... and the "accounts" lists of /query, /pipeline and workloads.
SELECT_ALL = "*"
SELECT_HUB = "self"

# Routes added by the organization and workload features. {id} stands for any path parameter, as in plan.API.
ROUTE_MODEL = ("GET", "/model")
ROUTE_ACCOUNTS_SUMMARY = ("GET", "/accounts/summary")
ROUTE_ACCOUNTS_RESOLVE = ("POST", "/accounts/resolve")
ROUTE_ORGANIZATIONS = ("GET", "/organizations")
ROUTE_ORGANIZATION_GET = ("GET", "/organizations/{id}")
ROUTE_ORGANIZATION_PUT = ("PUT", "/organizations/{id}")
ROUTE_ORGANIZATION_DELETE = ("DELETE", "/organizations/{id}")
ROUTE_ORGANIZATION_OUS = ("GET", "/organizations/{id}/ous")
ROUTE_ORGANIZATION_SYNC = ("POST", "/organizations/{id}/sync")
ROUTE_ORGANIZATION_VERIFY = ("POST", "/organizations/{id}/verify")
ROUTE_WORKLOADS_LIST = ("GET", "/workloads")
ROUTE_WORKLOADS_CREATE = ("POST", "/workloads")
ROUTE_WORKLOAD_UPDATE = ("PUT", "/workloads/{id}")
ROUTE_WORKLOAD_DELETE = ("DELETE", "/workloads/{id}")
ROUTE_WORKLOAD_DASHBOARD = ("GET", "/workloads/{id}/dashboard")

ADDED_ROUTES = (
    ROUTE_MODEL, ROUTE_ACCOUNTS_SUMMARY, ROUTE_ACCOUNTS_RESOLVE, ROUTE_ORGANIZATIONS, ROUTE_ORGANIZATION_GET,
    ROUTE_ORGANIZATION_PUT, ROUTE_ORGANIZATION_DELETE, ROUTE_ORGANIZATION_OUS, ROUTE_ORGANIZATION_SYNC,
    ROUTE_ORGANIZATION_VERIFY, ROUTE_WORKLOADS_LIST, ROUTE_WORKLOADS_CREATE, ROUTE_WORKLOAD_UPDATE,
    ROUTE_WORKLOAD_DELETE, ROUTE_WORKLOAD_DASHBOARD,
)

# Request fields (what the handlers read).
ORGANIZATION_BODY_FIELDS = (
    "alias", "discovery_account_id", "discovery_account_kind", "discovery_role_arn", "include_ou_ids", "exclude_ou_ids", "exclude_account_ids",
    "include_management_account", "default_regions", "default_allowed_groups", "rules", "sync_enabled", "external_id",
)
ORGANIZATION_SYNC_FIELDS = ("verify", "confirm_departures", "confirm_group_widening", "import")
WORKLOAD_BODY_FIELDS = (
    "name", "description", "services", "accounts", "regions", "allowed_groups", "watch_threshold_pct", "scan_enabled",
)
ACCOUNTS_LIST_QUERY = ("limit", "next_token", "q", "org_id", "ou_id", "status", "source")

# Audit actions added by the organization and workload features; the strings of audit/events.py.
AUDIT_ORGANIZATIONS_REGISTERED = "organizations.registered"
AUDIT_ORGANIZATIONS_REMOVED = "organizations.removed"
AUDIT_ORGANIZATIONS_SYNC_REQUESTED = "organizations.sync_requested"
AUDIT_ORGANIZATIONS_SYNCED = "organizations.synced"
AUDIT_ORGANIZATIONS_VERIFIED = "organizations.verified"
AUDIT_WORKLOADS_CREATED = "workloads.created"
AUDIT_WORKLOADS_UPDATED = "workloads.updated"
AUDIT_WORKLOADS_DELETED = "workloads.deleted"
AUDIT_MODEL_PROBE = "model.probe"

ADDED_AUDIT_ACTIONS = (
    AUDIT_ORGANIZATIONS_REGISTERED, AUDIT_ORGANIZATIONS_REMOVED, AUDIT_ORGANIZATIONS_SYNC_REQUESTED,
    AUDIT_ORGANIZATIONS_SYNCED, AUDIT_ORGANIZATIONS_VERIFIED, AUDIT_WORKLOADS_CREATED, AUDIT_WORKLOADS_UPDATED,
    AUDIT_WORKLOADS_DELETED, AUDIT_MODEL_PROBE,
)

# CloudWatch metrics of the backend, namespace QuotaMonitor/Agent.
METRICS_NAMESPACE = "QuotaMonitor/Agent"
METRIC_MODEL_CONFIG_ERROR = "ModelConfigError"
METRIC_MODEL_FEATURE_DEGRADED = "ModelFeatureDegraded"
METRIC_ORG_SYNC_DURATION_MS = "OrgSyncDurationMs"
METRIC_ORG_SYNC_FAILED = "OrgSyncFailed"
METRIC_FLEET_SCAN_TRUNCATED = "FleetScanTruncated"
METRIC_FLEET_SCAN_TARGETS_PLANNED = "FleetScanTargetsPlanned"
METRIC_FLEET_SCAN_TARGETS_SKIPPED = "FleetScanTargetsSkipped"
METRIC_FLEET_SCAN_TARGETS_UNREACHABLE = "FleetScanTargetsUnreachable"

# Stack outputs added by the model feature. The first two are required outputs of verify_deployment.
OUTPUT_EFFECTIVE_MODEL_ID = "EffectiveModelId"
OUTPUT_EFFECTIVE_PROACTIVE_MODEL_ID = "EffectiveProactiveModelId"
OUTPUT_ORG_SYNC_FUNCTION_NAME = "OrgSyncFunctionName"
OUTPUT_ORG_ONBOARDING_TEMPLATE = "OrgOnboardingTemplate"
OUTPUT_EXTERNAL_ID_PARAMETER_PREFIX = "ExternalIdParameterPrefix"

# Values of auth.denied.details.attempted that the organization and workload features add.
ATTEMPT_ORGANIZATIONS_REGISTER = "organizations.register"
ATTEMPT_WORKLOADS_CREATE = "workloads.create"

# Error codes the checks match on.
ERROR_ORGANIZATIONS_DISABLED = "organizations_disabled"
ERROR_REVISION_CONFLICT = "revision_conflict"
ERROR_WORKLOAD_NOT_FOUND = "workload_not_found"
ERROR_SCAN_ALREADY_REQUESTED = "scan_already_requested"
ERROR_ACCOUNT_NOT_FOUND = "account_not_found"
ERROR_REQUEST_TOO_LARGE = "request_too_large"

# Request bodies: the managed web ACL rule counts bodies above 8 KiB (it does not block them), and the Lambda refuses a body above
# 128 KiB with HTTP 413 (bodylimits.py MAX_REQUEST_BODY_BYTES).
WAF_BODY_DEFAULT_BYTES = 8 * 1024
MAX_REQUEST_BODY_BYTES = 131_072

# Direct-invoke event of the model probe; the probe is not an HTTP route.
MODEL_PROBE_ACTION = "model_probe"
MODEL_PROBE_ROLES = ("chat", "scan")
MODEL_PROBE_SLOW_MS = 10_000

# The only role names the hub IAM allows.
SPOKE_ROLE_NAME = "MultiAccountQuotaAgentSpokeRole"
ORG_READER_ROLE_NAME = "MultiAccountQuotaAgentOrgReaderRole"
