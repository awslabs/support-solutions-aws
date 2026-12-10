#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Deploy the Guidance in one step: check the tools and the account, validate, build, deploy, and print
# what to do next. This is sample code, for non-production usage. You should work with your security
# and legal teams to meet your organizational security, regulatory, and compliance requirements before
# deployment.
#
# Examples:
#   deployment/deploy.sh                                   # single account, us-east-1
#   deployment/deploy.sh --region us-west-2 --subscribe-email ops@example.com --invoke
#   deployment/deploy.sh --param EnableDataRefresh=true --param EnableHtmlInventory=true
#   deployment/deploy.sh --stack org --param ExternalId=<id> --param ScanRegions=us-east-1,us-west-2
#   deployment/deploy.sh --dry-run                         # print every command and run none of them
set -euo pipefail

STACK_KIND="single"
STACK_NAME=""
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
PROFILE=""
ASSUME_YES="false"
DRY_RUN="false"
INVOKE="false"
SUBSCRIBE_EMAIL=""
PARAMS=()

usage() {
  cat <<'EOF'
Usage: deployment/deploy.sh [options]

  --stack single|org      single (template.yaml, the default) or org (template-organization.yaml)
  --stack-name NAME       CloudFormation stack name (default: eol-scanner, or eol-scanner-org for org)
  --region REGION         AWS Region to deploy to (default: AWS_REGION, or us-east-1)
  --profile PROFILE       AWS CLI profile to use
  --param KEY=VALUE       A template parameter. Repeat for more than one.
  --subscribe-email ADDR  Subscribe this address to the alert topic after the deploy
  --invoke                Run one scan after the deploy and print a summary
  --yes                   Do not ask for confirmation
  --dry-run               Print every command and run none of them
  -h, --help              Show this help

The organization stack needs --param ExternalId=VALUE. A single-account stack that scans other
accounts (SpokeRoleArns) needs it too.
EOF
}

die() {
  echo "error: $*" >&2
  exit 1
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --stack) [ "$#" -ge 2 ] || die "--stack needs a value"; STACK_KIND="$2"; shift 2 ;;
    --stack-name) [ "$#" -ge 2 ] || die "--stack-name needs a value"; STACK_NAME="$2"; shift 2 ;;
    --region) [ "$#" -ge 2 ] || die "--region needs a value"; REGION="$2"; shift 2 ;;
    --profile) [ "$#" -ge 2 ] || die "--profile needs a value"; PROFILE="$2"; shift 2 ;;
    --param) [ "$#" -ge 2 ] || die "--param needs KEY=VALUE"; PARAMS+=("$2"); shift 2 ;;
    --subscribe-email) [ "$#" -ge 2 ] || die "--subscribe-email needs an address"; SUBSCRIBE_EMAIL="$2"; shift 2 ;;
    --invoke) INVOKE="true"; shift ;;
    --yes) ASSUME_YES="true"; shift ;;
    --dry-run) DRY_RUN="true"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
done

case "$STACK_KIND" in
  single) TEMPLATE="template.yaml"; DEFAULT_NAME="eol-scanner" ;;
  org) TEMPLATE="template-organization.yaml"; DEFAULT_NAME="eol-scanner-org" ;;
  *) die "--stack must be single or org" ;;
esac
STACK_NAME="${STACK_NAME:-$DEFAULT_NAME}"

# Run from the repository root, whatever the caller's directory.
cd "$(dirname "$0")/.."

param_value() {
  # Print the value of a --param KEY=VALUE, or nothing.
  local key="$1" item
  for item in ${PARAMS[@]+"${PARAMS[@]}"}; do
    case "$item" in "$key="*) echo "${item#"$key="}"; return 0 ;; esac
  done
  return 0
}

for item in ${PARAMS[@]+"${PARAMS[@]}"}; do
  case "$item" in *=*) ;; *) die "--param must look like KEY=VALUE: $item" ;; esac
done
if [ "$STACK_KIND" = "org" ] && [ -z "$(param_value ExternalId)" ]; then
  die "the organization stack needs --param ExternalId=VALUE, because the spoke role requires it"
fi
if [ -n "$(param_value SpokeRoleArns)" ] && [ -z "$(param_value ExternalId)" ]; then
  die "SpokeRoleArns needs --param ExternalId=VALUE, because the spoke role requires it"
fi

AWS_ARGS=(--region "$REGION")
SAM_ARGS=(--region "$REGION")
if [ -n "$PROFILE" ]; then
  AWS_ARGS+=(--profile "$PROFILE")
  SAM_ARGS+=(--profile "$PROFILE")
fi

run() {
  # Echo the command, with the ExternalId hidden.
  local shown="+" arg
  for arg in "$@"; do
    case "$arg" in ExternalId=*) shown="$shown ExternalId=<set>" ;; *) shown="$shown $arg" ;; esac
  done
  echo "$shown"
  if [ "$DRY_RUN" = "false" ]; then
    "$@"
  fi
}

# --- 1. Tools --------------------------------------------------------------------------------
for tool in aws sam; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed or not on PATH"
done

# --- 2. The account --------------------------------------------------------------------------
if [ "$DRY_RUN" = "true" ]; then
  echo "+ aws sts get-caller-identity ${AWS_ARGS[*]}"
  ACCOUNT="<account-id>"
else
  ACCOUNT="$(aws sts get-caller-identity "${AWS_ARGS[@]}" --query Account --output text)" ||
    die "could not read your AWS identity; check your credentials"
