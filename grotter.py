#!/usr/bin/env python3
"""Read Growatt input registers and publish Grott-compatible InfluxDB 1.x points."""

import argparse
import base64
import configparser
import json
import itertools
import logging
import math
import socket
import struct
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from typing import Optional

VERSION = "0.3.1"
LOG = logging.getLogger("grotter")
TRANSACTIONS = itertools.count(1)

# Growatt MIN TL-X / TL-XH, input registers (FC04).
# Keep Grott's raw integer fields, including its legacy spelling.
# Each entry is (zero-based register address, number of 16-bit words).
FIELDS = {
    "pvstatus": (3000, 1),
    "pvpowerin": (3001, 2),
    "pv1voltage": (3003, 1),
    "pv1current": (3004, 1),
    "pv1watt": (3005, 2),
    "pv2voltage": (3007, 1),
    "pv2current": (3008, 1),
    "pv2watt": (3009, 2),
    "pvpowerout": (3023, 2),
    "pvfrequentie": (3025, 1),
    "pvgridvoltage": (3026, 1),
    "pvgridcurrent": (3027, 1),
    "pvgridpower": (3028, 2),
    "pvgridvoltage2": (3030, 1),
    "pvgridcurrent2": (3031, 1),
    "pvgridpower2": (3032, 2),
    "pvgridvoltage3": (3034, 1),
    "pvgridcurrent3": (3035, 1),
    "pvgridpower3": (3036, 2),
    "totworktime": (3047, 2),
    "pvenergytoday": (3049, 2),
    "pvenergytotal": (3051, 2),
    "epvtotal": (3053, 2),
    "epv1today": (3055, 2),
    "epv1total": (3057, 2),
    "epv2today": (3059, 2),
    "epv2total": (3061, 2),
    "pvtemperature": (3093, 1),
    "pvipmtemperature": (3094, 1),
}
BLOCKS = ((3000, 11), (3023, 15), (3047, 16), (3093, 2))

