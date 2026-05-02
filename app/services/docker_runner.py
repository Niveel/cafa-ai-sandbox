import base64
import io
import logging
import mimetypes
import re
import shutil
import tarfile
import time
import uuid
from pathlib import Path

import docker
import requests
from docker.errors import APIError, DockerException, ImageNotFound

from app.core.config import RuntimeDefinition, Settings
from app.models.schemas import ExecuteRequest, ExecuteResponse, OutputFile
from app.services.runtime_registry import RuntimeRecord
from app.services.storage import StoredFile, UploadStorage

logger = logging.getLogger(__name__)

OUTPUT_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".bmp",
    ".tiff",
    ".html",
    ".pdf",
}

RESERVED_INPUT_FILES = {"main.py", "__runner__.py", "stdin.txt"}

PYTHON_RUNNER = r"""
import os
import re
import runpy
import sys
import traceback
from pathlib import Path

WORK_DIR = Path("/sandbox/work")
OUTPUT_DIR = WORK_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
os.chdir(WORK_DIR)
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("CAFA_INPUT_DIR", str(WORK_DIR / "files"))
sys.path.insert(0, str(WORK_DIR))

stdin_path = WORK_DIR / "stdin.txt"
if stdin_path.exists():
    sys.stdin = stdin_path.open("r", encoding="utf-8", errors="replace")

namespace = {}
raised = None
try:
    namespace = runpy.run_path(str(WORK_DIR / "main.py"), run_name="__main__")
except BaseException as exc:
    raised = exc
finally:
    try:
        import matplotlib.pyplot as plt

        for number in plt.get_fignums():
            figure = plt.figure(number)
            figure.savefig(OUTPUT_DIR / f"matplotlib_figure_{number}.png", bbox_inches="tight")
    except Exception:
        traceback.print_exc(file=sys.stderr)

    try:
        from plotly.basedatatypes import BaseFigure

        seen = set()
        for name, value in namespace.items():
            if isinstance(value, BaseFigure) and id(value) not in seen:
                seen.add(id(value))
                safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "figure"
                value.write_html(OUTPUT_DIR / f"plotly_{safe_name}.html", include_plotlyjs="cdn")
    except Exception:
        traceback.print_exc(file=sys.stderr)

if raised is not None:
    raise raised
""".strip()


class DockerRuntimeManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = self._client()

    def ping(self) -> bool:
        return bool(self.client.ping())

    def install(self, language: str, version: str, definition: RuntimeDefinition | None) -> RuntimeRecord:
        image = definition.image if definition else self._image_name(language, version)
        build_context = Path(definition.dockerfile) if definition and definition.dockerfile else None
        if build_context is None:
            candidate = self.settings.runtime_build_root / language / version
            build_context = candidate if candidate.exists() else None

        if build_context and build_context.exists():
            logger.info("Building runtime image %s from %s", image, build_context)
            self.client.images.build(
                path=str(build_context.resolve()),
                tag=image,
                rm=True,
                forcerm=True,
                pull=True,
                labels={
                    "cafa.runtime.language": language,
                    "cafa.runtime.version": version,
                },
            )
        else:
            logger.info("Pulling runtime image %s", image)
            self.client.images.pull(image)

        packages = definition.packages if definition else []
        return RuntimeRecord(
            language=language,
            version=version,
            image=image,
            installed_packages=packages,
        )

    def image_available(self, image: str) -> bool:
        try:
            self.client.images.get(image)
            return True
        except ImageNotFound:
            return False

    def remove_image(self, image: str) -> None:
        try:
            self.client.images.remove(image=image, force=True, noprune=False)
        except ImageNotFound:
            logger.info("Runtime image %s was already absent", image)

    def close(self) -> None:
        self.client.close()

    def _client(self) -> docker.DockerClient:
        if self.settings.docker_host:
            return docker.DockerClient(base_url=self.settings.docker_host)
        return docker.from_env()

    @staticmethod
    def _image_name(language: str, version: str) -> str:
        safe_language = re.sub(r"[^a-z0-9_.-]+", "-", language.lower()).strip("-")
        safe_version = re.sub(r"[^A-Za-z0-9_.-]+", "-", version).strip("-")
        return f"cafa-runtime-{safe_language}:{safe_version}"


