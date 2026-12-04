# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The AWS calls the code makes against the IAM the infrastructure grants.

The code (this package) and the policies (source/resources/lib/*.ts, spoke/*.yaml) are separate code bases. Moto
and the fakes of the offline tests answer every call, so a call that no policy allows is not seen until a real deployment. This
file lists the AWS calls found in the source and pins them against the statements the roles hold.

POLICY below is the grant as the infrastructure code states it (agent-policies.ts, org-access.ts,
org-sync.construct.ts and the reader role of the onboarding template). When those files are present next to the Lambda code the
tests also compare POLICY with them, so a change on either side fails here. Set QS_R2_CDK_LIB and QS_R2_SPOKE_DIR to point at
copies of the two directories.
"""

import ast
import os
import pathlib
import re

import pytest

PY_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = PY_ROOT / 'src'
REPO = PY_ROOT.parents[3]
CDK_LIB = pathlib.Path(os.environ.get('QS_R2_CDK_LIB') or REPO / 'source' / 'resources' / 'lib')
SPOKE_DIR = pathlib.Path(os.environ.get('QS_R2_SPOKE_DIR') or REPO / 'spoke')

ORGANIZATIONS_READ = {
    'organizations:DescribeOrganization', 'organizations:ListRoots', 'organizations:ListOrganizationalUnitsForParent',
    'organizations:DescribeOrganizationalUnit', 'organizations:ListAccounts', 'organizations:ListAccountsForParent',
}
# Statement id -> actions, as the hub roles hold them. AGENT ONLY marks the statements the scanner role does not hold.
POLICY = {
    'StateTable': {'dynamodb:GetItem', 'dynamodb:BatchGetItem', 'dynamodb:PutItem', 'dynamodb:UpdateItem',
                   'dynamodb:DeleteItem', 'dynamodb:Query'},
    'AuditAppendOnly': {'dynamodb:PutItem', 'dynamodb:GetItem', 'dynamodb:Query'},
    'ReadStackParameters': {'ssm:GetParameter'},
    'ManageAccountParameters': {'ssm:PutParameter', 'ssm:DeleteParameter'},                                # AGENT ONLY
    'AssumeSpokeRoles': {'sts:AssumeRole', 'sts:TagSession'},
    'AssumeOrgReaderRole': {'sts:AssumeRole', 'sts:TagSession'},
    'OrganizationsReadInHubAccount': ORGANIZATIONS_READ,
    'StartFleetScan': {'lambda:InvokeFunction'},                                                           # AGENT ONLY
    'StartOrganizationSync': {'lambda:InvokeFunction'},                                                    # AGENT ONLY
}
AGENT_ONLY = {'ManageAccountParameters', 'StartFleetScan', 'StartOrganizationSync'}
READER_ROLE = ORGANIZATIONS_READ

SNAKE_TO_ACTION = {
    'get_item': 'dynamodb:GetItem', 'put_item': 'dynamodb:PutItem', 'update_item': 'dynamodb:UpdateItem',
    'delete_item': 'dynamodb:DeleteItem', 'query': 'dynamodb:Query', 'batch_get_item': 'dynamodb:BatchGetItem',
    'get_parameter': 'ssm:GetParameter', 'get_parameters': 'ssm:GetParameters',
    'get_parameters_by_path': 'ssm:GetParametersByPath', 'put_parameter': 'ssm:PutParameter',
    'delete_parameter': 'ssm:DeleteParameter', 'add_tags_to_resource': 'ssm:AddTagsToResource',
    'describe_parameters': 'ssm:DescribeParameters', 'assume_role': 'sts:AssumeRole',
}
ORGANIZATIONS_CALLS = {
    'describe_organization', 'list_roots', 'list_accounts', 'list_accounts_for_parent',
    'list_organizations_units_for_parent', 'list_organizational_units_for_parent', 'describe_organizational_unit',
    'list_children', 'list_parents', 'describe_account',
}


def pascal(snake):
    return ''.join(part.capitalize() for part in snake.split('_'))


def calls_in_source():
    """(relative path, action) for every AWS API call that the source makes and that this file knows how to name."""
    found = []
    for path in sorted(SRC.rglob('*.py')):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')
            relative = str(path.relative_to(SRC))
            if name in SNAKE_TO_ACTION and isinstance(func, ast.Attribute):
                found.append((relative, SNAKE_TO_ACTION[name]))
                if name == 'assume_role' and any(k.arg == 'Tags' for k in node.keywords):
                    found.append((relative, 'sts:TagSession'))
            elif name in ('_call', '_pages') and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in ORGANIZATIONS_CALLS:
                found.append((relative, f'organizations:{pascal(node.args[0].value)}'))
            elif name == 'invoke' and any(k.arg == 'FunctionName' for k in node.keywords):
                found.append((relative, 'lambda:InvokeFunction'))
    return found


def actions(service):
    return {action for _, action in calls_in_source() if action.startswith(service + ':')}


# ---------------------------------------------------------------------------------------- what the code calls vs POLICY

def test_every_dynamodb_call_of_the_source_is_in_the_state_table_statement():
    assert actions('dynamodb') <= POLICY['StateTable']
    assert actions('dynamodb') == POLICY['StateTable']       # and every action of the statement has a caller


def test_the_ssm_calls_are_reads_and_writes_the_statements_allow_and_only_registry_code_writes():
    assert actions('ssm') <= POLICY['ReadStackParameters'] | POLICY['ManageAccountParameters']
    # and every SSM action of the statements has a caller (GetParameters, GetParametersByPath and AddTagsToResource were granted
    # with no caller and were removed)
    assert actions('ssm') == POLICY['ReadStackParameters'] | POLICY['ManageAccountParameters']
    assert POLICY['ReadStackParameters'] == {'ssm:GetParameter'}
    assert POLICY['ManageAccountParameters'] == {'ssm:PutParameter', 'ssm:DeleteParameter'}
    writers = {path for path, action in calls_in_source() if action in ('ssm:PutParameter', 'ssm:DeleteParameter')}
    # ManageAccountParameters is held by the agent role only; the scanner and OrgSync roles must never reach these
    assert writers == {'accounts/registry.py', 'accounts/organizations.py'}


@pytest.mark.parametrize('service', ['dynamodb', 'ssm', 'sts', 'lambda', 'organizations'])
def test_every_action_the_roles_are_granted_for_a_service_has_a_caller_in_the_source(service):
    """Least privilege in both directions: the code calls nothing the table lacks (checked per service above), and the table lists
    no action that nothing calls."""
    granted = {action for statement in POLICY.values() for action in statement if action.startswith(service + ':')}
    assert granted == actions(service), sorted(granted ^ actions(service))


def test_the_scanner_and_org_sync_code_paths_never_write_a_parameter_or_start_a_function():
    scanner_side = ('fleet/', 'workloads/', 'accounts/org_sync.py', 'accounts/org_discovery.py', 'accounts/factory.py')
    forbidden = {'ssm:PutParameter', 'ssm:DeleteParameter', 'ssm:AddTagsToResource', 'lambda:InvokeFunction'}
    offenders = [(p, a) for p, a in calls_in_source() if p.startswith(scanner_side) and a in forbidden]
    assert not offenders, offenders


def test_the_organizations_actions_granted_are_exactly_the_operations_the_code_calls():
    called = actions('organizations')
    assert called == {
        'organizations:DescribeOrganization', 'organizations:ListRoots', 'organizations:ListAccounts',
        'organizations:ListAccountsForParent', 'organizations:ListOrganizationalUnitsForParent',
        'organizations:DescribeOrganizationalUnit'}
    # Least privilege: no action is granted that nothing calls (ListChildren, ListParents and DescribeAccount were removed), and
    # every call has an Allow in the hub policy and in the reader role of the onboarding template.
    assert called == POLICY['OrganizationsReadInHubAccount'] == READER_ROLE
    assert not {'organizations:ListChildren', 'organizations:ListParents', 'organizations:DescribeAccount'} & READER_ROLE


def test_no_organizations_call_is_a_write():
    writes = re.compile(r'^organizations:(Create|Delete|Update|Move|Remove|Close|Invite|Leave|Put|Attach|Detach|Enable|Disable|Register|Deregister)')
    assert not [a for a in actions('organizations') | POLICY['OrganizationsReadInHubAccount'] if writes.match(a)]


def test_both_assume_role_sites_pass_session_tags_so_both_policies_need_tag_session():
    sites = {path for path, action in calls_in_source() if action == 'sts:TagSession'}
    assert sites == {'accounts/factory.py', 'accounts/org_discovery.py'}
    assert 'sts:TagSession' in POLICY['AssumeSpokeRoles'] and 'sts:TagSession' in POLICY['AssumeOrgReaderRole']


def test_the_functions_the_agent_starts_are_the_two_it_has_statements_for():
    invokers = {path for path, action in calls_in_source() if action == 'lambda:InvokeFunction'}
    assert invokers == {'api/admin.py', 'api/orgs.py'}
    env_names = {m for p in ('api/admin.py', 'api/orgs.py') for m in re.findall(r"'([A-Z_]+_FUNCTION)'", (SRC / p).read_text())}
    assert env_names == {'FLEET_SCANNER_FUNCTION', 'ORG_SYNC_FUNCTION'}


# ----------------------------------------------------------------------------- POLICY against the infrastructure files

def cdk_text(name):
    """The text of a construct. The files are in the repository, so a missing one fails; only an explicit QS_R2_CDK_LIB that
    lacks org-access.ts is skipped."""
    if not (CDK_LIB / 'org-access.ts').is_file():
        if os.environ.get('QS_R2_CDK_LIB'):
            pytest.skip('QS_R2_CDK_LIB does not contain org-access.ts')
        pytest.fail(f'the infrastructure files are missing from the repository tree: {CDK_LIB}')
    return (CDK_LIB / name).read_text()


def sid_actions(text, sid):
    match = re.search(rf'sid:\s*"{sid}",(?:[^{{}}]*?)actions:\s*\[(.*?)\]', text, re.DOTALL)
    assert match, f'no statement {sid}'
    return set(re.findall(r'"([a-z0-9-]+:[A-Za-z*]+)"', match.group(1)))


@pytest.mark.parametrize('sid,file', [
    ('StateTable', 'agent-policies.ts'), ('AuditAppendOnly', 'agent-policies.ts'),
    ('ReadStackParameters', 'agent-policies.ts'), ('ManageAccountParameters', 'agent-policies.ts'),
    ('AssumeSpokeRoles', 'agent-policies.ts'), ('AssumeOrgReaderRole', 'org-access.ts'),
    ('StartFleetScan', 'quota-intelligence-agent.construct.ts'), ('StartOrganizationSync', 'org-sync.construct.ts'),
])
def test_policy_table_equals_the_statement_in_the_construct(sid, file):
    assert sid_actions(cdk_text(file), sid) == POLICY[sid], sid


def test_the_hub_organizations_actions_equal_the_table():
    text = cdk_text('org-access.ts')
    block = re.search(r'ORGANIZATIONS_READ_ACTIONS\s*=\s*\[(.*?)\];', text, re.DOTALL)
    assert block
    assert set(re.findall(r'"(organizations:[A-Za-z]+)"', block.group(1))) == POLICY['OrganizationsReadInHubAccount']


def test_the_manage_statement_is_held_by_the_agent_role_only():
    agent = cdk_text('quota-intelligence-agent.construct.ts')
    scanner = cdk_text('fleet-scanner.construct.ts')
    assert 'grantAccountRegistration' in agent and 'grantAccountRegistration' not in scanner
    assert 'grantSpokeAccess' in scanner and 'grantStateTable' in scanner
    org_sync = cdk_text('org-sync.construct.ts')
    assert 'role: props.scannerRole' in org_sync          # OrgSync runs as the scanner role: no parameter writes for it


def test_the_reader_role_policy_of_the_onboarding_template_equals_the_hub_actions():
    yaml = pytest.importorskip('yaml')
    path = SPOKE_DIR / 'service-quota-agent-org-onboarding.template.yaml'
    if not path.is_file():
        if os.environ.get('QS_R2_SPOKE_DIR'):
            pytest.skip('QS_R2_SPOKE_DIR does not contain the onboarding template')
        pytest.fail(f'the onboarding template is missing from the repository tree: {path}')

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor('!', lambda loader, suffix, node: loader.construct_scalar(node) if isinstance(
        node, yaml.ScalarNode) else (loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode)
                                     else loader.construct_mapping(node)))
    template = yaml.load(path.read_text(), Loader=Loader)
    policies = template['Resources']['OrgReaderRole']['Properties']['Policies']
    statements = [s for p in policies for s in p['PolicyDocument']['Statement']]
    reader = next(s for s in statements if s.get('Sid') == 'OrganizationsReadOnly')
    assert set(reader['Action']) == READER_ROLE == POLICY['OrganizationsReadInHubAccount']
    assert reader['Effect'] == 'Allow' and reader['Resource'] == '*'
