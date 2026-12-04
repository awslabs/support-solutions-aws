# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import boto3
import pytest
from moto import mock_aws

from src.audit import exporter

STREAM_ARN = 'arn:aws:dynamodb:us-east-1:111122223333:table/qs-audit/stream/2026-10-09T00:00:00.000'


def record(name='INSERT', seq='100000000000000000001', created=1_790_000_000, identity=None, new=None, old=None):
    body = {
        'Keys': {'pk': {'S': 'REQ#c1'}, 'sk': {'S': 'EVT#x'}},
        'SequenceNumber': seq,
        'ApproximateCreationDateTime': created,
        'StreamViewType': 'NEW_AND_OLD_IMAGES',
    }
    if new is not None:
        body['NewImage'] = new
    if old is not None:
        body['OldImage'] = old
    out = {'eventID': f'id-{seq}', 'eventName': name, 'eventSourceARN': STREAM_ARN, 'dynamodb': body}
    if identity:
        out['userIdentity'] = identity
    return out


@pytest.fixture
def bucket(monkeypatch):
    with mock_aws():
        s3 = boto3.client('s3', region_name='us-east-1')
        s3.create_bucket(Bucket='amzn-s3-demo-archive')
        monkeypatch.setenv('AUDIT_ARCHIVE_BUCKET', 'amzn-s3-demo-archive')
        monkeypatch.setattr(exporter, '_s3', None)
        yield s3


def read_lines(s3, key):
    return [json.loads(line) for line in s3.get_object(Bucket='amzn-s3-demo-archive', Key=key)['Body'].read().decode().splitlines()]


def test_batch_is_written_as_json_lines_under_the_documented_key(bucket):
    result = exporter.handler({'Records': [
        record(new={'pk': {'S': 'REQ#c1'}, 'n': {'N': '2.5'}, 'ok': {'BOOL': True}, 'l': {'L': [{'S': 'a'}]}}),
        record(seq='100000000000000000002'),
    ]}, None)
    assert result['archived'] == 2 and result['tamper_suspected'] == 0
    assert result['key'] == 'audit/2026/09/21/14/2026-10-09T00:00:00.000-100000000000000000001.jsonl'
    first, second = read_lines(bucket, result['key'])
    assert first['event_name'] == 'INSERT'
    assert first['new_image'] == {'pk': 'REQ#c1', 'n': 2.5, 'ok': True, 'l': ['a']}
    assert first['keys'] == {'pk': 'REQ#c1', 'sk': 'EVT#x'}
    assert second['sequence_number'] == '100000000000000000002'


def test_empty_batch_writes_nothing(bucket):
    assert exporter.handler({'Records': []}, None) == {'archived': 0, 'key': None, 'tamper_suspected': 0}
    assert 'Contents' not in bucket.list_objects_v2(Bucket='amzn-s3-demo-archive')


def test_a_redriven_failure_destination_message_fails_instead_of_reporting_success(bucket):
    message = {'DDBStreamBatchInfo': {'shardId': 'shardId-0001', 'startSequenceNumber': '100', 'endSequenceNumber': '200',
                                      'approximateArrivalOfFirstRecord': '2026-10-09T08:00:00Z', 'batchSize': 3,
                                      'streamArn': 'arn:aws:dynamodb:us-east-1:111122223333:table/audit/stream/2026'}}
    with pytest.raises(ValueError, match='no audit records'):
        exporter.handler(message, None)


def test_ttl_removal_is_not_flagged(bucket, capsys):
    ttl = {'type': 'Service', 'principalId': 'dynamodb.amazonaws.com'}
    result = exporter.handler({'Records': [record('REMOVE', identity=ttl, old={'pk': {'S': 'REQ#c1'}})]}, None)
    assert result['tamper_suspected'] == 0
    assert 'AuditTamperSuspected' not in capsys.readouterr().out
    assert read_lines(bucket, result['key'])[0]['old_image'] == {'pk': 'REQ#c1'}


@pytest.mark.parametrize('name,identity', [
    ('MODIFY', None),
    ('REMOVE', None),
    ('REMOVE', {'type': 'IAMUser', 'principalId': 'AIDAEXAMPLE'}),
    ('MODIFY', {'type': 'Service', 'principalId': 'dynamodb.amazonaws.com'}),
])
def test_other_changes_are_archived_and_flagged(bucket, capsys, name, identity):
    result = exporter.handler({'Records': [record(name, identity=identity, new={'pk': {'S': 'x'}}, old={'pk': {'S': 'y'}})]}, None)
    assert result['tamper_suspected'] == 1
    assert json.loads(capsys.readouterr().out.strip())['AuditTamperSuspected'] == 1
    line = read_lines(bucket, result['key'])[0]
    assert line['event_name'] == name and line['old_image'] == {'pk': 'y'}


def test_missing_bucket_setting_fails_the_batch(bucket, monkeypatch):
    monkeypatch.delenv('AUDIT_ARCHIVE_BUCKET')
    with pytest.raises(KeyError):
        exporter.handler({'Records': [record()]}, None)


def test_s3_failure_propagates_so_the_stream_retries(bucket, monkeypatch):
    monkeypatch.setenv('AUDIT_ARCHIVE_BUCKET', 'amzn-s3-demo-no-such-bucket')
    with pytest.raises(Exception):
        exporter.handler({'Records': [record()]}, None)


def test_malformed_record_fails_the_batch(bucket):
    with pytest.raises(KeyError):
        exporter.handler({'Records': [{'eventName': 'INSERT'}]}, None)
