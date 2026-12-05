# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Thin HTTP client for the Multi-Account Quota Agent API with the response fields the checks read."""

import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

DEFAULT_TIMEOUT_S = 40


@dataclass
class ApiResponse:
    status: int
    headers: Dict[str, str]
    body: Any
    text: str
    elapsed_s: float

    @property
    def correlation_header(self) -> str:
        return self.headers.get("x-correlation-id", "")

    @property
    def correlation_body(self) -> str:
        return self.body.get("correlation_id", "") if isinstance(self.body, dict) else ""


def extract_list(body: Any, *keys: str) -> List[Any]:
    """A list payload, whether the API returns it bare or under one of ``keys``."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in keys:
            if isinstance(body.get(key), list):
                return body[key]
    return []


class Api:
    def __init__(self, base_url: str, origin: str = "", session: Optional[Any] = None, timeout_s: float = DEFAULT_TIMEOUT_S):
        self.base_url = base_url.rstrip("/")
        self.origin = origin
        self.session = session or requests.Session()
        self.timeout_s = timeout_s

    def call(self, method: str, path: str, token: Optional[str] = None, json_body: Optional[Any] = None,
             params: Optional[Dict[str, str]] = None, correlation_id: Optional[str] = None,
             headers: Optional[Dict[str, str]] = None) -> ApiResponse:
        request_headers = {"Content-Type": "application/json"}
        if token:
            request_headers["Authorization"] = token
        if correlation_id:
            request_headers["X-Correlation-Id"] = correlation_id
        if self.origin:
            request_headers["Origin"] = self.origin
        request_headers.update(headers or {})
        started = time.monotonic()
        response = self.session.request(method, self.base_url + path, headers=request_headers, params=params,
                                        json=json_body, timeout=self.timeout_s)
        elapsed = time.monotonic() - started
        try:
            body = response.json() if response.text else None
        except ValueError:
            body = None
        return ApiResponse(response.status_code, {k.lower(): v for k, v in response.headers.items()},
                           body, response.text, round(elapsed, 2))


def new_correlation_id() -> str:
    return str(uuid.uuid4())
