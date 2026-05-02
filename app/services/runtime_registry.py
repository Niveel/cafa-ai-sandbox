import json
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Union

import redis

from app.core.config import RuntimeDefinition, Settings
from app.models.schemas import RuntimeInfo

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimeRecord:
    language: str
    version: str
    image: str
    installed_packages: List[str]
    status: str = "installed"

    @property
    def key(self) -> str:
        return f"{self.language}:{self.version}"

    def to_info(self) -> RuntimeInfo:
        return RuntimeInfo(
            name=self.language,
            version=self.version,
            installed_packages=self.installed_packages,
            image=self.image,
            status=self.status,
        )


class RuntimeRegistry:
    def __init__(self, redis_client: redis.Redis, settings: Settings) -> None:
        self.redis = redis_client
        self.settings = settings
        self.index_key = "cafa:runtimes"

    def ping(self) -> bool:
        return bool(self.redis.ping())

    def seed_builtin_runtimes(self) -> None:
        for definition in self.settings.builtin_runtimes.values():
            existing = self.get(definition.language, definition.version)
            if existing is None:
                logger.info("Seeding runtime registry entry for %s:%s", definition.language, definition.version)
                self.upsert(
                    RuntimeRecord(
                        language=definition.language,
                        version=definition.version,
                        image=definition.image,
                        installed_packages=definition.packages,
                    )
                )

    def list(self) -> List[RuntimeRecord]:
        keys = sorted(self.redis.smembers(self.index_key))
        records: List[RuntimeRecord] = []
        for key in keys:
            raw = self.redis.hgetall(self._runtime_key(key))
            if raw:
                records.append(self._decode(raw))
        return records

    def get(self, language: str, version: Optional[str] = None) -> Optional[RuntimeRecord]:
        normalized_language = language.strip().lower()
        if version:
            raw = self.redis.hgetall(self._runtime_key(f"{normalized_language}:{version}"))
            return self._decode(raw) if raw else None

        candidates = [record for record in self.list() if record.language == normalized_language]
        if not candidates:
            return None
        return sorted(candidates, key=lambda record: record.version, reverse=True)[0]

    def upsert(self, record: RuntimeRecord) -> RuntimeRecord:
        self.redis.hset(
            self._runtime_key(record.key),
            mapping={
                "language": record.language,
                "version": record.version,
                "image": record.image,
                "installed_packages": json.dumps(record.installed_packages),
                "status": record.status,
            },
        )
        self.redis.sadd(self.index_key, record.key)
        return record

    def remove(self, language: str, version: Optional[str] = None) -> List[RuntimeRecord]:
        normalized_language = language.strip().lower()
        records = [
            record
            for record in self.list()
            if record.language == normalized_language and (version is None or record.version == version)
        ]
        for record in records:
            self.redis.delete(self._runtime_key(record.key))
            self.redis.srem(self.index_key, record.key)
        return records

    def definition_for(self, language: str, version: str) -> Optional[RuntimeDefinition]:
        definition = self.settings.builtin_runtimes.get(language.strip().lower())
        if definition and definition.version == version:
            return definition
        return None

    @staticmethod
    def _runtime_key(key: str) -> str:
        return f"cafa:runtime:{key}"

    @staticmethod
    def _decode(raw: Dict[str, str]) -> RuntimeRecord:
        return RuntimeRecord(
            language=raw["language"],
            version=raw["version"],
            image=raw["image"],
            installed_packages=json.loads(raw.get("installed_packages", "[]")),
            status=raw.get("status", "installed"),
        )
