import logging
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.services.docker_runner import DockerExecutor, DockerRuntimeManager
from app.services.runtime_registry import RuntimeRegistry
from app.services.storage import UploadStorage

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.sandbox_upload_dir.mkdir(parents=True, exist_ok=True)
    settings.sandbox_execution_dir.mkdir(parents=True, exist_ok=True)

    redis_client = redis.from_url(settings.redis_url, decode_responses=True)
    registry = RuntimeRegistry(redis_client, settings)
    docker_manager = DockerRuntimeManager(settings)
    upload_storage = UploadStorage(redis_client, settings)
    executor = DockerExecutor(settings, docker_manager, upload_storage)

    app.state.redis = redis_client
    app.state.runtime_registry = registry
    app.state.docker_manager = docker_manager
    app.state.upload_storage = upload_storage
    app.state.executor = executor

    try:
        registry.seed_builtin_runtimes()
    except Exception:
        logger.exception("Failed to seed built-in runtimes")

    yield

    docker_manager.close()
    redis_client.close()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="A Docker-isolated code execution sandbox API for AI and data workflows.",
    lifespan=lifespan,
)
app.include_router(router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled application error")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "internal server error"},
    )
