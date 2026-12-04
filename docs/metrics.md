# Metrics (0.3.1)

Numeric fields are integers; serial fields are strings. No tags are added to either legacy measurement. Optional measurements have the inverter serial as their name prefix, with the suffix listed below. No device serial or private network configuration is stored in this repository.

The core measurement retains the 31 legacy fields, including raw scaling. Optional fields use the documented input register addresses (FC04, zero-based, high word first). All seven optional blocks responded on a MIN-family installation; field semantics are not universally hardware-validated. A successful read, including zero, does not prove that the inverter implements a sensor. Do not treat these values as safety alarms without validating them against device behavior.

## Diagnostics: `_diagnostics`

| Field | Register | Interpretation |
| --- | --- | --- |
| inverter_state | 3000 low byte | 0 standby, 1 normal, 3 fault, 4 flash |
| inverter_mode | 3000 high byte | Detailed operating mode, raw |
| derating_mode | 3086 | Code, see below |
| pv_insulation_raw | 3087 | Unmodified 16-bit word |
| pv_insulation_valid | 3087 | 0 for suspected sentinel range 65530–65535; 1 otherwise (not a sensor capability guarantee) |
| pv_insulation_kohm | 3087 | kΩ, omitted for suspected sentinel values |
| dc_injection_r_raw / s / t | 3088–3090 | Raw; reported as tenths of mA in protocol transcription |
| gfci_current_raw | 3091 | Raw; reported as mA |
| dc_bus_voltage_raw | 3092 | Divide by 10 for V |
| boost_temperature_raw | 3095 | Tenths of °C; signed encoding unconfirmed |
| communication_temperature_raw | 3097 | Tenths of °C; signed encoding unconfirmed |
| positive_bus_voltage_raw | 3098 | Divide by 10 for V |
| negative_bus_voltage_raw | 3099 | Divide by 10 for V |
| standby_flags | 3104 | Bitmask: bit 0 off command, bit 1 low PV, bit 2 AC voltage/frequency outside range |
| fault_main_code | 3105 | Raw fault code |
| warning_main_code | 3106 | Raw warning code |
| fault_subcode | 3107 | Raw bitfield |
| warning_subcode | 3108 | Raw bitfield |
| start_delay_seconds | 3115 | Seconds |

DC injection field names are `dc_injection_r_raw`, `dc_injection_s_raw`, and `dc_injection_t_raw`.

Derating codes from protocol V1.24: 0 none; 1 high PV; 2 constant power; 3 high grid voltage; 4 high frequency; 5 DC source mode; 6 inverter temperature; 7 active power command; 8 load speed process; 9 reverse power over time; 10 internal temperature; 11 external temperature; 12 line impedance; 13 parallel anti-backflow; 14 local anti-backflow; 15 battery converter load priority; 16 CT error. Unknown codes remain raw. Confirm model-specific meanings before alerting.

