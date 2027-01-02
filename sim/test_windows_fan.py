
"""Simulated tests for Windows smart fan control."""
import os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

TD = tempfile.mkdtemp(prefix="pearl-fan-")
os.environ["PEARL_DATA_DIR"] = TD
os.environ["PEARL_CONF_PATH"] = os.path.join(TD, "pearl.conf")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))

import pearl_common as c
import pearl_fan as f
import pearl_miner as m
import pearl_service as s
from pearl_safety import limits

class Api:
    def __init__(self):
        self.handles = [0]
        self.mode = 0
        self.level = 0
        self.writes = []
        self.fail = False

    def read(self, i):
        actual = self.level if self.mode else 45
        return [{"id": n, "level": self.level, "mode": self.mode, "actual": actual,
                 "rpm": 1500, "min": 30, "max": 100} for n in (1, 2)]

    def set(self, i, percent):
        if self.fail and percent is not None:
            raise RuntimeError("simulated NVAPI failure")
        self.writes.append(percent)
        self.mode = 0 if percent is None else 1
        self.level = 0 if percent is None else percent

class Guard:
    def __init__(self):
        self.running = True
        self.fail = False
    def alive(self):
        return self.running
    def ensure(self):
        if self.fail:
            raise RuntimeError("guardian unavailable")
        self.running = True
    def beat(self):
        pass
    def close(self):
        self.running = False

