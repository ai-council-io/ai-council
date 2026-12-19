"""Unit tests for L3 inter-service communication detection."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l1_structure.python import PythonStructurePlugin
from ai_council_plugins.l3_metrics.communication import (
    OutboundCall,
    _extract_client_target_hint,
    _extract_fstring_url_path,
    _extract_target_from_url_vars,
    match_endpoints,
)
from ai_council_plugins.l3_metrics.python import PythonMetricsPlugin
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin


@pytest.fixture
def l1_plugin() -> PythonStructurePlugin:
    return PythonStructurePlugin()


@pytest.fixture
def l3_plugin() -> PythonMetricsPlugin:
    return PythonMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: PythonStructurePlugin,
    l3_plugin: PythonMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.PYTHON, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.PYTHON, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l1_result, l3_result


class TestRESTEndpoints:
    """Test REST endpoint detection from decorators."""

    def test_fastapi_get_endpoint(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/routes.py": (
                "from fastapi import APIRouter\n"
                "router = APIRouter()\n\n"
                "@router.get('/api/users')\n"
                "async def list_users():\n"
                "    return []\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1

        ep = endpoints[0]
        assert ep.properties["name"] == "GET /api/users"
        assert ep.properties["endpoint_type"] == "rest"
        assert ep.properties["protocol"] == "http"
        assert ep.properties["http_method"] == "GET"
        assert ep.properties["path"] == "/api/users"
        assert ep.properties["direction"] == "inbound"
        assert ep.properties["framework"] == "fastapi"
        assert ep.properties["confidence"] == 0.95

        # EXPOSES edge
        exposes = [e for e in l3.edges if e.edge_type == "EXPOSES"]
        assert len(exposes) == 1
        assert exposes[0].target_fqn == ep.fqn
        assert "list_users" in exposes[0].source_fqn

    def test_fastapi_post_endpoint(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/routes.py": (
                "from fastapi import FastAPI\n"
                "app = FastAPI()\n\n"
                "@app.post('/api/users')\n"
                "async def create_user():\n"
                "    pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["http_method"] == "POST"
        assert endpoints[0].properties["framework"] == "fastapi"

    def test_flask_route_multiple_methods(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/views.py": (
                "from flask import Flask\n"
                "app = Flask(__name__)\n\n"
                '@app.route("/items", methods=["GET", "POST"])\n'
                "def items():\n"
                "    pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 2
        methods = {ep.properties["http_method"] for ep in endpoints}
        assert methods == {"GET", "POST"}
        # Both should be flask framework
        for ep in endpoints:
            assert ep.properties["framework"] == "flask"

    def test_unknown_framework_lower_confidence(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """If the decorator pattern matches but the framework can't be confirmed, confidence is lower."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/routes.py": (
                "# No framework import\n"
                "from somewhere import app\n\n"
                "@app.get('/api/data')\n"
                "def get_data():\n"
                "    pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["confidence"] == 0.6
        assert endpoints[0].properties["framework"] == "unknown"


def test_grpc_routes_connect_handlers_and_reveal_service_cycles(
    l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
) -> None:
    files = {
        "repo/services/rag/src/rag/servicer.py": """
from ai_council_proto.rag.v1 import RagServiceBase
from ai_council_proto.orchestrator.v1 import OrchestratorServiceStub

class Rag(RagServiceBase):
    async def refresh(self, request):
        pass

async def notify(request):
    from ai_council_shared.grpc_client import create_stub as connect

    stub, channel = connect(OrchestratorServiceStub, "orchestrator")
    await stub.signal(request)
    await stub.signal(request)
    consume(lambda stub: stub.unrelated())
    stub = request
    await stub.unrelated()
""",
        "repo/services/orchestrator/src/orchestrator/servicer.py": """
from ai_council_proto.orchestrator.v1 import OrchestratorServiceBase
from ai_council_proto.rag.v1 import RagServiceStub as RagStub
from ai_council_shared.grpc_client import one_shot_call

class Orchestrator(OrchestratorServiceBase):
    async def signal(self, request):
        pass

async def reconcile(rag: RagStub, request):
    await rag.refresh(request)

async def reconcile_once(request):
    await one_shot_call(RagStub, "rag", lambda stub: stub.refresh(request))
""",
        "repo/services/other/src/other/servicer.py": """
from ai_council_proto.other.v1 import RagServiceBase

class Other(RagServiceBase):
    async def refresh(self, request):
        pass
""",
    }
    l1, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, files)
    outbound = [n for n in l3.nodes if n.properties.get("direction") == "outbound"]
    assert {node.properties["name"] for node in outbound} == {
        "OrchestratorService.signal", "RagService.refresh",
    }
    assert all(node.properties["protocol"] == "grpc" for node in outbound)
    assert len([edge for edge in l3.edges if edge.edge_type == "ROUTES_TO"]) == 4
    calls = {
        (edge.source_fqn.rsplit(".", 1)[-1], ".".join(edge.target_fqn.rsplit(".", 2)[-2:]))
        for edge in l3.edges if edge.edge_type == "CALLS"
    }
    assert calls >= {
        ("notify", "Orchestrator.signal"),
        ("reconcile", "Rag.refresh"),
        ("reconcile_once", "Rag.refresh"),
    }
    assert ("reconcile", "Other.refresh") not in calls
    assert len([n for n in outbound if n.properties["name"] == "OrchestratorService.signal"]) == 2

    context = AnalysisContext(
        "proj1", tmp_path, Language.PYTHON, [],
        previous_results={
            "L1_structure": l1,
            "L2_dependencies": AnalysisResult(layer="L2_dependencies", language=Language.PYTHON),
            "L3_metrics": l3,
        },
    )
    l8 = SmellDetectionPlugin().detect_smells(context)
    assert l8 is not None
    assert [
        set(node.properties["cycle"]) for node in l8.nodes
        if node.properties.get("smell_type") == "cyclic_dependency"
    ] == [{"rag", "orchestrator"}]


