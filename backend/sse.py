# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared Server-Sent Events formatting.

Every streaming route in the backend emits SSE data lines. Before this module
existed the ``f"data: {json.dumps(...)}\\n\\n"`` expression was hand-written at
each yield site; this helper keeps the wire format defined in exactly one
place. The output is byte-identical to the previous inline expressions: the
payload is serialized with ``json.dumps`` and no extra keyword arguments.
"""

import json


def sse_event(payload: dict) -> str:
    """Format a payload as one SSE data line: ``data: <json>\\n\\n``."""
    return f"data: {json.dumps(payload)}\n\n"
