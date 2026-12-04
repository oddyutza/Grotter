# Grotter

Local, read-only Growatt monitoring over Modbus TCP, with an InfluxDB 1.x output compatible with the legacy Grott measurement schema.

```text
Growatt inverter -> ShineWiFi / Modbus TCP :502 -> Grotter -> InfluxDB -> Grafana
```

Grotter is an independent collector, not a fork or proxy of Grott. It does not decode or intercept Growatt cloud packets. No cloud account, MQTT broker, third-party Python packages or Grott process is required for local collection.

## Status

**0.4.0 — network/device discovery and guided configuration, plus unchanged 0.3.1 collection.** Target: Growatt MIN TL-X / TL-XH with a working Modbus TCP gateway and the 3000-range input registers. Core and all seven optional blocks, transient retry recovery, nonzero export, legacy offset projection, and nighttime smart-meter monitoring were exercised on one installation. In a 12-hour standby interval, 718 of 719 recorded polling cycles succeeded, with zero cumulative InfluxDB write errors reported. Nighttime inverter-side voltage/frequency and DC diagnostic values are not reliable measurements on that installation. Automatic subnet detection, network scanning, inverter identity and full device discovery (all core and optional blocks) were successfully validated on the same live MIN-family installation on 2026-12-04. The inverter returned to Normal state after overnight standby. The site-specific Grafana V4.7 dashboard, including standby filtering and short-gap display settings, was imported and confirmed by the operator. Configuration generation is covered by automated tests; live use of the generated configuration, production deployment of 0.4.0 and live import of the generic dashboard are not yet independently confirmed. Other inverter families, firmware versions, hybrid/battery data and InfluxDB 2.x are not claimed as supported.

## Requirements

- Python 3.8+ (standard library only).
- A reachable Modbus TCP gateway; port 502 and unit ID 1 are defaults.
- InfluxDB 1.x with an existing database; Grafana is optional.
- A trusted local network. Do not expose Modbus TCP or an unauthenticated InfluxDB endpoint to the internet.

## Network and device discovery

No configuration or database is required for these commands. On a network you own or are authorized to inspect, stop any collector already polling the same gateway before probing it.

```sh
python3 grotter.py --scan
python3 grotter.py --scan --subnet 192.168.1.0/24
python3 grotter.py --discover 192.168.1.25
python3 grotter.py --discover 192.168.1.25 --generate-config --logger-serial ACTUAL_LOGGER_SERIAL > grotter.new.ini
```

The IPs above are examples. Automatic subnet selection on Linux uses the lowest-metric IPv4 default gateway, its interface address and real prefix via the system `ip` command (iproute2, no extra Python packages or root). Ambiguous routes, missing tools and networks larger than 1024 addresses require an explicit authorized private/link-local IPv4 subnet, /22 or smaller. TCP checks are bounded to 16 concurrent connections; device probes are sequential and limited to the first 32 open-port candidates. Remaining candidates are listed as `port_open_not_probed`. A successful scan with no candidates returns an empty list. Do not expose Modbus to the internet.

Scan reports JSON: an open port alone is not a Growatt identification. A valid-looking FC03 serial (23–27), rated power/firmware block (6–14) and FC04 core response mark a `profile_candidate`; failed checks remain `unconfirmed`. Full discovery verifies all core blocks and reports `profile_compatible` only if all respond. This is profile compatibility, not authentication or exact model identification. Optional block results describe readability, not physical sensor capability. Export configuration is reported as raw registers (122–124). The logger serial cannot be read with the verified register map; supply it yourself. Discovery supports `--port`, `--unit-id` and `--discovery-timeout` (1–15 s). Only FC03/FC04 reads are implemented in discovery; no firmware/hardware changes, DB writes or automatic scan during collection.

Configuration generation prints a new INI to stdout only, with the detected inverter serial and explicitly supplied logger serial. Review database credentials and retention policy; the optional diagnostics/power-quality groups are enabled only if all their blocks read successfully. Smart meter and legacy projection remain off until manually verified and enabled. Use a new filename (shell redirection can overwrite files). After reviewing, run `python3 grotter.py -c grotter.new.ini --test` before using it. Discovery is intended for onboarding, not continuous polling.

## Quick start

```sh
git clone https://github.com/oddyutza/Grotter.git
cd Grotter
cp grotter.example.ini grotter.ini
chmod 600 grotter.ini
# Edit the gateway IP, both serials, database and optional authentication.
python3 grotter.py -c grotter.ini --test
```

