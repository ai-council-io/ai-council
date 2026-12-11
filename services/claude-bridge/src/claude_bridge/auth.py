"""JWT authentication for WebSocket connections.

Thin re-export shim — the canonical implementation moved to
``ai_council_shared.auth`` in T3.6.b when agent-gateway landed as
the third consumer.  Keep this import path working so existing
claude-bridge code + its tests don't have to bulk-update.

T3.1 ADR-025 shape preserved unchanged:

* ``type="session"`` — api-gateway login/refresh, backwards-compat
  default when the claim is absent.
* ``type="vm_agent"`` — ``Settings → Developer VMs`` mint (T3.3)
  carrying a mandatory ``vm_id`` for per-VM gating.
"""

from __future__ import annotations

from ai_council_shared.auth import (
    AuthInfo,
    JwtType,
    mint_session_token,
    validate_jwt,
)

__all__ = ["AuthInfo", "JwtType", "mint_session_token", "validate_jwt"]