class FanTests(unittest.TestCase):
    def setUp(self):
        for name in os.listdir(c.state_dir()):
            p = Path(c.state_dir()) / name
            if p.is_file():
                p.unlink()
        Path(c.conf_path()).write_text(
            "POWER_LIMIT=400\nLOCK_CORE_CLOCK=0\nCORE_OFFSET=0\nMEM_OFFSET=0\nHARD_MAX_TEMP=85\nHARD_MAX_MEM_TEMP=105\nHARD_MIN_FAN=30\n")
        self.a = s.PearlWindowsAgent(run_miner=True)
        self.running = True
        self.a.miner.is_running = lambda: self.running
        self.temp = 40.0
        self.mem = None
        self.api = Api()
        self.guard = Guard()
        self.make()

    def make(self):
        self.f = f.FanController(self.a, api=self.api,
            reader=lambda: [{"index": 0, "core": self.temp, "memory": self.mem}],
            guardian=self.guard)
        self.a.fan = self.f
        self.a.miner.fan = self.f

    def test_default_curve_and_persistence(self):
        self.assertEqual(self.f.status()["fan_mode"], "auto")
        for temp, expected in ((30,60),(40,60),(55,65),(60,72),(65,80),(70,90),(75,100)):
            self.temp = temp
            self.f.controlled.clear()
            self.f.refs.clear()
            self.f.tick()
            self.assertEqual(self.f.status()["fans"][0]["target"], expected, temp)
        conf = c.load_conf()
        self.assertEqual(conf["FAN_CURVE"], "40:50,55:65,65:80,70:90,75:100")
        self.assertEqual(conf["FAN_MIN"], "60")
        self.assertEqual(conf["POWER_LIMIT"], "400")
        self.assertEqual(conf["HARD_MAX_TEMP"], "85")

    def test_hysteresis_and_slow_decrease(self):
        self.temp = 74
        self.f.tick()
        start = self.api.level
        self.temp = 72
        self.f.tick()
        self.assertEqual(self.api.level, start)
        self.temp = 50
        self.f.tick()
        self.assertEqual(self.api.level, start - 5)

    def test_dashboard_modes(self):
        self.f.tick()
        code, out = self.a.handle_command("POST","/api/fan",{"curve":[[40,70],[60,95],[75,100]],"mode":"auto"})
        self.assertEqual(code,200,out)
        self.f.tick()
        self.assertEqual(self.api.level,70)
        code,_=self.a.handle_command("POST","/api/fan",{"mode":"manual","manual":[85]})
        self.assertEqual(code,200)
        self.f.tick()
        self.assertEqual(self.api.level,85)
        self.make()
        self.f.tick()
        self.assertEqual(self.f.status()["fan_mode"],"manual")
        self.assertEqual(self.api.level,85)
        self.a.handle_command("POST","/api/fan",{"mode":"default"})
        self.assertEqual(self.api.mode,0)
        self.f.tick()
        self.assertIsNone(self.f.status()["fans"][0]["target"])
        self.assertEqual(limits()["max_temp"],85)

    def test_validation_and_hard_limits(self):
        before=Path(c.conf_path()).read_text()
        for body in ({"mode":"bad"},{"curve":[[60,80],[50,60]]},{"min":float("nan")},{"manual":[101]}):
            code,_=self.a.handle_command("POST","/api/fan",body)
            self.assertEqual(code,400,body)
        code,_=self.a.handle_command("POST","/api/fan",{"HARD_MAX_TEMP":100})
        self.assertEqual(code,403)
        self.assertEqual(Path(c.conf_path()).read_text(),before)
        self.a.handle_command("POST","/api/fan",{"mode":"manual","manual":[0],"min":0,"crit":100})
        self.f.tick()
        self.assertEqual(self.api.level,30)
        self.temp=85
        self.f.tick()
        self.assertEqual(self.api.level,100)

    def test_ai_and_restart(self):
        self.f.tick()
        self.assertEqual(self.api.mode,1)
        self.a.rt["handoff_mode"]="ai"
        self.a.miner.paused=True
        with patch.object(m,"cleanup_windows_miners"), patch.object(m,"reset_clocks"), patch.object(m,"query_gpus",return_value=[{}]):
            self.a.miner.stop(reset_gpu_clocks=True)
        self.running=False
        self.assertEqual(self.api.mode,0)
        self.f.tick()
        self.assertEqual(self.api.mode,0)
        self.assertEqual(self.f.status()["fan_mode"],"auto")
        self.a.rt["handoff_mode"]="auto"
        self.a.miner.paused=False
        self.running=True
        self.f.tick()
        self.assertEqual(self.api.mode,1)

    def test_external_conflict_and_failure(self):
        self.f.tick()
        self.api.level=40
        self.f.tick()
        self.assertEqual(self.api.level,60)
        self.assertTrue(self.f.status()["fan_control"]["conflict"])
        self.temp=None
        self.f.tick()
        self.assertEqual(self.api.level,100)
        self.assertTrue(self.f.status()["fan_failsafe"])
        self.api.fail=True
        self.api.level=30
        self.f.tick()
        self.assertEqual(self.api.mode,0)

    def test_sensor_guardian_and_shutdown(self):
        self.guard.fail=True
        self.f.tick()
        self.assertEqual(self.api.writes,[])
        self.guard.fail=False
        self.f.tick()
        self.assertEqual(self.api.mode,1)
        self.f.close()
        self.assertEqual(self.api.mode,0)
        self.f.tick()
        self.assertEqual(self.api.mode,0)
        self.assertFalse(os.path.exists(f.owner_path()))

    def test_safety_override(self):
        class Safety:
            state={"phase":"400"}
            fan_software=["ASUS Armoury Crate"]
            def blocked(self): return self.state["phase"] in ("stopped","locked")
        self.a.safety=Safety()
        self.f.tick()
        self.assertEqual(self.api.level,100)
        self.a.safety.state["phase"]="stopped"
        self.running=False
        self.f.tick()
        self.assertEqual(self.api.mode,0)

    def test_previous_owner_restored_but_vendor_untouched(self):
        self.f.tick()
        self.make()
        self.assertEqual(self.api.mode,0)
        self.api.set(0,68)
        self.running=False
        self.make()
        self.f.tick()
        self.assertEqual((self.api.mode,self.api.level),(1,68))

    def test_fast_external_change_detection(self):
        self.f.tick()
        self.assertFalse(self.f.external_change())
        self.api.level=42
        self.assertTrue(self.f.external_change())
        self.f.tick()
        self.assertEqual(self.api.level,60)
        self.assertIn("42%",self.f.status()["fan_control"]["last_conflict"]["message"])
        self.f.release("test")
        self.api.set(0,55)
        self.assertFalse(self.f.external_change())

    def test_stats(self):
        self.f.tick()
        stats=self.a.collect_stats()
        self.assertEqual(stats["fan_mode"],"auto")
        self.assertEqual(stats["fan_curve"],f.DEFAULT_CURVE)
        self.assertEqual(stats["fans"][0]["target"],60)
        self.assertFalse(stats["fan_failsafe"])

if __name__ == "__main__":
    with patch.object(f,"log_event"), patch.object(c,"log_event"):
        unittest.main(verbosity=2)
