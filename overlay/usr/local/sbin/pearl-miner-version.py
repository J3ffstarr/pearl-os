#!/usr/bin/env python3
"""PearlOS mining sheet & SRBMiner-Multi version manager.

Runtime files in /var/lib/pearlos (overrideable with PEARL_STATE_DIR):
  - sheet.json          : active mining sheet (overrides WALLET/POOL/ALGO/EXTRA_ARGS/etc. from pearl.conf)
  - miner-version.json  : {"active": "4.0.1", "previous": "4.0.0", "switched_at": ...}
  - miner-hashes.json   : recorded SHA-256 hashes of downloaded SRBMiner tarballs

Miner binaries live side-by-side under /opt/pearl/srbminer/SRBMiner-Multi-<ver-with-dashes>/
(overrideable with PEARL_MINER_DIR).
"""
import hashlib, json, os, re, shlex, subprocess, sys, tarfile, time, urllib.request

STATE_DIR = os.environ.get("PEARL_STATE_DIR", "/var/lib/pearlos")
MINER_DIR = os.environ.get("PEARL_MINER_DIR", "/opt/pearl/srbminer")
SHEET_FILE = os.path.join(STATE_DIR, "sheet.json")
VER_FILE = os.path.join(STATE_DIR, "miner-version.json")
HASH_FILE = os.path.join(STATE_DIR, "miner-hashes.json")
VER_RE = re.compile(r"^[0-9]+(\.[0-9]+){1,3}$")


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    try:
        os.chmod(tmp, 0o644)
    except Exception:
        pass
    os.replace(tmp, path)


def validate_version(ver):
    v = str(ver or "").strip().lstrip("vV")
    if not VER_RE.match(v):
        raise ValueError("version must look like 4.0.1")
    return v


def ver_dir(ver):
    return os.path.join(MINER_DIR, "SRBMiner-Multi-" + ver.replace(".", "-"))


def ver_bin(ver):
    return os.path.join(ver_dir(ver), "SRBMiner-MULTI")


def installed_versions():
    out = []
    try:
        for name in sorted(os.listdir(MINER_DIR)):
            if name.startswith("SRBMiner-Multi-"):
                b = os.path.join(MINER_DIR, name, "SRBMiner-MULTI")
                if os.path.exists(b):
                    v = name[len("SRBMiner-Multi-"):].replace("-", ".")
                    out.append(v)
    except Exception:
        pass
    return out


def active_version(default_ver="4.0.1"):
    st = _read_json(VER_FILE, {})
    sh = _read_json(SHEET_FILE, {})
    v = st.get("active") or sh.get("miner_version") or default_ver
    return str(v)


def version_state(default_ver="4.0.1"):
    st = _read_json(VER_FILE, {})
    return {
        "active": active_version(default_ver),
        "previous": st.get("previous"),
        "switched_at": st.get("switched_at"),
        "installed": installed_versions(),
        "hashes": _read_json(HASH_FILE, {}),
    }


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_release_sha256(ver, filename):
    """Check GitHub release API for a published SHA-256 asset or digest."""
    api = f"https://api.github.com/repos/doktor83/SRBMiner-Multi/releases/tags/{ver}"
    req = urllib.request.Request(api, headers={"User-Agent": "PearlOS", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            rel = json.loads(r.read().decode())
    except Exception:
        return None
    for a in rel.get("assets") or []:
        if a.get("name") == filename and a.get("digest"):
            dig = str(a["digest"])
            if dig.startswith("sha256:"):
                return dig.split(":", 1)[1].strip().lower()
    for a in rel.get("assets") or []:
        nm = str(a.get("name") or "").lower()
        if ("sha256" in nm or "checksum" in nm) and a.get("browser_download_url"):
            try:
                r2 = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "PearlOS"})
                with urllib.request.urlopen(r2, timeout=12) as resp:
                    txt = resp.read().decode("utf-8", "replace")
                for line in txt.splitlines():
                    if filename in line:
                        m = re.search(r"\b([0-9a-fA-F]{64})\b", line)
                        if m:
                            return m.group(1).lower()
            except Exception:
                pass
    return None