class DockerExecutor:
    def __init__(
        self,
        settings: Settings,
        docker_manager: DockerRuntimeManager,
        upload_storage: UploadStorage,
    ) -> None:
        self.settings = settings
        self.docker_manager = docker_manager
        self.upload_storage = upload_storage
        self.execution_root = settings.sandbox_execution_dir
        self.execution_root.mkdir(parents=True, exist_ok=True)

    def execute(self, request: ExecuteRequest, runtime: RuntimeRecord) -> ExecuteResponse:
        timeout = self._bounded_timeout(request.timeout)
        execution_id = str(uuid.uuid4())
        execution_dir = self.execution_root / execution_id
        execution_dir.mkdir(parents=True, exist_ok=False)

        try:
            self._prepare_execution_dir(execution_dir, request)
            initial_files = self._snapshot_files(execution_dir)
            return self._run_container(execution_dir, initial_files, runtime, timeout)
        finally:
            shutil.rmtree(execution_dir, ignore_errors=True)

    def _run_container(
        self,
        execution_dir: Path,
        initial_files: set[str],
        runtime: RuntimeRecord,
        timeout: int,
    ) -> ExecuteResponse:
        if runtime.language != "python":
            raise ValueError(f"execution command is not configured for language: {runtime.language}")

        container = None
        start = time.perf_counter()
        timed_out = False
        exit_code: int | None = None

        try:
            container = self.docker_manager.client.containers.create(
                image=runtime.image,
                command=["tail", "-f", "/dev/null"],
                environment={
                    "CAFA_INPUT_DIR": "/sandbox/work/files",
                    "HOME": "/tmp",
                    "MPLBACKEND": "Agg",
                    "PYTHONUNBUFFERED": "1",
                },
                network_disabled=self.settings.sandbox_network_disabled,
                mem_limit=self.settings.sandbox_memory_limit,
                nano_cpus=self.settings.sandbox_nano_cpus,
                pids_limit=128,
                read_only=False,
                tmpfs={
                    "/tmp": "rw,noexec,nosuid,size=64m",
                },
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                detach=True,
            )
            container.start()
            self._ensure_workspace_dir(container)
            self._copy_runner_into_container(container, execution_dir / "__runner__.py")
            result = container.exec_run(
                ["timeout", f"{timeout}s", "python", "-u", "/sandbox/work/__runner__.py"],
                stdout=True,
                stderr=True,
                workdir="/sandbox/work",
            )
            exit_code = int(result.exit_code)
            if exit_code == 124:
                timed_out = True
                exit_code = None
                logger.warning("Execution timed out after %ss; killing container %s", timeout, container.id)

            execution_time = time.perf_counter() - start
            stdout, stderr = self._read_exec_output(result.output)
            output_files = self._collect_output_files(container, initial_files)
            if timed_out:
                stderr = f"{stderr}\nExecution timed out after {timeout} seconds.".strip()

            return ExecuteResponse(
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                execution_time=round(execution_time, 4),
                timed_out=timed_out,
                output_files=output_files,
            )
        except ImageNotFound as exc:
            raise ValueError(f"runtime image not found: {runtime.image}") from exc
        except (APIError, DockerException) as exc:
            logger.exception("Docker execution failed")
            raise RuntimeError("Docker execution failed") from exc
        finally:
            if container is not None:
                try:
                    container.stop(timeout=1)
                except DockerException:
                    logger.exception("Failed to stop execution container")
                try:
                    container.remove(force=True)
                except DockerException:
                    logger.exception("Failed to remove execution container")

    def _prepare_execution_dir(self, execution_dir: Path, request: ExecuteRequest) -> None:
        execution_dir.chmod(0o777)
        (execution_dir / "main.py").write_text(request.code, encoding="utf-8")
        (execution_dir / "__runner__.py").write_text(request.code, encoding="utf-8")
        if request.stdin is not None:
            (execution_dir / "stdin.txt").write_text(request.stdin, encoding="utf-8")

        input_dir = execution_dir / "files"
        input_dir.mkdir(exist_ok=True)
        for file_id in request.files:
            stored = self.upload_storage.get(file_id)
            if stored is None:
                raise FileNotFoundError(f"uploaded file not found: {file_id}")
            self._copy_upload(stored, input_dir)
        input_dir.chmod(0o777)

    @staticmethod
    def _copy_upload(stored: StoredFile, input_dir: Path) -> None:
        target = input_dir / Path(stored.original_name).name
        if target.exists():
            target = input_dir / f"{stored.file_id}_{target.name}"
        shutil.copy2(stored.path, target)

    @staticmethod
    def _snapshot_files(root: Path) -> set[str]:
        return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}

    @staticmethod
    def _ensure_workspace_dir(container: docker.models.containers.Container) -> None:
        result = container.exec_run(["sh", "-c", "mkdir -p /sandbox/work && chmod 1777 /sandbox/work"], user="root")
        if result.exit_code != 0:
            raise RuntimeError("failed to create /sandbox/work in execution container")

    @staticmethod
    def _copy_runner_into_container(
        container: docker.models.containers.Container,
        runner_path: Path,
    ) -> None:
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            tar.add(runner_path, arcname="__runner__.py", recursive=False)
        archive.seek(0)
        container.put_archive("/sandbox/work", archive.getvalue())

    def _collect_output_files(
        self,
        container: docker.models.containers.Container,
        initial_files: set[str],
    ) -> list[OutputFile]:
        collected: list[OutputFile] = []
        archive_stream, _ = container.get_archive("/sandbox/work")
        archive = io.BytesIO(b"".join(archive_stream))
        archive.seek(0)

        with tarfile.open(fileobj=archive, mode="r:*") as tar:
            members = sorted(
                [member for member in tar.getmembers() if member.isfile()],
                key=lambda member: member.name,
            )
            for member in members:
                relative = self._normalize_archive_name(member.name)
                if not relative:
                    continue
                if relative in initial_files or Path(relative).name in RESERVED_INPUT_FILES:
                    continue
                if Path(relative).suffix.lower() not in OUTPUT_EXTENSIONS:
                    continue
                if member.size > self.settings.sandbox_max_output_file_bytes:
                    logger.warning("Skipping large output file %s (%s bytes)", relative, member.size)
                    continue

                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                content = base64.b64encode(extracted.read()).decode("ascii")
                mime_type = mimetypes.guess_type(relative)[0] or "application/octet-stream"
                collected.append(
                    OutputFile(
                        file_name=relative,
                        mime_type=mime_type,
                        size_bytes=member.size,
                        content_base64=content,
                    )
                )
                if len(collected) >= self.settings.sandbox_max_output_files:
                    break
        return collected

    @staticmethod
    def _normalize_archive_name(name: str) -> str:
        relative = name.replace("\\", "/").lstrip("./")
        for prefix in ("sandbox/work/", "work/"):
            if relative.startswith(prefix):
                relative = relative[len(prefix) :]
        if relative in {"sandbox/work", "work"}:
            return ""
        return relative

    @staticmethod
    def _read_exec_output(logs: bytes) -> tuple[str, str]:
        return logs.decode("utf-8", errors="replace"), ""

    def _bounded_timeout(self, timeout: int | None) -> int:
        requested = timeout or self.settings.sandbox_default_timeout_seconds
        return min(requested, self.settings.sandbox_max_timeout_seconds)
