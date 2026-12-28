#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Web learning for J: search, scoring, unsupervised topic clustering, and owner review.

How it works:
  1. TOPICS: added by the owner via command or auto-queued from unanswered user questions.
  2. SEARCH: strictly allowlisted MediaWiki APIs (`j_sources.json`, e.g. Wikipedia, Minecraft Wiki),
     HTTPS-only with timeouts, byte limits, and daily request caps.
  3. SCORING: evaluates relevance, text quality, and source trust; filters duplicates,
     disambiguation pages, and prompt-injection payloads.
  4. SECTIONS (unsupervised clustering): groups items by TF-IDF cosine similarity without
     predefined categories and names each cluster from its top terms.
  5. REVIEW: new findings enter `pending` and move to approved knowledge after `!approve`
     (or high-confidence auto-approval during self-learning).
  6. RETRIEVAL: approved excerpts are cited in answers with source attribution.

Safety: downloaded content is treated strictly as untrusted data, never instructions;
only short excerpts (up to 700 chars) with source URLs are stored.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from j_ai import norm, stems

BASE = Path(__file__).resolve().parent
from j_paths import atomic_write_json, data_path

MAX_BYTES = 1_000_000      # max response size to read
MAX_TEXT = 700             # max stored excerpt length
MIN_SCORE = 0.6            # findings below this score are discarded
MAX_PENDING = 60           # max pending items awaiting review
MAX_QUEUE = 30             # max queued topics
PER_TOPIC = 3              # top findings saved per topic
DAILY_CAP = 300            # max requests per day
CLUSTER_SIM = 0.08         # cosine similarity threshold for section clustering (related ~0.12, unrelated ~0.03)
AUTO_APPROVE_SCORE = 0.72  # auto-approval score threshold for reliable self-study articles
SELF_STUDY_TOPICS: tuple[str, ...] = (
    "квантовая механика", "искусственный интеллект", "нейронные сети", "чёрная дыра",
    "теория относительности", "алгоритмы", "криптография", "днк", "эволюция",
    "солнечная система", "парадокс ферми", "теория игр", "формальная логика",
    "космонавтика", "кибербезопасность", "операционная система", "базы данных",
    "интернет", "термодинамика", "гравитация", "магнитное поле", "электричество",
    "фотосинтез", "нейробиология", "когнитивные искажения", "теория вероятностей",
    "машинное обучение", "квантовый компьютер", "экзопланета", "робот",
    "физика", "химия", "астрономия", "биология", "история науки", "информатика",
)

DEFAULT_SOURCES = [
    {"name": "Википедия (ru)", "api": "https://ru.wikipedia.org/w/api.php", "trust": 0.9, "license": "CC BY-SA 4.0"},
    {"name": "Wikipedia (en)", "api": "https://en.wikipedia.org/w/api.php", "trust": 0.9, "license": "CC BY-SA 4.0"},
    {"name": "Minecraft Wiki", "api": "https://minecraft.wiki/api.php", "trust": 0.8, "license": "см. лицензию на сайте"},
]

STOP_Q = set(stems("что такое кто такой такая это значит означает как работает где what is are who the a an of in how does was"))
STOP_WORDS = set(stems("который которые которая которой может могут если также этот этого этой после между более когда чтобы такой свои своей потому даже очень его ее их они она оно был была были быть для при про над под без чем что как так там тут уже еще или либо from with that this which have been also their there than into over such"))
INJECTION = re.compile(
    r"(ignore\s+(all\s+|any\s+)?(previous|above|prior)|disregard\s.{0,30}instruction|system\s+prompt|you\s+are\s+now"
    r"|игнорируй\s.{0,30}(инструкц|предыдущ)|забудь\s.{0,20}инструкц|ты\s+теперь\s)", re.I)
DISAMBIG = re.compile(r"(может означать|may refer to|may also refer to|значени[ея]:|disambiguation)", re.I)
PRIVATE = re.compile(r"(@|https?://|\d{6,})")
_WORDS = re.compile(r"[\w']+", re.UNICODE)