def download_and_install_version(ver, url_override=None):
    """Download SRBMiner-Multi <ver>, verify SHA-256, extract side-by-side."""
    ver = validate_version(ver)
    vtag = ver.replace(".", "-")
    fname = f"SRBMiner-Multi-{vtag}-Linux.tar.gz"
    url = url_override or f"https://github.com/doktor83/SRBMiner-Multi/releases/download/{ver}/{fname}"
    os.makedirs(MINER_DIR, exist_ok=True)
    tgz = os.path.join(MINER_DIR, fname)

    if os.path.exists(ver_bin(ver)):
        hashes = _read_json(HASH_FILE, {})
        return {"ok": True, "version": ver, "already_installed": True,
                "sha256": hashes.get(ver), "warning": None}

    req = urllib.request.Request(url, headers={"User-Agent": "PearlOS"})
    with urllib.request.urlopen(req, timeout=90) as r, open(tgz + ".part", "wb") as f:
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)
    os.replace(tgz + ".part", tgz)

    actual = _sha256_file(tgz)
    published = None if url_override else _fetch_release_sha256(ver, fname)
    hashes = _read_json(HASH_FILE, {})
    warning = None

    if published:
        if actual != published:
            os.remove(tgz)
            raise ValueError(f"SHA-256 mismatch for SRBMiner {ver}: expected {published}, got {actual}")
        hashes[ver] = {"sha256": actual, "source": "github_release", "at": int(time.time())}
    elif ver in hashes and isinstance(hashes[ver], dict) and hashes[ver].get("sha256"):
        if actual != hashes[ver]["sha256"]:
            os.remove(tgz)
            raise ValueError(f"SHA-256 mismatch vs recorded hash for SRBMiner {ver}")
    else:
        hashes[ver] = {"sha256": actual, "source": "recorded_first_download", "at": int(time.time())}
        warning = f"Upstream release has no published SHA-256; recorded {actual[:16]}... on first download"

    _write_json(HASH_FILE, hashes)

    # Safe extract
    with tarfile.open(tgz, "r:gz") as tf:
        for m in tf.getmembers():
            if m.name.startswith("/") or ".." in m.name.split("/"):
                raise ValueError("unsafe path in miner archive")
        tf.extractall(MINER_DIR)
    if not os.path.exists(ver_bin(ver)):
        raise RuntimeError(f"extracted archive missing {ver_bin(ver)}")
    try:
        os.chmod(ver_bin(ver), 0o755)
    except Exception:
        pass
    return {"ok": True, "version": ver, "already_installed": False, "sha256": actual, "warning": warning}


def switch_version(ver, restart_fn=None, url_override=None, skip_download=False):
    ver = validate_version(ver)
    dl = {"ok": True, "version": ver, "already_installed": True, "sha256": None, "warning": None}
    if not skip_download and not os.path.exists(ver_bin(ver)):
        dl = download_and_install_version(ver, url_override=url_override)
    cur = active_version()
    st = {
        "active": ver,
        "previous": cur if cur != ver else _read_json(VER_FILE, {}).get("previous"),
        "switched_at": int(time.time()),
    }
    _write_json(VER_FILE, st)
    if restart_fn is not None:
        restart_fn()
    else:
        subprocess.run(["systemctl", "restart", "pearl-miner.service"], capture_output=True)
    return {"ok": True, "active": ver, "previous": st["previous"], "warning": dl.get("warning"), "sha256": dl.get("sha256")}


def revert_version(restart_fn=None):
    st = _read_json(VER_FILE, {})
    prev = st.get("previous")
    if not prev:
        return {"ok": False, "error": "no previous miner version recorded"}
    return switch_version(prev, restart_fn=restart_fn, skip_download=True)


# ---------------- Mining Sheets ----------------

