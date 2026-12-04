import configparser
import io
import ipaddress
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import grotter


class TestDiscovery(unittest.TestCase):
    def test_subnet_limits(self):
        self.assertEqual(str(grotter.local_network("192.168.17.31/27")), "192.168.17.0/27")
        for value in ("192.168.0.0/16", "8.8.8.0/24", "2001:db8::/64"):
            with self.assertRaises(ValueError):
                grotter.local_network(value)

    def test_default_route_real_prefix(self):
        routes = [{"gateway": "192.168.17.1", "dev": "eth0", "metric": 10},
                  {"gateway": "10.0.0.1", "dev": "eth1", "metric": 20}]
        addresses = [{"addr_info": [{"family": "inet", "local": "192.168.17.20", "prefixlen": 27}]}]
        with patch("grotter.ip_json", side_effect=[routes, addresses]):
            network, metadata = grotter.default_network()
        self.assertEqual(str(network), "192.168.17.0/27")
        self.assertEqual(metadata["interface"], "eth0")

    def test_ambiguous_routes(self):
        with patch("grotter.ip_json", return_value=[
            {"gateway": "10.0.0.1", "dev": "a"},
            {"gateway": "10.0.1.1", "dev": "b"}
        ]):
            with self.assertRaises(ValueError):
                grotter.default_network()

    def test_serial(self):
        self.assertEqual(grotter.discovery_serial(struct.unpack(">5H", b"TESTAB1234")), "TESTAB1234")
        for raw in (b"\x00" * 10, b"0000000000", b"TEST 12345", b"\xff" * 10):
            with self.assertRaises(grotter.ModbusError):
                grotter.discovery_serial(struct.unpack(">5H", raw))

    def test_read_only_function_guard(self):
        with patch("grotter.socket.create_connection") as connect:
            with self.assertRaises(ValueError):
                grotter.discovery_read("127.0.0.1", 502, 1, 6, 23, 1, 1)
            connect.assert_not_called()

    def test_fc03_wire_and_wrong_fc(self):
        for response_fc in (3, 4):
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
                        request = grotter.recv_exact(conn, 12)
                        requests.append(struct.unpack(">HHHBBHH", request))
                        tid = requests[0][0]
                        pdu = bytes([response_fc, 10]) + b"TESTAB1234"
                        conn.sendall(struct.pack(">HHHB", tid, 0, len(pdu)+1, 1) + pdu)
            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            try:
                if response_fc == 3:
                    words = grotter.discovery_read("127.0.0.1", port, 1, 3, 23, 5, 2)
                    self.assertEqual(grotter.discovery_serial(words), "TESTAB1234")
                else:
                    with self.assertRaises(grotter.ModbusError):
                        grotter.discovery_read("127.0.0.1", port, 1, 3, 23, 5, 2)
            finally:
                worker.join(4)
            self.assertEqual(requests[0][1:], (0, 6, 1, 3, 23, 5))

    def fake_read(self, host, port, unit, fc, address, count, timeout):
        if (fc, address) == (3, 23):
            return struct.unpack(">5H", b"TESTAB1234")
        if (fc, address) == (3, 6):
            return (0, 60000, 1000, 0x414c, 0x312e, 0x3000, 0, 0, 0)
        if (fc, address) == (4, 3041):
            raise grotter.DiscoveryException("FC4 exception 2 at 3041")
        return (0,) * count

    def test_full_and_config_conservative(self):
        with patch("grotter.discovery_read", side_effect=self.fake_read), patch("grotter.time.sleep"):
            result = grotter.discover_device("192.168.17.20")
        self.assertEqual(result["status"], "profile_compatible")
        self.assertEqual(result["rated_power_va"], 6000)
        self.assertIsNone(result["datalogserial"])
        self.assertFalse(result["capabilities"]["smart_meter"]["all_blocks_readable"])
        config = grotter.discovery_config(result, "TESTLOGGER")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.ini"
            path.write_text(config)
            cfg = grotter.Config.load(path)
        self.assertEqual(cfg.pvserial, "TESTAB1234")
        self.assertEqual(cfg.datalogserial, "TESTLOGGER")
        self.assertFalse(cfg.smart_meter)
        self.assertFalse(cfg.legacy_meter)
        self.assertTrue(cfg.diagnostics)
        with self.assertRaises(ValueError):
            grotter.discovery_config(result, "")

    def test_open_port_not_identified(self):
        with patch("grotter.discovery_read", side_effect=socket.timeout), patch("grotter.time.sleep"):
            result = grotter.discover_device("192.168.17.20")
        self.assertEqual(result["status"], "unconfirmed")
        with self.assertRaises(ValueError):
            grotter.discovery_config(result, "TESTLOGGER")

    def test_partial_identity_does_not_claim_compatibility(self):
        words = struct.unpack(">5H", b"TESTAB1234")
        with patch("grotter.discovery_read", side_effect=[
                words, grotter.DiscoveryException("unsupported")
        ]) as read, patch("grotter.time.sleep"):
            result = grotter.discover_device("192.168.17.20")
        self.assertEqual(read.call_count, 2)
        self.assertEqual(result["pvserial"], "TESTAB1234")
        self.assertEqual(result["status"], "unconfirmed")

    def test_retry_after_bad_frame(self):
        words = struct.unpack(">5H", b"TESTAB1234")
        with patch("grotter.discovery_read", side_effect=[
                grotter.ModbusError("bad frame"), words,
                (0, 60000, 1000, 0x414c, 0x312e, 0x3000, 0, 0, 0),
                (0,) * 11,
        ]) as read, patch("grotter.time.sleep"):
            result = grotter.discover_device("192.168.17.20", full=False)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(result["status"], "profile_candidate")

    def test_scan_lists_all_open_ports(self):
        with patch("grotter.port_open", return_value=True), \
                patch("grotter.MAX_IDENTITY_PROBES", 1), \
                patch("grotter.discover_device", return_value={"status": "unconfirmed"}) as probe:
            candidates = grotter.scan_network(ipaddress.ip_network("192.168.17.0/30"))
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[1]["status"], "port_open_not_probed")
        probe.assert_called_once()

    def test_cli_no_configuration_or_db_required(self):
        with patch("sys.argv", ["grotter.py", "--scan", "--subnet", "192.168.17.0/30"]), \
                patch("grotter.scan_network", return_value=[]), \
                patch("grotter.Config.load") as load, patch("grotter.write_influx") as writer, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(grotter.main(), 0)
            self.assertIn('"candidates": []', stdout.getvalue())
        load.assert_not_called()
        writer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
