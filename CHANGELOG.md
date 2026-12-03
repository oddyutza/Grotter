# Changelog

## 0.2.0

- Preserve the validated 31-field legacy InfluxDB core schema.
- Add optional diagnostics, power-quality and smart-meter FC04 profiles.
- Add per-device collector-health measurement, failure counters and last successful read time.
- Isolate optional-block failures; never synthesize missing field values.
- Add feature configuration, register documentation and tests.
- All seven optional register blocks responded on a live installation; meter energy counters and derating were populated.
- Preserve raw PV insulation word and omit the physical resistance field for suspected sentinel values 65530–65535.
- Device-specific semantics and full deployment remain pending validation.

## 0.1.0

- Initial read-only Modbus TCP collector, InfluxDB 1.x output, systemd service and CI.
