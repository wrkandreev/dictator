import json
import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NotRequired, TypedDict


GLOSSARY_FILENAME = "dictator-glossary.json"
PERSONAL_GLOSSARY_FILENAME = "dictator-personal-glossary.json"
DEFAULT_IT_GLOSSARY = Path(__file__).with_name("default_it_glossary.json")

AGENT_PROMPT = """Собери корпоративный словарь для русскоязычных стенограмм Dictator.

Раздел Wiki: [вставьте ссылку или название раздела].

1. Просмотри раздел и его дочерние страницы. Начни с глоссариев, каталогов продуктов и сервисов, страниц команд и документации по интеграциям.
2. Собери актуальные названия продуктов, сервисов, модулей, команд и аббревиатуры. Сохраняй регистр, алфавит, цифры и дефисы из источника. Пропускай общеупотребительные слова, персональные данные и секреты.
3. Объединяй дубли одного понятия. В variants добавляй только подтверждённые варианты, которые можно заменить каноническим написанием без изменения смысла и грамматики. Включай зафиксированное в Wiki кириллическое написание иностранных названий. Если вариантов нет, используй пустой массив. Не придумывай произношение или ошибки распознавания.
4. Если одно сокращение означает разные вещи, оставь отдельные термины и добавь к каждой такой записи "ambiguous": true. Если не удаётся выбрать основное написание, вынеси спорный термин в review.
5. Укажи ссылки на подтверждающие страницы в sources, а проверенные и недоступные страницы — в coverage. Не включай в результаты догадки о содержимом недоступных страниц.

Замени пример реальными данными. Верни JSON в UTF-8 без Markdown. Если можешь создать файл, назови его dictator-glossary.json.

{
  "version": 1,
  "name": "Название проекта",
  "terms": [
    {
      "term": "Каноническое написание",
      "variants": [],
      "description": "Короткое пояснение",
      "sources": ["https://wiki.example/page"]
    }
  ],
  "review": [],
  "coverage": {
    "reviewed_pages": [],
    "unavailable_pages": []
  }
}
"""


class GlossaryFormatError(ValueError):
    pass


class GlossaryEntry(TypedDict):
    term: str
    variants: NotRequired[list[str]]
    ambiguous: NotRequired[bool]
    exact_only: NotRequired[bool]


def parse_glossary(raw: bytes) -> tuple[str, list[GlossaryEntry]]:
    try:
        glossary = json.loads(raw.decode("utf-8-sig"))
    except UnicodeError as error:
        raise GlossaryFormatError("Сохраните файл в кодировке UTF-8.") from error
    except json.JSONDecodeError as error:
        raise GlossaryFormatError(f"Ошибка JSON в строке {error.lineno}, столбце {error.colno}.") from error
    except (ValueError, RecursionError) as error:
        raise GlossaryFormatError("Не удалось прочитать структуру JSON.") from error
    if not isinstance(glossary, dict):
        raise GlossaryFormatError("В корне JSON должен быть объект.")
    if type(glossary.get("version")) is not int or glossary["version"] != 1:
        raise GlossaryFormatError("Укажите в поле version число 1.")
    name = glossary.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GlossaryFormatError("Укажите название словаря в поле name.")
    terms = glossary.get("terms")
    if not isinstance(terms, list) or not terms:
        raise GlossaryFormatError("В массиве terms должен быть хотя бы один термин.")
    for index, entry in enumerate(terms, 1):
        term = entry.get("term") if isinstance(entry, dict) else None
        if not isinstance(term, str) or not term.strip():
            raise GlossaryFormatError(f"У записи № {index} в terms должно быть непустое поле term.")
        if any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in term):
            raise GlossaryFormatError(f"Запишите поле term у записи № {index} одной строкой без служебных символов.")
        for field in ("variants", "sources"):
            values = entry.get(field, [])
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise GlossaryFormatError(f"Поле {field} у записи № {index} должно быть массивом строк.")
        if "description" in entry and not isinstance(entry["description"], str):
            raise GlossaryFormatError(f"Поле description у записи № {index} должно быть строкой.")
        for field in ("ambiguous", "exact_only"):
            if field in entry and not isinstance(entry[field], bool):
                raise GlossaryFormatError(f"Поле {field} у записи № {index} должно быть true или false.")
    return name.strip(), terms


def glossary_summary(raw: bytes) -> tuple[str, int]:
    name, terms = parse_glossary(raw)
    return name, len(terms)