def test_grpcio_client_uses_the_generated_stub_module(
    l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
) -> None:
    _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
        "pkg/server.py": """
from proto import user_pb2_grpc

class UserHandler(user_pb2_grpc.UserServicer):
    def GetUser(self, request, context):
        pass
""",
        "pkg/client.py": """
from proto import user_pb2_grpc as generated

def load_user(channel, request):
    client = generated.UserStub(channel)
    return client.GetUser(request)
""",
    })
    outbound = [n for n in l3.nodes if n.properties.get("direction") == "outbound"]
    assert len(outbound) == 1
    assert outbound[0].properties["framework"] == "grpcio"
    assert any(
        edge.edge_type == "CALLS"
        and edge.source_fqn.endswith(".load_user")
        and edge.target_fqn.endswith(".UserHandler.GetUser")
        for edge in l3.edges
    )


class TestGRPCServices:
    """Test gRPC service detection from class inheritance."""

    def test_betterproto_service(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/grpc_server.py": (
                "from my_proto_pb2 import GraphServiceBase\n\n"
                "class GraphServiceImpl(GraphServiceBase):\n"
                "    async def query(self, request):\n"
                "        return []\n\n"
                "    async def upsert(self, request):\n"
                "        pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 2

        ep_names = {ep.properties["name"] for ep in endpoints}
        assert ep_names == {"GraphService.query", "GraphService.upsert"}

        for ep in endpoints:
            assert ep.properties["endpoint_type"] == "grpc_rpc"
            assert ep.properties["protocol"] == "grpc"
            assert ep.properties["direction"] == "inbound"
            assert ep.properties["rpc_service"] == "GraphService"

    def test_grpcio_servicer(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/server.py": (
                "from proto import user_pb2_grpc\n\n"
                "class UserServicer(user_pb2_grpc.UserServicer):\n"
                "    async def get_user(self, request, context):\n"
                "        pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["name"] == "User.get_user"
        assert endpoints[0].properties["rpc_service"] == "User"

    def test_private_methods_skipped(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Private/dunder methods in gRPC services should not create endpoints."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/server.py": (
                "from my_proto_pb2 import MyBase\n\n"
                "class MyImpl(MyBase):\n"
                "    async def public_rpc(self, req): pass\n"
                "    def _helper(self): pass\n"
                "    def __init__(self): pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["name"] == "My.public_rpc"


class TestHTTPClients:
    """Test outbound HTTP client call detection."""

    def test_requests_post(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import requests\n\n"
                "def send_data():\n"
                '    requests.post("http://localhost/api/submit")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "rest"
        assert ep.properties["direction"] == "outbound"
        assert ep.properties["http_method"] == "POST"
        assert ep.properties["framework"] == "requests"

        # CALLS_EXTERNAL edge
        calls_ext = [e for e in l3.edges if e.edge_type == "CALLS_EXTERNAL"]
        assert len(calls_ext) == 1
        assert "send_data" in calls_ext[0].source_fqn

    def test_httpx_async_client_context_manager(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """httpx.AsyncClient() used via async with should be detected."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import httpx\n\n"
                "async def fetch_data():\n"
                "    async with httpx.AsyncClient() as client:\n"
                '        await client.get("http://svc/api/data")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["direction"] == "outbound"
        assert ep.properties["framework"] == "httpx"
        assert ep.properties["http_method"] == "GET"

    def test_dynamic_url_with_extractable_path(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """F-string URL with dynamic host but static path → path extracted."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import httpx\n\n"
                "def fetch(host: str):\n"
                '    httpx.get(f"http://{host}/api/data")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        # Path extracted from f-string — not penalized as fully dynamic
        assert ep.properties["path_pattern"] == "/api/data"
        assert ep.properties["path"] == "/api/data"
        # Confidence NOT reduced (path is known)
        assert ep.properties["confidence"] == 0.9

    def test_truly_dynamic_url_low_confidence(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """URL stored in a variable (not f-string) → fully dynamic, low confidence."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import httpx\n\n"
                "def fetch(url: str):\n"
                "    httpx.get(url)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["confidence"] == 0.3
        assert endpoints[0].properties["path"] == "(dynamic)"


class TestMQPatterns:
    """Test message queue pattern detection."""

    def test_pika_basic_publish(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/publisher.py": (
                "import pika\n\n"
                "def publish_message(channel):\n"
                '    channel.basic_publish(routing_key="email_queue")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_producer"
        assert ep.properties["protocol"] == "amqp"
        assert ep.properties["queue_name"] == "email_queue"
        assert ep.properties["direction"] == "outbound"

    def test_aio_pika_dynamic_publish(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """aio-pika publish with dynamic routing_key creates endpoint with low confidence."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/publisher.py": (
                "import aio_pika\n\n"
                "async def send(channel, queue):\n"
                "    await channel.default_exchange.publish(\n"
                "        aio_pika.Message(body=b'data'),\n"
                "        routing_key=queue.name,\n"
                "    )\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_producer"
        assert ep.properties["queue_name"] == "(dynamic)"
        assert ep.properties["confidence"] == 0.3
        assert ep.properties["direction"] == "outbound"

    def test_celery_task_consumer(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/tasks.py": (
                "from celery import Celery\n"
                "app = Celery('myapp')\n\n"
                "@app.task\n"
                "def send_email(to, body):\n"
                "    pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_consumer"
        assert ep.properties["framework"] == "celery"
        assert ep.properties["direction"] == "inbound"
        assert "send_email" in ep.properties["queue_name"]


class TestAioPikaDataFlow:
    """Test aio-pika declare_queue → variable data-flow tracking."""

    def test_aio_pika_consume_via_declare_queue(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """declare_queue("events") → queue.consume(cb) → consumer with queue_name="events"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                "async def start_consumer(channel):\n"
                '    queue = await channel.declare_queue("events", durable=True)\n'
                "    await queue.consume(on_message)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_consumer"
        assert ep.properties["queue_name"] == "events"
        assert ep.properties["direction"] == "inbound"
        assert ep.properties["framework"] == "aio-pika"
        assert ep.properties["confidence"] == 0.9

    def test_aio_pika_iterator_via_declare_queue(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """declare_queue("events") → queue.iterator() → consumer with queue_name="events"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                "async def start_consumer(channel):\n"
                '    queue = await channel.declare_queue("events", durable=True)\n'
                "    async with queue.iterator() as queue_iter:\n"
                "        async for message in queue_iter:\n"
                "            await message.ack()\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_consumer"
        assert ep.properties["queue_name"] == "events"
        assert ep.properties["direction"] == "inbound"
        assert ep.properties["framework"] == "aio-pika"
        assert ep.properties["confidence"] == 0.9

    def test_aio_pika_annotated_assignment_declare_queue(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """queue: Type = await channel.declare_queue("events") → consumer with queue_name="events"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                "async def start_consumer(channel):\n"
                "    queue: aio_pika.abc.AbstractQueue = await channel.declare_queue(\n"
                '        "events", durable=True\n'
                "    )\n"
                "    async with queue.iterator() as queue_iter:\n"
                "        async for message in queue_iter:\n"
                "            await message.ack()\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_consumer"
        assert ep.properties["queue_name"] == "events"
        assert ep.properties["confidence"] == 0.9

    def test_aio_pika_publish_resolved_routing_key(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """declare_queue("events") → publish(routing_key=queue.name) → producer with resolved name."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/publisher.py": (
                "import aio_pika\n\n"
                "async def send(channel):\n"
                '    queue = await channel.declare_queue("events", durable=True)\n'
                "    await channel.default_exchange.publish(\n"
                "        aio_pika.Message(body=b'data'),\n"
                "        routing_key=queue.name,\n"
                "    )\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["endpoint_type"] == "mq_producer"
        assert ep.properties["queue_name"] == "events"
        assert ep.properties["confidence"] == 0.9
        assert ep.properties["direction"] == "outbound"

    def test_aio_pika_constant_queue_name(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """QUEUE = "my_queue" + declare_queue(QUEUE) → consumer with queue_name="my_queue"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                'QUEUE = "my_queue"\n\n'
                "async def start(channel):\n"
                "    queue = await channel.declare_queue(QUEUE, durable=True)\n"
                "    await queue.consume(handler)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "my_queue"
        assert ep.properties["confidence"] == 0.9

    def test_aio_pika_env_var_constant_uses_name(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """QUEUE = os.getenv("Q") + declare_queue(QUEUE) → consumer with queue_name="QUEUE" (fallback)."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import os\n"
                "import aio_pika\n\n"
                'QUEUE = os.getenv("Q")\n\n'
                "async def start(channel):\n"
                "    queue = await channel.declare_queue(QUEUE, durable=True)\n"
                "    await queue.consume(handler)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "QUEUE"

    def test_aio_pika_cross_match_via_declare_queue(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Producer and consumer both use declare_queue("q") → ROUTES_TO edge."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/producer.py": (
                "import aio_pika\n\n"
                "async def send(channel):\n"
                '    queue = await channel.declare_queue("notifications")\n'
                "    await channel.default_exchange.publish(\n"
                "        aio_pika.Message(body=b'x'),\n"
                "        routing_key=queue.name,\n"
                "    )\n"
            ),
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                "async def receive(channel):\n"
                '    queue = await channel.declare_queue("notifications")\n'
                "    await queue.consume(handle)\n"
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes) == 1
        assert routes[0].properties["confidence"] == 0.9


class TestCrossServiceMatching:
    """Test Phase 2 endpoint matching (ROUTES_TO edges)."""

    def test_rest_exact_match(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Outbound GET /api/users matches inbound GET /api/users → ROUTES_TO."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/server.py": (
                "from fastapi import APIRouter\n"
                "router = APIRouter()\n\n"
                "@router.get('/api/users')\n"
                "async def list_users():\n"
                "    return []\n"
            ),
            "pkg/client.py": (
                "import requests\n\n"
                "def fetch_users():\n"
                '    requests.get("http://localhost/api/users")\n'
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes) == 1
        assert routes[0].properties["confidence"] == 0.9

    def test_mq_queue_match(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Producer publishing to 'email_queue' matches consumer of 'email_queue'."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/producer.py": (
                "import pika\n\n"
                "def send(channel):\n"
                '    channel.basic_publish(routing_key="email_queue")\n'
            ),
            "pkg/consumer.py": (
                "import pika\n\n"
                "def receive(channel):\n"
                '    channel.basic_consume(queue="email_queue")\n'
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes) == 1
        assert routes[0].properties["confidence"] == 0.9


class TestNoFalsePositives:
    """Test that normal decorators and calls don't create false endpoints."""

    def test_regular_decorator_no_endpoint(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": (
                "def my_decorator(fn): return fn\n\n"
                "@my_decorator\n"
                "def helper():\n"
                "    pass\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 0

    def test_non_http_attribute_call_no_endpoint(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/logic.py": (
                "class Foo:\n"
                "    def process(self):\n"
                '        self.db.get("key")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 0


class TestIntegration:
    """Test that communication detection doesn't break existing Class/Function/CALLS analysis."""

    def test_classes_and_functions_preserved(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/routes.py": (
                "from fastapi import APIRouter\n"
                "router = APIRouter()\n\n"
                "class UserRouter:\n"
                "    pass\n\n"
                "@router.get('/users')\n"
                "def list_users():\n"
                "    return []\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        functions = [n for n in l3.nodes if n.label == "Function"]
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]

        assert len(classes) == 1
        assert classes[0].properties["name"] == "UserRouter"
        assert len(functions) == 1
        assert functions[0].properties["name"] == "list_users"
        assert len(endpoints) == 1
        assert endpoints[0].properties["name"] == "GET /users"

    def test_existing_calls_edges_preserved(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "from fastapi import FastAPI\n"
                "app = FastAPI()\n\n"
                "def helper():\n"
                "    return 42\n\n"
                "@app.get('/data')\n"
                "def get_data():\n"
                "    return helper()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        exposes = [e for e in l3.edges if e.edge_type == "EXPOSES"]

        assert len(calls) == 1
        assert "get_data" in calls[0].source_fqn
        assert "helper" in calls[0].target_fqn
        assert len(exposes) == 1


class TestImportedConstants:
    """Test that imported UPPER_CASE constants resolve to stable identifiers."""

    def test_imported_constant_queue_name(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """from config import QUEUE_NAME + declare_queue(QUEUE_NAME) → consumer with queue_name="QUEUE_NAME"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n"
                "from config import QUEUE_NAME\n\n"
                "async def start(channel):\n"
                "    queue = await channel.declare_queue(QUEUE_NAME, durable=True)\n"
                "    await queue.consume(handler)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "QUEUE_NAME"
        assert ep.properties["confidence"] == 0.9

    def test_imported_constant_cross_match(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Producer and consumer in different files both import EVENTS_QUEUE → ROUTES_TO edge."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/producer.py": (
                "import aio_pika\n"
                "from config import EVENTS_QUEUE\n\n"
                "async def send(channel):\n"
                "    queue = await channel.declare_queue(EVENTS_QUEUE)\n"
                "    await channel.default_exchange.publish(\n"
                "        aio_pika.Message(body=b'x'),\n"
                "        routing_key=queue.name,\n"
                "    )\n"
            ),
            "pkg/consumer.py": (
                "import aio_pika\n"
                "from config import EVENTS_QUEUE\n\n"
                "async def receive(channel):\n"
                "    queue = await channel.declare_queue(EVENTS_QUEUE)\n"
                "    await queue.consume(handle)\n"
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes) == 1
        assert routes[0].properties["confidence"] == 0.9

    def test_nats_subscribe_imported_subject(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """from config import SUBJECT + nc.subscribe(SUBJECT) → consumer with queue_name="SUBJECT"."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/subscriber.py": (
                "import nats\n"
                "from config import SUBJECT\n\n"
                "async def start(nc):\n"
                "    await nc.subscribe(SUBJECT)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "SUBJECT"


class TestParamResolution:
    """Test same-file caller parameter resolution for (param:X) queue names."""

    def test_param_resolved_via_same_file_caller(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Function with queue_name param called with imported constant → resolved."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n"
                "from config import COLLECTOR_QUEUE\n\n"
                "async def create_consumer(channel, queue_name):\n"
                "    queue = await channel.declare_queue(queue_name, durable=True)\n"
                "    await queue.consume(handler)\n\n"
                "async def setup(channel):\n"
                "    await create_consumer(channel, COLLECTOR_QUEUE)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "COLLECTOR_QUEUE"

    def test_param_unresolvable_stays_param(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Function with queue_name param, no callers in file → stays (param:queue_name)."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/consumer.py": (
                "import aio_pika\n\n"
                "async def create_consumer(channel, queue_name):\n"
                "    queue = await channel.declare_queue(queue_name, durable=True)\n"
                "    await queue.consume(handler)\n"
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["queue_name"] == "(param:queue_name)"


class TestCrossFileParamResolution:
    """Test cross-file parameter resolution for (param:X) queue names."""

    def test_cross_file_consumer_resolved(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Consumer in client.py called from setup.py with constant → resolved."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import aio_pika\n\n"
                "class RabbitClient:\n"
                "    async def create_consumer(self, queue_name, callback):\n"
                "        queue = await self.channel.declare_queue(queue_name, durable=True)\n"
                "        await queue.consume(callback)\n"
            ),
            "pkg/setup.py": (
                "from config import EVENTS_QUEUE\n\n"
                "async def start(client):\n"
                "    await client.create_consumer(EVENTS_QUEUE, handler)\n"
            ),
        })
        consumers = [
            n for n in l3.nodes
            if n.label == "Endpoint" and n.properties.get("endpoint_type") == "mq_consumer"
        ]
        assert len(consumers) == 1
        assert consumers[0].properties["queue_name"] == "EVENTS_QUEUE"

        # All edges must have dict properties (not None) — regression for storage crash
        for edge in l3.edges:
            assert edge.properties is not None, (
                f"edge {edge.edge_type} {edge.source_fqn} → {edge.target_fqn} has properties=None"
            )

    def test_cross_file_multiple_callers_expand(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Consumer called from 3 different callers → 3 separate endpoints."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import aio_pika\n\n"
                "class RabbitClient:\n"
                "    async def create_consumer(self, queue_name, callback):\n"
                "        queue = await self.channel.declare_queue(queue_name, durable=True)\n"
                "        await queue.consume(callback)\n"
            ),
            "pkg/orchestrator.py": (
                "from config import QUEUE_A, QUEUE_B, QUEUE_C\n\n"
                "async def setup(client):\n"
                "    await client.create_consumer(QUEUE_A, handler_a)\n"
                "    await client.create_consumer(QUEUE_B, handler_b)\n"
                "    await client.create_consumer(QUEUE_C, handler_c)\n"
            ),
        })
        consumers = [
            n for n in l3.nodes
            if n.label == "Endpoint" and n.properties.get("endpoint_type") == "mq_consumer"
        ]
        assert len(consumers) == 3
        queue_names = {ep.properties["queue_name"] for ep in consumers}
        assert queue_names == {"QUEUE_A", "QUEUE_B", "QUEUE_C"}

    def test_cross_file_producer_resolved(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Producer with param queue_name called from another file → resolved."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import aio_pika\n\n"
                "class RabbitClient:\n"
                "    async def send_msg(self, queue_name, data):\n"
                "        queue = await self.channel.declare_queue(queue_name, durable=True)\n"
                "        await self.channel.default_exchange.publish(\n"
                "            aio_pika.Message(body=data),\n"
                "            routing_key=queue.name,\n"
                "        )\n"
            ),
            "pkg/sender.py": (
                "from config import NOTIFY_QUEUE\n\n"
                "async def send_notification(client):\n"
                "    await client.send_msg(NOTIFY_QUEUE, b'hello')\n"
            ),
        })
        producers = [
            n for n in l3.nodes
            if n.label == "Endpoint" and n.properties.get("endpoint_type") == "mq_producer"
        ]
        assert len(producers) == 1
        assert producers[0].properties["queue_name"] == "NOTIFY_QUEUE"
        assert producers[0].properties["framework"] == "aio-pika"

    def test_cross_file_routes_to_after_resolution(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Producer and consumer both resolved to same queue name → ROUTES_TO edge."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import aio_pika\n\n"
                "class RabbitClient:\n"
                "    async def create_consumer(self, queue_name, callback):\n"
                "        queue = await self.channel.declare_queue(queue_name, durable=True)\n"
                "        await queue.consume(callback)\n\n"
                "    async def send_msg(self, queue_name, data):\n"
                "        queue = await self.channel.declare_queue(queue_name, durable=True)\n"
                "        await self.channel.default_exchange.publish(\n"
                "            aio_pika.Message(body=data),\n"
                "            routing_key=queue.name,\n"
                "        )\n"
            ),
            "pkg/setup.py": (
                "from config import EVENTS_QUEUE\n\n"
                "async def start(client):\n"
                "    await client.create_consumer(EVENTS_QUEUE, handler)\n"
            ),
            "pkg/sender.py": (
                "from config import EVENTS_QUEUE\n\n"
                "async def send(client):\n"
                "    await client.send_msg(EVENTS_QUEUE, b'data')\n"
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes) == 1
        assert routes[0].properties["confidence"] == 0.9


class TestFstringPathExtraction:
    """Integration tests: f-string URLs produce precise ROUTES_TO matching."""

    def test_fstring_path_enables_exact_match(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """F-string with dynamic host but known path → exact ROUTES_TO match."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "client_svc/__init__.py": "",
            "client_svc/api.py": (
                "import httpx\n\n"
                "def get_preferences(user_id: str):\n"
                '    httpx.get(f"http://{USERS_HOST}:{USERS_PORT}'
                '/preferences/{user_id}")\n'
            ),
            "users_svc/__init__.py": "",
            "users_svc/router.py": (
                "from fastapi import APIRouter\n\n"
                "router = APIRouter()\n\n"
                "@router.get('/preferences/{user_id}')\n"
                "def get_prefs(user_id: str):\n"
                "    pass\n\n"
                "@router.get('/accounts')\n"
                "def list_accounts():\n"
                "    pass\n\n"
                "@router.post('/login')\n"
                "def login():\n"
                "    pass\n"
            ),
        })
        routes = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        # Should match ONLY /preferences/{} — not /accounts or /login
        assert len(routes) == 1
        assert "GET_preferences" in routes[0].target_fqn
        assert routes[0].properties["confidence"] == 0.9

    def test_fstring_no_path_stays_dynamic(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """F-string with only dynamic parts → stays (dynamic), low confidence."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import httpx\n\n"
                "def fetch(base_url: str):\n"
                '    httpx.get(f"{base_url}")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        assert endpoints[0].properties["path_pattern"] == "(dynamic)"
        assert endpoints[0].properties["confidence"] == 0.3


class TestExtractFstringUrlPath:
    """Unit tests for _extract_fstring_url_path."""

    def _make_call(self, url_code: str, keyword: bool = False) -> ast.Call:
        """Build a fake ast.Call with an f-string argument."""
        fstring = _make_call_with_fstring(url_code)
        if keyword:
            kw = ast.keyword(arg="url", value=fstring)
            return ast.Call(func=ast.Name(id="get"), args=[], keywords=[kw])
        return ast.Call(func=ast.Name(id="get"), args=[fstring], keywords=[])

    def test_host_port_path(self) -> None:
        call = self._make_call('f"http://{HOST}:{PORT}/preferences/{user_id}"')
        assert _extract_fstring_url_path(call, 0) == "/preferences/{}"

    def test_host_only_path(self) -> None:
        call = self._make_call('f"http://{HOST}/api/users"')
        assert _extract_fstring_url_path(call, 0) == "/api/users"

    def test_base_url_pattern(self) -> None:
        call = self._make_call('f"{BASE_URL}/api/users"')
        assert _extract_fstring_url_path(call, 0) == "/api/users"

    def test_only_dynamic(self) -> None:
        """Fully dynamic URL → None."""
        call = self._make_call('f"{url}"')
        assert _extract_fstring_url_path(call, 0) is None

    def test_root_path_only(self) -> None:
        """Only root path → None (not useful for matching)."""
        call = self._make_call('f"http://{HOST}/"')
        assert _extract_fstring_url_path(call, 0) is None

    def test_keyword_arg(self) -> None:
        call = self._make_call('f"http://{HOST}/data/{id}"', keyword=True)
        assert _extract_fstring_url_path(call, 0, keyword="url") == "/data/{}"

    def test_no_fstring_arg(self) -> None:
        call = ast.Call(
            func=ast.Name(id="get"),
            args=[ast.Constant(value="http://localhost/api")],
            keywords=[],
        )
        assert _extract_fstring_url_path(call, 0) is None

    def test_empty_args(self) -> None:
        call = ast.Call(func=ast.Name(id="get"), args=[], keywords=[])
        assert _extract_fstring_url_path(call, 0) is None


class TestExtractClientTargetHint:
    """Unit tests for _extract_client_target_hint convention parser."""

    def test_clients_subpackage(self) -> None:
        assert _extract_client_target_hint("logic.src.clients.billing.client") == "billing"

    def test_deep_clients_path(self) -> None:
        assert _extract_client_target_hint("myapp.src.clients.llm.api") == "llm"

    def test_no_clients_in_path(self) -> None:
        assert _extract_client_target_hint("api.routes.handler") == ""

    def test_clients_at_start(self) -> None:
        assert _extract_client_target_hint("clients.external") == "external"

    def test_clients_last_segment(self) -> None:
        assert _extract_client_target_hint("service.src.clients.auth") == "auth"


def _make_call_with_fstring(code: str) -> ast.Call:
    """Parse a one-line expression and return its AST node."""
    tree = ast.parse(code, mode="eval")
    return tree.body  # type: ignore[return-value]


class TestExtractTargetFromUrlVars:
    """Unit tests for _extract_target_from_url_vars."""

    def test_fstring_with_host_var(self) -> None:
        fstring = _make_call_with_fstring('f"http://{BILLING_HOST}/api"')
        fake_call = ast.Call(func=ast.Name(id="get"), args=[fstring], keywords=[])
        assert _extract_target_from_url_vars(fake_call, 0) == "billing"

    def test_fstring_with_settings_attr(self) -> None:
        fstring = _make_call_with_fstring('f"http://{settings.billing_host}/api"')
        fake_call = ast.Call(func=ast.Name(id="get"), args=[fstring], keywords=[])
        assert _extract_target_from_url_vars(fake_call, 0) == "billing"

    def test_fstring_with_url_suffix(self) -> None:
        fstring = _make_call_with_fstring('f"{REPORTER_BASE_URL}/endpoint"')
        fake_call = ast.Call(func=ast.Name(id="get"), args=[fstring], keywords=[])
        assert _extract_target_from_url_vars(fake_call, 0) == "reporter"

    def test_fstring_without_host_suffix(self) -> None:
        fstring = _make_call_with_fstring('f"http://{host}/api"')
        fake_call = ast.Call(func=ast.Name(id="get"), args=[fstring], keywords=[])
        assert _extract_target_from_url_vars(fake_call, 0) == ""

    def test_not_fstring(self) -> None:
        fake_call = ast.Call(
            func=ast.Name(id="get"),
            args=[ast.Constant(value="http://localhost/api")],
            keywords=[],
        )
        assert _extract_target_from_url_vars(fake_call, 0) == ""

    def test_no_args(self) -> None:
        fake_call = ast.Call(func=ast.Name(id="get"), args=[], keywords=[])
        assert _extract_target_from_url_vars(fake_call, 0) == ""

    def test_pos_out_of_range(self) -> None:
        fake_call = ast.Call(
            func=ast.Name(id="get"),
            args=[ast.Constant(value="GET")],
            keywords=[],
        )
        assert _extract_target_from_url_vars(fake_call, 5) == ""


class TestTargetHintIntegration:
    """Integration test: target_service_hint from URL f-string variables."""

    def test_dynamic_url_with_host_var(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Dynamic URL with {BILLING_HOST} variable should extract target hint and path."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/client.py": (
                "import httpx\n\n"
                "def send_data():\n"
                '    httpx.post(f"http://{BILLING_HOST}/api/charge")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        assert ep.properties["target_service_hint"] == "billing"
        # Path extracted from f-string → confidence not reduced
        assert ep.properties["path_pattern"] == "/api/charge"
        assert ep.properties["confidence"] == 0.9

    def test_module_path_hint_takes_precedence(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Module path convention (.clients.X) takes precedence over URL vars."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "service/__init__.py": "",
            "service/src/__init__.py": "",
            "service/src/clients/__init__.py": "",
            "service/src/clients/billing/__init__.py": "",
            "service/src/clients/billing/client.py": (
                "import httpx\n\n"
                "def send_charge():\n"
                '    httpx.post(f"http://{UNKNOWN_HOST}/api/charge")\n'
            ),
        })
        endpoints = [n for n in l3.nodes if n.label == "Endpoint"]
        assert len(endpoints) == 1
        ep = endpoints[0]
        # Module path hint wins
        assert ep.properties["target_service_hint"] == "billing"


# ---------------------------------------------------------------------------
# Helper for match_endpoints unit tests
# ---------------------------------------------------------------------------

def _make_inbound_ep(fqn: str, method: str, path_pattern: str) -> NodeData:
    """Create a synthetic inbound REST endpoint."""
    return NodeData(
        fqn=fqn,
        label="Endpoint",
        properties={
            "direction": "inbound",
            "endpoint_type": "rest",
            "http_method": method,
            "path_pattern": path_pattern,
            "protocol": "http",
        },
    )


def _make_outbound(fqn: str, method: str, path: str = "(dynamic)",
                    hint: str = "") -> OutboundCall:
    return OutboundCall(
        endpoint_fqn=fqn,
        endpoint_type="rest",
        protocol="http",
        http_method=method,
        path_pattern=path,
        target_service_hint=hint,
    )


class TestMatchEndpointsConvention:
    """Unit tests for convention-based matching in match_endpoints."""

    def test_filters_by_http_method(self) -> None:
        """POST outbound should match POST inbound, not GET."""
        endpoints = [
            _make_inbound_ep("p::endpoint/billing.src.info.router.GET_root",
                             "GET", "/{}"),
            _make_inbound_ep("p::endpoint/billing.src.llm.router.POST_root",
                             "POST", "/"),
        ]
        outbound = [
            _make_outbound("p::endpoint_call/llm.src.clients.billing.client.send.POST_dynamic",
                           "POST", hint="billing"),
        ]
        edges = match_endpoints(endpoints, outbound)
        assert len(edges) == 1
        assert edges[0].target_fqn == "p::endpoint/billing.src.llm.router.POST_root"
        assert edges[0].properties["confidence"] == 0.6

    def test_skips_healthcheck(self) -> None:
        """Healthcheck endpoints should never be matched via convention."""
        endpoints = [
            _make_inbound_ep("p::endpoint/svc.src.server.GET_healthcheck",
                             "GET", "/healthcheck"),
            _make_inbound_ep("p::endpoint/svc.src.api.router.GET_data",
                             "GET", "/data"),
        ]
        outbound = [
            _make_outbound("p::endpoint_call/client.src.clients.svc.client.get.GET_dynamic",
                           "GET", hint="svc"),
        ]
        edges = match_endpoints(endpoints, outbound)
        assert len(edges) == 1
        assert "healthcheck" not in edges[0].target_fqn

    def test_matches_all_same_method(self) -> None:
        """All inbound endpoints with matching method should be matched."""
        endpoints = [
            _make_inbound_ep("p::endpoint/billing.src.credit.router.POST_root",
                             "POST", "/"),
            _make_inbound_ep("p::endpoint/billing.src.llm.router.POST_root",
                             "POST", "/"),
            _make_inbound_ep("p::endpoint/billing.src.stt.router.POST_root",
                             "POST", "/"),
        ]
        outbound = [
            _make_outbound("p::endpoint_call/llm.src.clients.billing.client.send.POST_dynamic",
                           "POST", hint="billing"),
        ]
        edges = match_endpoints(endpoints, outbound)
        assert len(edges) == 3
        target_fqns = {e.target_fqn for e in edges}
        assert target_fqns == {
            "p::endpoint/billing.src.credit.router.POST_root",
            "p::endpoint/billing.src.llm.router.POST_root",
            "p::endpoint/billing.src.stt.router.POST_root",
        }

    def test_fallback_when_no_method_match(self) -> None:
        """If no matching method, fall back to any endpoint with lower confidence."""
        endpoints = [
            _make_inbound_ep("p::endpoint/svc.src.api.router.POST_root",
                             "POST", "/"),
        ]
        outbound = [
            _make_outbound("p::endpoint_call/client.src.clients.svc.client.get.GET_dynamic",
                           "GET", hint="svc"),
        ]
        edges = match_endpoints(endpoints, outbound)
        assert len(edges) == 1
        assert edges[0].properties["confidence"] == 0.3

    def test_no_match_without_hint(self) -> None:
        """Dynamic URL without target_service_hint should produce no ROUTES_TO."""
        endpoints = [
            _make_inbound_ep("p::endpoint/svc.src.api.router.GET_data",
                             "GET", "/data"),
        ]
        outbound = [
            _make_outbound("p::endpoint_call/unknown.src.client.get.GET_dynamic",
                           "GET", hint=""),
        ]
        edges = match_endpoints(endpoints, outbound)
        assert len(edges) == 0

    def test_convention_post_does_not_match_get(self) -> None:
        """Regression: POST dynamic to billing must not match GET billing_info."""
        endpoints = [
            _make_inbound_ep("p::endpoint/billing.src.billing_info.router.GET_root",
                             "GET", "/{}"),
            _make_inbound_ep("p::endpoint/billing.src.server.GET_healthcheck",
                             "GET", "/healthcheck"),
            _make_inbound_ep("p::endpoint/billing.src.llm.router.POST_root",
                             "POST", "/"),
            _make_inbound_ep("p::endpoint/billing.src.credit.router.POST_root",
                             "POST", "/"),
        ]
        outbound = [
            _make_outbound(
                "p::endpoint_call/llm.src.clients.billing.client.send_data.POST_dynamic",
                "POST", hint="billing",
            ),
        ]
        edges = match_endpoints(endpoints, outbound)
        # Should match the two POST endpoints, NOT GET billing_info or healthcheck
        target_fqns = {e.target_fqn for e in edges}
        assert "p::endpoint/billing.src.billing_info.router.GET_root" not in target_fqns
        assert "p::endpoint/billing.src.server.GET_healthcheck" not in target_fqns
        assert "p::endpoint/billing.src.llm.router.POST_root" in target_fqns
        assert "p::endpoint/billing.src.credit.router.POST_root" in target_fqns
        assert all(e.properties["confidence"] == 0.6 for e in edges)
