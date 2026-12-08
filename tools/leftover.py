"""見本（pilot）の訳に英語が残っている量を、訳を記録した時の名前（ラベル）ごとに数える。

数えるのは各原文の最新の訳で、検査を通ったもの。2 つの数を出す:
- 英単語が残る: 記号を除いた所に 3 文字以上の英単語がある訳の数（GUI・mB のように残ってよいものも数える）
- 囲まれた語句が英語のまま: 原文で記号に囲まれている名前らしい語句（`prep.wrapped_spans`）のうち、
  訳に「前の記号 + 英語の語句 + 後ろの記号」がそのまま残っているものの数

使い方（mc-translate フォルダーで）: python tools/leftover.py [ラベルを付けると、その訳で英語のまま残った語句を並べる]
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import prep  # noqa: E402
from mctl.markup import TOKEN_RE  # noqa: E402
from mctl.store import connect  # noqa: E402


def wrapped_in_source(src):
    """原文の、記号に囲まれた語句。返すのは「前の記号 + 語句 + 後ろの記号」の文字列と語句の組のリスト。"""
    out = []
    for chunk, _ in prep.split_breaks(src):
        masked = prep.mask(chunk)
        for start, end, text in prep.wrapped_spans(masked.core, masked):
            before = prep.PH_RE.findall(masked.core[:start])[-1]
            after = prep.PH_RE.match(masked.core[end:].lstrip(" \t")).group(1)
            out.append((masked.slots[int(before)] + masked.core[start:end] + masked.slots[int(after)], text))
    return out


db = connect(os.path.join(ROOT, "data", "store.sqlite"))
show = sys.argv[1] if len(sys.argv) > 1 else None
rows = db.execute("""SELECT t.model, t.text, t.status, s.src_text FROM translations t
                     JOIN sets x ON x.string_id = t.string_id AND x.name = 'pilot'
                     JOIN strings s ON s.id = t.string_id
                     WHERE t.id IN (SELECT MAX(id) FROM translations GROUP BY string_id, model)
                     ORDER BY t.model, x.pos""").fetchall()
stats, kept = {}, []
for r in rows:
    st = stats.setdefault(r["model"], {"total": 0, "passed": 0, "left": 0, "words": 0, "spans": 0, "kept": 0})
    st["total"] += 1
    if r["status"] not in ("ok", "same"):
        continue
    st["passed"] += 1
    words = re.findall(r"[A-Za-z]{3,}", TOKEN_RE.sub(" ", r["text"]))
    if words:
        st["left"] += 1
        st["words"] += len(words)
    for whole, text in wrapped_in_source(r["src_text"]):
        st["spans"] += 1
        if whole in r["text"]:
            st["kept"] += 1
            if show == r["model"]:
                kept.append(text)
for model, st in stats.items():
    print(f"{model:<38}訳した {st['total']}、通った {st['passed']}、英単語が残る訳 {st['left']}（{st['words']} 語）、"
          f"囲まれた語句が英語のまま {st['kept']} / {st['spans']}")
if kept:
    print("英語のまま残った語句: " + "、".join(sorted(set(kept))))
