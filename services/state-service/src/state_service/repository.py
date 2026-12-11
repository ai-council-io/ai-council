from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.api_key_storage import ApiKeyStorage
from state_service.audit_storage import AuditStorage
from state_service.chat_storage import ChatStorage
from state_service.code_repository_storage import CodeRepositoryStorage
from state_service.connection_storage import ConnectionStorage
from state_service.conversation_message_storage import ConversationMessageStorage
from state_service.conversation_storage import ConversationStorage
from state_service.deployment_secret_storage import DeploymentSecretStorage
from state_service.dev_server_storage import DevServerStorage
from state_service.document_source_storage import DocumentSourceStorage
from state_service.friendship_storage import FriendshipStorage
from state_service.hook_machine_storage import HookMachineStorage
from state_service.impediment_storage import ImpedimentStorage
from state_service.password_storage import PasswordStorage
from state_service.project_purge_storage import ProjectPurgeStorage
from state_service.project_run_storage import ProjectRunStorage
from state_service.project_storage import ProjectStorage
from state_service.review_storage import ReviewStorage
from state_service.scan_worker_key_storage import ScanWorkerKeyStorage
from state_service.system_config_storage import SystemConfigStorage
from state_service.task_storage import TaskStorage
from state_service.ticket_record_storage import TicketRecordStorage
from state_service.ticket_source_storage import TicketSourceStorage
from state_service.user_storage import UserStorage
from state_service.vm_company_storage import VmCompanyStorage
from state_service.vm_heartbeat_storage import VmHeartbeatStorage
from state_service.vm_storage import VmStorage
from state_service.vm_token_storage import VmTokenStorage
from state_service.vm_toolkit_storage import VmToolkitStorage


class StateRepository(
    ConnectionStorage,
    VmStorage,
    VmHeartbeatStorage,
    VmToolkitStorage,
    VmTokenStorage,
    VmCompanyStorage,
    TaskStorage,
    ChatStorage,
    DevServerStorage,
    ImpedimentStorage,
    ConversationStorage,
    ConversationMessageStorage,
    ApiKeyStorage,
    HookMachineStorage,
    PasswordStorage,
    ProjectPurgeStorage,
    ProjectRunStorage,
    ProjectStorage,
    CodeRepositoryStorage,
    FriendshipStorage,
    UserStorage,
    TicketSourceStorage,
    TicketRecordStorage,
    DocumentSourceStorage,
    ReviewStorage,
    DeploymentSecretStorage,
    AuditStorage,
    SystemConfigStorage,
    ScanWorkerKeyStorage,
):
    """Application state on PostgreSQL, the store behind StateService.

    One async session factory under every storage mixin: each area's reads and writes live in its
    own ``*_storage`` module, and the bases above are the list of areas.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
