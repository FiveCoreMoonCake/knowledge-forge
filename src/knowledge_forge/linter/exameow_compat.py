"""Rules ported from Exameow v1.7.8 (Apache-2.0; spec 2.2, 5.4, 5.6).

Ported from:
* ``frontend/src/utils/trueFalseAnswer.ts``
* ``frontend/src/utils/optionText.ts``
* ``frontend/src/utils/fillBlankAnswer.ts``
* ``frontend/src/utils/dataCompat.ts``
"""

from __future__ import annotations

import re
from typing import Any

OPTION_LETTERS = "ABCDEFGH"

TRUE_ALIASES: tuple[str, ...] = ("A", "√", "对", "正确", "TRUE", "T", "是", "YES", "Y", "1")
_NEGATIONS = re.compile(r"[不非错没]")

_OPTION_PREFIX_RE = re.compile(r"^\s*[（(]?\s*[A-Ha-h]\s*[.、．:：)）]\s*")
_OPTION_LETTER_PREFIX = re.compile(r"^[A-Ha-h]\s*[.、．:：)）]\s*")
_ANSWER_TRAILING_NOISE = re.compile(r"[。．.,，;；、\s]+$")
_TRAILING_PUNCTUATION = re.compile(r"[。．.,，;；、:：!！?？]+$")
_CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u3040-\u30FF\uAC00-\uD7AF]")

JUDGE_ANSWERS = {"对", "错", "√", "×", "是", "否", "正确", "错误", "true", "false"}


def is_true_answer(answer: str | None) -> bool:
    """Port of ``trueFalseAnswer.ts::isTrueAnswer``.

    * Single-character aliases match the whole string only (so ``"FALSE"`` is never
      matched by ``"A"``).
    * Multi-character aliases check negation characters after removing the alias.
    """
    raw = (answer or "").strip()
    if not raw:
        return False
    upper = raw.upper()
    for alias in TRUE_ALIASES:
        v = alias.upper()
        if upper == v:
            return True
        if len(v) < 2:
            continue
        if v not in upper:
            continue
        if not _NEGATIONS.search(upper.replace(v, "")):
            return True
    return False


def canonical_true_false_answer(answer: str | None) -> str:
    return "True" if is_true_answer(answer) else "False"


def true_false_letter(answer: str | None) -> str:
    return "A" if is_true_answer(answer) else "B"


def grade_true_false(user_answer: str | None, correct_answer: str | None) -> bool | None:
    user = (user_answer or "").strip()
    if not user:
        return None
    if re.fullmatch(r"[ABab]", user):
        user_is_true = user.upper() == "A"
    else:
        user_is_true = is_true_answer(user)
    correct = (correct_answer or "").strip()
    if correct == "True":
        return user_is_true
    if correct == "False":
        return not user_is_true
    return user_is_true == is_true_answer(correct)


def strip_option_label(text: str | None) -> str:
    """Port of ``optionText.ts::stripOptionLabel``."""
    source = (text or "").strip()
    if not source:
        return ""
    out = source
    while True:
        m = _OPTION_PREFIX_RE.match(out)
        if not m:
            break
        out = out[m.end() :]
    out = out.strip()
    return out or source


