import os,sys,tempfile,json,time,subprocess,threading
from contextlib import ExitStack
from unittest.mock import patch
from types import SimpleNamespace

td=tempfile.mkdtemp(prefix="pearl-win3-")
os.environ["PEARL_DATA_DIR"]=td
os.environ["PEARL_CONF_PATH"]=os.path.join(td,"pearl.conf")
root=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,os.path.join(root,"windows"))
import pearl_common as c, pearl_gpu as g, pearl_service as s, pearl_handoff as h, pearl_miner as m

clock=[1000.0]
w={}
logs=[]
def reset(**kw):
 w.clear()
 w.update(strata=True,enabled=True,calls=[],deny=set(),noop=set(),kill_fail=False,load_delay=0,ready_at=None,miner=False)
 w.update(kw)
 logs.clear()

def ps(script,timeout=25):
 if "PearlOSStrataFallback" in script: action="user-fallback"
 elif "Start-ScheduledTask" in script: action="fallback"
 elif "Enable-ScheduledTask" in script: action="fallback-enable"
 elif "$t.Run(" in script: action="run"
 elif "$t.Enabled=$true" in script: action="enable"
 else: raise AssertionError(script)
 w["calls"].append(action)
 if action in w["deny"]:
  raise RuntimeError("powershell.exe failed: Access is denied.")
 if action in w["noop"]: return ""
 if action!="user-fallback":
  w["enabled"]=True
 if action in ("run","fallback","user-fallback"):
  assert not w["miner"],"started Strata while miner was running"
  w["strata"]=True
  w["ready_at"]=clock[0]+w["load_delay"]
 return ""

def health(conf):
 return bool(w["strata"] and (w["ready_at"] is None or clock[0]>=w["ready_at"]))

def procs(port):
 return [{"pid":100,"ppid":1,"name":"strata-glimmer.exe"}] if w["strata"] else []

def run(args,timeout=20,check=False):
 assert args[0]=="taskkill",args
 assert a.rt.get("handoff_mode")=="mine","mining flag must precede stopping Strata"
 assert os.path.exists(h.mining_flag_path())
 assert a.miner.ai_hold_check() or a.policy_lock._is_owned(),"miner transition must be protected"
 w["calls"].append("kill")
 if not w["kill_fail"]: w["strata"]=False
 return SimpleNamespace(returncode=0,stdout="",stderr="")

def detect(conf,miner_running=False):
 active=bool(w["strata"])
 return {"active":active,"processes":[],"summary":["strata-glimmer.exe"] if active else [],
         "total_vram_mb":19000 if active else 1000,"non_miner_vram_mb":19000 if active else 1000}

def sleep(x): clock[0]+=x

