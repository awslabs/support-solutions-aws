# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

STACK_NAME ?= eol-scanner
REGION ?= us-east-1

.PHONY: install lint test validate security ci demo refresh-data check-data-age build deploy destroy

install:
	pip install -r requirements-dev.txt

lint:
	ruff check src/ tests/

test:
	pytest --cov=src --cov-report=term-missing --cov-fail-under=80

validate:
	cfn-lint template.yaml template-organization.yaml deployment/spoke-role.yaml

# Security scanning (run explicitly before a pull request). Kept out of
# `ci` on purpose so a teammate who has not re-run `make install` does not get
# a broken `make ci`.
security:
	bandit -r src/ -ll
	pip-audit -r requirements.txt
	checkov -d . --quiet
	detect-secrets scan --baseline .secrets.baseline

ci: lint test validate

# Build a sample report from synthetic data. Needs no AWS account and makes no network calls.
demo:
	PYTHONPATH=. python3 scripts/demo_report.py

# Refresh the bundled data from its sources.
refresh-data:
	python3 scripts/refresh_metadata.py

# Offline. Fails when the bundled data is older than 21 days, so a release does not ship data that is
# close to the 30-day limit.
check-data-age:
	python3 scripts/refresh_metadata.py --max-age-days 21

build:
	sam build

deploy:
	sam deploy --stack-name $(STACK_NAME) --region $(REGION) \
	  --resolve-s3 --capabilities CAPABILITY_NAMED_IAM --no-confirm-changeset

destroy:
	sam delete --stack-name $(STACK_NAME) --region $(REGION) --no-prompts
