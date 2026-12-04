"""Regression checks for portable dashboard; optional isolated InfluxDB fixture."""
import json
import os
from pathlib import Path
import time
import unittest
import urllib.parse
import urllib.request
import uuid

DASHBOARD = Path(__file__).resolve().parents[1] / "grafana/grotter-solar-monitor-v4.json"


def dashboard():
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def query(panel):
    return dashboard()["elements"][panel]["spec"]["data"]["spec"]["queries"][0]["spec"]["query"]["spec"]["query"]


class TestDashboard(unittest.TestCase):
    def test_portable_layout(self):
        d = dashboard()
        placed = set()
        for row in d["layout"]["spec"]["rows"]:
            self.assertNotIn("Inverter Environment", row["spec"]["title"])
            cells = set()
            for item in row["spec"]["layout"]["spec"]["items"]:
                s = item["spec"]
                name = s["element"]["name"]
                self.assertNotIn(name, placed)
                placed.add(name)
                self.assertGreaterEqual(s["x"], 0)
                self.assertGreaterEqual(s["y"], 0)
                self.assertLessEqual(s["x"] + s["width"], 24)
                for x in range(s["x"], s["x"] + s["width"]):
                    for y in range(s["y"], s["y"] + s["height"]):
                        self.assertNotIn((x, y), cells)
                        cells.add((x, y))
        self.assertEqual(placed, set(d["elements"]))
        self.assertEqual(len(placed), 55)
        self.assertEqual(len({p["spec"]["id"] for p in d["elements"].values()}), 55)
        self.assertEqual({q["spec"]["query"]["datasource"]["name"]
                          for p in d["elements"].values()
                          for q in p["spec"]["data"]["spec"]["queries"]}, {"$" + "{datasource}"})

    def test_standby_filters(self):
        for panel, field in (("panel-501", "pvfrequentie"), ("panel-502", "pvfrequentie"),
                             ("panel-505", "frequency"), ("panel-506", "frequency")):
            self.assertIn('WHERE "{}" > 0 AND $timeFilter'.format(field), query(panel))
            span = dashboard()["elements"][panel]["spec"]["vizConfig"]["spec"]["fieldConfig"]["defaults"]["custom"]["spanNulls"]
            if panel in ("panel-501", "panel-502"):
                self.assertEqual(span, 180000)
            else:
                self.assertIs(span, False)
        self.assertEqual(dashboard()["elements"]["panel-707"]["spec"]["vizConfig"]["spec"]
                         ["fieldConfig"]["defaults"]["custom"]["spanNulls"], 180000)
        for panel in ("panel-705", "panel-706"):
            self.assertIn('ORDER BY time DESC LIMIT 1) WHERE "inverter_state" = 1', query(panel))
        self.assertIn('WHERE "inverter_state" = 1 AND $timeFilter', query("panel-707"))


@unittest.skipUnless(os.environ.get("GROTTER_TEST_INFLUXDB") == "1",
                     "Requires isolated CI InfluxDB fixture")
class TestInfluxStandby(unittest.TestCase):
    endpoint = "http://127.0.0.1:18086"

    @classmethod
    def request(cls, path, params, data=None):
        url = cls.endpoint + path + "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, data=data, timeout=5) as response:
            return response.read()

    @classmethod
    def sql(cls, statement, database=True):
        params = {"q": statement}
        if database:
            params["db"] = cls.db
        result = json.loads(cls.request("/query", params, b""))
        if result.get("error"):
            raise AssertionError(result["error"])
        for item in result.get("results", []):
            if item.get("error"):
                raise AssertionError(item["error"])
        return result

    @classmethod
    def setUpClass(cls):
        for _ in range(30):
            try:
                cls.request("/ping", {})
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("InfluxDB fixture unavailable")
        cls.db = "grotter_ci_" + uuid.uuid4().hex
        cls.sql('CREATE DATABASE "{}"'.format(cls.db), database=False)
        cls.addClassCleanup(cls.sql, 'DROP DATABASE "{}"'.format(cls.db), False)

    def setUp(self):
        for measurement in ("TESTPV", "TESTLOGGER", "TESTPV_diagnostics"):
            self.sql('DROP MEASUREMENT "{}"'.format(measurement))
        self.t0 = time.time_ns() - 90_000_000_000
        self.t1 = self.t0 + 60_000_000_000

    def write(self, *lines):
        self.request("/write", {"db": self.db, "precision": "ns"},
                     "\n".join(lines).encode("ascii"))

    def run_panel(self, panel):
        q = (query(panel).replace("$" + "{rp:raw}", "autogen")
             .replace("$" + "{pvserial:raw}", "TESTPV")
             .replace("$" + "{datalogserial:raw}", "TESTLOGGER")
             .replace("$timeFilter", "time > now() - 3m AND time <= now()")
             .replace("$__interval", "10s"))
        result = self.sql(q)
        return [row[1] for item in result["results"]
                for series in item.get("series", [])
                for row in series["values"] if row[1] is not None]

    def test_live_normal_then_standby(self):
        self.write("TESTPV_diagnostics inverter_state=1i,positive_bus_voltage_raw=3600i,pv_insulation_valid=1i {}".format(self.t0))
        self.assertEqual(self.run_panel("panel-706"), [360])
        self.assertEqual(self.run_panel("panel-705"), [1])
        self.write("TESTPV_diagnostics inverter_state=0i,positive_bus_voltage_raw=500i,pv_insulation_valid=1i {}".format(self.t1))
        self.assertEqual(self.run_panel("panel-706"), [])
        self.assertEqual(self.run_panel("panel-705"), [])
        self.assertEqual(self.run_panel("panel-707"), [360])

    def test_missing_latest_diagnostic_not_replaced(self):
        self.write("TESTPV_diagnostics inverter_state=1i,positive_bus_voltage_raw=3600i,pv_insulation_valid=1i {}".format(self.t0),
                   "TESTPV_diagnostics inverter_state=1i,fault_main_code=0i {}".format(self.t1))
        self.assertEqual(self.run_panel("panel-706"), [])
        self.assertEqual(self.run_panel("panel-705"), [])

    def test_ac_filters_native_and_legacy(self):
        self.write("TESTPV pvgridvoltage=2400i,pvfrequentie=5001i {}".format(self.t0),
                   "TESTPV pvgridvoltage=2343i,pvfrequentie=0i {}".format(self.t1),
                   "TESTLOGGER voltage_l1=2400i,frequency=500i {}".format(self.t0),
                   "TESTLOGGER voltage_l1=2343i,frequency=0i {}".format(self.t1))
        self.assertEqual(self.run_panel("panel-501"), [240])
        self.assertEqual(self.run_panel("panel-502"), [50.01])
        self.assertEqual(self.run_panel("panel-505"), [240])
        self.assertEqual(self.run_panel("panel-506"), [50])


if __name__ == "__main__":
    unittest.main()
