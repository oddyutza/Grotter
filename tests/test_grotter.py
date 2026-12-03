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
