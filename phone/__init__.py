"""Appy on the phone: the paired Android app talks to Appy over Tailscale (see phone/server.py)."""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
from pathlib import Path

PORT = 8005
PHONE_DEVICES = Path.home() / ".local/share/appy/phone-devices.json"
PHOTOS = Path.home() / "Pictures" / "Appy"


def tailnet_self(run=subprocess.run) -> dict | None:
    """This laptop on the tailnet: {"ip": "100.x.y.z", "names": {...}}, or None when
    Tailscale is missing, stopped or says nothing usable."""
    try:
        done = run(["tailscale", "status", "--json"], capture_output=True, text=True,
                   timeout=5, check=True)
        data = json.loads(done.stdout)
        me = data["Self"]
        if data.get("BackendState", "Running") != "Running":
            return None
        ip = next(i for i in me.get("TailscaleIPs") or []
                  if ipaddress.ip_address(i).version == 4)
        # MagicDNS's short name is the DNS name's first label, which needn't be the HostName
        dns = me.get("DNSName") or ""
        names = {n.rstrip(".") for n in (me.get("HostName"), dns, dns.split(".")[0]) if n}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
            AttributeError, StopIteration):
        return None
    return {"ip": ip, "names": names}


def build(env=os.environ, *, tailnet=tailnet_self, **kwargs):
    """The Phone, or None when it's off (APPY_PHONE=0, or no Tailscale and no APPY_PHONE_HOST).
    What `Phone.start` needs is left on `phone.listen` as (host, port, allowed_hosts).
    `kwargs` go to Phone; `pairing` and `photos_dir` default to the real ones."""
    if env.get("APPY_PHONE") == "0":
        return None
    override = (env.get("APPY_PHONE_HOST") or "").strip()
    if override:
        try:
            unspecified = ipaddress.ip_address(override.strip("[]")).is_unspecified
        except ValueError:
            unspecified = False
        if unspecified:
            print(f"[phone] off: APPY_PHONE_HOST={override} would listen on every network")
            return None
        host, allowed = override, {override}
    else:
        me = tailnet()
        if me is None:
            print("[phone] off: Tailscale isn't running here (set APPY_PHONE_HOST to force)")
            return None
        host, allowed = me["ip"], {me["ip"], *me["names"]}
    from phone.hub import Phone
    from tablet.pairing import Pairing
    kwargs.setdefault("pairing", Pairing(PHONE_DEVICES))
    kwargs.setdefault("photos_dir", Path((env.get("APPY_PHONE_PHOTOS") or "").strip() or PHOTOS))
    phone = Phone(**kwargs)
    phone.listen = (host, PORT, allowed)
    return phone