def import_glossary(source: Path, destination: Path) -> None:
    raw = source.read_bytes()
    parse_glossary(raw)
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / destination.name
        staged.write_bytes(raw)
        staged.replace(destination)


def read_glossary(path: Path) -> list[GlossaryEntry]:
    try:
        _, terms = parse_glossary(path.read_bytes())
    except (OSError, GlossaryFormatError):
        return []
    return terms


def combine_glossaries(
    default: list[GlossaryEntry], custom: list[GlossaryEntry], team: list[GlossaryEntry] | None = None,
    *, personal: list[GlossaryEntry] | None = None,
) -> list[GlossaryEntry]:
    # Keep conflicts within a layer for GlossaryMatcher to treat as ambiguous.
    merged = [dict(entry, variants=list(entry.get("variants", [])), exact_only=True) for entry in personal or []]
    corrections = {spelling_key(s): entry for entry in merged for s in (entry["term"], *entry["variants"])}
    reserved = set(corrections)
    for layer, exact_only in ((custom, False), (team or [], False), (default, True)):
        available = []
        inherited = set()
        for entry in layer:
            key = spelling_key(entry["term"])
            variants = [alias for alias in entry.get("variants", []) if spelling_key(alias) not in reserved]
            if key in reserved:
                # The selection may already be a glossary replacement. Keep its spoken forms too.
                if key in corrections and not entry.get("ambiguous"):
                    corrections[key]["variants"].extend(variants)
                    inherited.update(map(spelling_key, variants))
                continue
            row = {**entry, "variants": variants}
            if exact_only:
                row["exact_only"] = True
            available.append(row)
        reserved.update(inherited)
        reserved.update(spelling_key(spelling) for entry in available for spelling in (entry["term"], *entry["variants"]))
        merged.extend(available)
    return merged


WORD = re.compile(r"(?<!\w)\.?[^\W_]+(?:[._/:'’][^\W_]+)*[+#]*")
WORD_SEPARATOR = re.compile(r"(?:[^\S\r\n]+|[-‐‑])")
CYRILLIC = str.maketrans(dict(zip(
    "абвгдежзийклмнопрстуфхцчшщъыьэюя",
    "a b v g d e zh z i y k l m n o p r s t u f kh ts ch sh shch ' y ' e yu ya".split(),
    strict=True,
)))
# Token log probability is a heuristic. Low confidence alone cannot justify a replacement.
UNCERTAIN_LOGPROB = -0.5


def normalized(word: str) -> str:
    return unicodedata.normalize("NFC", word).casefold().replace("ё", "е")


def phrase_words(phrase: str) -> tuple[str, ...]:
    parts = WORD_SEPARATOR.split(phrase.strip())
    return tuple(map(normalized, parts)) if all(WORD.fullmatch(part) for part in parts) else ()


def spelling_key(phrase: str) -> tuple[str, ...]:
    return phrase_words(phrase) or (normalized(phrase.strip()),)


def deletion_keys(word: str) -> set[str]:
    return {word} | {word[:i] + word[i + 1:] for i in range(len(word))}


def one_typo(word: str, candidate: str, uncertain: set[int]) -> bool:
    # Keep inflection outside the fuzzy rules by requiring the last two characters to agree.
    if word[-2:] != candidate[-2:]:
        return False
    if len(word) == len(candidate) + 1:
        return any(word[:i] + word[i + 1:] == candidate for i in uncertain)
    if len(candidate) == len(word) + 1:
        return any(candidate[:i] + candidate[i + 1:] == word for i in uncertain | {j + 1 for j in uncertain})
    if len(word) != len(candidate):
        return False
    differences = [i for i, (left, right) in enumerate(zip(word, candidate, strict=True)) if left != right]
    if uncertain.isdisjoint(differences):
        return False
    if len(differences) == 1:
        return True
    if len(differences) != 2:
        return False
    i, j = differences
    return j == i + 1 and word[i] == candidate[j] and word[j] == candidate[i]


