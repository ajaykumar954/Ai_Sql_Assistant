from __future__ import annotations

from fastapi import APIRouter, Depends

from app.dependencies import Container, get_container
from app.schemas.database import (
    ConnectionRequest,
    ConnectionStatus,
    ConnectionTestResponse,
    RoleUpdateRequest,
    SchemaInfo,
    TableSummary,
    WriteConnectionRequest,
)
from typing import List

router = APIRouter(prefix="/api/database", tags=["database"])


@router.post("/test", response_model=ConnectionTestResponse)
def test_connection(req: ConnectionRequest, c: Container = Depends(get_container)):
    return c.db_service.test(req)


@router.post("/connect", response_model=ConnectionStatus)
def connect(req: ConnectionRequest, c: Container = Depends(get_container)):
    return c.db_service.connect(req)


@router.post("/connect-write", response_model=ConnectionStatus)
def connect_write(req: WriteConnectionRequest, c: Container = Depends(get_container)):
    return c.db_service.connect_write(req)


@router.post("/disconnect-write", response_model=ConnectionStatus)
def disconnect_write(c: Container = Depends(get_container)):
    return c.db_service.disconnect_write()


@router.put("/role", response_model=ConnectionStatus)
def set_role(req: RoleUpdateRequest, c: Container = Depends(get_container)):
    return c.db_service.set_role(req.role)


@router.post("/disconnect", response_model=ConnectionStatus)
def disconnect(c: Container = Depends(get_container)):
    return c.db_service.disconnect()


@router.get("/status", response_model=ConnectionStatus)
def status(c: Container = Depends(get_container)):
    return c.db_service.status()


@router.get("/schema", response_model=SchemaInfo)
def schema(refresh: bool = False, c: Container = Depends(get_container)):
    if refresh:
        return c.db_service.refresh_schema()
    return c.db_service.schema()


@router.get("/tables", response_model=List[TableSummary])
def tables(c: Container = Depends(get_container)):
    return c.db_service.tables()
