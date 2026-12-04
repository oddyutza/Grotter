# Grotter Solar Monitor V4.7

A portable Grafana dashboard for Grotter 0.3.1 or later, derived from the local V4.7 design. Uses Grafana's Dashboard schema v2 (export format used on Grafana 13.1); the generic variant has not yet been imported on a live instance. Older Grafana versions or Classic-only imports may require conversion.

## Import

1. Configure an InfluxDB datasource with **InfluxQL**, pointing to the database used by Grotter (default: `grottdb`).
2. In Grafana, choose **Dashboards → New → Import**, and upload [grotter-solar-monitor-v4.json](grotter-solar-monitor-v4.json).
3. Select the InfluxDB datasource in the dashboard's **InfluxDB** variable.
4. Set **Inverter serial** and **Logger serial** to the exact `[device]` values in your local `grotter.ini`. Set **Retention policy** to the policy used for writes (default `autogen`).
5. Enter your **Import tariff**, **Export tariff** and **Currency**. Defaults (0.30, 0.00 and EUR) are illustrative only; use your actual rates in the same currency. Use a nonnegative decimal with a dot. The currency is shown in financial panel titles and is a label, not a conversion.
6. Save your dashboard and verify that recent points appear. Only enter trusted measurement identifiers (letters, digits, underscore or hyphen) and retention policy names; these variables are interpolated as raw InfluxQL identifiers.

No real serial numbers, instance-specific datasource UIDs, or environmental sensors from a particular installation are included.

## Features

| Section | Required Grotter data |
| --- | --- |
| Live Status | Core; smart_meter for load/import/export |
| Energy Today & Lifetime | Core; smart_meter for native import/export/load counters |
| Energy Balance (selected range) | Core AC cumulative energy; smart_meter for import/export/load |
| Energy Economics (selected range) | smart_meter cumulative import/export/load, configured tariffs |
| Power Flow / PV Details | Core; smart_meter for load/import/export |
| Grid Quality | Core; power_quality for utilization |
| Inverter Health / Temperature | Core; diagnostics for extended readings |
| Collector Health | collector_metrics; optional feature statuses where enabled |
| Legacy Meter History (collapsed) | Historical Grott data and/or opt-in legacy_meter projection; offsets for aligned cumulative totals |

To populate the extended panels, enable `diagnostics`, `power_quality`, `smart_meter` (if supported by your hardware), and `collector_metrics` in the collector config. Legacy compatibility is optional; the main dashboard uses native FC04 counters and does not require legacy mode. The legacy row shows aligned totals only if offsets were configured, and historical meter power factor only if old Grott data exists. The native lifetime totals may differ from the physical meter and legacy aligned totals.

Live stats intentionally query the last three minutes, independent of dashboard time range. No recent data means **No data**, not zero. Historical panels use the selected time range; daily counters come from the inverter rather than reconstructing midnight totals. Nighttime telemetry depends on device/gateway availability. Poll duration is the entire collection cycle. Visual thresholds are not regulatory compliance or safety alarms. Estimated DC/AC efficiency may be affected by non-simultaneous sampling. Some optional panels may be empty when unsupported or disabled. The dashboard does not configure alerts.

The dashboard uses only Grafana built-in visualizations and one InfluxDB datasource. Site-specific room temperature, humidity and fan controls can be added independently. See [metric provenance](../docs/metrics.md) for units and limitations.

## Energy Balance & Economics

These 10 panels use the dashboard time selector, unlike the live Today cards. The energy quantities are calculated from the difference between the first and last available cumulative samples inside the selected range. Raw counters are in 0.1 kWh units. The PV balance card uses the core AC production counter; the other balance and financial cards use native FC04 smart-meter counters (no legacy offsets required).

- Grid cost = imported energy × import tariff.
- Solar savings = (household consumption − imported energy) × import tariff.
- Without solar = household consumption × import tariff.
- Export revenue = exported energy × export tariff.
- Energy independence = estimated solar self-use / household consumption × 100.
- Solar self-consumption = estimated solar self-use / (estimated solar self-use + export) × 100.

