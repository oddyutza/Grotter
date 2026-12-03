import configparser
from dataclasses import replace
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import grotter


def config(port=502):
    return grotter.Config("127.0.0.1", port, 1, 2, 60, 0,
                          "TESTPV", "TESTLOGGER", "http://127.0.0.1:8086",
                          "grottdb", "", "", "", retries=0, retry_delay=0)


class TestCollector(unittest.TestCase):
    def test_map_and_raw_values(self):
        regs = {a + n: 0 for a, count in grotter.BLOCKS for n in range(count)}
        regs.update({3000: 1, 3002: 5543, 3024: 5260, 3025: 4999,
                     3050: 7, 3051: 1, 3052: 14161, 3093: 123})
        fields = grotter.decode(regs)
        self.assertEqual(len(fields), 29)
        self.assertEqual(fields["pvpowerin"], 5543)
        self.assertEqual(fields["pvpowerout"], 5260)
        self.assertEqual(fields["pvenergytotal"], 79697)
        self.assertEqual(fields["pvtemperature"], 123)
        regs[3023] = regs[3024] = 65535
        self.assertEqual(grotter.decode(regs)["pvpowerout"], -1)

    def test_line_protocol(self):
        self.assertEqual(grotter.line_protocol("TESTPV", {"pvpowerin": 5543,
                         "pvserial": "TESTPV"}, 123),
                         'TESTPV pvpowerin=5543i,pvserial="TESTPV" 123')

    def test_config(self):
        cfg = grotter.Config.load("grotter.example.ini")
        self.assertEqual(cfg.port, 502)
        self.assertEqual(cfg.database, "grottdb")
        p = configparser.ConfigParser()
        p.read("grotter.example.ini")
        p["modbus"]["interval"] = "nan"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.ini"
            with path.open("w") as f:
                p.write(f)
            with self.assertRaises(ValueError):
                grotter.Config.load(path)

    def test_collection_failure_does_not_write(self):
        with patch("grotter.read_input", side_effect=grotter.ModbusError("timeout")), \
                patch("grotter.write_influx") as writer:
            with self.assertRaises(grotter.ModbusError):
                grotter.poll(replace(config(), collector_metrics=False))
            writer.assert_not_called()

    def test_transient_retry_uses_new_transaction(self):
        cfg = replace(config(), retries=2)
        with patch("grotter.read_input", side_effect=[
                grotter.ModbusError("invalid response"), socket.timeout("timeout"), (123,)
        ]) as read, patch("grotter.time.sleep") as sleep:
            self.assertEqual(grotter.read_block(cfg, 3000, 1), (123,))
        self.assertEqual(read.call_count, 3)
        tids = [call.kwargs["transaction"] for call in read.call_args_list]
        self.assertEqual(len(set(tids)), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_illegal_address_is_not_retried(self):
        cfg = replace(config(), retries=2)
        with patch("grotter.read_input", side_effect=grotter.ModbusException(2, 3000)) as read:
            with self.assertRaises(grotter.ModbusException):
                grotter.read_block(cfg, 3000, 1)
        read.assert_called_once()

    def test_retries_exhausted(self):
        cfg = replace(config(), retries=2)
        with patch("grotter.read_input", side_effect=grotter.ModbusError("invalid")) as read, \
                patch("grotter.time.sleep"):
            with self.assertRaises(grotter.ModbusError):
                grotter.read_block(cfg, 3000, 1)
        self.assertEqual(read.call_count, 3)

    def test_invalid_pdu_reports_details(self):
        cfg, _ = self.mock_server(bytes.fromhex("04020001"))
        with self.assertRaisesRegex(grotter.ModbusError, "expected_bytes=6 received_bytes=4"):
            grotter.read_input(cfg, 3000, 2)

    def test_legacy_meter_signed_power_and_scaling(self):
        core = {"pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "pvgridvoltage": 2462, "pvfrequentie": 4997}
        for imported, exported, expected in ((1938, 0, 1938), (0, 2527, -2527),
                                               (0, 0, 0), (500, 300, 200)):
            fields = grotter.legacy_meter_fields(core, {
                "grid_import_power_raw": imported, "grid_export_power_raw": exported,
                "grid_import_energy_total_raw": 59679, "grid_export_energy_total_raw": 181
            })
            self.assertEqual(fields, {
                "pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "voltage_l1": 2462, "frequency": 500,
                "pos_act_power": expected, "rev_act_power": expected,
                "pos_rev_act_power": expected,
            })
            self.assertIn("rev_act_power={}i".format(expected),
                          grotter.line_protocol("TESTLOGGER", fields, 123))

    def test_legacy_energy_explicit_offsets_and_integer_scaling(self):
        core = {"pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "pvgridvoltage": 2400, "pvfrequentie": 5000}
        meter = {"grid_import_energy_total_raw": 1000,
                 "grid_export_energy_total_raw": 200}
        fields = grotter.legacy_meter_fields(core, meter, 500, -100)
        self.assertEqual(fields["pos_act_energy"], 1500)
        self.assertEqual(fields["rev_act_energy"], 100)
        self.assertNotIn("pos_act_power", fields)
        meter["grid_import_energy_total_raw"] += 1
        self.assertEqual(grotter.legacy_meter_fields(core, meter, 500, -100)
                         ["pos_act_energy"], 1501)
        fields = grotter.legacy_meter_fields(core, meter, 0)
        self.assertEqual(fields["pos_act_energy"], 1001)
        self.assertNotIn("rev_act_energy", fields)
        self.assertIn("pos_act_energy=1001i",
                      grotter.line_protocol("TESTLOGGER", fields, 123))

    def test_legacy_energy_missing_or_invalid_is_omitted(self):
        core = {"pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "pvgridvoltage": 2400, "pvfrequentie": 5000}
        self.assertNotIn("pos_act_energy", grotter.legacy_meter_fields(core, {}, 500))
        meter = {"grid_import_energy_total_raw": 1,
                 "grid_export_energy_total_raw": 2}
        fields = grotter.legacy_meter_fields(core, meter, -2, 2**63 - 1)
        self.assertNotIn("pos_act_energy", fields)
        self.assertNotIn("rev_act_energy", fields)

    def test_legacy_energy_config(self):
        cfg = grotter.Config.load("grotter.example.ini")
        self.assertIsNone(cfg.legacy_import_energy_offset)
        self.assertIsNone(cfg.legacy_export_energy_offset)
        p = configparser.ConfigParser()
        p.read("grotter.example.ini")
        p["features"]["legacy_import_energy_offset"] = "0"
        p["features"]["legacy_export_energy_offset"] = "-100"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.ini"
            def load():
                with path.open("w") as f:
                    p.write(f)
                return grotter.Config.load(path)
            with self.assertRaisesRegex(ValueError, "require legacy_meter"):
                load()
            p["features"]["legacy_meter"] = "true"
            p["features"]["smart_meter"] = "true"
            cfg = load()
            self.assertEqual(cfg.legacy_import_energy_offset, 0)
            self.assertEqual(cfg.legacy_export_energy_offset, -100)
            p["features"]["legacy_import_energy_offset"] = "1.5"
            with self.assertRaises(ValueError):
                load()

    def test_legacy_energy_poll_with_partial_energy_failure(self):
        cfg = replace(config(), smart_meter=True, legacy_meter=True,
                      legacy_import_energy_offset=500, legacy_export_energy_offset=0)
        for fail in (False, True):
            def read(cfg, address, count, transaction=1):
                if fail and address == 3067:
                    raise grotter.ModbusError("energy unavailable")
                values = {3070: 1000, 3074: 200, 3042: 100}
                return tuple(values.get(a, 0) for a in range(address, address + count))
            with patch("grotter.read_input", side_effect=read) as reader, \
                    patch("grotter.write_influx") as writer:
                grotter.poll(cfg)
            self.assertEqual(reader.call_count, 11)
            legacy = [c.args[1] for c in writer.call_args_list
                      if c.kwargs.get("measurement") == "TESTLOGGER"][0]
            self.assertEqual(legacy["pos_act_power"], 100)
            health = writer.call_args_list[-1].args[1]
            self.assertEqual(health["legacy_meter_energy_up"], int(not fail))
            self.assertEqual(health["legacy_meter_up"], int(not fail))
            self.assertEqual(health["legacy_meter_write_ok"], 1)
            if fail:
                self.assertNotIn("pos_act_energy", legacy)
                self.assertNotIn("rev_act_energy", legacy)
            else:
                self.assertEqual(legacy["pos_act_energy"], 1500)
                self.assertEqual(legacy["rev_act_energy"], 200)

    def test_legacy_meter_missing_power_is_not_zero(self):
        core = {"pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "pvgridvoltage": 2400, "pvfrequentie": 5005}
        for meter in ({}, {"grid_import_power_raw": 0},
                      {"grid_export_power_raw": 0}):
            fields = grotter.legacy_meter_fields(core, meter)
            self.assertEqual(fields, {
                "pvserial": "TESTPV", "datalogserial": "TESTLOGGER",
                "voltage_l1": 2400, "frequency": 501
            })

    def test_legacy_meter_config_is_opt_in(self):
        self.assertFalse(grotter.Config.load("grotter.example.ini").legacy_meter)
        p = configparser.ConfigParser()
        p.read("grotter.example.ini")
        p["features"]["legacy_meter"] = "true"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.ini"
            def load():
                with path.open("w") as f:
                    p.write(f)
                return grotter.Config.load(path)
            with self.assertRaisesRegex(ValueError, "requires smart_meter"):
                load()
            p["features"]["smart_meter"] = "true"
            self.assertTrue(load().legacy_meter)
            p["device"]["datalogserial"] = p["device"]["pvserial"]
            with self.assertRaisesRegex(ValueError, "collides"):
                load()

    def test_legacy_meter_poll_does_not_add_modbus_reads(self):
        cfg = replace(config(), smart_meter=True, legacy_meter=True)
        def read(cfg, address, count, transaction=1):
            values = {3042: 1938, 3025: 5000, 3026: 2462}
            return tuple(values.get(a, 0) for a in range(address, address + count))
        with patch("grotter.read_input", side_effect=read) as reader, \
                patch("grotter.write_influx") as writer:
            grotter.poll(cfg)
        self.assertEqual(reader.call_count, 11)
        legacy = [c.args[1] for c in writer.call_args_list
                  if c.kwargs.get("measurement") == "TESTLOGGER"]
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]["pos_act_power"], 1938)
        health = writer.call_args_list[-1].args[1]
        self.assertEqual(health["legacy_meter_up"], 1)
        self.assertEqual(health["legacy_meter_write_ok"], 1)
        self.assertEqual(health["legacy_meter_power_up"], 1)

    def test_legacy_meter_poll_partial_power_failure(self):
        cfg = replace(config(), smart_meter=True, legacy_meter=True)
        def read(cfg, address, count, transaction=1):
            if address == 3041:
                raise grotter.ModbusError("unavailable")
            return (0,) * count
        with patch("grotter.read_input", side_effect=read), \
                patch("grotter.write_influx") as writer:
            grotter.poll(cfg)
        legacy = [c.args[1] for c in writer.call_args_list
                  if c.kwargs.get("measurement") == "TESTLOGGER"][0]
        self.assertNotIn("pos_act_power", legacy)
        self.assertIn("frequency", legacy)
        health = writer.call_args_list[-1].args[1]
        self.assertEqual(health["legacy_meter_up"], 0)
        self.assertEqual(health["legacy_meter_power_up"], 0)
        self.assertEqual(health["legacy_meter_write_ok"], 1)

    def test_legacy_meter_write_failure_reported(self):
        cfg = replace(config(), smart_meter=True, legacy_meter=True)
        state = grotter.CollectorState()
        def write(cfg, fields, timestamp_ns, measurement=None):
            if measurement == "TESTLOGGER":
                raise OSError("write failed")
        with patch("grotter.read_input", side_effect=lambda cfg, address, count,
                   transaction=1: (0,) * count), \
                patch("grotter.write_influx", side_effect=write) as writer:
            grotter.poll(cfg, state)
        health = writer.call_args_list[-1].args[1]
        self.assertEqual(health["core_write_ok"], 1)
        self.assertEqual(health["legacy_meter_power_up"], 1)
        self.assertEqual(health["legacy_meter_write_ok"], 0)
        self.assertEqual(health["legacy_meter_up"], 0)
        self.assertEqual(state.influx_errors_total, 1)

    def test_optional_block_failure_isolated(self):
        def read(cfg, address, count, transaction=1):
            if address == 3086:
                raise grotter.ModbusError("unsupported")
            return (0,) * count
        cfg = replace(config(), power_quality=False)
        with patch("grotter.read_input", side_effect=read):
            groups, status = grotter.collect_optional(cfg, {"pvstatus": 0x501})
        self.assertNotIn("derating_mode", groups["diagnostics"])
        self.assertEqual(groups["diagnostics"]["fault_main_code"], 0)
        self.assertEqual(groups["diagnostics"]["inverter_mode"], 5)
        self.assertEqual(status["diagnostics_up"], 0)
        self.assertEqual(status["diagnostics_failed_blocks"], 1)
        self.assertNotIn("smart_meter", groups)

    def test_insulation_sentinel_preserves_raw(self):
        cfg = replace(config(), power_quality=False)
        for raw, valid in ((1234, 1), (65529, 1), (65530, 0), (65535, 0)):
            def read(cfg, address, count, transaction=1):
                return tuple(raw if a == 3087 else 0
                             for a in range(address, address + count))
            with patch("grotter.read_input", side_effect=read):
                groups, status = grotter.collect_optional(cfg, {"pvstatus": 1})
            fields = groups["diagnostics"]
            self.assertEqual(status["diagnostics_up"], 1)
            self.assertEqual(fields["pv_insulation_raw"], raw)
            self.assertEqual(fields["pv_insulation_valid"], valid)
            if valid:
                self.assertEqual(fields["pv_insulation_kohm"], raw)
            else:
                self.assertNotIn("pv_insulation_kohm", fields)

    def test_optional_map_high_word_first(self):
        for blocks in grotter.OPTIONAL.values():
            for address, count, mapping in blocks:
                registers = {a: 1 for a in range(address, address + count)}
                decoded = grotter.decode_map(registers, mapping)
                for key, (_, words) in mapping.items():
                    self.assertEqual(decoded[key], 65537 if words == 2 else 1)

    def test_core_written_when_optional_fails(self):
        def read(cfg, address, count, transaction=1):
            if address == 3086:
                raise grotter.ModbusError("unsupported")
            return (0,) * count
        state = grotter.CollectorState()
        with patch("grotter.read_input", side_effect=read), \
                patch("grotter.write_influx") as writer:
            grotter.poll(config(), state)
        self.assertEqual(len(writer.call_args_list[0].args[1]), 31)
        health = writer.call_args_list[-1].args[1]
        self.assertEqual(health["modbus_up"], 1)
        self.assertEqual(health["core_write_ok"], 1)
        self.assertEqual(health["diagnostics_up"], 0)
        self.assertEqual(state.optional_errors_total, 1)

    def test_health_written_on_core_failure(self):
        state = grotter.CollectorState()
        with patch("grotter.read_input", side_effect=grotter.ModbusError("offline")), \
                patch("grotter.write_influx") as writer:
            with self.assertRaises(grotter.ModbusError):
                grotter.poll(config(), state)
        writer.assert_called_once()
        self.assertEqual(writer.call_args.kwargs["measurement"], "TESTPV_collector")
        self.assertEqual(writer.call_args.args[1]["modbus_up"], 0)
        self.assertEqual(state.modbus_errors_total, 1)

    def mock_server(self, pdu, transaction=1):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(3)
        port = listener.getsockname()[1]
        requests = []

        def serve():
            with listener:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(2)
                    requests.append(grotter.recv_exact(conn, 12))
                    response = struct.pack(">HHHB", transaction, 0, len(pdu)+1, 1) + pdu
                    conn.sendall(response[:3])
                    conn.sendall(response[3:])

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 4)
        return config(port), requests

    def test_modbus_read(self):
        cfg, requests = self.mock_server(bytes.fromhex("0404000115a7"))
        self.assertEqual(grotter.read_input(cfg, 3000, 2), (1, 5543))
        self.assertEqual(requests[0], struct.pack(">HHHBBHH", 1, 0, 6, 1, 4, 3000, 2))

    def test_modbus_exception(self):
        cfg, _ = self.mock_server(bytes.fromhex("8402"))
        with self.assertRaisesRegex(grotter.ModbusError, "exception 2"):
            grotter.read_input(cfg, 3000, 2)

    def test_wrong_transaction(self):
        cfg, _ = self.mock_server(bytes.fromhex("04020001"), transaction=2)
        with self.assertRaisesRegex(grotter.ModbusError, "MBAP"):
            grotter.read_input(cfg, 3000, 1)


if __name__ == "__main__":
    unittest.main()