# Optional profiles: (address, count, {field: (address, words)}).
# Raw integer units are documented in docs/metrics.md. No assumed signedness
# or undocumented scale is applied to optional registers.
OPTIONAL = {
    "diagnostics": (
        (3086, 14, {
            "derating_mode": (3086, 1),
            "pv_insulation_raw": (3087, 1),
            "dc_injection_r_raw": (3088, 1),
            "dc_injection_s_raw": (3089, 1),
            "dc_injection_t_raw": (3090, 1),
            "gfci_current_raw": (3091, 1),
            "dc_bus_voltage_raw": (3092, 1),
            "boost_temperature_raw": (3095, 1),
            "communication_temperature_raw": (3097, 1),
            "positive_bus_voltage_raw": (3098, 1),
            "negative_bus_voltage_raw": (3099, 1),
        }),
        (3104, 5, {
            "standby_flags": (3104, 1),
            "fault_main_code": (3105, 1),
            "warning_main_code": (3106, 1),
            "fault_subcode": (3107, 1),
            "warning_subcode": (3108, 1),
        }),
        (3115, 1, {"start_delay_seconds": (3115, 1)}),
    ),
    "power_quality": (
        (3021, 2, {"reactive_power_raw": (3021, 2)}),
        (3100, 4, {
            "power_factor_raw": (3100, 1),
            "output_power_percent": (3101, 1),
            "max_output_power_raw": (3102, 2),
        }),
    ),
    "smart_meter": (
        (3041, 6, {
            "grid_import_power_raw": (3041, 2),
            "grid_export_power_raw": (3043, 2),
            "load_power_raw": (3045, 2),
        }),
        (3067, 12, {
            "grid_import_energy_today_raw": (3067, 2),
            "grid_import_energy_total_raw": (3069, 2),
            "grid_export_energy_today_raw": (3071, 2),
            "grid_export_energy_total_raw": (3073, 2),
            "load_energy_today_raw": (3075, 2),
            "load_energy_total_raw": (3077, 2),
        }),
    ),
}


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    unit: int
    timeout: float
    interval: float
    request_delay: float
    pvserial: str
    datalogserial: str
    influx_url: str
    database: str
    username: str
    password: str
    retention_policy: str
    diagnostics: bool = True
    power_quality: bool = True
    smart_meter: bool = False
    collector_metrics: bool = True
    optional_timeout: float = 5
    retries: int = 2
    retry_delay: float = 2
    legacy_meter: bool = False
    legacy_import_energy_offset: Optional[int] = None
    legacy_export_energy_offset: Optional[int] = None

    @classmethod
    def load(cls, path):
        parser = configparser.ConfigParser(interpolation=None)
        with open(path, encoding="utf-8") as file:
            parser.read_file(file)
        m, d, i = parser["modbus"], parser["device"], parser["influxdb"]
        def energy_offset(key):
            value = parser.get("features", key, fallback="").strip()
            return int(value) if value else None

        cfg = cls(
            m["host"].strip(), m.getint("port", 502), m.getint("unit_id", 1),
            m.getfloat("timeout", 15), m.getfloat("interval", 60),
            m.getfloat("request_delay", 1),
            d["pvserial"].strip(), d["datalogserial"].strip(),
            i.get("url", "http://127.0.0.1:8086").rstrip("/"),
            i.get("database", "grottdb").strip(),
            i.get("username", ""), i.get("password", ""),
            i.get("retention_policy", "").strip(),
            parser.getboolean("features", "diagnostics", fallback=True),
            parser.getboolean("features", "power_quality", fallback=True),
            parser.getboolean("features", "smart_meter", fallback=False),
            parser.getboolean("features", "collector_metrics", fallback=True),
            m.getfloat("optional_timeout", 5),
            m.getint("retries", 2),
            m.getfloat("retry_delay", 2),
            parser.getboolean("features", "legacy_meter", fallback=False),
            energy_offset("legacy_import_energy_offset"),
            energy_offset("legacy_export_energy_offset"),
        )
        if not cfg.host or not 1 <= cfg.port <= 65535 or not 1 <= cfg.unit <= 247:
            raise ValueError("Invalid Modbus host, port or unit ID")
        if not 0 <= cfg.retries <= 3:
            raise ValueError("retries must be between 0 and 3")
        for value, minimum, name in (
            (cfg.timeout, 1, "timeout"), (cfg.interval, 10, "interval"),
            (cfg.request_delay, 0, "request_delay"),
            (cfg.optional_timeout, 1, "optional_timeout"),
            (cfg.retry_delay, 0, "retry_delay"),
        ):
            if not math.isfinite(value) or value < minimum:
                raise ValueError("Invalid " + name)
        for value in (cfg.pvserial, cfg.datalogserial, cfg.database):
            if not value or any(c in value for c in "\r\n"):
                raise ValueError("Serials and database must be nonempty single-line values")
        for offset in (cfg.legacy_import_energy_offset, cfg.legacy_export_energy_offset):
            if offset is not None:
                if not cfg.legacy_meter:
                    raise ValueError("Legacy energy offsets require legacy_meter = true")
                if not -(2**63) <= offset <= 2**63 - 1:
                    raise ValueError("Legacy energy offset outside signed 64-bit range")
        if cfg.legacy_meter:
            if not cfg.smart_meter:
                raise ValueError("legacy_meter requires smart_meter = true")
            reserved = {cfg.pvserial} | {
                cfg.pvserial + "_" + suffix
                for suffix in (*OPTIONAL, "collector")
            }
            if cfg.datalogserial in reserved:
                raise ValueError("legacy_meter measurement collides with inverter telemetry")
        url = urllib.parse.urlsplit(cfg.influx_url)
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError("InfluxDB URL must be an HTTP(S) base URL without credentials")
        return cfg


class ModbusError(Exception):
    pass


class ModbusException(ModbusError):
    def __init__(self, code, address):
        self.code = code
        super().__init__("FC04 exception {} at register {}".format(code, address))


def recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ModbusError("Connection closed before complete response")
        data.extend(chunk)
    return bytes(data)