with ExitStack() as st:
 for obj,name,kw in [
  (h,"powershell",{"side_effect":ps}),(h,"health",{"side_effect":health}),
  (h,"list_strata",{"side_effect":procs}),(h,"run",{"side_effect":run}),
  (h,"log_event",{"side_effect":lambda k,msg:logs.append((k,msg))}),
  (g,"detect_ai_gpu_usage",{"side_effect":detect}),(s,"detect_ai_gpu_usage",{"side_effect":detect}),
  (g,"_run_smi",{"return_value":(0,"","")}),
  (m,"reset_clocks",{"return_value":None}),(m,"query_gpus",{"return_value":[]}),
  (time,"time",{"side_effect":lambda:clock[0]}),(time,"sleep",{"side_effect":sleep}),
 ]:
  st.enter_context(patch.object(obj,name,**kw))

 import pearl_user_launch
 def native_launch(powershell, task):
  w["calls"].append("user-fallback")
  if "user-fallback" in w["deny"]:
   raise RuntimeError("no signed-in session")
  assert not w["miner"]
  w["strata"]=True
  w["ready_at"]=clock[0]+w["load_delay"]
  return "started as task owner"
 st.enter_context(patch.object(pearl_user_launch,"launch_as_user",side_effect=native_launch))

 def agent():
  global a
  c.save_json(os.path.join(c.state_dir(),"runtime-state.json"),{})
  a=s.PearlWindowsAgent(run_miner=True)
  a.miner.is_running=lambda:w["miner"]
  def start():
   if a.miner.ai_hold_check(): return False,"ai"
   if a.miner.paused: return False,"paused"
   w["miner"]=True
   return True,"started"
  def stop(reset_gpu_clocks=False):
   w["miner"]=False
   return True,"stopped"
  a.miner.start=start
  a.miner.stop=stop
  return a

 reset()
 agent()
 code,d=a.handoff.to_mine()
 assert code==200 and d["mining"] and d["mining_flag"] and not d["model_serving"],d
 assert w["calls"]==["kill"] and w["enabled"],w
 w["calls"].clear()
 w["load_delay"]=60
 before=clock[0]
 code,d=a.handoff.to_ai()
 assert code==200 and d["ready"] and not d["mining"] and d["paused"] and not d["mining_flag"],d
 assert clock[0]-before>=60
 assert w["calls"]==["run"],w
 assert not os.path.exists(h.mining_flag_path())
 print("PASS mining flag and COM handoff waits for delayed model loading")

 reset(strata=False,enabled=False)
 agent();a.handoff.set_mode("mine")

 from pathlib import Path
 reset(strata=True)
 agent()
 # Exercise request routing without changing the global os.name.
 class WinOS:
  name="nt"
  def __getattr__(self,k): return getattr(os,k)
 h.os=WinOS()
 try:
  code,d=a.handle_command("POST","/api/force-mining",{"enabled":True})
  assert code==200 and d["force_mining"] and d["mode"]=="mine" and w["miner"] and not w["strata"],(code,d)
  for client in (False,True):
   code,d=a.handoff.request("ai",client_launch=client)
   assert code==409 and d["force_mining"] and not d["prepared"] and not d["client_launch_needed"],(code,d)
   assert w["miner"] and not w["strata"]
  assert sum("refused ai request" in msg for _,msg in logs)>=2,logs
  code,d=a.handle_command("POST","/api/gpu-sharing",{"manual_pause":True})
  assert code==409 and w["miner"],(code,d)
  state=c.load_json(a.state_file,{})
  assert state["force_mining"] is True,state
  b=s.PearlWindowsAgent(run_miner=False)
  assert b.handoff.forced() and b.handoff.mode()=="mine"
  w["strata"]=True
  a._apply_gpu_sharing_policy()
  assert not a.miner.paused and w["miner"]
  code,d=a.handle_command("POST","/api/force-mining",{"enabled":False})
  assert code==200 and not d["force_mining"] and d["mode"]=="auto",(code,d)
  assert a.miner.paused and not w["miner"],(d,w)
  code,d=a.handoff.request("ai",client_launch=True)
  assert code==200 and d["mode"]=="ai",(code,d)
  code,d=a.handle_command("POST","/api/force-mining",{"enabled":"yes"})
  assert code==400
  reset(strata=True,kill_fail=True)
  agent()
  code,d=a.handle_command("POST","/api/force-mining",{"enabled":True})
  assert code!=200 and not a.handoff.forced(),(code,d)
 finally:
  h.os=os

 Path=type(c).__dict__
 from pathlib import Path
 p=Path(os.environ["PEARL_CONF_PATH"])
 p.write_bytes(b"# keep\r\nWORKER_NAME=3DBRICK\r\nPOWER_LIMIT=400\r\n")
 c.persist_oc_config({"power_limit":"400","lock_core_clock":"2655","core_offset":"250","mem_offset":"500","confirm":True})
 text=p.read_bytes()
 assert b"# keep\r\nWORKER_NAME=3DBRICK\r\n" in text and b"confirm" not in text,text
 conf=c.load_conf()
 assert conf["LOCK_CORE_CLOCK"]=="2655" and conf["MEM_OFFSET"]=="500",conf
 print("PASS Force Mining enable, refused AI, persistence, disable, rollback, and OC persistence")
