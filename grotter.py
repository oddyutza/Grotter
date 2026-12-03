#!/usr/bin/env python3
"""Read Growatt input registers and publish Grott-compatible InfluxDB 1.x points."""

import argparse
import base64
import configparser
import json
import logging
import math
import socket
import struct
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

VERSION = "0.1.0"
LOG = logging.getLogger("grotter")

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

    @classmethod
    def load(cls, path):
        parser = configparser.ConfigParser(interpolation=None)
        with open(path, encoding="utf-8") as file:
            parser.read_file(file)
        m, d, i = parser["modbus"], parser["device"], parser["influxdb"]
        cfg = cls(
            m["host"].strip(), m.getint("port", 502), m.getint("unit_id", 1),
            m.getfloat("timeout", 15), m.getfloat("interval", 60),
            m.getfloat("request_delay", 1),
            d["pvserial"].strip(), d["datalogserial"].strip(),
            i.get("url", "http://127.0.0.1:8086").rstrip("/"),
            i.get("database", "grottdb").strip(),
            i.get("username", ""), i.get("password", ""),
            i.get("retention_policy", "").strip(),
        )
        if not cfg.host or not 1 <= cfg.port <= 65535 or not 1 <= cfg.unit <= 247:
            raise ValueError("Invalid Modbus host, port or unit ID")
        for value, minimum, name in (
            (cfg.timeout, 1, "timeout"), (cfg.interval, 10, "interval"),
            (cfg.request_delay, 0, "request_delay"),
        ):
            if not math.isfinite(value) or value < minimum:
                raise ValueError("Invalid " + name)
        for value in (cfg.pvserial, cfg.datalogserial, cfg.database):
            if not value or any(c in value for c in "\r\n"):
                raise ValueError("Serials and database must be nonempty single-line values")
        url = urllib.parse.urlsplit(cfg.influx_url)
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError("InfluxDB URL must be an HTTP(S) base URL without credentials")
        return cfg


class ModbusError(Exception):
    pass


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
            raise ModbusError("Invalid MBAP response header")
        pdu = recv_exact(sock, length - 1)
    if pdu[0] == 0x84 and len(pdu) == 2:
        raise ModbusError("FC04 exception {} at register {}".format(pdu[1], address))
    if len(pdu) != 2 + count * 2 or pdu[0] != 4 or pdu[1] != count * 2:
        raise ModbusError("Invalid FC04 response at register {}".format(address))
    return struct.unpack(">{}H".format(count), pdu[2:])


def decode(registers):
    fields = {}
    for name, (address, count) in FIELDS.items():
        raw = registers[address]
        if count == 2:
            raw = (raw << 16) | registers[address + 1]
        fields[name] = raw
    # Preserve the signed AC output field used by Grott.
    if fields["pvpowerout"] >= 0x80000000:
        fields["pvpowerout"] -= 0x100000000
    return fields


def collect(cfg):
    registers = {}
    for index, (address, count) in enumerate(BLOCKS):
        if index:
            time.sleep(cfg.request_delay)
        values = read_input(cfg, address, count, transaction=index + 1)
        registers.update((address + offset, value) for offset, value in enumerate(values))
    fields = decode(registers)
    fields.update(pvserial=cfg.pvserial, datalogserial=cfg.datalogserial)
    return fields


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


def write_influx(cfg, fields, timestamp_ns):
    params = {"db": cfg.database, "precision": "ns"}
    if cfg.retention_policy:
        params["rp"] = cfg.retention_policy
    url = cfg.influx_url + "/write?" + urllib.parse.urlencode(params)
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    if cfg.username or cfg.password:
        secret = "{}:{}".format(cfg.username, cfg.password).encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(secret).decode("ascii")
    payload = line_protocol(cfg.pvserial, fields, timestamp_ns).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=cfg.timeout) as response:
        if response.status != 204:
            raise RuntimeError("InfluxDB returned HTTP {}".format(response.status))


def poll(cfg):
    fields = collect(cfg)
    write_influx(cfg, fields, time.time_ns())
    LOG.info("OK | DC %.1f W | AC %.1f W | Grid %.1f V | Today %.1f kWh | Total %.1f kWh",
             fields["pvpowerin"] / 10, fields["pvpowerout"] / 10,
             fields["pvgridvoltage"] / 10, fields["pvenergytoday"] / 10,
             fields["pvenergytotal"] / 10)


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
            print(json.dumps(fields, indent=2, sort_keys=True))
            return 0
        if args.once:
            poll(cfg)
            return 0
        while True:
            start = time.monotonic()
            try:
                poll(cfg)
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
