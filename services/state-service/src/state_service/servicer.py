from __future__ import annotations

from ai_council_proto.ai_council.state.v1 import (
    StateServiceBase,
)

from state_service.api_key_rpcs import ApiKeyRpcs
from state_service.chat_rpcs import ChatRpcs
from state_service.code_repository_rpcs import CodeRepositoryRpcs
from state_service.connection_rpcs import ConnectionRpcs
from state_service.conversation_rpcs import ConversationRpcs
from state_service.crypto import SystemConfigCipher
from state_service.deployment_secret_rpcs import DeploymentSecretRpcs
from state_service.dev_server_rpcs import DevServerRpcs
from state_service.document_source_rpcs import DocumentSourceRpcs
from state_service.extension import StateExtension
from state_service.friendship_rpcs import FriendshipRpcs
from state_service.hook_machine_rpcs import HookMachineRpcs
from state_service.impediment_rpcs import ImpedimentRpcs
from state_service.project_purge_rpcs import ProjectPurgeRpcs
from state_service.project_rpcs import ProjectRpcs
from state_service.project_run_rpcs import ProjectRunRpcs
from state_service.project_settings_rpcs import ProjectSettingsRpcs
from state_service.repository import StateRepository
from state_service.review_rpcs import ReviewRpcs
from state_service.system_config_rpcs import SystemConfigRpcs
from state_service.task_rpcs import TaskRpcs
from state_service.ticket_record_rpcs import TicketRecordRpcs
from state_service.ticket_source_rpcs import TicketSourceRpcs
from state_service.user_rpcs import UserRpcs
from state_service.vm_company_rpcs import VmCompanyRpcs
from state_service.vm_rpcs import VmRpcs
from state_service.vm_token_rpcs import VmTokenRpcs
from state_service.vm_toolkit_rpcs import VmToolkitRpcs


class StateServiceImpl(
    ConnectionRpcs,
    VmRpcs,
    VmToolkitRpcs,
    VmTokenRpcs,
    TaskRpcs,
    ChatRpcs,
    DevServerRpcs,
    ImpedimentRpcs,
    ConversationRpcs,
    VmCompanyRpcs,
    ApiKeyRpcs,
    HookMachineRpcs,
    CodeRepositoryRpcs,
    ProjectRpcs,
    ProjectSettingsRpcs,
    FriendshipRpcs,
    UserRpcs,
    ProjectPurgeRpcs,
    ProjectRunRpcs,
    DeploymentSecretRpcs,
    TicketSourceRpcs,
    TicketRecordRpcs,
    DocumentSourceRpcs,
    ReviewRpcs,
    SystemConfigRpcs,
    StateServiceBase,
):
    """gRPC implementation of StateService (betterproto/grpclib).

    Each area's RPCs live in a ``*_rpcs`` mixin, and every mixin comes BEFORE ``StateServiceBase``:
    the generated base answers every RPC UNIMPLEMENTED, so a mixin placed after it never runs.
    """

    def __init__(
        self,
        repository: StateRepository,
        *,
        system_config_cipher: SystemConfigCipher | None = None,
        extension: StateExtension | None = None,
    ) -> None:
        self._repo = repository
        # Optional — when ``None`` the system_config Get/Set surface
        # fails with FAILED_PRECONDITION (or returns not-found cleanly
        # for probes against unset keys).  Wired in main.py from
        # settings.token_encryption_keys.
        self._system_config_cipher = system_config_cipher
        # What the build adds before a user or a project is created (ADR-230):
        # main.build_servicer passes the build's extension, and without one the contract's
        # own methods — which refuse nothing — run.
        self._extension = extension if extension is not None else StateExtension()
