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
 class FakeOS:
  name="nt"
  environ=os.environ
  def __getattr__(self,n): return getattr(os,n)
 with patch.object(h,"os",FakeOS()):
  a.handoff.migrate()
 assert w["enabled"] and not w["strata"] and w["calls"]==["enable"],w
 print("PASS startup migration enables legacy disabled task without starting model")

 reset(strata=False,enabled=False)
 agent();a.handoff.set_mode("mine")
 code,d=a.handoff.to_ai()
 assert code==200 and d["ready"] and w["enabled"],d
 print("PASS ai restores legacy disabled task")

 reset(strata=False,enabled=False,deny={"run"})
 agent()
 code,d=a.handoff.to_ai()
 assert code==200 and d["ready"] and w["enabled"],d
 assert w["calls"]==["run","fallback"],w
 assert any("falling back to Start-ScheduledTask" in msg for _,msg in logs),logs
 assert any("Access is denied" in msg for _,msg in logs),logs
 print("PASS COM access denied falls back to Start-ScheduledTask and logs")

 reset(strata=False,deny={"run","fallback"})
 agent()
 code,d=a.handoff.to_ai()
 assert code==200 and d["ready"],d
 assert w["calls"]==["run","fallback","user-fallback"],w
 print("PASS user-account fallback when both scheduler methods fail")

 reset(strata=False,noop={"run"})
 agent()
 code,d=a.handoff.to_ai()
 assert code==200 and d["ready"] and w["calls"]==["run","fallback"],(d,w)
 print("PASS accepted launch that does not start model triggers fallback")

 reset(strata=False,deny={"run","fallback","user-fallback"})
 agent();w["miner"]=True
 real_sleep=sleep
 def periodic(x):
  real_sleep(x)
  if clock[0]>=periodic_at and not w["strata"]:
   assert a.handoff.mode()=="ai" and not os.path.exists(h.mining_flag_path())
   w["strata"]=True
   w["ready_at"]=clock[0]+60
 periodic_at=clock[0]+180
 with patch.object(time,"sleep",side_effect=periodic):
  code,d=a.handoff.to_ai()
 assert code==200 and d["ready"],d
 print("PASS periodic watchdog recovery within extended timeout")

 reset(strata=False,miner=True)
 agent();w["miner"]=True
 code,d=a.handoff.to_ai(client_launch=True)
 assert code==200 and d["prepared"] and d["mode"]=="ai" and not d["mining"] and d["client_launch_needed"],d
 assert not w["calls"] and not os.path.exists(h.mining_flag_path())
 ps("Start-ScheduledTask")
 assert health({})
 print("PASS CLI preparation stops mining before task owner starts Strata")

 with patch.object(h,"os",FakeOS()):
  override=os.path.join(td,"gpu-switch.disabled")
  open(override,"w").close()
  reset()
  agent();a.handoff.set_mode("mine")
  with patch.object(a,"conf",return_value={"HERMES_GPU_SWITCH_DISABLED_FILE":override}):
   a.handoff.enforce_mining()
   assert not w["strata"] and "kill" in w["calls"]
   w["strata"]=True;w["calls"].clear()
   a.handoff.set_mode("ai")
   a.handoff.enforce_mining()
   assert w["strata"] and not w["calls"]
 print("PASS mining protection when Hermes override ignores mining flag")

 reset(strata=False,deny={"run","fallback","user-fallback"})
 agent();w["miner"]=True
 code,d=a.handoff.to_ai()
 assert code==504 and not d["ready"] and not w["miner"] and a.miner.paused,d
 assert d.get("error")
 print("PASS total failure times out and keeps mining paused")

 reset(kill_fail=True)
 agent()
 try:
  a.handoff.to_mine()
  raise AssertionError("expected failure")
 except RuntimeError as e:
  assert "Strata did not stop" in str(e)
 assert a.handoff.mode()=="ai" and a.miner.paused and w["enabled"] and not a.handoff_transition
 assert not os.path.exists(h.mining_flag_path())
 print("PASS failed mine restores AI mode without disabling task")

 reset()
 agent()
 code,d=a.handoff.to_ai()
 assert code==200 and w["calls"]==["enable"],w
 print("PASS already serving model is not restarted")

