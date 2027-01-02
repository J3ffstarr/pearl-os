"""Signed over-the-air updater for PearlOS Windows (SHA-256 + Ed25519 verified)."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

from pearl_common import PINNED_ED25519_PUBKEY_PEM, app_dir, log_event, verify_ed25519_pem

DEFAULT_REPO = "J3ffstarr/pearl-os"
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _download(url, dst, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "PearlOS-Windows-Updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dst, "wb") as f:
        shutil.copyfileobj(r, f)


def verify_bundle(asset_path, sha256_path, sig_path, pubkey_pem=PINNED_ED25519_PUBKEY_PEM):
    """Verify both SHA-256 and Ed25519 signature of a downloaded update bundle."""
    with open(asset_path, "rb") as f:
        data = f.read()
    expected_sha = open(sha256_path, encoding="utf-8").read().strip().split()[0].lower()
    got_sha = hashlib.sha256(data).hexdigest().lower()
    if got_sha != expected_sha:
        raise ValueError(f"SHA-256 mismatch: got {got_sha}, expected {expected_sha}")
    sig = open(sig_path, "rb").read()
    if not verify_ed25519_pem(pubkey_pem, data, sig):
        raise ValueError("Ed25519 signature verification FAILED - refusing update")
    return got_sha


def run_signed_update(tag="latest", repo=DEFAULT_REPO, url_base=None, target_dir=None, pubkey_pem=PINNED_ED25519_PUBKEY_PEM, restart_service=True):
    tag = str(tag or "latest").strip()
    if not SAFE_NAME_RE.match(tag):
        raise ValueError("invalid release tag")
    if url_base:
        base = url_base.rstrip("/")
    elif tag == "latest":
        base = f"https://github.com/{repo}/releases/latest/download"
    else:
        base = f"https://github.com/{repo}/releases/download/{tag}"

    dest = target_dir or app_dir()
    with tempfile.TemporaryDirectory(prefix="pearl-win-upd-") as work:
        manifest_path = os.path.join(work, "win-manifest.txt")
        _download(f"{base}/win-manifest.txt", manifest_path)
        meta = {}
        for line in open(manifest_path, encoding="utf-8"):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                meta[k.strip()] = v.strip()
        asset = meta.get("asset", "")
        rtag = meta.get("tag", tag)
        if not asset or not SAFE_NAME_RE.match(asset) or ".." in asset:
            raise ValueError(f"invalid asset name in win-manifest.txt: {asset!r}")

        asset_path = os.path.join(work, asset)
        sha_path = asset_path + ".sha256"
        sig_path = asset_path + ".sig"
        _download(f"{base}/{asset}", asset_path)
        _download(f"{base}/{asset}.sha256", sha_path)
        _download(f"{base}/{asset}.sig", sig_path)

        verify_bundle(asset_path, sha_path, sig_path, pubkey_pem=pubkey_pem)

        os.makedirs(dest, exist_ok=True)
        updated = []
        with zipfile.ZipFile(asset_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                name = os.path.basename(member.filename)
                if not name or name.lower() == "pearl.conf":
                    continue
                if not name.endswith((".py", ".ps1", ".cmd", ".md", ".example")):
                    continue
                out_path = os.path.join(dest, name)
                with zf.open(member, "r") as src, open(out_path + ".tmp", "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(out_path + ".tmp", out_path)
                updated.append(name)

    log_event("update", f"installed signed Windows update {rtag} ({len(updated)} files)")
    if restart_service and os.name == "nt":
        creation = subprocess.CREATE_NO_WINDOW
        subprocess.Popen(
            ["cmd", "/c", "timeout /t 2 >nul & schtasks /End /TN PearlOSWindowsAgent & schtasks /Run /TN PearlOSWindowsAgent"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation,
        )
    return {"ok": True, "tag": rtag, "files": updated, "message": f"Updated to {rtag} ({len(updated)} files)"}
