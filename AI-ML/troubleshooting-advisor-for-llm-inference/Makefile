# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Convenience targets. Set PREFIX, MODEL_IDS and EMAILS (comma separated) for deploys, for example:
#   make deploy MODEL_IDS=<MODEL_ID> EMAILS=<EMAIL>
PREFIX ?= tal-advisor
MODEL_IDS ?=
EMAILS ?=
EXTRA ?=
CDK ?= npx --yes aws-cdk@2
# exact, tested versions (scripts/cdk_nag_check.py uses the cdk-nag 3.x policy-validation plugin); keep in step with pyproject.toml
CDK_LIB ?= aws-cdk-lib==2.279.0
CDK_NAG ?= cdk-nag==3.1.0
HUB_BUS_ARN ?=
CTX = -c prefix=$(PREFIX) $(if $(MODEL_IDS),-c model_ids=$(MODEL_IDS)) $(if $(EMAILS),-c notification_emails=$(EMAILS)) $(if $(HUB_BUS_ARN),-c hub_bus_arn=$(HUB_BUS_ARN)) $(EXTRA)

.PHONY: venv test synth deploy deploy-hub deploy-spoke spoke-package deploy-with-hosted-mcp destroy security smoke audit

venv:
	@[ -d .venv ] || uv venv --python 3.12 .venv
	@uv pip install -q --python .venv/bin/python -e . "$(CDK_LIB)" constructs pytest "moto[dynamodb,s3,ses,ssm,sesv2]>=5"

test: venv
	.venv/bin/python -m pytest -q

synth: venv
	$(CDK) synth -q $(CTX)

# hub and spoke in this account and Region (the default)
deploy: venv
	$(CDK) deploy --all $(CTX) -c deploy=both

# the hub only: handler, storage, email, dashboards. Add -c spoke_accounts=... or -c org_id=... through EXTRA to accept other accounts
deploy-hub: venv
	$(CDK) deploy $(PREFIX) $(CTX) -c deploy=hub

# a spoke only, in this account and Region. Needs HUB_BUS_ARN=<the HubBusArn output of the hub>
deploy-spoke: venv
	$(CDK) deploy $(PREFIX)-spoke $(CTX) -c deploy=spoke

# a package for accounts without CDK: make spoke-package HUB_BUS_ARN=... [EXTRA="-c auto_discover=false"]  ->  dist/spoke/
spoke-package: venv
	.venv/bin/python scripts/package_spoke.py --prefix $(PREFIX) --hub-bus-arn $(HUB_BUS_ARN) $(EXTRA)

deploy-with-hosted-mcp: venv
	.venv/bin/python scripts/build_mcp_bundle.py
	$(CDK) deploy --all $(CTX) -c deploy=both -c deploy_hosted_mcp=true

destroy: venv
	@mkdir -p build/mcp-bundle
	$(CDK) destroy --all $(CTX) -c deploy_hosted_mcp=true -c destroying=true

smoke:
	TAL_PREFIX=$(PREFIX) .venv/bin/python scripts/mcp_smoke.py

security: venv audit
	uv pip install -q --python .venv/bin/python "$(CDK_NAG)"
	.venv/bin/python scripts/cdk_nag_check.py

# known vulnerabilities in every pinned dependency in uv.lock (runtime, cdk and dev extras); fails on any finding
audit:
	@mkdir -p build
	uv export --frozen --all-extras --no-emit-project --format requirements-txt -o build/requirements-audit.txt
	uvx pip-audit --strict --no-deps --disable-pip -r build/requirements-audit.txt
