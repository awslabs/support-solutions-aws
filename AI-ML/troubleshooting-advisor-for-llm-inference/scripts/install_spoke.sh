#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Install the Troubleshooting Advisor for LLM Inference spoke in the AWS account and Region your credentials point at.
# Needs only the AWS CLI. No CDK, no bootstrap. Packaged by scripts/package_spoke.py (the values below are filled in there).
set -euo pipefail

PREFIX="@PREFIX@"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
PROFILE_ARGS=()
BUCKET=""
ACTION="install"

TAGS=()
usage() { echo "usage: $0 [--region REGION] [--profile PROFILE] [--bucket CODE_BUCKET] [--tag KEY=VALUE]... [--uninstall]"; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --region) REGION="$2"; shift 2;;
    --profile) PROFILE_ARGS=(--profile "$2"); shift 2;;
    --bucket) BUCKET="$2"; shift 2;;
    --tag) TAGS+=("$2"); shift 2;;
    --uninstall) ACTION="uninstall"; shift;;
    -h|--help) usage 0;;
    *) echo "unknown option: $1" >&2; usage 1;;
  esac
done
[ -n "$REGION" ] || { echo "Set --region (or AWS_REGION)." >&2; exit 1; }
aws_() { aws "${PROFILE_ARGS[@]}" --region "$REGION" "$@"; }

ACCOUNT="$(aws_ sts get-caller-identity --query Account --output text)"
STACK="${PREFIX}-spoke"
echo "Account ${ACCOUNT}, Region ${REGION}, stack ${STACK}"

if [ "$ACTION" = "uninstall" ]; then
  aws_ cloudformation delete-stack --stack-name "$STACK"
  aws_ cloudformation wait stack-delete-complete --stack-name "$STACK"
  echo "Removed ${STACK}. The alarms it created were deleted with it. The code bucket (if this script created it) was left in place."
  exit 0
fi

BUCKET="${BUCKET:-${PREFIX}-spoke-code-${ACCOUNT}-${REGION}}"
if ! aws_ s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  echo "Creating private code bucket ${BUCKET}"
  if [ "$REGION" = "us-east-1" ]; then aws_ s3api create-bucket --bucket "$BUCKET" >/dev/null
  else aws_ s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration "LocationConstraint=${REGION}" >/dev/null; fi
  aws_ s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  aws_ s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
  if [ ${#TAGS[@]} -gt 0 ]; then
    TAGSET="$(printf '%s\n' "${TAGS[@]}" | awk -F= '{printf "%s{\"Key\":\"%s\",\"Value\":\"%s\"}", (NR>1?",":""), $1, substr($0, index($0,"=")+1)}')"
    aws_ s3api put-bucket-tagging --bucket "$BUCKET" --tagging "{\"TagSet\":[${TAGSET}]}"
  fi
  aws_ s3api put-bucket-policy --bucket "$BUCKET" --policy "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"DenyInsecureTransport\",\"Effect\":\"Deny\",\"Principal\":\"*\",\"Action\":\"s3:*\",\"Resource\":[\"arn:aws:s3:::${BUCKET}\",\"arn:aws:s3:::${BUCKET}/*\"],\"Condition\":{\"Bool\":{\"aws:SecureTransport\":\"false\"}}}]}"
fi

SUM="$( (sha256sum "$HERE/code.zip" 2>/dev/null || shasum -a 256 "$HERE/code.zip") | cut -c1-16)"
KEY="${PREFIX}/spoke-${SUM}.zip"
aws_ s3api put-object --bucket "$BUCKET" --key "$KEY" --body "$HERE/code.zip" >/dev/null
echo "Uploaded code to s3://${BUCKET}/${KEY}"

aws_ cloudformation deploy --template-file "$HERE/template.json" --stack-name "$STACK" --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
  --parameter-overrides "CodeBucket=${BUCKET}" "CodeKey=${KEY}" ${TAGS[@]+--tags "${TAGS[@]}"}

echo
aws_ cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output text
echo
echo "Installed. The spoke is already discovering workloads and creating alarms. Within a few minutes this account/Region shows up in the hub:"
echo "  tal-advisor --prefix ${PREFIX} workloads"
echo "Remember: the hub must allow this account (deploy the hub with -c spoke_accounts=${ACCOUNT} or -c org_id=<ORG_ID>)."
