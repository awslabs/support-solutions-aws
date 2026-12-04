# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from pathlib import Path

import pytest

from src import catalog
from src.catalog import CatalogError

VALID_CODES_FILE = Path(__file__).with_name('valid_service_codes.txt')

REQUIRED_DEFAULTS = {
    'ec2', 'vpc', 'ebs', 'elasticloadbalancing', 'rds', 'lambda', 'dynamodb', 'cloudformation',
    'ecs', 'eks', 'sagemaker', 'bedrock', 'apigateway', 'kinesis', 'sqs', 'sns', 'states', 'es',
    'elasticache', 'route53', 'logs', 'kms', 'secretsmanager',
}


def _valid_codes() -> set:
    lines = VALID_CODES_FILE.read_text(encoding='utf-8').splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith('#')}


def test_catalog_has_at_least_thirty_services_and_twenty_defaults():
    assert len(catalog.load_catalog()) >= 30
    assert len(catalog.default_service_codes()) >= 20


def test_required_services_are_default():
    assert REQUIRED_DEFAULTS <= set(catalog.default_service_codes())


def test_every_code_is_a_valid_service_quotas_service_code():
    unknown = {entry['code'] for entry in catalog.load_catalog()} - _valid_codes()
    assert not unknown, f'codes not in valid_service_codes.txt: {sorted(unknown)}'


def test_codes_are_unique_and_entries_complete():
    entries = catalog.load_catalog()
    codes = [entry['code'] for entry in entries]
    assert len(codes) == len(set(codes))
    for entry in entries:
        assert isinstance(entry['default'], bool)
        assert entry['name'] and entry['category'] and entry['notes']


def test_load_catalog_returns_copies():
    first = catalog.load_catalog()
    first[0]['name'] = 'changed'
    assert catalog.load_catalog()[0]['name'] != 'changed'


def test_service_name_known_and_unknown():
    assert catalog.service_name('lambda') == 'AWS Lambda'
    assert catalog.service_name('not-a-service') == 'not-a-service'


def test_default_regions_precedence(monkeypatch):
    monkeypatch.delenv('SCAN_REGIONS', raising=False)
    monkeypatch.delenv('DEFAULT_REGION', raising=False)
    monkeypatch.setenv('AWS_REGION', 'eu-west-1')
    assert catalog.default_regions() == ['eu-west-1']
    monkeypatch.setenv('DEFAULT_REGION', 'ap-south-1')
    assert catalog.default_regions() == ['ap-south-1']
    monkeypatch.setenv('SCAN_REGIONS', 'us-east-1, us-west-2,')
    assert catalog.default_regions() == ['us-east-1', 'us-west-2']


def test_default_regions_falls_back_to_us_east_1(monkeypatch):
    for name in ('SCAN_REGIONS', 'DEFAULT_REGION', 'AWS_REGION'):
        monkeypatch.delenv(name, raising=False)
    assert catalog.default_regions() == ['us-east-1']


@pytest.mark.parametrize('document, message', [
    ({'services': []}, 'non-empty'),
    ({'services': [{'code': 'x'}]}, 'missing'),
    ({'services': [dict(code='x', name='X', category='c', default=True, notes='n')] * 2}, 'duplicate'),
])
def test_malformed_catalog_is_rejected(tmp_path, monkeypatch, document, message):
    path = tmp_path / 'services.json'
    path.write_text(json.dumps(document), encoding='utf-8')
    monkeypatch.setattr(catalog, '_CATALOG_PATH', path)
    catalog._load.cache_clear()
    try:
        with pytest.raises(CatalogError, match=message):
            catalog.load_catalog()
    finally:
        monkeypatch.undo()
        catalog._load.cache_clear()