def validate_sheet(body):
    if not isinstance(body, dict):
        raise ValueError("sheet must be a JSON object")
    name = str(body.get("name") or "").strip()[:80]
    coin = str(body.get("coin") or "").strip()[:32]
    algo = str(body.get("algo") or "").strip()[:48]
    wallet = str(body.get("wallet") or "").strip()[:200]
    pools = body.get("pools")
    if isinstance(pools, str):
        pools = [p.strip() for p in pools.split(",") if p.strip()]
    elif not isinstance(pools, list):
        p1 = str(body.get("pool") or "").strip()
        p2 = str(body.get("pool_backup") or "").strip()
        pools = [p for p in (p1, p2) if p]
    pools = [str(p).strip()[:200] for p in pools if str(p).strip()]
    if not algo:
        raise ValueError("algo is required")
    if not pools:
        raise ValueError("at least one pool URL is required")
    if not wallet:
        raise ValueError("wallet is required")
    for s in [algo, wallet] + pools:
        if any(c in s for c in ("\n", "\r", ";", "|", "`", "$")):
            raise ValueError("unsafe characters in sheet field")
    extra = str(body.get("extra_args") or "").strip()[:300]
    if any(c in extra for c in ("\n", "\r", ";", "|", "`", "$", "&")):
        raise ValueError("unsafe characters in extra_args")
    mver = str(body.get("miner_version") or "").strip()
    if mver:
        mver = validate_version(mver)
    return {
        "id": str(body.get("id") or name.lower().replace(" ", "-"))[:64],
        "name": name or f"{coin or algo} sheet",
        "coin": coin or algo.upper(),
        "algo": algo,
        "miner": str(body.get("miner") or "SRBMiner-MULTI")[:40],
        "miner_version": mver,
        "pools": pools,
        "wallet": wallet,
        "worker_template": str(body.get("worker_template") or "{rig}").strip()[:80],
        "password": str(body.get("password") or "x").strip()[:64],
        "tls": bool(body.get("tls", False)),
        "extra_args": extra,
        "applied_at": int(time.time()),
    }


def apply_sheet(body, restart_fn=None):
    sh = validate_sheet(body)
    _write_json(SHEET_FILE, sh)
    if sh.get("miner_version"):
        # Record desired version without failing if not yet downloaded (pearl-miner-start downloads if needed)
        cur = _read_json(VER_FILE, {})
        cur["previous"] = cur.get("active")
        cur["active"] = sh["miner_version"]
        cur["switched_at"] = int(time.time())
        _write_json(VER_FILE, cur)
    if restart_fn is not None:
        restart_fn()
    else:
        subprocess.run(["systemctl", "restart", "pearl-miner.service"], capture_output=True)
    return {"ok": True, "sheet": sh, "miner_restarted": True}


def active_sheet():
    d = _read_json(SHEET_FILE, {})
    return d if d.get("algo") else None


def print_miner_env(rig_name=""):
    """Print shell variables for pearl-miner-start.sh from sheet.json + miner-version.json."""
    sh = active_sheet() or {}
    vst = _read_json(VER_FILE, {})
    ver = vst.get("active") or sh.get("miner_version") or ""
    if ver:
        print(f"SHEET_MINER_VERSION={shlex.quote(str(ver))}")
    if sh:
        pools = sh.get("pools") or []
        if pools:
            print(f"SHEET_POOL={shlex.quote(str(pools[0]))}")
        if len(pools) > 1:
            print(f"SHEET_POOL_BACKUP={shlex.quote(str(pools[1]))}")
        if len(pools) > 2:
            print(f"SHEET_POOLS_EXTRA={shlex.quote(','.join(str(x) for x in pools[2:]))}")
        if sh.get("wallet"):
            print(f"SHEET_WALLET={shlex.quote(str(sh['wallet']))}")
        if sh.get("algo"):
            print(f"SHEET_ALGO={shlex.quote(str(sh['algo']))}")
        if sh.get("password"):
            print(f"SHEET_PASSWORD={shlex.quote(str(sh['password']))}")
        print(f"SHEET_TLS={shlex.quote('true' if sh.get('tls') else 'false')}")
        if sh.get("extra_args") is not None:
            print(f"SHEET_EXTRA_ARGS={shlex.quote(str(sh.get('extra_args') or ''))}")
        wt = str(sh.get("worker_template") or "").strip()
        if wt and rig_name:
            w = wt.replace("{rig}", rig_name).replace("{worker}", rig_name)
            print(f"SHEET_WORKER={shlex.quote(w)}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--print-env" in args:
        rig = args[args.index("--print-env") + 1] if len(args) > args.index("--print-env") + 1 else ""
        print_miner_env(rig)
    elif "--status" in args:
        print(json.dumps({"sheet": active_sheet(), "versions": version_state()}, indent=1))
