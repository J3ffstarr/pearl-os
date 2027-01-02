#!/usr/bin/env python3
"""PearlOS Wi-Fi picker for the tty1 display (opened with F3).

Lists visible Wi-Fi networks (SSID + signal), asks for the password (hidden), connects
with NetworkManager and saves the network so it reconnects after reboots.
Only connects to Wi-Fi: no shell, and saved passwords are never shown.
"""
import curses, subprocess, sys, time


def nmcli(args, timeout=45):
    try:
        r = subprocess.run(["nmcli"] + args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, str(e)


def split_terse(line):
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch; esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur); cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def scan():
    nmcli(["radio", "wifi", "on"], 10)
    nmcli(["device", "wifi", "rescan"], 20)
    time.sleep(2)
    rc, out = nmcli(["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"], 20)
    nets = {}
    for line in out.splitlines():
        p = split_terse(line)
        if len(p) < 4 or not p[1]:
            continue
        ssid = p[1]
        try:
            sig = int(p[2])
        except ValueError:
            sig = 0
        cur = nets.get(ssid)
        if not cur or sig > cur["signal"]:
            nets[ssid] = {"ssid": ssid, "signal": sig, "security": p[3].strip(), "inuse": p[0].strip() == "*" or (cur or {}).get("inuse", False)}
        elif p[0].strip() == "*":
            cur["inuse"] = True
    return sorted(nets.values(), key=lambda n: -n["signal"])


def saved_profiles():
    rc, out = nmcli(["-t", "-f", "NAME,TYPE", "connection", "show"], 10)
    res = {}
    for line in out.splitlines():
        p = split_terse(line)
        if len(p) >= 2 and p[1] == "802-11-wireless":
            rc2, s = nmcli(["-g", "802-11-wireless.ssid", "connection", "show", p[0]], 10)
            res[s.strip() or p[0]] = p[0]
    return res


def bars(sig):
    n = 1 if sig < 30 else 2 if sig < 50 else 3 if sig < 70 else 4
    return "|" * n + " " * (4 - n)