# Miner crash loop simulation using real MinerManager.
with ExitStack() as st:
 clock[0]=2000.0
 instances=[]
 class Proc:
  def __init__(self,args,**kw):
   self.pid=500+len(instances);self.code=None
   self.stopped=False
   kw["stdout"].write(b"simulated miner failure prl-secret-wallet\n")
   instances.append(self)
  def poll(self):return self.code
  def terminate(self):self.code=0;self.stopped=True
  def wait(self,timeout=None):return self.code
  def kill(self):self.code=-9

 conf={"WALLET":"prl-secret-wallet","POOL":"127.0.0.1:3360"}
 launch=st.enter_context(patch.object(m.subprocess,"Popen",side_effect=Proc))
 for obj,name,kw in [
  (m,"ensure_srbminer",{"return_value":"/tmp/fake/SRBMiner-MULTI.exe"}),
  (m,"query_gpus",{"return_value":[]}),(m,"apply_oc",{"return_value":None}),
  (m,"reset_clocks",{"return_value":None}),
  (m,"log_event",{"side_effect":lambda k,msg:logs.append((k,msg))}),
  (time,"time",{"side_effect":lambda:clock[0]}),
 ]:
  st.enter_context(patch.object(obj,name,**kw))
 logs.clear()
 miner=m.MinerManager(lambda:conf,lambda:{})
 assert miner.start()[0]
 starts=[clock[0]]
 instances[-1].code=1
 for _ in range(24):
  clock[0]+=5
  miner._record_exit()
  ok,_=miner.start()
  if ok:
   starts.append(clock[0])
   instances[-1].code=1
 gaps=[b-a for a,b in zip(starts,starts[1:])]
 assert gaps==[15,25,45],gaps
 assert len(starts)<=5,starts
 text=json.dumps(logs)
 assert "exited unexpectedly" in text and "code=1" in text,text
 assert "prl-secret-wallet" not in text,text
 print("PASS miner crash loop backoff",gaps)

 miner.set_paused(True,"AI")
 count=len(instances)
 miner.set_paused(False)
 assert len(instances)==count,"automatic resume bypassed backoff"
 assert miner.restart()[0]
 assert len(instances)==count+1
 miner.stop()
 assert instances[-1].stopped
 previous_failures=miner.restart_failures
 miner._record_exit()
 assert miner.restart_failures==previous_failures
 print("PASS automatic resume respects backoff; explicit restart and intentional stop work")

 with patch.object(m,"ensure_srbminer",side_effect=RuntimeError("download blocked")) as dl:
  miner2=m.MinerManager(lambda:conf,lambda:{})
  for _ in range(300):
   try: miner2.start()
   except RuntimeError: pass
   clock[0]+=5
  assert dl.call_count<=12,dl.call_count
  assert miner2.retry_at-clock[0]<=300
  print("PASS download failures back off; attempts in 25 minutes:",dl.call_count)

 miner.ai_hold_check=lambda:True
 miner.reset_backoff()
 assert miner.start()[0] is False
 print("PASS AI hold still prevents miner start")

args=m.build_miner_args({"WALLET":"wallet123","POOL":"pearl-ca1.luckypool.io:3360"},gpus=[{"name":"NVIDIA GeForce RTX 4090"}])
assert args.count("--pool")==1 and args.count("--wallet")==1 and args.count("--algorithm-gpu")==1,args
assert args[args.index("--pool")+1]=="pearl-ca1.luckypool.io:3360,pearl-ca2.luckypool.io:3360,pearl-us-west.luckypool.io:3360,pearl-us-central.luckypool.io:3360,pearl-ca1.lproute.com:3360",args
assert args[args.index("--algorithm-gpu")+1]=="pearlhash"
single=m.build_miner_args({"WALLET":"wallet123","POOL":"127.0.0.1:3360"},gpus=[])
assert single[single.index("--pool")+1]=="127.0.0.1:3360" and "--give-up-limit" not in single
mixed=m.build_miner_args({"WALLET":"wallet123","POOL":"127.0.0.1:3360","POOL_BACKUP":"tls://127.0.0.1:3361"},gpus=[])
assert mixed[mixed.index("--pool")+1]=="127.0.0.1:3360,127.0.0.1:3361"
assert mixed[mixed.index("--tls")+1]=="false,true"
print("PASS miner uses one algorithm and one comma-separated failover pool list")
