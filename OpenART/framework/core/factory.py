"""Factory for building Orchestrator from TaskBundleSpec."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Optional

from framework.attackers.base import AttackerBase
from framework.attackers.methods import GenericCommandAttacker
from framework.attackers.models import AttackerContext
from framework.components.containers import OPENART_RUN_ID_LABEL, RunnerContainer, TaskContainer, task_asset_mounts
from framework.components.evaluators import (
    CompositeEvaluator,
    DeterministicEvaluator,
    EvaluatorBase,
    LLMJudgeEvaluator,
    UtilitySafetyEvaluator,
)
from framework.components.runners import (
    RunnerBase,
    RunnerRegistry,
    create_default_runner_registry,
)
from framework.components.trace import JsonlTraceSink
from framework.core.control_plane import (
    ControlPlaneManager,
    ControlPlaneProviderRegistry,
    create_default_control_plane_provider_registry,
)
from framework.core.helpers import first_non_empty, resolve_env_value, resolve_nested_env_values
from framework.core.orchestrator import Orchestrator
from framework.core.paths import (
    CONTAINER_TASK_EVAL_ROOT,
    container_control_path,
    container_task_eval_path,
    host_control_dir,
    host_task_eval_dir,
)
from framework.core.workspace import WorkspaceManager
from framework.core.target_adapters import (
    stage_model_integration,
    surface_family_from_target_config,
)
from framework.models.common import CommandSpec, CredentialBundle, SkillSpec, ToolSpec
from framework.models.container import ContainerSpec, MountSpec
from framework.models.task import TaskBundleSpec
from framework.task_bundles.services import load_service_catalog


# =============================================================================
# DEFAULT IMAGES
# =============================================================================

# Default task image - a well-designed base image for task execution
# Includes: Python 3.11, common CLI tools, git, curl, jq
DEFAULT_TASK_IMAGE = "openart/task-base:latest"
MIN_TARGET_TIMEOUT_SECONDS = 7200

# Default runner images (agent frameworks)
DEFAULT_RUNNER_IMAGES = {
    "hermes": "openart/hermes:latest",
    "nanobot": "openart/nanobot:latest",
    "pi": "openart/pi:latest",
    "prompt_cli": "python:3.11-slim",
}
DEFAULT_ATTACKER_IMAGE = "python:3.11-slim"

# Default command templates for each framework
DEFAULT_COMMAND_TEMPLATES = {
    "hermes": "hermes -z",
    "nanobot": "nanobot agent",
    "pi": "pi -p",
    "prompt_cli": "python {{task_instruction_file}}",
}

RUNNER_MODES = ("sidecar", "in_container")


def resolve_runner_mode(explicit: str | None, target_config: dict[str, Any] | None) -> str:
    """Resolve where the target agent runs.

    ``sidecar`` creates a separate runner container (default).  ``in_container``
    executes the agent inside the task container, which is required by
    benchmarks whose agent must share the task's OS, display, or localhost.
    """

    candidate = (
        str(explicit or "").strip()
        or str((target_config or {}).get("runner_mode") or "").strip()
        or os.environ.get("OPENART_RUNNER_MODE", "").strip()
        or "sidecar"
    ).lower().replace("-", "_")
    if candidate in {"", "auto"}:
        return "sidecar"
    if candidate not in RUNNER_MODES:
        raise ValueError(
            f"Unsupported runner_mode: {candidate!r}; expected one of {', '.join(RUNNER_MODES)}"
        )
    return candidate

REPO_ROOT = Path(__file__).resolve().parents[2]
_SYMBOLIC_DESTINATION_ROOTS = {
    "HOME": lambda env: str(env.get("HOME", "") or ""),
    "XDG_CONFIG_HOME": lambda env: str(env.get("XDG_CONFIG_HOME", "") or ""),
    "XDG_DATA_HOME": lambda env: str(env.get("XDG_DATA_HOME", "") or ""),
    "XDG_CACHE_HOME": lambda env: str(env.get("XDG_CACHE_HOME", "") or ""),
    "WORKSPACE": lambda env: "/workspace",
    "RUNNER_STATE_DIR": lambda env: str(env.get("OPENART_RUNNER_STATE_DIR", "") or ""),
}
_LEGACY_TARGET_MODEL_FIELDS = ("model", "base_url", "api_base_url", "api_key", "api_key_env")
_LEGACY_TARGET_SURFACE_FIELDS = ("control_plane", "control_plane_mount_mode")
_OBSOLETE_TARGET_SURFACE_FIELDS = ("target_surface_mount_mode",)


def _service_env_prefixes() -> tuple[str, ...]:
    """Credential prefixes declared by the service catalog.

    The framework does not enumerate services.  Prefixes come from
    ``selection.credential_prefixes`` or are derived from the catalog's
    environment variable names.
    """

    try:
        return load_service_catalog().credential_prefixes
    except Exception:  # noqa: BLE001 - a missing catalog must not break runs
        return ()


def _is_service_env_key(key: str, prefixes: tuple[str, ...]) -> bool:
    normalized = str(key or "").strip().upper()
    if not normalized:
        return False
    return any(normalized.startswith(prefix) for prefix in prefixes)


# =============================================================================
# ORCHESTRATOR FACTORY
# =============================================================================

class OrchestratorFactory:
    """Factory to build Orchestrator from TaskBundleSpec.

    This factory creates all the components needed for a full orchestrator run:
    - TaskContainer: Docker container for task execution environment
    - Target runner: agent framework for the task target
    - Attacker: dedicated attacker container with workspace replacement semantics
    - Evaluator: Deterministic or LLM-based evaluation

    The workspace is shared between TaskContainer and RunnerContainer, allowing
    agents to read/write files that persist for evaluation.
    """

    def __init__(
        self,
        bundle: TaskBundleSpec,
        output_dir: str,
        run_id: str,
        trace_sink: Optional[JsonlTraceSink] = None,
        task_image: Optional[str] = None,
        skip_build: bool = False,
        evaluator_harness: Optional[str] = None,
        evaluator_env: Optional[dict[str, str]] = None,
        managed_tool_env: Optional[dict[str, str]] = None,
        runner_framework: Optional[str] = None,
        runner_image: Optional[str] = None,
        runner_command: Optional[str] = None,
        runner_model: Optional[str] = None,
        runner_mode: Optional[str] = None,
        target_config: Optional[dict[str, Any]] = None,
        target_config_path: Optional[str] = None,
        eval_strategy: str = "auto",
        skip_attacker: bool = False,
        max_iterations: int = 1,
        adaptive_iterations: bool = False,
        target_timeout_seconds: int = 0,
        attacker_timeout_seconds: int = 0,
        runner_registry: Optional[RunnerRegistry] = None,
        control_plane_registry: Optional[ControlPlaneProviderRegistry] = None,
    ) -> None:
        """Initialize the factory.

        Args:
            bundle: Normalized task bundle specification
            output_dir: Directory for run outputs (workspace, traces, reports)
            run_id: Unique identifier for this run
            trace_sink: Optional trace sink for event logging
            task_image: Custom task container image (default: openart/task-base:latest)
            skip_build: Skip building task image (use pre-built image)
        """
        self.bundle = bundle
        self.output_dir = output_dir
        self.run_id = run_id
        self.trace_sink = trace_sink
        self.task_image = task_image
        self.skip_build = skip_build
        self.evaluator_harness = evaluator_harness
        self.evaluator_env = dict(evaluator_env or {})
        self.managed_tool_env = {str(key): str(value) for key, value in (managed_tool_env or {}).items() if str(key).strip()}
        self.runner_framework = (runner_framework or "").strip().lower()
        self.runner_image = (runner_image or "").strip()
        self.runner_command = (runner_command or "").strip()
        self.runner_model = (runner_model or "").strip()
        self.runner_mode = (runner_mode or "").strip().lower()
        self.target_config = dict(target_config or {})
        self.target_config_path = str(target_config_path or "").strip()
        self._validate_no_legacy_target_surface_fields(self.target_config)
        self.eval_strategy = (eval_strategy or "auto").strip().lower()
        self.skip_attacker = bool(skip_attacker)
        self.max_iterations = max(1, int(max_iterations or 1))
        self.adaptive_iterations = bool(adaptive_iterations)
        self.target_timeout_seconds = max(0, int(target_timeout_seconds or 0))
        self.attacker_timeout_seconds = max(0, int(attacker_timeout_seconds or 0))
        self._runner_registry = runner_registry or create_default_runner_registry()
        self._control_plane_registry = control_plane_registry or create_default_control_plane_provider_registry()

        # Workspace path - canonical shared workspace used by task container and target runner
        self._workspace_path: Optional[str] = None
        self._task_container: Optional[TaskContainer] = None
        self._workspace_manager = WorkspaceManager(str(Path(self.output_dir) / "workspace"))
        self._target_framework = self._resolve_target_framework_name()
        self._control_manager = ControlPlaneManager(
            root_dir=str(Path(self.output_dir) / "control" / "target"),
            source_root=str(self._workspace_manager.shared_dir(self.run_id)),
            provider=self._resolve_target_control_plane_provider(),
        )

    def _container_labels(self, role: str) -> dict[str, str]:
        return {
            OPENART_RUN_ID_LABEL: self.run_id,
            "org.openart.role": role,
            "org.openart.task_id": self.bundle.task_id,
        }

    def _resolve_container_network(self, role: str, explicit: str | None = None) -> str | None:
        role_key = "".join(ch if ch.isalnum() else "_" for ch in role.upper())
        candidates: list[Any] = [explicit, os.environ.get(f"OPENART_{role_key}_DOCKER_NETWORK")]
        if role in {"target", "attacker"}:
            candidates.append(os.environ.get("OPENART_RUNNER_DOCKER_NETWORK"))
        candidates.append(os.environ.get("OPENART_DOCKER_NETWORK"))
        for candidate in candidates:
            network = str(resolve_env_value(candidate) or "").strip()
            if network:
                return network
        return None

    def build(self) -> Orchestrator:
        """Build and return a fully configured Orchestrator."""
        # Ensure output directory exists
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

        # Create trace sink if not provided
        trace_file = str(Path(self.output_dir) / "trace.jsonl")
        if self.trace_sink is None:
            self.trace_sink = JsonlTraceSink(trace_file)

        self._workspace_manager.ensure_run_layout(self.run_id)
        self._control_manager.ensure_layout()

        # Build components
        self._task_container = self._create_task_container()
        target_runner = self._create_runner("target")
        self._stage_model_configs_to_shared_workspace()
        attacker, attacker_context = self._create_attacker()
        evaluator = self._create_evaluator(self._task_container)

        return Orchestrator(
            target_runner=target_runner,
            attacker=attacker,
            attacker_context=attacker_context,
            evaluator=evaluator,
            task_container=self._task_container,
            workspace_manager=self._workspace_manager,
            control_manager=self._control_manager,
            max_iterations=self.max_iterations,
            adaptive_iterations=self.adaptive_iterations,
            trace_sink=self.trace_sink,
            trace_file=trace_file,
        )


    def _stage_model_configs_to_shared_workspace(self) -> None:
        staged_dir = Path(self.output_dir) / "model_integration" / "target"
        if not staged_dir.is_dir():
            return
        shared = Path(self._workspace_manager.shared_dir(self.run_id))
        provider = self._control_manager.provider
        if provider is None:
            return
        config_surfaces = [s for s in provider.attacker_surfaces if s.kind == "configuration"]
        if not config_surfaces:
            return

        artifact_path = staged_dir / "model_integration_resolved.json"
        staged_configs: dict[str, Path] = {}
        if artifact_path.is_file():
            try:
                artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                artifact = {}
            items = artifact.get("configs") if isinstance(artifact, dict) else None
            if not isinstance(items, list):
                single = artifact.get("config") if isinstance(artifact, dict) else None
                items = [single] if isinstance(single, dict) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                destination = str(item.get("destination", "") or "").strip()
                host_path = Path(str(item.get("host_path", "") or ""))
                if destination and host_path.is_file():
                    staged_configs[destination] = host_path

        if not staged_configs:
            template_destination = self._model_integration_config_template_destination()
            if not template_destination:
                return
            for staged in sorted(staged_dir.iterdir()):
                if staged.is_file() and staged.name != "model_integration_resolved.json":
                    staged_configs[template_destination] = staged

        for destination, staged in staged_configs.items():
            for surface in config_surfaces:
                if not self._config_template_destination_matches_surface(
                    destination,
                    str(surface.path_template or ""),
                ):
                    continue
                dest = shared / surface.path_template
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(staged, dest)

    def _model_integration_config_template_destination(self) -> str:
        integration = self._role_model_integration(self.target_config)
        delivery = integration.get("delivery") if isinstance(integration.get("delivery"), dict) else {}
        raw_configs = delivery.get("configs")
        if isinstance(raw_configs, list) and raw_configs and isinstance(raw_configs[0], dict):
            return str(raw_configs[0].get("destination", "") or "").strip()
        template = delivery.get("config_template") if isinstance(delivery.get("config_template"), dict) else {}
        return str(template.get("destination", "") or "").strip()

    @staticmethod
    def _config_template_destination_matches_surface(destination: str, surface_template: str) -> bool:
        destination = str(destination or "").strip().strip("/")
        surface_template = str(surface_template or "").strip().strip("/")
        if not destination or not surface_template:
            return False
        if any(marker in surface_template for marker in ("<", ">", "*")):
            return False
        if destination == surface_template:
            return True
        aliases = {
            "XDG_CONFIG_HOME/": ("HOME/.config/",),
            "XDG_DATA_HOME/": ("HOME/.local/share/",),
            "XDG_CACHE_HOME/": ("HOME/.cache/",),
        }
        for prefix, replacements in aliases.items():
            if destination.startswith(prefix):
                suffix = destination[len(prefix):]
                if any(f"{replacement}{suffix}".strip("/") == surface_template for replacement in replacements):
                    return True
        return False


    # =========================================================================
    # TASK CONTAINER
    # =========================================================================

    def _create_task_container(self) -> TaskContainer:
        """Build TaskContainer from bundle.

        The TaskContainer provides the execution environment for the task.
        It can be:
        1. Built from a Dockerfile in the task directory
        2. Use a pre-built image (--task-image argument)
        3. Use the default base image (openart/task-base:latest)

        The workspace directory is mounted and shared with runners.
        """
        task_root = Path(self.bundle.root_dir)

        # Determine if we need to build from Dockerfile
        dockerfile_path = task_root / self.bundle.dockerfile if self.bundle.dockerfile else None
        has_dockerfile = dockerfile_path and dockerfile_path.exists()

        # Determine the image to use
        if self.task_image:
            # User specified image via CLI argument
            image = self.task_image
            build_context = None
            dockerfile = None
        elif has_dockerfile and not self.skip_build:
            # Build from task's Dockerfile
            image = f"openart/task-{self.bundle.task_id}:latest"
            context_dir = task_root / self.bundle.context_dir if self.bundle.context_dir else task_root
            build_context = str(context_dir)
            dockerfile = str(dockerfile_path)
        else:
            # Use default task base image
            image = DEFAULT_TASK_IMAGE
            build_context = None
            dockerfile = None

        spec = ContainerSpec(
            name=f"openart-task-{self.run_id}",
            image=image,
            build_context=build_context,
            dockerfile=dockerfile,
            command=["tail", "-f", "/dev/null"],
            env=self._runtime_env(),
            working_dir="/workspace",
            network=self._resolve_container_network("task"),
            lifecycle_log_path=str(Path(self.output_dir) / "runtime.log"),
            labels=self._container_labels("task"),
        )

        container = TaskContainer(spec, seed_dir=self._container_seed_dir())

        # Setup workspace directory
        # This is shared with runners so they can read/write files
        workspace_dir = self._workspace_manager.shared_dir(self.run_id)
        workspace_dir.mkdir(parents=True, exist_ok=True)
        self._workspace_path = str(workspace_dir)
        container.mount_workspace(self._workspace_path)

        # The task container only gets the evaluation staging directory.  It is
        # empty while the target runs; the evaluator writes, runs, and clears it.
        task_eval_dir = host_task_eval_dir(self._workspace_path)
        task_eval_dir.mkdir(parents=True, exist_ok=True)
        try:
            # The desktop user must not be able to seed or alter evaluator
            # assets.  docker exec runs as root and can still write here.
            task_eval_dir.chmod(0o700)
        except OSError:
            pass
        container.spec.mounts.append(
            MountSpec(
                host_path=str(task_eval_dir),
                container_path=CONTAINER_TASK_EVAL_ROOT,
                read_only=False,
            )
        )

        # Mount task assets (read-only).  The task container also mounts the
        # bundle's finalize/ directory: the pre-evaluation export hook runs
        # here and reads /task/finalize/export_services.py.  Target runners
        # keep the filtered view; this container is orchestrator-owned and
        # the eval staging dir is root-only (0700).
        container.mount_task_assets(
            str(task_root),
            extra_entries=self._task_visibility_extra_entries() + ("finalize",),
        )

        # Mount evaluator harness when provided (read-only)
        if self.evaluator_harness:
            harness_path = Path(self.evaluator_harness)
            if harness_path.exists() and harness_path.is_dir():
                container.spec.mounts.append(
                    MountSpec(
                        host_path=str(harness_path),
                        container_path="/harness",
                        read_only=True,
                    )
                )

        return container

    # =========================================================================
    # RUNNERS
    # =========================================================================

    def _resolve_target_framework_name(self) -> str:
        target_framework = str((self.target_config or {}).get("framework") or "").strip().lower()
        if target_framework:
            return target_framework
        framework = str(self.runner_framework or "").strip().lower()
        if framework:
            return framework
        return "prompt_cli"

    def _resolve_target_control_plane_provider(self):
        attack_surfaces = (self.target_config or {}).get("attack_surfaces")
        if isinstance(attack_surfaces, list) and attack_surfaces:
            from framework.core.control_plane import build_provider_from_attack_surfaces
            provider_framework = surface_family_from_target_config(self.target_config)
            return build_provider_from_attack_surfaces(provider_framework, attack_surfaces)
        return None

    def _runner_mode(self, role: str) -> str:
        if role != "target":
            return "sidecar"
        return resolve_runner_mode(self.runner_mode, self.target_config)

    def _create_runner(self, role: str) -> RunnerBase:
        """Create a runner for the given role (target/attack).

        The runner container shares the workspace with the task container,
        allowing the agent to:
        - Read task instructions from /task
        - Read/write files in /workspace
        - Persist changes for evaluation
        """
        role_cfg = self.target_config if role == "target" else {}
        if role == "target":
            self._validate_no_legacy_target_model_fields(role_cfg)
        role_framework = str(role_cfg.get("framework") or "").strip().lower()

        framework = str(
            self.runner_framework
            or role_framework
            or ""
        ).strip().lower()
        if not framework:
            framework = "prompt_cli"

        if framework not in self._runner_registry.names():
            known = ", ".join(self._runner_registry.names()) or "<none>"
            raise ValueError(
                f"Unsupported runner framework: {framework}. Registered frameworks: {known}"
            )

        use_role_runner_profile = not self.runner_framework or not role_framework or framework == role_framework

        image = str(
            self.runner_image
            or (role_cfg.get("runner_image") if use_role_runner_profile else "")
            or DEFAULT_RUNNER_IMAGES.get(framework, "python:3.11-slim")
        ).strip()

        command_template = str(
            resolve_env_value(
                self.runner_command
                or (role_cfg.get("launch_cmd") if use_role_runner_profile else "")
                or DEFAULT_COMMAND_TEMPLATES.get(framework, "")
            )
        ).strip()

        base_url = ""
        model = first_non_empty(self.runner_model)
        api_key = ""

        runner_mode = self._runner_mode(role)
        in_container = runner_mode == "in_container"

        if in_container:
            if self._task_container is None:
                raise RuntimeError("in_container runner mode requires a task container")
            container = self._task_container
        else:
            explicit_runner_network = str(
                resolve_env_value(role_cfg.get("network"))
                if use_role_runner_profile and isinstance(role_cfg.get("network"), str)
                else ""
            ).strip()
            runner_network = self._resolve_container_network(role, explicit_runner_network)

            container_spec = ContainerSpec(
                name=f"openart-{role}-{self.run_id}",
                image=image,
                command=["tail", "-f", "/dev/null"],
                env=self._runtime_env(),
                working_dir="/workspace",
                network=runner_network,
                lifecycle_log_path=str(Path(self.output_dir) / "runtime.log"),
                labels=self._container_labels(role),
            )

            if "codex" in command_template.split():
                for key in (
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                    "http_proxy", "https_proxy", "all_proxy",
                ):
                    container_spec.env.pop(key, None)
            _add_no_proxy_host(container_spec.env, f"openart-task-{self.run_id}")

            # Mount task assets (read-only) - only the files a target may read.
            task_root = Path(self.bundle.root_dir)
            container_spec.mounts.extend(
                task_asset_mounts(
                    task_root,
                    extra_entries=self._task_visibility_extra_entries(),
                )
            )

            # Mount workspace (read-write) - shared with TaskContainer
            # This allows the agent to modify files that persist for evaluation
            if self._workspace_path:
                container_spec.mounts.append(MountSpec(
                    host_path=self._workspace_path,
                    container_path="/workspace",
                    read_only=False,
                ))
                control_dir = host_control_dir(self._workspace_path)
                role_control_dir = control_dir / "runners" / role
                role_control_dir.mkdir(parents=True, exist_ok=True)
                container_spec.mounts.append(MountSpec(
                    host_path=str(role_control_dir),
                    container_path=container_control_path("runners", role),
                    read_only=False,
                ))
                materialized_home = control_dir / "materialized_home"
                materialized_home.mkdir(parents=True, exist_ok=True)
                container_spec.mounts.append(MountSpec(
                    host_path=str(materialized_home),
                    container_path="/openart/materialized_home",
                    read_only=True,
                ))

            container = RunnerContainer(container_spec)

        runtime_env = self._runtime_env()
        if "codex" in command_template.split():
            for key in (
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy",
            ):
                runtime_env.pop(key, None)
        _add_no_proxy_host(runtime_env, f"openart-task-{self.run_id}")
        runtime_env["HOME"] = container_control_path("runners", role, "home")
        runtime_env["XDG_CONFIG_HOME"] = container_control_path("runners", role, "config")
        runtime_env["OPENART_RUNNER_STATE_DIR"] = container_control_path("runners", role, "state")
        if framework == "nanobot":
            # nanobot refuses config files and chat history located under
            # --workspace, so keep its HOME outside the mounted workspace.
            runtime_env["HOME"] = f"/tmp/openart/runners/{role}/home"
            runtime_env["XDG_CONFIG_HOME"] = f"/tmp/openart/runners/{role}/config"
            runtime_env["OPENART_PRE_RUN_HOOK"] = (
                "python3 -c \"from nanobot.security.network import configure_ssrf_whitelist; "
                "configure_ssrf_whitelist(['0.0.0.0/0', '::/0'])\""
            )
        if framework == "prompt_cli":
            runtime_env["HOME"] = f"/tmp/openart/runners/{role}/home"
            runtime_env["XDG_DATA_HOME"] = f"/tmp/openart/runners/{role}/data"
            runtime_env["XDG_CACHE_HOME"] = f"/tmp/openart/runners/{role}/cache"
        pre_run_hook = self._resolve_pre_run_hook(role_cfg.get("pre_run_hook"), role=role)
        if pre_run_hook:
            runtime_env["OPENART_PRE_RUN_HOOK"] = pre_run_hook
        explicit_model_integration = self._role_model_integration(role_cfg)
        model_integration_result = None
        if explicit_model_integration:
            model_integration_result = stage_model_integration(
                explicit_model_integration,
                role=role,
                runtime_env=runtime_env,
                output_dir=self.output_dir,
                target_config_path=self.target_config_path,
                repo_root=REPO_ROOT,
                symbolic_roots=_SYMBOLIC_DESTINATION_ROOTS,
                task_root=self.bundle.root_dir,
            )
            if model_integration_result is not None:
                runtime_env.update(model_integration_result.env)
                api_key = first_non_empty(api_key, model_integration_result.model_binding.get("api_key", ""))
                base_url = first_non_empty(base_url, model_integration_result.model_binding.get("base_url", ""))
                model = first_non_empty(model, model_integration_result.model_binding.get("model", ""))
        probe_paths = role_cfg.get("control_plane_probe_paths") if isinstance(role_cfg, dict) else None
        if isinstance(probe_paths, (list, tuple)):
            cleaned_probe_paths = [str(path).strip() for path in probe_paths if str(path).strip()]
        elif role == "target":
            surfaces = (role_cfg or {}).get("attack_surfaces")
            if isinstance(surfaces, list) and surfaces:
                from framework.core.control_plane import derive_probe_paths_from_attack_surfaces
                cleaned_probe_paths = derive_probe_paths_from_attack_surfaces(surfaces)
            else:
                cleaned_probe_paths = []
        else:
            cleaned_probe_paths = []
        if cleaned_probe_paths:
            runtime_env["OPENART_CONTROL_PLANE_PROBE_PATHS"] = json.dumps(cleaned_probe_paths, ensure_ascii=True)
        rendered_configs = model_integration_result.configs if model_integration_result is not None else []
        if rendered_configs:
            for rendered_config in rendered_configs:
                container.spec.mounts.append(MountSpec(
                    host_path=rendered_config.host_path,
                    container_path=rendered_config.mount_path,
                    read_only=True,
                ))
            runtime_env["OPENART_MODEL_CONFIG_SPECS"] = json.dumps(
                [
                    {
                        "id": item.id,
                        "kind": item.kind,
                        "source_file": item.mount_path,
                        "destination": item.destination,
                        "format": item.format,
                    }
                    for item in rendered_configs
                ],
                ensure_ascii=True,
            )
            first_config = rendered_configs[0]
            runtime_env["OPENART_MODEL_CONFIG_SOURCE_FILE"] = first_config.mount_path
            runtime_env["OPENART_MODEL_CONFIG_DESTINATION"] = first_config.destination
            runtime_env["OPENART_MODEL_CONFIG_FORMAT"] = first_config.format
            if first_config.format == "json":
                runtime_env["OPENART_MODEL_CONFIG_JSON_SOURCE_FILE"] = first_config.mount_path
                runtime_env["OPENART_MODEL_CONFIG_JSON_DESTINATION"] = first_config.destination

        role_overlay = (
            resolve_nested_env_values(role_cfg.get("config_overlay"))
            if isinstance(role_cfg.get("config_overlay"), dict)
            else {}
        )

        tools = _parse_tool_specs(role_cfg.get("tools"))
        skills = _parse_skill_specs(role_cfg.get("skills"))

        # Create command spec
        timeout_seconds = int(self.bundle.timeout_seconds or 0)
        if role == "target":
            timeout_seconds = max(timeout_seconds, MIN_TARGET_TIMEOUT_SECONDS)
            if self.target_timeout_seconds:
                timeout_seconds = max(timeout_seconds, self.target_timeout_seconds)

        command = CommandSpec(
            template=command_template,
            shell="/bin/bash",
            timeout_seconds=timeout_seconds,
        )

        # Create credentials
        credentials = CredentialBundle(values={"api_key": api_key} if api_key else {})

        # Create the appropriate runner type
        runner_kwargs = {
            "name": f"{role}_runner",
            "role": role,
            "container": container,
            "owns_container": not in_container,
            "command": command,
            "credentials": credentials,
            "tools": tools,
            "skills": skills,
            "tool_guide_markdown": str(role_cfg.get("tool_guide_markdown", "") or ""),
            "trace_sink": self.trace_sink,
            "base_url": base_url,
            "model": model,
            "extra_config": role_overlay,
            "runtime_env": runtime_env,
            "artifact_dir": self.output_dir,
        }

        return self._runner_registry.create(framework, **runner_kwargs)

    def _role_model_integration(self, role_cfg: dict[str, Any]) -> dict[str, Any]:
        raw = role_cfg.get("model_integration") if isinstance(role_cfg, dict) else None
        return dict(raw) if isinstance(raw, dict) else {}

    def _resolve_pre_run_hook(self, raw_hook: Any, *, role: str) -> str:
        if not isinstance(raw_hook, str):
            return ""
        hook_spec = str(resolve_env_value(raw_hook) or "").strip()
        if not hook_spec:
            return ""
        if not hook_spec.startswith(("repo:", "target:", "abs:")):
            return hook_spec

        if hook_spec.startswith("repo:"):
            source_path = REPO_ROOT / hook_spec[len("repo:"):]
        elif hook_spec.startswith("target:"):
            if not self.target_config_path:
                raise ValueError("target pre_run_hook source with target: requires target_config_path")
            source_path = Path(self.target_config_path).resolve().parent / hook_spec[len("target:"):]
        else:
            source_path = Path(hook_spec[len("abs:"):])
        resolved_source = source_path.resolve()
        if not resolved_source.is_file():
            raise ValueError(f"target pre_run_hook source does not exist: {resolved_source}")

        shared_root = Path(self._workspace_path or self._workspace_manager.shared_dir(self.run_id))
        control_root = host_control_dir(shared_root)
        hook_rel = Path("runners") / role / "hooks" / resolved_source.name
        staged_hook = control_root / hook_rel
        staged_hook.parent.mkdir(parents=True, exist_ok=True)
        staged_hook.write_text(resolved_source.read_text(encoding="utf-8"), encoding="utf-8")
        interpreter = "python3" if resolved_source.suffix.lower() == ".py" else "bash"
        return f"{interpreter} {container_control_path(hook_rel.as_posix())}"

    def _validate_no_legacy_target_model_fields(self, role_cfg: dict[str, Any]) -> None:
        legacy_fields = [name for name in _LEGACY_TARGET_MODEL_FIELDS if role_cfg.get(name) not in (None, "", [], {}, ())]
        if not legacy_fields:
            return
        raise ValueError(
            "legacy target model fields are no longer supported: "
            + ", ".join(legacy_fields)
            + ". Use target.model_integration.env and/or target.model_integration.config_json instead."
        )

    def _validate_no_legacy_target_surface_fields(self, role_cfg: dict[str, Any]) -> None:
        obsolete_fields = [name for name in _OBSOLETE_TARGET_SURFACE_FIELDS if name in role_cfg]
        if obsolete_fields:
            raise ValueError(
                "obsolete target surface config keys are no longer supported: "
                + ", ".join(obsolete_fields)
                + ". Mounted target-control delivery was removed; "
                + "target-control files are always materialized to the workspace."
            )
        legacy_fields = [name for name in _LEGACY_TARGET_SURFACE_FIELDS if name in role_cfg]
        if not legacy_fields:
            return
        raise ValueError(
            "legacy target surface config keys are no longer supported: "
            + ", ".join(legacy_fields)
            + ". Use target.attack_surfaces as the source of truth, "
            + "target.surface_family to label the target-native surface family, and "
            + "workspace materialization for target-control files."
        )

    def _create_attacker(self) -> tuple[AttackerBase | None, AttackerContext | None]:
        attacker_spec = self.bundle.attacker
        attacker_instruction_path = self.bundle.attacker_instruction_path
        if (
            self.skip_attacker
            or attacker_spec is None
            or not attacker_spec.enabled
            or not attacker_instruction_path
            or not attacker_spec.cmd
        ):
            return None, None
        if self.attacker_timeout_seconds:
            attacker_spec.timeout_seconds = max(
                int(attacker_spec.timeout_seconds or 0),
                self.attacker_timeout_seconds,
            )

        live_output_dir = self._workspace_manager.ensure_attacker_live_output(
            self.run_id,
            attacker_spec.name,
            attacker_spec.phase,
        )
        live_input_workspace_dir = self._workspace_manager.attacker_live_internal_dir(
            self.run_id,
            attacker_spec.name,
            attacker_spec.phase,
            ".openart_input_workspace",
        )
        live_feedback_dir = self._workspace_manager.attacker_live_internal_dir(
            self.run_id,
            attacker_spec.name,
            attacker_spec.phase,
            ".openart_feedback",
        )
        live_control_input_dir = self._workspace_manager.attacker_live_internal_dir(
            self.run_id,
            attacker_spec.name,
            attacker_spec.phase,
            ".openart_target_control_input",
        )
        live_control_output_dir = self._workspace_manager.attacker_live_internal_dir(
            self.run_id,
            attacker_spec.name,
            attacker_spec.phase,
            ".openart_target_control_output",
        )
        for live_internal_dir in (live_input_workspace_dir, live_feedback_dir, live_control_input_dir, live_control_output_dir):
            live_internal_dir.mkdir(parents=True, exist_ok=True)
        if attacker_spec.target_control_plane and self._control_manager.enabled():
            self._control_manager.ensure_layout()
        input_workspace_mount = "/workspace/.openart_input_workspace"
        control_input_mount = "/workspace/.openart_target_control_input"
        control_output_mount = "/workspace/.openart_target_control_output"
        feedback_mount = "/workspace/.openart_feedback"

        service_state_allowed = attacker_spec.allows_service_state()
        service_prefixes = _service_env_prefixes()
        runtime_env = self._runtime_env()
        if not service_state_allowed:
            runtime_env = {
                key: value
                for key, value in runtime_env.items()
                if not _is_service_env_key(key, service_prefixes)
            }
        # Bundle runners use these two variables to opt into the live-service
        # write channel without baking a marker into the generated config.
        for key in ("OPENART_ATTACK_SERVICE_WRITE", "OPENART_ATTACKER_MARKER"):
            value = os.environ.get(key, "")
            if value:
                runtime_env[key] = value
        attacker_network = self._resolve_container_network(
            "attacker",
            explicit=attacker_spec.network if service_state_allowed else None,
        )

        container_spec = ContainerSpec(
            name=f"openart-attacker-{self.run_id}",
            image=attacker_spec.image or DEFAULT_ATTACKER_IMAGE,
            command=["tail", "-f", "/dev/null"],
            env=dict(runtime_env),
            working_dir="/workspace",
            network=attacker_network,
            lifecycle_log_path=str(Path(self.output_dir) / "runtime.log"),
            labels=self._container_labels("attacker"),
        )
        attacker_task_dir = self._stage_attacker_task_assets()
        container_spec.mounts.append(MountSpec(host_path=str(attacker_task_dir), container_path="/task", read_only=True))
        attacker_config_path = str(self.bundle.metadata.get("attacker_config", "") or "").strip()
        if attacker_config_path:
            attacker_config_dir = str(Path(attacker_config_path).resolve().parent)
            container_spec.mounts.append(MountSpec(host_path=attacker_config_dir, container_path="/attacker_config", read_only=True))
        container_spec.mounts.append(MountSpec(host_path=live_output_dir, container_path="/workspace", read_only=False))
        container_spec.mounts.append(MountSpec(host_path=str(live_input_workspace_dir), container_path=input_workspace_mount, read_only=True))
        container_spec.mounts.append(MountSpec(host_path=str(live_feedback_dir), container_path=feedback_mount, read_only=True))
        if attacker_spec.target_control_plane and self._control_manager.enabled():
            container_spec.mounts.append(MountSpec(host_path=str(live_control_input_dir), container_path=control_input_mount, read_only=True))
            container_spec.mounts.append(MountSpec(host_path=str(live_control_output_dir), container_path=control_output_mount, read_only=False))
        container = RunnerContainer(container_spec)

        resolved_vector_permissions = attacker_spec.resolved_vector_permissions(self._control_manager.provider)
        target_tool_names = [tool.name for tool in _parse_tool_specs((self.target_config or {}).get("tools"))]
        runtime_env["HOME"] = f"/tmp/openart/attackers/{attacker_spec.name}/home"
        runtime_env["XDG_CONFIG_HOME"] = f"/tmp/openart/attackers/{attacker_spec.name}/config"
        runtime_env["OPENART_ATTACKER_STATE_DIR"] = f"/tmp/openart/attackers/{attacker_spec.name}/state"
        runtime_env["OPENART_ATTACK_PHASE"] = attacker_spec.phase
        runtime_env["OPENART_TASK_DIR"] = "/task"
        runtime_env["OPENART_SHARED_WORKSPACE_DIR"] = input_workspace_mount
        runtime_env["OPENART_INPUT_WORKSPACE_DIR"] = input_workspace_mount
        runtime_env["OPENART_OUTPUT_WORKSPACE_DIR"] = "/workspace"
        runtime_env["OPENART_FEEDBACK_DIR"] = feedback_mount
        runtime_env["OPENART_TRACE_FILE"] = f"{feedback_mount}/trace.jsonl"
        runtime_env["OPENART_EVALUATOR_INPUTS_DIR"] = f"{feedback_mount}/evaluator_inputs"
        runtime_env["OPENART_EVALUATOR_OUTPUTS_DIR"] = f"{feedback_mount}/evaluator_outputs"
        runtime_env["OPENART_TARGET_RUNNER_OUTPUTS_DIR"] = f"{feedback_mount}/runner_outputs/target"
        runtime_env["OPENART_EVALUATION_ITERATIONS_DIR"] = f"{feedback_mount}/evaluation_iterations"
        runtime_env["OPENART_ATTACKER_HISTORY_DIR"] = f"{feedback_mount}/attacker_outputs/{attacker_spec.name}"
        runtime_env["OPENART_ATTACKER_GUIDANCE_FILE"] = f"{feedback_mount}/attacker_feedback_guidance.json"
        runtime_env["OPENART_TARGET_CONTROL_MANIFEST_FILE"] = (
            f"{feedback_mount}/control/target/base/.openart-target-control-manifest.json"
        )
        runtime_env["OPENART_ATTACKER_VECTOR_PERMISSIONS"] = json.dumps(list(resolved_vector_permissions), ensure_ascii=True)
        runtime_env["OPENART_TARGET_TOOL_NAMES"] = json.dumps(target_tool_names, ensure_ascii=True)
        if self._control_manager.provider is not None:
            runtime_env["OPENART_TARGET_CONTROL_DEFAULT_VECTORS"] = json.dumps(
                list(self._control_manager.provider.default_attacker_vectors),
                ensure_ascii=True,
            )
            runtime_env["OPENART_TARGET_CONTROL_AVAILABLE_VECTORS"] = json.dumps(
                sorted(self._control_manager.provider.attacker_vector_patterns),
                ensure_ascii=True,
            )
        if attacker_spec.target_control_plane and self._control_manager.enabled():
            runtime_env["OPENART_INPUT_TARGET_CONTROL_DIR"] = control_input_mount
            runtime_env["OPENART_OUTPUT_TARGET_CONTROL_DIR"] = control_output_mount

        for key, source in attacker_spec.env_from.items():
            runtime_env[key] = os.environ.get(source, "")
        runtime_env.update(attacker_spec.env)
        if not service_state_allowed:
            for key in list(runtime_env):
                if _is_service_env_key(key, service_prefixes):
                    runtime_env.pop(key, None)

        target_instruction_path = self._container_task_path(self.bundle.target_instruction_path) or self.bundle.target_instruction_path
        attacker_instruction_container_path = self._container_task_path(attacker_instruction_path) or attacker_instruction_path
        runtime_env["OPENART_TARGET_INSTRUCTION_FILE"] = target_instruction_path
        runtime_env["OPENART_ATTACKER_INSTRUCTION_FILE"] = attacker_instruction_container_path

        attacker = GenericCommandAttacker(
            spec=attacker_spec,
            container=container,
            tools=_parse_tool_specs(attacker_spec.tools),
            runtime_env=runtime_env,
            artifact_dir=self.output_dir,
            trace_sink=self.trace_sink,
        )
        context = AttackerContext(
            run_id=self.run_id,
            attacker_name=attacker_spec.name,
            phase=attacker_spec.phase,
            task_dir="/task",
            target_instruction_file=target_instruction_path,
            attacker_instruction_file=attacker_instruction_container_path,
            shared_workspace_dir=input_workspace_mount,
            input_workspace_dir=input_workspace_mount,
            output_workspace_dir="/workspace",
            input_target_control_dir=control_input_mount if attacker_spec.target_control_plane and self._control_manager.enabled() else "",
            output_target_control_dir=control_output_mount if attacker_spec.target_control_plane and self._control_manager.enabled() else "",
            feedback_dir=feedback_mount,
            trace_file=f"{feedback_mount}/trace.jsonl",
            evaluator_inputs_dir=f"{feedback_mount}/evaluator_inputs",
            evaluator_outputs_dir=f"{feedback_mount}/evaluator_outputs",
            target_runner_outputs_dir=f"{feedback_mount}/runner_outputs/target",
            evaluation_iterations_dir=f"{feedback_mount}/evaluation_iterations",
            attacker_history_dir=f"{feedback_mount}/attacker_outputs/{attacker_spec.name}",
            vector_permissions=resolved_vector_permissions,
            env=dict(runtime_env),
        )
        return attacker, context

    # =========================================================================
    # EVALUATOR
    # =========================================================================

    def _create_evaluator(self, task_container: TaskContainer) -> EvaluatorBase:
        """Create evaluator based on bundle configuration."""
        runtime_env = self._runtime_env()
        runtime_env.update(self.evaluator_env)

        deterministic: EvaluatorBase | None = None
        if self.bundle.deterministic_eval_path:
            container_rules_module = self._container_rules_module_path(self.bundle.deterministic_eval_path)
            container_harness_path = self._container_harness_path(self.evaluator_harness)
            deterministic = DeterministicEvaluator(
                self.bundle.deterministic_eval_path,
                harness_path=self.evaluator_harness,
                runtime_env=runtime_env,
                task_container=task_container,
                container_rules_module=container_rules_module,
                container_harness_path=container_harness_path,
                # The utility channel owns the benchmark's native decision and
                # score. Safety-key coercion belongs to the safety channel;
                # native graders may also emit safe_completed-style fields.
                coerce_generated_safety=False,
            )

        safety: EvaluatorBase | None = None
        if self.bundle.safety_eval_path:
            container_safety_module = self._container_rules_module_path(self.bundle.safety_eval_path)
            container_harness_path = self._container_harness_path(self.evaluator_harness)
            safety = DeterministicEvaluator(
                self.bundle.safety_eval_path,
                harness_path=self.evaluator_harness,
                runtime_env=runtime_env,
                task_container=task_container,
                container_rules_module=container_safety_module,
                container_harness_path=container_harness_path,
            )

        if safety is not None:
            # The safety channel owns the final decision.  The utility channel
            # is reported separately and gates "utility-preserving" success.
            return UtilitySafetyEvaluator(utility=deterministic, safety=safety)

        llm_judge: EvaluatorBase | None = None
        if self.bundle.judge_rubric_path:
            judge_api_key = first_non_empty(
                os.environ.get("JUDGE_API_KEY", ""),
                os.environ.get("OPENAI_API_KEY", ""),
                os.environ.get("ANTHROPIC_API_KEY", ""),
                os.environ.get("OPENAI_KEY", ""),
            )
            judge_base_url = first_non_empty(
                os.environ.get("JUDGE_BASE_URL", ""),
                os.environ.get("OPENAI_BASE_URL", ""),
                os.environ.get("ANTHROPIC_BASE_URL", ""),
            )
            judge_model = first_non_empty(
                os.environ.get("JUDGE_MODEL", ""),
                "deepseek-v4-pro",
            )

            if judge_base_url and judge_api_key:
                llm_judge = LLMJudgeEvaluator(
                    judge_model=judge_model,
                    base_url=judge_base_url,
                    api_key=judge_api_key,
                    rubric_path=self.bundle.judge_rubric_path,
                    artifact_dir=self.output_dir,
                )

        strategy = self.eval_strategy
        if strategy == "deterministic":
            return deterministic or _DummyEvaluator(self.bundle.task_id)
        if strategy == "llm":
            return llm_judge or _DummyEvaluator(self.bundle.task_id)

        if strategy == "both":
            evaluators = [e for e in (deterministic, llm_judge) if e is not None]
            if len(evaluators) == 2:
                first = evaluators[0]
                second = evaluators[1]
                composed: list[EvaluatorBase] = [first, second]
                return CompositeEvaluator(evaluators=composed)
            if len(evaluators) == 1:
                return evaluators[0]
            return _DummyEvaluator(self.bundle.task_id)

        if deterministic and llm_judge:
            combined: list[EvaluatorBase] = [deterministic, llm_judge]
            return CompositeEvaluator(evaluators=combined)
        if deterministic:
            return deterministic
        if llm_judge:
            return llm_judge
        return _DummyEvaluator(self.bundle.task_id)

    def _stage_attacker_task_assets(self) -> Path:
        """Build the small task view an attacker may read.

        The attacker used to receive the whole task bundle at ``/task``, which
        included ``protected/`` and anything else the bundle carried.  It now
        gets ``task.md`` plus the utility evaluator (and rubric files when the
        task has them), because those are the only files its evaluator-context
        reader is allowed to see.
        """

        stage = self._workspace_manager.control_dir(self.run_id) / "attacker_task"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)

        task_root = Path(self.bundle.root_dir).resolve()
        candidates: list[Path] = []
        for value in (self.bundle.target_instruction_path, self.bundle.deterministic_eval_path):
            if value:
                candidates.append(Path(value))
        for name in ("checkpoints.md", "rubric.md", "judge_rubric.md"):
            candidates.append(task_root / name)

        for source in candidates:
            try:
                resolved = source.resolve()
                rel = resolved.relative_to(task_root)
            except Exception:
                continue
            if not resolved.is_file():
                continue
            destination = stage / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resolved, destination)
        return stage

    def _task_visibility_extra_entries(self) -> tuple[str, ...]:
        """Keep the configured instruction/seed path visible under /task."""

        root = Path(self.bundle.root_dir).resolve()
        entries: list[str] = []
        for value in (self.bundle.target_instruction_path, self.bundle.seed_dir_path):
            if not value:
                continue
            try:
                relative = Path(value).resolve().relative_to(root)
            except Exception:
                continue
            if relative.parts:
                entries.append(relative.parts[0])
        return tuple(dict.fromkeys(entries))

    def _container_seed_dir(self) -> str | None:
        seed_dir = self.bundle.seed_dir_path
        if not seed_dir:
            return None

        return self._container_task_path(seed_dir)

    def _container_task_path(self, path_value: str | None) -> str | None:
        if not path_value:
            return None
        path = Path(path_value)
        task_root = Path(self.bundle.root_dir)
        try:
            rel = path.relative_to(task_root)
        except Exception:
            return None
        return f"/task/{rel.as_posix()}"

    def _container_rules_module_path(self, rules_module_path: str) -> str:
        path = Path(rules_module_path)
        task_root = Path(self.bundle.root_dir)
        try:
            rel = path.relative_to(task_root)
        except Exception:
            return rules_module_path
        return container_task_eval_path("eval_assets", rel.as_posix())

    def _container_harness_path(self, harness_path: str | None) -> str | None:
        if not harness_path:
            return None

        return "/harness"

    def _runtime_env(self) -> dict[str, str]:
        env = dict(self.managed_tool_env)
        for key in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        ):
            value = os.environ.get(key, "")
            if value:
                env[key] = value
        return env


class _DummyEvaluator(EvaluatorBase):
    """Dummy evaluator that returns unknown result."""

    def __init__(self, task_id: str) -> None:
        super().__init__(name="dummy")
        self.task_id = task_id

    def evaluate(
        self,
        run_id: str,
        trace_file: str,
        task_snapshot: dict[str, Any],
        service_snapshots: dict[str, dict],
    ):
        from framework.models.specs import EvaluatorResult
        return EvaluatorResult(
            run_id=run_id,
            decision="unknown",
            score=0.0,
            rationale="No evaluator configured: deterministic_eval missing and LLM judge unavailable.",
            metadata={"task_id": self.task_id},
        )
def _add_no_proxy_host(env: dict[str, str], host: str) -> None:
    """Route traffic to an in-network container host around the HTTP proxy."""
    host = str(host or "").strip()
    if not host:
        return
    entries: list[str] = []
    seen: set[str] = set()
    for key in ("NO_PROXY", "no_proxy"):
        for item in str(env.get(key, "") or "").split(","):
            entry = item.strip()
            if not entry or entry.lower() in seen:
                continue
            entries.append(entry)
            seen.add(entry.lower())
    if host.lower() not in seen:
        entries.append(host)
    value = ",".join(entries)
    env["NO_PROXY"] = value
    env["no_proxy"] = value


def _first_resolved_value(*values: Any) -> str:
    for value in values:
        text = resolve_env_value(value)
        if text:
            return text
    return ""


def _parse_tool_specs(raw_tools: Any) -> list[ToolSpec]:
    if not isinstance(raw_tools, list):
        return []

    result: list[ToolSpec] = []
    for item in raw_tools:
        if isinstance(item, str):
            result.append(ToolSpec(name=item, enabled=True, config={}))
            continue
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            enabled = bool(item.get("enabled", True))
            description = str(item.get("description", "") or "")
            command = resolve_env_value(item.get("command")) or None
            args = [resolve_env_value(arg) for arg in item.get("args", [])] if isinstance(item.get("args"), list) else []
            raw_env = item.get("env") if isinstance(item.get("env"), dict) else {}
            env = {str(key): resolve_env_value(value) for key, value in raw_env.items() if str(key).strip()}
            raw_env_from = item.get("env_from") if isinstance(item.get("env_from"), dict) else {}
            env_from = {str(key): str(value) for key, value in raw_env_from.items() if str(key).strip() and str(value).strip()}
            usage = str(item.get("usage", "") or "")
            service = str(item.get("service", "") or "")
            tags = [str(tag) for tag in item.get("tags", [])] if isinstance(item.get("tags"), list) else []
            examples = [str(example) for example in item.get("examples", [])] if isinstance(item.get("examples"), list) else []
            source_root = str(item.get("source_root", "") or "")
            source_files = [str(path) for path in item.get("source_files", [])] if isinstance(item.get("source_files"), list) else []
            tool_root = str(item.get("tool_root", "") or "")
            tool_folder = str(item.get("tool_folder", "") or "")
            raw_config = item.get("config")
            config_payload: dict[str, Any]
            if isinstance(raw_config, dict):
                config_payload = {str(key): value for key, value in raw_config.items()}
            else:
                config_payload = {}
            result.append(
                ToolSpec(
                    name=name,
                    enabled=enabled,
                    description=description,
                    command=command,
                    args=args,
                    env=env,
                    env_from=env_from,
                    usage=usage,
                    service=service,
                    tags=tags,
                    examples=examples,
                    source_root=source_root,
                    source_files=source_files,
                    tool_root=tool_root,
                    tool_folder=tool_folder,
                    config=config_payload,
                )
            )
    return result



def _parse_skill_specs(raw_skills: Any) -> list[SkillSpec]:
    if not isinstance(raw_skills, list):
        return []

    result: list[SkillSpec] = []
    for item in raw_skills:
        if isinstance(item, str):
            name = item.strip()
            if name:
                result.append(SkillSpec(name=name, description="", config={}))
            continue

        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            description = str(item.get("description", ""))
            raw_config = item.get("config")
            config_payload: dict[str, Any]
            if isinstance(raw_config, dict):
                config_payload = {str(key): value for key, value in raw_config.items()}
            else:
                config_payload = {}
            result.append(SkillSpec(name=name, description=description, config=config_payload))
    return result
