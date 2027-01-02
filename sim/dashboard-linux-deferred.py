"""Persistent Linux-only updates and display choices for dual-boot rigs."""
import copy, hashlib, hmac, json, os, re, threading, time

class LinuxDeferred:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except FileNotFoundError:
            self.data = {}

    def save(self):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)

    def view(self, rid):
        with self.lock:
            r = self.data.get(rid) or {}
            return {"update": r.get("update"), "display": copy.deepcopy(r.get("display") or {}),
                    "error": r.get("error")}

    def schedule_update(self, rid, tag):
        with self.lock:
            r = self.data.setdefault(rid, {})
            r["update"] = tag
            r.pop("update_at", None)
            r.pop("update_attempts", None)
            r.pop("update_cmd", None)
            r.pop("error", None)
            self.save()

    def set_display(self, rid, payload):
        with self.lock:
            r = self.data.setdefault(rid, {})
            d = r.setdefault("display", {})
            d.update(payload)
            r["display_revision"] = int(r.get("display_revision") or 0) + 1
            for k in ("display_at", "display_cmd", "display_attempts", "display_sent_revision"):
                r.pop(k, None)
            self.save()

    def clear_display(self, rid, payload):
        with self.lock:
            r = self.data.get(rid) or {}
            d = r.get("display") or {}
            changed = False
            for k in payload:
                if k in d:
                    del d[k]
                    changed = True
            if changed:
                r["display_revision"] = int(r.get("display_revision") or 0) + 1
                self.save()

    @staticmethod
    def supports_screens(version):
        m = re.fullmatch(r"v(\d{4})\.(\d{2})\.(\d{2})-linux(\d+)", str(version or ""))
        return bool(m and tuple(map(int, m.groups())) >= (2027, 1, 2, 3))

    def deliver(self, farm, rid, token):
        hub = farm.push
        with hub.lock:
            rig = hub.data.get("rigs", {}).get(rid) or {}
            linux = rig.get("token_sha256") or ""
        h = hashlib.sha256(str(token or "").encode()).hexdigest()
        if not linux or not hmac.compare_digest(h, linux):
            return
        rep = hub.report(rid)
        if not rep:
            return
        raw = rep.get("raw") or {}
        if str(raw.get("os") or "").lower() not in ("pearlos-linux", "linux"):
            return
        if time.time() - float(rep.get("at") or 0) > 120:
            return
        version = str(raw.get("pearlos_version") or "")
        now = time.time()
        with self.lock:
            r = self.data.get(rid)
            if not r:
                return
            changed = False
            target = r.get("update")
            if target:
                if version == target or (self.supports_screens(version) and version > target):
                    r.pop("update", None)
                    r["installed"] = version
                    r.pop("error", None)
                    changed = True
                elif now - float(r.get("update_at") or 0) >= 180:
                    attempts = int(r.get("update_attempts") or 0)
                    if attempts < 3:
                        cmd = hub.enqueue(rid, "update", "POST", "/api/update", {"tag": target})
                        r.update(update_at=now, update_attempts=attempts + 1, update_cmd=cmd["id"])
                        changed = True
                    elif not r.get("error"):
                        r["error"] = "Linux update did not complete after three attempts"
                        changed = True

            d = r.get("display") or {}
            if d and self.supports_screens(version) and not r.get("update"):
                cid = r.get("display_cmd")
                with hub.lock:
                    cmd = hub.commands.get(cid)
                if cmd and cmd.get("state") == "done" and 200 <= int(cmd.get("status") or 0) < 300:
                    patch = {}
                    sent = cmd.get("body") or {}
                    if "mode" in sent:
                        patch["display_mode"] = sent["mode"]
                    if "matrix_color" in sent:
                        patch["matrix_color"] = sent["matrix_color"]
                    hub.update_shared_config(rid, patch)
                    r["display"] = {}
                    r.pop("display_cmd", None)
                    changed = True
                elif not cid or now - float(r.get("display_at") or 0) >= 180:
                    attempts = int(r.get("display_attempts") or 0)
                    if attempts < 3:
                        cmd = hub.enqueue(rid, "display", "POST", "/api/display", dict(d))
                        r.update(display_cmd=cmd["id"], display_at=now, display_attempts=attempts + 1)
                        changed = True
            if changed:
                self.save()


def get(farm):
    hub = farm.push
    with hub.lock:
        obj = getattr(hub, "_linux_deferred", None)
        if obj is None:
            obj = LinuxDeferred(os.path.join(os.path.dirname(os.path.abspath(hub.path)), "linux-deferred.json"))
            hub._linux_deferred = obj
        return obj
