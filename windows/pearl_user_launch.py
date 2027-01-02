"""Start the unchanged Hermes Strata launcher under the task owner's account."""
import json
import os
import subprocess


def launch_as_user(powershell, task="StrataGlimmerServe"):
    if os.name != "nt":
        raise RuntimeError("user-session launch requires Windows")
    script = (
        "$ErrorActionPreference='Stop'; $svc=New-Object -ComObject Schedule.Service; $svc.Connect(); "
        f"$t=$svc.GetFolder([string][char]92).GetTask('{task}'); "
        "$a=$t.Definition.Actions.Item(1); "
        "[pscustomobject]@{path=[string]$a.Path;arguments=[string]$a.Arguments;"
        "directory=[string]$a.WorkingDirectory;user=[string]$t.Definition.Principal.UserId;"
        "enabled=[bool]$t.Enabled;next=[string]$t.NextRunTime} | ConvertTo-Json -Compress"
    )
    info = json.loads(powershell(script, timeout=25))
    if not info.get("enabled"):
        raise RuntimeError(f"{task} is disabled")
    return start_process(info)


def start_process(info):
    import ctypes
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    envapi = ctypes.WinDLL("userenv", use_last_error=True)
    H = w.HANDLE
    P = ctypes.c_void_p

    def bind(dll, name, result, *args):
        f = getattr(dll, name)
        f.restype = result
        f.argtypes = list(args)
        return f

    class SESSION(ctypes.Structure):
        _fields_ = [("id", w.DWORD), ("name", w.LPWSTR), ("state", ctypes.c_int)]

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [
            ("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
            ("x", w.DWORD), ("y", w.DWORD), ("xsize", w.DWORD), ("ysize", w.DWORD),
            ("xchars", w.DWORD), ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
            ("show", w.WORD), ("reserved2size", w.WORD), ("reserved2", ctypes.POINTER(ctypes.c_byte)),
            ("stdin", H), ("stdout", H), ("stderr", H),
        ]

    class PI(ctypes.Structure):
        _fields_ = [("process", H), ("thread", H), ("pid", w.DWORD), ("tid", w.DWORD)]

    close = bind(k, "CloseHandle", w.BOOL, H)
    current = bind(k, "GetCurrentProcess", w.BOOL)
    k.GetCurrentProcess.restype = H
    enum = bind(wts, "WTSEnumerateSessionsW", w.BOOL, H, w.DWORD, w.DWORD,
                ctypes.POINTER(ctypes.POINTER(SESSION)), ctypes.POINTER(w.DWORD))
    free = bind(wts, "WTSFreeMemory", None, P)
    query = bind(wts, "WTSQueryUserToken", w.BOOL, w.ULONG, ctypes.POINTER(H))
    open_token = bind(adv, "OpenProcessToken", w.BOOL, H, w.DWORD, ctypes.POINTER(H))
    token_info = bind(adv, "GetTokenInformation", w.BOOL, H, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD))
    lookup = bind(adv, "LookupAccountNameW", w.BOOL, w.LPCWSTR, w.LPCWSTR, P, ctypes.POINTER(w.DWORD),
                  w.LPWSTR, ctypes.POINTER(w.DWORD), ctypes.POINTER(ctypes.c_int))
    to_sid = bind(adv, "ConvertStringSidToSidW", w.BOOL, w.LPCWSTR, ctypes.POINTER(P))
    sid_string = bind(adv, "ConvertSidToStringSidW", w.BOOL, P, ctypes.POINTER(w.LPWSTR))
    local_free = bind(k, "LocalFree", P, P)
    duplicate = bind(adv, "DuplicateTokenEx", w.BOOL, H, w.DWORD, P, ctypes.c_int, ctypes.c_int, ctypes.POINTER(H))
    create_env = bind(envapi, "CreateEnvironmentBlock", w.BOOL, ctypes.POINTER(P), H, w.BOOL)
    destroy_env = bind(envapi, "DestroyEnvironmentBlock", w.BOOL, P)
    create = bind(adv, "CreateProcessAsUserW", w.BOOL, H, w.LPCWSTR, w.LPWSTR, P, P, w.BOOL,
                  w.DWORD, P, w.LPCWSTR, ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PI))

    def err(name):
        code = ctypes.get_last_error()
        return RuntimeError(f"{name} failed (Windows error {code})")

    def string_sid(sid):
        out = w.LPWSTR()
        if not sid_string(sid, ctypes.byref(out)):
            raise err("ConvertSidToStringSid")
        try:
            return out.value
        finally:
            local_free(ctypes.cast(out, P))

    user = info["user"]
    if user.upper().startswith("S-1-"):
        sid = P()
        if not to_sid(user, ctypes.byref(sid)):
            raise err("ConvertStringSidToSid")
        try:
            target = string_sid(sid)
        finally:
            local_free(sid)
    else:
        n = w.DWORD(0)
        d = w.DWORD(0)
        use = ctypes.c_int()
        lookup(None, user, None, ctypes.byref(n), None, ctypes.byref(d), ctypes.byref(use))
        if not n.value:
            raise err("LookupAccountName")
        buf = ctypes.create_string_buffer(n.value)
        domain = ctypes.create_unicode_buffer(d.value + 1)
        if not lookup(None, user, buf, ctypes.byref(n), domain, ctypes.byref(d), ctypes.byref(use)):
            raise err("LookupAccountName")
        target = string_sid(ctypes.cast(buf, P))

    def owner(token):
        size = w.DWORD(0)
        token_info(token, 1, None, 0, ctypes.byref(size))
        if not size.value:
            raise err("GetTokenInformation")
        buf = ctypes.create_string_buffer(size.value)
        if not token_info(token, 1, buf, size, ctypes.byref(size)):
            raise err("GetTokenInformation")
        return string_sid(ctypes.cast(buf, ctypes.POINTER(P))[0])

    exe = os.path.expandvars(info["path"])
    if not os.path.isabs(exe):
        candidate = os.path.join(os.environ.get("SystemRoot", "C:" + os.sep + "Windows"), "System32", exe)
        if os.path.isfile(candidate):
            exe = candidate
    command = subprocess.list2cmdline([exe])
    if info.get("arguments"):
        command += " " + info["arguments"]

    own = H()
    if not open_token(current(), 0x0008, ctypes.byref(own)):
        raise err("OpenProcessToken")
    try:
        own_sid = owner(own)
    finally:
        close(own)

    directory = info.get("directory") or os.path.dirname(exe) or None
    if own_sid == target:
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        p = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
        return f"started Strata launcher as task owner, pid={p.pid}"

    sessions = ctypes.POINTER(SESSION)()
    count = w.DWORD()
    if not enum(None, 0, 1, ctypes.byref(sessions), ctypes.byref(count)):
        raise err("WTSEnumerateSessions")
    try:
        ids = [(sessions[i].state, sessions[i].id) for i in range(count.value)
               if sessions[i].id != 0 and sessions[i].state in (0, 1, 4)]
    finally:
        free(sessions)
    ids.sort(key=lambda x: (x[0] != 0, x[1]))

    for _, session in ids:
        token = H()
        if not query(session, ctypes.byref(token)):
            continue
        primary = H()
        environment = P()
        try:
            if owner(token) != target:
                continue
            # TOKEN_ALL_ACCESS; SecurityImpersonation=2; TokenPrimary=1.
            if not duplicate(token, 0xF01FF, None, 2, 1, ctypes.byref(primary)):
                raise err("DuplicateTokenEx")
            if not create_env(ctypes.byref(environment), primary, False):
                raise err("CreateEnvironmentBlock")
            si = STARTUPINFO()
            si.cb = ctypes.sizeof(si)
            si.desktop = "winsta0" + chr(92) + "default"
            pi = PI()
            flags = 0x00000400 | 0x08000000 | 0x00000200
            ok = create(primary, exe if os.path.isabs(exe) else None, ctypes.create_unicode_buffer(command),
                        None, None, False, flags | 0x01000000, environment, directory,
                        ctypes.byref(si), ctypes.byref(pi))
            if not ok and ctypes.get_last_error() == 5:
                ok = create(primary, exe if os.path.isabs(exe) else None, ctypes.create_unicode_buffer(command),
                            None, None, False, flags, environment, directory,
                            ctypes.byref(si), ctypes.byref(pi))
            if not ok:
                raise err("CreateProcessAsUser")
            close(pi.thread)
            close(pi.process)
            return f"started Strata launcher as task owner in session {session}, pid={pi.pid}"
        finally:
            if environment:
                destroy_env(environment)
            if primary:
                close(primary)
            close(token)
    raise RuntimeError("task owner has no available signed-in Windows session")
