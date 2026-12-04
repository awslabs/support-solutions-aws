# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import base64
import json

import pytest

from qs_verify import cognito


def make_jwt(claims):
    def enc(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


def test_decode_claims_handles_unpadded_payloads():
    assert cognito.decode_claims(make_jwt({"sub": "abc", "x": "yy"})) == {"sub": "abc", "x": "yy"}


@pytest.mark.parametrize("claim,expected", [
    (["a", "b"], ["a", "b"]), ("[a, b]", ["a", "b"]), ("a", ["a"]), (None, []), ("", [])])
def test_normalize_groups(claim, expected):
    assert cognito.normalize_groups(claim) == expected


def test_passwords_are_random_and_meet_the_pool_policy():
    first, second = cognito.make_password(), cognito.make_password()
    assert first != second
    assert any(c.isupper() for c in first) and any(c.islower() for c in first)
    assert any(c.isdigit() for c in first) and any(not c.isalnum() for c in first) and len(first) >= 12


class FakeCognito:
    class exceptions:
        class InvalidParameterException(Exception):
            pass

    def __init__(self, admin_flow_enabled):
        self.admin_flow_enabled = admin_flow_enabled
        self.calls = []
        self.clients_created = []
        self.deleted = []

    def admin_create_user(self, **kwargs):
        self.calls.append(("create", kwargs["Username"]))

    def admin_set_user_password(self, **kwargs):
        self.calls.append(("password", kwargs["Username"]))
        assert kwargs["Permanent"] is True

    def admin_add_user_to_group(self, **kwargs):
        self.calls.append(("group", kwargs["GroupName"]))

    def admin_initiate_auth(self, **kwargs):
        if kwargs["ClientId"] == "stack-client" and not self.admin_flow_enabled:
            raise self.exceptions.InvalidParameterException("Auth flow not enabled for this client")
        return {"AuthenticationResult": {"IdToken": make_jwt({"sub": "sub-1", "cognito:groups": ["quota-approvers"]})}}

    def create_user_pool_client(self, **kwargs):
        self.clients_created.append(kwargs)
        return {"UserPoolClient": {"ClientId": "temp-client"}}

    def delete_user_pool_client(self, **kwargs):
        self.deleted.append(("client", kwargs["ClientId"]))

    def admin_delete_user(self, **kwargs):
        self.deleted.append(("user", kwargs["Username"]))


def test_create_signs_in_with_the_stack_client_when_the_admin_flow_is_allowed():
    fake = FakeCognito(admin_flow_enabled=True)
    users = cognito.TestUsers(fake, "pool", "stack-client", "abc12345")
    user = users.create("approver", ["quota-approvers"])
    assert (user.sub, user.groups, user.username) == ("sub-1", ["quota-approvers"], "qs-verify-abc12345-approver@example.com")
    assert fake.clients_created == []


def test_create_falls_back_to_a_temporary_client_and_close_deletes_everything():
    fake = FakeCognito(admin_flow_enabled=False)
    users = cognito.TestUsers(fake, "pool", "stack-client", "abc12345")
    users.create("viewer_a", ["quota-viewers"])
    users.create("viewer_b", ["quota-viewers"])
    assert len(fake.clients_created) == 1
    assert fake.clients_created[0]["GenerateSecret"] is False
    assert users.close() == []
    assert sorted(kind for kind, _ in fake.deleted) == ["client", "user", "user"]


def test_close_reports_what_it_could_not_delete():
    fake = FakeCognito(admin_flow_enabled=True)
    users = cognito.TestUsers(fake, "pool", "stack-client", "r")
    users.create("viewer_a", [])

    def broken(**kwargs):
        raise RuntimeError("denied")
    fake.admin_delete_user = broken
    problems = users.close()
    assert len(problems) == 1 and "could not delete user" in problems[0]


def test_a_sign_in_challenge_is_explained():
    fake = FakeCognito(admin_flow_enabled=True)
    fake.admin_initiate_auth = lambda **kwargs: {"ChallengeName": "SOFTWARE_TOKEN_MFA"}
    with pytest.raises(RuntimeError, match="MfaMode"):
        cognito.TestUsers(fake, "pool", "stack-client", "r").create("viewer_a", [])


def test_a_test_user_never_prints_its_token_or_password():
    fake = FakeCognito(admin_flow_enabled=True)
    user = cognito.TestUsers(fake, "pool", "stack-client", "r").create("viewer_a", [])
    assert user.password and user.id_token
    assert user.password not in repr(user) and user.id_token not in repr(user)
