from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PYTHON_311_PACKAGES = [
    "numpy",
    "pandas",
    "matplotlib",
    "seaborn",
    "scipy",
    "scikit-learn",
    "pillow",
    "requests",
    "beautifulsoup4",
    "openpyxl",
    "xlrd",
    "reportlab",
    "fpdf2",
    "sympy",
    "plotly",
    "nltk",
    "textblob",
    "cryptography",
    "qrcode",
    "python-docx",
    "tabulate",
    "rich",
    "networkx",
    "pdfplumber",
]


class RuntimeDefinition(BaseModel):
    language: str
    version: str
    image: str
    packages: list[str] = Field(default_factory=list)
    dockerfile: str | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "cafa-ai-sandbox"
    environment: str = "development"
    log_level: str = "INFO"

    redis_url: str = "redis://localhost:6379/0"
    docker_host: str | None = None

    sandbox_upload_dir: Path = Path("./data/uploads")
    sandbox_execution_dir: Path = Path("./data/executions")
    sandbox_network_disabled: bool = True
    sandbox_memory_limit: str = "512m"
    sandbox_nano_cpus: int = 1_000_000_000
    sandbox_workdir_tmpfs_size: str = "128m"
    sandbox_default_timeout_seconds: int = 10
    sandbox_max_timeout_seconds: int = 30
    sandbox_max_upload_bytes: int = 50 * 1024 * 1024
    sandbox_max_output_file_bytes: int = 10 * 1024 * 1024
    sandbox_max_output_files: int = 10

    runtime_build_root: Path = Path("./runtimes")

    @field_validator("sandbox_default_timeout_seconds", "sandbox_max_timeout_seconds")
    @classmethod
    def timeout_must_be_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("timeouts must be positive")
        return value

    @property
    def builtin_runtimes(self) -> dict[str, RuntimeDefinition]:
        return {
            "python": RuntimeDefinition(
                language="python",
                version="3.11",
                image="cafa-runtime-python:3.11",
                packages=PYTHON_311_PACKAGES,
                dockerfile=str(self.runtime_build_root / "python" / "3.11"),
            )
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
