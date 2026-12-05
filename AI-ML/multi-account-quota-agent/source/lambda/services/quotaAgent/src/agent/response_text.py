# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The text of a model answer as the user sees it.

Amazon Nova starts its text with a <thinking> block when it is called with tools (a direct Converse call on a real
deployment showed it), and the console would show the tags and the reasoning as text. A model that returns its reasoning in
separate content blocks is not affected. The stored conversation keeps the raw text (the model reads its own earlier turns);
only the text that is returned to the user is cleaned.
"""

import re

_THINKING = re.compile(r'<thinking>.*?(?:</thinking>\s*|\Z)', re.DOTALL | re.IGNORECASE)


def visible_text(text: str) -> str:
    """`text` without its <thinking> blocks (also one that never closes), trimmed.

    When nothing is left because the whole answer was reasoning, the text as it is comes back: showing the reasoning is
    better than showing nothing."""
    cleaned = _THINKING.sub('', text or '').strip()
    return cleaned or (text or '').strip()
