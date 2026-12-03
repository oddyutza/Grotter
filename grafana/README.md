# Grotter Solar Monitor V4

A portable Grafana dashboard for Grotter 0.3.1 or later, derived from the validated local V4 design. Uses Grafana's Dashboard schema v2 (export format used on Grafana 13.1); the generic variant has not yet been imported on a live instance. Older Grafana versions or Classic-only imports may require conversion.

## Import

1. Configure an InfluxDB datasource with **InfluxQL**, pointing to the database used by Grotter (default: `grottdb`).
2. In Grafana, choose **Dashboards → New → Import**, and upload [grotter-solar-monitor-v4.json](grotter-solar-monitor-v4.json).
3. Select the InfluxDB datasource in the dashboard's **InfluxDB** variable.
4. Set **Inverter serial** and **Logger serial** to the exact `[device]` values in your local `grotter.ini`. Set **Retention policy** to the policy used for writes (default `autogen`).
5. Save your dashboard and verify that recent points appear. Only enter trusted measurement identifiers (letters, digits, underscore or hyphen) and retention policy names; these variables are interpolated as raw InfluxQL identifiers.

No real serial numbers, instance-specific datasource UIDs, or environmental sensors from a particular installation are included.

## Features

| Section | Required Grotter data |
| --- | --- |
| Live Status | Core; smart_meter for load/import/export |
| Energy Today & Lifetime | Core; smart_meter for native import/export/load counters |
| Power Flow / PV Details | Core; smart_meter for load/import/export |
| Grid Quality | Core; power_quality for utilization |
| Inverter Health / Temperature | Core; diagnostics for extended readings |
| Collector Health | collector_metrics; optional feature statuses where enabled |
| Legacy Meter History (collapsed) | Historical Grott data and/or opt-in legacy_meter projection; offsets for aligned cumulative totals |

To populate the extended panels, enable `diagnostics`, `power_quality`, `smart_meter` (if supported by your hardware), and `collector_metrics` in the collector config. Legacy compatibility is optional; the main dashboard uses native FC04 counters and does not require legacy mode. The legacy row shows aligned totals only if offsets were configured, and historical meter power factor only if old Grott data exists. The native lifetime totals may differ from the physical meter and legacy aligned totals.

Live stats intentionally query the last three minutes, independent of dashboard time range. No recent data means **No data**, not zero. Historical panels use the selected time range; daily counters come from the inverter rather than reconstructing midnight totals. Nighttime telemetry depends on device/gateway availability. Poll duration is the entire collection cycle. Visual thresholds are not regulatory compliance or safety alarms. Estimated DC/AC efficiency may be affected by non-simultaneous sampling. Some optional panels may be empty when unsupported or disabled. The dashboard does not configure alerts.

The dashboard uses only Grafana built-in visualizations and one InfluxDB datasource. Site-specific room temperature, humidity and fan controls can be added independently. See [metric provenance](../docs/metrics.md) for units and limitations.

## Validation

The original local V4 has been imported successfully on one Grafana installation. This generic dashboard has been checked for JSON structure, unique panel IDs, grid bounds, overlapping positions, valid layout references, variable substitutions and removal of private identifiers. Live generic import and query execution remain to be verified.
