"""配る訳（`mctl pack` と同じ選び方）の中で、文に出てくる物の名前が、名前そのものの訳と合っているかを数える。API は呼ばない。

MOD の中の物の名前（`name_like` を通る原文）ごとに、その名前を含む文を探し、配る訳の文に、配る訳の名前が
入っているかを見る。合わない所は、名前だけ別のラベルに切り替わった時などに出る。

使い方（mc-translate フォルダーで）:
    python tools/served_check.py <名前空間> --models <ラベル…> [--whole <MOD 単位で切り替えるラベル…>]
                                 [--names-model <物の名前に使ったラベル>]
"""
import argparse
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import export, prep  # noqa: E402
from mctl.glossary import Glossary, name_like  # noqa: E402
from mctl.store import connect, unfinished_namespaces  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("ns")
p.add_argument("--models", nargs="+", required=True)
p.add_argument("--whole", nargs="+", default=[])
p.add_argument("--names-model", help="訳す時に物の名前に使ったラベル。付けると、名前そのものの訳が用語集と違う所も数える")
p.add_argument("--db", default=os.path.join(ROOT, "data", "store.sqlite"))
args = p.parse_args()

db = connect(args.db)
rows = [r for (ns, _), r in export.served(db, args.models, whole=args.whole).items() if ns == args.ns]
print(f"{args.ns}: 配る訳 {len(rows)} 個。ラベルごと: " + "、".join(f"{m} {n}" for m, n in Counter(r["model"] for r in rows).items()))
for label in args.whole:
    print(f"  {label} はこの MOD で" + ("まだそろっていない" if args.ns in unfinished_namespaces(db, label) else "そろっている"))
# 英語の名前 → 配る訳（同じ英語に訳が 2 通りあれば、どちらも「合っている」と見なす）
names = {}
for r in rows:
    if name_like(r["key"], r["src_text"]):
        names.setdefault(r["src_text"].lower(), (r["src_text"], set()))[1].add(r["text"])
checked = wrong = 0
for r in rows:
    if name_like(r["key"], r["src_text"]):
        continue
    for chunk, _ in prep.split_breaks(r["src_text"]):
        for _, _, (en, texts) in prep.find_terms(prep.mask(chunk).core, names):
            checked += 1
            if not any(t in r["text"] for t in texts):
                wrong += 1
                print(f"  合わない: {r['key'][:60]}  {en} = {' / '.join(sorted(texts))}  ／ 文: {r['text'][:70]}")
print(f"文に出てくる名前 {checked} か所のうち、名前そのものの訳と合わない {wrong} か所")
# 名前そのものの訳が、訳す時に使った用語集（--names-model のラベルの訳）と違う所。
# 文は用語集の訳で作るので、名前そのものだけ別のラベルの訳が配られると食い違う。上の数え方は、
# その名前を含む文が無いと気付かない（表紙のタイトル "… Manual (WIP)" がそうだった）
if args.names_model:
    glossary = Glossary(os.path.join(ROOT, "samples", "vanilla"))
    terms = glossary.term_dict(db, args.ns, [args.names_model])
    named = differ = 0
    for r in rows:
        term = terms.get(r["src_text"].lower())
        if term is None or not name_like(r["key"], r["src_text"]):
            continue
        named += 1
        if term[1] != r["text"]:
            differ += 1
            print(f"  名前が用語集と違う: {r['key'][:60]}  配る訳 {r['text']}（{r['model']}） ／ 用語集 {term[1]}")
    print(f"名前そのもの {named} 個のうち、用語集の訳と違う {differ} 個")
