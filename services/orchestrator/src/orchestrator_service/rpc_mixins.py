"""The RPC classes `servicer.OrchestratorServiceImpl` is assembled from, imported there in one line.

`OrchestratorServiceImpl` and its module stand past the size limits (`tests/size_ratchet_baseline.json`); a new RPC
lives in a mixin of its own and joins this list, so neither the class nor its module grows.
"""

from __future__ import annotations

from orchestrator_service.defect_fix_rpcs import DefectFixRpcs
from orchestrator_service.host_check_rpcs import HostCheckRpcs

__all__ = ["DefectFixRpcs", "HostCheckRpcs"]