def to_half_width(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        cp = ord(ch)
        if 0xFF01 <= cp <= 0xFF5E:
            chars.append(chr(cp - 0xFEE0))
        elif cp == 0x3000:
            chars.append(" ")
        else:
            chars.append(ch)
    return "".join(chars)


def normalize_fill_blank(text: str | None) -> str:
    """Port of ``fillBlankAnswer.ts::normalizeFillBlank``."""
    s = to_half_width(str(text or "")).strip().lower()
    s = re.sub(r"\s+", " ", s)
    s = _TRAILING_PUNCTUATION.sub("", s)
    return s.strip()


def accepted_forms(answer: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[/／]", answer) if p.strip()]
    if len(parts) >= 2 and any(_CJK_RE.search(p) for p in parts):
        return [normalize_fill_blank(p) for p in parts]
    return [normalize_fill_blank(answer)]


def matches_fill_blank(user_answer: str | None, correct_answer: str | None) -> bool:
    user = normalize_fill_blank(user_answer)
    if not user:
        return False
    return any(form != "" and form == user for form in accepted_forms(str(correct_answer or "")))


def clean_option_text(value: str) -> str:
    s = (value or "").strip()
    s = _OPTION_LETTER_PREFIX.sub("", s)
    s = _ANSWER_TRAILING_NOISE.sub("", s)
    return s.lower()


def letters_from_option_text(answer: str, options: list[str]) -> str:
    targets = [clean_option_text(p) for p in re.split(r"[、,，;；|]", answer)]
    targets = [t for t in targets if t]
    if not targets:
        return ""
    cleaned = [clean_option_text(opt) for opt in options]
    letters: list[str] = []
    for target in targets:
        hits = [idx for idx, opt in enumerate(cleaned) if opt and opt == target]
        if len(hits) != 1 or hits[0] >= 8:
            return ""
        letters.append(chr(65 + hits[0]))
    return "".join(sorted(set(letters)))


def normalize_choice_answer(answer: str, qtype: str, options: list[str]) -> str:
    if qtype not in ("single_choice", "multiple_choice", "multi_choice"):
        return answer
    text = (answer or "").strip()
    if not text or not options:
        return answer
    if re.fullmatch(r"[A-Ha-h](?:[\s,，、;；|]*[A-Ha-h])*", text):
        letters = sorted(set(re.sub(r"[^A-H]", "", text.upper())))
        return "".join(letters)
    if re.fullmatch(r"[1-8](?:[\s,，、;；|]*[1-8])*", text):
        digits = set(re.sub(r"[^1-8]", "", text))
        letters = sorted(
            chr(64 + int(d)) for d in digits if int(d) - 1 < len(options)
        )
        if letters:
            return "".join(letters)
    mapped = letters_from_option_text(text, options)
    return mapped if mapped else answer


def infer_type(stem: str, options: list[str], answer: str) -> str:
    trimmed = (answer or "").strip()
    upper = trimmed.upper()
    letters = re.sub(r"[^A-H]", "", upper)
    only_letters = bool(re.fullmatch(r"[A-H\s,，、;；|]+", upper)) and len(letters) > 0
    if options and only_letters:
        return "multiple_choice" if len(letters) > 1 else "single_choice"
    if trimmed in JUDGE_ANSWERS or trimmed.lower() in JUDGE_ANSWERS:
        return "true_false"
    if options:
        return "single_choice"
    if re.search(r"_{3,}|（\s*）|\(\s*\)", stem or ""):
        return "fill_blank"
    return "short_answer"


def normalize_question_dict(raw: dict[str, Any], fallback_id: str = "q_1") -> dict[str, Any]:
    """Port of ``dataCompat.ts::normalizeQuestion`` for regression test parity."""
    stem = str(raw.get("stem", "") or "")
    raw_opts = raw.get("options")
    if isinstance(raw_opts, list):
        options = [str(o).strip() for o in raw_opts]
    elif isinstance(raw_opts, str) and raw_opts.strip():
        options = [p.strip() for p in re.split(r"\r?\n|;|；|\|", raw_opts.strip()) if p.strip()]
    else:
        options = []
    raw_answer = str(raw.get("answer", "") or "").strip()
    raw_type = raw.get("type")
    type_alias = {"multi_choice": "multiple_choice"}.get(str(raw_type or ""), str(raw_type or ""))
    valid_types = {"single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"}
    qtype = type_alias if type_alias in valid_types else infer_type(stem, options, raw_answer)
    answer = normalize_choice_answer(raw_answer, qtype, options)
    if qtype == "true_false":
        answer = canonical_true_false_answer(raw_answer)
    if qtype == "single_choice" and re.fullmatch(r"[A-H]{2,}", answer):
        qtype = "multiple_choice"
    return {
        "id": str(raw.get("id") or fallback_id).strip() or fallback_id,
        "type": qtype,
        "stem": stem,
        "options": options,
        "answer": answer,
        "analysis": str(raw.get("analysis", "") or ""),
    }
