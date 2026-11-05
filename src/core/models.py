"""Data models and enumerations for Vindex."""

from __future__ import annotations
import json
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


class EngineType(str, Enum):
    RSYNC = "rsync"
    BORG = "borg"


class BackupState(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    ERROR = "ERROR"


class SnapshotStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class BackupProgress:
    percentage: float = 0.0
    current_file: str = ""
    speed: str = ""
    eta: str = ""
    bytes_transferred: int = 0
    files_transferred: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Profile:
    id: str
    name: str
    engine: EngineType = EngineType.RSYNC
    source_paths: List[str] = field(default_factory=list)
    exclude_patterns: List[str] = field(default_factory=list)
    destination_path: str = ""
    include_hidden: bool = True
    options: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["engine"] = self.engine.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Profile:
        engine = EngineType(data.get("engine", "rsync"))
        return cls(
            id=data["id"],
            name=data["name"],
            engine=engine,
            source_paths=list(data.get("source_paths", [])),
            exclude_patterns=list(data.get("exclude_patterns", [])),
            destination_path=data.get("destination_path", ""),
            include_hidden=bool(data.get("include_hidden", True)),
            options=dict(data.get("options", {})),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_json(cls, json_str: str) -> Profile:
        return cls.from_dict(json.loads(json_str))


@dataclass
class Snapshot:
    id: str
    profile_id: str
    engine: EngineType
    timestamp: str
    status: SnapshotStatus
    total_files: int = 0
    total_bytes: int = 0
    duration_seconds: int = 0
    snapshot_ref: str = ""
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["engine"] = self.engine.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Snapshot:
        return cls(
            id=data["id"],
            profile_id=data["profile_id"],
            engine=EngineType(data["engine"]),
            timestamp=data["timestamp"],
            status=SnapshotStatus(data["status"]),
            total_files=int(data.get("total_files", 0)),
            total_bytes=int(data.get("total_bytes", 0)),
            duration_seconds=int(data.get("duration_seconds", 0)),
            snapshot_ref=data.get("snapshot_ref", ""),
            error_message=data.get("error_message"),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_json(cls, json_str: str) -> Snapshot:
        return cls.from_dict(json.loads(json_str))

