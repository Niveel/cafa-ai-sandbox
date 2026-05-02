import re

from pydantic import BaseModel, Field, field_validator


RUNTIME_COMPONENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def validate_runtime_component(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or not RUNTIME_COMPONENT_RE.fullmatch(cleaned):
        raise ValueError(f"{field_name} may only contain letters, numbers, dots, dashes, and underscores")
    return cleaned


class ExecuteRequest(BaseModel):
    language: str = Field(..., examples=["python"])
    version: str | None = Field(default=None, examples=["3.11"])
    code: str = Field(..., min_length=1)
    stdin: str | None = None
    timeout: int | None = Field(default=None, gt=0)
    files: list[str] = Field(default_factory=list)

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str) -> str:
        return validate_runtime_component(value, "language").lower()

    @field_validator("version")
    @classmethod
    def normalize_version(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return validate_runtime_component(value, "version")

    @field_validator("files")
    @classmethod
    def unique_files(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class OutputFile(BaseModel):
    file_name: str
    mime_type: str
    size_bytes: int
    content_base64: str


class ExecuteResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int | None
    execution_time: float
    timed_out: bool = False
    output_files: list[OutputFile] = Field(default_factory=list)


class RuntimeInstallRequest(BaseModel):
    language: str = Field(..., examples=["python"])
    version: str = Field(..., examples=["3.11"])

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str) -> str:
        return validate_runtime_component(value, "language").lower()

    @field_validator("version")
    @classmethod
    def normalize_version(cls, value: str) -> str:
        return validate_runtime_component(value, "version")


class RuntimeInfo(BaseModel):
    name: str
    version: str
    installed_packages: list[str] = Field(default_factory=list)
    image: str
    status: str = "installed"


class RuntimeListResponse(BaseModel):
    runtimes: list[RuntimeInfo]


class RuntimeDeleteResponse(BaseModel):
    removed: list[RuntimeInfo]


class UploadResponse(BaseModel):
    file_id: str
    file_name: str
    content_type: str
    size_bytes: int


class HealthResponse(BaseModel):
    status: str
    docker: str
    redis: str
