"""Inter-service communication detection from Python AST.

Detects REST endpoints (FastAPI, Flask, Starlette), gRPC services (betterproto,
grpcio), HTTP client calls (requests, httpx, aiohttp), and message queue
patterns (pika, aio-pika, celery, nats).

Creates Endpoint nodes with EXPOSES / CALLS_EXTERNAL edges, and deferred
outbound calls for Phase 2 cross-service matching (ROUTES_TO edges).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeGuard

from ai_council_plugins.context import EdgeData, NodeData

if TYPE_CHECKING:
    pass

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class OutboundCall:
    """Pending outbound call for Phase 2 cross-service matching."""

    endpoint_fqn: str
    endpoint_type: str  # "rest" | "grpc_rpc" | "mq_producer"
    protocol: str
    # Matching keys
    http_method: str = ""
    path_pattern: str = ""
    rpc_service: str = ""
    rpc_method: str = ""
    queue_name: str = ""
    target_service_hint: str = ""  # Convention-inferred target (e.g. "billing")


@dataclass
class ParamEndpointInfo:
    """Unresolved ``(param:X)`` endpoint awaiting cross-file caller resolution."""

    endpoint_fqn: str
    func_name: str
    param_name: str
    param_pos: int


# ---------------------------------------------------------------------------
# Framework detection constants
# ---------------------------------------------------------------------------

# REST framework object names → (framework_name, confidence_boost)
_REST_FRAMEWORKS: dict[str, str] = {
    "fastapi": "fastapi",
    "flask": "flask",
    "starlette": "starlette",
}

# Import sources that confirm REST framework identity
_REST_IMPORT_SOURCES: dict[str, str] = {
    "fastapi": "fastapi",
    "flask": "flask",
    "starlette": "starlette",
    "starlette.routing": "starlette",
}

# HTTP method decorator names for REST
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head"})

# Flask-style route method → multiple HTTP methods
_FLASK_ROUTE_ATTR = "route"

# gRPC base class patterns
_GRPC_BETTERPROTO_SUFFIX = "Base"
_GRPC_GRPCIO_SUFFIX = "Servicer"

# gRPC import source patterns
_GRPC_IMPORT_PATTERNS = {
    "betterproto": re.compile(r".*_pb2$|.*_grpc$|.*betterproto.*"),
    "grpcio": re.compile(r".*_pb2_grpc$"),
}

# HTTP client libraries
_HTTP_CLIENT_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "request"})

_HTTP_CLIENT_IMPORTS: dict[str, str] = {
    "requests": "requests",
    "httpx": "httpx",
    "aiohttp": "aiohttp",
}

# Class names that indicate HTTP client type (for variable type inference)
_HTTP_CLIENT_CLASSES: dict[str, str] = {
    "AsyncClient": "httpx",
    "Client": "httpx",
    "Session": "requests",
    "ClientSession": "aiohttp",
}

# MQ patterns
_MQ_PUBLISH_METHODS: dict[str, tuple[str, str]] = {
    # method_name → (framework, protocol)
    "basic_publish": ("pika", "amqp"),
    "publish": ("aio-pika", "amqp"),  # also nats
}

_MQ_SUBSCRIBE_METHODS: dict[str, tuple[str, str]] = {
    "basic_consume": ("pika", "amqp"),
    "consume": ("aio-pika", "amqp"),
    "subscribe": ("nats", "nats"),
}

_MQ_IMPORT_SOURCES: dict[str, tuple[str, str]] = {
    "pika": ("pika", "amqp"),
    "aio_pika": ("aio-pika", "amqp"),
    "nats": ("nats", "nats"),
    "nats.aio.client": ("nats", "nats"),
}

# Celery patterns
_CELERY_TASK_DECORATORS = frozenset({"task", "shared_task"})
_CELERY_SEND_METHODS = frozenset({"delay", "apply_async", "send_task"})


# ---------------------------------------------------------------------------
# Path normalization
# ---------------------------------------------------------------------------


def _extract_url_path(url: str) -> str:
    """Extract path component from a URL, stripping scheme and host.

    ``http://localhost:8000/api/users`` → ``/api/users``
    ``/api/users`` → ``/api/users`` (already a path)
    """
    if "://" in url:
        # Strip scheme + authority
        after_scheme = url.split("://", 1)[1]
        slash_idx = after_scheme.find("/")
        if slash_idx >= 0:
            return after_scheme[slash_idx:]
        return "/"
    return url


def _normalize_path(path: str) -> str:
    """Normalize URL path for matching: replace path params with {}."""
    # Strip scheme/host if present
    path = _extract_url_path(path)
    # /api/users/{id} → /api/users/{}
    # /api/users/<int:id> → /api/users/{}
    normalized = re.sub(r"\{[^}]*\}", "{}", path)
    normalized = re.sub(r"<[^>]*>", "{}", normalized)
    return normalized.rstrip("/") or "/"


def _slugify_path(path: str) -> str:
    """Convert URL path to a slug for FQN: /api/users/{id} → api_users."""
    # Strip scheme/host if present
    path = _extract_url_path(path)
    slug = path.strip("/")
    slug = re.sub(r"\{[^}]*\}", "", slug)
    slug = re.sub(r"<[^>]*>", "", slug)
    slug = slug.replace("/", "_").strip("_")
    return slug or "root"


def _slugify_queue(name: str) -> str:
    """Convert queue/topic name to a safe slug."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", name).strip("_") or "unknown"


# ---------------------------------------------------------------------------
# AST extraction helpers
# ---------------------------------------------------------------------------


def _get_string_arg(call: ast.Call, pos: int = 0, keyword: str | None = None) -> str | None:
    """Extract a string constant from a Call's positional or keyword arg."""
    # Try keyword first
    if keyword:
        for kw in call.keywords:
            if kw.arg == keyword and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value

    # Then positional
    if pos < len(call.args):
        arg = call.args[pos]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
        # JoinedStr (f-string) → dynamic
        if isinstance(arg, ast.JoinedStr):
            return None

    return None


def _find_joined_str_arg(
    call: ast.Call, pos: int = 0, keyword: str | None = None,
) -> ast.JoinedStr | None:
    """Find an f-string (JoinedStr) argument from keyword or positional args."""
    if keyword:
        for kw in call.keywords:
            if kw.arg == keyword and isinstance(kw.value, ast.JoinedStr):
                return kw.value

    if pos < len(call.args):
        arg = call.args[pos]
        if isinstance(arg, ast.JoinedStr):
            return arg

    return None


def _reconstruct_fstring_template(joined: ast.JoinedStr) -> str:
    """Reconstruct f-string as template: static parts kept, dynamic parts replaced with {}."""
    parts: list[str] = []
    for value in joined.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            parts.append(value.value)
        else:
            parts.append("{}")
    return "".join(parts)


def _extract_path_from_template(template: str) -> str | None:
    """Extract URL path from a reconstructed f-string template.

    Returns None when the path cannot be reliably determined.
    Only returns meaningful paths (not just "/" or "/{}").
    """
    if "://" in template:
        path = _extract_url_path(template)
    else:
        idx = template.find("}/")
        if idx >= 0:
            path = template[idx + 1:]
        else:
            return None

    path = re.sub(r"\{[^}]*\}", "{}", path).rstrip("/") or "/"

    if path in ("/", "/{}"):
        return None
    return path


def _extract_fstring_url_path(
    call: ast.Call, pos: int = 0, *, keyword: str | None = "url",
) -> str | None:
    """Extract normalized URL path from an f-string argument.

    For f-strings like ``f"http://{HOST}:{PORT}/preferences/{user_id}"``,
    reconstructs the template and extracts the path portion:
    ``/preferences/{}``.

    Returns ``None`` when the path cannot be reliably determined.
    """
    joined = _find_joined_str_arg(call, pos, keyword)
    if joined is None:
        return None

    template = _reconstruct_fstring_template(joined)
    return _extract_path_from_template(template)


def _resolve_name_or_string(
    call: ast.Call,
    module_constants: dict[str, str],
    pos: int = 0,
    keyword: str | None = None,
) -> str | None:
    """Resolve a call argument to a string value via literal or constant lookup.

    Tries ``_get_string_arg`` first (string literal).  If that returns None,
    checks whether the positional/keyword argument is an ``ast.Name`` that
    exists in *module_constants* (including imported UPPER_CASE names).
    """
    result = _get_string_arg(call, pos=pos, keyword=keyword)
    if result is not None:
        return result

    # Try keyword arg as Name
    if keyword:
        for kw in call.keywords:
            if kw.arg == keyword and isinstance(kw.value, ast.Name):
                return module_constants.get(kw.value.id)

    # Try positional arg as Name
    if pos < len(call.args):
        arg = call.args[pos]
        if isinstance(arg, ast.Name):
            return module_constants.get(arg.id)

    return None


