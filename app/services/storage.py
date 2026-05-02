import json
import logging
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

import redis
from fastapi import UploadFile

from app.core.config import Settings

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {
    ".csv",
    ".xls",
    ".xlsx",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".txt",
    ".json",
    ".md",
}


@dataclass(frozen=True)
class StoredFile:
    file_id: str
    original_name: str
    content_type: str
    size_bytes: int
    path: Path


class UploadStorage:
    def __init__(self, redis_client: redis.Redis, settings: Settings) -> None:
        self.redis = redis_client
        self.settings = settings
        self.upload_dir = settings.sandbox_upload_dir
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    async def save(self, upload: UploadFile) -> StoredFile:
        original_name = Path(upload.filename or "upload").name
        extension = Path(original_name).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise ValueError(f"unsupported file type: {extension or 'unknown'}")

        file_id = str(uuid.uuid4())
        target_dir = self.upload_dir / file_id
        target_dir.mkdir(parents=True, exist_ok=False)
        target_path = target_dir / original_name

        size = 0
        try:
            with target_path.open("wb") as destination:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > self.settings.sandbox_max_upload_bytes:
                        raise ValueError("uploaded file exceeds configured size limit")
                    destination.write(chunk)
        except Exception:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise

        stored = StoredFile(
            file_id=file_id,
            original_name=original_name,
            content_type=upload.content_type or "application/octet-stream",
            size_bytes=size,
            path=target_path,
        )
        self.redis.set(self._key(file_id), json.dumps(self._encode(stored)), ex=24 * 60 * 60)
        logger.info("Stored upload %s as %s", original_name, file_id)
        return stored

    def get(self, file_id: str) -> StoredFile | None:
        raw = self.redis.get(self._key(file_id))
        if raw is None:
            return None
        data = json.loads(raw)
        path = Path(data["path"])
        if not path.exists():
            return None
        return StoredFile(
            file_id=data["file_id"],
            original_name=data["original_name"],
            content_type=data["content_type"],
            size_bytes=data["size_bytes"],
            path=path,
        )

    @staticmethod
    def _key(file_id: str) -> str:
        return f"cafa:upload:{file_id}"

    @staticmethod
    def _encode(stored: StoredFile) -> dict[str, str | int]:
        return {
            "file_id": stored.file_id,
            "original_name": stored.original_name,
            "content_type": stored.content_type,
            "size_bytes": stored.size_bytes,
            "path": str(stored.path),
        }
