#!/usr/bin/env python3
"""Local AI OS node agent (169L).

Runs on another computer (Linux server, Proxmox VM, another Mac) and reports
its resources, models and services to Local AI OS over HTTPS. Python 3.8+,
standard library only.

Normally installed with the one-line command from Nodes > Add node, which runs
install-node.sh: it enrolls this machine and starts the agent as a service.

By hand:
    python3 local_ai_node.py --server https://192.168.1.10:8443 --ca ca.crt --code ABCD-1234-EF56
    python3 local_ai_node.py          # afterwards; keeps reporting

Ollama, LM Studio and vLLM on this machine are found automatically; use
--serve-url for another address, or --serve-url none to report health only.
The token is stored in ~/.config/local-ai-node/node.json (mode 600).
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

VERSION = "1.3"
CONF_DIR = os.path.expanduser(os.environ.get("LOCAL_AI_NODE_DIR", "~/.config/local-ai-node"))
CONF = os.path.join(CONF_DIR, "node.json")
# A newer agent downloaded from the app. The installed file belongs to root on Linux,
# so an update lives here and the installed file hands over to it.
UPDATED = os.path.join(CONF_DIR, "agent.py")
update_error = None


def load_conf():
    try:
        with open(CONF) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_conf(c):
    os.makedirs(CONF_DIR, mode=0o700, exist_ok=True)
    tmp = CONF + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, CONF)


def ssl_context(ca):
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    # Python 3.13+ also demands extensions that certificates made by older
    # versions of the app do not have. The chain and host name are still checked.
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


# Nodes talk only to machines on the LAN, so a proxy set in the environment is ignored.
NO_PROXY = urllib.request.ProxyHandler({})
LOCAL = urllib.request.build_opener(NO_PROXY)


def post(server, path, body, ca, token=None, timeout=15):
    data = json.dumps(body).encode()
    req = urllib.request.Request(server.rstrip("/") + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    opener = urllib.request.build_opener(NO_PROXY, urllib.request.HTTPSHandler(context=ssl_context(ca)))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


# ---- updating itself --------------------------------------------------------------

def number(version):
    return [int(x) for x in re.findall(r"\d+", version or "")]


def run_updated():
    """Continue as the downloaded agent when it is newer than this file."""
    if os.path.realpath(__file__) == os.path.realpath(UPDATED):
        return
    try:
        with open(UPDATED) as f:
            found = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
    except OSError:
        return
    if found and number(found.group(1)) > number(VERSION):
        os.execv(sys.executable, [sys.executable, "-u", UPDATED] + sys.argv[1:])


def update(conf, want):
    """Get the agent this app offers, check it, try it, and run it from now on.

    Only after Update was pressed in the app. It comes over the same checked
    HTTPS connection as everything else.
    """
    global update_error
    if want.get("version") == VERSION or not number(want.get("version")):
        return
    new = UPDATED + ".new"
    try:
        opener = urllib.request.build_opener(NO_PROXY, urllib.request.HTTPSHandler(context=ssl_context(conf.get("ca"))))
        with opener.open(conf["server"].rstrip("/") + "/api/v1/node-agent/script", timeout=60) as r:
            code = r.read()
        if hashlib.sha256(code).hexdigest() != want.get("sha256"):
            raise ValueError("the download is damaged")
        with open(new, "wb") as f:
            f.write(code)
        test = subprocess.run([sys.executable, new, "--check"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        if test.returncode != 0:
            raise ValueError("the new agent did not work: " + test.stdout.decode(errors="replace").strip()[-200:])
        os.replace(new, UPDATED)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        update_error = str(exc)[:120]
        print("Not updated: " + update_error, file=sys.stderr)
        return
    print("Updated to version " + want["version"])
    os.execv(sys.executable, [sys.executable, "-u", UPDATED])


# ---- facts -----------------------------------------------------------------------

_last_cpu = None


def cpu_percent():
    global _last_cpu
    try:
        with open("/proc/stat") as f:
            vals = [int(x) for x in f.readline().split()[1:]]
        idle, total = vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)
        prev, _last_cpu = _last_cpu, (idle, total)
        if prev and total > prev[1]:
            return round(100 * (1 - (idle - prev[0]) / (total - prev[1])), 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(["ps", "-A", "-o", "%cpu"], capture_output=True, text=True, timeout=5).stdout
        cores = os.cpu_count() or 1
        return round(min(100.0, sum(float(x) for x in out.split()[1:]) / cores), 1)
    except (OSError, ValueError):
        return None


def memory():
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        return info.get("MemTotal"), info.get("MemAvailable")
    except OSError:
        pass
    try:  # macOS
        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
        vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
        page = 16384 if "16384" in vm.splitlines()[0] else 4096
        free = 0
        for line in vm.splitlines():
            if line.startswith(("Pages free", "Pages inactive", "Pages speculative")):
                free += int(line.split(":")[1].strip().rstrip(".")) * page
        return total, free
    except (OSError, ValueError, IndexError):
        return None, None


def uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except OSError:
        return None


def gpus():
    if not shutil.which("nvidia-smi"):
        return []
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
    except OSError:
        return []
    res = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) == 5:
            def n(x):
                try:
                    return float(x)
                except ValueError:
                    return None
            res.append({"name": p[0], "memory_total_mib": n(p[1]), "memory_used_mib": n(p[2]),
                        "utilization_percent": n(p[3]), "temperature_c": n(p[4])})
    return res


def models(serve_url):
    """Model ids from an OpenAI-compatible endpoint, or None when nothing answers there."""
    try:
        with LOCAL.open(serve_url.rstrip("/") + "/models", timeout=5) as r:
            data = json.loads(r.read().decode())
        return [m["id"] for m in data.get("data") or [] if m.get("id")]
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


ENGINES = (("Ollama", 11434), ("LM Studio", 1234), ("vLLM", 8000))


def lan_ip(server):
    """This machine's address as the Local AI OS Mac sees it."""
    try:
        u = urlparse(server)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((u.hostname, u.port or 443))  # UDP: nothing is sent
            return s.getsockname()[0]
    except (OSError, ValueError, TypeError):
        return None


