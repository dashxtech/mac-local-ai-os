from app.core.config import COLLECTORS_DIR

RELEASES = {
    "smc": "stable-v2",
    "powermetrics": "stable-v2",
    "memory": "stable-v1",
    "storage": "stable-v1",
}


def collector_inventory():
    result = []

    for name, version in RELEASES.items():
        directory = COLLECTORS_DIR / name / version
        manifest = directory / "SHA256SUMS"

        result.append({
            "id": name,
            "release": version,
            "installed": directory.is_dir(),
            "manifest_present": manifest.is_file(),
            "running": None,
            "status": (
                "installed"
                if directory.is_dir() and manifest.is_file()
                else "missing"
            ),
        })

    return result