def center(win, y, text, attr=0):
    h, w = win.getmaxyx()
    x = max(0, (w - len(text)) // 2)
    try:
        win.addnstr(y, x, text, max(0, w - x - 1), attr)
    except curses.error:
        pass


def message(win, text, wait=True):
    win.erase()
    lines = text.split("\n")
    h = win.getmaxyx()[0]
    for i, l in enumerate(lines):
        center(win, h // 2 - len(lines) // 2 + i, l, curses.A_BOLD)
    if wait:
        center(win, h - 2, "Press any key to continue")
    win.refresh()
    if wait:
        win.timeout(-1)
        win.getch()


def ask_password(win, ssid):
    curses.curs_set(1)
    pw = ""
    win.timeout(-1)
    while True:
        win.erase()
        h, w = win.getmaxyx()
        center(win, 2, "CONNECT TO WI-FI", curses.A_BOLD)
        center(win, 4, f"Network: {ssid}")
        center(win, 6, "Password: " + "*" * len(pw))
        center(win, h - 2, "Enter = connect    Esc = back")
        win.refresh()
        ch = win.getch()
        if ch == 27:
            curses.curs_set(0)
            return None
        if ch in (10, 13, curses.KEY_ENTER):
            curses.curs_set(0)
            return pw
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            pw = pw[:-1]
        elif 32 <= ch < 127 and len(pw) < 63:
            pw += chr(ch)


def _profiles_for_ssid(ssid):
    rc, out = nmcli(["-t", "-f", "NAME,TYPE", "connection", "show"], 10)
    matches = []
    for line in out.splitlines():
        p = split_terse(line)
        if len(p) >= 2 and p[1] == "802-11-wireless":
            rc2, s = nmcli(["-g", "802-11-wireless.ssid", "connection", "show", p[0]], 10)
            if (s.strip() or p[0]) == ssid:
                matches.append(p[0])
    return matches


def _connect_with_password(ssid, pw):
    """Update existing profile PSK or create a fresh one, avoiding stale-secret conflicts."""
    profs = _profiles_for_ssid(ssid)
    if profs:
        primary = profs[0]
        # Remove any extra duplicate profiles for this SSID so NM doesn't pick a stale one
        for dup in profs[1:]:
            nmcli(["connection", "delete", "id", dup], 10)
        if pw:
            nmcli(["connection", "modify", primary, "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", pw], 10)
        else:
            nmcli(["connection", "modify", primary, "remove", "wifi-sec"], 10)
        nmcli(["connection", "modify", primary, "connection.autoconnect", "yes",
               "connection.autoconnect-priority", "50", "ipv4.route-metric", "150"], 10)
        rc, out = nmcli(["connection", "up", "id", primary], 45)
        if rc == 0:
            return rc, out
        # Fallback: delete stale profile and recreate via nmcli device wifi connect
        nmcli(["connection", "delete", "id", primary], 10)
    args = ["device", "wifi", "connect", ssid]
    if pw:
        args += ["password", pw]
    rc, out = nmcli(args, 45)
    if rc == 0:
        for prof in _profiles_for_ssid(ssid):
            nmcli(["connection", "modify", prof, "connection.autoconnect", "yes",
                   "connection.autoconnect-priority", "50", "ipv4.route-metric", "150"], 10)
    return rc, out


def connect(win, net):
    ssid = net["ssid"]
    secured = bool(net["security"]) and net["security"] not in ("--", "")
    saved = saved_profiles()
    pw = None
    if secured and ssid not in saved:
        pw = ask_password(win, ssid)
        if pw is None:
            return
    message(win, f"Connecting to {ssid} ...", wait=False)
    if ssid in saved and pw is None:
        rc, out = nmcli(["connection", "up", "id", saved[ssid]], 45)
        if rc != 0:
            # Saved password may be wrong or stale: ALWAYS prompt for a new password
            pw = ask_password(win, ssid)
            if pw is None:
                return
            message(win, f"Connecting to {ssid} ...", wait=False)
            rc, out = _connect_with_password(ssid, pw)
    else:
        rc, out = _connect_with_password(ssid, pw)
    if rc == 0:
        for prof in _profiles_for_ssid(ssid):
            nmcli(["connection", "modify", prof, "connection.autoconnect", "yes",
                   "connection.autoconnect-priority", "50", "ipv4.route-metric", "150"], 10)
        message(win, f"Connected to {ssid}\nSaved. It will reconnect after reboots.")
    else:
        err = out.strip().splitlines()[-1] if out.strip() else "unknown error"
        message(win, f"Could not connect to {ssid}\n{err[:70]}")


def ui(stdscr):
    curses.curs_set(0)
    stdscr.keypad(True)
    sel, top = 0, 0
    nets = None
    while True:
        if nets is None:
            message(stdscr, "Scanning for Wi-Fi networks ...", wait=False)
            nets = scan()
            sel = 0
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        center(stdscr, 1, "PEARL OS  -  WI-FI", curses.A_BOLD)
        if not nets:
            center(stdscr, h // 2, "No Wi-Fi networks found.")
        rows = max(1, h - 7)
        if sel < top:
            top = sel
        if sel >= top + rows:
            top = sel - rows + 1
        for i, n in enumerate(nets[top:top + rows]):
            idx = top + i
            lock = "locked" if n["security"] and n["security"] != "--" else "open  "
            mark = "*" if n["inuse"] else " "
            line = f" {mark} {n['ssid'][:32]:<32}  {bars(n['signal'])} {n['signal']:>3}%  {lock}"
            attr = curses.A_REVERSE if idx == sel else 0
            try:
                stdscr.addnstr(4 + i, max(0, (w - 60) // 2), line, w - 2, attr)
            except curses.error:
                pass
        center(stdscr, h - 2, "Up/Down = choose   Enter = connect   R = rescan   Esc = back to display")
        stdscr.refresh()
        stdscr.timeout(-1)
        ch = stdscr.getch()
        if ch == 27:
            return
        if ch == curses.KEY_UP and sel > 0:
            sel -= 1
        elif ch == curses.KEY_DOWN and sel < len(nets) - 1:
            sel += 1
        elif ch in (ord("r"), ord("R")):
            nets = None
        elif ch in (10, 13, curses.KEY_ENTER) and nets:
            connect(stdscr, nets[sel])
            nets = None


def main():
    try:
        curses.wrapper(ui)
    except KeyboardInterrupt:
        pass
    sys.stdout.write("\033[0m\033[2J\033[H")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
