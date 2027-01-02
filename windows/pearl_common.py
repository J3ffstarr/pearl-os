"""Shared config, paths, logging, and pure-Python Ed25519 verification for PearlOS Windows."""
import base64
import hashlib
import json
import os
import socket
import time

VERSION = "v2027.01.02-win12"
DEFAULT_DASHBOARD_HOME = "https://pearl-rigs-jeff.netlify.app/dashboard.json"

# Exact same Ed25519 public key pinned in PearlOS Linux (/etc/pearl/update-signing.pub)
PINNED_ED25519_PUBKEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAu48tYC6VOvYQUCJaqarg2AxG9c/LIrb7iMTUbQctI6Q=
-----END PUBLIC KEY-----
"""


def data_dir():
    d = os.environ.get("PEARL_DATA_DIR")
    if d:
        return d
    if os.name == "nt":
        return os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "PearlOS")
    return os.path.expanduser("~/.pearlos-win")


def app_dir():
    return os.environ.get("PEARL_APP_DIR") or os.path.dirname(os.path.abspath(__file__))


def conf_path():
    return os.environ.get("PEARL_CONF_PATH") or os.path.join(data_dir(), "pearl.conf")


def state_dir():
    p = os.path.join(data_dir(), "state")
    os.makedirs(p, exist_ok=True)
    return p


def log_dir():
    p = os.path.join(data_dir(), "logs")
    os.makedirs(p, exist_ok=True)
    return p


def load_conf(path=None):
    p = path or conf_path()
    d = {}
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return d


def migrate_gpu_sharing_config(path=None):
    """Migrate old GPU-sharing settings in place, preserving other settings and file ACLs."""
    p = path or conf_path()
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return False
    bom = bytes([0xEF, 0xBB, 0xBF])
    prefix = bom if raw.startswith(bom) else b""
    text = raw[len(prefix):].decode("utf-8", errors="surrogateescape")
    lines = text.splitlines(keepends=True)

    def split(line):
        body = line.rstrip("\r\n")
        end = line[len(body):]
        if "=" not in body or body.lstrip().startswith("#"):
            return "", "", end
        k, v = body.split("=", 1)
        return k.strip(), v, end

    has_new = any(split(l)[0] == "AI_MODEL_VRAM_THRESHOLD_MB" for l in lines)
    out = []
    for line in lines:
        key, val, end = split(line)
        if key == "AI_PROCESS_NAMES":
            names = [x.strip() for x in val.strip().strip('"').strip("'").split(",") if x.strip()]
            kept = [x for x in names if "hermes" not in x.lower() and x.lower() != "llama"]
            out.append("AI_PROCESS_NAMES=" + ",".join(kept or [
                "strata", "llama-server", "ollama", "koboldcpp", "vllm", "comfyui"]) + end)
        elif key == "AI_VRAM_THRESHOLD_MB":
            if not has_new:
                out.append("AI_MODEL_VRAM_THRESHOLD_MB=4096" + end)
                has_new = True
        else:
            out.append(line)
    new = prefix + "".join(out).encode("utf-8", errors="surrogateescape")
    if new == raw:
        return False
    with open(p, "r+b") as f:
        f.seek(0)
        f.write(new)
        f.truncate()
    return True


def persist_oc_config(oc):
    """Save tuning in pearl.conf, preserving other settings and the file's permissions."""
    p = conf_path()
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return
    names = {
        "power_limit": "POWER_LIMIT",
        "lock_core_clock": "LOCK_CORE_CLOCK",
        "lock_mem_clock": "LOCK_MEM_CLOCK",
        "core_offset": "CORE_OFFSET",
        "mem_offset": "MEM_OFFSET",
    }
    values = {}
    for key, name in names.items():
        if key in oc and oc[key] is not None:
            values[name] = str(oc[key])
    if oc.get("profile") is not None:
        values["PROFILE"] = str(oc["profile"])
    if not values:
        return
    for value in values.values():
        if any(ch in value for ch in "\r\n"):
            raise ValueError("invalid OC value")
    bom = bytes([0xEF, 0xBB, 0xBF])
    prefix = bom if raw.startswith(bom) else b""
    text = raw[len(prefix):].decode("utf-8", errors="surrogateescape")
    newline = "\r\n" if "\r\n" in text else "\n"
    out = []
    seen = set()
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        key = body.split("=", 1)[0].strip() if "=" in body and not body.lstrip().startswith("#") else ""
        if key in values:
            seen.add(key)
            ending = line[len(body):] or newline
            out.append(f"{key}={values[key]}{ending}")
        else:
            out.append(line)
    result = "".join(out)
    for key, value in values.items():
        if key not in seen:
            if result and not result.endswith(("\n", "\r")):
                result += newline
            result += f"{key}={value}{newline}"
    new = prefix + result.encode("utf-8", errors="surrogateescape")
    if new != raw:
        with open(p, "r+b") as f:
            f.seek(0)
            f.write(new)
            f.truncate()

