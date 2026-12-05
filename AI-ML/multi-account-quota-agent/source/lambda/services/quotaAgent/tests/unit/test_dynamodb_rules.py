# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DynamoDB rules that the offline fake does not enforce, pinned as rules and applied to the source.

Part 1 tests the checker (tests/ddb_rules.py) on requests that DynamoDB rejects and on ones it accepts.
Part 2 walks the source for what can be seen without running it: no Scan and no BatchWriteItem anywhere (the IAM statement of the
state table has neither), no filter on a key attribute, no reserved word without a placeholder in a literal expression, no
begins_with on the partition key, BatchGetItem in chunks of at most 100 keys with UnprocessedKeys retried, and every Query
that can return more than a page followed by its LastEvaluatedKey.
Part 3 shows that the guard of tests/conftest.py is armed: a request that breaks a rule fails the test that made it.
"""

import ast
import pathlib

import boto3
import pytest
from moto import mock_aws

from tests import ddb_rules
from tests.ddb_rules import check_request

SRC = pathlib.Path(__file__).resolve().parents[2] / 'src'
KEYS = {'pk': {'S': 'REGISTRY'}, 'sk': {'S': 'ACCOUNT#1'}}


def typed(**values):
    return {k: {'S': v} if isinstance(v, str) else {'N': str(v)} for k, v in values.items()}


# ---------------------------------------------------------------------------------------------------------- the rules

class TestRulesRejectWhatTheServiceRejects:
    def test_r1_a_query_filter_may_not_name_a_key_attribute(self):
        body = {'KeyConditionExpression': 'pk = :pk', 'FilterExpression': 'sk <> :all',
                'ExpressionAttributeValues': typed(**{':pk': 'x', ':all': 'W#all'})}
        assert any('R1' in p for p in check_request('Query', body))

    def test_r1_also_through_a_placeholder(self):
        body = {'KeyConditionExpression': 'pk = :pk', 'FilterExpression': '#k <> :all',
                'ExpressionAttributeNames': {'#k': 'sk'}, 'ExpressionAttributeValues': typed(**{':pk': 'x', ':all': 'W#all'})}
        assert any('R1' in p for p in check_request('Query', body))

    def test_r1_does_not_apply_to_a_scan_filter_or_a_condition(self):
        scan = {'FilterExpression': 'begins_with(sk, :p)', 'ExpressionAttributeValues': typed(**{':p': 'ACCOUNT#'})}
        assert check_request('Scan', scan) == []
        assert check_request('PutItem', {'ConditionExpression': 'attribute_not_exists(pk)', 'Item': KEYS}) == []

    @pytest.mark.parametrize('word', ['status', 'name', 'ttl', 'state', 'role', 'region', 'data', 'count', 'size', 'type',
                                      'Status', 'TTL'])
    def test_r2_a_reserved_word_needs_a_placeholder(self, word):
        body = {'KeyConditionExpression': 'pk = :pk', 'FilterExpression': f'{word} = :v',
                'ExpressionAttributeValues': typed(**{':pk': 'x', ':v': 'y'})}
        assert any('R2' in p for p in check_request('Query', body)), word

    def test_r2_in_an_update_a_condition_and_a_projection(self):
        update = {'Key': KEYS, 'UpdateExpression': 'SET status = :v', 'ExpressionAttributeValues': typed(**{':v': 'x'})}
        condition = {'Key': KEYS, 'UpdateExpression': 'SET #a = :v', 'ConditionExpression': 'ttl < :now',
                     'ExpressionAttributeNames': {'#a': 'other'}, 'ExpressionAttributeValues': typed(**{':v': 'x', ':now': 1})}
        projection = {'Key': KEYS, 'ProjectionExpression': 'workload_id, name'}
        for operation, body in (('UpdateItem', update), ('UpdateItem', condition), ('GetItem', projection)):
            assert any('R2' in p for p in check_request(operation, body)), body

    def test_r2_accepts_placeholders_and_nested_non_reserved_names(self):
        body = {'Key': KEYS, 'UpdateExpression': 'SET #s = :v, sync_counts.created = :n ADD usage_count :one',
                'ConditionExpression': 'attribute_exists(pk) AND #s IN (:a, :b)',
                'ExpressionAttributeNames': {'#s': 'status'},
                'ExpressionAttributeValues': typed(**{':v': 'x', ':n': 3, ':one': 1, ':a': 'a', ':b': 'b'})}
        assert check_request('UpdateItem', body) == []

    def test_r3_begins_with_on_the_partition_key_and_a_missing_equality(self):
        values = typed(**{':pk': 'x', ':p': 'ACCOUNT#'})
        assert any('R3' in p for p in check_request('Query', {
            'KeyConditionExpression': 'begins_with(pk, :p)', 'ExpressionAttributeValues': values}))
        assert any('R3' in p for p in check_request('Query', {
            'KeyConditionExpression': 'begins_with(sk, :p)', 'ExpressionAttributeValues': {':p': values[':p']}}))
        assert check_request('Query', {'KeyConditionExpression': 'pk = :pk AND begins_with(sk, :p)',
                                       'ExpressionAttributeValues': values}) == []

    def test_r3_an_index_query_tests_the_partition_key_of_the_index(self):
        body = {'IndexName': 'gsi1', 'KeyConditionExpression': '#p = :v', 'ExpressionAttributeNames': {'#p': 'gsi1pk'},
                'FilterExpression': '#a IN (:x, :y)', 'ExpressionAttributeValues': typed(**{':v': 'ACTOR#a', ':x': 'x', ':y': 'y'})}
        body['ExpressionAttributeNames']['#a'] = 'action'
        assert check_request('Query', body) == []

    def test_r4_placeholders_used_but_undefined_and_defined_but_unused(self):
        undefined = {'KeyConditionExpression': 'pk = :pk', 'ExpressionAttributeValues': {}}
        unused_value = {'KeyConditionExpression': 'pk = :pk', 'ExpressionAttributeValues': typed(**{':pk': 'x', ':z': 'y'})}
        unused_name = {'KeyConditionExpression': 'pk = :pk', 'ExpressionAttributeNames': {'#n': 'name'},
                       'ExpressionAttributeValues': typed(**{':pk': 'x'})}
        undefined_name = {'KeyConditionExpression': 'pk = :pk', 'FilterExpression': '#n = :pk',
                          'ExpressionAttributeValues': typed(**{':pk': 'x'})}
        for body in (undefined, unused_value, unused_name, undefined_name):
            assert any('R4' in p for p in check_request('Query', body)), body

    def test_r5_an_update_may_not_change_a_key_or_name_a_path_twice(self):
        keys = {'Key': KEYS, 'UpdateExpression': 'SET sk = :v', 'ExpressionAttributeValues': typed(**{':v': 'x'})}
        twice = {'Key': KEYS, 'UpdateExpression': 'SET a = :v, a = :w', 'ExpressionAttributeValues': typed(**{':v': 'x', ':w': 'y'})}
        sections = {'Key': KEYS, 'UpdateExpression': 'SET a = :v SET b = :v', 'ExpressionAttributeValues': typed(**{':v': 'x'})}
        for body in (keys, twice, sections):
            assert any('R5' in p for p in check_request('UpdateItem', body)), body

    def test_r6_a_key_attribute_is_never_the_empty_string(self):
        assert any('R6' in p for p in check_request('PutItem', {'Item': {'pk': {'S': 'a'}, 'sk': {'S': ''}}}))
        assert any('R6' in p for p in check_request('GetItem', {'Key': {'pk': {'S': ''}, 'sk': {'S': 'a'}}}))
        assert check_request('PutItem', {'Item': {'pk': {'S': 'a'}, 'sk': {'S': 'b'}, 'note': {'S': ''}}}) == []

    def test_r7_batch_get_item_limits(self):
        many = [{'pk': {'S': 'WLSNAP#a'}, 'sk': {'S': f'S{n}'}} for n in range(101)]
        assert any('R7' in p for p in check_request('BatchGetItem', {'RequestItems': {'t': {'Keys': many}}}))
        assert check_request('BatchGetItem', {'RequestItems': {'t': {'Keys': many[:100]}}}) == []
        assert any('R7' in p for p in check_request('BatchGetItem', {'RequestItems': {'t': {'Keys': [many[0], many[0]]}}}))

    def test_r8_item_size(self):
        big = {'pk': {'S': 'a'}, 'sk': {'S': 'b'}, 'data': {'S': 'x' * 410_000}}
        small = {'pk': {'S': 'a'}, 'sk': {'S': 'b'}, 'data': {'S': 'x' * 350_000}}
        assert any('R8' in p for p in check_request('PutItem', {'Item': big}))
        assert check_request('PutItem', {'Item': small}) == []

    def test_r9_return_values_by_operation(self):
        assert any('R9' in p for p in check_request('DeleteItem', {'Key': KEYS, 'ReturnValues': 'ALL_NEW'}))
        assert any('R9' in p for p in check_request('PutItem', {'Item': KEYS, 'ReturnValues': 'UPDATED_NEW'}))
        assert check_request('DeleteItem', {'Key': KEYS, 'ReturnValues': 'ALL_OLD'}) == []
        assert check_request('UpdateItem', {'Key': KEYS, 'UpdateExpression': 'SET a = :v', 'ReturnValues': 'ALL_NEW',
                                            'ExpressionAttributeValues': typed(**{':v': 'x'})}) == []

    def test_r9_a_global_secondary_index_cannot_be_read_consistently(self):
        body = {'IndexName': 'gsi1', 'ConsistentRead': True, 'KeyConditionExpression': 'gsi1pk = :v',
                'ExpressionAttributeValues': typed(**{':v': 'x'})}
        assert any('R9' in p for p in check_request('Query', body))
        body['ConsistentRead'] = False
        assert check_request('Query', body) == []

    def test_an_unknown_function_is_reported(self):
        body = {'Key': KEYS, 'ConditionExpression': 'attribute_present(pk)'}
        assert any('not a DynamoDB function' in p for p in check_request('PutItem', body))

    def test_the_reserved_word_list_is_the_published_one(self):
        assert len(ddb_rules.RESERVED) == 573
        assert {'STATUS', 'NAME', 'TTL', 'STATE', 'ROLE', 'REGION', 'DATA', 'COUNT', 'SIZE', 'TYPE'} <= ddb_rules.RESERVED


# ---------------------------------------------------------------------------------------------- the source, statically

def source_files():
    return sorted(SRC.rglob('*.py'))


def literal(node, constants):
    """The text of a string expression with the unknown parts replaced by X, or None when it is not a string expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return ''.join(v.value if isinstance(v, ast.Constant) else 'X' for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = literal(node.left, constants), literal(node.right, constants)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def module_constants(tree):
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            text = literal(node.value, found)
            if text is not None:
                found[node.targets[0].id] = text
    return found


def calls_named(names):
    for path in source_files():
        tree = ast.parse(path.read_text())
        constants = module_constants(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in names:
                yield path.relative_to(SRC), node, constants


def test_no_scan_and_no_batch_write_anywhere_in_the_source():
    """The StateTable statement grants GetItem, BatchGetItem, PutItem, UpdateItem, DeleteItem and Query, nothing else."""
    forbidden = {'scan', 'batch_write_item', 'batch_writer', 'transact_write_items', 'transact_get_items', 'execute_statement',
                 'batch_execute_statement', 'execute_transaction'}
    found = sorted(f'{path}:{node.lineno} .{node.func.attr}(' for path, node, _ in calls_named(forbidden))
    assert not found, found


def test_every_literal_expression_of_the_source_follows_the_rules():
    problems = []
    for path, node, constants in calls_named({'query', 'get_item', 'put_item', 'update_item', 'delete_item', 'batch_get_item'}):
        body = {}
        for keyword in node.keywords:
            if keyword.arg in ddb_rules.EXPRESSION_FIELDS:
                text = literal(keyword.value, constants)
                if text is not None:
                    body[keyword.arg] = text
            if keyword.arg == 'ExpressionAttributeNames' and isinstance(keyword.value, ast.Dict):
                body['ExpressionAttributeNames'] = {
                    k.value: (v.value if isinstance(v, ast.Constant) else 'dynamic') for k, v in zip(keyword.value.keys, keyword.value.values)
                    if isinstance(k, ast.Constant)}
        if not body:
            continue
        # placeholders are only compared when both maps are literal in this call
        for field in ('ExpressionAttributeNames',):
            body.setdefault(field, {})
        operation = {'query': 'Query', 'get_item': 'GetItem', 'put_item': 'PutItem', 'update_item': 'UpdateItem',
                     'delete_item': 'DeleteItem', 'batch_get_item': 'BatchGetItem'}[node.func.attr]
        for problem in check_request(operation, body):
            if '(R4)' in problem:       # the values and the names are built elsewhere in the function: runtime guard covers it
                continue
            if 'does not test the partition key' in problem and 'KeyConditionExpression' not in body:
                continue
            problems.append(f'{path}:{node.lineno} {problem}')
    assert not problems, problems


def test_no_filter_expression_of_the_source_names_a_key_attribute():
    names = set(ddb_rules.KEY_ATTRIBUTES) | {'gsi1pk', 'gsi1sk'}
    offenders = []
    for path in source_files():
        tree = ast.parse(path.read_text())
        constants = module_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != 'FilterExpression':
                    continue
                text = literal(keyword.value, constants)
                if text is not None and set(ddb_rules.tokens(text)) & names:
                    offenders.append(f'{path.relative_to(SRC)}:{node.lineno} {text}')
                if text is None:
                    for inner in ast.walk(keyword.value):         # Attr('sk').eq(...) and friends
                        if isinstance(inner, ast.Call) and getattr(inner.func, 'id', '') in ('Attr', 'Key') and inner.args \
                                and isinstance(inner.args[0], ast.Constant) and inner.args[0].value in names:
                            offenders.append(f'{path.relative_to(SRC)}:{node.lineno} Attr/Key({inner.args[0].value})')
    assert not offenders, offenders


def test_the_filter_that_keeps_the_virtual_workload_out_of_the_count_uses_a_non_key_attribute():
    """W found this one: `sk <> :all` is rejected by the real service and accepted by moto."""
    text = (SRC / 'workloads' / 'store.py').read_text()
    assert "FilterExpression='workload_id <> :all'" in text and "sk <> :all" not in text


def test_batch_get_item_is_chunked_by_100_and_its_unprocessed_keys_are_retried():
    sources = {str(path): node for path, node, _ in calls_named({'batch_get_item'})}
    assert sources, 'the workload summaries read with BatchGetItem'
    for path in sorted(SRC.rglob('*.py')):
        text = path.read_text()
        if '.batch_get_item(' not in text:
            continue
        assert 'UnprocessedKeys' in text, f'{path.name}: UnprocessedKeys must be handled'
        assert '100' in text or 'MAX_BATCH' in text.upper(), f'{path.name}: the 100 key limit must be respected'


def test_every_query_loop_follows_last_evaluated_key_or_is_bounded_on_purpose():
    allowed_single_page = {
        'workloads/snapshot.py': 'history reads one page of at most 720 points (Limit) on purpose',
        'audit/reader.py': 'bounded by MAX_EVENTS / a Limit on purpose',
    }
    missing = []
    for path, node, _ in calls_named({'query'}):
        text = (SRC / path).read_text()
        if 'LastEvaluatedKey' not in text and str(path) not in allowed_single_page:
            missing.append(f'{path}:{node.lineno}')
    assert not missing, missing


# ----------------------------------------------------------------------------------------------- the guard is armed

@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        ddb.create_table(TableName='guard', BillingMode='PAY_PER_REQUEST',
                         KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                         AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                               {'AttributeName': 'sk', 'AttributeType': 'S'}])
        yield ddb.Table('guard')


def test_a_valid_request_passes_through_the_guard(table):
    table.put_item(Item={'pk': 'a', 'sk': 'b', 'status': 'ok'})
    page = table.query(KeyConditionExpression='pk = :pk', FilterExpression='#st = :s',
                       ExpressionAttributeNames={'#st': 'status'}, ExpressionAttributeValues={':pk': 'a', ':s': 'ok'})
    assert len(page['Items']) == 1


@pytest.mark.ddb_violations_expected
def test_the_guard_records_a_request_that_moto_accepts_and_dynamodb_rejects(table, monkeypatch):
    """moto 5.2.3 answers a Query that filters on the sort key and one that defines a value nobody uses; the service rejects both
    (it does reject reserved words, a repeated path and the like, and so does moto, but that is moto's version to change)."""
    violations = ddb_rules.record_violations(monkeypatch)
    table.put_item(Item={'pk': 'a', 'sk': 'b'})

    table.query(KeyConditionExpression='pk = :pk', FilterExpression='sk <> :x',
                ExpressionAttributeValues={':pk': 'a', ':x': 'c'})
    table.query(KeyConditionExpression='pk = :pk', ExpressionAttributeValues={':pk': 'a', ':unused': 'y'})

    assert any('R1' in v for v in violations) and any('R4' in v and ':unused' in v for v in violations), violations


@pytest.mark.ddb_violations_expected
def test_the_guard_sees_the_expression_that_boto3_renders_from_condition_objects(table, monkeypatch):
    from boto3.dynamodb.conditions import Attr, Key
    violations = ddb_rules.record_violations(monkeypatch)
    table.put_item(Item={'pk': 'a', 'sk': 'b', 'status': 'ok'})

    table.query(KeyConditionExpression=Key('pk').eq('a'), FilterExpression=Attr('sk').ne('c'))
    assert any('R1' in v for v in violations), violations
    del violations[:]
    table.query(KeyConditionExpression=Key('pk').eq('a'), FilterExpression=Attr('status').eq('ok'))     # boto3 uses a placeholder
    assert violations == []


# ----------------------------------------------------------------------- the autouse assertion itself is tested
# tests/conftest.py fails the test that made the request at its end. The tests above prove that the recorder sees a rejected
# request; none of them proves that the assertion which turns the record into a failure is there. These run a real pytest on a
# probe module, with this conftest as its plug-in, and look at the exit code.

PROBE_HEAD = (
    "import boto3\n"
    "import pytest\n"
    "from moto import mock_aws\n\n\n"
    "def request_that_dynamodb_rejects():\n"
    "    with mock_aws():\n"
    "        table = boto3.resource('dynamodb', region_name='us-east-1').create_table(\n"
    "            TableName='t', BillingMode='PAY_PER_REQUEST',\n"
    "            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],\n"
    "            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}])\n"
    "        table.put_item(Item={'pk': 'a', 'sk': 'b'})\n"
    "        table.query(KeyConditionExpression='pk = :pk', FilterExpression='sk <> :x',\n"
    "                    ExpressionAttributeValues={':pk': 'a', ':x': 'c'})\n\n\n"
)


def run_probe(tmp_path, body):
    import os
    import subprocess  # nosec B404 - fixed argument lists, no shell
    import sys
    agent_dir = pathlib.Path(__file__).resolve().parents[2]
    (tmp_path / 'conftest.py').write_text("pytest_plugins = ['tests.conftest']\n")
    (tmp_path / 'test_probe.py').write_text(PROBE_HEAD + body)
    environment = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'AWS_PROFILE')}
    environment.update({'PYTHONPATH': os.pathsep.join([str(agent_dir), str(agent_dir / 'src')]), 'AWS_ACCESS_KEY_ID': 'testing',
                        'AWS_SECRET_ACCESS_KEY': 'testing', 'AWS_DEFAULT_REGION': 'us-east-1', 'PYTHONDONTWRITEBYTECODE': '1'})  # nosec B105 - test value, not a credential  # pragma: allowlist secret
    return subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--rootdir', str(tmp_path),  # nosec B603 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                           str(tmp_path / 'test_probe.py')], cwd=tmp_path, env=environment, capture_output=True, text=True,
                          timeout=180)


