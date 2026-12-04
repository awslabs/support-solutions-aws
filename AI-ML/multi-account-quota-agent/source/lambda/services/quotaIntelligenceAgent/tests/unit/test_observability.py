# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import logging

from context import RequestContext, reset_current_context, set_current_context
from observability import ToolTimer, emit_metric
from observability.logger import JsonFormatter


def record(message='hello', **extra):
    rec = logging.LogRecord('qs', logging.INFO, __file__, 1, message, (), None)
    rec.__dict__.update(extra)
    return rec


def test_log_lines_are_json_with_the_request_identity():
    ctx = RequestContext.system('req-9')
    token = set_current_context(ctx)
    try:
        line = json.loads(JsonFormatter().format(record()))
    finally:
        reset_current_context(token)

    assert line['message'] == 'hello'
    assert line['correlation_id'] == ctx.correlation_id
    assert line['request_id'] == 'req-9'
    assert line['actor_sub'] == 'system:unknown'
    assert line['time'].endswith('+00:00') and '.f' not in line['time']


def test_log_lines_outside_a_request_have_no_identity():
    line = json.loads(JsonFormatter().format(record()))

    assert 'correlation_id' not in line


def test_extra_fields_that_are_not_json_serializable_are_stringified():
    line = json.loads(JsonFormatter().format(record(payload=object())))

    assert line['payload'].startswith('<object object')


def test_emit_metric_prints_one_emf_line(capsys):
    emit_metric('Thing', 3, 'Count', {'Kind': 'x'})

    emf = json.loads(capsys.readouterr().out)
    assert emf['Thing'] == 3 and emf['Kind'] == 'x'
    declaration = emf['_aws']['CloudWatchMetrics'][0]
    assert declaration['Dimensions'] == [['Kind']]
    assert declaration['Metrics'] == [{'Name': 'Thing', 'Unit': 'Count'}]


def test_emit_metric_never_raises(capsys):
    emit_metric('Thing', object())

    assert capsys.readouterr().out.strip()


def test_tool_timer_emits_latency_and_invocation(capsys):
    with ToolTimer('scan'):
        pass

    names = [next(k for k in json.loads(line) if k not in ('_aws', 'ToolName'))
             for line in capsys.readouterr().out.strip().splitlines()]
    assert names == ['ToolLatency', 'ToolInvocation']


def test_tool_timer_reports_errors_and_reraises(capsys):
    try:
        with ToolTimer('scan'):
            raise KeyError('x')
    except KeyError:
        pass
    else:
        raise AssertionError('error was swallowed')

    assert 'ToolError' in capsys.readouterr().out
