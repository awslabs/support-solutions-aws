# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Rules of the real Amazon DynamoDB service that the in-memory fake (moto) does not enforce.

Every offline test of this package runs against moto, which accepts requests that DynamoDB rejects. The rules below are the
ones that have bitten code like this before; `check_request` applies them to one serialized request and returns the
violations as readable strings. `tests/conftest.py` runs it on every DynamoDB request any test makes (so expressions built
at run time are covered too) and fails the test that made a violating request; `tests/unit/test_dynamodb_rules.py` pins the
rules themselves and walks the source for what can be seen without running it.

The rules are re-implemented from the public service documentation (expression syntax, reserved words, item and batch
limits); they are not verified against the real service. A request these rules accept can still be rejected by DynamoDB.

  R1  a FilterExpression of a Query may not name a key attribute (pk or sk)
  R2  an attribute name that is a reserved word must go through ExpressionAttributeNames in every expression
  R3  a KeyConditionExpression tests the partition key with = and never with begins_with
  R4  every name and value placeholder that is used is defined, and every one that is defined is used
  R5  an UpdateExpression may not change a key attribute and may not name one path twice
  R6  a key attribute value is never the empty string
  R7  a BatchGetItem has at most 100 keys per table and no duplicate key
  R8  an item is smaller than 400 KB
  R9  ReturnValues is one that the operation accepts, and ConsistentRead is not asked of a global secondary index