V4.4 uses six financial/efficiency cards rather than eight. Net energy cost and total solar benefit can be derived from the displayed figures (grid cost minus export revenue; solar savings plus export revenue), so they are not duplicated as separate cards.

Solar self-use and counterfactual costs assume no battery or other behind-the-meter generation. These estimates are not a bill: fixed charges are excluded, and the configured flat tariffs apply uniformly across the selected range. There is no historical tariff schedule or currency conversion. Import/export tariff values are interpolated as numeric expressions; enter only trusted nonnegative decimal values.

At least two samples per required counter are needed. Negative deltas, obvious counter-range inconsistencies and invalid ratio denominators produce no result. Some counter resets can escape detection. Data gaps and exact time boundaries are not reconstructed or interpolated. Core production history may extend further back than native smart-meter history; compare balance quantities only where their coverage is comparable. A short interval is subject to 0.1 kWh counter quantization. No data does not mean zero energy.

## Fault and warning labels

V4.5 keeps the existing panel dimensions and raw queries while adding compact, separate mappings for fault and warning main codes from the MIN 2500–6000TL-XH manual. See [the complete code reference and scope](../docs/metrics.md#min-tl-xh-fault-and-warning-labels). Nonzero Modbus-to-display equivalence is not hardware-validated; verify the codes on your model. Other Growatt families may differ. Unknown codes remain numeric and missing readings remain missing.

## Grid voltage colors — Romania (ANRE)

The native and legacy grid-voltage charts use the Romanian 230 V low-voltage reference bands, based on ANRE Order 46/2021, art. 25(2): 95% of 10-minute averaged values within 207–241.5 V and all such values within 195.5–253 V in any week, under normal operating conditions excluding interruptions, at the point of delivery.

| Color | Sample voltage (0.1 V resolution) |
| --- | --- |
| Green | 207–241.5 V |
| Orange | 195.5–206.9 V or 241.6–253 V |
| Red | Below 195.5 V or above 253 V |

These are **visual reference thresholds**, not a regulatory compliance test. Charts show sampled inverter/meter values, not the mandated 10-minute averages or a certified measurement at the point of delivery. Adjust thresholds to the applicable jurisdiction and nominal voltage outside Romania. See [ANRE standard, art. 25](https://lege6.ro/app/document/haydsnjvgm4a/art-25-calitatea-curbei-de-tensiune-ordin-46-2021?_fl=1&dp=gm4tqmjug4ztmoi).

## Standby data quality

On the tested MIN installation, standby core voltage froze at its last value and frequency became zero, while meter import/load remained available. V4.7 filters native and legacy AC quality plots using positive same-point frequency (missing/zero excluded), and connects only short gaps (3-minute threshold) in the native voltage and frequency charts; legacy charts do not connect missing values. Positive DC bus history also uses a 3-minute connection threshold. Longer gaps remain disconnected at sufficiently fine chart resolution; coarse time buckets can obscure short state changes. This deliberately suppresses zero-frequency points; chart gaps are not a grid-outage indicator. Positive DC bus history is limited to Normal state; the live DC bus and insulation cards select the newest diagnostic point before applying the state filter. They show no data in standby, not the unverified 50 V/zero insulation reported by the inverter. Raw fields, fault/warning codes, energy, meter and collector panels are unchanged. See [observed standby behavior](../docs/metrics.md#observed-standby-behavior-min-tl-xh-installation).

## Validation

The site-specific V4.7 dashboard was imported and confirmed by the operator on 2026-12-04, including the three-minute connection threshold in the three native charts. The portable V4.7 dashboard contains 55 panels, 11 rows, 73 queries and seven configurable variables. It excludes site-specific environmental sensors and uses only the configured InfluxDB datasource. CI checks layout, unique panel IDs, grid bounds, layout references, datasource references and standby filter structure. A separate InfluxDB 1.8.10 integration job successfully executes the native and legacy AC filters, positive DC bus history, and live diagnostic queries against synthetic standby, normal and missing-field cases. Generic dashboard import and variable interpolation on a live Grafana instance have not yet been confirmed. Nonzero fault/warning labels remain provisional; no independent electrical or billing-grade validation is claimed.
