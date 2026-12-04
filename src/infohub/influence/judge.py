"""Ask a local model (via Ollama) whether event A influenced event B.

Designed to run on the user's own machine (Apple Silicon Mac or an 8 GB
NVIDIA GPU) after the daily GitHub run has published candidates.json:

    uv run infohub influence            # judge new pairs, append to influence/judgements.jsonl
    uv run infohub influence --push     # ...and commit + push so the site rebuilds

Every judgement is appended as soon as it is made, so an interrupted run
resumes where it stopped.
"""

from __future__ import annotations

import json
import logging
import platform
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

from infohub.config import INFLUENCE_FILE, SITE_URL

log = logging.getLogger(__name__)

RELATIONS = ["influences", "responds_to", "escalates", "deescalates", "same_story", "none"]
LINKS = {"influences", "responds_to", "escalates", "deescalates"}     # the relations drawn on the graph

SCHEMA = {
    "type": "object",
    "properties": {
        "relation": {"type": "string", "enum": RELATIONS},
        "direction": {"type": "string", "enum": ["A->B", "B->A"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
    "required": ["relation", "direction", "confidence", "reason"],
}

SYSTEM = """You analyse world events for a research tool that maps how events influence each other.
You get two events, A and B. A is dated on or before B. Decide if there is a DIRECT causal or reactive link.

Relations (from the earlier/causing event to the later/affected one):
- influences: one plausibly caused or contributed to the other (e.g. new tariffs -> a currency falls)
- responds_to: the later event is a deliberate reaction by some actor to the earlier one (e.g. a strike -> a condemnation)
- escalates: a reaction that raises tension or conflict (e.g. a missile test -> new troop deployments)
- deescalates: a reaction that lowers tension (talks, a ceasefire, a concession, a rate cut to calm markets)
- same_story: both headlines report the same happening (different outlets, angles or updates)
- none: different happenings with no direct link

Be strict: most pairs are "none" or "same_story". Sharing a country, a topic or a person is NOT enough, and two events that
both react to some third event are "none". Use only the text given plus well-established background knowledge;
never invent facts. Use direction "B->A" only if B clearly came first or caused A (same-day events).
confidence: 0.9 = explicit, obvious link; 0.7 = likely; 0.5 = plausible but uncertain; 0.3 or less = doubtful.
reason: one sentence of at most 25 words naming the mechanism (or why they are unrelated).

Example 1
A [2026-03-02, markets] US announces 25% tariffs on Canadian steel
B [2026-03-03, markets] Canadian dollar falls 1.4% against US dollar
-> {"relation":"influences","direction":"A->B","confidence":0.8,"reason":"Tariffs on a major Canadian export raised growth fears, weakening the Canadian dollar."}

Example 2
A [2026-03-02, news] Japan hosts G7 finance ministers in Tokyo
B [2026-03-02, news] Earthquake of magnitude 6.1 strikes off Hokkaido
-> {"relation":"none","direction":"A->B","confidence":0.95,"reason":"Same country, but a diplomatic meeting cannot cause an earthquake."}

Reply with JSON only."""


def describe(e: dict) -> str:
    kind = {"finance": "markets/central bank", "disaster": "natural disaster", "tech": "tech"}.get(
        e.get("domain"), "news")
    bits = [f"[{e['date']}, {kind}] {e['title']}"]
    if e.get("countries"):
        bits.append(f"countries: {', '.join(e['countries'])}")
    if e.get("entities"):
        bits.append(f"mentions: {', '.join(e['entities'][:6])}")
    return " | ".join(bits)


def build_messages(pair: dict) -> list[dict]:
    user = f"A {describe(pair['a'])}\nB {describe(pair['b'])}"
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def parse_reply(text: str) -> dict:
    """Validate a model reply; raises ValueError on anything malformed."""
    d = json.loads(text)
    if d.get("relation") not in RELATIONS or d.get("direction") not in ("A->B", "B->A"):
        raise ValueError(f"bad labels: {d}")
    conf = float(d["confidence"])
    if not 0 <= conf <= 1:
        raise ValueError(f"bad confidence: {conf}")
    reason = " ".join(str(d.get("reason", "")).split())[:240]
    return {"relation": d["relation"], "direction": d["direction"], "confidence": round(conf, 2), "reason": reason}


def to_record(pair: dict, verdict: dict, model: str) -> dict:
    a, b = pair["a"]["id"], pair["b"]["id"]
    src, tgt = (a, b) if verdict["direction"] == "A->B" else (b, a)
    return {"key": pair["key"], "source": src, "target": tgt, **verdict, "model": model,
            "judged_at": datetime.now(UTC).isoformat(timespec="seconds")}


# ------------------------------------------------------------------ model choice

def pick_model() -> str:
    """qwen3.5:9b (~6.6 GB) where it fits fully in fast memory, else qwen3.5:4b."""
    try:
        if platform.system() == "Darwin":
            mem = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
            return "qwen3.5:9b" if mem >= 15 * 2**30 else "qwen3.5:4b"   # 16 GB Macs and up
        if shutil.which("nvidia-smi"):
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True).stdout.split()
            return "qwen3.5:9b" if out and int(out[0]) >= 7500 else "qwen3.5:4b"   # GTX 1070 = 8 GB
    except Exception as exc:
        log.info("could not detect memory (%s)", exc)
    return "qwen3.5:4b"


# ------------------------------------------------------------------ Ollama client

class Ollama:
    def __init__(self, model: str, host: str = "http://localhost:11434", timeout: int = 300):
        self.model, self.host, self.timeout = model, host.rstrip("/"), timeout
        self.think_param = True     # dropped automatically for models that reject it

    def check(self) -> None:
        try:
            tags = requests.get(f"{self.host}/api/tags", timeout=10).json()
        except requests.RequestException as exc:
            raise SystemExit(f"Ollama isn't reachable at {self.host} ({exc}). Start it with: ollama serve") from exc
        names = {m.get("name") for m in tags.get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            raise SystemExit(f"Model {self.model} isn't pulled yet. Run: ollama pull {self.model}")

    def chat(self, messages: list[dict]) -> str:
        body = {"model": self.model, "messages": messages, "format": SCHEMA, "stream": False,
                "options": {"temperature": 0, "num_ctx": 4096}, "keep_alive": "10m"}
        if self.think_param:
            body["think"] = False       # Qwen 3.5 is a hybrid reasoning model: answer directly
        r = requests.post(f"{self.host}/api/chat", json=body, timeout=self.timeout)
        if r.status_code == 400 and self.think_param and "think" in r.text.lower():
            self.think_param = False
            return self.chat(messages)
        r.raise_for_status()
        return r.json()["message"]["content"]


def judge_pair(client, pair: dict, retries: int = 2) -> dict:
    last = None
    for _ in range(retries + 1):
        try:
            return parse_reply(client.chat(build_messages(pair)))
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            last = exc
    raise ValueError(f"model gave no valid answer for {pair['key']}: {last}")


# ------------------------------------------------------------------ runner

def load_candidates(source: str) -> list[dict]:
    if source.startswith(("http://", "https://")):
        url = source.rstrip("/") + ("" if source.endswith(".json") else "/data/candidates.json")
        return requests.get(url, timeout=60, headers={"Cache-Control": "no-cache"}).json()["pairs"]
    return json.loads(Path(source).read_text(encoding="utf-8"))["pairs"]


def judged_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                keys.add(json.loads(line)["key"])
            except (json.JSONDecodeError, KeyError):
                continue
    return keys


def run(source: str = SITE_URL, out: Path = INFLUENCE_FILE, model: str = "auto",
        host: str = "http://localhost:11434", limit: int | None = None, client=None) -> dict:
    model = pick_model() if model == "auto" else model
    client = client or Ollama(model, host)
    if hasattr(client, "check"):
        client.check()
    done = judged_keys(out)
    todo = [p for p in load_candidates(source) if p["key"] not in done]
    if limit:
        todo = todo[:limit]
    out.parent.mkdir(parents=True, exist_ok=True)
    print(f"{len(todo)} pairs to judge with {model} ({len(done)} already on file)")
    stats = {"judged": 0, "linked": 0, "failed": 0, "model": model}
    t0 = time.time()
    with out.open("a", encoding="utf-8") as f:
        for i, pair in enumerate(todo, 1):
            try:
                rec = to_record(pair, judge_pair(client, pair), model)
            except Exception as exc:      # one bad pair never stops the run
                log.warning("%s", exc)
                stats["failed"] += 1
                continue
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            stats["judged"] += 1
            stats["linked"] += rec["relation"] in LINKS
            mark = "→" if rec["relation"] in LINKS else "·"
            print(f"[{i}/{len(todo)}] {mark} {rec['relation']:<11} {rec['confidence']:.2f}  "
                  f"{pair['a']['title'][:45]}  ⇢  {pair['b']['title'][:45]}", flush=True)
    stats["seconds"] = round(time.time() - t0, 1)
    if stats["judged"]:
        stats["sec_per_pair"] = round(stats["seconds"] / stats["judged"], 1)
    return stats


def git_push(path: Path, stats: dict) -> None:
    repo = path.parent.parent
    msg = f"influence: {stats['judged']} judgements ({stats['linked']} links) by {stats['model']}"
    for cmd in (["git", "add", str(path)], ["git", "commit", "-m", msg],
                ["git", "pull", "--rebase", "--autostash"], ["git", "push"]):
        subprocess.run(cmd, cwd=repo, check=True)
