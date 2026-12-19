"""Keep forge OAuth callback parameters out of the gateway access log."""
from __future__ import annotations

import logging
import re
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

from uvicorn.config import LOGGING_CONFIG

_CALLBACK = re.compile(r"/api/v1/auth/forge/[^/]+/callback/?")


class ForgeCallbackAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Both Uvicorn HTTP implementations pass the request target as arg 3.
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            target = args[2]
            path = target.partition("?")[0]
            if _CALLBACK.fullmatch(unquote(path)):
                record.args = (*args[:2], path, *args[3:])
        return True


def gateway_log_config() -> dict[str, Any]:
    config = deepcopy(LOGGING_CONFIG)
    config["filters"] = {"forge_callback": {"()": ForgeCallbackAccessFilter}}
    config["handlers"]["access"]["filters"] = ["forge_callback"]
    return config
