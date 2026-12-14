"""Pydantic models for database connection and schema discovery."""
from __future__ import annotations

import re
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, SecretStr, field_validator

_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")


class ConnectionRequest(BaseModel):
    host: str = Field(default="localhost", description="MySQL hostname or IP")
    port: int = Field(default=3306, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(default=SecretStr(""))
    database: str = Field(min_length=1, max_length=64)
    connect_timeout: Optional[int] = Field(default=None, ge=1, le=120)
    write_username: Optional[str] = Field(default=None, max_length=64)
    write_password: Optional[SecretStr] = None

    @field_validator("host")
    @classmethod
    def _host_ok(cls, v: str) -> str:
        v = v.strip()
        if not _HOST_RE.match(v):
            raise ValueError("host contains invalid characters")
        return v

    @field_validator("database")
    @classmethod
    def _db_ok(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^[A-Za-z0-9_$-]+$", v):
            raise ValueError("database name may contain letters, digits, '_', '$' and '-' only")
        return v


class ConnectionTestResponse(BaseModel):
    success: bool
    message: str
    server_version: Optional[str] = None
    latency_ms: Optional[float] = None
    warnings: List[str] = []


class IndexingSummary(BaseModel):
    status: str  # "indexed" | "unchanged" | "failed" | "skipped"
    documents_added: int = 0
    documents_removed: int = 0
    documents_total: int = 0
    error: Optional[str] = None


class ConnectionStatus(BaseModel):
    connected: bool
    host: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    database: Optional[str] = None
    server_version: Optional[str] = None
    connected_at: Optional[datetime] = None
    table_count: int = 0
    indexed_documents: int = 0
    role: str = "readonly"
    has_write_account: bool = False
    write_username: Optional[str] = None
    warnings: List[str] = []
    write_warnings: List[str] = []
    indexing: Optional[IndexingSummary] = None


class WriteConnectionRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(default=SecretStr(""))


class RoleUpdateRequest(BaseModel):
    role: str = Field(pattern=r"^(readonly|editor|admin)$")


class ColumnInfo(BaseModel):
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    default: Optional[str] = None
    comment: Optional[str] = None
    sample_values: List[str] = []


class ForeignKeyInfo(BaseModel):
    name: Optional[str] = None
    columns: List[str]
    referred_table: str
    referred_columns: List[str]


class IndexInfo(BaseModel):
    name: Optional[str] = None
    columns: List[str]
    unique: bool = False


class TableInfo(BaseModel):
    name: str
    columns: List[ColumnInfo]
    primary_key: List[str] = []
    foreign_keys: List[ForeignKeyInfo] = []
    indexes: List[IndexInfo] = []


class RelationshipInfo(BaseModel):
    from_table: str
    from_columns: List[str]
    to_table: str
    to_columns: List[str]

    def describe(self) -> str:
        left = ", ".join(f"{self.from_table}.{c}" for c in self.from_columns)
        right = ", ".join(f"{self.to_table}.{c}" for c in self.to_columns)
        return f"{left} -> {right}"


class SchemaInfo(BaseModel):
    database: str
    tables: List[TableInfo]
    relationships: List[RelationshipInfo] = []
    fingerprint: str = ""

    def table_names(self) -> List[str]:
        return [t.name for t in self.tables]

    def get_table(self, name: str) -> Optional[TableInfo]:
        lowered = name.lower()
        for t in self.tables:
            if t.name.lower() == lowered:
                return t
        return None


class TableSummary(BaseModel):
    name: str
    column_count: int
    primary_key: List[str]
    foreign_key_count: int