"""

import base64
import json
import pathlib
import re
from typing import Any, Dict, Iterable, List, Set, Tuple

RESERVED = frozenset(
    word.strip().upper()
    for word in (pathlib.Path(__file__).parent / 'fixtures' / 'dynamodb_reserved_words.txt').read_text().split())
KEY_ATTRIBUTES = ('pk', 'sk', 'gsi1pk', 'gsi1sk')       # the table keys and the keys of the audit table's index
MAX_ITEM_BYTES = 400 * 1024
MAX_BATCH_GET_KEYS = 100
FUNCTIONS = {'attribute_exists', 'attribute_not_exists', 'attribute_type', 'begins_with', 'contains', 'size',
             'if_not_exists', 'list_append'}
CONDITION_WORDS = {'AND', 'OR', 'NOT', 'BETWEEN', 'IN'}
UPDATE_WORDS = {'SET', 'REMOVE', 'ADD', 'DELETE'}
RETURN_VALUES = {
    'PutItem': {'NONE', 'ALL_OLD'}, 'DeleteItem': {'NONE', 'ALL_OLD'},
    'UpdateItem': {'NONE', 'ALL_OLD', 'UPDATED_OLD', 'ALL_NEW', 'UPDATED_NEW'},
}
EXPRESSION_FIELDS = ('KeyConditionExpression', 'FilterExpression', 'ConditionExpression', 'UpdateExpression',
                     'ProjectionExpression')
_TOKEN = re.compile(r'#\w+|:\w+|[A-Za-z_]\w*|\d+(?:\.\d+)?|<>|<=|>=|[=<>(),.+\[\]-]|\s+|.', re.DOTALL)


def tokens(expression: str) -> List[str]:
    return [t for t in _TOKEN.findall(expression) if not t.isspace()]


def attribute_references(expression: str, kind: str) -> Tuple[List[str], List[str], List[str], Set[str], Set[str]]:
    """(bare names, #names, problems, #placeholders used, :values used) of one expression."""
    toks = tokens(expression)
    bare: List[str] = []
    hashed: List[str] = []
    problems: List[str] = []
    values: Set[str] = set()
    for index, tok in enumerate(toks):
        following = toks[index + 1] if index + 1 < len(toks) else ''
        if tok.startswith('#'):
            hashed.append(tok)
        elif tok.startswith(':'):
            values.add(tok)
        elif re.match(r'[A-Za-z_]', tok):
            if tok.upper() in CONDITION_WORDS and kind != 'projection':      # AND OR NOT BETWEEN IN, also before a parenthesis
                continue
            if tok.upper() in UPDATE_WORDS and kind == 'update':
                continue
            if following == '(':
                if tok.lower() not in FUNCTIONS:
                    problems.append(f'{tok}() is not a DynamoDB function')
                continue
            bare.append(tok)
    return bare, hashed, problems, set(hashed), values


def _typed_size(value: Dict[str, Any]) -> int:
    (kind, inner), = value.items()
    if kind == 'S':
        return len(inner.encode('utf-8'))
    if kind == 'N':
        return len(str(inner).replace('-', '').replace('.', '')) // 2 + 2
    if kind == 'B':
        try:
            return len(base64.b64decode(inner))
        except Exception:  # noqa: BLE001 - not base64: count the text
            return len(inner)
    if kind in ('BOOL', 'NULL'):
        return 1
    if kind == 'L':
        return 3 + sum(1 + _typed_size(v) for v in inner)
    if kind == 'M':
        return 3 + sum(len(k.encode('utf-8')) + 1 + _typed_size(v) for k, v in inner.items())
    if kind in ('SS', 'NS'):
        return sum(len(str(v).encode('utf-8')) for v in inner)
    if kind == 'BS':
        return sum(len(base64.b64decode(v)) for v in inner)
    return len(json.dumps(inner))


def item_size(item: Dict[str, Any]) -> int:
    """The size DynamoDB counts for an item: attribute names plus values."""
    return sum(len(name.encode('utf-8')) + _typed_size(value) for name, value in item.items())


def _keys_of(request_items: Dict[str, Any]) -> Iterable[Tuple[str, List[Dict[str, Any]]]]:
    for table, spec in request_items.items():
        yield table, spec.get('Keys', [])


def update_targets(expression: str, names: Dict[str, str]) -> List[str]:
    """The attribute each action of an UpdateExpression changes (the first element of its path), in order."""
    targets: List[str] = []
    depth, at_start = 0, False
    for tok in tokens(expression):
        if depth == 0 and tok.upper() in UPDATE_WORDS:
            at_start = True
        elif tok == '(':
            depth += 1
        elif tok == ')':
            depth -= 1
        elif tok == ',' and depth == 0:
            at_start = True
        elif at_start:
            if tok.startswith('#') or re.match(r'[A-Za-z_]', tok):
                targets.append(names.get(tok, tok))
            at_start = False
    return targets


def check_request(operation: str, body: Dict[str, Any]) -> List[str]:
    """The rules a serialized DynamoDB request breaks, as strings; an empty list when it breaks none."""
    found: List[str] = []
    names = body.get('ExpressionAttributeNames') or {}
    values = body.get('ExpressionAttributeValues') or {}
    used_names: Set[str] = set()
    used_values: Set[str] = set()

    for field in EXPRESSION_FIELDS:
        expression = body.get(field)
        if not expression:
            continue
        kind = {'UpdateExpression': 'update', 'ProjectionExpression': 'projection'}.get(field, 'condition')
        bare, hashed, problems, used_hash, used_value = attribute_references(expression, kind)
        found.extend(f'{field}: {p}' for p in problems)
        used_names |= used_hash
        used_values |= used_value
        for name in bare:
            if name.upper() in RESERVED:
                found.append(f'{field}: "{name}" is a reserved word and must be a #placeholder (R2)')
        real = [names.get(h, h) for h in hashed] + bare
        for h in hashed:
            if h not in names:
                found.append(f'{field}: {h} is not defined in ExpressionAttributeNames (R4)')
        if operation == 'Query' and field == 'FilterExpression':
            for name in real:
                if name in KEY_ATTRIBUTES:
                    found.append(f'FilterExpression names the key attribute {name} (R1)')
        if field == 'KeyConditionExpression':
            partition = 'gsi1pk' if body.get('IndexName') else 'pk'       # the audit table's index has its own partition key
            toks = tokens(expression)
            for position, tok in enumerate(toks):
                if tok.lower() == 'begins_with' and names.get(toks[position + 2], toks[position + 2]) == partition:
                    found.append(f'KeyConditionExpression uses begins_with on the partition key {partition} (R3)')
            equal = [i for i, tok in enumerate(toks) if names.get(tok, tok) == partition and i + 1 < len(toks) and toks[i + 1] == '=']
            if not equal:
                found.append(f'KeyConditionExpression does not test the partition key {partition} with = (R3)')
        if field == 'UpdateExpression':
            for name in real:
                if name in KEY_ATTRIBUTES:
                    found.append(f'UpdateExpression changes the key attribute {name} (R5)')

    # the same top-level attribute twice in one update ("Two document paths overlap") and a section used twice
    targets = update_targets(body.get('UpdateExpression', '') or '', names)
    repeated = sorted({t for t in targets if targets.count(t) > 1})
    if repeated:
        found.append(f'UpdateExpression names a path twice: {repeated} (R5)')
    sections = [t.upper() for t in tokens(body.get('UpdateExpression', '') or '') if t.upper() in UPDATE_WORDS]
    for section in sorted(set(sections)):
        if sections.count(section) > 1:
            found.append(f'UpdateExpression uses {section} more than once (R5)')

    for key in used_names:
        if key not in names:
            found.append(f'name placeholder {key} is used but not defined (R4)')
    for key in names:
        if key not in used_names:
            found.append(f'ExpressionAttributeNames defines {key} but no expression uses it (R4)')
    for key in used_values:
        if key not in values:
            found.append(f'value placeholder {key} is used but not defined (R4)')
    for key in values:
        if key not in used_values:
            found.append(f'ExpressionAttributeValues defines {key} but no expression uses it (R4)')

    item = body.get('Item')
    key = body.get('Key')
    for label, mapping in (('Item', item), ('Key', key)):
        for attribute in KEY_ATTRIBUTES:
            if mapping is not None and (attribute in mapping or label == 'Key') and mapping.get(attribute, {}).get('S') == '':
                found.append(f'{label}.{attribute} is the empty string (R6)')
    if item is not None and item_size(item) >= MAX_ITEM_BYTES:
        found.append(f'the item is {item_size(item)} bytes, the limit is {MAX_ITEM_BYTES} (R8)')

    return_values = body.get('ReturnValues')
    if return_values and operation in RETURN_VALUES and return_values not in RETURN_VALUES[operation]:
        found.append(f'ReturnValues {return_values} is not valid for {operation} (R9)')

    if body.get('IndexName') and body.get('ConsistentRead'):
        found.append('ConsistentRead is not supported on a global secondary index (R9)')

    if operation == 'BatchGetItem':
        for table, keys in _keys_of(body.get('RequestItems') or {}):
            if len(keys) > MAX_BATCH_GET_KEYS:
                found.append(f'BatchGetItem asks {len(keys)} keys of {table}, the limit is {MAX_BATCH_GET_KEYS} (R7)')
            seen = [json.dumps(k, sort_keys=True) for k in keys]
            if len(seen) != len(set(seen)):
                found.append(f'BatchGetItem repeats a key of {table} (R7)')
            for entry in keys:
                for attribute in KEY_ATTRIBUTES:
                    if entry.get(attribute, {}).get('S') == '':
                        found.append(f'BatchGetItem key {attribute} is the empty string (R6)')
    return found


def record_violations(monkeypatch) -> List[str]:
    """Patch botocore so that every DynamoDB request made from now on is checked; the returned list collects the violations.

    The check runs where the serialized request is about to leave for the service (BaseClient._make_request), so expressions
    that the code builds at run time, and the ones boto3.dynamodb.conditions renders, are checked as DynamoDB would see them."""
    from botocore.client import BaseClient

    violations: List[str] = []
    original = BaseClient._make_request

    def checked(self, operation_model, request_dict, request_context):
        if operation_model.service_model.service_name == 'dynamodb':
            try:
                body = request_dict.get('body')
                body = json.loads(body) if isinstance(body, (str, bytes, bytearray)) else (body or {})
                violations.extend(f'{operation_model.name}: {problem}' for problem in check_request(operation_model.name, body))
            except Exception as exc:  # noqa: BLE001 - a bug of the checker must not look like a pass
                violations.append(f'{operation_model.name}: the request could not be checked ({type(exc).__name__}: {exc})')
        return original(self, operation_model, request_dict, request_context)

    monkeypatch.setattr(BaseClient, '_make_request', checked)
    return violations
