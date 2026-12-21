#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""CDK entry point. See DEPLOYMENT.md for the context values.

    -c deploy=both    hub and spoke in this account and Region (default)
    -c deploy=hub     the hub only: incident handler, storage, email, dashboards
    -c deploy=spoke   a spoke only (needs -c hub_bus_arn=...): alarms, discovery, forwarding, read-only role
"""
import aws_cdk as cdk

from tal_advisor_cdk.app_factory import build

app = cdk.App()
build(app)
app.synth()
