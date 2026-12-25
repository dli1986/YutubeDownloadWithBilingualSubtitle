"""Measure how much saved break votes change the final English cues (local only, no LLM calls).

For each video with saved votes in cache/diagnostics/ (written by copilot_vote_diag.py), builds the final
SRT with no votes and with each vote set, then reports the share of cues that differ.

Usage (from the Subtitle folder):
    python diagnostics/vote_effect.py [VIDEO_ID ...]
"""
import glob
import json
import logging
import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(PROJECT, "cache", "diagnostics")
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)
logging.basicConfig(level=logging.ERROR)

import pysrt  # noqa: E402
from core.transcriber import WhisperTranscriber  # noqa: E402
from core.utils import load_config  # noqa: E402

cfg = load_config("./config.yaml")
seg = cfg["translator"]["caption_segmentation"]
tr = WhisperTranscriber(cfg)


def build(words, scores, votes, out):
    groups = tr.build_groups_from_scores(words, scores, max_chars=seg["max_chars_per_line"],
                                         max_dur_ms=seg["max_dur_ms"], llm_votes=votes)
    tr.words_to_srt(words, groups, out, max_cps=seg["max_cps"], max_chars_per_line=seg["max_chars_per_line"],
                    max_lines=seg["max_lines"], min_dur_ms=seg["min_dur_ms"], max_dur_ms=seg["max_dur_ms"])
    return {(s.start.ordinal, s.end.ordinal, s.text) for s in pysrt.open(out, encoding="utf-8")}


def differ(a, b):
    return (len(a - b) + len(b - a)) / 2 / max(len(a), 1)


video_ids = sys.argv[1:] or sorted({os.path.basename(p)[6:17] for p in glob.glob(os.path.join(OUT_DIR, "votes_*.json"))})
for vid in video_ids:
    words = tr.json3_extract_words(f"cache/{vid}/{vid}.en.json3")
    scores = tr.compute_boundary_scores(words)
    variants = {"no votes": {}}
    for path in sorted(glob.glob(os.path.join(OUT_DIR, f"votes_{vid}_*.json"))):
        variants[os.path.basename(path)[len(f"votes_{vid}_"):-5]] = {int(k): v for k, v in json.load(open(path)).items()}
    cues = {name: build(words, scores, votes, os.path.join(OUT_DIR, f"effect_{vid}_{name}.srt"))
            for name, votes in variants.items()}
    print(f"\n{vid}: {len(words)} words")
    print(f"  {'variant':28s} {'votes':>6s} {'cues':>6s} {'differ vs no votes':>20s}")
    for name, c in cues.items():
        print(f"  {name:28s} {len(variants[name]):6d} {len(c):6d} {differ(cues['no votes'], c):19.1%}")
    names = [n for n in cues if n != "no votes"]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            print(f"  {a} vs {b}: {differ(cues[a], cues[b]):.1%} of cues differ")
