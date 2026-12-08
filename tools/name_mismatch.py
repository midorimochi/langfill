"""文に入れた物の名前が、その名前自身の原文の訳（同じラベル）と同じかを比べる。API は呼ばない。

使い方（mc-translate フォルダーで）: python tools/name_mismatch.py <ラベル> [名前を訳したモデルのラベル]
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
label = sys.argv[1]
names_model = sys.argv[2] if len(sys.argv) > 2 else None
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import prep  # noqa: E402
from mctl.plan import labels  # noqa: E402
from mctl.glossary import Glossary  # noqa: E402
from mctl.store import connect  # noqa: E402

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
g = Glossary(os.path.join(ROOT, "samples", "vanilla"))
models = labels(None, label, names_model)[2]
rows = db.execute("""SELECT s.id, s.ns, s.key, s.src_text FROM sets x JOIN strings s ON s.id = x.string_id
                     WHERE x.name = 'pilot' ORDER BY x.pos""").fetchall()
used = {}
for r in rows:
    terms = g.term_dict(db, r["ns"], models)
    for chunk, _ in prep.split_breaks(r["src_text"]):
        for _, _, value in prep.find_terms(prep.mask(chunk).core, terms):
            if value[2] == "names":
                used[value[3]] = value
same = diff = none = 0
for string_id, value in sorted(used.items()):
    own = db.execute("""SELECT text, status FROM translations WHERE string_id = ? AND model = ?
                        AND status IN ('ok', 'same') ORDER BY id DESC LIMIT 1""", (string_id, label)).fetchone()
    if own is None:
        none += 1
    elif own["text"] == value[1]:
        same += 1
    else:
        diff += 1
        print(f"  {value[0]}: 文の中 {value[1]} ／ 名前そのもの {own['text']}")
print(f"{label}: 文に入れた機械の訳の名前 {len(used)} 個。名前そのものの訳と同じ {same}、違う {diff}、"
      f"このラベルに名前そのものの訳が無い {none}")
