"""The gateway and mcp-server agree on what a context-delivery limit is (ADR-149).

The gateway validates and stores the person's limits (`ContextDeliveryLimits`); mcp-server reads
them back and applies them to what the hooks deliver (`mcp_server/hook_delivery/person_limits.py`,
HK-1.2). Services do not import each other, so the agreement is two copies, and two copies drift
silently: a key renamed on one side reads as "no limit" on the other, which is the product default
and therefore looks healthy.

Two facts are pinned, each derived from both producers rather than restated here:

* the key set — every field the gateway accepts (the request) and answers (the response) is a
  key mcp-server reads, and nothing else;
* the floor — the smallest non-zero limit the gateway accepts is the remainder below which
  mcp-server calls a session's total spent. If the floor rose alone, a total could be left at a
  remainder no channel can use and never be announced as spent; if it fell alone, a person could
  set a limit the server treats as zero.
"""

from __future__ import annotations

from api_gateway.schemas.users import (
    CONTEXT_DELIVERY_MIN_CHARS,
    ContextDeliveryLimits,
    SetContextDeliveryLimits,
)
from mcp_server.hook_delivery import person_limits


def test_the_server_reads_every_key_the_gateway_stores_and_no_other() -> None:
    read_by_the_server = set(person_limits.KEYS)
    assert read_by_the_server == set(SetContextDeliveryLimits.model_fields), "what can be written"
    assert read_by_the_server == set(ContextDeliveryLimits.model_fields), "what is answered"


def test_the_smallest_limit_is_where_a_session_counts_as_spent() -> None:
    assert person_limits.SPENT_BELOW == CONTEXT_DELIVERY_MIN_CHARS
