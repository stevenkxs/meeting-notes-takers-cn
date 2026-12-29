"""Self-check for asr_utils: python test_asr_utils.py"""
import tempfile
from pathlib import Path
import numpy as np
from asr_utils import clean_text, quiet_cut, glossary_hotwords

assert clean_text("型号零零七A") == "型号007A"
assert clean_text("三十A和十三B") == "30A和13B"
assert clean_text("一百二A") == "一百二A"  # ambiguous: left alone
assert clean_text("二点五G") == "2.5G"
assert clean_text("你好\ufffd世界") == "你好世界"
assert clean_text("plain text, 3A") == "plain text, 3A"

loud, quiet = np.full(1600, 0.1, np.float32), np.full(1600, 0.001, np.float32)
chunks = [loud] * 30
chunks[24] = quiet
assert quiet_cut(chunks) == 25  # cut right after the quiet block
assert quiet_cut([loud] * 5) == 5  # too short: no split

f = Path(tempfile.mkdtemp()) / "a.md"
f.write_text("### Known\n\n| Acronym | Meaning |\n|---|---|\n| AP | Accounts Payable |\n| OFA | x |\n\n### To confirm\n| ZZZ | y |\n", encoding="utf-8")
assert glossary_hotwords(f) == "AP OFA"
assert glossary_hotwords(f.with_name("missing.md")) == ""

from asr_utils import hotword_only
HW = "AP AR DICES OFA Quick ORT Planview TRD"
assert hotword_only("AP AR DICES OFA", HW) and hotword_only("AP AR DICES OFA Quick ORT Planview TRD", HW)
assert not hotword_only("OFA.", HW)  # a one-word answer can be real
assert not hotword_only("The AP and AR teams", HW)
print("asr_utils OK")