def read_input(cfg, address, count, transaction=1):
    if not 1 <= count <= 125 or not 0 <= address <= 65536 - count:
        raise ValueError("Invalid register range")
    request = struct.pack(">HHHBBHH", transaction, 0, 6, cfg.unit, 4, address, count)
    # A fresh connection per block matches the tested ShineWiFi behavior.
    with socket.create_connection((cfg.host, cfg.port), timeout=cfg.timeout) as sock:
        sock.sendall(request)
        tid, protocol, length, unit = struct.unpack(">HHHB", recv_exact(sock, 7))
        if (tid != transaction or protocol != 0 or unit != cfg.unit
                or not 3 <= length <= 253):
            raise ModbusError(
                "Invalid MBAP response header at register {}: tid={} expected={} "
                "protocol={} length={} unit={} expected_unit={}".format(
                    address, tid, transaction, protocol, length, unit, cfg.unit)
            )
        pdu = recv_exact(sock, length - 1)
    if pdu[0] == 0x84 and len(pdu) == 2:
        raise ModbusException(pdu[1], address)
    if len(pdu) != 2 + count * 2 or pdu[0] != 4 or pdu[1] != count * 2:
        raise ModbusError(
            "Invalid FC04 response at register {}: tid={} expected_bytes={} "
            "received_bytes={} pdu={}".format(
                address, transaction, count * 2 + 2, len(pdu), pdu[:32].hex())
        )
    return struct.unpack(">{}H".format(count), pdu[2:])


def read_block(cfg, address, count):
    """Retry transient failures on fresh connections with distinct transaction IDs."""
    for attempt in range(cfg.retries + 1):
        transaction = (next(TRANSACTIONS) - 1) % 65535 + 1
        try:
            values = read_input(cfg, address, count, transaction=transaction)
        except (OSError, ModbusError) as exc:
            # Illegal function/address/value: retries cannot fix unsupported requests.
            if isinstance(exc, ModbusException) and exc.code in (1, 2, 3):
                raise
            if attempt == cfg.retries:
                raise
            LOG.warning("Modbus %s-%s attempt %s/%s failed: %s; retrying",
                        address, address + count - 1, attempt + 1,
                        cfg.retries + 1, exc)
            time.sleep(max(cfg.request_delay, cfg.retry_delay))
        else:
            if attempt:
                LOG.info("Modbus %s-%s recovered after %s retry(s)",
                         address, address + count - 1, attempt)
            return values


def decode_map(registers, mapping):
    fields = {}
    for name, (address, count) in mapping.items():
        raw = registers[address]
        if count == 2:
            raw = (raw << 16) | registers[address + 1]
        fields[name] = raw
    return fields


def decode(registers):
    fields = decode_map(registers, FIELDS)
    # Preserve the signed AC output field used by Grott.
    if fields["pvpowerout"] >= 0x80000000:
        fields["pvpowerout"] -= 0x100000000
    return fields


def collect(cfg):
    registers = {}
    for index, (address, count) in enumerate(BLOCKS):
        if index:
            time.sleep(cfg.request_delay)
        values = read_block(cfg, address, count)
        registers.update((address + offset, value) for offset, value in enumerate(values))
    fields = decode(registers)
    fields.update(pvserial=cfg.pvserial, datalogserial=cfg.datalogserial)
    return fields


def collect_optional(cfg, core):
    """Return successful optional fields and per-feature read status.

    One failed optional block never invalidates another block or the core.
    A valid response containing zero is not proof of sensor support.
    """
    groups, status = {}, {}
    opt_cfg = replace(cfg, timeout=min(cfg.timeout, cfg.optional_timeout))
    for group, blocks in OPTIONAL.items():
        if not getattr(cfg, group):
            continue
        fields = {}
        failures = 0
        for address, count, mapping in blocks:
            time.sleep(cfg.request_delay)
            try:
                values = read_block(opt_cfg, address, count)
                registers = {address + n: v for n, v in enumerate(values)}
                fields.update(decode_map(registers, mapping))
            except (OSError, ModbusError) as exc:
                failures += 1
                LOG.warning("%s registers %s-%s unavailable: %s",
                            group, address, address + count - 1, exc)
        status[group + "_up"] = int(failures == 0)
        status[group + "_failed_blocks"] = failures
        if group == "diagnostics":
            if "pv_insulation_raw" in fields:
                raw = fields["pv_insulation_raw"]
                # Conservative policy: the upper reserved-looking range is
                # suspected not-measured data, not a physical resistance.
                fields["pv_insulation_valid"] = int(raw < 65530)
                if fields["pv_insulation_valid"]:
                    fields["pv_insulation_kohm"] = raw
            fields["inverter_state"] = core["pvstatus"] & 0xff
            fields["inverter_mode"] = core["pvstatus"] >> 8
        if fields:
            groups[group] = fields
    return groups, status