An observed insulation value of 65530 (0xFFFA) matches a not-measured sentinel reported by [another Growatt integration](https://github.com/0xAHA/Growatt_ModbusTCP/blob/main/custom_components/growatt_modbus/growatt_modbus.py). Grotter conservatively suppresses the physical field for 65530–65535 while retaining the original word. This policy is provisional for register 3087; a valid flag does not certify insulation health. Use the flag and avoid filling missing values with zero or previous readings in dashboards.

## Power quality: `_power_quality`

| Field | Register | Interpretation |
| --- | --- | --- |
| reactive_power_raw | 3021–3022 | Raw 32-bit word pair; tenths of var reported, signedness unconfirmed |
| power_factor_raw | 3100 | Raw 0–20000, conversion not assumed |
| output_power_percent | 3101 | Reported percentage |
| max_output_power_raw | 3102–3103 | Divide by 10 for W when meaningful; zero observed during generation, do not interpret as a zero-watt limit |

## Smart meter: `_smart_meter`

Off by default. Enable only with a verified compatible meter or CT. Confirm import/export direction against the physical meter.

| Field | Register | Scale |
| --- | --- | --- |
| grid_import_power_raw | 3041–3042 | /10 W |
| grid_export_power_raw | 3043–3044 | /10 W |
| load_power_raw | 3045–3046 | /10 W |
| grid_import_energy_today_raw | 3067–3068 | /10 kWh |
| grid_import_energy_total_raw | 3069–3070 | /10 kWh |
| grid_export_energy_today_raw | 3071–3072 | /10 kWh |
| grid_export_energy_total_raw | 3073–3074 | /10 kWh |
| load_energy_today_raw | 3075–3076 | /10 kWh |
| load_energy_total_raw | 3077–3078 | /10 kWh |

## Legacy meter: datalogserial

Opt-in with `smart_meter = true` and `legacy_meter = true`. The output is a partial Grott T060120-compatible point in the logger serial measurement, with no tags and the configured retention policy. No extra Modbus requests.

| Legacy field | Source | Stored unit |
| --- | --- | --- |
| pos_act_power | 3041–3042 minus 3043–3044 | signed 0.1 W |
| rev_act_power | Same signed net power | signed 0.1 W |
| pos_rev_act_power | Same signed net power | signed 0.1 W |
| voltage_l1 | 3026, inverter-side voltage | 0.1 V |
| frequency | 3025, inverter-side frequency, (raw + 5) // 10 | 0.1 Hz |
| pos_act_energy | 3069–3070 + configured import offset (optional) | 0.1 kWh |
| rev_act_energy | 3073–3074 + configured export offset (optional) | 0.1 kWh |
| pvserial / datalogserial | Configuration | string |

Positive is import; negative is export. The three aliases intentionally contain identical signed values, preserving the historical Grott convention (rather than clamping them independently). Import and transient negative net-power readings have been observed on the tested zero-export installation; the negative export mapping is also tested synthetically. Sustained export on an installation configured to export has not been validated.

If either power field is missing, all three aliases are omitted. Voltage and frequency can still be written from the successful core read. A failed core read prevents this legacy point from being written. No stale samples or invented zeros are inserted.

The physical meter's power factor, phase currents, apparent/reactive power and other phase voltages are not supplied. Cumulative import/export fields are opt-in independently through signed integer `legacy_import_energy_offset` and `legacy_export_energy_offset` in `[features]`. Blank means omitted; zero means use the raw inverter counter as-is. The output is raw FC04 plus offset, not a physical meter reading. Missing reads or adjusted totals outside the nonnegative signed 64-bit range are omitted. Raw counters remain unchanged in the extended measurement. Offsets align historical baselines but do not recover gaps, resolve measurement discrepancies or automatically handle counter resets/wraparound. Historical legacy fields are not deleted or rewritten. Verify provenance and nighttime availability before using the legacy output for billing or alerts.

## Collector health: `_collector`

| Field | Meaning |
| --- | --- |
| modbus_up | 1 if all core register blocks succeeded, else 0 |
| core_write_ok | 1 if core InfluxDB write succeeded, else 0 |
| modbus_poll_duration_ms | Elapsed cycle time before health write; includes DB writes, optional reads and inter-request delays |
| modbus_errors_total | Cumulative failed core read cycles since process start |
| optional_errors_total | Cumulative failed optional read blocks since process start |
| influx_errors_total | Cumulative failed database writes since process start, including prior health writes |
| inverter_last_success | Unix seconds of last successful core read; 0 before first success |
| diagnostics_up / power_quality_up / smart_meter_up | 1 if all blocks in the enabled group succeeded, 0 otherwise |
| diagnostics_failed_blocks / power_quality_failed_blocks / smart_meter_failed_blocks | Failed blocks in this cycle |
| legacy_meter_power_up | 1 when both import and export readings are available; 0 otherwise |
| legacy_meter_write_ok | 1 when the legacy point was written, including partial voltage/frequency points; 0 otherwise |
| legacy_meter_energy_up | Present when at least one energy offset is configured; 1 when all configured energy fields are available; 0 otherwise |
| legacy_meter_up | 1 when the legacy point was written with power and all configured energy fields; 0 otherwise |

Group status is absent if disabled or if no core sample was available. Legacy meter health is present whenever legacy mode is enabled, including core failures. Successful optional fields are written independently of failures in other blocks. Health is attempted even when the inverter is offline; database failure may prevent the health point itself from arriving. Counters reset on process restart. Read failure counters count exhausted block/cycle failures, not recovered retry attempts; recovered attempts are logged in journald. For monitoring use a no-data alert as well as an explicit modbus_up alert; nighttime inverter sleep may be expected.

## Grafana suggestions

- Correlate derating mode with core grid voltage, temperature, output power and maximum output power.
- Track fault/warning codes as state timelines and inspect changes rather than treating raw codes as continuous values.
- Derive DC-to-AC efficiency from core values only when DC power is sufficiently high; use AC/DC × 100 and treat transient values as estimates.
- Plot core power loss as (DC raw − AC raw)/10 W; do not assume negative transient values are physical losses.
- Derive percentage of rated power with a known device-specific rated wattage.
- Use last-success and missing-data alerts for collector availability.

## Sources

- [Growatt 3000-range register map](https://mbmap.nobrega.me/devices/growatt/min-mic-mod/)
- [Growatt V1.24 protocol transcription](https://voltrus.id/registers/growatt/inverter-modbus-rtu-protocol-ii/)
- [Grott project](https://github.com/johanmeijer/grott) for legacy field compatibility.

## MIN TL-XH fault and warning labels

The dashboard uses compact, model-specific labels based on the [Growatt MIN 2500–6000TL-XH installation and operation manual (GR-UM-171-A-02, sections 11.2–11.4, printed pages 47–49)](https://growatt.tech/wp-content/uploads/shared-files/MIN-2500-6000TL-XH-User-Manual-EN-202201.pdf#page=27). These are OLED/display error and warning codes. The Modbus V1.24 register map identifies FC04 registers 3105 and 3106 as the fault and warning main codes, but equivalence to the displayed codes for nonzero readings has not been validated on hardware. Labels are provisional interpretations for this series, not a universal Growatt fault dictionary. Verify against the device and its model-specific documentation; remove the value mappings for other series if not verified. Do not use these labels as safety alarms or repair instructions.

Fault and warning values use separate mappings: the same number can mean different things. Unmapped values remain numeric; a missing reading is not a zero code. Raw values and subcodes in InfluxDB are unchanged. Historical numeric plots retain their original series; field-specific mappings are provided for formatted values in tooltips/legend where supported by Grafana.

### Fault main code (3105)

| Code | Dashboard label | Meaning |
| --- | --- | --- |
| 0 | None | No code reported |
| 201 | 201 · Leakage high | Excess leakage current |
| 202 | 202 · PV overvoltage | Excessive DC input voltage |
| 203 | 203 · PV insulation | Insulation problem on PV side |
| 300 | 300 · Grid voltage | AC grid voltage outside allowed limits |
| 302 | 302 · No AC grid | Missing AC connection |
| 303 | 303 · PE voltage | Excessive neutral-to-protective-earth voltage |
| 304 | 304 · Grid frequency | AC grid frequency outside allowed limits |
| 402 | 402 · DC injection | Excess DC component in output current |
| 404 | 404 · Bus sampling | DC bus sampling failure |
| 405 | 405 · Relay fault | Relay failure |
| 407 | 407 · Self-test failed | Automatic test unsuccessful |
| 408 | 408 · Overtemp | Excessive temperature |
| 409 | 409 · Bus overvoltage | Excessive DC bus voltage |
| 411 | 411 · DSP/M3 comms | Communication failure between DSP and M3 |
| 414 | 414 · EEPROM fault | EEPROM failure |
| 417 | 417 · DSP/M3 mismatch | Disagreement between DSP and redundant M3 measurements |
| 420 | 420 · GFCI fault | Ground-fault current interrupter failure |

### Warning main code (3106)

| Code | Dashboard label | Meaning |
| --- | --- | --- |
| 0 | None | No code reported |
| 203 | 203 · PV short | Short circuit in PV1 or PV2 |
| 204 | 204 · Dry contact | Dry-contact function abnormal |
| 205 | 205 · PV boost fault | PV1/PV2 boost stage failure |
| 207 | 207 · USB overcurrent | Excess USB current |
| 401 | 401 · Meter comms | Communication problem between inverter and meter |
| 404 | 404 · EEPROM warning | EEPROM abnormality |
| 405 | 405 · Firmware mismatch | Inconsistent firmware versions |


## Observed standby behavior (MIN TL-XH installation)

In a 12-hour overnight interval on one installation, 718 of 719 recorded core polling cycles succeeded. The inverter reported status 0 (standby); core grid voltage remained 234.3 V throughout and frequency was 0 Hz, although smart-meter import/load continued to vary. Total DC bus was 0, positive bus raw 500 (50 V), negative bus 0 and insulation raw 0 at the sampled hourly endpoints. These are reported words, not independently verified electrical measurements. Do not infer a real grid outage, live DC bus voltage, or healthy insulation from these values. Legacy voltage/frequency projected by Grotter use the same inverter registers. V4.7 presentation filters AC chart points with zero/missing same-point frequency and limits positive DC bus/insulation display to Normal (state 1). Live diagnostic cards use the newest point in the freshness window before applying the state filter; they must not display an older Normal point during standby. Historical data, collector schema and polling are unchanged. Other models may behave differently; absence of a plotted value is not proof of an outage.

The next morning the inverter reported Normal (state 1). Read-only network and device discovery succeeded, including inverter identity, rated power, firmware and all four core and seven optional blocks. This confirms readability on the tested installation only, not universal sensor support. The local V4.7 dashboard was subsequently confirmed by the operator. The portable standby queries also passed isolated InfluxDB 1.8.10 regression tests.