def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {} if default is None else default


def save_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def log_event(kind, msg):
    ev = {
        "at": int(time.time()),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": str(kind)[:32],
        "msg": str(msg)[:300],
    }
    try:
        p = os.path.join(log_dir(), "net-events.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev) + "\n")
    except Exception:
        pass


def recent_events(n=40):
    out = []
    try:
        p = os.path.join(log_dir(), "net-events.log")
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-n:]
        for line in lines:
            try:
                e = json.loads(line)
                if isinstance(e, dict):
                    out.append({k: e.get(k) for k in ("at", "time", "kind", "msg")})
            except ValueError:
                pass
    except Exception:
        pass
    return out


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def short_wallet(w):
    w = w or ""
    return w if len(w) <= 14 else (w[:8] + "..." + w[-6:])


# -------- Pure-Python RFC 8032 Ed25519 signature verification (zero dependencies) --------
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if (x * x - xx) % _P != 0:
        return None
    if x % 2 != 0:
        x = _P - x
    return x


_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = _xrecover(_BY)
_B = (_BX, _BY, 1, (_BX * _BY) % _P)
_ID = (0, 1, 1, 0)


def _ed_add(P, Q):
    X1, Y1, Z1, T1 = P
    X2, Y2, Z2, T2 = Q
    A = ((Y1 - X1) * (Y2 - X2)) % _P
    B = ((Y1 + X1) * (Y2 + X2)) % _P
    C = (2 * T1 * T2 * _D) % _P
    D = (2 * Z1 * Z2) % _P
    E = (B - A) % _P
    F = (D - C) % _P
    G = (D + C) % _P
    H = (B + A) % _P
    return ((E * F) % _P, (G * H) % _P, (F * G) % _P, (E * H) % _P)


def _ed_mul(P, e):
    R = _ID
    Q = P
    while e > 0:
        if e & 1:
            R = _ed_add(R, Q)
        Q = _ed_add(Q, Q)
        e >>= 1
    return R


def _ed_decode(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little") & ((1 << 255) - 1)
    if y >= _P:
        return None
    sign = (b[31] >> 7) & 1
    x = _xrecover(y)
    if x is None:
        return None
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _ed_eq(P, Q):
    return (P[0] * Q[2] - Q[0] * P[2]) % _P == 0 and (P[1] * Q[2] - Q[1] * P[2]) % _P == 0


def parse_ed25519_pem_pubkey(pem_text):
    lines = [l.strip() for l in pem_text.strip().splitlines() if l.strip() and not l.startswith("-----")]
    der = base64.b64decode("".join(lines))
    # SubjectPublicKeyInfo for Ed25519: 12-byte ASN.1 header + 32-byte raw key
    prefix = bytes.fromhex("302a300506032b6570032100")
    if len(der) == 44 and der.startswith(prefix):
        return der[12:]
    if len(der) == 32:
        return der
    raise ValueError("Not a valid Ed25519 SPKI PEM public key")


def verify_ed25519_pem(pem_text, message, signature):
    """Verify an Ed25519 signature (64 raw bytes) against a PEM public key. Returns bool."""
    if not isinstance(signature, (bytes, bytearray)) or len(signature) != 64:
        return False
    try:
        pk = parse_ed25519_pem_pubkey(pem_text)
        A = _ed_decode(pk)
        R = _ed_decode(signature[:32])
        if A is None or R is None:
            return False
        S = int.from_bytes(signature[32:], "little")
        if S >= _L:
            return False
        h = int.from_bytes(hashlib.sha512(signature[:32] + pk + message).digest(), "little") % _L
        lhs = _ed_mul(_B, S)
        rhs = _ed_add(R, _ed_mul(A, h))
        return _ed_eq(lhs, rhs)
    except Exception:
        return False