def _get_list_arg(call: ast.Call, keyword: str) -> list[str]:
    """Extract a list of string constants from a keyword argument."""
    for kw in call.keywords:
        if kw.arg == keyword and isinstance(kw.value, (ast.List, ast.Tuple)):
            return [
                elt.value for elt in kw.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            ]
    return []


def _resolve_import_source(name: str, imports: dict[str, str]) -> str | None:
    """Resolve a local name to its import source module."""
    return imports.get(name)


def _is_framework_object(
    name: str,
    imports: dict[str, str],
    framework_sources: dict[str, str],
) -> tuple[bool, str, float]:
    """Check if name is imported from a known framework.

    Returns (is_match, framework_name, confidence).
    """
    source = _resolve_import_source(name, imports)
    if source:
        for src_pattern, fw_name in framework_sources.items():
            if source == src_pattern or source.startswith(src_pattern + "."):
                return True, fw_name, 0.95
    return False, "", 0.0


# ---------------------------------------------------------------------------
# Variable type inference (top-level assignments)
# ---------------------------------------------------------------------------


def _extract_call_type(call: ast.Call, imports: dict[str, str]) -> str | None:
    """Extract the class/type name from a Call node using import resolution.

    Handles ``APIRouter()`` (direct name) and ``httpx.AsyncClient()`` (attribute).
    """
    if isinstance(call.func, ast.Name):
        return call.func.id if call.func.id in imports else None
    if isinstance(call.func, ast.Attribute):
        attr = call.func.attr
        if isinstance(call.func.value, ast.Name):
            source = imports.get(call.func.value.id)
            if source and attr:
                return attr
        return attr if attr in imports else None
    return None


def _collect_assign_types(
    node: ast.Assign, imports: dict[str, str], var_types: dict[str, str],
) -> None:
    """Record variable type from single-target assignments like ``router = APIRouter()``."""
    if len(node.targets) != 1:
        return
    target = node.targets[0]
    if isinstance(target, ast.Name) and isinstance(node.value, ast.Call):
        call_type = _extract_call_type(node.value, imports)
        if call_type:
            var_types[target.id] = call_type


def _collect_context_manager_types(
    node: ast.With | ast.AsyncWith, imports: dict[str, str], var_types: dict[str, str],
) -> None:
    """Record variable type from context managers like ``async with httpx.AsyncClient() as client``."""
    for item in node.items:
        if (
            isinstance(item.context_expr, ast.Call)
            and item.optional_vars
            and isinstance(item.optional_vars, ast.Name)
        ):
            call_type = _extract_call_type(item.context_expr, imports)
            if call_type:
                var_types[item.optional_vars.id] = call_type


def _build_variable_types(
    tree: ast.Module,
    imports: dict[str, str],
) -> dict[str, str]:
    """Infer types of variables from assignments and context managers.

    Returns mapping: variable_name -> imported class name.
    """
    var_types: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            _collect_assign_types(node, imports, var_types)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            _collect_context_manager_types(node, imports, var_types)
    return var_types


# ---------------------------------------------------------------------------
# REST endpoint detection
# ---------------------------------------------------------------------------


def _parse_rest_decorator(
    decorator: ast.Call,
) -> tuple[list[str], str | None]:
    """Extract HTTP methods and path from a REST decorator.

    Returns (http_methods, path).  Empty methods list when the decorator
    does not match a known REST pattern.
    """
    attr = decorator.func.attr  # type: ignore[union-attr]

    if attr in _HTTP_METHODS:
        # @app.get("/path"), @router.post("/path")
        return [attr.upper()], _get_string_arg(decorator)

    if attr == _FLASK_ROUTE_ATTR:
        # @app.route("/path", methods=["GET", "POST"])
        path = _get_string_arg(decorator)
        methods_list = _get_list_arg(decorator, "methods")
        http_methods = [m.upper() for m in methods_list] if methods_list else ["GET"]
        return http_methods, path

    return [], None


def _resolve_rest_framework(
    obj_name: str,
    imports: dict[str, str],
    variable_types: dict[str, str],
) -> tuple[str, float]:
    """Resolve REST framework name and confidence for a decorator object.

    Tries the resolved variable type first, then the raw object name.
    Falls back to ("unknown", 0.6) when no framework can be confirmed.
    """
    resolved_type = variable_types.get(obj_name, obj_name)
    is_fw, framework, confidence = _is_framework_object(
        resolved_type, imports, _REST_IMPORT_SOURCES,
    )
    if not is_fw:
        is_fw, framework, confidence = _is_framework_object(
            obj_name, imports, _REST_IMPORT_SOURCES,
        )
    if not is_fw:
        return "unknown", 0.6
    return framework, confidence


def _make_rest_inbound_node(
    ep_fqn: str,
    method: str,
    path: str,
    path_pattern: str,
    framework: str,
    confidence: float,
    project_id: str,
    file_path: str,
    start_line: int,
) -> NodeData:
    """Create a single inbound REST Endpoint node."""
    return NodeData(
        fqn=ep_fqn,
        label="Endpoint",
        properties={
            "name": f"{method} {path}",
            "endpoint_type": "rest",
            "protocol": "http",
            "http_method": method,
            "path": path,
            "path_pattern": path_pattern,
            "direction": "inbound",
            "framework": framework,
            "confidence": confidence,
            "project_id": project_id,
            "file_path": file_path,
            "start_line": start_line,
        },
    )


