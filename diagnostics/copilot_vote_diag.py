"""Replay one cached video's break-vote prompts against Copilot; print per-call latency, tokens and thinking.

Without options it tests exactly what production uses (github_copilot.vote_model / vote_reasoning_effort,
60 s per call). Votes are saved to cache/diagnostics/ for vote_effect.py and for agreement checks.

Usage (from the Subtitle folder):
    python diagnostics/copilot_vote_diag.py VIDEO_ID [--model M] [--effort none|low|medium|default] [--timeout S]
    --effort default = do not send an effort, i.e. use the model's own default
"""
import argparse
import asyncio
import collections
import glob
import json
import logging
import os
import sys
import time

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(PROJECT, "cache", "diagnostics")
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

from copilot.session import PermissionHandler  # noqa: E402
from core.transcriber import WhisperTranscriber  # noqa: E402
from core.translator import LLMTranslator  # noqa: E402
from core.utils import load_config  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("video_id")
ap.add_argument("--model")
ap.add_argument("--effort")
ap.add_argument("--timeout", type=int, default=60)
ap.add_argument("--budget", type=int, default=900, help="stop sending new batches after this many seconds")
args = ap.parse_args()

cfg = load_config("./config.yaml")
copilot_cfg = cfg["translator"].get("github_copilot", {})
tr = WhisperTranscriber(cfg)
tl = LLMTranslator(cfg)
p = tl.clients["github_copilot"]
MODEL = args.model or copilot_cfg.get("vote_model") or p.model
EFFORT = None if args.effort == "default" else (args.effort or copilot_cfg.get("vote_reasoning_effort"))

words = tr.json3_extract_words(f"cache/{args.video_id}/{args.video_id}.en.json3")
amb = [i for i, s in enumerate(tr.compute_boundary_scores(words)) if 0.30 <= s <= 0.65]
print(f"{args.video_id}: {len(words)} words, {len(amb)} ambiguous -> {-(-len(amb) // 50)} batches"
      f" | model={MODEL} effort={EFFORT or 'model default'} timeout={args.timeout}s", flush=True)


async def traced(prompt: str, timeout: float):
    t0 = time.time()
    events, usage = [], []
    result = None
    done = asyncio.Event()
    s = await p._client.create_session(
        on_permission_request=PermissionHandler.approve_all,
        model=MODEL,
        reasoning_effort=EFFORT,
        system_message={"mode": "replace", "content": "You are a helpful assistant. Answer concisely."},
        streaming=True,
    )

    def on_event(e):
        nonlocal result
        name = type(e.data).__name__.removesuffix("Data")
        events.append(name)
        if name == "AssistantMessage":
            result = e.data.content
        elif name == "AssistantUsage":
            usage.append(e.data)
        elif name == "SessionIdle":
            done.set()

    s.on(on_event)
    status = "ok"
    try:
        await s.send(prompt)
        try:
            await asyncio.wait_for(done.wait(), timeout)
        except TimeoutError:
            status = "TIMEOUT"
            try:
                await s.abort()
            except Exception:
                pass
    finally:
        await p._client.delete_session(s.session_id)
    return status, time.time() - t0, result, events, usage


start = time.time()
rows = []


def traced_call(prompt, **_):
    if time.time() - start > args.budget:
        return None
    status, dt, result, events, usage = asyncio.run_coroutine_threadsafe(
        traced(prompt, args.timeout), p._loop).result(args.timeout + 60)
    u = usage[-1] if usage else None
    ttft = u.time_to_first_token.total_seconds() if u and u.time_to_first_token else None
    tools = collections.Counter(events).get("ToolExecutionStart", 0)
    rows.append((status, dt))
    print(f"#{len(rows):2d} {status:7s} {dt:6.1f}s | ttft={ttft if ttft is None else round(ttft, 1)}s"
          f" | in={u.input_tokens if u else None} out={u.output_tokens if u else None}"
          f" thinking={u.reasoning_tokens if u else None} | tools={tools} | reply={len(result or '')}ch", flush=True)
    return result


p.call = traced_call
votes = tl.validate_breaks_llm(words, amb)
ok = sorted(dt for st, dt in rows if st == "ok")
print(f"SUMMARY {MODEL} effort={EFFORT or 'default'}: {len(rows)} calls, {len(ok)} ok, {len(rows) - len(ok)} timeout"
      f" | latency median {ok[len(ok) // 2] if ok else 0:.1f}s max {ok[-1] if ok else 0:.1f}s"
      f" | votes parsed {len(votes)}/{len(amb)} | total {time.time() - start:.0f}s", flush=True)

os.makedirs(OUT_DIR, exist_ok=True)
mine = os.path.join(OUT_DIR, f"votes_{args.video_id}_{MODEL}_{EFFORT or 'default'}.json")
json.dump({str(k): v for k, v in votes.items()}, open(mine, "w"))
for path in sorted(glob.glob(os.path.join(OUT_DIR, f"votes_{args.video_id}_*.json"))):
    if path == mine:
        continue
    prev = {int(k): v for k, v in json.load(open(path)).items()}
    both = [k for k in votes if k in prev]
    same = sum(votes[k] == prev[k] for k in both)
    name = os.path.basename(path)[len(f"votes_{args.video_id}_"):-5]
    print(f"agreement vs {name}: {same}/{len(both)} ({same / max(len(both), 1):.0%})"
          f" | Y rate here {sum(votes[k] for k in both) / max(len(both), 1):.0%}"
          f" vs {sum(prev[k] for k in both) / max(len(both), 1):.0%}", flush=True)
p.shutdown()
