# Add a target

Copy this directory to `targets/<name>/`. Discovery skips directories whose
names start with an underscore. Give the copy a lowercase slug and a readable
display name in `target.json`. Keep the target a placeholder while building it.

## Implement the SPI

Use `adapter.py` as the scaffold. The five structural interfaces are defined
in `python/tilelang_harness/spi/protocols.py`.

1. Implement `MeasurementBackend` to time a callable and synchronize the device.
2. Implement `ProfileBackend` for trace collection and parsing if supported.
3. Implement `HardwareCatalog` for device lookup and roofline analysis if supported.
4. Implement `TargetVerifier` for environment checks and output comparisons.
5. Assemble the implementations in a `TargetPlugin` carrying its name and manifest.
   Set optional components to `None` until they work.

## Activate and test

Set `status` to `"active"`, set `adapter` to `"adapter.py:create_plugin"`,
and list each capability the target implements. The factory receives the loaded
manifest. Resolve bundled data paths relative to `manifest.root`.

Extend `tests/targets/test_target_conformance.py` with a case exercising the
target's advertised capabilities, then run it from the repository root.

```sh
python3 -m pytest -q tests/targets/test_target_conformance.py
```
