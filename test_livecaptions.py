"""Self-check for the Live Captions segmenter. Run: python test_livecaptions.py"""
from livecaptions import Segmenter

s = Segmenter(hold=2.0)
got = []
feed = lambda text, t: got.extend(x for _, x in s.feed(text, t))

feed("我们这次一百一十一个case", 0)
feed("我们这次一百一十一个case里面", 1)
assert got == [], got  # still being spoken
feed("我们这次一百一十一个case里面", 4)  # unchanged for 3 s: speaker paused
assert got == ["我们这次一百一十一个case里面"], got
feed("我们这次一百一十一个case里面，有多少能cover？然后", 5)  # same sentence continues
assert got[-1] == "，有多少能cover？", got  # only the new words
feed("我们这次一百一十一个case里面，有多少能cover？然后先做pilot。下一句", 6)
assert got[-1] == "然后先做pilot。", got
# Old lines scroll off the top, cutting the first sentence: not written again.
feed("cover？然后先做pilot。下一句话", 7)
feed("能cover？然后先做pilot。下一句话 The value is 7.8K. Next", 8)
assert got[-1] == "下一句话 The value is 7.8K.", got  # "7.8K" is not a sentence end
assert len(got) == 4, got
assert [x for _, x in s.flush(9)] == ["Next"]
# A short sentence said again later is written again.
s, got = Segmenter(hold=2.0), []
feed("对。好的，我来跟进。对。下", 0)
assert got == ["对。", "好的，我来跟进。", "对。"], got
feed("对。好的，我来跟进。对。下", 1)  # same text next poll: nothing new
assert len(got) == 3, got
print("ok")
# Abbreviations, initials and decimals are not sentence ends; real ones still are.
from livecaptions import split_sentences
sp = lambda t: [p.strip() for p in split_sentences(t) if p.strip()]
assert sp("Please ask Dr. Wang about it. Thanks") == ["Please ask Dr. Wang about it.", "Thanks"]
assert sp("We meet at 9 a.m. tomorrow. Ok") == ["We meet at 9 a.m. tomorrow.", "Ok"]
assert sp("U.S. sales grew. Next") == ["U.S. sales grew.", "Next"]
assert sp("Use tools, e.g. Excel. Fine") == ["Use tools, e.g. Excel.", "Fine"]
assert sp("It ended. we left") == ["It ended. we left"]  # lower case next: same sentence
assert sp("Value 7.8K. Next one") == ["Value 7.8K.", "Next one"]
assert sp("Done.\nNext line") == ["Done.", "Next line"]
assert sp("好的。Next. Then") == ["好的。", "Next.", "Then"]
print("split ok")