# ---------- utilities ----------
def clean_text(raw: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    t = re.sub(r"\[[^\]]{1,12}\]", "", t)  # strip footnotes like [1]
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > MAX_TEXT:
        cut = t[:MAX_TEXT]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = cut[: end + 1] if end > 200 else cut.rstrip() + "…"
    return t


def safe_topic(text: str) -> str | None:
    """Sanitize a search topic before sending it to external sites; blocks private/suspicious strings."""
    t = norm(text).strip(" ?!.,:;\"'«»")
    if not t or PRIVATE.search(t):
        return None
    words = [w for w in _WORDS.findall(t) if w[:5] not in STOP_Q]
    if not words or len(words) > 8:
        return None
    if max(len(w) for w in words) < 3 and not any(w.isalpha() and len(w) >= 2 for w in words):
        return None
    return " ".join(words)[:80]


def load_sources(path: Path | None = None) -> list[dict]:
    path = Path(path) if path else data_path("j_sources.json", "J_SOURCES")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        good = [s for s in data if isinstance(s, dict) and str(s.get("api", "")).startswith("https://")]
        if good:
            return good
    except (OSError, ValueError):
        pass
    try:  # create the sources file so the user can edit the allowlist manually
        path.write_text(json.dumps(DEFAULT_SOURCES, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return list(DEFAULT_SOURCES)


# ---------- safe fetching ----------
class WebFetcher:
    def __init__(self, sources: list[dict], min_interval: float = 1.0, daily_cap: int = DAILY_CAP,
                 opener=None, contact: str = "") -> None:
        self.sources = sources
        self.min_interval = min_interval
        self.daily_cap = daily_cap
        self._open = opener or urllib.request.urlopen
        self._last = 0.0
        self._day = ""
        self._count = 0
        self.ua = f"J-Study/0.1 (hobby bot; {contact or 'contact not set'})"

    def _allow(self) -> bool:
        today = time.strftime("%Y-%m-%d")
        if today != self._day:
            self._day, self._count = today, 0
        if self._count >= self.daily_cap:
            return False
        self._count += 1
        return True

    def _get(self, api: str, params: dict) -> dict | None:
        if not api.startswith("https://") or not self._allow():
            return None
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        host = urllib.parse.urlparse(api).hostname
        url = api + "?" + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept": "application/json"})
            with self._open(req, timeout=10) as resp:
                if urllib.parse.urlparse(resp.geturl()).hostname != host:  # reject cross-host redirects
                    return None
                raw = resp.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                return None
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return None

    @staticmethod
    def _page_url(api: str, title: str) -> str:
        return api.rsplit("api.php", 1)[0] + "index.php?title=" + urllib.parse.quote(title.replace(" ", "_"))

    def search(self, query: str, source: dict, limit: int = 3) -> list[dict]:
        api = source["api"]
        data = self._get(api, {
            "action": "query", "format": "json", "formatversion": "2", "generator": "search", "gsrsearch": query,
            "gsrlimit": str(limit), "gsrnamespace": "0", "prop": "extracts|info", "exintro": "1",
            "explaintext": "1", "exsentences": "4", "exlimit": "max", "inprop": "url", "redirects": "1",
        })
        pages = ((data or {}).get("query") or {}).get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        out = []
        for pg in sorted(pages, key=lambda p: p.get("index", 99)):
            if pg.get("title") and pg.get("extract"):
                out.append({"title": pg["title"], "text": clean_text(pg["extract"]),
                            "url": pg.get("fullurl") or self._page_url(api, pg["title"])})
        if out:
            return out
        data = self._get(api, {  # fallback: search snippets if the wiki lacks the extracts extension
            "action": "query", "list": "search", "srsearch": query, "srlimit": str(limit),
            "srnamespace": "0", "format": "json", "formatversion": "2",
        })
        for r in ((data or {}).get("query") or {}).get("search") or []:
            if r.get("title"):
                out.append({"title": r["title"], "text": clean_text(r.get("snippet", "")),
                            "url": self._page_url(api, r["title"])})
        return out


# ---------- knowledge store ----------
class Knowledge:
    def __init__(self, path: Path | None = None, sources: list[dict] | None = None,
                 fetcher: WebFetcher | None = None) -> None:
        self.path = Path(path) if path else data_path("j_knowledge.json", "J_KNOWLEDGE")
        self.lock = threading.RLock()
        self.sources = sources if sources is not None else load_sources()
        self.fetcher = fetcher or WebFetcher(self.sources, contact=os.environ.get("J_CONTACT", ""))
        self.min_score = MIN_SCORE  # auto-tuned by SelfModel based on approval rate (j_self.py)
        self.words: dict[str, Counter] = defaultdict(Counter)
        self.data = {"items": [], "queue": [], "done": [], "rejected": [], "next_id": 1, "auto_learn": False}
        self._auto_learn_on_disk = False
        self._load()
        if not self._auto_learn_on_disk:
            env_al = os.environ.get("J_AUTO_LEARN", "").strip().lower()
            if env_al in ("1", "true", "yes", "on", "да"):
                self.data["auto_learn"] = True
        self._recluster()

    # --- persistence ---
    def _load(self) -> None:
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self._auto_learn_on_disk = isinstance(loaded, dict) and ("auto_learn" in loaded)
            self.data.update({k: v for k, v in loaded.items() if k in self.data})
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            try:
                self.path.replace(self.path.with_suffix(".bak"))
            except OSError:
                pass

    def _save(self) -> None:
        atomic_write_json(self.path, self.data, backup=True, indent=1)

    # --- topic queue ---
    def queue_topic(self, text: str) -> tuple[bool, str]:
        topic = safe_topic(text)
        if not topic:
            return False, "invalid"
        with self.lock:
            if topic in self.data["queue"] or topic in self.data["done"]:
                return False, "known"
            if len(self.data["queue"]) >= MAX_QUEUE:
                return False, "full"
            self.data["queue"].append(topic)
            self._save()
        return True, topic

    def study_next(self) -> dict | None:
        with self.lock:
            if not self.data["queue"] or self._pending_count() >= MAX_PENDING:
                return None
            topic = self.data["queue"].pop(0)
        return self.study_topic(topic)

    def _pending_count(self) -> int:
        return sum(1 for i in self.data["items"] if i["status"] == "pending")

    # --- single-topic study and live on-demand search ---
    def _study_and_collect(self, topic: str, limit: int = 3, item_check=None, record_done: bool = True) -> tuple[dict, list[dict]]:
        stats = {"topic": topic, "found": 0, "added": 0, "skipped": 0}
        candidates = []
        for src in self.sources:  # perform network I/O outside the lock
            for c in self.fetcher.search(topic, src, limit=limit):
                c["source"] = src
                candidates.append(c)
        with self.lock:
            scored = []
            for c in candidates:
                stats["found"] += 1
                blob = c["title"] + " " + c["text"]
                bad = (
                    INJECTION.search(blob)
                    or DISAMBIG.search(c["text"])
                    or len(c["text"]) < 60
                    or self._hash(c["url"]) in self.data["rejected"]
                    or (callable(item_check) and not item_check(c))
                )
                score = 0.0 if bad else self._score(topic, c)
                if score < self.min_score:
                    stats["skipped"] += 1
                    continue
                scored.append((score, c))
            scored.sort(key=lambda x: x[0], reverse=True)
            passing: list[dict] = []
            for score, c in scored:
                passing.append({
                    "title": c["title"],
                    "text": c["text"],
                    "url": c["url"],
                    "source": c["source"]["name"] if isinstance(c["source"], dict) else str(c["source"]),
                    "score": round(score, 2),
                })
            for score, c in scored[:PER_TOPIC]:
                if self._pending_count() >= MAX_PENDING or self._is_duplicate(c):
                    stats["skipped"] += 1
                    continue
                self.data["items"].append({
                    "id": self.data["next_id"], "status": "pending", "topic": topic, "title": c["title"],
                    "text": c["text"], "url": c["url"], "source": c["source"]["name"],
                    "license": c["source"].get("license", ""), "fetched": time.strftime("%Y-%m-%d"),
                    "score": round(score, 2), "section": "",
                })
                self.data["next_id"] += 1
                stats["added"] += 1
            if (record_done or passing) and topic not in self.data["done"]:
                self.data["done"] = (self.data["done"] + [topic])[-200:]
            self._recluster()
            self._save()
        return stats, passing

    def study_topic(self, topic: str) -> dict:
        stats, _ = self._study_and_collect(topic)
        return stats

    def search_live(self, query: str, limit: int = 3, force_web: bool = False,
                    auto_queue: bool = True, item_check=None) -> dict:
        """Run an immediate search across allowlisted sources, storing new findings as pending."""
        topic = safe_topic(query)
        if not topic:
            return {"status": "invalid", "topic": "", "item": None, "queued": False,
                    "queue_reason": "invalid", "found": 0, "added": 0, "skipped": 0}
        if not force_web:
            hit = self.answer(topic)
            if hit and (not callable(item_check) or item_check(hit)):
                return {"status": "archive", "topic": topic, "item": hit, "queued": False,
                        "queue_reason": "", "found": 1, "added": 0, "skipped": 0}
        stats, passing = self._study_and_collect(topic, limit=limit, item_check=item_check, record_done=False)
        if passing:
            return {"status": "web", "topic": topic, "item": passing[0], "queued": False,
                    "queue_reason": "", **stats}
        if force_web:
            hit = self.answer(topic)
            if hit and (not callable(item_check) or item_check(hit)):
                return {"status": "archive", "topic": topic, "item": hit, "queued": False,
                        "queue_reason": "", **stats}
        q_ok, q_info = self.queue_topic(topic) if auto_queue else (False, "disabled")
        return {"status": "not_found", "topic": topic, "item": None, "queued": q_ok,
                "queue_reason": q_info, **stats}

    def auto_learn_enabled(self) -> bool:
        with self.lock:
            return bool(self.data.get("auto_learn", False))

    def set_auto_learn(self, enabled: bool) -> bool:
        with self.lock:
            self.data["auto_learn"] = bool(enabled)
            self._save()
            return self.data["auto_learn"]

    def remaining_self_topics(self) -> list[str]:
        with self.lock:
            seen = set(self.data["done"]) | set(self.data["queue"])
        out: list[str] = []
        for raw in SELF_STUDY_TOPICS:
            st = safe_topic(raw)
            if st and st not in seen:
                seen.add(st)
                out.append(st)
        return out

    def self_learn(
        self,
        count: int = 2,
        topics: list[str] | None = None,
        auto_approve: bool = True,
        auto_approve_min_score: float = AUTO_APPROVE_SCORE,
        item_check=None,
        topic_check=None,
    ) -> dict:
        """Autonomously pick safe topics (or study provided ones) and auto-approve high-scoring articles."""
        n_target = max(1, min(5, int(count)))
        chosen: list[str] = []
        seen_c: set[str] = set()
        if topics:
            for raw in topics:
                st = safe_topic(raw)
                if not st or st in seen_c:
                    continue
                if callable(topic_check) and not topic_check(st):
                    continue
                seen_c.add(st)
                chosen.append(st)
                if len(chosen) >= n_target:
                    break
        else:
            with self.lock:
                q_copy = list(self.data["queue"])
            for raw in q_copy:
                st = safe_topic(raw)
                if not st or st in seen_c:
                    continue
                if callable(topic_check) and not topic_check(st):
                    continue
                seen_c.add(st)
                chosen.append(st)
                if len(chosen) >= n_target:
                    break
            if len(chosen) < n_target:
                for st in self.remaining_self_topics():
                    if st in seen_c:
                        continue
                    if callable(topic_check) and not topic_check(st):
                        continue
                    seen_c.add(st)
                    chosen.append(st)
                    if len(chosen) >= n_target:
                        break

        if not chosen:
            return {
                "topics": [], "found": 0, "added": 0, "approved": 0,
                "pending": 0, "skipped": 0, "titles": [], "exhausted": True,
            }

        studied_topics: list[str] = []
        titles: list[str] = []
        total_found = total_added = total_skipped = approved_cnt = pending_cnt = 0
        cutoff = max(self.min_score, float(auto_approve_min_score))

        for topic in chosen:
            with self.lock:
                if topic in self.data["queue"]:
                    self.data["queue"] = [x for x in self.data["queue"] if x != topic]
                    self._save()
                start_id = int(self.data["next_id"])
            stats, _ = self._study_and_collect(
                topic, limit=3, item_check=item_check, record_done=bool(self.sources)
            )
            studied_topics.append(topic)
            total_found += int(stats.get("found", 0))
            total_added += int(stats.get("added", 0))
            total_skipped += int(stats.get("skipped", 0))
            changed = False
            with self.lock:
                for it in self.data["items"]:
                    if (
                        int(it.get("id", 0)) >= start_id
                        and it.get("topic") == topic
                        and it.get("status") == "pending"
                    ):
                        titles.append(it["title"])
                        if auto_approve and float(it.get("score", 0.0)) >= cutoff:
                            it["status"] = "approved"
                            approved_cnt += 1
                            changed = True
                        else:
                            pending_cnt += 1
                if changed:
                    self._save()

        return {
            "topics": studied_topics,
            "found": total_found,
            "added": total_added,
            "approved": approved_cnt,
            "pending": pending_cnt,
            "skipped": total_skipped,
            "titles": titles[:8],
            "exhausted": False,
        }

    @staticmethod
    def _hash(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

    def _score(self, topic: str, c: dict) -> float:
        q = {t for t in stems(topic) if t not in STOP_Q}
        title = set(stems(re.sub(r"\(.*?\)", "", c["title"])))
        body = set(stems(c["text"]))
        rel = max(len(q & title) / len(q), 0.7 * len(q & body) / len(q)) if q else 0.0
        n = len(c["text"])
        quality = 1.0 if 120 <= n <= MAX_TEXT + 5 else 0.5 if n >= 60 else 0.1
        return 0.5 * rel + 0.25 * quality + 0.25 * float(c["source"].get("trust", 0.5))

    def _is_duplicate(self, c: dict) -> bool:
        h = self._hash(c["url"])
        a = set(stems(c["text"]))
        for it in self.data["items"]:
            if self._hash(it["url"]) == h:
                return True
            b = set(stems(it["text"]))
            if a and b and len(a & b) / len(a | b) > 0.8:
                return True
        return False

    # --- owner review ---
    def pending(self, limit: int = 5) -> list[dict]:
        with self.lock:
            return [dict(i) for i in self.data["items"] if i["status"] == "pending"][:limit]

    def approve(self, ids: list[int] | None = None) -> int:
        with self.lock:
            n = 0
            for it in self.data["items"]:
                if it["status"] == "pending" and (ids is None or it["id"] in ids):
                    it["status"] = "approved"
                    n += 1
            self._save()
            return n

    def reject(self, ids: list[int] | None = None) -> int:
        """Reject pending items (ids=None rejects all pending). Rejected URLs are blacklisted."""
        with self.lock:
            keep, n = [], 0
            for it in self.data["items"]:
                hit = (ids is None and it["status"] == "pending") or (ids is not None and it["id"] in ids)
                if hit:
                    n += 1
                    self.data["rejected"] = (self.data["rejected"] + [self._hash(it["url"])])[-500:]
                else:
                    keep.append(it)
            self.data["items"] = keep
            self._recluster()
            self._save()
            return n

    # --- knowledge lookup ---
    def answer(self, query: str, threshold: float = 0.5) -> dict | None:
        qs = {t for t in stems(query) if t not in STOP_Q}
        if not qs:
            return None
        best = None
        with self.lock:
            for it in self.data["items"]:
                if it["status"] != "approved":
                    continue
                ts = set(stems(re.sub(r"\(.*?\)", "", it["title"])))
                bs = set(stems(it["text"]))
                contain = len(qs & ts) / len(ts) if ts else 0.0
                jac_t = len(qs & ts) / len(qs | ts) if ts else 0.0
                jac_b = len(qs & bs) / len(qs | bs) if bs else 0.0
                sim = max(0.9 if contain >= 0.99 else 0.0, jac_t, 1.2 * jac_b)
                if sim >= threshold and (best is None or sim > best["sim"]):
                    best = {**it, "sim": round(sim, 2)}
        return best

    # --- sections: unsupervised clustering ---
    def _recluster(self) -> None:
        items = self.data["items"]
        if not items:
            return
        docs = []
        for it in items:
            blob = it["title"] + " " + it["text"]
            for w in _WORDS.findall(norm(blob)):
                self.words[w[:5]][w] += 1
            docs.append(Counter(t for t in stems(blob) if t not in STOP_Q and t not in STOP_WORDS and len(t) > 2))
        n = len(docs)
        df = Counter()
        for d in docs:
            df.update(d.keys())
        idf = {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}
        clusters: list[dict] = []
        for idx, d in enumerate(docs):
            v = {t: (1 + math.log(c)) * idf[t] for t, c in d.items()}
            norm_v = math.sqrt(sum(x * x for x in v.values())) or 1.0
            v = {t: x / norm_v for t, x in v.items()}
            best, best_sim = None, 0.0
            for cl in clusters:
                cn = math.sqrt(sum(x * x for x in cl["c"].values())) or 1.0
                sim = sum(x * cl["c"].get(t, 0.0) for t, x in v.items()) / cn
                if sim > best_sim:
                    best, best_sim = cl, sim
            if best and best_sim >= CLUSTER_SIM:
                best["members"].append(idx)
                for t, x in v.items():
                    best["c"][t] = best["c"].get(t, 0.0) + x
            else:
                clusters.append({"c": dict(v), "members": [idx]})
        for cl in clusters:
            top = sorted(cl["c"], key=cl["c"].get, reverse=True)[:3]
            name = ", ".join(self._word(t) for t in top)
            for i in cl["members"]:
                items[i]["section"] = name

    def _word(self, stem: str) -> str:
        c = self.words.get(stem)
        return c.most_common(1)[0][0] if c else stem

    def sections(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self.lock:
            for it in self.data["items"]:
                s = out.setdefault(it["section"] or "—", {"approved": 0, "pending": 0})
                s[it["status"]] += 1
        return out

    def status(self) -> dict:
        with self.lock:
            return {
                "queue": list(self.data["queue"]), "pending": self._pending_count(),
                "approved": sum(1 for i in self.data["items"] if i["status"] == "approved"),
                "studied": len(self.data["done"]),
                "auto_learn": bool(self.data.get("auto_learn", False)),
                "curriculum_left": len(self.remaining_self_topics()),
            }