The test prints core fields, enabled optional groups and optional read status as JSON and does not write to InfluxDB. Compare the energy totals, temperatures and operating time with existing readings before proceeding. No Modbus write function is implemented.

```sh
python3 grotter.py -c grotter.ini --once
python3 grotter.py -c grotter.ini
```

The first command writes one collection cycle and exits; the second runs continuously. Stop it with Ctrl+C. Use `--version` to print the version. Default polling is 60 seconds. The example configuration uses a two-second gap between requests (older configs retain their configured delay). Transient read failures are retried on fresh TCP connections with distinct transaction IDs, up to two additional attempts by default. Illegal function/address/value exceptions are not retried. See `retries` and `retry_delay` in the example configuration. A cycle can exceed the polling interval during repeated timeouts; cycles never overlap. A failed core block aborts the core sample. Optional blocks are isolated, with successful fields written separately; failed fields are omitted and retried next cycle. Collector health can still be written when Modbus is unavailable, provided InfluxDB is reachable. The collector does not buffer or backfill missed samples.

## Optional telemetry

```ini
[features]
diagnostics = true
power_quality = true
smart_meter = false
legacy_meter = false
collector_metrics = true
```

Extended telemetry uses separate measurements named `<pvserial>_diagnostics`, `<pvserial>_power_quality`, `<pvserial>_smart_meter` and `<pvserial>_collector`. The legacy measurement is unchanged. Existing configs without this section receive these defaults. Optional reads have a five-second timeout by default (bounded by the core timeout) and use the same inter-request delay. Disable groups not supported by your hardware.

See [metrics and units](docs/metrics.md) for the full map, diagnostic enums, interpretation limits and Grafana guidance.

## Partial legacy smart-meter compatibility

For existing Grott T060120 dashboards, opt in explicitly:

```ini
[features]
smart_meter = true
legacy_meter = true
```

This additionally writes a point to the existing `<datalogserial>` measurement, using already collected FC04 data. No additional Modbus requests, FC32, firmware changes or extra hardware are needed. Both serials must match the historical measurements and the logger measurement must not collide with inverter measurements.

The supported legacy fields are `pos_act_power`, `rev_act_power`, `pos_rev_act_power`, `voltage_l1`, `frequency`, `pvserial` and `datalogserial`. All three power aliases retain the same signed net power (import minus export), in tenths of W. Voltage and frequency are inverter-side grid readings, not measurements directly from the meter. Frequency is converted from hundredths to tenths of Hz with integer rounding. If either import or export is missing, all three aliases are omitted, not filled with zero; voltage/frequency can still be written. Collector health exposes legacy power availability and write success.