def legacy_meter_fields(core, meter, import_energy_offset=None, export_energy_offset=None):
    """Project FC04 values into a *partial* Grott T060120 schema.

    The three legacy power aliases all retain the same signed value.
    Voltage and frequency originate at the inverter, not the physical meter.
    Never substitute inverter current, PF or reactive power. Cumulative energy
    uses FC04 counters only with explicit user-supplied migration offsets.
    """
    fields = {
        "pvserial": core["pvserial"],
        "datalogserial": core["datalogserial"],
        "voltage_l1": core["pvgridvoltage"],
        # Core is in hundredths of Hz; legacy is in tenths of Hz.
        "frequency": (core["pvfrequentie"] + 5) // 10,
    }
    if "grid_import_power_raw" in meter and "grid_export_power_raw" in meter:
        net = meter["grid_import_power_raw"] - meter["grid_export_power_raw"]
        fields.update(pos_act_power=net, rev_act_power=net, pos_rev_act_power=net)
    for target, source, offset in (
        ("pos_act_energy", "grid_import_energy_total_raw", import_energy_offset),
        ("rev_act_energy", "grid_export_energy_total_raw", export_energy_offset),
    ):
        if offset is None or source not in meter:
            continue
        total = meter[source] + offset
        if 0 <= total <= 2**63 - 1:
            fields[target] = total
        else:
            LOG.warning("Legacy energy %s outside valid integer range; omitted", target)
    return fields


def configured_legacy_energy_fields(cfg):
    return tuple(name for name, offset in (
        ("pos_act_energy", cfg.legacy_import_energy_offset),
        ("rev_act_energy", cfg.legacy_export_energy_offset),
    ) if offset is not None)


def project_legacy_meter(cfg, core, meter):
    return legacy_meter_fields(core, meter, cfg.legacy_import_energy_offset,
                               cfg.legacy_export_energy_offset)


def legacy_meter_status(cfg, fields):
    status = {"legacy_meter_power_up": int("pos_rev_act_power" in fields)}
    expected = configured_legacy_energy_fields(cfg)
    if expected:
        status["legacy_meter_energy_up"] = int(all(name in fields for name in expected))
    return status


def escape_key(value, field=False):
    value = value.replace("\\", "\\\\").replace(",", "\\,").replace(" ", "\\ ")
    return value.replace("=", "\\=") if field else value


def line_protocol(measurement, fields, timestamp_ns):
    items = []
    for key, value in fields.items():
        key = escape_key(key, field=True)
        if type(value) is int:
            items.append("{}={}i".format(key, value))
        elif isinstance(value, str):
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            if "\n" in escaped or "\r" in escaped:
                raise ValueError("String field must be single-line")
            items.append('{}="{}"'.format(key, escaped))
        else:
            raise TypeError("Unsupported InfluxDB field type")
    return "{} {} {}".format(escape_key(measurement), ",".join(items), timestamp_ns)


def write_influx(cfg, fields, timestamp_ns, measurement=None):
    params = {"db": cfg.database, "precision": "ns"}
    if cfg.retention_policy:
        params["rp"] = cfg.retention_policy
    url = cfg.influx_url + "/write?" + urllib.parse.urlencode(params)
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    if cfg.username or cfg.password:
        secret = "{}:{}".format(cfg.username, cfg.password).encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(secret).decode("ascii")
    payload = line_protocol(measurement or cfg.pvserial, fields, timestamp_ns).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=cfg.timeout) as response:
        if response.status != 204:
            raise RuntimeError("InfluxDB returned HTTP {}".format(response.status))


@dataclass
class CollectorState:
    modbus_errors_total: int = 0
    optional_errors_total: int = 0
    influx_errors_total: int = 0
    last_success: int = 0