fi
echo
echo "Stack:     $STACK_NAME ($TEMPLATE)"
echo "Account:   $ACCOUNT"
echo "Region:    $REGION"
if [ "${#PARAMS[@]}" -gt 0 ]; then
  # The ExternalId is not a secret, but keep it out of the terminal log anyway.
  for item in "${PARAMS[@]}"; do
    case "$item" in ExternalId=*) echo "Parameter: ExternalId=<set>" ;; *) echo "Parameter: $item" ;; esac
  done
fi
echo
if [ "$ASSUME_YES" = "false" ] && [ "$DRY_RUN" = "false" ]; then
  printf 'Deploy to this account and Region? [y/N] '
  read -r answer
  case "$answer" in y|Y|yes|YES) ;; *) die "cancelled" ;; esac
fi

# --- 3. Validate, build, deploy --------------------------------------------------------------
run sam validate --lint --template-file "$TEMPLATE" "${SAM_ARGS[@]}"
run sam build --template-file "$TEMPLATE"
DEPLOY_ARGS=(
  deploy --stack-name "$STACK_NAME" "${SAM_ARGS[@]}"
  --resolve-s3 --capabilities CAPABILITY_NAMED_IAM
  --no-confirm-changeset --no-fail-on-empty-changeset
)
if [ "${#PARAMS[@]}" -gt 0 ]; then
  # SAM splits its parameter list on spaces, so a value with a space (such as "rate(10 minutes)") must
  # carry its own quotes: KEY="value with spaces".
  SAM_PARAMS=()
  for item in "${PARAMS[@]}"; do
    case "${item#*=}" in
      *" "*) SAM_PARAMS+=("${item%%=*}=\"${item#*=}\"") ;;
      *) SAM_PARAMS+=("$item") ;;
    esac
  done
  DEPLOY_ARGS+=(--parameter-overrides "${SAM_PARAMS[@]}")
fi
run sam "${DEPLOY_ARGS[@]}"

# --- 4. What was created ---------------------------------------------------------------------
run aws cloudformation describe-stacks "${AWS_ARGS[@]}" --stack-name "$STACK_NAME" \
  --query "Stacks[0].Outputs" --output table

topic_arn() {
  local given
  given="$(param_value AlarmNotificationTopicArn)"
  if [ -n "$given" ]; then
    echo "$given"
  elif [ "$STACK_KIND" = "single" ]; then
    aws cloudformation describe-stacks "${AWS_ARGS[@]}" --stack-name "$STACK_NAME" \
      --query "Stacks[0].Outputs[?OutputKey=='AlertTopicArn'].OutputValue" --output text
  else
    aws cloudformation describe-stack-resources "${AWS_ARGS[@]}" --stack-name "$STACK_NAME" \
      --query "StackResources[?ResourceType=='AWS::SNS::Topic'].PhysicalResourceId" --output text
  fi
}

# --- 5. Optional: subscribe an address, and run one scan -------------------------------------
if [ -n "$SUBSCRIBE_EMAIL" ]; then
  if [ "$DRY_RUN" = "true" ]; then
    run aws sns subscribe "${AWS_ARGS[@]}" --topic-arn "<alert-topic-arn>" --protocol email \
      --notification-endpoint "$SUBSCRIBE_EMAIL"
  else
    run aws sns subscribe "${AWS_ARGS[@]}" --topic-arn "$(topic_arn)" --protocol email \
      --notification-endpoint "$SUBSCRIBE_EMAIL"
    echo "Confirm the subscription from the email that Amazon SNS sends to $SUBSCRIBE_EMAIL."
  fi
fi

if [ "$INVOKE" = "true" ]; then
  if [ "$STACK_KIND" = "single" ]; then
    RESULT="$(mktemp)"
    # Wait until the new code is live, so the scan does not run on the previous version.
    run aws lambda wait function-updated "${AWS_ARGS[@]}" --function-name eol-scanner-collector
    run aws lambda invoke "${AWS_ARGS[@]}" --function-name eol-scanner-collector \
      --cli-binary-format raw-in-base64-out --payload '{}' "$RESULT"
    if [ "$DRY_RUN" = "false" ]; then
      python3 - "$RESULT" <<'PY'
import collections
import json
import sys

result = json.load(open(sys.argv[1]))
bands = collections.Counter(r.get("band", "UNKNOWN") for r in result.get("records", []))
print(f"Scanned {len(result.get('succeeded', []))} targets ({len(result.get('failed', []))} failed).")
print("Containers by band:", dict(bands) or "none found")
PY
      rm -f "$RESULT"
    fi
  else
    ARN_QUERY="Stacks[0].Outputs[?OutputKey=='StateMachineArn'].OutputValue"
    if [ "$DRY_RUN" = "true" ]; then
      run aws stepfunctions start-execution "${AWS_ARGS[@]}" --state-machine-arn "<state-machine-arn>"
    else
      MACHINE="$(aws cloudformation describe-stacks "${AWS_ARGS[@]}" --stack-name "$STACK_NAME" \
        --query "$ARN_QUERY" --output text)"
      run aws stepfunctions start-execution "${AWS_ARGS[@]}" --state-machine-arn "$MACHINE"
      echo "The run takes a few minutes. Watch it in the AWS Step Functions console."
    fi
  fi
fi

echo
echo "Done. Next steps:"
echo "  - Subscribe your operations team to the alert topic, if you have not (see the README)."
echo "  - Deploy the read-only spoke role to member accounts (deployment/spoke-role.yaml) to scan them."
echo "  - Redeploy within 30 days, or deploy with --param EnableDataRefresh=true, so the data stays current."
echo "  - To remove everything: sam delete --stack-name $STACK_NAME ${SAM_ARGS[*]}"
