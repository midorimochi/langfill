"""先に訳した「囲まれた語句」が、訳文の中で元の記号のすぐ後ろに入っているかを数える。API は呼ばない。

使い方（mc-translate フォルダーで）: python tools/position.py <ラベル> [名前を訳したモデルのラベル]
"""
import os
import re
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
rows = db.execute("""SELECT s.id, s.ns, s.key, s.src_text, t.text, t.status FROM sets x
                     JOIN strings s ON s.id = x.string_id
                     JOIN translations t ON t.string_id = s.id AND t.model = ?
                     WHERE x.name = 'pilot' AND t.id IN (SELECT MAX(id) FROM translations GROUP BY string_id, model)
                     ORDER BY x.pos""", (label,)).fetchall()
total = right = present = 0
short_total = short_right = 0
misses = []
for r in rows:
    if r["status"] not in ("ok", "same"):
        continue
    lookup = g.wrapped_lookup(db, r["ns"], models)(r)
    terms = g.term_dict(db, r["ns"], models)
    for chunk, _ in prep.split_breaks(r["src_text"]):
        masked = prep.mask(chunk)
        sent, _ = prep.apply_terms(masked.core, terms)
        for start, _, text in prep.wrapped_spans(sent, masked):
            ja = lookup.get(prep.term_key(text))
            if ja is None:
                continue
            n = int(prep.PH_RE.findall(sent[:start])[-1])
            total += 1
            ok = re.search(re.escape(masked.slots[n]) + r"\s*" + re.escape(ja), r["text"]) is not None
            right += ok
            present += ja in r["text"]
            if len(ja) == 1:
                short_total += 1
                short_right += ok
            if not ok:
                misses.append((r["key"], masked.slots[n], text, ja))
print(f"{label}: 囲まれた語句 {total} か所のうち、記号のすぐ後ろに訳がある {right}、訳文のどこかにある {present}")
print(f"  うち 1 文字の訳: {short_total} か所中 {short_right}")
for key, slot, text, ja in misses[:25]:
    print(f"  ずれ: {key[:50]}  {slot}{text} → {ja}")