def poll(cfg, state=None):
    if state is None:
        state = CollectorState()
    started = time.monotonic()
    timestamp = time.time_ns()
    health = {"modbus_up": 0, "core_write_ok": 0}
    core_error = None
    if cfg.legacy_meter:
        health.update(legacy_meter_status(cfg, {}))
        health.update(legacy_meter_write_ok=0, legacy_meter_up=0)
    try:
        try:
            fields = collect(cfg)
        except (OSError, ModbusError) as exc:
            state.modbus_errors_total += 1
            core_error = exc
        else:
            health["modbus_up"] = 1
            state.last_success = int(time.time())
            timestamp = time.time_ns()
            try:
                write_influx(cfg, fields, timestamp)
                health["core_write_ok"] = 1
            except Exception as exc:
                state.influx_errors_total += 1
                core_error = exc

            # Core point is committed before attempting optional registers.
            groups, status = collect_optional(cfg, fields)
            health.update(status)
            state.optional_errors_total += sum(
                value for key, value in status.items() if key.endswith("_failed_blocks")
            )
            for group, values in groups.items():
                try:
                    write_influx(cfg, values, time.time_ns(),
                                 measurement=cfg.pvserial + "_" + group)
                except Exception as exc:
                    state.influx_errors_total += 1
                    LOG.warning("%s database write failed: %s", group, exc)

            if cfg.legacy_meter:
                legacy = project_legacy_meter(cfg, fields, groups.get("smart_meter", {}))
                health.update(legacy_meter_status(cfg, legacy))
                try:
                    write_influx(cfg, legacy, time.time_ns(),
                                 measurement=cfg.datalogserial)
                    health["legacy_meter_write_ok"] = 1
                    health["legacy_meter_up"] = int(health["legacy_meter_power_up"]
                                                    and health.get("legacy_meter_energy_up", 1))
                except Exception as exc:
                    state.influx_errors_total += 1
                    LOG.warning("Legacy meter database write failed: %s", exc)

            if health["core_write_ok"]:
                LOG.info("OK | DC %.1f W | AC %.1f W | Grid %.1f V | Today %.1f kWh | Total %.1f kWh",
                         fields["pvpowerin"] / 10, fields["pvpowerout"] / 10,
                         fields["pvgridvoltage"] / 10, fields["pvenergytoday"] / 10,
                         fields["pvenergytotal"] / 10)
    finally:
        if cfg.collector_metrics:
            health.update(
                modbus_poll_duration_ms=int((time.monotonic() - started) * 1000),
                modbus_errors_total=state.modbus_errors_total,
                optional_errors_total=state.optional_errors_total,
                influx_errors_total=state.influx_errors_total,
                inverter_last_success=state.last_success,
            )
            try:
                write_influx(cfg, health, time.time_ns(),
                             measurement=cfg.pvserial + "_collector")
            except Exception as exc:
                state.influx_errors_total += 1
                LOG.warning("Collector metrics write failed: %s", exc)
    if core_error is not None:
        raise core_error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--config", default="/etc/grotter/grotter.ini")
    parser.add_argument("--version", action="version", version=VERSION)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true", help="Read and print; no database write")
    mode.add_argument("--once", action="store_true", help="Read and write one point")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        cfg = Config.load(args.config)
    except (OSError, ValueError, KeyError, configparser.Error) as exc:
        LOG.error("Configuration error: %s", exc)
        return 2
    LOG.info("Grotter %s | Modbus %s:%s unit %s | interval %ss",
             VERSION, cfg.host, cfg.port, cfg.unit, cfg.interval)
    try:
        if args.test:
            fields = collect(cfg)
            groups, status = collect_optional(cfg, fields)
            result = {"core": fields, **groups, "optional_status": status}
            if cfg.legacy_meter:
                legacy = project_legacy_meter(cfg, fields, groups.get("smart_meter", {}))
                result["legacy_meter"] = legacy
                status.update(legacy_meter_status(cfg, legacy))
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.once:
            poll(cfg)
            return 0
        state = CollectorState()
        while True:
            start = time.monotonic()
            try:
                poll(cfg, state)
            except Exception as exc:
                LOG.error("Collection or write failed: %s", exc)
            time.sleep(max(5, cfg.interval - (time.monotonic() - start)))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        LOG.error("Collection or write failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