def find_engine(server):
    """(serve_url, models, engine only reachable from this machine itself or None)"""
    ip, local_only = lan_ip(server), None
    for name, port in ENGINES:
        if ip:
            url = f"http://{ip}:{port}/v1"
            found = models(url)
            if found is not None:
                return url, found, None
        if local_only is None and models(f"http://127.0.0.1:{port}/v1") is not None:
            local_only = name
    return None, [], local_only


SMALL = 2 * 1024 ** 3   # boot and EFI partitions are not worth showing


def usage(mount, name):
    try:
        u = shutil.disk_usage(mount)
        return {"name": name, "mount": mount, "total_bytes": u.total, "free_bytes": u.free}
    except OSError:
        return None


def linux_disks(devices):
    """lsblk tree -> file systems in use, plus disks and space nobody uses."""
    found = {}

    def walk(dev):
        kind, size = dev.get("type"), int(dev.get("size") or 0)
        if kind in ("rom", "loop") or str(dev.get("name")).startswith("zram"):
            return
        children = dev.get("children") or []
        mounts = [m for m in (dev.get("mountpoints") or [dev.get("mountpoint")]) if m]
        name = dev.get("name")
        real = sorted((m for m in mounts if m.startswith("/")), key=len)
        if real:  # the shortest path is the real one, others are bind mounts
            item = usage(real[0], name)
            if item and item["total_bytes"] >= SMALL:
                found[name] = item
        elif not mounts and not children and size >= SMALL and dev.get("fstype") not in ("swap", "zfs_member"):
            found[name] = {"name": name, "mount": None, "total_bytes": size,
                           "state": "not mounted" if dev.get("fstype") else "empty"}
        if kind == "disk" and children and all(c.get("type") == "part" for c in children):
            left = size - sum(int(c.get("size") or 0) for c in children)
            if left > 2 * SMALL:
                found[name + "-free"] = {"name": name, "mount": None, "total_bytes": left, "state": "unpartitioned"}
        for c in children:
            walk(c)

    for d in devices:
        walk(d)
    return list(found.values())


def disks():
    """Every disk of this machine, not only the one with the system."""
    out = []
    if shutil.which("lsblk"):
        for column in ("MOUNTPOINTS", "MOUNTPOINT"):  # the plural exists since util-linux 2.37
            try:
                r = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,TYPE,SIZE,FSTYPE," + column],
                                   capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    out = linux_disks(json.loads(r.stdout).get("blockdevices") or [])
                    break
            except (OSError, ValueError, subprocess.SubprocessError):
                break
    elif platform.system() == "Darwin":
        try:
            text = subprocess.run(["df", "-Pkl"], capture_output=True, text=True, timeout=10).stdout
            for line in text.splitlines()[1:]:
                p = line.split(None, 5)
                if len(p) == 6 and p[5].startswith("/Volumes/"):
                    out.append(usage(p[5], p[5][len("/Volumes/"):]))
        except (OSError, subprocess.SubprocessError):
            pass
    out = [d for d in out if d]
    if not any(d["mount"] == "/" for d in out):  # ZFS root, containers, macOS
        out.append(usage("/", "system"))
    return sorted((d for d in out if d), key=lambda d: (d["mount"] != "/", d["mount"] is None, d["mount"] or d["name"]))


