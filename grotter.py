#!/usr/bin/env python3
"""Read Growatt input registers and publish Grott-compatible InfluxDB 1.x points."""

import argparse
import base64
import configparser
import json
import itertools
import io
import ipaddress
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
import logging
import math
import socket
import struct
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from typing import Optional

VERSION = "0.4.0"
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



# Discovery is deliberately separate from the production polling path.
# Only FC03 and FC04 are allowed; never write a device register.
LOCAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in
                       ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))
MAX_SCAN_ADDRESSES = 1024
MAX_IDENTITY_PROBES = 32


def local_network(subnet):
    network = ipaddress.ip_network(subnet, strict=False)
    if (network.version != 4
            or not any(network.subnet_of(n) for n in LOCAL_NETWORKS)):
        raise ValueError("Scan requires a private or link-local IPv4 subnet")
    if network.num_addresses > MAX_SCAN_ADDRESSES:
        raise ValueError("Subnet too large; specify an authorized /22 or smaller with --subnet")
    return network


def ip_json(*args):
    try:
        result = subprocess.run(["ip", "-j", "-4", *args], check=True,
                                capture_output=True, text=True, timeout=5)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Cannot determine Linux IPv4 network; use --subnet") from exc


def default_network():
    routes = [r for r in ip_json("route", "show", "default")
              if r.get("gateway") and r.get("dev")]
    if not routes:
        raise ValueError("No IPv4 default gateway; use --subnet")
    metric = min(r.get("metric", 0) for r in routes)
    best = [r for r in routes if r.get("metric", 0) == metric]
    if len(best) != 1:
        raise ValueError("Ambiguous default routes; use --subnet")
    route = best[0]
    gateway = ipaddress.IPv4Address(route["gateway"])
    interfaces = []
    for link in ip_json("addr", "show", "dev", route["dev"]):
        for addr in link.get("addr_info", []):
            if addr.get("family") == "inet":
                interface = ipaddress.IPv4Interface(
                    "{}/{}".format(addr["local"], addr["prefixlen"]))
                if gateway in interface.network:
                    interfaces.append(interface)
    if route.get("prefsrc"):
        interfaces = [i for i in interfaces if str(i.ip) == route["prefsrc"]]
    networks = {i.network for i in interfaces}
    if len(networks) != 1:
        raise ValueError("Default interface subnet is ambiguous; use --subnet")
    network = local_network(str(next(iter(networks))))
    return network, {"interface": route["dev"], "gateway": str(gateway)}


def discovery_host(host):
    address = ipaddress.IPv4Address(host)
    if not (address.is_loopback or any(address in n for n in LOCAL_NETWORKS)):
        raise ValueError("Discovery requires an authorized local IPv4 address")
    return str(address)


class DiscoveryException(ModbusError):
    """A valid Modbus exception response, not a framing failure."""


def discovery_read(host, port, unit, fc, address, count, timeout):
    if fc not in (3, 4) or not 1 <= count <= 125 or not 0 <= address <= 65536 - count:
        raise ValueError("Invalid read-only discovery request")
    tid = (next(TRANSACTIONS) - 1) % 65535 + 1
    request = struct.pack(">HHHBBHH", tid, 0, 6, unit, fc, address, count)
    deadline = time.monotonic() + timeout
    with socket.create_connection((host, port), timeout=timeout) as sock:
        def receive(size):
            data = bytearray()
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Discovery response deadline exceeded")
                sock.settimeout(remaining)
                chunk = sock.recv(size - len(data))
                if not chunk:
                    raise ModbusError("Incomplete discovery response")
                data.extend(chunk)
            return bytes(data)
        sock.sendall(request)
        rt, protocol, length, uid = struct.unpack(">HHHB", receive(7))
        if (rt != tid or protocol != 0 or uid != unit
                or not 3 <= length <= 253):
            raise ModbusError("Invalid discovery MBAP header")
        pdu = receive(length - 1)
    if len(pdu) == 2 and pdu[0] == (fc | 0x80):
        raise DiscoveryException("FC{} exception {} at {}".format(fc, pdu[1], address))
    if len(pdu) != 2 + count * 2 or pdu[0] != fc or pdu[1] != count * 2:
        raise ModbusError("Unexpected FC{} discovery response at {}".format(fc, address))
    return struct.unpack(">{}H".format(count), pdu[2:])


