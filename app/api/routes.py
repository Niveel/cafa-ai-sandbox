import logging

from docker.errors import DockerException
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile, status

from app.models.schemas import (
    ExecuteRequest,
    ExecuteResponse,
    HealthResponse,
    RuntimeDeleteResponse,
    RuntimeInfo,
    RuntimeInstallRequest,
    RuntimeListResponse,
    UploadResponse,
)
from app.services.docker_runner import DockerExecutor, DockerRuntimeManager
from app.services.runtime_registry import RuntimeRegistry
from app.services.storage import UploadStorage

logger = logging.getLogger(__name__)
router = APIRouter()


def runtime_registry(request: Request) -> RuntimeRegistry:
    return request.app.state.runtime_registry


def docker_manager(request: Request) -> DockerRuntimeManager:
    return request.app.state.docker_manager


def executor(request: Request) -> DockerExecutor:
    return request.app.state.executor


def upload_storage(request: Request) -> UploadStorage:
    return request.app.state.upload_storage


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health(request: Request) -> HealthResponse:
    registry = runtime_registry(request)
    docker = docker_manager(request)

    redis_status = "connected"
    docker_status = "connected"

    try:
        registry.ping()
    except Exception:
        logger.exception("Redis health check failed")
        redis_status = "unavailable"

    try:
        docker.ping()
    except Exception:
        logger.exception("Docker health check failed")
        docker_status = "unavailable"

    status_value = "healthy" if redis_status == docker_status == "connected" else "degraded"
    return HealthResponse(status=status_value, docker=docker_status, redis=redis_status)


@router.get("/runtimes", response_model=RuntimeListResponse, tags=["runtimes"])
def list_runtimes(request: Request) -> RuntimeListResponse:
    records = runtime_registry(request).list()
    docker = docker_manager(request)
    runtimes: list[RuntimeInfo] = []
    for record in records:
        info = record.to_info()
        try:
            info.status = "installed" if docker.image_available(record.image) else "image_missing"
        except DockerException:
            info.status = "docker_unavailable"
        runtimes.append(info)
    return RuntimeListResponse(runtimes=runtimes)


@router.post(
    "/runtimes/install",
    response_model=RuntimeInfo,
    status_code=status.HTTP_201_CREATED,
    tags=["runtimes"],
)
def install_runtime(payload: RuntimeInstallRequest, request: Request) -> RuntimeInfo:
    registry = runtime_registry(request)
    docker = docker_manager(request)
    definition = registry.definition_for(payload.language, payload.version)

    try:
        record = docker.install(payload.language, payload.version, definition)
    except DockerException as exc:
        logger.exception("Runtime installation failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"failed to install runtime {payload.language}:{payload.version}",
        ) from exc

    registry.upsert(record)
    return record.to_info()


@router.delete("/runtimes/{language}", response_model=RuntimeDeleteResponse, tags=["runtimes"])
def delete_runtime(
    language: str,
    request: Request,
    version: str | None = Query(default=None),
) -> RuntimeDeleteResponse:
    registry = runtime_registry(request)
    docker = docker_manager(request)
    removed = registry.remove(language, version)
    if not removed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="runtime not found")

    for record in removed:
        try:
            docker.remove_image(record.image)
        except DockerException:
            logger.exception("Failed to remove runtime image %s", record.image)

    return RuntimeDeleteResponse(removed=[record.to_info() for record in removed])


@router.post("/upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED, tags=["files"])
async def upload_file(request: Request, file: UploadFile = File(...)) -> UploadResponse:
    try:
        stored = await upload_storage(request).save(file)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return UploadResponse(
        file_id=stored.file_id,
        file_name=stored.original_name,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
    )


@router.post("/execute", response_model=ExecuteResponse, tags=["execution"])
def execute(payload: ExecuteRequest, request: Request) -> ExecuteResponse:
    registry = runtime_registry(request)
    docker = docker_manager(request)
    runtime = registry.get(payload.language, payload.version)
    if runtime is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="runtime not installed")

    try:
        image_available = docker.image_available(runtime.image)
    except DockerException as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Docker is unavailable",
        ) from exc

    if not image_available:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="runtime image is not available; install it with POST /runtimes/install",
        )

    try:
        return executor(request).execute(payload, runtime)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
