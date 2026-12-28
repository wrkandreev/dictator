"""Speaker attribution and export on the shared recording timeline."""

import hashlib
import math
import re
import unicodedata
from pathlib import Path
from collections import defaultdict
from itertools import islice

if __package__:
    from .recognizer import timestamp
else:
    from recognizer import timestamp


MIC_LABELS = {"mic": "Микрофон", "self": "Я", "room": "Микрофон"}
SOURCE_LABELS = {"mic": "Микрофон", "output": "Звук компьютера", "mixed": "Не определён"}
UNKNOWN = "unknown"
EMBEDDING_VERSION = "ecapa-voxceleb-fp16-4393ad2a"
DIARIZATION_VERSION = "nemotron-3-q8_0-dfb4385f"


def digest(path: Path, check=lambda: None) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            check()
            checksum.update(block)
    return checksum.hexdigest()


def clean_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 80 or any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("Введите имя от 1 до 80 символов без переносов строк.")
    return name


def label_for(document: dict, speaker: str) -> str:
    return document["names"].get(speaker) or document["labels"][speaker]


def export(document: dict) -> bytes:
    lines = []
    for row in document["rows"]:
        if row.get("echo"):
            continue
        start, end = [timestamp(row[key] / 1000) for key in ("start", "end")]
        name = label_for(document, row["speaker"])
        prefix = "" if document.get("plain") else f"{name}: "
        lines.append(f"[{start} – {end}] {prefix}{row['text']}\r\n")
    return "".join(lines).encode("utf-8-sig")


def segment_words(segment: dict) -> list:
    """Group subword tokens without changing the model's original spelling."""
    tokens = segment["tokens"]
    if not tokens or "".join(t[0] for t in tokens).strip() != segment["text"]:
        return [dict(segment, fallback=True)]
    spans = []
    position = 0
    for token in tokens:
        spans.append((position, position + len(token[0]), token))
        position += len(token[0])
    words = []
    cursor = 0
    for match in re.finditer(r"\S+", "".join(t[0] for t in tokens)):
        while spans[cursor][1] <= match.start():
            cursor += 1
        word_tokens = []
        for left, right, token in islice(spans, cursor, None):
            if left >= match.end():
                break
            piece = token[0][max(0, match.start() - left):min(right, match.end()) - left]
            if piece:
                word_tokens.append([piece, *token[1:]])
        start = min(t[1] for t in word_tokens)
        end = max(t[2] for t in word_tokens)
        words.append(dict(text=match.group(), start=start, end=max(start + 1, end), tokens=word_tokens))
    return words


def assign(word: dict, turns: list) -> int | None:
    start, end = word["start"], word["end"]
    hits = [(min(end, b) - max(start, a), voice) for a, b, voice in turns if a < end and b > start]
    if not hits:
        return None
    hits.sort(reverse=True)
    overlap, voice = hits[0]
    if word.get("fallback"):
        return voice if overlap >= end - start and all(other == voice for _, other in hits) else None
    if overlap * 2 <= end - start or (len(hits) > 1 and hits[1][0] == overlap):
        return None
    return voice


def make_document(sources: dict, speech: dict, turns: dict, mode: str, glossary, warning="", **metadata) -> dict:
    rows = []
    labels = {UNKNOWN: "Не определён"}
    for role, segments in speech.items():
        fixed = role not in turns
        if fixed:
            labels[role] = MIC_LABELS[mode] if role == "mic" else SOURCE_LABELS[role]
        intervals = sorted(turns.get(role, []))
        left = 0
        for segment in segments:
            groups = []
            for word in segment_words(segment):
                while left < len(intervals) and intervals[left][1] <= word["start"]:
                    left += 1
                nearby = []
                right = left
                while right < len(intervals) and intervals[right][0] < word["end"]:
                    nearby.append(intervals[right])
                    right += 1
                voice = None if fixed else assign(word, nearby)
                key = role if fixed else UNKNOWN if voice is None else f"{role}-{voice}"
                if not groups or groups[-1][0] != key or word["start"] - groups[-1][1][-1]["end"] >= 1500:
                    groups.append((key, []))
                groups[-1][1].append(word)
            for key, words in groups:
                raw = " ".join(w["text"] for w in words)
                tokens = []
                for i, word in enumerate(words):
                    if i:
                        tokens.append([" ", word["start"], word["start"], 0])
                    tokens.extend(word["tokens"])
                text = glossary.apply(raw, [t[0] for t in tokens], [t[3] for t in tokens]) if glossary else raw
                rows.append(dict(start=words[0]["start"], end=max(w["end"] for w in words),
                                 raw=raw, text=text, speaker=key, source=role))
    order = {"mic": 0, "output": 1, "mixed": 2}
    rows.sort(key=lambda row: (row["start"], order[row["source"]]))
    index = 0
    for row in rows:
        key = row["speaker"]
        if key not in labels:
            index += 1
            labels[key] = f"Спикер {index}"
    return dict(sources=sources, speech=speech, turns=turns, mode=mode, rows=rows, labels=labels,
                names={}, warning=warning, plain=bool(warning and not turns and set(sources) == {"mixed"}), **metadata)



def echo_candidates(rows: list) -> list:
    """Only whole microphone rows with a matching phrase are eligible for hiding."""
    by_phrase = defaultdict(list)
    for row in rows:
        if row["source"] == "output":
            phrase = re.findall(r"\w+", row["raw"].casefold())
            if len(phrase) >= 4:
                by_phrase[tuple(phrase)].append(row)
    result = []
    for index, row in enumerate(rows):
        if row["source"] != "mic":
            continue
        phrase = tuple(re.findall(r"\w+", row["raw"].casefold()))
        for remote in by_phrase.get(phrase, []):
            if -100 <= row["start"] - remote["start"] <= 600 and abs(row["end"] - remote["end"]) <= 650:
                result.append([index, row["start"], row["end"], remote["start"]])
    return result


def clean_intervals(document: dict, speaker: str, *, role=None, limit_ms=30_000) -> list[list]:
    """Collect single-speaker excerpts from one source."""
    selected = []
    duration = 0
    for row in document["rows"]:
        if row["speaker"] != speaker or row.get("echo"):
            continue
        source, start, end = row["source"], row["start"], row["end"]
        if role is not None and role != source:
            continue
        if any(other["start"] < end and other["end"] > start and other["speaker"] != speaker
               and not other.get("echo") for other in document["rows"]):
            continue
        voices = {voice for a, b, voice in document["turns"].get(source, []) if a < end and b > start}
        if len(voices) > 1:
            continue
        start = max(start, selected[-1][2]) if selected else start
        length = end - start if limit_ms is None else min(end - start, limit_ms - duration)
        if length < 400:
            continue
        role = source
        selected.append([source, start, start + length])
        duration += length
        if duration == limit_ms:
            break
    return selected


def similarity(vector: list[float], samples: list[list[float]]) -> float:
    center = [sum(column) for column in zip(*samples)]
    norm = math.sqrt(sum(x * x for x in center))
    return sum(a * b for a, b in zip(vector, center)) / norm if norm else -1.0


def suggest(vector: list[float], profiles: list[dict], refused: list) -> dict | None:
    candidates = sorted(
        ((similarity(vector, p["vectors"]), p["id"], p) for p in profiles if p["vectors"]),
        reverse=True,
    )
    if not candidates or candidates[0][0] < .75:
        return None
    best, identifier, profile = candidates[0]
    if identifier in refused or (len(candidates) > 1 and best - candidates[1][0] < .12):
        return None
    return {"id": identifier, "name": profile["name"]}
