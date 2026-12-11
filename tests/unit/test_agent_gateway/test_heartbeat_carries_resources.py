"""The heartbeat's resource fields must reach state-service, not the floor.

`_on_heartbeat` read `vm_host` off the frame and nothing else, for months, while
the proto advertised `cpu_pct`/`mem_used_bytes`/`disk_used_bytes` as a "coarse
resource signal for the Developer VMs UI". Combined with an agent that hardcoded
zeros and a VM page that rendered none of it, the result was that a VM filling to
95 % of its disk was invisible — to the admin, and to the user whose task then
could not build its stack and reported itself blocked with no cause available.

The subtle part is the PRESENCE rule. `AgentHeartbeat` carries plain scalars, so
an agent predating the telemetry is indistinguishable on the wire from one that
measured all zeros. `disk_total_bytes` decides: a real host always has a disk
size (the sampler resolves it through the nearest existing ancestor so a
not-yet-created work dir cannot read as 0), so a zero total means "this agent
does not measure". A `cpu_pct` of 0 beside a real total is an idle box and must
be preserved.
"""
from __future__ import annotations

import pytest
from agent_gateway.servicer import _resource_sample
from ai_council_proto.ai_council.agent.v1 import AgentHeartbeat


class TestPresenceIsDecidedByTheDiskTotal:
    def test_an_agent_that_measures_nothing_yields_no_sample(self) -> None:
        """Every agent before 2026-08-10 sends exactly this frame. Forwarding it
        as a reading would overwrite a good stored value with zeros the moment an
        old agent reconnected."""
        assert _resource_sample(AgentHeartbeat()) is None

    def test_a_missing_heartbeat_yields_no_sample(self) -> None:
        assert _resource_sample(None) is None

    def test_an_idle_box_is_a_real_reading_not_an_absent_one(self) -> None:
        """0 % CPU is the single most likely genuine value on a developer VM, so
        it cannot be the thing that means "unknown"."""
        sample = _resource_sample(
            AgentHeartbeat(
                cpu_pct=0.0,
                mem_used_bytes=0,
                mem_total_bytes=16 * 1024**3,
                disk_used_bytes=20 * 1024**3,
                disk_total_bytes=39 * 1024**3,
            ),
        )

        assert sample is not None
        assert sample.cpu_pct == 0.0
        assert sample.disk_total_bytes == 39 * 1024**3

    def test_every_field_survives_the_translation(self) -> None:
        sample = _resource_sample(
            AgentHeartbeat(
                cpu_pct=37.5,
                mem_used_bytes=8 * 1024**3,
                mem_total_bytes=16 * 1024**3,
                disk_used_bytes=37 * 1024**3,
                disk_total_bytes=39 * 1024**3,
            ),
        )

        assert sample is not None
        assert (sample.cpu_pct, sample.mem_used_bytes) == (37.5, 8 * 1024**3)
        assert sample.mem_total_bytes == 16 * 1024**3
        assert (sample.disk_used_bytes, sample.disk_total_bytes) == (
            37 * 1024**3, 39 * 1024**3,
        )


@pytest.mark.asyncio
class TestTheSampleReachesStateService:
    async def test_the_heartbeat_forwards_the_sample(self) -> None:
        """The end of the wire that was missing. Asserted on the request the
        gateway builds, because that is the boundary the metrics used to die at."""
        from agent_gateway.servicer import CouncilAgentServicer
        from ai_council_proto.ai_council.state.v1 import (
            DeveloperVm,
            UpdateDeveloperVmLastSeenRequest,
            UpdateDeveloperVmLastSeenResponse,
        )

        seen: list[UpdateDeveloperVmLastSeenRequest] = []

        class _State:
            async def update_developer_vm_last_seen(self, request, /):  # noqa: ANN001, ANN202
                seen.append(request)
                return UpdateDeveloperVmLastSeenResponse(
                    vm=DeveloperVm(id="vm-1", enrollment_status="online"),
                )

        servicer = CouncilAgentServicer(
            state_client=_State(),  # type: ignore[arg-type]
            jwt_secret="x" * 32,
        )
        sample = _resource_sample(
            AgentHeartbeat(cpu_pct=12.0, disk_total_bytes=39 * 1024**3),
        )

        keep_going = await servicer._on_heartbeat(  # noqa: SLF001
            None, "vm-1", "", resources=sample,
        )

        assert keep_going is True
        assert len(seen) == 1
        assert seen[0].resources is not None, (
            "the gateway dropped the resource sample again"
        )
        assert seen[0].resources.cpu_pct == 12.0

    async def test_an_old_agent_forwards_no_sample(self) -> None:
        """So state-service leaves the stored reading alone instead of blanking
        it — otherwise one reconnect from an un-upgraded VM erases its history."""
        from agent_gateway.servicer import CouncilAgentServicer
        from ai_council_proto.ai_council.state.v1 import (
            DeveloperVm,
            UpdateDeveloperVmLastSeenRequest,
            UpdateDeveloperVmLastSeenResponse,
        )

        seen: list[UpdateDeveloperVmLastSeenRequest] = []

        class _State:
            async def update_developer_vm_last_seen(self, request, /):  # noqa: ANN001, ANN202
                seen.append(request)
                return UpdateDeveloperVmLastSeenResponse(
                    vm=DeveloperVm(id="vm-1", enrollment_status="online"),
                )

        servicer = CouncilAgentServicer(
            state_client=_State(),  # type: ignore[arg-type]
            jwt_secret="x" * 32,
        )

        await servicer._on_heartbeat(  # noqa: SLF001
            None, "vm-1", "", resources=_resource_sample(AgentHeartbeat()),
        )

        assert seen[0].resources is None