def _create_rest_endpoint_nodes(
    http_methods: list[str],
    path: str,
    framework: str,
    confidence: float,
    project_id: str,
    module_dotted: str,
    file_path: str,
    func_name: str,
    start_line: int,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Create Endpoint nodes and EXPOSES edges for each HTTP method."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    path_pattern = _normalize_path(path)
    path_slug = _slugify_path(path)
    func_fqn = f"{project_id}::python_function/{module_dotted}.{func_name}"

    for method in http_methods:
        ep_fqn = f"{project_id}::endpoint/{module_dotted}.{method}_{path_slug}"
        nodes.append(_make_rest_inbound_node(
            ep_fqn, method, path, path_pattern,
            framework, confidence, project_id, file_path, start_line,
        ))
        edges.append(EdgeData(
            source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="EXPOSES",
        ))

    return nodes, edges


def _try_rest_decorator(
    decorator: ast.expr,
    imports: dict[str, str],
    variable_types: dict[str, str],
) -> tuple[list[str], str, str, float] | None:
    """Try to parse a decorator as a REST endpoint definition.

    Returns (http_methods, path, framework, confidence) or None.
    """
    if not isinstance(decorator, ast.Call):
        return None
    if not isinstance(decorator.func, ast.Attribute):
        return None
    obj = decorator.func.value
    if not isinstance(obj, ast.Name):
        return None

    http_methods, path = _parse_rest_decorator(decorator)
    if not http_methods or path is None:
        return None

    framework, confidence = _resolve_rest_framework(obj.id, imports, variable_types)
    return http_methods, path, framework, confidence


def _detect_rest_endpoints(
    tree: ast.Module,
    imports: dict[str, str],
    project_id: str,
    module_dotted: str,
    file_path: str,
    variable_types: dict[str, str],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Detect REST endpoints from decorator patterns."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            result = _try_rest_decorator(decorator, imports, variable_types)
            if not result:
                continue
            http_methods, path, framework, confidence = result
            ep_nodes, ep_edges = _create_rest_endpoint_nodes(
                http_methods, path, framework, confidence,
                project_id, module_dotted, file_path, node.name, node.lineno,
            )
            nodes.extend(ep_nodes)
            edges.extend(ep_edges)

    return nodes, edges


# ---------------------------------------------------------------------------
# gRPC service detection
# ---------------------------------------------------------------------------


def _resolve_grpc_base(
    base: ast.expr,
    imports: dict[str, str],
) -> tuple[str, str, float] | None:
    """Resolve a gRPC base class to (rpc_service, framework, confidence).

    Returns None if the base is not a recognized gRPC servicer pattern.
    """
    if isinstance(base, ast.Name):
        base_name = base.id
    elif isinstance(base, ast.Attribute):
        base_name = base.attr
    else:
        return None

    is_betterproto = (
        base_name.endswith(_GRPC_BETTERPROTO_SUFFIX)
        and len(base_name) > len(_GRPC_BETTERPROTO_SUFFIX)
    )
    is_grpcio = (
        base_name.endswith(_GRPC_GRPCIO_SUFFIX)
        and len(base_name) > len(_GRPC_GRPCIO_SUFFIX)
    )
    if not is_betterproto and not is_grpcio:
        return None

    framework, confidence = _resolve_grpc_framework(base_name, imports, is_betterproto)
    suffix = _GRPC_BETTERPROTO_SUFFIX if is_betterproto else _GRPC_GRPCIO_SUFFIX
    rpc_service = base_name[: -len(suffix)]
    return rpc_service, framework, confidence


def _resolve_grpc_framework(
    base_name: str, imports: dict[str, str], is_betterproto: bool,
) -> tuple[str, float]:
    """Resolve gRPC framework and confidence from base class name and imports."""
    source = _resolve_import_source(base_name, imports)
    if source:
        for fw_name, pattern in _GRPC_IMPORT_PATTERNS.items():
            if pattern.match(source):
                return fw_name, 0.95
    return ("betterproto" if is_betterproto else "grpcio"), 0.6


def _make_grpc_rpc_node(
    project_id: str,
    module_dotted: str,
    rpc_service: str,
    rpc_method: str,
    framework: str,
    confidence: float,
    file_path: str,
    start_line: int,
) -> NodeData:
    """Create a single gRPC RPC Endpoint node."""
    ep_fqn = f"{project_id}::endpoint/{module_dotted}.{rpc_service}.{rpc_method}"
    return NodeData(
        fqn=ep_fqn,
        label="Endpoint",
        properties={
            "name": f"{rpc_service}.{rpc_method}",
            "endpoint_type": "grpc_rpc",
            "protocol": "grpc",
            "rpc_service": rpc_service,
            "rpc_method": rpc_method,
            "direction": "inbound",
            "framework": framework,
            "confidence": confidence,
            "project_id": project_id,
            "file_path": file_path,
            "start_line": start_line,
        },
    )


def _collect_grpc_rpcs(
    class_node: ast.ClassDef,
    rpc_service: str,
    framework: str,
    confidence: float,
    project_id: str,
    module_dotted: str,
    file_path: str,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Collect RPC endpoint nodes from public methods in a gRPC servicer class."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for item in class_node.body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if item.name.startswith("_"):
            continue
        ep_node = _make_grpc_rpc_node(
            project_id, module_dotted, rpc_service, item.name,
            framework, confidence, file_path, item.lineno,
        )
        nodes.append(ep_node)
        func_fqn = f"{project_id}::python_function/{module_dotted}.{class_node.name}.{item.name}"
        edges.append(EdgeData(
            source_fqn=func_fqn, target_fqn=ep_node.fqn, edge_type="EXPOSES",
        ))
    return nodes, edges


def _detect_grpc_services(
    tree: ast.Module,
    imports: dict[str, str],
    project_id: str,
    module_dotted: str,
    file_path: str,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Detect gRPC service implementations from class inheritance."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            resolved = _resolve_grpc_base(base, imports)
            if not resolved:
                continue
            rpc_service, framework, confidence = resolved
            rpc_nodes, rpc_edges = _collect_grpc_rpcs(
                node, rpc_service, framework, confidence,
                project_id, module_dotted, file_path,
            )
            nodes.extend(rpc_nodes)
            edges.extend(rpc_edges)

    return nodes, edges


# ---------------------------------------------------------------------------
# HTTP client detection (outbound)
# ---------------------------------------------------------------------------


def _extract_client_target_hint(module_dotted: str) -> str:
    """Extract target service name from clients convention path.

    Examples:
        'logic.src.clients.billing.client' -> 'billing'
        'api.routes.handler' -> ''
        'clients.external' -> 'external'
    """
    m = re.search(r'\.clients\.(\w+)(?:\.|$)', module_dotted)
    if m:
        return m.group(1)
    # Also match at the start: clients.target
    m = re.match(r'^clients\.(\w+)(?:\.|$)', module_dotted)
    return m.group(1) if m else ""


def _get_var_name(node: ast.expr) -> str:
    """Extract variable name from ast.Name or ast.Attribute."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _extract_target_from_url_vars(call_node: ast.Call, pos: int = 0) -> str:
    """Extract target service from URL f-string variable names.

    Looks for f-string arguments containing variables ending in
    _HOST, _URL, _BASE_URL, _API_URL, or _ENDPOINT and extracts
    the service name prefix.

    Examples:
        f"http://{BILLING_HOST}/api" -> "billing"
        f"http://{settings.billing_host}/api" -> "billing"
    """
    arg = call_node.args[pos] if pos < len(call_node.args) else None
    if not isinstance(arg, ast.JoinedStr):
        return ""
    for val in arg.values:
        if not isinstance(val, ast.FormattedValue):
            continue
        name = _get_var_name(val.value)
        if not name:
            continue
        upper = name.upper()
        for suffix in ("_HOST", "_BASE_URL", "_API_URL", "_ENDPOINT", "_URL"):
            if upper.endswith(suffix):
                candidate = name[:len(name) - len(suffix)].lower()
                if candidate:
                    return candidate
    return ""


def _resolve_http_call_obj_name(
    obj: ast.expr,
    enclosing_class: str | None,
    class_attr_types: dict[str, dict[str, str]],
) -> str | None:
    """Resolve the object name from an HTTP client method call.

    Handles ``requests.get()``, ``self.client.get()``, ``session.get()``.
    """
    if isinstance(obj, ast.Name):
        return obj.id
    if isinstance(obj, ast.Attribute) and isinstance(obj.value, ast.Name):
        if obj.value.id == "self" and enclosing_class:
            attr_types = class_attr_types.get(enclosing_class, {})
            type_name = attr_types.get(obj.attr)
            if type_name and type_name.lower() in _HTTP_CLIENT_IMPORTS:
                return type_name
        else:
            return obj.attr
    return None


def _resolve_http_framework(
    obj_name: str,
    imports: dict[str, str],
    variable_types: dict[str, str],
) -> tuple[str, float]:
    """Resolve HTTP client framework and confidence from an object name.

    Returns ("", 0.0) when no framework can be determined.
    """
    source = _resolve_import_source(obj_name, imports)
    if source:
        for lib_name, fw in _HTTP_CLIENT_IMPORTS.items():
            if source == lib_name or source.startswith(lib_name + "."):
                return fw, 0.9

    if obj_name.lower() in _HTTP_CLIENT_IMPORTS:
        return _HTTP_CLIENT_IMPORTS[obj_name.lower()], 0.7

    if obj_name in variable_types:
        var_type = variable_types[obj_name]
        if var_type in _HTTP_CLIENT_CLASSES:
            return _HTTP_CLIENT_CLASSES[var_type], 0.85

    return "", 0.0


def _extract_http_method_and_url(
    call_node: ast.Call,
    method_name: str,
) -> tuple[str, str | None, int]:
    """Extract HTTP method, URL, and URL argument position from a call.

    Returns (http_method, url_or_none, url_arg_pos).
    """
    if method_name == "request":
        method_arg = _get_string_arg(call_node, pos=0, keyword="method")
        http_method = method_arg.upper() if method_arg else "UNKNOWN"
        url = _get_string_arg(call_node, pos=1, keyword="url")
        return http_method, url, 1

    return method_name.upper(), _get_string_arg(call_node, pos=0, keyword="url"), 0


def _resolve_dynamic_path(
    call_node: ast.Call, url_arg_pos: int,
) -> tuple[str, str, str]:
    """Try to resolve dynamic URL path from f-string. Returns (path, pattern, slug)."""
    fstring_path = _extract_fstring_url_path(call_node, url_arg_pos, keyword="url")
    if fstring_path:
        return fstring_path, fstring_path, _slugify_path(fstring_path)
    return "(dynamic)", "(dynamic)", "dynamic"


def _resolve_http_path_info(
    call_node: ast.Call,
    url: str | None,
    url_arg_pos: int,
    module_dotted: str,
    confidence: float,
) -> tuple[str, str, str, str, float]:
    """Resolve path, path_pattern, path_slug, target_hint, and adjusted confidence."""
    if url is not None:
        path = url
        path_pattern = _normalize_path(url)
        path_slug = _slugify_path(url)
    else:
        path, path_pattern, path_slug = _resolve_dynamic_path(call_node, url_arg_pos)

    target_hint = _extract_client_target_hint(module_dotted)
    if url is None:
        if not target_hint:
            target_hint = _extract_target_from_url_vars(call_node, url_arg_pos)
        if path_pattern == "(dynamic)":
            confidence = min(confidence, 0.3)

    return path, path_pattern, path_slug, target_hint, confidence


def _make_http_outbound_node(
    ep_fqn: str, http_method: str, path: str, path_pattern: str,
    framework: str, confidence: float, target_hint: str,
    project_id: str, file_path: str, start_line: int,
) -> NodeData:
    """Create an outbound HTTP Endpoint node."""
    return NodeData(
        fqn=ep_fqn, label="Endpoint",
        properties={
            "name": f"{http_method} {path}", "endpoint_type": "rest",
            "protocol": "http", "http_method": http_method, "path": path,
            "path_pattern": path_pattern, "direction": "outbound",
            "framework": framework, "confidence": confidence,
            "project_id": project_id, "file_path": file_path,
            "start_line": start_line, "target_service_hint": target_hint,
        },
    )


def _create_http_outbound_endpoint(
    *,
    http_method: str,
    path: str,
    path_pattern: str,
    path_slug: str,
    framework: str,
    confidence: float,
    target_hint: str,
    project_id: str,
    module_dotted: str,
    file_path: str,
    func_name: str,
    func_fqn: str,
    start_line: int,
) -> tuple[NodeData, EdgeData, OutboundCall]:
    """Create an outbound HTTP endpoint node, CALLS_EXTERNAL edge, and OutboundCall."""
    ep_fqn = f"{project_id}::endpoint_call/{module_dotted}.{func_name}.{http_method}_{path_slug}"
    ep_node = _make_http_outbound_node(
        ep_fqn, http_method, path, path_pattern,
        framework, confidence, target_hint, project_id, file_path, start_line,
    )
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="CALLS_EXTERNAL")
    ob = OutboundCall(
        endpoint_fqn=ep_fqn, endpoint_type="rest", protocol="http",
        http_method=http_method, path_pattern=path_pattern,
        target_service_hint=target_hint,
    )
    return ep_node, edge, ob


def _process_http_call(
    call_node: ast.Call, enclosing_class: str | None,
    imports: dict[str, str], class_attr_types: dict[str, dict[str, str]],
    variable_types: dict[str, str], project_id: str, module_dotted: str,
    file_path: str, func_name: str, func_fqn: str,
) -> tuple[NodeData, EdgeData, OutboundCall] | None:
    """Process a single HTTP client call. Returns None if not a recognized client."""
    obj_name = _resolve_http_call_obj_name(
        call_node.func.value, enclosing_class, class_attr_types,  # type: ignore[union-attr]
    )
    if not obj_name:
        return None
    framework, confidence = _resolve_http_framework(obj_name, imports, variable_types)
    if not framework:
        return None

    method_name = call_node.func.attr  # type: ignore[union-attr]
    http_method, url, url_arg_pos = _extract_http_method_and_url(call_node, method_name)
    path, path_pattern, path_slug, target_hint, confidence = _resolve_http_path_info(
        call_node, url, url_arg_pos, module_dotted, confidence,
    )
    return _create_http_outbound_endpoint(
        http_method=http_method, path=path, path_pattern=path_pattern,
        path_slug=path_slug, framework=framework, confidence=confidence,
        target_hint=target_hint, project_id=project_id,
        module_dotted=module_dotted, file_path=file_path,
        func_name=func_name, func_fqn=func_fqn, start_line=call_node.lineno,
    )


def _build_func_fqn(
    project_id: str, module_dotted: str,
    func_name: str, enclosing_class: str | None,
) -> str:
    """Build a fully-qualified function name for endpoint edges."""
    if enclosing_class:
        return f"{project_id}::python_function/{module_dotted}.{enclosing_class}.{func_name}"
    return f"{project_id}::python_function/{module_dotted}.{func_name}"


def _is_http_client_call(node: ast.AST) -> TypeGuard[ast.Call]:
    """Check if an AST node is an HTTP client method call.

    TypeGuard return narrows the argument to ``ast.Call`` so the caller
    can pass the result onward to ``_process_http_call``.
    """
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _HTTP_CLIENT_METHODS
    )


def _detect_http_clients(
    tree: ast.Module, imports: dict[str, str], project_id: str,
    module_dotted: str, file_path: str,
    class_attr_types: dict[str, dict[str, str]], variable_types: dict[str, str],
) -> tuple[list[NodeData], list[EdgeData], list[OutboundCall]]:
    """Detect outbound HTTP client calls."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    outbound: list[OutboundCall] = []

    for func_node in ast.walk(tree):
        if not isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        enclosing_class = _find_enclosing_class(tree, func_node)
        func_fqn = _build_func_fqn(project_id, module_dotted, func_node.name, enclosing_class)
        for call_node in ast.walk(func_node):
            if not _is_http_client_call(call_node):
                continue
            result = _process_http_call(
                call_node, enclosing_class, imports, class_attr_types,
                variable_types, project_id, module_dotted, file_path,
                func_node.name, func_fqn,
            )
            _append_triple(result, nodes, edges, outbound)

    return nodes, edges, outbound


# ---------------------------------------------------------------------------
# Intra-function data-flow helpers for MQ queue variable tracking
# ---------------------------------------------------------------------------


def _collect_upper_assignments(tree: ast.Module) -> dict[str, str]:
    """Collect top-level UPPER_CASE = "literal" assignments.

    Non-string values use the constant name as identifier.
    """
    constants: dict[str, str] = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or not target.id.isupper():
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            constants[target.id] = node.value.value
        else:
            constants[target.id] = target.id
    return constants


def _build_module_constants(
    tree: ast.Module,
    imports: dict[str, str] | None = None,
) -> dict[str, str]:
    """Collect top-level UPPER_CASE constants and imported UPPER_CASE names."""
    constants = _collect_upper_assignments(tree)
    if imports:
        for name in imports:
            if name.isupper() and name not in constants:
                constants[name] = name
    return constants


def _extract_assign_target_value(node: ast.AST) -> tuple[str | None, ast.expr | None]:
    """Extract (target_name, value) from Assign or AnnAssign node."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        t = node.targets[0]
        if isinstance(t, ast.Name):
            return t.id, node.value
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        if isinstance(node.target, ast.Name):
            return node.target.id, node.value
    return None, None


def _unwrap_declare_queue_call(value: ast.expr) -> ast.Call | None:
    """Unwrap Await and check for declare_queue() call. Returns the Call or None."""
    inner = value
    if isinstance(inner, ast.Await):
        inner = inner.value
    if not isinstance(inner, ast.Call):
        return None
    if not isinstance(inner.func, ast.Attribute) or inner.func.attr != "declare_queue":
        return None
    return inner


def _build_queue_variables(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    module_constants: dict[str, str],
) -> dict[str, str]:
    """Build mapping {variable_name: queue_name} from declare_queue() calls."""
    queue_vars: dict[str, str] = {}
    for node in ast.walk(func_node):
        target_name, value = _extract_assign_target_value(node)
        if not target_name or value is None:
            continue

        call = _unwrap_declare_queue_call(value)
        if call is None:
            continue

        queue_name: str | None = _get_string_arg(call, pos=0)
        if queue_name:
            queue_vars[target_name] = queue_name
        elif call.args:
            arg = call.args[0]
            if isinstance(arg, ast.Name):
                queue_vars[target_name] = module_constants.get(arg.id, f"(param:{arg.id})")
    return queue_vars


def _resolve_routing_key(
    keywords: list[ast.keyword],
    queue_vars: dict[str, str],
) -> str | None:
    """Resolve routing_key=<expr> to a queue name using queue variable tracking.

    Returns:
    - string literal if routing_key="literal"
    - resolved name if routing_key=var.name and var is in queue_vars
    - None otherwise (caller falls back to "(dynamic)")
    """
    for kw in keywords:
        if kw.arg != "routing_key":
            continue
        # routing_key="literal"
        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
        # routing_key=queue.name — Attribute access on tracked variable
        if isinstance(kw.value, ast.Attribute) and isinstance(kw.value.value, ast.Name):
            var_name = kw.value.value.id
            if var_name in queue_vars:
                return queue_vars[var_name]
        return None
    return None


# ---------------------------------------------------------------------------
# Message queue detection
# ---------------------------------------------------------------------------


def _create_mq_endpoint(
    *,
    ep_fqn: str,
    direction_prefix: str,
    queue_name: str,
    endpoint_type: str,
    protocol: str,
    framework: str,
    confidence: float,
    project_id: str,
    file_path: str,
    start_line: int,
) -> NodeData:
    """Create an MQ Endpoint node with standard properties."""
    return NodeData(
        fqn=ep_fqn,
        label="Endpoint",
        properties={
            "name": f"{direction_prefix}:{queue_name}",
            "endpoint_type": endpoint_type,
            "protocol": protocol,
            "queue_name": queue_name,
            "direction": "inbound" if direction_prefix == "consume" else "outbound",
            "framework": framework,
            "confidence": confidence,
            "project_id": project_id,
            "file_path": file_path,
            "start_line": start_line,
        },
    )


def _extract_decorator_name(decorator: ast.expr) -> str | None:
    """Extract the method/function name from a decorator AST node."""
    if isinstance(decorator, ast.Attribute):
        return decorator.attr
    if isinstance(decorator, ast.Call):
        if isinstance(decorator.func, ast.Attribute):
            return decorator.func.attr
        if isinstance(decorator.func, ast.Name):
            return decorator.func.id
    return None


def _make_celery_consumer(
    decorator: ast.expr, func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    imports: dict[str, str], project_id: str, module_dotted: str, file_path: str,
) -> tuple[NodeData, EdgeData] | None:
    """Create a Celery consumer endpoint from a task decorator."""
    dec_name = _extract_decorator_name(decorator)
    if not dec_name or dec_name not in _CELERY_TASK_DECORATORS:
        return None
    confidence = _resolve_celery_confidence(decorator, imports)
    task_name = _resolve_celery_task_name(func_node.name, decorator)
    queue_slug = _slugify_queue(task_name)
    ep_fqn = f"{project_id}::endpoint/{module_dotted}.consume_{queue_slug}"
    node = _create_mq_endpoint(
        ep_fqn=ep_fqn, direction_prefix="consume", queue_name=task_name,
        endpoint_type="mq_consumer", protocol="amqp", framework="celery",
        confidence=confidence, project_id=project_id,
        file_path=file_path, start_line=func_node.lineno,
    )
    func_fqn = f"{project_id}::python_function/{module_dotted}.{func_node.name}"
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="EXPOSES")
    return node, edge


def _detect_celery_task_decorators(
    tree: ast.Module, imports: dict[str, str],
    project_id: str, module_dotted: str, file_path: str,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Detect @app.task / @shared_task Celery consumer decorators."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            result = _make_celery_consumer(
                decorator, node, imports, project_id, module_dotted, file_path,
            )
            if result:
                nodes.append(result[0])
                edges.append(result[1])
    return nodes, edges


def _resolve_celery_confidence(
    decorator: ast.expr,
    imports: dict[str, str],
) -> float:
    """Resolve confidence for a Celery task decorator via import checking."""
    source = None
    if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
        obj = decorator.func.value
        if isinstance(obj, ast.Name):
            source = _resolve_import_source(obj.id, imports)
    elif isinstance(decorator, ast.Attribute):
        obj = decorator.value
        if isinstance(obj, ast.Name):
            source = _resolve_import_source(obj.id, imports)
    return 0.9 if source and "celery" in source.lower() else 0.6


def _resolve_celery_task_name(func_name: str, decorator: ast.expr) -> str:
    """Extract task name from decorator or fall back to function name."""
    if isinstance(decorator, ast.Call):
        explicit_name = _get_string_arg(decorator, keyword="name")
        if explicit_name:
            return explicit_name
    return func_name


def _process_celery_producer_call(
    call_node: ast.Call, project_id: str, module_dotted: str,
    file_path: str, func_name: str, func_fqn: str,
) -> tuple[NodeData, EdgeData, OutboundCall] | None:
    """Process a Celery task.delay() / apply_async() call."""
    obj_name = _get_var_name(call_node.func.value)  # type: ignore[union-attr]
    if not obj_name:
        return None
    queue_slug = _slugify_queue(obj_name)
    ep_fqn = f"{project_id}::endpoint_call/{module_dotted}.{func_name}.publish_{queue_slug}"
    ep_node = _create_mq_endpoint(
        ep_fqn=ep_fqn, direction_prefix="publish", queue_name=obj_name,
        endpoint_type="mq_producer", protocol="amqp", framework="celery",
        confidence=0.7, project_id=project_id,
        file_path=file_path, start_line=call_node.lineno,
    )
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="CALLS_EXTERNAL")
    ob = OutboundCall(
        endpoint_fqn=ep_fqn, endpoint_type="mq_producer",
        protocol="amqp", queue_name=obj_name,
    )
    return ep_node, edge, ob


def _resolve_mq_publish_queue(
    call_node: ast.Call,
    method_name: str,
    queue_vars: dict[str, str],
    module_constants: dict[str, str],
    fw: str,
    proto: str,
) -> tuple[str | None, str, str, bool]:
    """Resolve queue name for an MQ publish call.

    Returns (queue, framework, protocol, resolved_via_dataflow).
    """
    queue = _resolve_routing_key(call_node.keywords, queue_vars)
    resolved_via_dataflow = queue is not None and queue != _get_string_arg(
        call_node, keyword="routing_key",
    )
    if not queue:
        queue = _get_string_arg(call_node, keyword="routing_key")
    if not queue and method_name == "publish":
        queue = _resolve_name_or_string(call_node, module_constants, pos=0)
        if queue:
            fw, proto = "nats", "nats"
    if not queue:
        for kw in call_node.keywords:
            if kw.arg == "routing_key":
                queue = "(dynamic)"
                break
    return queue, fw, proto, resolved_via_dataflow


def _resolve_chain_root(node: ast.expr) -> ast.Name | None:
    """Walk chained attribute access to find the root ast.Name."""
    current = node
    while isinstance(current, ast.Attribute):
        if isinstance(current.value, ast.Name):
            return current.value
        current = current.value
    return current if isinstance(current, ast.Name) else None


def _resolve_mq_publish_framework(
    call_node: ast.Call, imports: dict[str, str],
    fw: str, proto: str, is_dynamic: bool, resolved_via_dataflow: bool,
) -> tuple[str, str, float]:
    """Resolve framework, protocol, and confidence for an MQ publish call."""
    confidence = 0.3 if is_dynamic else 0.7
    if resolved_via_dataflow and not is_dynamic:
        confidence = 0.9

    root = _resolve_chain_root(call_node.func.value)  # type: ignore[union-attr]
    if root:
        source = _resolve_import_source(root.id, imports)
        if source:
            for src_key, (src_fw, src_proto) in _MQ_IMPORT_SOURCES.items():
                if source == src_key or source.startswith(src_key + "."):
                    fw, proto = src_fw, src_proto
                    if not is_dynamic and not resolved_via_dataflow:
                        confidence = 0.9
                    break

    return fw, proto, confidence


def _make_mq_producer_result(
    queue: str, proto: str, fw: str, confidence: float,
    project_id: str, module_dotted: str, file_path: str,
    func_name: str, func_fqn: str, start_line: int,
) -> tuple[NodeData, EdgeData, OutboundCall]:
    """Create endpoint node, edge, and outbound for an MQ producer call."""
    queue_slug = _slugify_queue(queue)
    ep_fqn = f"{project_id}::endpoint_call/{module_dotted}.{func_name}.publish_{queue_slug}"
    ep_node = _create_mq_endpoint(
        ep_fqn=ep_fqn, direction_prefix="publish", queue_name=queue,
        endpoint_type="mq_producer", protocol=proto, framework=fw,
        confidence=confidence, project_id=project_id,
        file_path=file_path, start_line=start_line,
    )
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="CALLS_EXTERNAL")
    ob = OutboundCall(
        endpoint_fqn=ep_fqn, endpoint_type="mq_producer",
        protocol=proto, queue_name=queue,
    )
    return ep_node, edge, ob


def _process_mq_publish_call(
    call_node: ast.Call, method_name: str, imports: dict[str, str],
    queue_vars: dict[str, str], module_constants: dict[str, str],
    project_id: str, module_dotted: str, file_path: str,
    func_name: str, func_fqn: str,
) -> tuple[NodeData, EdgeData, OutboundCall] | None:
    """Process a pika/aio-pika/nats publish call."""
    fw, proto = _MQ_PUBLISH_METHODS[method_name]
    queue, fw, proto, resolved_via_dataflow = _resolve_mq_publish_queue(
        call_node, method_name, queue_vars, module_constants, fw, proto,
    )
    if not queue:
        return None
    is_dynamic = queue == "(dynamic)"
    fw, proto, confidence = _resolve_mq_publish_framework(
        call_node, imports, fw, proto, is_dynamic, resolved_via_dataflow,
    )
    return _make_mq_producer_result(
        queue, proto, fw, confidence, project_id, module_dotted,
        file_path, func_name, func_fqn, call_node.lineno,
    )


def _resolve_mq_subscribe_subject(
    call_node: ast.Call,
    module_constants: dict[str, str],
    queue_vars: dict[str, str],
) -> str | None:
    """Resolve subject/queue name for a subscribe/consume call."""
    subject = _resolve_name_or_string(
        call_node, module_constants, pos=0, keyword="subject",
    )
    if not subject:
        subject = _resolve_name_or_string(
            call_node, module_constants, keyword="queue",
        )
    if not subject and isinstance(call_node.func.value, ast.Name):  # type: ignore[union-attr]
        var_name = call_node.func.value.id  # type: ignore[union-attr]
        if var_name in queue_vars:
            subject = queue_vars[var_name]
    return subject


def _resolve_mq_subscribe_framework(
    call_node: ast.Call,
    imports: dict[str, str],
    queue_vars: dict[str, str],
    fw: str,
    proto: str,
) -> tuple[str, str, float]:
    """Resolve framework, protocol, and confidence for a subscribe call."""
    confidence = 0.7
    obj = call_node.func.value  # type: ignore[union-attr]
    if isinstance(obj, ast.Name):
        if obj.id in queue_vars:
            return "aio-pika", "amqp", 0.9
        source = _resolve_import_source(obj.id, imports)
        if source:
            for src_key, (src_fw, src_proto) in _MQ_IMPORT_SOURCES.items():
                if source == src_key or source.startswith(src_key + "."):
                    return src_fw, src_proto, 0.9
    return fw, proto, confidence


def _make_mq_consumer_result(
    subject: str, proto: str, fw: str, confidence: float,
    project_id: str, module_dotted: str, file_path: str,
    func_fqn: str, start_line: int,
) -> tuple[NodeData, EdgeData]:
    """Create endpoint node and edge for an MQ consumer."""
    queue_slug = _slugify_queue(subject)
    ep_fqn = f"{project_id}::endpoint/{module_dotted}.consume_{queue_slug}"
    ep_node = _create_mq_endpoint(
        ep_fqn=ep_fqn, direction_prefix="consume", queue_name=subject,
        endpoint_type="mq_consumer", protocol=proto, framework=fw,
        confidence=confidence, project_id=project_id,
        file_path=file_path, start_line=start_line,
    )
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="EXPOSES")
    return ep_node, edge


def _process_mq_subscribe_call(
    call_node: ast.Call, method_name: str, imports: dict[str, str],
    queue_vars: dict[str, str], module_constants: dict[str, str],
    project_id: str, module_dotted: str, file_path: str, func_fqn: str,
) -> tuple[NodeData, EdgeData] | None:
    """Process a subscribe/consume call."""
    subject = _resolve_mq_subscribe_subject(call_node, module_constants, queue_vars)
    if not subject:
        return None
    fw, proto = _MQ_SUBSCRIBE_METHODS[method_name]
    fw, proto, confidence = _resolve_mq_subscribe_framework(
        call_node, imports, queue_vars, fw, proto,
    )
    return _make_mq_consumer_result(
        subject, proto, fw, confidence, project_id, module_dotted,
        file_path, func_fqn, call_node.lineno,
    )


def _process_aiopika_iterator(
    call_node: ast.Call,
    queue_vars: dict[str, str],
    project_id: str,
    module_dotted: str,
    file_path: str,
    func_fqn: str,
) -> tuple[NodeData, EdgeData] | None:
    """Process aio-pika queue.iterator() consumer pattern.

    Returns (node, edge) or None if the variable is not a tracked queue.
    """
    if not isinstance(call_node.func.value, ast.Name):  # type: ignore[union-attr]
        return None
    var_name = call_node.func.value.id  # type: ignore[union-attr]
    if var_name not in queue_vars:
        return None

    subject = queue_vars[var_name]
    queue_slug = _slugify_queue(subject)
    ep_fqn = f"{project_id}::endpoint/{module_dotted}.consume_{queue_slug}"
    ep_node = _create_mq_endpoint(
        ep_fqn=ep_fqn, direction_prefix="consume", queue_name=subject,
        endpoint_type="mq_consumer", protocol="amqp", framework="aio-pika",
        confidence=0.9, project_id=project_id,
        file_path=file_path, start_line=call_node.lineno,
    )
    edge = EdgeData(source_fqn=func_fqn, target_fqn=ep_fqn, edge_type="EXPOSES")
    return ep_node, edge


def _append_triple(
    result: tuple[NodeData, EdgeData, OutboundCall] | None,
    nodes: list[NodeData],
    edges: list[EdgeData],
    outbound: list[OutboundCall],
) -> None:
    """Append a (node, edge, outbound) triple to the accumulator lists."""
    if result:
        nodes.append(result[0])
        edges.append(result[1])
        outbound.append(result[2])


def _append_pair(
    result: tuple[NodeData, EdgeData] | None,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Append a (node, edge) pair to the accumulator lists."""
    if result:
        nodes.append(result[0])
        edges.append(result[1])


def _dispatch_mq_call(  # noqa: PLR0913
    call_node: ast.Call, method_name: str, imports: dict[str, str],
    queue_vars: dict[str, str], module_constants: dict[str, str],
    project_id: str, module_dotted: str, file_path: str, func_name: str,
    func_fqn: str, nodes: list[NodeData], edges: list[EdgeData],
    outbound: list[OutboundCall],
) -> bool:
    """Dispatch a single MQ call. Returns True if Celery send."""
    if method_name in _CELERY_SEND_METHODS:
        _append_triple(_process_celery_producer_call(
            call_node, project_id, module_dotted, file_path, func_name, func_fqn,
        ), nodes, edges, outbound)
        return True
    if method_name in _MQ_PUBLISH_METHODS:
        _append_triple(_process_mq_publish_call(
            call_node, method_name, imports, queue_vars, module_constants,
            project_id, module_dotted, file_path, func_name, func_fqn,
        ), nodes, edges, outbound)
    if method_name in _MQ_SUBSCRIBE_METHODS:
        _append_pair(_process_mq_subscribe_call(
            call_node, method_name, imports, queue_vars, module_constants,
            project_id, module_dotted, file_path, func_fqn,
        ), nodes, edges)
    if method_name == "iterator":
        _append_pair(_process_aiopika_iterator(
            call_node, queue_vars, project_id, module_dotted, file_path, func_fqn,
        ), nodes, edges)
    return False


def _detect_mq_pubsub_calls(
    tree: ast.Module, imports: dict[str, str], project_id: str,
    module_dotted: str, file_path: str, module_constants: dict[str, str],
) -> tuple[list[NodeData], list[EdgeData], list[OutboundCall]]:
    """Detect MQ publish/subscribe/iterator calls within functions."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    outbound: list[OutboundCall] = []

    for func_node in ast.walk(tree):
        if not isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        enclosing_class = _find_enclosing_class(tree, func_node)
        func_fqn = _build_func_fqn(project_id, module_dotted, func_node.name, enclosing_class)
        queue_vars = _build_queue_variables(func_node, module_constants)
        for call_node in ast.walk(func_node):
            if isinstance(call_node, ast.Call) and isinstance(call_node.func, ast.Attribute):
                _dispatch_mq_call(
                    call_node, call_node.func.attr, imports, queue_vars,
                    module_constants, project_id, module_dotted, file_path,
                    func_node.name, func_fqn, nodes, edges, outbound,
                )
    return nodes, edges, outbound


def _detect_mq_patterns(
    tree: ast.Module, imports: dict[str, str],
    project_id: str, module_dotted: str,
    file_path: str, module_constants: dict[str, str],
) -> tuple[list[NodeData], list[EdgeData], list[OutboundCall]]:
    """Detect message queue publish/subscribe patterns (pika, aio-pika, nats, celery)."""
    celery_n, celery_e = _detect_celery_task_decorators(
        tree, imports, project_id, module_dotted, file_path,
    )
    pubsub_n, pubsub_e, pubsub_ob = _detect_mq_pubsub_calls(
        tree, imports, project_id, module_dotted, file_path, module_constants,
    )

    nodes = celery_n + pubsub_n
    edges = celery_e + pubsub_e
    _resolve_param_endpoints(tree, nodes, edges, pubsub_ob, module_constants)
    return nodes, edges, pubsub_ob


def _collect_func_params(tree: ast.Module) -> dict[str, list[str]]:
    """Collect function parameter lists: func_name -> [param_names]."""
    func_params: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
            func_params[node.name] = params
    return func_params


def _find_owning_func_name(ep_fqn: str, edges: list[EdgeData]) -> str:
    """Find the owning function name for an endpoint via EXPOSES/CALLS_EXTERNAL edges."""
    for edge in edges:
        if edge.target_fqn == ep_fqn:
            return edge.source_fqn.rsplit(".", 1)[-1] if "." in edge.source_fqn else ""
    return ""


def _find_param_endpoints(
    nodes: list[NodeData],
    edges: list[EdgeData],
    func_params: dict[str, list[str]],
) -> list[tuple[int, str, str]]:
    """Find endpoints with (param:X) queue_name and their owning functions.

    Returns list of (node_idx, param_name, func_name).
    """
    result: list[tuple[int, str, str]] = []
    for i, ep_node in enumerate(nodes):
        qn = ep_node.properties.get("queue_name", "")
        if not qn.startswith("(param:"):
            continue
        param_name = qn[7:-1]
        func_name = _find_owning_func_name(ep_node.fqn, edges)
        if func_name and func_name in func_params:
            result.append((i, param_name, func_name))
    return result


def _resolve_call_arg(
    call: ast.Call,
    param_name: str,
    param_pos: int,
    module_constants: dict[str, str],
) -> str | None:
    """Try to resolve a call argument at param_pos or as keyword param_name."""
    if param_pos < len(call.args):
        arg = call.args[param_pos]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
        if isinstance(arg, ast.Name) and arg.id in module_constants:
            return module_constants[arg.id]
    for kw in call.keywords:
        if kw.arg == param_name:
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
            if isinstance(kw.value, ast.Name) and kw.value.id in module_constants:
                return module_constants[kw.value.id]
    return None


def _get_call_target_name(call: ast.Call) -> str:
    """Extract the callee name from a Call node (Name or Attribute)."""
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _resolve_param_from_callers(
    func_name: str,
    param_name: str,
    param_pos: int,
    all_calls: list[ast.Call],
    module_constants: dict[str, str],
) -> str | None:
    """Scan call sites to resolve a parameter value from same-file callers."""
    for call in all_calls:
        if _get_call_target_name(call) != func_name:
            continue
        resolved = _resolve_call_arg(call, param_name, param_pos, module_constants)
        if resolved:
            return resolved
    return None


def _apply_param_resolution(
    nodes: list[NodeData],
    outbound: list[OutboundCall],
    node_idx: int,
    resolved_value: str,
) -> None:
    """Apply a resolved parameter value to an endpoint node and its outbound entry."""
    ep_node = nodes[node_idx]
    old_queue = ep_node.properties["queue_name"]
    ep_node.properties["queue_name"] = resolved_value
    ep_node.properties["name"] = ep_node.properties["name"].replace(old_queue, resolved_value)
    for ob in outbound:
        if ob.endpoint_fqn == ep_node.fqn and ob.queue_name == old_queue:
            ob.queue_name = resolved_value
            break


def _resolve_param_endpoints(
    tree: ast.Module,
    nodes: list[NodeData],
    edges: list[EdgeData],
    outbound: list[OutboundCall],
    module_constants: dict[str, str],
) -> None:
    """Resolve ``(param:X)`` queue names by finding same-file callers.

    Mutates *nodes*, *edges* and *outbound* in-place.
    """
    func_params = _collect_func_params(tree)
    param_endpoints = _find_param_endpoints(nodes, edges, func_params)
    if not param_endpoints:
        return

    all_calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]

    for node_idx, param_name, func_name in param_endpoints:
        params = func_params.get(func_name, [])
        if param_name not in params:
            continue
        param_pos = params.index(param_name)
        resolved = _resolve_param_from_callers(
            func_name, param_name, param_pos, all_calls, module_constants,
        )
        if resolved:
            _apply_param_resolution(nodes, outbound, node_idx, resolved)


# ---------------------------------------------------------------------------
# AST helper: find enclosing class
# ---------------------------------------------------------------------------


def _find_enclosing_class(tree: ast.Module, target: ast.AST) -> str | None:
    """Find the class name that directly contains the target function node."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if item is target:
                    return node.name
    return None


# ---------------------------------------------------------------------------
# Phase 2: cross-service endpoint matching
# ---------------------------------------------------------------------------


def _belongs_to_service(fqn: str, service_name: str) -> bool:
    """Check if an endpoint FQN belongs to a given service.

    Extracts module dotted from FQN (after 'endpoint/' or 'endpoint_call/')
    and checks if the service root matches.
    """
    for prefix in ("endpoint/", "endpoint_call/"):
        idx = fqn.find(prefix)
        if idx >= 0:
            dotted = fqn[idx + len(prefix):]
            # Get first segment before .src. as service root, or first segment
            svc_idx = dotted.find(".src.")
            if svc_idx > 0:
                root = dotted[:svc_idx]
                return root == service_name
            # Fallback: check if dotted starts with service_name.
            return dotted.startswith(f"{service_name}.")
    return False


@dataclass
class _InboundIndexes:
    """Pre-built indexes for inbound endpoint matching."""

    rest: dict[tuple[str, str], list[str]]  # (method, path_pattern) → [fqn]
    grpc: dict[tuple[str, str], list[str]]  # (service, method) → [fqn]
    mq: dict[str, list[str]]  # queue_name → [fqn]


def _build_inbound_indexes(all_endpoints: list[NodeData]) -> _InboundIndexes:
    """Build lookup indexes from inbound endpoints for fast matching."""
    rest: dict[tuple[str, str], list[str]] = {}
    grpc: dict[tuple[str, str], list[str]] = {}
    mq: dict[str, list[str]] = {}

    for ep in all_endpoints:
        if ep.properties.get("direction") != "inbound":
            continue

        ep_type = ep.properties.get("endpoint_type", "")
        if ep_type == "rest":
            key = (
                ep.properties.get("http_method", ""),
                ep.properties.get("path_pattern", ""),
            )
            rest.setdefault(key, []).append(ep.fqn)
        elif ep_type == "grpc_rpc":
            key = (
                ep.properties.get("rpc_service", ""),
                ep.properties.get("rpc_method", ""),
            )
            grpc.setdefault(key, []).append(ep.fqn)
        elif ep_type == "mq_consumer":
            queue = ep.properties.get("queue_name", "")
            if queue:
                mq.setdefault(queue, []).append(ep.fqn)

    return _InboundIndexes(rest=rest, grpc=grpc, mq=mq)


_INFRA_PATHS = frozenset({
    "/healthcheck", "/health", "/health/live",
    "/health/ready", "/health/startup",
})


def _match_rest_known_path(
    out: OutboundCall,
    indexes: _InboundIndexes,
) -> list[tuple[str, float]]:
    """Match an outbound REST call with a known path to inbound endpoints."""
    key = (out.http_method, out.path_pattern)
    if key in indexes.rest:
        return [(fqn, 0.9) for fqn in indexes.rest[key]]

    # Prefix match: check if outbound path is a prefix of any inbound
    targets: list[tuple[str, float]] = []
    for (method, pattern), fqns in indexes.rest.items():
        if method == out.http_method and pattern.startswith(out.path_pattern):
            targets.extend((fqn, 0.5) for fqn in fqns)
    return targets


def _match_rest_dynamic_path(
    out: OutboundCall,
    all_endpoints: list[NodeData],
) -> list[tuple[str, float]]:
    """Match an outbound REST call with dynamic path via convention (service hint)."""
    hint = out.target_service_hint
    method_matches: list[tuple[str, float]] = []
    fallback_match: tuple[str, float] | None = None

    for ep in all_endpoints:
        props = ep.properties
        if (props.get("direction") != "inbound"
                or props.get("endpoint_type") != "rest"
                or not _belongs_to_service(ep.fqn, hint)):
            continue
        if props.get("path_pattern", "") in _INFRA_PATHS:
            continue
        if props.get("http_method") == out.http_method:
            method_matches.append((ep.fqn, 0.6))
        elif fallback_match is None:
            fallback_match = (ep.fqn, 0.3)

    if method_matches:
        return method_matches
    if fallback_match:
        return [fallback_match]
    return []


def _find_outbound_targets(
    out: OutboundCall,
    indexes: _InboundIndexes,
    all_endpoints: list[NodeData],
) -> list[tuple[str, float]]:
    """Dispatch outbound call to the appropriate matching strategy."""
    if out.endpoint_type == "rest" and out.path_pattern != "(dynamic)":
        return _match_rest_known_path(out, indexes)

    if out.endpoint_type == "rest" and out.path_pattern == "(dynamic)" and out.target_service_hint:
        return _match_rest_dynamic_path(out, all_endpoints)

    if out.endpoint_type == "grpc_rpc":
        key = (out.rpc_service, out.rpc_method)
        if key in indexes.grpc:
            return [(fqn, 0.9) for fqn in indexes.grpc[key]]

    if out.endpoint_type == "mq_producer" and out.queue_name in indexes.mq:
        return [(fqn, 0.9) for fqn in indexes.mq[out.queue_name]]

    return []


def match_endpoints(
    all_endpoints: list[NodeData],
    all_outbound: list[OutboundCall],
) -> list[EdgeData]:
    """Match outbound calls to inbound endpoints, creating ROUTES_TO edges."""
    edges: list[EdgeData] = []
    indexes = _build_inbound_indexes(all_endpoints)
    seen: set[tuple[str, str]] = set()

    for out in all_outbound:
        for target_fqn, confidence in _find_outbound_targets(out, indexes, all_endpoints):
            pair = (out.endpoint_fqn, target_fqn)
            if pair not in seen:
                seen.add(pair)
                edges.append(EdgeData(
                    source_fqn=out.endpoint_fqn, target_fqn=target_fqn,
                    edge_type="ROUTES_TO", properties={"confidence": confidence},
                ))

    return edges


# ---------------------------------------------------------------------------
# Entry point: called from python.py _analyze_file()
# ---------------------------------------------------------------------------


def _merge_results(
    target: tuple[list[NodeData], list[EdgeData], list[OutboundCall]],
    nodes: list[NodeData],
    edges: list[EdgeData],
    outbound: list[OutboundCall] | None = None,
) -> None:
    """Merge detection results into the accumulator tuple."""
    target[0].extend(nodes)
    target[1].extend(edges)
    if outbound:
        target[2].extend(outbound)


def detect_communications(
    *, tree: ast.Module, imports: dict[str, str],
    project_id: str, module_dotted: str, file_path: str,
    class_attr_types: dict[str, dict[str, str]],
) -> tuple[list[NodeData], list[EdgeData], list[OutboundCall]]:
    """Detect all communication patterns in a Python file."""
    acc: tuple[list[NodeData], list[EdgeData], list[OutboundCall]] = ([], [], [])
    vtypes = _build_variable_types(tree, imports)

    _merge_results(acc, *_detect_rest_endpoints(
        tree, imports, project_id, module_dotted, file_path, vtypes,
    ))
    _merge_results(acc, *_detect_grpc_services(
        tree, imports, project_id, module_dotted, file_path,
    ))
    http_n, http_e, http_ob = _detect_http_clients(
        tree, imports, project_id, module_dotted, file_path, class_attr_types, vtypes,
    )
    _merge_results(acc, http_n, http_e, http_ob)

    mc = _build_module_constants(tree, imports=imports)
    mq_n, mq_e, mq_ob = _detect_mq_patterns(
        tree, imports, project_id, module_dotted, file_path, mc,
    )
    _merge_results(acc, mq_n, mq_e, mq_ob)
    return acc


# ---------------------------------------------------------------------------
# Cross-file parameter resolution
# ---------------------------------------------------------------------------


def collect_unresolved_params(
    ep_nodes: list[NodeData],
    ep_edges: list[EdgeData],
    tree: ast.Module,
) -> list[ParamEndpointInfo]:
    """Identify ``(param:X)`` endpoints and collect info for cross-file resolution."""
    func_params = _collect_func_params(tree)

    result: list[ParamEndpointInfo] = []
    for ep_node in ep_nodes:
        qn = ep_node.properties.get("queue_name", "")
        if not qn.startswith("(param:"):
            continue
        param_name = qn[7:-1]
        func_name = _find_owning_func_name(ep_node.fqn, ep_edges)

        if func_name and func_name in func_params:
            params = func_params[func_name]
            if param_name in params:
                result.append(ParamEndpointInfo(
                    endpoint_fqn=ep_node.fqn,
                    func_name=func_name,
                    param_name=param_name,
                    param_pos=params.index(param_name),
                ))

    return result


def _resolve_positional_args(
    call: ast.Call, module_constants: dict[str, str],
) -> dict[int, str]:
    """Resolve positional arguments of a call to string values."""
    resolved: dict[int, str] = {}
    for i, arg in enumerate(call.args):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            resolved[i] = arg.value
        elif isinstance(arg, ast.Name) and arg.id in module_constants:
            resolved[i] = module_constants[arg.id]
    return resolved


def collect_call_arg_bindings(
    tree: ast.Module,
    imports: dict[str, str],
) -> dict[str, list[dict[int, str]]]:
    """Collect resolved arguments for function/method calls in a file.

    Returns ``{callee_method_name: [{arg_pos: resolved_value}, ...]}``.
    """
    module_constants = _build_module_constants(tree, imports=imports)
    bindings: dict[str, list[dict[int, str]]] = {}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee_name = _get_call_target_name(node)
        if not callee_name:
            continue

        resolved_args = _resolve_positional_args(node, module_constants)
        if resolved_args:
            bindings.setdefault(callee_name, []).append(resolved_args)

    return bindings


def _find_node_by_fqn(nodes: list[NodeData], fqn: str) -> NodeData | None:
    """Find an endpoint node by its FQN."""
    for n in nodes:
        if n.fqn == fqn:
            return n
    return None


def _expand_param_endpoint(
    resolved_value: str,
    orig_node: NodeData,
    old_queue: str,
    old_slug: str,
    orig_edges: list[EdgeData],
    orig_outbound: list[OutboundCall],
    new_nodes: list[NodeData],
    new_edges: list[EdgeData],
    new_outbound: list[OutboundCall],
) -> None:
    """Create a concrete endpoint expansion for a single resolved value."""
    queue_slug = _slugify_queue(resolved_value)
    new_fqn = orig_node.fqn.replace(old_slug, queue_slug)

    new_props = dict(orig_node.properties)
    new_props["queue_name"] = resolved_value
    new_props["name"] = orig_node.properties["name"].replace(old_queue, resolved_value)

    new_nodes.append(NodeData(fqn=new_fqn, label="Endpoint", properties=new_props))
    for edge in orig_edges:
        new_edges.append(EdgeData(
            source_fqn=edge.source_fqn, target_fqn=new_fqn,
            edge_type=edge.edge_type, properties=dict(edge.properties),
        ))
    for ob in orig_outbound:
        new_outbound.append(OutboundCall(
            endpoint_fqn=new_fqn, endpoint_type=ob.endpoint_type,
            protocol=ob.protocol, queue_name=resolved_value,
        ))


def _remove_and_extend(
    ep_nodes: list[NodeData],
    ep_edges: list[EdgeData],
    outbound: list[OutboundCall],
    fqns_to_remove: set[str],
    new_nodes: list[NodeData],
    new_edges: list[EdgeData],
    new_outbound: list[OutboundCall],
) -> None:
    """Remove old param endpoints and add expanded ones."""
    if fqns_to_remove:
        ep_nodes[:] = [n for n in ep_nodes if n.fqn not in fqns_to_remove]
        ep_edges[:] = [e for e in ep_edges if e.target_fqn not in fqns_to_remove]
        outbound[:] = [o for o in outbound if o.endpoint_fqn not in fqns_to_remove]
    ep_nodes.extend(new_nodes)
    ep_edges.extend(new_edges)
    outbound.extend(new_outbound)


def _resolve_single_param_info(
    info: ParamEndpointInfo, ep_nodes: list[NodeData], ep_edges: list[EdgeData],
    outbound: list[OutboundCall], call_bindings: dict[str, list[dict[int, str]]],
    new_nodes: list[NodeData], new_edges: list[EdgeData], new_outbound: list[OutboundCall],
) -> bool:
    """Expand a single param endpoint. Returns True if expansions created."""
    call_sites = call_bindings.get(info.func_name, [])
    if not call_sites:
        return False
    orig_node = _find_node_by_fqn(ep_nodes, info.endpoint_fqn)
    if not orig_node:
        return False
    orig_edges = [e for e in ep_edges if e.target_fqn == info.endpoint_fqn]
    orig_ob = [o for o in outbound if o.endpoint_fqn == info.endpoint_fqn]
    old_queue = orig_node.properties["queue_name"]
    old_slug = _slugify_queue(old_queue)
    seen: set[str] = set()
    for call_args in call_sites:
        val = call_args.get(info.param_pos)
        if not val or val in seen:
            continue
        seen.add(val)
        _expand_param_endpoint(
            val, orig_node, old_queue, old_slug,
            orig_edges, orig_ob, new_nodes, new_edges, new_outbound,
        )
    return bool(seen)


def resolve_cross_file_params(
    ep_nodes: list[NodeData], ep_edges: list[EdgeData],
    outbound: list[OutboundCall], param_infos: list[ParamEndpointInfo],
    call_bindings: dict[str, list[dict[int, str]]],
) -> None:
    """Resolve ``(param:X)`` endpoints using call arguments from other files."""
    fqns_to_remove: set[str] = set()
    new_nodes: list[NodeData] = []
    new_edges: list[EdgeData] = []
    new_outbound: list[OutboundCall] = []

    for info in param_infos:
        if _resolve_single_param_info(
            info, ep_nodes, ep_edges, outbound, call_bindings,
            new_nodes, new_edges, new_outbound,
        ):
            fqns_to_remove.add(info.endpoint_fqn)

    _remove_and_extend(
        ep_nodes, ep_edges, outbound,
        fqns_to_remove, new_nodes, new_edges, new_outbound,
    )
