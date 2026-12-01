"""Fill in each supported operation before activating the target."""

from dataclasses import dataclass, field

from tilelang_harness.spi import TargetManifest


class Measurement:
    def measure(self, fn, *, warmup=3, repeats=10, **options):
        raise NotImplementedError

    def synchronize(self):
        raise NotImplementedError


class Profiler:
    def profile(self, fn, *, output_dir=None, **options):
        raise NotImplementedError

    def parse_trace(self, path):
        raise NotImplementedError


class Hardware:
    def list_devices(self):
        raise NotImplementedError

    def get_device(self, device):
        raise NotImplementedError

    def compute_roofline(self, *, device, ops, bytes_moved, duration_ms, dtype="fp32", engine="default"):
        raise NotImplementedError


class Verifier:
    def check_environment(self):
        raise NotImplementedError

    def verify_output(self, actual, expected, *, rtol=1e-3, atol=1e-3):
        raise NotImplementedError


@dataclass
class Plugin:
    manifest: TargetManifest
    measurement: Measurement = field(default_factory=Measurement)
    profiler: Profiler | None = None
    hardware: Hardware | None = None
    verifier: Verifier = field(default_factory=Verifier)

    @property
    def name(self):
        return self.manifest.name


def create_plugin(manifest: TargetManifest) -> Plugin:
    return Plugin(manifest)
