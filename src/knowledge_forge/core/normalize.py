"""Text normalisation — the single implementation used system-wide (spec 3.0, 4.5).

* :func:`normalize_text` — ID derivation and quote verification share it.
* :func:`clean_source_text` — chunk text cleaning at ingestion (ports Exameow
  ``normalize_compat_chars``: Kangxi radicals / CJK compatibility → NFKC).
* :func:`fts_tokenize` — CJK overlapping-bigram pre-tokenisation for FTS5.
"""

from __future__ import annotations

import re
import unicodedata

# Full-width / CJK punctuation that NFKC leaves untouched → half-width.
_PUNCT_MAP = str.maketrans(
    {
        "。": ".",
        "、": ",",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "【": "[",
        "】": "]",
        "〔": "[",
        "〕": "]",
        "《": "<",
        "》": ">",
        "〈": "<",
        "〉": ">",
        "—": "-",
        "－": "-",
        "～": "~",
        "…": "...",
        "·": ".",
        "・": ".",
    }
)

_WS_RE = re.compile(r"\s+", re.UNICODE)


def normalize_text(text: str) -> str:
    """Unicode NFKC, strip all whitespace, full-width punctuation → half-width, lowercase."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.translate(_PUNCT_MAP)
    s = unicodedata.normalize("NFKC", s)
    s = _WS_RE.sub("", s)
    # zero-width characters
    s = s.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "").replace("\ufeff", "")
    return s.lower()


def is_normalized_substring(quote: str, source: str) -> bool:
    """Deterministic quote check: normalised quote must be a substring of normalised source."""
    q = normalize_text(quote)
    if not q:
        return False
    return q in normalize_text(source)


def _compat_char(c: str) -> str:
    cp = ord(c)
    if 0x2E80 <= cp <= 0x2EFF or 0x2F00 <= cp <= 0x2FDF or 0xF900 <= cp <= 0xFAFF:
        return unicodedata.normalize("NFKC", c)
    return c


def normalize_compat_chars(text: str) -> str:
    """Port of Exameow ``packages/core/src/parser/pdf.rs::normalize_compat_chars``."""
    return "".join(_compat_char(c) for c in text)


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES_RE = re.compile(r"[ \t\u00a0\u3000]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def clean_source_text(text: str) -> str:
    """Clean chunk body text: compat chars, control chars, redundant spaces."""
    if not text:
        return ""
    s = normalize_compat_chars(text)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _CTRL_RE.sub("", s)
    lines = [_SPACES_RE.sub(" ", ln).strip() for ln in s.split("\n")]
    s = "\n".join(lines)
    s = _MULTI_NL_RE.sub("\n\n", s)
    return s.strip()


def _is_cjk(c: str) -> bool:
    cp = ord(c)
    return (
        0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0x3040 <= cp <= 0x30FF
        or 0xAC00 <= cp <= 0xD7AF
        or 0x20000 <= cp <= 0x2FFFF
    )


def fts_tokenize(text: str) -> str:
    """Pre-tokenise for FTS5 (unicode61): CJK runs → overlapping bigrams; Latin → words.

    A CJK run of length 1 is emitted as the single character.
    """
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []
    run: list[str] = []
    word: list[str] = []

    def flush_run() -> None:
        if not run:
            return
        if len(run) == 1:
            tokens.append(run[0])
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i] + run[i + 1])
        run.clear()

    def flush_word() -> None:
        if word:
            tokens.append("".join(word))
            word.clear()

    for c in s:
        if _is_cjk(c):
            flush_word()
            run.append(c)
        elif c.isalnum() or c == "_":
            flush_run()
            word.append(c)
        else:
            flush_run()
            flush_word()
    flush_run()
    flush_word()
    return " ".join(tokens)


def char_bigrams(text: str) -> set[str]:
    s = normalize_text(text)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def text_similarity(a: str, b: str) -> float:
    """Normalised-text similarity (bigram Dice coefficient), used when no embedding model."""
    ba, bb = char_bigrams(a), char_bigrams(b)
    if not ba or not bb:
        return 0.0
    return 2.0 * len(ba & bb) / (len(ba) + len(bb))


def has_cjk(text: str) -> bool:
    return any(_is_cjk(c) for c in text or "")
