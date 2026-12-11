"""A token minted for the knowledge reviewer reads only, and reads as one line (ADR-195, KC-2.4).

Both are signed CLAIMS, for the same reason `treeless` is: a header or a tool argument is the
caller's word, and the caller here is a model reading text other people wrote. Only a holder of
the deployment secret can set them, so a model handed the token cannot widen it by asking.

Each claim is read strictly. `read_only` counts only when it is the JSON `true` — the string
"false" is truthy, and a decoder that asked for truthiness would close every write to a caller
that said "false" while leaving open the one that said nothing, which is the opposite of what a
narrowing claim is for. `reads_branch` counts only as text.
"""

from __future__ import annotations

import jwt
import pytest
from ai_council_shared.auth import mint_session_token, validate_jwt

pytestmark = pytest.mark.requirement("R-KR-40")

SECRET = "a-test-secret-that-is-long-enough-1234"


def _token(**claims: object) -> str:
    payload: dict[str, object] = {"sub": "owner-1", "type": "session", **claims}
    return jwt.encode(payload, SECRET, algorithm="HS256")


def test_the_reviewer_s_token_carries_both_claims_through_the_shared_validator() -> None:
    token = mint_session_token(
        "owner-1", SECRET, company_id="c-1", read_only=True, reads_branch="feat/x",
        job="knowledge_review",
    )

    info = validate_jwt(token, SECRET)

    assert (info.read_only, info.reads_branch, info.job) == (True, "feat/x", "knowledge_review")


def test_an_ordinary_token_reads_and_writes_as_its_own_branch() -> None:
    """The control: every token minted before these claims existed, and every login, is neither."""
    info = validate_jwt(mint_session_token("u-1", SECRET), SECRET)

    assert (info.read_only, info.reads_branch) == (False, "")


@pytest.mark.parametrize("spelled", ["true", "True", 1, "yes"])
def test_read_only_is_the_json_true_and_nothing_that_merely_looks_like_it(spelled: object) -> None:
    assert validate_jwt(_token(read_only=spelled), SECRET).read_only is False


def test_reads_branch_is_text_or_nothing() -> None:
    assert validate_jwt(_token(reads_branch=["main"]), SECRET).reads_branch == ""