def test_a_test_that_makes_a_rejected_request_without_the_marker_fails(tmp_path):
    """If the assertion at the end of the fixture were weakened or deleted, every filter on a key attribute, unused placeholder
    or reserved word of a new store would pass moto and be rejected by the service."""
    result = run_probe(tmp_path, "def test_probe():\n    request_that_dynamodb_rejects()\n")

    assert result.returncode == 1, result.stdout[-2000:]
    assert 'DynamoDB would reject this request' in result.stdout and 'R1' in result.stdout


def test_the_marker_is_the_only_way_to_make_such_a_request_on_purpose(tmp_path):
    result = run_probe(tmp_path, "@pytest.mark.ddb_violations_expected\ndef test_probe():\n    request_that_dynamodb_rejects()\n")

    assert result.returncode == 0, result.stdout[-2000:]


def test_a_valid_request_passes_the_probe(tmp_path):
    body = (
        "def test_probe():\n"
        "    with mock_aws():\n"
        "        table = boto3.resource('dynamodb', region_name='us-east-1').create_table(\n"
        "            TableName='t', BillingMode='PAY_PER_REQUEST',\n"
        "            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],\n"
        "            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}])\n"
        "        table.put_item(Item={'pk': 'a', 'sk': 'b', 'status': 'ok'})\n"
        "        table.query(KeyConditionExpression='pk = :pk', FilterExpression='#st = :s',\n"
        "                    ExpressionAttributeNames={'#st': 'status'}, ExpressionAttributeValues={':pk': 'a', ':s': 'ok'})\n")
    result = run_probe(tmp_path, body)

    assert result.returncode == 0, result.stdout[-2000:]
