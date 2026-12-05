# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Throw-away Cognito users for the acceptance run. Everything created here is deleted on close."""

import base64
import json
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

APPROVER_GROUP = "quota-approvers"
VIEWER_GROUP = "quota-viewers"
ADMIN_FLOW = "ADMIN_USER_PASSWORD_AUTH"


def decode_claims(token: str) -> Dict[str, Any]:
    """Read the claims of a JWT this process just obtained. The signature is not checked."""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def normalize_groups(claim: Any) -> List[str]:
    if isinstance(claim, list):
        return [str(g) for g in claim]
    if isinstance(claim, str):
        return [g for g in claim.strip("[]").replace(",", " ").split() if g]
    return []


def make_password() -> str:
    return f"Qs!{secrets.token_urlsafe(18)}9a"


@dataclass
class TestUser:
    __test__ = False  # not a pytest class

    role: str
    username: str
    sub: str
    id_token: str = field(repr=False)
    groups: List[str]
    password: str = field(default="", repr=False)


class TestUsers:
    __test__ = False

    def __init__(self, cognito, user_pool_id: str, client_id: str, run_id: str):
        self.cognito = cognito
        self.user_pool_id = user_pool_id
        self.client_id = client_id
        self.run_id = run_id
        self.users: Dict[str, TestUser] = {}
        self._temp_client_id: Optional[str] = None
        self._created: List[str] = []

    def create(self, role: str, groups: List[str]) -> TestUser:
        username = f"qs-verify-{self.run_id}-{role}@example.com"
        password = make_password()
        self.cognito.admin_create_user(
            UserPoolId=self.user_pool_id, Username=username, MessageAction="SUPPRESS",
            UserAttributes=[{"Name": "email", "Value": username}, {"Name": "email_verified", "Value": "true"}],
        )
        self._created.append(username)
        self.cognito.admin_set_user_password(UserPoolId=self.user_pool_id, Username=username,
                                             Password=password, Permanent=True)
        for group in groups:
            self.cognito.admin_add_user_to_group(UserPoolId=self.user_pool_id, Username=username, GroupName=group)
        token = self._sign_in(username, password)
        claims = decode_claims(token)
        user = TestUser(role, username, claims["sub"], token, normalize_groups(claims.get("cognito:groups")), password)
        self.users[role] = user
        return user

    def _sign_in(self, username: str, password: str) -> str:
        params = {"USERNAME": username, "PASSWORD": password}
        try:
            return self._auth(self._temp_client_id or self.client_id, params)
        except self.cognito.exceptions.InvalidParameterException:
            # The deployed app client uses the authorization-code flow only. Add a short-lived client
            # that allows the admin flow; it is deleted in close().
            self._temp_client_id = self.cognito.create_user_pool_client(
                UserPoolId=self.user_pool_id, ClientName=f"qs-verify-{self.run_id}", GenerateSecret=False,
                ExplicitAuthFlows=[ADMIN_FLOW, "ALLOW_REFRESH_TOKEN_AUTH"],
            )["UserPoolClient"]["ClientId"]
            return self._auth(self._temp_client_id, params)

    def _auth(self, client_id: str, params: Dict[str, str]) -> str:
        result = self.cognito.admin_initiate_auth(UserPoolId=self.user_pool_id, ClientId=client_id,
                                                  AuthFlow=ADMIN_FLOW, AuthParameters=params)
        if "AuthenticationResult" not in result:
            raise RuntimeError(f"Sign-in returned a {result.get('ChallengeName')} challenge; "
                               "set MfaMode to OFF or OPTIONAL for the verification run.")
        return result["AuthenticationResult"]["IdToken"]

    def close(self) -> List[str]:
        """Delete everything created. Returns the problems met so the report can show them."""
        problems = []
        for username in self._created:
            try:
                self.cognito.admin_delete_user(UserPoolId=self.user_pool_id, Username=username)
            except Exception as err:
                problems.append(f"could not delete user {username}: {err}")
        if self._temp_client_id:
            try:
                self.cognito.delete_user_pool_client(UserPoolId=self.user_pool_id, ClientId=self._temp_client_id)
            except Exception as err:
                problems.append(f"could not delete app client {self._temp_client_id}: {err}")
        return problems
