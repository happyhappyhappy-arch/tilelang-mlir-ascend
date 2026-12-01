"""Structural interfaces for target plugins."""

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .manifest import TargetManifest


@runtime_checkable
class MeasurementBackend(Protocol):
    def measure(
        self, fn: Callable[[], Any], *, warmup: int = 3, repeats: int = 10, **options: Any
    ) -> dict[str, Any]: ...

    def synchronize(self) -> None: ...


@runtime_checkable
class ProfileBackend(Protocol):
    def profile(
        self, fn: Callable[[], Any], *, output_dir: Path | None = None, **options: Any
    ) -> dict[str, Any]: ...

    def parse_trace(self, path: Path) -> dict[str, Any]: ...


@runtime_checkable
class HardwareCatalog(Protocol):
    def list_devices(self) -> list[str]: ...

    def get_device(self, device: str) -> dict[str, Any]: ...

    def compute_roofline(
        self, *, device: str, ops: int, bytes_moved: int, duration_ms: float,
        dtype: str = "fp32", engine: str = "default",
    ) -> dict[str, Any]: ...


@runtime_checkable
class TargetVerifier(Protocol):
    def check_environment(self) -> dict[str, Any]: ...

    def verify_output(
        self, actual: Any, expected: Any, *, rtol: float = 1e-3, atol: float = 1e-3
    ) -> dict[str, Any]: ...


@runtime_checkable
class TargetPlugin(Protocol):
    name: str
    manifest: TargetManifest
    measurement: MeasurementBackend
    profiler: ProfileBackend | None
    hardware: HardwareCatalog | None
    verifier: TargetVerifier