def discovery_serial(words):
    raw = struct.pack(">{}H".format(len(words)), *words)
    try:
        serial = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ModbusError("Invalid inverter serial encoding") from exc
    if not re.fullmatch(r"[A-Z0-9]{10}", serial) or len(set(serial)) == 1:
        raise ModbusError("Unrecognized inverter serial")
    return serial


def discover_device(host, port=502, unit=1, timeout=5, full=True):
    host = discovery_host(host)
    result = {"host": host, "port": port, "unit_id": unit,
              "status": "unconfirmed", "datalogserial": None}
    def read(fc, address, count):
        # Pace requests and retry one transient framing/socket error. Do not
        # retry protocol exceptions (unsupported address/function, etc.).
        for attempt in range(2):
            time.sleep(2)
            try:
                return discovery_read(host, port, unit, fc, address, count, timeout)
            except (OSError, ModbusError) as exc:
                if attempt or isinstance(exc, DiscoveryException):
                    raise
    try:
        serial = discovery_serial(read(3, 23, 5))
        result["pvserial"] = serial  # identity evidence, not proof of compatibility
        info = read(3, 6, 9)
        rated = ((info[0] << 16) | info[1]) / 10.0
        if not 100 <= rated <= 100000:
            raise ModbusError("Implausible rated power for this profile")
        first = read(4, *BLOCKS[0])
        if (first[0] & 0xff) not in (0, 1, 3, 4):
            raise ModbusError("Unrecognized inverter state")
        # A valid-looking serial and multiple independent block reads are
        # evidence of profile compatibility, not manufacturer authentication.
        fw = struct.pack(">3H", *info[3:6]).rstrip(b"\x00")
        result.update(status="profile_candidate", pvserial=serial, rated_power_va=rated,
                      inverter_firmware=fw.decode("ascii", errors="replace"),
                      control_firmware_raw=struct.pack(">3H", *info[6:9]).hex(),
                      inverter_state=first[0] & 0xff)
        if not full:
            return result
        for address, count in BLOCKS[1:]:
            read(4, address, count)
        result["status"] = "profile_compatible"
    except (OSError, ModbusError) as exc:
        result.update(error=str(exc))
        return result

    capabilities = {}
    for group, blocks in OPTIONAL.items():
        failures = []
        for address, count, _ in blocks:
            try:
                read(4, address, count)
            except (OSError, ModbusError) as exc:
                failures.append({"address": address, "error": str(exc)})
        capabilities[group] = {"all_blocks_readable": not failures, "failures": failures}
    result["capabilities"] = capabilities
    try:
        mode, limit, tracker = read(3, 122, 3)
        result["export_settings_raw"] = {"mode": mode, "limit": limit, "tracker_mode": tracker}
    except (OSError, ModbusError) as exc:
        result["export_settings_error"] = str(exc)
    return result


def port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def scan_network(network, port=502, unit=1, timeout=5):
    network = local_network(str(network))
    hosts = [str(address) for address in network.hosts()]
    # Only TCP connect checks run in parallel. Device interrogation is serial
    # to avoid concurrent Modbus requests through a single gateway.
    with ThreadPoolExecutor(max_workers=16) as pool:
        flags = list(pool.map(lambda host: port_open(host, port), hosts))
    candidates = []
    for host, opened in zip(hosts, flags):
        if not opened:
            continue
        if len(candidates) < MAX_IDENTITY_PROBES:
            LOG.info("TCP port open at %s; probing read-only profile", host)
            candidate = discover_device(host, port, unit, timeout, full=False)
        else:
            candidate = {"host": host, "port": port, "status": "port_open_not_probed"}
        candidates.append(candidate)
    return candidates


