#!/usr/bin/env python3
import builtins, importlib.machinery, io, json, os, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = importlib.machinery.SourceFileLoader("pearl_report_test", os.path.join(ROOT, "overlay/usr/local/sbin/pearl-report.py")).load_module()
W = "prl1" + "q7z9xk4m8v2c6n3b5h1j0d8f7g4s2a9w6e3r5t1y8u2i4o6p"
OLD = "prl1" + "abcdef9876543210zyxwvutsrqponmlkjihgfedc"


class RedactionTest(unittest.TestCase):
    def assert_clean(self, text, wallet=W):
        for i in range(len(wallet) - 3):
            self.assertNotIn(wallet[i:i+4], text.lower())

    def run_report(self, logline):
        files = {
            "/run/pearl/miner-args": "--algorithm-gpu pearlhash --pool pearl-ca1.luckypool.io:3360 --wallet " + W + " --worker 3DBRICK",
            "/var/log/pearl/pearl.log": "starting --wallet " + OLD + " --worker 3DBRICK\n" + logline,
            "/var/log/pearl/srbminer.log": "GPU0 share accepted [159ms]",
        }
        real_open = builtins.open
        def fake_open(path, *a, **kw):
            if isinstance(path, str) and path in files:
                return io.StringIO(files[path])
            if isinstance(path, str) and path.startswith(("/", "/var")):
                raise FileNotFoundError(path)
            return real_open(path, *a, **kw)
        def run(cmd, **kw):
            return types.SimpleNamespace(stdout=logline if cmd[0] == "journalctl" else "active", stderr="", returncode=0)
        with mock.patch.object(R, "conf", return_value={"WALLET": W}), \
             mock.patch("builtins.open", side_effect=fake_open), \
             mock.patch.object(R.subprocess, "run", side_effect=run), \
             mock.patch.object(R, "http", return_value=(200, {})), \
             mock.patch.object(R, "lan_ip", return_value="127.0.0.1"), \
             mock.patch.object(R, "recent_events", return_value=[{"kind": "net", "msg": "network " + W[12:20]}]):
            return R.Reporter().local_stats({})

    def test_full_and_partial_fragments(self):
        with mock.patch.object(R, "conf", return_value={"WALLET": W}):
            red = R.event_redactor()
            for size in range(4, len(W) + 1):
                for i in range(len(W) - size + 1):
                    frag = W[i:i+size]
                    self.assert_clean(red("log: " + frag + " --worker 3DBRICK"), W)
            text = red("pearl-miner active, restarts 0; connected pearl-ca1.luckypool.io:3360; 350.2 TH/s")
            self.assertIn("pearl-miner active", text)
            self.assertIn("350.2 TH/s", text)

    def test_all_excerpt_boundaries(self):
        for pad in range(0, 300, 7):
            line = W + " --worker 3DBRICK " + "x" * 3 + " " + ("ok " * (pad // 3))
            d = self.run_report(line)
            blob = " | ".join(str(e.get("msg")) for e in d["events"])
            self.assert_clean(blob)
            self.assert_clean(blob, OLD)

    def test_standalone_fragments(self):
        for frag in (W[9:], W[:8], W[20:24], W.upper(), OLD[10:17], OLD):
            d = self.run_report(frag + " --worker 3DBRICK")
            blob = " | ".join(str(e.get("msg")) for e in d["events"])
            self.assert_clean(blob)
            self.assert_clean(blob, OLD)

if __name__ == "__main__":
    unittest.main()
