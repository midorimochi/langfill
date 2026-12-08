"""検査（`mctl/markup.py`）を足したり変えたりした時に、保存済みの訳を今の検査に掛け直す。

見るのは、そのラベルの最新の訳で検査を通っているもの（LLM を呼ばずに決まった訳は除く）。
今の検査だと捨てる訳を一覧にする。--apply を付けると、その訳の状態を rejected に書き換える
（問題の欄は今の検査の結果に置き換える）。

書き換えた後に訳し直されるのは、そのラベルで試した回数が 1 回の原文だけ（`mctl translate` は 2 回試した原文を
もう訳さない）。同じラベルで `mctl translate` を流すと、2 段構えでは 2 段目のモデルが訳す。
もう 2 回試してある原文は、書き換えると配られなくなって英語に戻る。一覧の「訳し直されない」がその数。
Claude Code で訳し直したラベル（claude-code）は `mctl translate` ではなく `mctl retranslate-export` で訳し直す。

見ないもの: 用語集と合っているか（それは `tools/setaside.py`）。目印の戻し方（保存してあるのは戻した後の訳）。

使い方（mc-translate フォルダーで）:
    python tools/recheck.py <ラベル> [--ns <名前空間>] [--apply]
"""
import argparse
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import markup  # noqa: E402
from mctl.store import connect  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("label")
p.add_argument("--ns")
p.add_argument("--apply", action="store_true")
args = p.parse_args()

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
rows = db.execute(
    """SELECT t.id, t.text, t.status, t.origin, s.ns, s.key, s.src_text,
              (SELECT COUNT(*) FROM translations u WHERE u.string_id = t.string_id AND u.locale = t.locale
               AND u.model = t.model) AS tries
       FROM translations t
       JOIN strings s ON s.id = t.string_id
       WHERE t.locale = 'ja_jp' AND t.model = :label AND (:ns IS NULL OR s.ns = :ns)
         AND t.id = (SELECT MAX(u.id) FROM translations u
                     WHERE u.string_id = t.string_id AND u.locale = t.locale AND u.model = t.model)
       ORDER BY s.ns, t.id""", {"label": args.label, "ns": args.ns}).fetchall()
seen, failed, warned = 0, [], Counter()
for r in rows:
    if r["status"] not in ("ok", "same") or r["origin"] != "model":
        continue
    seen += 1
    errors, warnings = markup.check(r["src_text"], r["text"])
    for w in warnings:
        warned[w.split(":")[0]] += 1
    if errors:
        failed.append((r, errors, warnings))

stuck = sum(r["tries"] >= 2 for r, _, _ in failed)
print(f"{args.label}: 検査を通っている訳 {seen} 個のうち、今の検査で捨てるもの {len(failed)} 個"
      f"（うち、もう 2 回試してあって訳し直されないもの {stuck} 個）")
for r, errors, _ in failed:
    print(f"  [{r['ns']}] {r['key']}: {'; '.join(errors)}" + ("  ← 訳し直されない" if r["tries"] >= 2 else ""))
print("注意の内訳: " + (", ".join(f"{k} {n}" for k, n in warned.most_common()) or "なし"))
if args.apply and failed:
    for r, errors, warnings in failed:
        db.execute("UPDATE translations SET status = 'rejected', problems = ? WHERE id = ?",
                   (json.dumps(errors + warnings, ensure_ascii=False), r["id"]))
    db.commit()
    print(f"{len(failed)} 個を rejected に書き換えた")
