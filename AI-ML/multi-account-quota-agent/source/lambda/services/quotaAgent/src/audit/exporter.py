# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DynamoDB stream consumer that archives every audit table change to S3 as JSON Lines.

The archive bucket has Object Lock, so an exported batch cannot be altered or deleted before its retention
ends. Because the agent role cannot update or delete audit items, any MODIFY or REMOVE that was not made by
DynamoDB's own TTL process is evidence of tampering: it is archived like every other change and counted in
the AuditTamperSuspected metric.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict

import boto3
from boto3.dynamodb.types import TypeDeserializer

from . import events

logger = logging.getLogger(__name__)

METRICS_NAMESPACE = 'QuotaMonitor/Agent'
TAMPER_METRIC = 'AuditTamperSuspected'
_TTL_PRINCIPAL = 'dynamodb.amazonaws.com'

_deserializer = TypeDeserializer()
_s3 = None


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Write one JSON Lines object for the batch. Any failure propagates so the stream retries and bisects."""
    records = event.get('Records') or []
    if not records:
        if event.get('DDBStreamBatchInfo'):
            # An on-failure destination message holds only the stream ARN and sequence numbers, never the records.
            # Reporting success here would hide that this window was not archived.
            logger.error('Event has no audit records, only stream batch info: replay the window from the audit table')
            raise ValueError('event carries no audit records (a failure destination message cannot be redriven)')
        return {'archived': 0, 'key': None, 'tamper_suspected': 0}

    bucket = os.environ['AUDIT_ARCHIVE_BUCKET']
    lines = [_to_line(record) for record in records]
    suspected = sum(1 for record in records if _is_suspicious(record))
    key = _object_key(records[0])

    _get_s3().put_object(
        Bucket=bucket, Key=key, Body=('\n'.join(lines) + '\n').encode('utf-8'),
        ContentType='application/x-ndjson', ChecksumAlgorithm='SHA256')
    if suspected:
        logger.error('Audit table changes not made by TTL: %d of %d records in %s', suspected, len(records), key)
        _emit_tamper_metric(suspected)
    return {'archived': len(records), 'key': key, 'tamper_suspected': suspected}


def _get_s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client('s3')
    return _s3


def _object_key(first_record: Dict[str, Any]) -> str:
    """audit/yyyy/mm/dd/hh/<stream label>-<first sequence>.jsonl.

    A Lambda stream event does not carry the shard id, so the stream label from the stream ARN stands in
    for it; the sequence number is unique within a shard.
    """
    created = _created_at(first_record)
    stream_label = str(first_record.get('eventSourceARN', '')).rsplit('/stream/', 1)[-1] or 'stream'
    sequence = first_record['dynamodb']['SequenceNumber']
    return f'audit/{created:%Y/%m/%d/%H}/{stream_label}-{sequence}.jsonl'


def _created_at(record: Dict[str, Any]) -> datetime:
    epoch = record.get('dynamodb', {}).get('ApproximateCreationDateTime')
    return datetime.fromtimestamp(float(epoch) if epoch else time.time(), timezone.utc)


def _image(raw: Dict[str, Any]) -> Dict[str, Any]:
    return events.to_jsonable({k: _deserializer.deserialize(v) for k, v in (raw or {}).items()})


def _to_line(record: Dict[str, Any]) -> str:
    change = record['dynamodb']
    line: Dict[str, Any] = {
        'event_id': record.get('eventID'),
        'event_name': record.get('eventName'),
        'sequence_number': change.get('SequenceNumber'),
        'created_at': _created_at(record).isoformat(),
        'user_identity': record.get('userIdentity'),
        'keys': _image(change.get('Keys')),
        'new_image': _image(change.get('NewImage')),
    }
    if change.get('OldImage'):
        line['old_image'] = _image(change['OldImage'])
    return json.dumps(line, separators=(',', ':'), sort_keys=True)


def _is_suspicious(record: Dict[str, Any]) -> bool:
    if record.get('eventName') == 'INSERT':
        return False
    identity = record.get('userIdentity') or {}
    return not (record.get('eventName') == 'REMOVE' and identity.get('principalId') == _TTL_PRINCIPAL)


def _emit_tamper_metric(count: int) -> None:
    print(json.dumps({
        '_aws': {
            'Timestamp': int(time.time() * 1000),
            'CloudWatchMetrics': [{
                'Namespace': METRICS_NAMESPACE,
                'Dimensions': [[]],
                'Metrics': [{'Name': TAMPER_METRIC, 'Unit': 'Count'}],
            }],
        },
        TAMPER_METRIC: count,
    }))
