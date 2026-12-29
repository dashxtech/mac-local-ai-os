"""169A: which numbers we keep in history, pulled from the live telemetry snapshot."""

GIB = 2 ** 30

# name: (label, unit, group)
CATALOG = {
    "cpu_percent": ("CPU utilization", "%", "hardware"),
    "load_1m": ("Load average (1 min)", "", "hardware"),
    "cpu_active_percent": ("CPU active residency", "%", "hardware"),
    "gpu_active_percent": ("GPU active residency", "%", "hardware"),
    "gpu_mhz": ("GPU frequency", "MHz", "hardware"),
    "cpu_temp_c": ("CPU temperature", "°C", "hardware"),
    "gpu_temp_c": ("GPU temperature", "°C", "hardware"),
    "fan_0_rpm": ("Fan 1", "RPM", "hardware"),
    "fan_1_rpm": ("Fan 2", "RPM", "hardware"),
    "thermal_level": ("Thermal pressure (0 nominal … 3 critical)", "", "hardware"),
    "power_cpu_w": ("CPU power", "W", "power"),
    "power_gpu_w": ("GPU power", "W", "power"),
    "power_ane_w": ("ANE power", "W", "power"),
    "power_total_w": ("Chip power (CPU+GPU+ANE)", "W", "power"),
    "mem_used_percent": ("Memory used", "%", "memory"),
    "mem_wired_gib": ("Wired memory", "GiB", "memory"),
    "mem_compressed_gib": ("Compressed memory", "GiB", "memory"),
    "mem_pressure": ("Memory pressure level", "", "memory"),
    "swap_used_gib": ("Swap used", "GiB", "memory"),
    "kv_cache_gib": ("KV cache", "GiB", "memory"),
    "model_fixed_gib": ("Model weights (fixed)", "GiB", "memory"),
    "splash_active": ("Active requests", "", "ai"),
    "splash_waiting": ("Waiting requests", "", "ai"),
    "disk_used_percent": ("System volume used", "%", "storage"),
    "disk_free_gib": ("System volume free", "GiB", "storage"),
    "disk_read_mibs": ("Disk read", "MiB/s", "storage"),
    "disk_write_mibs": ("Disk write", "MiB/s", "storage"),
    "ssd_temp_c": ("SSD temperature", "°C", "storage"),
    "ssd_wear_percent": ("SSD wear (percentage used)", "%", "storage"),
}

THERMAL = {"nominal": 0, "fair": 1, "moderate": 1, "serious": 2, "heavy": 2, "critical": 3, "trapping": 3, "sleeping": 3}


def _d(x):
    return x if isinstance(x, dict) else {}


def _num(x):
    if isinstance(x, bool) or x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _data(native, name):
    rec = _d(_d(native).get(name))
    if rec.get("stale") or rec.get("status") not in ("available", None):
        return {}
    return _d(rec.get("data"))


def extract(system, native):
    """Flat {metric: value} for one sample; missing sensors are simply left out."""
    out = {}
    system = _d(system)
    cpu = _d(system.get("cpu"))
    mem = _d(system.get("memory"))
    disk = _d(system.get("storage"))
    out["cpu_percent"] = _num(cpu.get("utilization_percent"))
    la = cpu.get("load_average")
    out["load_1m"] = _num(la[0]) if isinstance(la, list) and la else None
    out["mem_used_percent"] = _num(mem.get("utilization_percent"))
    out["disk_used_percent"] = _num(disk.get("utilization_percent"))
    free = _num(disk.get("free_bytes"))
    out["disk_free_gib"] = free / GIB if free is not None else None

    power = _data(native, "powermetrics")
    pcpu, pgpu, watts = _d(power.get("cpu")), _d(power.get("gpu")), _d(power.get("power"))
    out["cpu_active_percent"] = _num(pcpu.get("active_percent"))
    out["gpu_active_percent"] = _num(pgpu.get("active_percent"))
    out["gpu_mhz"] = _num(pgpu.get("frequency_mhz"))
    for k, m in (("cpu_w", "power_cpu_w"), ("gpu_w", "power_gpu_w"), ("ane_w", "power_ane_w"), ("combined_w", "power_total_w")):
        out[m] = _num(watts.get(k))
    tp = power.get("thermal_pressure")
    if isinstance(tp, str):
        out["thermal_level"] = THERMAL.get(tp.strip().lower())

    sensors = _d(_data(native, "smc").get("metrics"))
    for k, m in (("cpu_temperature", "cpu_temp_c"), ("gpu_temperature", "gpu_temp_c"), ("fan_0", "fan_0_rpm"), ("fan_1", "fan_1_rpm")):
        out[m] = _num(_d(sensors.get(k)).get("value"))

    memory = _data(native, "memory")
    phys, comp = _d(memory.get("physical")), _d(memory.get("compression"))
    for v, m in ((phys.get("wired_bytes"), "mem_wired_gib"), (comp.get("physical_bytes"), "mem_compressed_gib"),
                 (_d(memory.get("swap")).get("used_bytes"), "swap_used_gib")):
        n = _num(v)
        out[m] = n / GIB if n is not None else None
    out["mem_pressure"] = _num(_d(memory.get("pressure")).get("raw_level"))

    sm = _d(_data(native, "splash").get("metrics"))
    for acc, m in (("kv", "kv_cache_gib"), ("fixed", "model_fixed_gib")):
        n = _num(sm.get(f'splash_memory_account_bytes{{account="{acc}",measure="current"}}'))
        out[m] = n / GIB if n is not None else None
    out["splash_active"] = _num(sm.get("splash_frontend_active"))
    out["splash_waiting"] = _num(sm.get("splash_frontend_waiting"))

    sections = _d(_data(native, "storage").get("sections"))

    def section(key):
        s = _d(sections.get(key))
        return _d(s.get("data")) if s.get("stale") is False else {}

    rd = wr = None
    for d in section("io").get("drivers") or []:
        io = _d(_d(d).get("interval"))
        r, w = _num(io.get("read_bytes_per_second")), _num(io.get("write_bytes_per_second"))
        if r is not None:
            rd = (rd or 0) + r
        if w is not None:
            wr = (wr or 0) + w
    out["disk_read_mibs"] = rd / 2 ** 20 if rd is not None else None
    out["disk_write_mibs"] = wr / 2 ** 20 if wr is not None else None
    temps, wear = [], []
    for dev in section("smart").get("devices") or []:
        mt = _d(_d(dev).get("metrics"))
        t, u = _num(mt.get("temperature_celsius_estimated")), _num(mt.get("percentage_used"))
        if t is not None:
            temps.append(t)
        if u is not None:
            wear.append(u)
    out["ssd_temp_c"] = max(temps) if temps else None
    out["ssd_wear_percent"] = max(wear) if wear else None
    return {k: round(v, 4) for k, v in out.items() if v is not None}
