from __future__ import annotations

from typing import Annotated

from ai_council_shared.knowledge_redelivery import REDELIVERY_WINDOW_MAX_MINUTES
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictInt

from api_gateway.schemas.auth import Email


class CreateUserRequest(BaseModel):
    """Admin request to create a new user."""

    email: Email
    name: str
    password: str = Field(min_length=8)
    role: str = "user"


class UpdateUserRequest(BaseModel):
    """Admin request to update a user."""

    name: str | None = None
    role: str | None = None
    is_active: bool | None = None


class ChangePasswordRequest(BaseModel):
    """User request to change own password."""

    old_password: str
    new_password: str = Field(min_length=8)


class UserListResponse(BaseModel):
    """Paginated list of users."""

    users: list[UserResponse]
    total: int
    page: int
    page_size: int


class UserResponse(BaseModel):
    """Full user info for admin views."""

    id: str
    email: str
    name: str
    role: str
    is_active: bool
    created_at: str | None = None
    last_login_at: str | None = None


class ApiKeyResponse(BaseModel):
    """API key info (without the raw key)."""

    id: str
    name: str
    key_prefix: str
    is_active: bool
    created_at: str | None = None
    last_used_at: str | None = None


class ApiKeyCreatedResponse(BaseModel):
    """Response when a new API key is created. Contains the raw key (shown once)."""

    id: str
    name: str
    key_prefix: str
    raw_key: str
    # Copy-paste commands that install AI Council on a developer's machine under this key: Linux
    # and macOS (`sh -c "$(curl …/install-hooks.sh || echo exit 22)"`) and Windows PowerShell
    # (`irm …/install-hooks.ps1 | iex`). An unresolved origin renders a <COUNCIL_HOST> placeholder.
    install_command: str = ""
    install_command_windows: str = ""


class ApiKeyListResponse(BaseModel):
    """List of API keys."""

    keys: list[ApiKeyResponse]


#: The smallest non-zero context-delivery limit (ADR-149). A smaller cap carries no rule and not
#: even the one-line account of what was left out, so a channel given it would print nothing — and
#: nothing reads as "nothing applies". mcp-server calls a session's total spent below the same
#: number (`SPENT_BELOW` in `mcp_server/hook_delivery/person_limits.py`); the two are held together
#: by `tests/unit/test_contracts/test_context_delivery_limits_mean_the_same_on_both_sides.py`.
CONTEXT_DELIVERY_MIN_CHARS = 500

#: A sanity bound, not a product number: far above anything a channel can carry (the widest,
#: the rulebook's deny channel, was measured to carry at least 200 000 characters).
CONTEXT_DELIVERY_MAX_CHARS = 5_000_000

def _zero_or_a_limit_a_channel_can_honour(value: int) -> int:
    # A property of the TYPE, not of a list of field names: every key declared as `_Limit` gets
    # it, including one added later by someone who never reads this function.
    if 0 < value < CONTEXT_DELIVERY_MIN_CHARS:
        msg = (
            f"{value} is below the smallest limit a channel can honour "
            f"({CONTEXT_DELIVERY_MIN_CHARS}); use 0 to switch the channel off"
        )
        raise ValueError(msg)
    return value


_Limit = Annotated[
    StrictInt,
    Field(ge=0, le=CONTEXT_DELIVERY_MAX_CHARS),
    AfterValidator(_zero_or_a_limit_a_channel_can_honour),
] | None

#: The redelivery window is MINUTES, not characters (ADR-157): 0 means "never withhold", and the
#: upper bound is the one graph-service applies to the same value on the wire.
_Window = Annotated[StrictInt, Field(ge=0, le=REDELIVERY_WINDOW_MAX_MINUTES)] | None


class ContextDeliveryLimits(BaseModel):
    """What a person lets the AI Council hooks put into an agent's context unasked (ADR-149).

    Every value is in CHARACTERS — the unit the hook channels were measured to count. ``null`` is
    the default and means no limit: the channel keeps its own ceiling and behaves as it always
    has. ``0`` switches the channel off. Anything else is a hard cap.

    What it does NOT govern: what an agent asks for itself — MCP tool answers (`brief_me_on`,
    `get_knowledge`, `list_conventions`, …) keep their own response budgets.

    The RESPONSE shape, so it accepts whatever is stored; the constraints live on
    `SetContextDeliveryLimits`, the request that writes it.
    """

    rules_per_prompt: int | None = Field(
        default=None, description="Project rules a prompt brings (UserPromptSubmit).",
    )
    rulebook_at_start: int | None = Field(
        default=None,
        description=(
            "The project rulebook, once per context window, before its first Read, Bash, Edit, "
            "MultiEdit or Write. Switched off (0), check_conventions_before_editing returns the "
            "project-wide rules itself, as many as its answer holds."
        ),
    )
    file_conventions: int | None = Field(
        default=None, description="Rules for the file being read or edited.",
    )
    file_knowledge: int | None = Field(
        default=None,
        description="Knowledge entries for the file being read or edited, their names included.",
    )
    session_total: int | None = Field(
        default=None, description="Everything the hooks hand one session, all channels together.",
    )
    knowledge_redelivery_minutes: int | None = Field(
        default=None,
        description=(
            "Minutes an entry this reader was handed is not sent again in full — its address is. "
            "null: the installation's window; 0: always send in full (ADR-157)."
        ),
    )


class SetContextDeliveryLimits(BaseModel):
    """The request that replaces a person's limits — every value one a hook can honour.

    ``null`` (no limit), ``0`` (off) or a whole number of characters from
    ``CONTEXT_DELIVERY_MIN_CHARS`` up. ``knowledge_redelivery_minutes`` is the one key in MINUTES:
    ``null`` (the installation's window), ``0`` (never withhold) or up to a day. A number is required,
    not a numeric string, and an unknown key is refused: a misspelled limit accepted in silence would
    read as "no limit" to the hooks.
    """

    model_config = ConfigDict(extra="forbid")

    rules_per_prompt: _Limit = None
    rulebook_at_start: _Limit = None
    file_conventions: _Limit = None
    file_knowledge: _Limit = None
    session_total: _Limit = None
    knowledge_redelivery_minutes: _Window = None