def discovery_config(result, logger_serial):
    if result.get("status") != "profile_compatible":
        raise ValueError("Full compatible core profile required to generate configuration")
    if (not logger_serial or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", logger_serial)
            or logger_serial == result["pvserial"]):
        raise ValueError("Provide the actual distinct logger serial with --logger-serial")
    capabilities = result["capabilities"]
    parser = configparser.ConfigParser(interpolation=None)
    parser["modbus"] = {"host": result["host"], "port": str(result["port"]),
                       "unit_id": str(result["unit_id"]), "timeout": "15",
                       "optional_timeout": "5", "interval": "60", "request_delay": "2",
                       "retries": "2", "retry_delay": "2"}
    parser["device"] = {"pvserial": result["pvserial"], "datalogserial": logger_serial}
    parser["influxdb"] = {"url": "http://127.0.0.1:8086", "database": "grottdb",
                         "username": "", "password": "", "retention_policy": ""}
    parser["features"] = {
        group: str(capabilities[group]["all_blocks_readable"]).lower()
        for group in ("diagnostics", "power_quality")
    }
    # Readable registers do not prove a meter is physically installed.
    parser["features"].update(smart_meter="false", legacy_meter="false",
                              legacy_import_energy_offset="", legacy_export_energy_offset="",
                              collector_metrics="true")
    output = io.StringIO()
    output.write("# Review before use. Verify InfluxDB and physically installed meter.\n")
    output.write("# Enable smart_meter manually only after validating the meter/CT.\n")
    parser.write(output)
    return output.getvalue()


def run_discovery(args):
    port = args.port if args.port is not None else 502
    unit = args.unit_id if args.unit_id is not None else 1
    timeout = args.discovery_timeout if args.discovery_timeout is not None else 5
    if not 1 <= port <= 65535 or not 1 <= unit <= 247 or not 1 <= timeout <= 15:
        raise ValueError("Invalid port, unit ID or discovery timeout (1–15 seconds)")
    if args.scan:
        network, metadata = ((local_network(args.subnet), {}) if args.subnet
                             else default_network())
        LOG.info("Scanning authorized subnet %s; port %s; stop other Modbus polling first",
                 network, port)
        candidates = scan_network(network, port, unit, timeout)
        print(json.dumps({"subnet": str(network), **metadata, "port": port,
                          "candidates": candidates}, indent=2))
        return 0
    LOG.info("Read-only discovery; stop other Modbus polling first")
    result = discover_device(args.discover, port, unit, timeout)
    if args.generate_config:
        print(discovery_config(result, args.logger_serial), end="")
    else:
        if args.logger_serial:
            result["datalogserial_user_supplied"] = args.logger_serial
        print(json.dumps(result, indent=2))
    return 0 if result["status"] == "profile_compatible" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--config", default="/etc/grotter/grotter.ini")
    parser.add_argument("--version", action="version", version=VERSION)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true", help="Read and print; no database write")
    mode.add_argument("--once", action="store_true", help="Read and write one point")
    mode.add_argument("--scan", action="store_true", help="Find local Modbus TCP candidates")
    mode.add_argument("--discover", metavar="IP", help="Read device identity and supported blocks")
    parser.add_argument("--subnet", help="Authorized IPv4 subnet for --scan")
    parser.add_argument("--port", type=int, help="Discovery TCP port (default 502)")
    parser.add_argument("--unit-id", type=int, help="Discovery Modbus unit (default 1)")
    parser.add_argument("--discovery-timeout", type=float, help="Read timeout (default 5 seconds)")
    parser.add_argument("--generate-config", action="store_true", help="Print candidate INI to stdout")
    parser.add_argument("--logger-serial", help="Actual logger serial, supplied by user")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.subnet and not args.scan:
        parser.error("--subnet requires --scan")
    if (args.generate_config or args.logger_serial is not None) and not args.discover:
        parser.error("--generate-config and --logger-serial require --discover")
    if args.generate_config and not args.logger_serial:
        parser.error("--generate-config requires --logger-serial")
    if not (args.scan or args.discover) and any(
            x is not None for x in (args.port, args.unit_id, args.discovery_timeout)):
        parser.error("Discovery options require --scan or --discover")
    if args.scan or args.discover:
        try:
            return run_discovery(args)
        except (ValueError, OSError, ModbusError) as exc:
            LOG.error("Discovery failed: %s", exc)
            return 2
        except KeyboardInterrupt:
            return 130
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
