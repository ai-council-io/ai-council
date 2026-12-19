"""Python gRPC detection using generated servicers and statically identifiable stubs.

Client calls use imported stub constructors, create_stub bindings, annotated
parameters, and one_shot_call lambdas. Dynamic receiver types are outside this
syntactic analysis.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

from ai_council_plugins.context import EdgeData, NodeData
from ai_council_plugins.l3_metrics.python_definitions import function_fqn, scoped_definitions

_Function = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class _GrpcFile:
    project_id: str
    module: str
    path: str

    def function(self, name: str) -> str:
        return function_fqn(self.project_id, self.module, name)


@dataclass(frozen=True)
class _Service:
    name: str
    contract: str
    framework: str
    confidence: float


def _name(expression: ast.expr | None) -> str:
    if isinstance(expression, ast.Name):
        return expression.id
    if isinstance(expression, ast.Attribute):
        prefix = _name(expression.value)
        return f"{prefix}.{expression.attr}" if prefix else ""
    return ""


def _qualified(expression: ast.expr | None, imports: dict[str, str]) -> str:
    root, dot, suffix = _name(expression).partition(".")
    return imports.get(root, root) + dot + suffix


def _imports(statement: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str]]:
    for alias in statement.names:
        if isinstance(statement, ast.ImportFrom):
            if statement.module and not statement.level and alias.name != "*":
                yield alias.asname or alias.name, f"{statement.module}.{alias.name}"
        elif alias.asname:
            yield alias.asname, alias.name
        else:
            root = alias.name.split(".", 1)[0]
            yield root, root


def _import_bindings(tree: ast.Module) -> dict[str, str]:
    return dict(
        binding
        for statement in tree.body if isinstance(statement, (ast.Import, ast.ImportFrom))
        for binding in _imports(statement)
    )


def _framework(contract: str, default: str) -> str:
    if contract.endswith("_pb2_grpc"):
        return "grpcio"
    return default


def _servicer(base: ast.expr, imports: dict[str, str]) -> _Service | None:
    contract, _, name = _qualified(base, imports).rpartition(".")
    for suffix, default in (("Base", "betterproto"), ("Servicer", "grpcio")):
        if name.endswith(suffix) and len(name) > len(suffix):
            known = re.search(r"_pb2(_grpc)?$|_grpc$|betterproto", contract)
            return _Service(
                name.removesuffix(suffix), contract, _framework(contract, default),
                0.95 if known else 0.6,
            )
    return None


def _stub(expression: ast.expr | None, imports: dict[str, str]) -> _Service | None:
    contract, _, name = _qualified(expression, imports).rpartition(".")
    # Require an imported symbol, or a qualified generated gRPC module.
    if not contract or not re.fullmatch(r"[A-Z]\w*Stub", name):
        return None
    if not (contract.startswith("ai_council_proto.") or "_pb2" in contract
            or contract.endswith("_grpc") or _name(expression).split(".", 1)[0] in imports):
        return None
    return _Service(name.removesuffix("Stub"), contract, _framework(contract, "betterproto"), 0.9)


def _endpoint(
    file: _GrpcFile, service: _Service, method: str, owner: str, location: ast.Call | _Function,
) -> NodeData:
    inbound = isinstance(location, (ast.FunctionDef, ast.AsyncFunctionDef))
    line = location.lineno
    key = f"endpoint/{file.module}.{service.name}.{method}"
    if not inbound:
        key = f"endpoint_call/{file.module}.{owner}.{service.name}.{method}.{line}.{location.col_offset}"
    return NodeData(
        fqn=f"{file.project_id}::{key}",
        label="Endpoint",
        properties={
            "name": f"{service.name}.{method}",
            "endpoint_type": "grpc_rpc",
            "protocol": "grpc",
            "rpc_contract": service.contract,
            "rpc_service": service.name,
            "rpc_method": method,
            "direction": "inbound" if inbound else "outbound",
            "framework": service.framework,
            "confidence": service.confidence,
            "project_id": file.project_id,
            "file_path": file.path,
            "start_line": line,
        },
    )


def detect_grpc_services(
    tree: ast.Module, project_id: str, module: str, file_path: str,
) -> Iterator[tuple[NodeData, EdgeData]]:
    """Yield the RPCs implemented by Python classes inheriting generated servicers."""
    file = _GrpcFile(project_id, module, file_path)
    imports = _import_bindings(tree)
    for cls, prefix in scoped_definitions(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for base in cls.bases:
            service = _servicer(base, imports)
            if service:
                yield from _implemented_rpcs(file, service, cls, f"{prefix}{cls.name}")


def _implemented_rpcs(
    file: _GrpcFile, service: _Service, cls: ast.ClassDef, qualifier: str,
) -> Iterator[tuple[NodeData, EdgeData]]:
    for method in cls.body:
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and not method.name.startswith("_"):
            owner = f"{qualifier}.{method.name}"
            endpoint = _endpoint(file, service, method.name, owner, method)
            yield endpoint, EdgeData(file.function(owner), endpoint.fqn, "EXPOSES")


class _ClientVisitor(ast.NodeVisitor):
    """Track local stub bindings by source order within each Python scope."""

    def __init__(self, file: _GrpcFile) -> None:
        self.file = file
        self.imports: dict[str, str] = {}
        self.stubs: dict[str, _Service] = {}
        self.scope: tuple[str, ...] = ()
        self.owner = ""
        self.endpoints: list[tuple[NodeData, EdgeData]] = []

    def _bind_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for local, qualified in _imports(node):
            self.stubs.pop(local, None)
            self.imports[local] = qualified

    def visit_Import(self, node: ast.Import) -> None:
        self._bind_import(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self._bind_import(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scope(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scope(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scope(node)

    def _visit_scope(self, node: ast.ClassDef | _Function) -> None:
        parent = self.scope, self.owner, self.imports, self.stubs
        self.scope = (*self.scope, node.name)
        self.imports, self.stubs = self.imports.copy(), self.stubs.copy()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # L3 emits nodes for top-level functions and methods, with calls in
            # nested helpers attributed to their enclosing function.
            if not self.owner:
                self.owner = ".".join(self.scope)
            self._bind_parameters(node.args)
        for statement in node.body:
            self.visit(statement)
        self.scope, self.owner, self.imports, self.stubs = parent

    def _bind_parameters(self, args: ast.arguments) -> None:
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
            service = _stub(arg.annotation, self.imports)
            self._bind(ast.Name(id=arg.arg), service)

    def _bind(self, target: ast.expr, service: _Service | None) -> None:
        name = _name(target)
        if name:
            self.imports.pop(name, None)
            if service:
                self.stubs[name] = service
            else:
                self.stubs.pop(name, None)

    def _value_service(self, expression: ast.expr | None) -> _Service | None:
        if isinstance(expression, ast.Call):
            return _stub(expression.func, self.imports)
        return self.stubs.get(_name(expression))

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        service = self._value_service(node.value)
        for target in node.targets:
            if isinstance(target, (ast.Tuple, ast.List)):
                self._bind_unpack(target, node.value)
            else:
                self._bind(target, service)

    def _bind_unpack(self, target: ast.Tuple | ast.List, value: ast.expr) -> None:
        for element in target.elts:
            self._bind(element, None)
        if not isinstance(value, ast.Call) or not target.elts:
            return
        if _qualified(value.func, self.imports).endswith(".grpc_client.create_stub"):
            stub_class = _argument(value, 0, "stub_class")
            self._bind(target.elts[0], _stub(stub_class, self.imports))

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
        service = self._value_service(node.value) or _stub(node.annotation, self.imports)
        self._bind(node.target, service)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        outer = self.imports, self.stubs
        self.imports, self.stubs = self.imports.copy(), self.stubs.copy()
        self._bind_parameters(node.args)
        self.visit(node.body)
        self.imports, self.stubs = outer

    def visit_Call(self, node: ast.Call) -> None:
        if self.owner:
            if _qualified(node.func, self.imports).endswith(".grpc_client.one_shot_call"):
                self._visit_one_shot(node)
                return
            if isinstance(node.func, ast.Attribute):
                service = self._value_service(node.func.value)
                if service and not node.func.attr.startswith("_"):
                    endpoint = _endpoint(self.file, service, node.func.attr, self.owner, node)
                    edge = EdgeData(self.file.function(self.owner), endpoint.fqn, "CALLS_EXTERNAL")
                    self.endpoints.append((endpoint, edge))
        self.generic_visit(node)

    def _visit_one_shot(self, node: ast.Call) -> None:
        callback = _argument(node, 2, "call")
        service = _stub(_argument(node, 0, "stub_class"), self.imports)
        if service and isinstance(callback, ast.Lambda):
            positional = (*callback.args.posonlyargs, *callback.args.args)
            if positional:
                # The helper supplies the generated stub as the lambda's first argument.
                caller_stubs = self.stubs
                self.stubs = {**caller_stubs, positional[0].arg: service}
                self.visit(callback.body)
                self.stubs = caller_stubs


def _argument(call: ast.Call, index: int, name: str) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    return next((arg.value for arg in call.keywords if arg.arg == name), None)


def detect_grpc_clients(
    tree: ast.Module, project_id: str, module: str, file_path: str,
) -> list[tuple[NodeData, EdgeData]]:
    visitor = _ClientVisitor(_GrpcFile(project_id, module, file_path))
    visitor.imports = _import_bindings(tree)
    visitor.visit(tree)
    return visitor.endpoints


def grpc_handler_calls(
    routes: list[EdgeData], endpoint_edges: list[EdgeData], grpc_outbound: set[str],
) -> list[EdgeData]:
    """Project matched gRPC routes onto functions for ordinary usage and path queries."""
    callers = {edge.target_fqn: edge.source_fqn for edge in endpoint_edges
               if edge.edge_type == "CALLS_EXTERNAL" and edge.target_fqn in grpc_outbound}
    handlers = {edge.target_fqn: edge.source_fqn for edge in endpoint_edges
                if edge.edge_type == "EXPOSES"}
    calls: dict[tuple[str, str], EdgeData] = {}
    for route in routes:
        caller = callers.get(route.source_fqn)
        handler = handlers.get(route.target_fqn)
        if caller and handler:
            calls[caller, handler] = EdgeData(
                caller, handler, "CALLS",
                {"confidence": route.properties["confidence"], "protocol": "grpc"},
            )
    return list(calls.values())
