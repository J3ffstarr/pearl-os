"""Logon startup and user-session replacement for the PearlOS Windows tray."""
import json
import os
import subprocess

from pearl_common import VERSION, app_dir, log_event

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "PearlOSTray"


def tray_command():
    root = os.environ.get("SystemRoot", r"C:\Windows")
    exe = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    script = os.path.join(app_dir(), "pearl-tray.ps1")
    args = ["-NoProfile", "-STA", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
            "-File", script, "-PearlVersion", VERSION]
    return exe, subprocess.list2cmdline(args)


def configure_startup():
    import winreg
    from pearl_handoff import powershell

    exe, args = tray_command()
    command = subprocess.list2cmdline([exe]) + " " + args
    if len(command) > 260:
        command = "powershell.exe " + args
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, RUN_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
        try:
            old, _ = winreg.QueryValueEx(key, RUN_NAME)
        except FileNotFoundError:
            old = None
        if old != command:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
    # Explorer starts HKLM Run entries at logon. Retire the old scheduled task
    # only after the replacement has been registered.
    try:
        powershell(
            "$ErrorActionPreference='Stop'; "
            "$t=Get-ScheduledTask -TaskName 'PearlOSTray' -ErrorAction SilentlyContinue; "
            "if($t -and $t.State -ne 'Disabled'){Disable-ScheduledTask -TaskName 'PearlOSTray' -ErrorAction Stop | Out-Null}; "
            "'ok'", timeout=25)
        log_event("tray", "tray logon startup registered in HKLM Run; old PearlOSTray scheduled task retired")
    except Exception as e:
        log_event("tray-err", f"HKLM Run startup registered, but old PearlOSTray task could not be disabled: {e}")


SCAN = r"""
$ErrorActionPreference = 'Stop'
$users = @()
foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='explorer.exe'")) {
  if ($p.SessionId -eq 0) { continue }
  $owner = Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid
  if ($owner.Sid) {
    $profile = (Get-ItemProperty -LiteralPath ('HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\' + $owner.Sid) -ErrorAction SilentlyContinue).ProfileImagePath
    $users += [pscustomobject]@{session=[int]$p.SessionId;sid=[string]$owner.Sid;profile=[string]$profile}
  }
}
$trays = @()
foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'")) {
  $cmd = [string]$p.CommandLine
  if ($cmd -match '(?i)[-/]File\s+"?[^"\r\n]*pearl-tray\.ps1') {
    $owner = Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid
    $trays += [pscustomobject]@{pid=[int]$p.ProcessId;session=[int]$p.SessionId;sid=[string]$owner.Sid}
  }
}
[pscustomobject]@{users=@($users);trays=@($trays)} | ConvertTo-Json -Depth 4 -Compress
"""


def scan():
    from pearl_handoff import powershell
    return json.loads(powershell(SCAN, timeout=30).strip())


def is_current(user, pid):
    profile = user.get("profile")
    if not profile:
        return False
    path = os.path.join(os.path.expandvars(profile), "AppData", "Local", "PearlOS",
                        f"tray-session-{int(user['session'])}.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            marker = json.load(f)
        return int(marker.get("pid", 0)) == int(pid) and marker.get("version") == VERSION
    except (OSError, ValueError, TypeError):
        return False


def stop_tray(pid):
    from pearl_handoff import run
    r = run(["taskkill", "/PID", str(int(pid)), "/F"], check=False)
    log_event("tray", f"stopped previous tray pid={int(pid)} -> {r.returncode}")


class TrayManager:
    def __init__(self):
        self.handled = set()

    def check(self):
        import pearl_user_launch

        data = scan()
        users = {}
        for u in data.get("users") or []:
            users[(int(u["session"]), str(u["sid"]))] = u
        self.handled.intersection_update(users.keys())
        for key, user in users.items():
            if key in self.handled:
                continue
            session, sid = key
            trays = [t for t in data.get("trays") or []
                     if int(t["session"]) == session and str(t.get("sid")) == sid]
            current = [t for t in trays if is_current(user, t["pid"])]
            if current:
                for t in trays:
                    if t != current[0]:
                        stop_tray(t["pid"])
                self.handled.add(key)
                continue
            for t in trays:
                stop_tray(t["pid"])
            exe, args = tray_command()
            result = pearl_user_launch.start_process({
                "path": exe, "arguments": args, "directory": app_dir(),
                "user": sid, "enabled": True,
            })
            self.handled.add(key)
            log_event("tray", f"tray launched for signed-in user in session {session}: "
                      + result.replace("started Strata launcher as task owner", "started"))


def run_loop(stop_event):
    if os.name != "nt":
        return
    configured = False
    manager = TrayManager()
    last_error = ""
    while not stop_event.is_set():
        try:
            if not configured:
                try:
                    configure_startup()
                    configured = True
                except Exception as e:
                    log_event("tray-err", f"could not register tray logon startup: {e}")
            manager.check()
            last_error = ""
        except Exception as e:
            msg = str(e)[:240]
            if msg != last_error:
                log_event("tray-err", msg)
                last_error = msg
        stop_event.wait(20)