def services(names):
    out = []
    for n in names:
        active = None
        if shutil.which("systemctl"):
            active = subprocess.run(["systemctl", "is-active", "--quiet", n]).returncode == 0
        elif shutil.which("pgrep"):
            active = subprocess.run(["pgrep", "-f", n], capture_output=True).returncode == 0
        out.append({"name": n, "active": bool(active)})
    return out


def facts(conf):
    total, avail = memory()
    disk = shutil.disk_usage("/")
    chosen, local_only = conf.get("serve_url"), None
    if chosen == "none":
        serve_url, found = None, []
    elif chosen:
        serve_url, found = chosen, models(chosen) or []
    else:
        serve_url, found, local_only = find_engine(conf.get("server"))
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    return {"hostname": socket.gethostname(), "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(), "agent_version": VERSION, "cpu_count": os.cpu_count(),
            "cpu_percent": cpu_percent(), "load_1m": load, "mem_total_bytes": total, "mem_available_bytes": avail,
            "disks": disks(), "disk_total_bytes": disk.total, "disk_free_bytes": disk.free, "uptime_seconds": uptime(),
            "gpus": gpus(), "models": found, "services": services(conf.get("services", [])),
            "serve_url": serve_url, "engine_local_only": local_only, "update_error": update_error}


def main():
    global update_error
    run_updated()
    ap = argparse.ArgumentParser(description="Local AI OS node agent")
    ap.add_argument("--server", help="https://<mac>:8443 (Local AI OS LAN address)")
    ap.add_argument("--ca", help="path to the Local AI OS CA certificate (ca.crt)")
    ap.add_argument("--code", help="one-time enrollment code from the Nodes page")
    ap.add_argument("--name", default=socket.gethostname(), help="name shown in Local AI OS")
    ap.add_argument("--serve-url", help="OpenAI-compatible API of this node (default: find Ollama, LM Studio or vLLM; 'none' = health only)")
    ap.add_argument("--service", action="append", default=None, help="service to report (repeatable), e.g. ollama")
    ap.add_argument("--once", action="store_true", help="send one report and exit")
    ap.add_argument("--check", action="store_true", help="send one report; fails when that does not work")
    a = ap.parse_args()

    conf = load_conf()
    for k, v in (("server", a.server), ("ca", os.path.abspath(a.ca) if a.ca else None), ("serve_url", a.serve_url)):
        if v:
            conf[k] = v
    if a.service is not None:
        conf["services"] = a.service
    if not conf.get("server"):
        sys.exit("Missing --server (first run) – see --help")

    if a.code:
        try:
            # An existing token keeps this machine the same node when it is installed again.
            r = post(conf["server"], "/api/v1/node-agent/register",
                     {"code": a.code, "name": a.name[:60], "info": facts(conf)}, conf.get("ca"), conf.get("token"))
        except urllib.error.HTTPError as exc:
            try:
                why = json.loads(exc.read().decode()).get("detail")
            except (OSError, ValueError, AttributeError):
                why = None
            sys.exit(f"Could not enroll: {why or 'HTTP %s' % exc.code}")
        except (OSError, ValueError) as exc:
            sys.exit(f"Could not reach {conf['server']}: {exc}")
        conf["node_id"], conf["token"] = r["node_id"], r["token"]
        save_conf(conf)
        print(f"Enrolled as node '{conf['node_id']}'. Token saved to {CONF}.")
    elif not conf.get("token"):
        sys.exit("Not enrolled yet: run once with --code from the Nodes page.")
    else:
        save_conf(conf)

    cpu_percent()  # prime the CPU counter
    interval = 15
    while True:
        try:
            r = post(conf["server"], "/api/v1/node-agent/heartbeat", facts(conf), conf.get("ca"), conf["token"])
            interval = int(r.get("interval", 15))
            if a.check:
                return
            if isinstance(r.get("update"), dict) and not a.once:
                update(conf, r["update"])
            else:
                update_error = None
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                # Exit code 0, so systemd and launchd do not start it again and again.
                print("This node was removed in Local AI OS. To connect it again, use a new command from Add node.")
                sys.exit(0)
            print(f"Heartbeat failed: HTTP {exc.code}", file=sys.stderr)
        except (OSError, ValueError) as exc:
            print(f"Heartbeat failed: {exc}", file=sys.stderr)
        if a.check:
            sys.exit(1)
        if a.once:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()
