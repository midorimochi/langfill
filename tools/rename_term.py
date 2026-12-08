"""名前の訳を変えた時に、保存済みの訳の中の古い訳を新しい訳に書き換える。LLM は呼ばない。

下ごしらえは、文の中の名前を LLM に渡す前に日本語に置き換え、その日本語が訳に残っていることを検査で見ている。
だから訳の中の名前はプログラムが入れたもので、名前の訳だけを変える時は文字列の置き換えで済む。
使うのは、訳し方の決まりを変えて名前が変わる時（MOD の名前を英語のまま残すことにした、など）。

- 見るのは、そのラベルの最新の訳で検査を通っているもの。原文に英語の名前があり、訳に古い訳があるものだけ書き換える
- 書き換えた訳は今の検査（`mctl/markup.py`）に掛け直す。通らないものは書き換えない
- 書き換えた訳が原文と同じになったものは、状態を same（英語のままが正しい）にする
- 行を足さずにその場で書き換える（試した回数を増やさないため）。先に DB をバックアップする

使い方（mc-translate フォルダーで）:
    python tools/rename_term.py --ns <名前空間> --en "<英語の名前>" --old "<古い訳>" --new "<新しい訳>" <ラベル…> [--apply]
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import markup  # noqa: E402
from mctl.store import connect  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("labels", nargs="+")
p.add_argument("--ns", required=True)
p.add_argument("--en", required=True)
p.add_argument("--old", required=True)
p.add_argument("--new", required=True)
p.add_argument("--apply", action="store_true")
args = p.parse_args()

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
for label in args.labels:
    rows = db.execute(
        """SELECT t.id, t.text, t.status, s.key, s.src_text FROM translations t JOIN strings s ON s.id = t.string_id
           WHERE t.locale = 'ja_jp' AND t.model = :label AND s.ns = :ns AND t.status IN ('ok', 'same')
             AND t.id = (SELECT MAX(u.id) FROM translations u
                         WHERE u.string_id = t.string_id AND u.locale = t.locale AND u.model = t.model)
           ORDER BY t.id""", {"label": label, "ns": args.ns}).fetchall()
    done = same = failed = 0
    for r in rows:
        if args.old not in r["text"] or args.en.lower() not in r["src_text"].lower():
            continue
        text = r["text"].replace(args.old, args.new)
        errors, _ = markup.check(r["src_text"], text)
        if errors:
            failed += 1
            print(f"  書き換えない（検査を通らない）: {r['key']}: {'; '.join(errors)}")
            continue
        status = "same" if text == r["src_text"] else "ok"
        done += 1
        same += status == "same"
        print(f"  {r['key'][-60:]}: {text[:70]!r}" + ("  ← 英語のまま" if status == "same" else ""))
        if args.apply:
            db.execute("UPDATE translations SET text = ?, status = ? WHERE id = ?", (text, status, r["id"]))
    db.commit()
    print(f"{label}: {'書き換えた' if args.apply else '書き換える'}訳 {done} 個（うち英語のままになるもの {same} 個）、"
          f"検査を通らず書き換えないもの {failed} 個")
