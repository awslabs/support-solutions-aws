# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The metrics that CloudWatch alarms and the dashboard read without a dimension are published without one.

An EMF line that names dimensions publishes only the dimensioned series, so an alarm on `QuotaMonitor/Agent` / `OrgSyncFailed`
with no dimension never sees a point if the code only emits `OrgSyncFailed{OrgId}`. The infrastructure side
(source/resources/lib/*.ts) and the code side are separate code bases; this file pins their agreement.

STACK_READS_WITHOUT_DIMENSION mirrors the `new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName, ... })`
definitions without `dimensionsMap` in the constructs. When the infrastructure tree is present next to the Lambda code (it is
in the repository), the table is checked against it as well, so a new alarm that reads a series nobody publishes fails here.
QS_R2_CDK_LIB points at a copy of source/resources/lib (used to check a branch before it is merged).
"""

import ast
import json
import os
import pathlib
import re

import pytest

from observability import emit_metric

PY_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = PY_ROOT / 'src'
CDK_LIB = pathlib.Path(os.environ.get('QS_R2_CDK_LIB') or PY_ROOT.parents[2] / 'resources' / 'lib')

# Alarms and widgets of the agent construct (ChatTurn, AuditWriteFailed, AuditTamperSuspected, ModelConfigError,
# ModelFeatureDegraded) and of the organization sync (OrgSyncFailed).
STACK_READS_WITHOUT_DIMENSION = {
    'ChatTurn', 'AuditWriteFailed', 'AuditTamperSuspected', 'ModelConfigError', 'ModelFeatureDegraded', 'OrgSyncFailed',
}
# Printed as raw EMF with an empty dimension set by the audit modules (they do not use emit_metric).
RAW_EMF = {'AuditWriteFailed': 'audit/writer.py', 'AuditTamperSuspected': 'audit/exporter.py'}


def emitted_series():
    """name -> {'none', 'dimensioned'} for every emit_metric call with a literal name under src/."""
    found = {}
    for path in SRC.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                continue
            func = node.func
            if (func.id if isinstance(func, ast.Name) else getattr(func, 'attr', '')) != 'emit_metric':
                continue
            dims = node.args[3] if len(node.args) > 3 else next((k.value for k in node.keywords if k.arg == 'dimensions'), None)
            bare = dims is None or (isinstance(dims, ast.Constant) and dims.value is None) \
                or (isinstance(dims, ast.Dict) and not dims.keys)
            found.setdefault(node.args[0].value, set()).add('none' if bare else 'dimensioned')
    return found


def test_emit_metric_publishes_only_the_series_it_names(capsys):
    emit_metric('Plain', 1, 'Count')
    emit_metric('WithOrg', 1, 'Count', {'OrgId': 'o-abcde12345'})

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]['_aws']['CloudWatchMetrics'][0]['Dimensions'] == [[]]
    assert lines[1]['_aws']['CloudWatchMetrics'][0]['Dimensions'] == [['OrgId']]


@pytest.mark.parametrize('name', sorted(STACK_READS_WITHOUT_DIMENSION))
def test_every_series_the_stack_reads_without_a_dimension_is_published_without_one(name):
    if name in RAW_EMF:
        text = (SRC / RAW_EMF[name]).read_text()
        assert f"'{name}'" in text and "'Dimensions': [[]]" in text, name
        return
    assert 'none' in emitted_series().get(name, set()), f'{name} is read by an alarm or widget without a dimension but never emitted so'


def test_the_series_the_alarms_read_are_emitted_the_way_they_are_read():
    """ModelConfigError from chat and from the proactive path; OrgSyncFailed from the sync."""
    emitters = {}
    for path in SRC.rglob('*.py'):
        text = path.read_text()
        for name in ('ModelConfigError', 'OrgSyncFailed'):
            if re.search(rf"emit_metric\('{name}', 1, 'Count'\)", text):
                emitters.setdefault(name, set()).add(str(path.relative_to(SRC)))
    assert {'api/chat.py', 'api/proactive.py'} <= emitters['ModelConfigError']
    assert 'accounts/org_sync.py' in emitters['OrgSyncFailed']


def metrics_read_without_dimension(lib: pathlib.Path):
    """Names of the QuotaMonitor/Agent series that the TypeScript constructs read without a dimensionsMap."""
    read = set()
    for path in lib.glob('*.ts'):
        text = path.read_text()
        for match in re.finditer(r'new cloudwatch\.Metric\(\{([^}]*)\}\)', text):
            body = match.group(1)
            name = re.search(r'metricName:\s*"([A-Za-z]+)"', body)
            if name and 'AGENT_METRICS_NAMESPACE' in body and 'dimensionsMap' not in body:
                read.add(name.group(1))
        # `const metric = (metricName: string) => new cloudwatch.Metric({ namespace: ..., metricName, ... })` helpers: the
        # calls metric("X") that follow a helper over the agent namespace (a helper over AWS/Bedrock is a different series).
        segments = re.split(r'const metric = ', text)[1:]
        for segment in segments:
            if 'AGENT_METRICS_NAMESPACE' in segment[:240]:
                helper_end = segment.find(');')
                read.update(re.findall(r'(?<![A-Za-z])metric\("([A-Za-z]+)"\)', segment[helper_end:]))
    return read


def test_the_table_matches_the_metrics_the_constructs_read_without_a_dimension():
    # In the repository the infrastructure tree is always next to the Lambda code: a missing directory is a failure, not a skip.
    # Only an explicit QS_R2_CDK_LIB that does not exist is skipped (a branch copy that is not there).
    if not CDK_LIB.is_dir() and os.environ.get('QS_R2_CDK_LIB'):
        pytest.skip('QS_R2_CDK_LIB does not point at a directory')
    assert CDK_LIB.is_dir(), f'the infrastructure tree is missing: {CDK_LIB}'
    unknown = metrics_read_without_dimension(CDK_LIB) - STACK_READS_WITHOUT_DIMENSION - {'PipelineExecution'}
    assert not unknown, f'the constructs read these series without a dimension but this table does not list them: {sorted(unknown)}'


def test_the_reader_of_the_constructs_finds_the_metrics_a_construct_declares_without_a_dimension(tmp_path):
    """A fixture shaped like org-sync.construct.ts and the dashboard helper of the agent construct."""
    (tmp_path / 'a.ts').write_text(
        'const failed = new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName: "OrgSyncFailed", statistic: "Sum" });\n'
        'const spend = (metricName: string) =>\n'
        '  new cloudwatch.Metric({ namespace: "AWS/Bedrock", metricName, dimensionsMap: { ModelId: x } });\n'
        'const metric = (metricName: string) =>\n'
        '  new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName, statistic: "Sum" });\n'
        'left: [metric("ChatTurn"), metric("ModelConfigError")]\n')
    (tmp_path / 'b.ts').write_text(
        'const metric = (metricName: string) =>\n'
        '  new cloudwatch.Metric({ namespace: "AWS/Bedrock", metricName, dimensionsMap: { ModelId: chatModel } });\n'
        'in0: metric("InputTokenCount"),\n')
    assert metrics_read_without_dimension(tmp_path) == {'OrgSyncFailed', 'ChatTurn', 'ModelConfigError'}
