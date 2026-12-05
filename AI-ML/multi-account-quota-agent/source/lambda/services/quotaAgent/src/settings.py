# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Environment-backed settings shared by the state-table modules, and the inventory of every variable the code reads."""

import logging
import os

logger = logging.getLogger(__name__)


def env_int(name: str, default: int) -> int:
    """Read a positive integer from the environment; fall back to the default when unset or invalid."""
    raw = os.environ.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning('Ignoring non-integer value for %s; using default %d', name, default)
        return default
    if value <= 0:
        logger.warning('Ignoring non-positive value for %s; using default %d', name, default)
        return default
    return value


# Every environment variable read anywhere under src/. tests/unit/test_settings_inventory.py fails when code reads a
# variable that is not listed here, so this table is the single place to look (and to document a deployment from).
# Value: (default used when unset, which group of settings it belongs to: "core", "accounts", "organizations" (model, organization and
# workload settings), "existing", "optional" or "runtime", note).
KNOWN_ENVIRONMENT = {
    # Core settings: audit, sessions, caps, CORS and logging.
    'AUDIT_TABLE': ('', 'core', 'audit table name'),
    'STATE_TABLE': ('', 'core', 'sessions, usage caps, dedupe, account registry, result cache'),
    'AUDIT_TTL_DAYS': ('400', 'core', ''),
    'SESSION_TTL_SECONDS': ('86400', 'core', ''),
    'SESSION_MAX_MESSAGES': ('20', 'core', ''),
    'USER_DAILY_MAX_REQUESTS': ('300', 'core', 'per user and UTC day'),
    'USER_DAILY_MAX_TOKENS': ('1500000', 'core', 'per user and UTC day, cached tokens included'),
    'PROACTIVE_COOLDOWN_SECONDS': ('86400', 'core', ''),
    'PROACTIVE_DAILY_MAX': ('50', 'core', 'event analyses and the fleet scan count separately'),
    'PROACTIVE_MODEL_ID': ('', 'core', 'model for event analyses and the scan summary; the stack never leaves it empty (it equals MODEL_ID then)'),
    'ENABLE_PROMPT_CACHE': ('true', 'core', ''),
    'AUDIT_STORE_PROMPT_PREFIX': ('0', 'core', ''),
    'AUDIT_FAIL_CLOSED': ('false', 'core', ''),
    'ALLOW_QUOTA_INCREASE': ('false', 'core', ''),
    'INCREASE_APPROVER_GROUP': ('quota-approvers', 'core', ''),
    'CORS_ALLOWED_ORIGINS': ('', 'core', 'exact origins, never *'),
    'LOG_LEVEL': ('INFO', 'core', ''),
    # Accounts, plug-ins and the fleet scan.
    'HUB_ACCOUNT_ID': ('', 'accounts', 'used for deploy commands and audit records; the hub is addressed as self'),
    'SPOKE_ROLE_NAME': ('MultiAccountQuotaAgentSpokeRole', 'accounts', ''),
    'SSM_PREFIX': ('/multi-account-quota-agent', 'accounts', 'parameter path prefix for external ids'),
    'SPOKE_TEMPLATE_URL': ('', 'accounts', 'optional'),
    'DEFAULT_REGION': ('AWS_REGION', 'accounts', ''),
    'SCAN_SERVICES': ('catalog defaults', 'accounts', 'comma list; set by the stack from the catalog'),
    'QS_PLUGINS': ('', 'accounts', 'JSON list of plug-ins'),
    'FLEET_SCAN_MODEL_MAX_PER_DAY': ('4', 'accounts', ''),
    # Model, organization and workload settings.
    'MODEL_ID': ('', 'organizations', 'chat model or inference profile id (stack parameter ModelId); no built-in default'),
    'MODEL_INPUT_USD_PER_MILLION': ('0', 'organizations', 'effective list price of the chat model; 0 means unpriced'),
    'MODEL_OUTPUT_USD_PER_MILLION': ('0', 'organizations', 'effective list price of the chat model; 0 means unpriced'),
    'ALLOWED_ORGANIZATION_IDS': ('', 'organizations', 'comma list of AWS Organizations ids that may be registered; empty switches organizations off'),
    'ALLOWED_SPOKE_ACCOUNT_IDS': ('', 'organizations', 'comma list of account ids the registry enforces; set by the stack only while organizations are listed'),
    'ORG_SYNC_FUNCTION': ('', 'organizations', 'when set, POST /organizations/{org_id}/sync invokes this Lambda asynchronously'),
    'ORG_READER_ROLE_NAME': ('MultiAccountQuotaAgentOrgReaderRole', 'organizations', 'the only role name the hub may assume for organization discovery'),
    'ORG_MAX_MEMBERS': ('2000', 'organizations', 'cap on the members one organization sync imports'),
    'ORG_VERIFY_BATCH': ('200', 'organizations', 'page size of the verify loop after an organization sync, not a cap'),
    'PROMPT_ACCOUNT_LIST_MAX': ('20', 'organizations', 'account labels listed in the chat system prompt'),
    'FLEET_SCAN_SCHEDULE': ('', 'organizations', 'the FleetScanSchedule expression; used to decide when a workload snapshot is stale'),
    'REGISTRY_LIST_CACHE_SECONDS': ('10', 'organizations', 'how long the account listing is cached (the stack sets 60)'),
    # Optional and existing settings.
    'HUB_AGENT_ROLE_ARN': ('derived from STS GetCallerIdentity', 'optional', 'role ARN a spoke trusts; skips the STS call'),
    'HUB_SCANNER_ROLE_ARN': ('', 'optional', 'role ARN of the scheduled fleet scanner; added to the spoke trust so scheduled scans can assume the spoke role'),
    'QUOTA_LIST_TTL_SECONDS': ('14400', 'optional', 'how long a cached Service Quotas list stays fresh; keep it above the fleet scan interval'),
    'MAX_OUTPUT_TOKENS': ('1536', 'optional', 'upper bound on tokens in one model reply, which also bounds the time of a chat turn'),
    'REGISTRY_CACHE_SECONDS': ('10', 'optional', 'how long a registry read is cached'),
    'SCAN_REGIONS': ('DEFAULT_REGION', 'optional', 'comma list of Regions for the hub account'),
    'SCAN_BUDGET_SECONDS': ('12', 'optional', 'time budget of one interactive scan; the scheduled fleet scan has no such limit'),
    'FLEET_SCANNER_FUNCTION': ('', 'optional', 'when set, POST /fleet/scan invokes this Lambda asynchronously'),
    'FLEET_AUDIT_TOP_N': ('10', 'optional', 'findings audited per fleet scan'),
    'MAX_QUOTA_INCREASE_MULTIPLE': ('5', 'existing', 'cap on one increase request'),
    'BEDROCK_GUARDRAIL_ID': ('', 'existing', ''),
    'BEDROCK_GUARDRAIL_VERSION': ('', 'existing', 'required when a guardrail id is set; DRAFT is refused'),
    'WARN_THRESHOLD': ('80.0', 'existing', ''),
    'CRITICAL_THRESHOLD': ('90.0', 'existing', ''),
    'ALERT_TOPIC_ARN': ('', 'optional', 'SNS notifier plug-in'),
    'AUDIT_ARCHIVE_BUCKET': ('', 'core', 'read by the audit exporter Lambda only'),
    'SLACK_BOT_TOKEN': ('', 'existing', 'Slack integration, optional'),
    'SLACK_SIGNING_SECRET': ('', 'existing', 'Slack integration, optional'),
    'SLACK_ALERT_CHANNEL': ('', 'existing', 'Slack integration, optional'),
    # Provided by the Lambda runtime
    'AWS_REGION': ('us-east-1', 'runtime', ''),
    'AWS_LAMBDA_FUNCTION_NAME': ('', 'runtime', 'its log group is excluded from analyze_throttle_events'),
    'AWS_LAMBDA_LOG_GROUP_NAME': ('', 'runtime', 'excluded from analyze_throttle_events'),
    'OWN_LOG_GROUPS': ('', 'optional', 'comma list of further Multi-Account Quota Agent log groups analyze_throttle_events must not search'),
}