This is **partial compatibility**, not a full T060120 decoder. Meter PF, phase currents and apparent/reactive power are deliberately not populated: inverter-side values are not equivalent. Cumulative energy is optionally projected as described below. Existing historical fields remain untouched. Nighttime telemetry depends on the inverter/gateway continuing to respond to core FC04 reads. See [field provenance](docs/metrics.md#legacy-meter-datalogserial) before enabling.

### Optional cumulative energy continuity

The inverter's FC04 cumulative import/export counters may differ from the original meter's lifetime counters. To enable the legacy `pos_act_energy` and/or `rev_act_energy` fields, configure an explicit signed integer offset for each counter under the existing `[features]` section:

```ini
# Example values only; calculate from your own migration readings.
legacy_import_energy_offset = 1000
legacy_export_energy_offset = 0
```

All offsets are in raw tenths of kWh. Compute each as **last legacy raw counter minus first reliable FC04 raw counter** at the migration anchor. For exact continuity use readings for the same instant if available. A blank option disables the corresponding legacy energy field; explicit zero uses the unadjusted FC04 counter. No automatic baseline guessing or historical rewriting is performed. Keep the chosen offsets unchanged across restarts.

Each emitted cumulative field equals the current FC04 counter plus its configured offset. An absent read or an out-of-range adjusted total is omitted. Raw FC04 energy values remain unchanged in `<pvserial>_smart_meter`. The offset only aligns baselines: it does not recover energy from a telemetry outage or correct differences between the meters. Check physical meter totals independently for billing. Counter resets/wraparound are not automatically repaired; monitor raw totals and review offsets manually if the source changes or resets. The collector reports `legacy_meter_energy_up` when either offset is configured.

## Migrating from Grott

Before writing to an existing database, take a backup and inspect the old schema:

```sh
influx -database grottdb -execute 'SHOW MEASUREMENTS'
influx -database grottdb -execute 'SHOW FIELD KEYS FROM "INVERTER_SERIAL"'
influx -database grottdb -execute 'SHOW TAG KEYS FROM "INVERTER_SERIAL"'
influx -database grottdb -execute 'SHOW FIELD KEYS FROM "DATALOGGER_SERIAL"'
influx -database grottdb -execute 'SHOW TAG KEYS FROM "DATALOGGER_SERIAL"'
influx -database grottdb -precision rfc3339 -execute 'SELECT * FROM "INVERTER_SERIAL" ORDER BY time DESC LIMIT 1'
```

Set the measurement serial and logger serial to the exact values used previously. The profile writes 29 raw integer fields plus the two string serial fields, with no tags and a nanosecond UTC collection timestamp. Set the retention policy if your previous measurement used a non-default policy. Existing inverter Grafana queries should continue working when the schema matches. Legacy meter queries require the separate opt-in mode above; unsupported fields are not updated. This is not guaranteed for every Grott layout or installation.

Stop the old collector before enabling Grotter to avoid duplicate samples. Grotter does not listen on the old proxy port or forward cloud traffic. If ShineWiFi was configured to send to a Grott proxy, restore its direct cloud destination (or accept loss of cloud reporting) before disabling that proxy. Local collection itself does not require the cloud.

```sh
sudo systemctl disable --now grott
```

This does not delete Grott or historical InfluxDB data. Re-enable the old service if rollback is required, after stopping Grotter.

## Linux / systemd

From the repository directory, after a successful read-only test:

```sh
getent passwd grotter >/dev/null || sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin grotter
sudo install -d -m 0755 /opt/grotter
sudo install -m 0644 grotter.py /opt/grotter/grotter.py
sudo install -d -o root -g grotter -m 0750 /etc/grotter
sudo install -o root -g grotter -m 0640 grotter.ini /etc/grotter/grotter.ini
sudo install -m 0644 systemd/grotter.service /etc/systemd/system/grotter.service
sudo -u grotter python3 /opt/grotter/grotter.py --test
sudo systemctl daemon-reload
sudo systemctl enable --now grotter
journalctl -u grotter -f
```

Upgrade by pulling the repository, running the tests, installing the updated Python file and service unit, then running `sudo systemctl daemon-reload && sudo systemctl restart grotter`. Keep your local configuration outside version control.

## Register profile

The polling collector reads input registers only (FC04); explicit discovery also uses read-only holding registers (FC03). Core telemetry uses four small blocks: 3000–3010, 3023–3037, 3047–3062, 3093–3094. The mapping is in `grotter.py`. Multiword counters are high-word first. Raw integer scaling is retained: W, V, A, VA, kWh and temperatures generally use tenths; frequency uses hundredths of Hz; operating time counts half-seconds. The raw inverter status word is retained. The signed AC output convention is preserved for compatibility; temperature encoding, extended blocks and operating-time equivalence need device validation.

References: [Growatt 3000-range register map](https://mbmap.nobrega.me/devices/growatt/min-mic-mod/) (based on Growatt Modbus RTU protocol V1.24); [Grott register documentation](https://github.com/johanmeijer/grott/blob/master/documentatie/registers.md).

## Grafana dashboard

Import the [Grotter Solar Monitor V4.7 dashboard](grafana/grotter-solar-monitor-v4.json) using the [setup guide](grafana/README.md). The portable dashboard uses a selectable InfluxDB datasource and configurable inverter/logger serials and retention policy. It includes selected-range energy balance and estimated energy economics, with editable import/export tariffs and currency. Legacy history is optional; no collector changes are required.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile grotter.py
```

CI runs on Python 3.8 and 3.12 and checks field mapping, integer encoding, config validation, Modbus framing, retries, partial failures, legacy projection, read-only discovery, configuration generation and portable dashboard structure. An isolated InfluxDB 1.8.10 CI service also executes the standby queries against synthetic Normal/Standby and partial diagnostic samples. The suite contains 43 distinct tests, including three integration tests executed in the dedicated InfluxDB job. No production database is used.

Please report model, gateway firmware, Grotter version and sanitized error logs when opening issues. Do not publish real device serials, passwords or private configuration.

## License

See [LICENSE](LICENSE). Growatt, Grott and Grafana are independent projects; Grotter is not affiliated with their maintainers.
