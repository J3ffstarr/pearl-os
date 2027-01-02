#!/usr/bin/env python3
import io, os, tempfile, time, types, unittest
from pathlib import Path
from importlib.machinery import SourceFileLoader
from unittest import mock

BIN=Path(os.environ.get("SIM_BIN",Path(__file__).resolve().parents[1]/"overlay/usr/local/sbin"))
def load(name):
 return SourceFileLoader("sv_"+name.replace("-","_").replace(".","_"),str(BIN/name)).load_module()

class ScreenViewTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory()
  self.env=mock.patch.dict(os.environ,{"PEARL_SCREEN_VIEW_DIR":self.tmp.name})
  self.env.start()
  self.M=load("pearl-screen-view.py")
  self.P=load("pearl-screens.py")
  self.rt=self.P.Runtime.__new__(self.P.Runtime)
  self.rt.output=None
  self.rt.mode="matrix"
  self.rt.stats={"password":"local-test-password"}
  self.rt.d=types.SimpleNamespace(conf_cached=lambda *_:{"MATRIX_COLOR":"red"})
  c=self.P.Canvas(80,12,"#112233")
  c.text(0,0,"SSH miner / local-test-password","#ff0000")
  c.text(0,11,"FARM TOTAL 100 TH/s","#00ffff")
  self.rt._mirror_canvas=c
  self.session="0123456789abcdef0123456789abcdef"

 def tearDown(self):
  self.env.stop();self.tmp.cleanup()

 def test_idle_start_redaction_and_stop(self):
  M=self.M
  with mock.patch.object(M,"encode",side_effect=AssertionError("idle capture")):
   self.rt.mirror_tick()
  self.assertEqual(os.listdir(self.tmp.name),[])
  self.assertEqual(M.control({"session":self.session,"duration":9999})[0],200)
  req=M.active_request()
  self.assertLessEqual(req["deadline"]-time.monotonic(),300)
  self.rt.mirror_tick()
  data=M.read_json(M.FRAME)
  f=M.decode(data["data"])
  grid=M.grid_of(f)
  text="\n".join("".join(c[0] for c in row) for row in grid)
  self.assertNotIn("local-test-password",text)
  self.assertIn("FARM TOTAL 100 TH/s",text)
  self.assertEqual(grid[0][0],self.rt._mirror_canvas.g[0][0])
  self.assertEqual(self.rt._mirror_canvas.g[0][12][0],"l")
  self.assertEqual(f["mode"],"matrix")
  self.assertTrue(f["redacted"])
  M.control({"action":"stop","session":self.session})
  self.rt.mirror_tick()
  self.assertEqual(os.listdir(self.tmp.name),[])

 def test_expiry_and_validation(self):
  M=self.M
  self.assertEqual(M.control({"session":"../bad"})[0],400)
  M.control({"session":self.session})
  r=M.read_json(M.REQUEST);r["lease"]=time.monotonic()-1;M.write_json(M.REQUEST,r)
  self.assertIsNone(M.active_request())
  self.rt.mirror_tick()
  self.assertFalse(os.path.exists(M.FRAME))

 def test_console_fallback(self):
  M=self.M
  text="login: miner  password=hidden-value"
  w=len(text)
  vcsa=bytes([1,w,0,0])+b"".join(bytes([ord(ch),0x0a]) for ch in text)
  original=open
  def fake(path,*a,**kw):
   if str(path)=="/dev/vcsa2":return io.BytesIO(vcsa)
   if str(path).startswith("/dev/"):raise FileNotFoundError(path)
   return original(path,*a,**kw)
  with mock.patch.object(M,"active_tty",return_value="tty2"),mock.patch("builtins.open",side_effect=fake):
   data=M.console_frame()
  f=M.decode(data)
  self.assertEqual(f["source"],"console")
  out="".join(run[2] for row in f["rows"] for run in row)
  self.assertIn("login: miner",out)
  self.assertNotIn("hidden-value",out)

if __name__=="__main__":
 unittest.main()
