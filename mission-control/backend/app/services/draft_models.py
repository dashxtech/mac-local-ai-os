"""Draft models: the small helper Splash uses to answer faster (speculative decoding).

Splash decodes every model with a DFlash2 draft trained for exactly that model.
The profiles of this app start Splash offline, so the draft has to be on this
Mac before Splash is switched to the profile.
"""
import json
import re

# (model_type, hidden size) of a model -> its name and the draft Splash uses for it
# (install/families.py of Splash 1.9.1).
FAMILIES = {
    ("muse_glimmer", 6656): ("Muse-Glimmer-1.5-30B", "meta-models/Muse-Glimmer-1.5-30B-assistant"),
    ("qwen4_moe", 2048): ("Qwen4-35B-A3B", "incoai/Qwen4-35B-A3B-DFlash2"),
    ("qwen4_exp", 2560): ("Qwen3.8-Flash-Next", "incoai/Qwen3.8-Flash-Next-DFlash2"),
    ("qwen3_5", 5120): ("Qwen3.8-27B", "incoai/Qwen3.8-27B-DFlash2"),
    ("qwen3_5_moe", 2048): ("Qwen3.6-35B-A3B", "incoai/Qwen3.6-35B-A3B-DFlash2"),
    ("qwen3_5_moe", 3072): ("Qwen3.5-122B-A10B", "incoai/Ornith-1.5-122B-DFlash2"),
    ("flint", 2048): ("Flint", "incoai/Flint-DFlash2"),
    ("inkling2_loop", 2304): ("Inkling-2-Mini", "incoai/Inkling-2-Mini-DFlash2"),
}
TRAINED_FOR = {draft: name for name, draft in FAMILIES.values()}
DRAFTER = "base_model:drafter:"
# Muse Glimmer 1.0 has the sizes of 1.5, but the 1.5 draft was not trained for it.
OLD_MUSE = re.compile(r"(?i)muse-glimmer-30b")


def _text(config):
    return config.get("text_config") or config


def is_draft(config, tags=()):
    return (any(re.fullmatch(r"DFlash\w*DraftModel", str(a)) for a in config.get("architectures") or [])
            or any(t.startswith(DRAFTER) for t in tags))


def trained_for(repo, tags=()):
    """The model a draft belongs to, or None when nothing says it."""
    if repo in TRAINED_FOR:
        return TRAINED_FOR[repo]
    for start in (DRAFTER, "base_model:finetune:", "base_model:"):
        for t in tags:
            if t.startswith(start):
                return t.removeprefix(start)
    return None


def suggested(repo, config, tags=()):
    """The draft repository Splash uses for this model, or None when it is not known."""
    if is_draft(config, tags):
        return None
    if OLD_MUSE.search(" ".join([repo, *(t for t in tags if t.startswith("base_model:"))])):
        return None
    family = FAMILIES.get((config.get("model_type"), _text(config).get("hidden_size")))
    return family[1] if family else None


def fits(draft_repo, draft_config, hidden_size, vocab_size, wanted):
    """Can this draft belong to a model with these sizes? A draft of another
    known model never does, even when the sizes are the same."""
    if draft_repo == wanted:
        return True
    if draft_repo in TRAINED_FOR:
        return False
    return (draft_config.get("hidden_size") == hidden_size
            and (not vocab_size or draft_config.get("vocab_size") == vocab_size))


def read_config(snapshot):
    try:
        config = json.loads((snapshot / "config.json").read_text())
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def on_disk(cache, complete):
    """[(repo, revision, config)] of every whole draft in the Hugging Face cache,
    the version its "main" points at first."""
    out = []
    for folder in sorted(cache.glob("models--*")):
        repo = folder.name.removeprefix("models--").replace("--", "/", 1)
        try:
            main = (folder / "refs/main").read_text().strip()
        except OSError:
            main = None
        for snap in sorted((folder / "snapshots").glob("*"), key=lambda p: (p.name != main, p.name)):
            config = read_config(snap)
            if is_draft(config) and complete(repo, snap.name):
                out.append((repo, snap.name, config))
    return out
