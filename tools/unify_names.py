"""同じ MOD の中で、同じ英語の名前に違う訳が付いている所を、1 つの訳にそろえる。LLM は呼ばない。

ブロックとアイテムで同じ名前（`block.x.y` と `item.x.y` が両方 "Cracked Andesite"）なのに、別々のジョブで訳されて
訳が分かれることがある（Claude Code での訳し直しは、ジョブごとに別のサブエージェントが訳す）。

- 見るのは、そのラベルの最新の訳で検査を通っているもののうち、名前として使える原文（`glossary.name_like`）
- 残す訳: その名前でいちばん多い訳。同じ数なら `item.` のキーに付いている訳、それも同じなら先に入った訳
- そろえた後、同じ MOD の文の中に入っている古い訳も、新しい訳に書き換える（`rename_term.py` と同じ考え方。
  原文にその英語の名前があり、訳に古い訳がある物だけ。書き換えた訳は今の検査に掛け直し、通らなければ書き換えない）
- 行を足さずにその場で書き換える（試した回数を増やさないため）。先に DB をバックアップする

使い方（mc-translate フォルダーで）:
    python tools/unify_names.py <ラベル> [--ns <名前空間> …] [--apply]
"""
import argparse
import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import markup  # noqa: E402
from mctl.glossary import name_like  # noqa: E402
from mctl.store import connect  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("label")
p.add_argument("--ns", nargs="+")
p.add_argument("--db", default=os.path.join(ROOT, "data", "store.sqlite"))
p.add_argument("--apply", action="store_true")
p.add_argument("--show", type=int, default=6, help="MOD ごとに見せる例の数")
args = p.parse_args()

db = connect(args.db)
LATEST = """SELECT t.id, t.text, s.key, s.src_text, s.ns FROM translations t JOIN strings s ON s.id = t.string_id
            WHERE t.locale = 'ja_jp' AND t.model = :label AND s.kind = 'lang' AND t.status = 'ok' AND s.ns = :ns
              AND t.id = (SELECT MAX(u.id) FROM translations u
                          WHERE u.string_id = t.string_id AND u.locale = t.locale AND u.model = t.model)
            ORDER BY t.id"""
namespaces = args.ns or [r[0] for r in db.execute(
    """SELECT DISTINCT s.ns FROM strings s JOIN translations t ON t.string_id = s.id
       WHERE t.model = ? AND s.kind = 'lang' ORDER BY s.ns""", (args.label,))]
total_names = total_texts = total_failed = 0
for ns in namespaces:
    rows = db.execute(LATEST, {"label": args.label, "ns": ns}).fetchall()
    groups = collections.defaultdict(list)
    for r in rows:
        if name_like(r["key"], r["src_text"]):
            groups[r["src_text"]].append(r)
    renames, changed = [], 0
    for en, members in groups.items():
        count = collections.Counter(m["text"] for m in members)
        if len(count) < 2:
            continue

        def rank(text):
            item = any(m["key"].startswith("item.") for m in members if m["text"] == text)
            first = min(m["id"] for m in members if m["text"] == text)
            return (-count[text], not item, first)
        winner = min(count, key=rank)
        if markup.check(en, winner)[0]:
            continue
        for m in members:
            if m["text"] != winner:
                changed += 1
                if args.apply:
                    db.execute("UPDATE translations SET text = ? WHERE id = ?", (winner, m["id"]))
        renames += [(en, old, winner) for old in count if old != winner]
    if not renames:
        continue
    # 文の中に入っている古い訳。長い名前から先に書き換える（短い名前が、長い名前の一部に当たらないように）
    texts = failed = 0
    renames.sort(key=lambda x: -len(x[1]))
    for r in rows:
        if name_like(r["key"], r["src_text"]):
            continue
        text, low = r["text"], r["src_text"].lower()
        for en, old, new in renames:
            if len(old) >= 3 and old in text and en.lower() in low:
                text = text.replace(old, new)
        if text == r["text"]:
            continue
        if markup.check(r["src_text"], text)[0]:
            failed += 1
            continue
        texts += 1
        if args.apply:
            db.execute("UPDATE translations SET text = ? WHERE id = ?", (text, r["id"]))
    db.commit()
    total_names, total_texts, total_failed = total_names + changed, total_texts + texts, total_failed + failed
    print(f"{ns}: 訳が分かれていた名前 {len({en for en, _, _ in renames})} 個、そろえた訳 {changed} 個、"
          f"文の中で書き換えた訳 {texts} 個" + (f"、検査を通らず書き換えない文 {failed} 個" if failed else ""))
    for en, old, new in renames[:args.show]:
        print(f"    {en}: {old} → {new}")
print(f"{'そろえた' if args.apply else 'そろえる'}名前の訳 {total_names} 個、文の中の書き換え {total_texts} 個、"
      f"検査を通らず書き換えない文 {total_failed} 個" + ("" if args.apply else "（--apply を付けると書き換える）"))
