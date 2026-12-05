# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Bounds on a request body that must hold before any code parses it.

The size cap is the one bound the web ACL of the API does not give (its body-size rule only counts). The nesting limit
protects the JSON reader: a body of about 20 KB made only of opening brackets makes `json.loads` raise RecursionError,
which would leave the Lambda as a function error and page the operator for what is a bad request.
"""

from typing import Union

# The largest request body any route accepts. The largest legitimate body is a few tens of kilobytes (a workload with 200 account
# selectors and 60 services, or an organization with its OU lists, exclusions and rules), so 128 KiB leaves a wide margin and stays
# far below the limits of API Gateway (10 MB) and of a synchronous Lambda invocation (6 MB). A larger body is refused with 413
# before any route reads it. The web ACL of the API does not enforce a body size (its SizeRestrictions_BODY rule counts only),
# so this is the one bound.
MAX_REQUEST_BODY_BYTES = 131_072

# The deepest legitimate body (an organization with rules that hold lists) nests four levels.
MAX_JSON_DEPTH = 32


def exceeds_depth(raw: Union[str, bytes, bytearray], limit: int = MAX_JSON_DEPTH) -> bool:
    """True when the JSON text nests arrays or objects deeper than `limit`; brackets inside strings do not count.

    One pass over the text, and none at all when it holds no more brackets than the limit, so the usual body costs two
    `count` calls. It judges the characters only: whether the text is valid JSON is the parser's business."""
    text = raw if isinstance(raw, str) else bytes(raw).decode('utf-8', 'replace')
    if text.count('[') + text.count('{') <= limit:
        return False
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in '[{':
            depth += 1
            if depth > limit:
                return True
        elif char in ']}':
            depth -= 1
    return False
