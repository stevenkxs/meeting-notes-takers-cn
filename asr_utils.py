"""Pure helpers for mic_notes.py (kept separate so they can be tested without audio hardware).
Ideas adapted from VUILabsAI/Luna-Translator (Apache-2.0): ASR text cleanup, quiet-point cuts, hotwords.
"""
import re
from pathlib import Path
import numpy as np

# --- 4. ASR text cleanup ------------------------------------------------------------------------
_NUM_BEFORE_LETTER = re.compile(r"[零〇一二两三四五六七八九十百千点]+[A-Za-z]")
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_SMALL_INT = re.compile(r"^(?:[1-9]千)?(?:0?[1-9]百)?(?:0?[1-9]?十)?(?:0?[1-9])?$")


def _small_int(s: str) -> str:
    """Chinese numeral -> digits for 0..9999 ('十三' -> '13'). '' when ambiguous (一百二)."""
    s = s.translate(_DIGITS)
    if s.isdigit():
        return s  # keeps leading zeros: 零零七 -> 007
    if not s or not _SMALL_INT.match(s):
        return ""
    total = digit = last_unit = 0
    zero_gap = False
    for ch in s:
        if ch.isdigit():
            zero_gap = zero_gap or ch == "0"
            digit = int(ch)
            continue
        unit = {"十": 10, "百": 100, "千": 1000}[ch]
        total += (digit or 1) * unit
        digit, last_unit, zero_gap = 0, unit, False
    if digit and last_unit > 10 and not zero_gap:
        return ""  # 一百二 may mean 120 or 102
    return str(total + digit)


def clean_text(text: str) -> str:
    """Drop U+FFFD, and turn a Chinese number glued to a Latin letter into digits (三十A -> 30A)."""
    text = text.replace("\ufffd", "")

    def fix(m):
        num, letter = m.group()[:-1], m.group()[-1]
        parts = num.split("点")
        if len(parts) > 2:
            return m.group()
        whole = _small_int(parts[0])
        if not whole:
            return m.group()
        if len(parts) == 2:
            dec = parts[1].translate(_DIGITS)
            if not dec.isdigit():
                return m.group()
            whole += "." + dec
        return whole + letter

    return _NUM_BEFORE_LETTER.sub(fix, text)


# --- 2. cut a long phrase at its quietest point -------------------------------------------------
def quiet_cut(chunks, window: int = 15) -> int:
    """Index (exclusive) at which to split a forced-flush buffer of ~100 ms chunks.
    Picks the quietest chunk among the last `window`, so a word is not cut in half.
    Returns len(chunks) (no split) when the buffer is too short."""
    if len(chunks) <= window:
        return len(chunks)
    start = len(chunks) - window
    rms = [float(np.sqrt(np.mean(c ** 2))) if len(c) else 0.0 for c in chunks[start:]]
    return start + int(np.argmin(rms)) + 1


# --- 1. glossary -> Whisper hotwords ------------------------------------------------------------
def glossary_hotwords(agent_file: Path, limit: int = 60) -> str:
    """Acronyms from the 'Known' table of the minutes agent file, space separated. '' if unavailable."""
    try:
        lines = Path(agent_file).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    words, in_known = [], False
    for ln in lines:
        if ln.strip().startswith("### Known"):
            in_known = True
            continue
        if in_known and ln.startswith("#"):
            break
        if in_known and ln.startswith("|"):
            cell = ln.strip().strip("|").split("|")[0].strip()
            if cell and cell.lower() != "acronym" and not set(cell) <= set("-: "):
                words.append(cell)
    return " ".join(words[:limit])


def hotword_only(text: str, hotwords) -> bool:
    """True when a line is only the hotword list read back (Whisper does this on silence, for example
    'AP AR DICES OFA'). Three or more words, all of them hotwords."""
    words = re.findall(r"[A-Za-z]+", text.upper())
    return len(words) >= 3 and set(words) <= set((hotwords or "").upper().split())
