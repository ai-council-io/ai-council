"""Base for response models that mirror rows from a schemaless store."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator


class StoredView(BaseModel):
    """A response model describing what is stored, not what we accept.

    Neo4j has no column constraints, so a node written by an older version of
    the code — or by a path that simply never set a property — comes back with
    that property missing. Cypher still projects the column, so the value
    arrives as an explicit ``None``, which a typed field rejects **even when it
    has a default**. And ``ResponseValidationError`` is not per-item: one such
    row fails the whole payload, so a project loses its entire list to an
    anonymous 500. That is exactly how the 2026-07-28 convention incident
    played out — a stored shape the response model could not represent.

    The rule for anything deriving from here: **every field carries a default,
    and NULL means "not supplied"**. The companion rule lives on the write
    side — strictness belongs on input models, never on these (pinned by
    ``tests/unit/api_gateway/test_response_models_are_tolerant.py``).

    Models the gateway builds ITSELF — auth tokens, job ids, anything it
    computed rather than read — do not belong here. A missing value there is a
    real bug and must fail loudly rather than default to an empty string.
    """

    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _null_is_absent(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        return {k: v for k, v in data.items() if v is not None}
