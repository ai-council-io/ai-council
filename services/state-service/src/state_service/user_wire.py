"""A user on the wire: the converter to the ``User`` message."""

from __future__ import annotations

import json

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    UserInfo as ProtoUserInfo,
)

from state_service.models import (
    User,
)


def _user_to_proto(u: User) -> ProtoUserInfo:
    last_login = (
        Timestamp(seconds=int(u.last_login_at.timestamp()))
        if u.last_login_at
        else Timestamp()
    )
    return ProtoUserInfo(
        id=u.id,
        email=u.email,
        name=u.name,
        is_active=u.is_active,
        role=u.role,
        last_login_at=last_login,
        settings_json=json.dumps(u.settings or {}),
    )