class GlossaryMatcher:
    def __init__(self, entries: list[GlossaryEntry]):
        exact = defaultdict(set)
        literals = defaultdict(set)
        fuzzy = defaultdict(set)
        transliterated = defaultdict(set)
        for entry in entries:
            term = entry["term"].strip()
            owner = None if entry.get("ambiguous") else term
            for spelling in (term, *entry.get("variants", [])):
                words = phrase_words(spelling)
                if not words:
                    if entry.get("exact_only") and spelling.strip():
                        literals[spelling.strip().casefold()].add(owner)
                    continue
                exact[words].add(owner)
                if entry.get("exact_only"):
                    continue
                romanized = tuple(word.translate(CYRILLIC) for word in words)
                transliterated[romanized].add(owner)
                for index, word in enumerate(words):
                    if word.isalpha() and 6 <= len(word) <= 42:
                        for key in deletion_keys(word):
                            fuzzy[(words[:index], key, words[index + 1:])].add((word, owner))
        self.exact = dict(exact)
        self.literals = {key: next(iter(names)) for key, names in literals.items() if len(names) == 1}
        self.literal_pattern = None
        if literals:
            alternatives = "|".join(re.escape(s) for s in sorted(literals, key=len, reverse=True))
            self.literal_pattern = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)", re.IGNORECASE)
        self.fuzzy = dict(fuzzy)
        self.transliterated = dict(transliterated)
        self.lengths = sorted({len(words) for words in exact}, reverse=True)

    @property
    def uses_token_confidence(self) -> bool:
        return bool(self.fuzzy or self.transliterated)

    def _near_matches(self, words: tuple[str, ...], uncertain: list[set[int]]) -> set[str | None]:
        if not any(uncertain):
            return set()
        names: set[str | None] = set()
        romanized = tuple(word.translate(CYRILLIC) for word in words)
        if all(roman.isalpha() for roman in romanized) and sum(map(len, words)) >= 6:
            names.update(self.transliterated.get(romanized, ()))
        for index, (word, low_confidence) in enumerate(zip(words, uncertain, strict=True)):
            if not low_confidence or not word.isalpha() or not (6 <= len(word) <= 42):
                continue
            before, after = words[:index], words[index + 1:]
            for key in deletion_keys(word):
                for candidate, owner in self.fuzzy.get((before, key, after), ()):
                    if one_typo(word, candidate, low_confidence):
                        names.add(owner)
        return names

    def apply(self, text: str, tokens: list[str] | None = None, logprobs: list[float] | None = None) -> str:
        words = list(WORD.finditer(text))
        spellings = [normalized(word[0]) for word in words]
        uncertain: list[set[int]] = [set() for _ in words]
        if tokens and logprobs and len(tokens) == len(logprobs):
            joined = "".join(tokens)
            if joined.lstrip(" ") == text:
                pos = -(len(joined) - len(text))
                ends = []
                for token in tokens:
                    pos += len(token)
                    ends.append(pos)
                for i, word in enumerate(words):
                    if len(spellings[i]) != len(word[0]):
                        continue
                    left = bisect_right(ends, word.start())
                    right = bisect_right(ends, word.end() - 1) + 1
                    for j in range(left, right):
                        if logprobs[j] < UNCERTAIN_LOGPROB:
                            start = max(word.start(), ends[j] - len(tokens[j]))
                            end = min(word.end(), ends[j])
                            uncertain[i].update(range(start - word.start(), end - word.start()))

        pieces = []
        cursor = index = 0
        # A correction can include punctuation, e.g. «ООО „Маяк“». Keep its span intact.
        literals = self.literal_pattern.finditer(text) if self.literal_pattern else iter(())
        literal = next(literals, None)
        while index < len(words) or literal:
            if literal and (index == len(words) or literal.start() <= words[index].start()):
                replacement = self.literals.get(literal[0].casefold())
                pieces.extend((text[cursor:literal.start()], replacement or literal[0]))
                cursor = literal.end()
                while index < len(words) and words[index].start() < cursor:
                    index += 1
                literal = next(literals, None)
                continue
            start = words[index].start()
            chosen = None
            for length in self.lengths:
                end_index = index + length
                if end_index > len(words) or (literal and words[end_index - 1].end() > literal.start()):
                    continue
                if any(
                    not WORD_SEPARATOR.fullmatch(text[words[i].end():words[i + 1].start()])
                    for i in range(index, end_index - 1)
                ):
                    continue
                phrase = tuple(spellings[index:end_index])
                owners = self.exact.get(phrase)
                if owners is not None:
                    # Preserve a colliding alias as written and do not rewrite part of it.
                    chosen = (end_index, next(iter(owners)) if len(owners) == 1 else None)
                    break
                if chosen is None:
                    owners = self._near_matches(phrase, uncertain[index:end_index])
                    if len(owners) == 1 and None not in owners:
                        chosen = (end_index, next(iter(owners)))
            if chosen is None:
                index += 1
                continue
            index, replacement = chosen
            end = words[index - 1].end()
            pieces.extend((text[cursor:start], text[start:end] if replacement is None else replacement))
            cursor = end
        return "".join((*pieces, text[cursor:]))
