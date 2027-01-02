"""One-time UEFI boot switcher from Windows to PearlOS Linux via bcdedit."""
import os
import re
import subprocess

from pearl_common import log_event

GUID_RE = re.compile(r"\{[0-9a-fA-F-]{36}\}")


def parse_bcdedit_firmware(text, match_terms=("pearlos", "samsung", "usb")):
    """Parse bcdedit /enum firmware output and return the best matching PearlOS/USB UEFI entry."""
    entries = []
    cur = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            if cur.get("identifier") and cur.get("description"):
                entries.append(cur)
            cur = {}
            continue
        if line.startswith("---"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            k, v = parts[0].lower(), parts[1].strip()
            if k in ("identifier", "description", "path", "device"):
                cur[k] = v
    if cur.get("identifier") and cur.get("description"):
        entries.append(cur)

    # Filter out {fwbootmgr} itself and Windows Boot Manager
    candidates = []
    for e in entries:
        ident = e.get("identifier", "")
        desc = e.get("description", "")
        if not GUID_RE.fullmatch(ident):
            continue
        if "windows boot manager" in desc.lower():
            continue
        candidates.append(e)

    # Match in priority order of match_terms
    for term in match_terms:
        t = term.strip().lower()
        if not t:
            continue
        for e in candidates:
            if t in e.get("description", "").lower():
                return e, candidates
    return None, candidates


def reboot_into_pearlos(conf=None, dry_run=False):
    """Find the PearlOS/USB UEFI boot entry, set one-time bootsequence, and reboot."""
    if os.name != "nt" and not dry_run:
        return False, "OS switch to PearlOS requires Windows (bcdedit)"
    conf = conf or {}
    terms_raw = str(conf.get("PEARLOS_BOOT_MATCH") or "pearlos,samsung,usb")
    terms = tuple(x.strip().lower() for x in terms_raw.split(",") if x.strip())

    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        r = subprocess.run(
            ["bcdedit", "/enum", "firmware"],
            capture_output=True, text=True, timeout=15, creationflags=creation,
        )
    except Exception as e:
        return False, f"bcdedit /enum firmware failed: {e}"
    if r.returncode != 0:
        return False, f"bcdedit failed (need Administrator/SYSTEM): {(r.stderr or r.stdout).strip()}"

    entry, candidates = parse_bcdedit_firmware(r.stdout, match_terms=terms)
    if not entry:
        avail = ", ".join(c.get("description", "?") for c in candidates[:6]) or "none"
        return False, f"No PearlOS/USB UEFI boot entry found (available: {avail})"

    guid = entry["identifier"]
    desc = entry["description"]
    if dry_run:
        return True, f"Dry-run: would set bootsequence to {desc} ({guid}) and reboot"

    r2 = subprocess.run(
        ["bcdedit", "/set", "{fwbootmgr}", "bootsequence", guid],
        capture_output=True, text=True, timeout=15, creationflags=creation,
    )
    if r2.returncode != 0:
        return False, f"bcdedit bootsequence failed: {(r2.stderr or r2.stdout).strip()}"

    log_event("os-switch", f"One-time UEFI boot set to {desc} ({guid}); rebooting")
    subprocess.Popen(
        ["shutdown", "/r", "/t", "3", "/c", f"PearlOS: rebooting into {desc}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation,
    )
    return True, f"One-time UEFI boot set to {desc} ({guid}); rebooting in 3s"
