
"""Simulation tests for the Windows GPU safety watchdog; no hardware commands."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

TD = tempfile.mkdtemp(prefix="pearl-safety-")
os.environ["PEARL_DATA_DIR"] = TD
os.environ["PEARL_CONF_PATH"] = os.path.join(TD, "pearl.conf")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))

import pearl_common as c
import pearl_gpu as g
import pearl_miner as m
import pearl_service as s
import pearl_safety as sf


class SafetySimulation(unittest.TestCase):
    def setUp(self):
        self.patches = []
        for name in os.listdir(c.state_dir()):
            p = os.path.join(c.state_dir(), name)
            if os.path.isfile(p):
                os.remove(p)
        Path(c.conf_path()).write_text(
            "HARD_MAX_POWER=450\nPROFILE=auto\nPOWER_LIMIT=450\nLOCK_CORE_CLOCK=0\nCORE_OFFSET=0\nMEM_OFFSET=0\n")
        self.now = 10000.0
        self.sensor = {"index": 0, "core": 73.0, "memory": None, "fan": 72.0, "power_limit": 450.0}
        self.error = False
        self.commands = []
        self.running = True
        self.resets = 0
        self.saved = {"power_limit": "450", "lock_core_clock": "0", "core_offset": "0", "mem_offset": "0"}

        def smi(args, timeout=10):
            self.commands.append(list(args))
            if "-pl" in args:
                self.sensor["power_limit"] = float(args[args.index("-pl") + 1])
            return 0, "", ""

        def gpus():
            return [{"index": "0", "name": "NVIDIA GeForce RTX 4090", "temp": str(self.sensor["core"]),
                     "fan": str(self.sensor["fan"]), "power": "300", "plimit": str(self.sensor["power_limit"]),
                     "core": "2760", "mem": "10251", "util": "100"}]

        self.mock(g, "_run_smi", side_effect=smi)
        self.mock(g, "query_gpus", side_effect=gpus)
        self.mock(m, "query_gpus", side_effect=gpus)
        self.mock(s, "query_gpus", side_effect=gpus)
        self.mock(sf, "detect_fan_software", return_value=["ASUS Armoury Crate"])
        reset = self.mock(m, "reset_clocks", side_effect=self.do_reset)
        self.mock(m, "cleanup_windows_miners", return_value=None)
        self.detect = self.mock(s, "detect_ai_gpu_usage",
                                return_value={"active": False, "processes": [], "summary": []})

        c.save_json(os.path.join(c.state_dir(), "runtime-state.json"),
                    {"oc": dict(self.saved), "handoff_mode": "mine"})
        self.a = s.PearlWindowsAgent(run_miner=True)
        self.attach()

    def mock(self, obj, name, **kw):
        p = patch.object(obj, name, **kw)
        self.patches.append(p)
        return p.start()

    def do_reset(self, *args):
        self.resets += 1

    def reader(self):
        if self.error:
            raise RuntimeError("simulated nvidia-smi failure")
        return [dict(self.sensor)], self.sensor["memory"] is not None

    def attach(self):
        a = self.a
        a.miner.is_running = lambda: self.running

        def stop(reset_gpu_clocks=False):
            self.running = False
            if reset_gpu_clocks:
                self.do_reset()
            return True, "stopped"

        a.miner.stop = stop

        def start():
            cleanup = sf.read_sensors
            ok, msg = a.safety.before_start()
            if not ok:
                return False, msg
            g.apply_oc(a.conf(), a.rt.get("oc"))
            self.running = True
            return True, "started"

        a.miner._start = start
        w = sf.SafetyWatchdog(a, reader=self.reader, clock=lambda: self.now)
        a.safety = w
        a.miner.safety = w
        g.safety_controller = w
        self.w = w

    def tearDown(self):
        g.safety_controller = None
        for p in reversed(self.patches):
            p.stop()

    def tick(self, seconds=0):
        self.now += seconds
        self.w.tick()

    def stop_trip(self):
        self.sensor.update(core=85.0, fan=90.0)
        self.tick(5)
        if self.w.blocked():
            return
        self.tick(10)
        self.tick(10)

    def cool(self, seconds=300):
        self.sensor.update(core=60.0, memory=None, fan=45.0)
        self.tick(5)
        elapsed = 0
        while elapsed < seconds:
            step = min(30, seconds - elapsed)
            self.tick(step)
            elapsed += step

    def test_normal_and_zero_rpm(self):
        self.tick()
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertEqual(self.commands, [])
        self.sensor.update(core=45, fan=0)
        self.tick(5)
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertFalse(self.w.status()["watchdog"]["memory_temperature_available"])

    def test_escalation_and_continuous_cooling(self):
        self.sensor["core"] = 85
        self.tick()
        self.assertEqual((self.w.state["phase"], self.sensor["power_limit"]), ("400", 400))
        self.tick(5)
        self.assertEqual(self.w.state["phase"], "400")
        self.tick(5)
        self.assertEqual((self.w.state["phase"], self.sensor["power_limit"]), ("350", 350))
        self.tick(10)
        self.assertEqual(self.w.state["phase"], "stopped")
        self.assertFalse(self.running)
        self.assertGreater(self.resets, 0)
        self.assertEqual(self.a.rt["oc"], self.saved)
        self.assertFalse(self.a.miner.start()[0])

        self.cool(150)
        self.sensor["core"] = 80
        self.tick(5)
        self.cool(290)
        self.assertFalse(self.running)
        self.tick(10)
        self.assertTrue(self.running)
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertEqual(self.sensor["power_limit"], 450)
        self.assertFalse(any("fan" in " ".join(map(str, cmd)).lower() for cmd in self.commands))

    def test_memory_and_fan(self):
        self.sensor.update(core=70, memory=105)
        self.tick()
        self.assertEqual(self.w.state["phase"], "400")
        self.assertIn("memory", self.w.state["reason"])
        self.cool()
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertEqual(self.sensor["power_limit"], 450)

        self.sensor.update(core=70, memory=None, fan=0)
        self.tick(5)
        self.assertEqual(self.w.state["phase"], "400")
        self.assertIn("fan 0%", self.w.state["reason"])
        self.tick(10)
        self.tick(10)
        self.assertTrue(self.w.blocked())

    def test_three_trips_lock_and_persist(self):
        for i in range(3):
            self.stop_trip()
            if i < 2:
                self.assertEqual(self.w.state["phase"], "stopped")
                self.cool()
                self.assertTrue(self.running)
        self.assertEqual(self.w.state["phase"], "locked")
        self.cool(3600)
        self.assertFalse(self.running)
        self.assertEqual(self.w.state["phase"], "locked")

        self.attach()
        self.assertEqual(self.w.state["phase"], "locked")

        self.sensor["core"] = 86
        code, _ = self.a.handle_command("POST", "/api/miner/restart", {})
        self.assertEqual(code, 409)
        self.assertFalse(self.running)

        self.sensor["core"] = 60
        code, out = self.a.handle_command("POST", "/api/miner/restart", {})
        self.assertEqual(code, 200, out)
        self.assertTrue(self.running)
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertEqual(self.w.state["trips"], [])
        self.assertEqual(self.sensor["power_limit"], 450)

    def test_hour_window_expires(self):
        self.stop_trip()
        self.cool()
        self.now += 3601
        self.stop_trip()
        self.assertEqual(len(self.w.state["trips"]), 1)

    def test_force_mining_and_oc_cannot_bypass(self):
        self.a.rt["force_mining"] = True
        self.sensor["core"] = 85
        self.tick()
        code, _ = self.a.handle_command("POST", "/api/oc", {"power_limit": 450})
        self.assertEqual(code, 200)
        self.assertEqual(self.sensor["power_limit"], 400)
        self.tick(10)
        self.tick(10)
        self.a._apply_gpu_sharing_policy()
        self.assertFalse(self.running)
        self.assertFalse(self.a.miner.start()[0])
        code, _ = self.a.handle_command("POST", "/api/oc", {"power_limit": 450})
        self.assertEqual(code, 200)
        self.assertEqual(self.sensor["power_limit"], 350)

        self.a.sync_shared_config({"revision": 20, "settings": {
            "oc": {"power_limit": 450}, "display_mode": "matrix"}})
        self.assertFalse(self.running)
        self.assertTrue(self.w.blocked())

    def test_limits_only_from_config(self):
        before = Path(c.conf_path()).read_text()
        for path, body in (
            ("/api/oc", {"HARD_MAX_TEMP": 100, "power_limit": 300}),
            ("/api/sheet", {"oc": {"HARD_MAX_MEM_TEMP": 120}}),
            ("/api/fan", {"hard_limits": {"max_temp": 100}}),
            ("/api/oc", {"gpus": [{"index": 0, "hard_min_fan": 0}]}),
        ):
            code, _ = self.a.handle_command("POST", path, body)
            self.assertEqual(code, 403, (path, body))
        self.assertEqual(Path(c.conf_path()).read_text(), before)

        sf.ensure_config()
        self.assertEqual(c.load_conf()["HARD_MAX_TEMP"], "85")
        p = Path(c.conf_path())
        p.write_text(p.read_text().replace("HARD_MAX_TEMP=85", "HARD_MAX_TEMP=80"))
        self.sensor["core"] = 81
        self.tick()
        self.assertEqual(self.w.state["phase"], "400")
        self.assertEqual(self.w.status()["hard_limits"]["max_temp"], 80)

    def test_ai_handoff_keeps_clocks_reset(self):
        self.stop_trip()
        self.a.rt["handoff_mode"] = "ai"
        self.a.miner.paused = True
        self.a.miner.pause_reason = "handed over to AI (Strata)"
        self.commands.clear()
        self.cool()
        self.assertFalse(self.running)
        self.assertEqual(self.w.state["phase"], "normal")
        self.assertTrue(self.commands)
        self.assertTrue(all("-pl" in cmd for cmd in self.commands), self.commands)

    def test_sensor_failure(self):
        self.error = True
        self.tick()
        self.tick(5)
        self.assertEqual(self.w.state["phase"], "normal")
        self.tick(5)
        self.assertEqual(self.w.state["phase"], "400")
        self.tick(10)
        self.tick(10)
        self.assertTrue(self.w.blocked())
        self.tick(600)
        self.assertTrue(self.w.blocked())

    def test_lower_existing_power_is_not_raised(self):
        self.sensor.update(core=86, power_limit=400)
        self.tick()
        self.assertEqual(self.sensor["power_limit"], 350)
        self.assertEqual(self.w.state["phase"], "350")

    def test_sensor_parser_and_fallback(self):
        calls = []
        def smi(args, timeout=10):
            calls.append(args)
            if "temperature.memory" in args[0]:
                return 0, "0, 84.9, N/A, 60, 450\n", ""
            return 1, "", "bad"
        with patch.object(g, "_run_smi", side_effect=smi), patch.object(sf, "nvml_fans", return_value=[60.0, 0.0]):
            readings, available = sf.read_sensors()
        self.assertFalse(available)
        self.assertEqual(readings[0]["fan"], 0.0)
        hot, _, _ = sf.evaluate(readings, sf.limits())
        self.assertTrue(hot)

        def fallback(args, timeout=10):
            if "temperature.memory" in args[0]:
                return 2, "", "unsupported field"
            return 0, "0, 72, 65, 450\n", ""
        with patch.object(g, "_run_smi", side_effect=fallback), patch.object(sf, "nvml_fans", return_value=[]):
            readings, available = sf.read_sensors()
        self.assertEqual(readings[0]["core"], 72)
        self.assertFalse(available)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SafetySimulation)
    with patch.object(c, "log_event"), patch.object(sf, "log_event"), patch.object(g, "log_event"):
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
