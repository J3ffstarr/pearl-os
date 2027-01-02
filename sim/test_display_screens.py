#!/usr/bin/env python3
"""Headless framebuffer simulation and CPU benchmark for PearlOS screens."""
import io, json, os, resource, subprocess, tempfile, time, types, unittest
from pathlib import Path
from importlib.machinery import SourceFileLoader
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
BIN=ROOT/"overlay/usr/local/sbin"
P=SourceFileLoader("screens_test",str(BIN/"pearl-screens.py")).load_module()
D=SourceFileLoader("display_test",str(BIN/"pearl-display.py")).load_module()
FARM={"rigs":[
 {"id":"bottom-rig","name":"Bottom Rig","online":True,"status":"temp 76 C","coin":"PRL","hashrate_ths":358.4,"temp":76},
 {"id":"top-rig","name":"Top Rig","online":True,"status":"ok","coin":"PRL","hashrate_ths":363.8,"temp":69},
 {"id":"3dbrick","name":"3DBRICK","online":True,"status":"ok","coin":"PRL","hashrate_ths":350.2,"temp":66}],
 "bs4":{"online":True,"coin":"BCH","harlo":{"hashrate_ths":14.7},"status":"ok","temp":None},
 "totals_ths":{"PRL":1072.4,"BCH":14.7},
 "profit_24h":{"cad":12.91,"excludes_bs4":True}}
S=dict(name="3DBRICK",hash_ths=350.2,connected=True,miner=True,temp=66,power=399,fan=84,
       gpu="RTX 4090",accepted=35,rejected=0,uptime="00h 30m",timezone="America/Edmonton")

def fb(w=1920,h=1080):
 f=tempfile.TemporaryFile()
 f.truncate(w*h*4)
 out=P.Framebuffer(test=(w,h,os.dup(f.fileno())))
 f.close()
 return out

def text(c):
 return "\n".join("".join(cell[0] for cell in row) for row in c.g)

class ScreenTests(unittest.TestCase):
 def test_modes_and_farm(self):
  for cols,rows in ((240,67),(160,50),(100,30)):
   sc=P.Screens(1);sc.resize(cols,rows)
   for i in range(20):sc.sample(dict(S,hash_ths=350+i/10),now=1000+i*5)
   for mode in ("matrix","retro","clock","graph","slideshow"):
    for color in P.COLORS:
     c=sc.render(mode,S,FARM,False,color,4)
     t=text(c)
     for label in ("Bottom Rig","Top Rig","3DBRICK","BS-4","14.7 TH/s","FARM TOTAL","24H PROFIT","12.91"):
      self.assertIn(label,t,(cols,rows,mode,color,label))
     self.assertEqual(len(c.g),rows)
     self.assertTrue(all(len(row)==cols for row in c.g))

 def test_slideshow(self):
  sc=P.Screens(1);sc.resize(160,50)
  for i,mode in enumerate(("MATRIX","RETRO","CLOCK","GRAPH","MATRIX")):
   t=text(sc.render("slideshow",S,FARM,elapsed=i*15+1))
   self.assertIn(mode,t.splitlines()[0])

 def test_feed_uses_only_rig_token(self):
  c={"DASHBOARD_TOKEN":"test-rig-token","DASHBOARD_HOME":"https://example.invalid/dashboard.json"}
  f=P.FarmFeed(lambda:c)
  calls=[]
  def get(url,token=None):
   calls.append((url,token))
   return {"url":"https://dash.example.invalid"} if token is None else FARM
  with mock.patch.object(f,"get_json",side_effect=get):
   f.fetch()
  self.assertEqual(calls,[("https://example.invalid/dashboard.json",None),
                          ("https://dash.example.invalid/api/rig/farm-summary","test-rig-token")])
  self.assertEqual(f.snapshot(),(FARM,False))
  f.updated-=100
  self.assertTrue(f.snapshot()[1])

 def test_framebuffer_partial_updates(self):
  out=fb(800,480)
  try:
   sc=P.Screens(2);sc.resize(out.cols,out.rows)
   c=sc.render("matrix",S,FARM,elapsed=4)
   self.assertGreater(out.present(c,False),0)
   self.assertEqual(out.present(c,False),0)
   c.put(0,0,"X","#ffffff","#000000")
   self.assertEqual(out.present(c,False),1)
  finally:out.close()

 def test_neon_and_runtime(self):
  out=fb()
  try:
   with mock.patch.object(P.FarmFeed,"start",lambda self:None):
    d=types.SimpleNamespace(**D.__dict__)
    cfg={"WORKER_NAME":"3DBRICK","MATRIX_COLOR":"red","TIMEZONE":"America/Edmonton"}
    d.conf_cached=lambda *_:cfg
    d.miner=lambda:{"algorithms":[{"hashrate":{"1min":350.2e12},"shares":{"accepted":3,"rejected":0},"pool":{"connected":True}}]}
    d.sh=lambda *a,**k:"NVIDIA GeForce RTX 4090, 66, 399, 84"
    d.fan_info=lambda:{"mode":"auto","failsafe":False,"reason":""}
    d.render=lambda *a: "\033[38;2;255;0;255m\033[H╔══ PEARLOS ══╗\n║ neon screen ║\n"
    rt=P.Runtime(d);rt.output=out
    rt.feed.data=FARM;rt.feed.updated=time.monotonic()
    rt.mode="neon"
    rt.draw()
    t=text(types.SimpleNamespace(g=out.prev))
    self.assertIn("VAPORWAVEOS",t)
    self.assertIn("LIVE HASHRATE",t)
    self.assertIn("BS-4",t)
    cfg["THEME"]="CYBERGREEN"
    rt.draw()
    self.assertIn("neon screen",text(types.SimpleNamespace(g=out.prev)))
    cfg.pop("THEME")
    rt.mode="matrix";rt.draw()
    self.assertEqual(rt.stats["power"],399)
    rt.close()
    out=None
  finally:
   if out is not None:out.close()

def benchmark():
 results={}
 out=fb()
 try:
  sc=P.Screens(4);sc.resize(out.cols,out.rows)
  for i in range(120):sc.sample(dict(S,hash_ths=350+(i%10)/10),now=1700000000+i*5)
  intervals={"matrix":.25,"retro":.5,"clock":1,"graph":2}
  for mode,interval in intervals.items():
   out.invalidate()
   out.present(sc.render(mode,S,FARM,elapsed=4),False)
   n=24
   cpu=time.process_time()
   for i in range(n):
    sc.step(interval);sc.frame+=1
    out.present(sc.render(mode,S,FARM,elapsed=4+(i+1)*interval),False)
   used=time.process_time()-cpu
   results[mode]={"ms_cpu_per_frame":round(used/n*1000,2),
                  "fps":round(1/interval,2),
                  "cpu_percent_one_core":round(used/n/interval*100,2)}
 finally:out.close()
 print(json.dumps(results,indent=2))

if __name__=="__main__":
 if "--benchmark" in __import__("sys").argv:
  benchmark()
 else:
  unittest.main()
