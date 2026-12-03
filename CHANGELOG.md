# Changelog

## 0.2.0

- Preserve the validated 31-field legacy InfluxDB core schema.
- Add optional diagnostics, power-quality and smart-meter FC04 profiles.
- Add per-device collector-health measurement, failure counters and last successful read time.
- Isolate optional-block failures; never synthesize missing field values.
- Add feature configuration, register documentation and tests.
- Optional register semantics and full deployment remain pending live validation.

## 0.1.0

- Initial read-only Modbus TCP collector, InfluxDB 1.x output, systemd service and CI.
