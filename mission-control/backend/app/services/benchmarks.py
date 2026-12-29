"""163I/163J: automatic benchmark of the loaded local model and comparison.

A benchmark sends a fixed set of prompts to Splash (one at a time, using
the same lock as Ask AI so it never overlaps with chats or model
operations) and records time to first token, decode speed and prompt
processing speed. Results are appended to data/benchmarks.jsonl.
"""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR
from app.providers.splash import splash
from app.services import ai_gateway
from app.services import model_operations as management
from app.services.model_manager import inventory

router = APIRouter(
    prefix="/api/v1/models/benchmarks",
    tags=["benchmarks"],
    dependencies=[Depends(management.authorize)],
)

RESULTS = DATA_DIR / "benchmarks.jsonl"

SUITES = {
    "quick": [
        ("short", "Explain in three sentences what BGP route reflectors do.", 256),
        ("code", "Write a Python function that parses 'show ip interface brief' "
                 "output into a list of dicts. Code only.", 512),
    ],
    "standard": [
        ("short", "Explain in three sentences what BGP route reflectors do.", 256),
        ("code", "Write a Python function that parses 'show ip interface brief' "
                 "output into a list of dicts. Code only.", 512),
        ("long_prompt", "Summarize the following log in 5 bullet points:\n"
         + "\n".join(f"Dec 16 10:{i % 60:02d}:00 router1 %LINEPROTO-5-UPDOWN: "
                     f"Line protocol on Interface Gi0/{i % 48}, changed state "
                     f"to {'up' if i % 3 else 'down'}" for i in range(400)), 256),
        ("reasoning", "A switch has 48 ports, 6 are uplinks and 10% of the rest "
                      "are faulty. How many working access ports are there? "
                      "Show the calculation briefly.", 256),
    ],
}

# Long generations: at 300+ tok/s a 200 token answer takes well under a
# second, so per request overhead (prefill, HTTP, final chunk) hides the
# real decode speed. These prompts produce ~2000 tokens, comparable with
# a direct Splash CLI test.
SUITES["throughput"] = [
    ("long_prose", "Write a detailed technical guide (about 1500 words) on "
                   "designing an OSPF multi-area network for a campus with "
                   "three buildings. Use headings and bullet points.", 2048),
    ("long_code", "Write a complete, well commented Python module (about 300 "
                  "lines) that parses Cisco IOS running-config files into "
                  "structured JSON: interfaces, VLANs, static routes, ACLs. "
                  "Include a CLI entry point and unit tests.", 2048),
]

running = {"id": None}


class BenchmarkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite: str = Field(default="quick", pattern="^(quick|standard|throughput)$")
    label: str | None = Field(default=None, max_length=80)
    preset: str | None = Field(default=None, max_length=60)


async def run_prompt(model, prompt, max_tokens, preset=None):
    messages = [{"role": "user", "content": prompt}]
    temperature = 0
    if preset:
        temperature = preset["temperature"]
        if preset.get("system_prompt"):
            messages.insert(0, {"role": "system",
                                "content": preset["system_prompt"]})
        # Reasoning needs room to think before answering.
        if preset.get("reasoning") not in (None, "auto", "none"):
            max_tokens = max(max_tokens, min(preset["max_tokens"], 4096))
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if preset and preset.get("reasoning") not in (None, "auto"):
        payload["reasoning_effort"] = preset["reasoning"]
    acc = ai_gateway.StreamAccumulator()
    started = time.monotonic()
    async with splash.client() as client:
        async with client.stream(
            "POST", "/v1/chat/completions", json=payload
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                acc.feed(line)
    stats = acc.stats()
    total = time.monotonic() - started
    ttft = stats.get("ttft")
    prompt_tokens = stats.get("prompt_tokens")
    prefill = (
        round(prompt_tokens / ttft, 1)
        if prompt_tokens and ttft and ttft > 0 else None
    )
    return {
        "ttft_s": ttft,
        "time_to_answer_s": stats.get("time_to_answer"),
        "reasoning_chars": stats.get("reasoning_chars", 0),
        "reasoning_effort": payload.get("reasoning_effort"),
        "decode_tps": stats.get("speed"),
        "prefill_tps": prefill,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": stats.get("tokens"),
        "total_s": round(total, 3),
        "finish": stats.get("finish"),
    }


def append_result(record):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(RESULTS, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(record) + "\n")


def load_results():
    try:
        lines = RESULTS.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


@router.post("", status_code=201)
async def run_benchmark(body: BenchmarkRequest):
    preset = None
    if body.preset:
        from app.services.presets import load as load_presets
        preset = load_presets().get(body.preset)
        if preset is None:
            raise HTTPException(404, "Preset not found")

    await ai_gateway.reserve_chat()
    try:
        running["id"] = bid = uuid.uuid4().hex
        models = await splash.models()
        if not models:
            raise HTTPException(503, "No model loaded")
        model = models[0]["id"]
        info = await asyncio.to_thread(inventory)

        results = []
        for name, prompt, max_tokens in SUITES[body.suite]:
            r = await run_prompt(model, prompt, max_tokens, preset)
            r["case"] = name
            results.append(r)

        def avg(key):
            vals = [r[key] for r in results if r.get(key)]
            return round(sum(vals) / len(vals), 2) if vals else None

        record = {
            "id": bid,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "suite": body.suite,
            "label": body.label,
            "model": model,
            "profile": info.get("configured_profile"),
            "preset": preset["name"] if preset else None,
            "summary": {
                "decode_tps": avg("decode_tps"),
                "prefill_tps": avg("prefill_tps"),
                "ttft_s": avg("ttft_s"),
                "time_to_answer_s": avg("time_to_answer_s"),
                "reasoning_chars": sum(r.get("reasoning_chars") or 0 for r in results),
            },
            "cases": results,
        }
        append_result(record)
        return record
    except HTTPException:
        raise
    except Exception as exc:
        raise ai_gateway.upstream_error(exc) from None
    finally:
        running["id"] = None
        ai_gateway.release_chat()


@router.get("")
async def list_benchmarks():
    results = load_results()
    groups = {}
    for r in results:
        suite = r.get("suite") or "quick"
        key = (f"{r.get('profile') or '-'} | {r.get('preset') or '-'} | "
               f"{r['model']} | {suite}")
        g = groups.setdefault(key, {"profile": r.get("profile"),
                                    "suite": suite,
                                    "preset": r.get("preset"),
                                    "model": r["model"], "runs": 0,
                                    "decode_tps": [], "prefill_tps": [],
                                    "ttft_s": [], "time_to_answer_s": [],
                                    "reasoning_chars": []})
        g["runs"] += 1
        for k in ("decode_tps", "prefill_tps", "ttft_s",
                  "time_to_answer_s", "reasoning_chars"):
            v = (r.get("summary") or {}).get(k)
            if v is not None:
                g[k].append(v)

    comparison = []
    for g in groups.values():
        row = {"profile": g["profile"], "preset": g["preset"],
               "suite": g["suite"],
               "model": g["model"], "runs": g["runs"]}
        for k in ("decode_tps", "prefill_tps", "ttft_s",
                  "time_to_answer_s", "reasoning_chars"):
            vals = g[k]
            row[k] = round(sum(vals) / len(vals), 2) if vals else None
            row[f"best_{k}"] = (
                (min(vals) if k == "ttft_s" else max(vals)) if vals else None
            )
        comparison.append(row)
    comparison.sort(key=lambda r: -(r["decode_tps"] or 0))

    return {
        "running": running["id"],
        "results": list(reversed(results))[:50],
        "comparison": comparison,
    }
