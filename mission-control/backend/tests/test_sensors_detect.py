"""Sensors on other Mac models: build the sensors file from what the SMC reports."""
import json

from app.services import sensors_detect as sd


def test_build_config_groups_keys_by_prefix():
    temps = [{"key": "Tp01", "value": 48.5}, {"key": "Te05", "value": 41.0}, {"key": "Tg0f", "value": 39.2},
             {"key": "Tm02", "value": 35.0}, {"key": "TB0T", "value": 30.1}, {"key": "Tp09", "value": 0.0},
             {"key": "Ta0P", "value": 25.0}, {"key": "TH0x", "value": None}]
    fans = [{"key": "FNum", "value": 1}, {"key": "F0Ac", "value": 1200.0}, {"key": "F0Mx", "value": 4900}]
    cfg = sd.build_config("Mac15,3", temps, fans)
    by = {g["id"]: g for g in cfg["groups"]}
    assert by["cpu_temperature"]["keys"] == ["Te05", "Tp01"]        # 0 °C reading dropped
    assert by["gpu_temperature"]["keys"] == ["Tg0f"] and "battery_temperature" in by
    assert "storage_temperature" not in by                          # no valid reading
    assert by["fan_0"]["keys"] == ["F0Ac"] and "fan_1" not in by
    assert cfg["hardware_model"] == "Mac15,3"


def test_config_path_uses_bundled_file_on_the_tuned_model(tmp_path, monkeypatch):
    bundled = tmp_path / "sensors.json"
    bundled.write_text(json.dumps({"hardware_model": "Mac17,14"}))
    monkeypatch.setattr(sd, "BUNDLED", bundled)
    monkeypatch.setattr(sd, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(sd, "hardware_model", lambda: "Mac17,14")
    assert sd.config_path() is None
    monkeypatch.setattr(sd, "hardware_model", lambda: "Mac14,2")
    monkeypatch.setattr(sd, "_readings", lambda mode: [{"key": "Tp01", "value": 50.0}] if mode == "temperatures"
                        else [{"key": "F0Ac", "value": 0.0}])
    path = sd.config_path()
    assert path.name == "Mac14,2.json"
    groups = {g["id"] for g in json.loads(path.read_text())["groups"]}
    assert groups == {"cpu_temperature", "fan_0"}
    assert sd.config_path() == path      # made once, then reused
