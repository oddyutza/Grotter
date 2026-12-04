# Changelog

## 0.4.0

- Add opt-in IPv4 network scan with real default-interface subnet detection, bounded TCP probes and read-only Modbus profile identification.
- Add full device discovery (FC03/FC04), serial and firmware inventory, optional-block readability and raw export settings.
- Add stdout-only configuration generation; requires real logger serial and keeps smart meter/legacy off until manually verified.
- Preserve 0.3.1 polling, retry behavior, raw schema and legacy projection.
- Grafana V4.7 excludes observed invalid standby AC and DC diagnostic readings from presentation; no historical rewrite or collector change.
- Connect gaps up to three minutes in native grid voltage, grid frequency and positive DC bus history; retain standby filters and preserve all raw readings.
- Validate network scan and full discovery on a live MIN-family installation, including the return to Normal after overnight standby. Local V4.7 dashboard import and display confirmed by the operator.
- Add regression tests and an isolated InfluxDB 1.8.10 integration job; 43 distinct tests covered across CI. Live generated-config use, generic dashboard import and production deployment of 0.4.0 remain unconfirmed.

## 0.3.1

- Add optional per-counter migration offsets for legacy cumulative import/export energy fields, in raw tenths of kWh.
- Preserve unmodified extended FC04 counters; no database history rewrite or extra Modbus requests.
- Blank offsets omit energy fields; explicit zero uses raw counters. Missing or out-of-range values are omitted.
- Add legacy energy availability health, configuration validation and unit tests.
- Offsets align baselines only; gaps, source discrepancies and counter resets require independent review.

## 0.3.0

- Add opt-in partial Grott T060120 compatibility using existing FC04 grid import/export and inverter voltage/frequency readings.
- Preserve signed legacy power aliases, integer types, frequency scale and logger-serial measurement name.
- No additional Modbus requests; do not substitute physical meter PF, phase currents, reactive/apparent power or cumulative energy totals.
- Omit missing power aliases rather than synthesize zeros; expose legacy availability and write success.
- Validate configuration dependencies and measurement-name collisions; add tests for import/export/zero, scaling, partial failure and database errors.
- Live import and retry recovery confirmed in prior version; legacy output, nonzero export and nighttime behavior still require deployment validation.

## 0.2.1

- Retry transient Modbus framing, socket and timeout failures with bounded attempts and fresh transaction IDs across core and optional blocks.
- Log response framing details and recovered reads; do not retry permanent illegal function/address/value exceptions.
- Recommend two seconds of inter-request pacing in the sample configuration after intermittent invalid FC04 responses on a live gateway.
- Preserve all existing measurement names, fields and types.
- Live retry behavior still requires validation.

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
