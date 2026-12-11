from __future__ import annotations

import logging

from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import (
    CreateUserRequest as GrpcCreateUserRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetUserRequest,
    ListUsersRequest,
    UserInfo,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateUserRequest as GrpcUpdateUserRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.dependencies import require_admin
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.users import (
    CreateUserRequest,
    UpdateUserRequest,
    UserListResponse,
    UserResponse,
)
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/users",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


def _user_proto_to_response(u: UserInfo) -> UserResponse:
    return UserResponse(
        id=u.id,
        email=u.email,
        name=u.name,
        role=u.role or "user",
        is_active=u.is_active,
        created_at=None,  # Proto UserInfo doesn't expose created_at
        last_login_at=timestamp_to_iso(u.last_login_at) if hasattr(u, "last_login_at") else None,
    )


@router.post("", response_model=UserResponse, status_code=201)
async def create_user(request: Request, body: CreateUserRequest) -> UserResponse:
    """Create a new user (admin only)."""
    if body.role not in ("admin", "user"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Role must be 'admin' or 'user'",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.create_user(
            GrpcCreateUserRequest(
                email=body.email,
                name=body.name,
                password=body.password,
                role=body.role,
            )
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email already registered",
            ) from exc
        # User limit reached: state-service's extension may cap users at the single
        # user-creation chokepoint (ADR-230). 402 Payment Required signals "capacity
        # exceeded", distinct from generic 429s.
        if exc.status == GRPCStatus.RESOURCE_EXHAUSTED:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=str(exc.message) or "User limit reached",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc.message),
            ) from exc
        logger.exception("gRPC error creating user")
        raise grpc_error_to_http_text(exc) from exc

    return _user_proto_to_response(resp.user)


@router.get("", response_model=UserListResponse)
async def list_users(
    request: Request, page: int = 1, page_size: int = 50,
) -> UserListResponse:
    """List all users (admin only)."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_users(
            ListUsersRequest(
                pagination=Pagination(page=page, page_size=page_size),
            )
        )
    except GRPCError as exc:
        logger.exception("gRPC error listing users")
        raise grpc_error_to_http_text(exc) from exc

    return UserListResponse(
        users=[_user_proto_to_response(u) for u in resp.users],
        total=resp.pagination.total if resp.pagination else len(resp.users),
        page=page,
        page_size=page_size,
    )


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(request: Request, user_id: str) -> UserResponse:
    """Get a specific user (admin only)."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_user(GetUserRequest(id=user_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            ) from exc
        logger.exception("gRPC error fetching user")
        raise grpc_error_to_http_text(exc) from exc

    return _user_proto_to_response(resp.user)


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    request: Request, user_id: str, body: UpdateUserRequest,
) -> UserResponse:
    """Update a user's name, role, or active status (admin only)."""
    if body.role is not None and body.role not in ("admin", "user"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Role must be 'admin' or 'user'",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.update_user(
            GrpcUpdateUserRequest(
                id=user_id,
                name=body.name,
                role=body.role,
                is_active=body.is_active,
            )
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            ) from exc
        logger.exception("gRPC error updating user")
        raise grpc_error_to_http_text(exc) from exc

    return _user_proto_to_response(resp.user)
