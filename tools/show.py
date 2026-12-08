"""貯めた訳を見るための小さなツール。

使い方（mc-translate フォルダーで）:
    python tools/show.py list [モデル]       訳を、原文・状態・問題と一緒に並べる
    python tools/show.py summary             モデルと見本のグループごとの、状態の数
    python tools/show.py reset <モデル>      そのモデルの訳と呼び出しの記録を消す（やり直す時）
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl.store import connect  # noqa: E402

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
arg = sys.argv[2] if len(sys.argv) > 2 else None

if cmd == "list":
    width = int(sys.argv[3]) if len(sys.argv) > 3 else 160
    sql = """SELECT t.model, t.status, t.problems, s.src_text, t.text, x.grp FROM translations t
             JOIN strings s ON s.id = t.string_id LEFT JOIN sets x ON x.string_id = s.id AND x.name = 'pilot'
             WHERE (:m IS NULL OR t.model = :m) ORDER BY t.model, x.pos, t.id"""
    grp = None
    for r in db.execute(sql, {"m": arg}):
        if r["grp"] != grp:
            grp = r["grp"]
            print(f"\n=== {grp}")
        print(f"[{r['status']}] {r['problems'] if r['problems'] != '[]' else ''}")
        print("  EN " + r["src_text"][:width].replace("\n", "⏎"))
        print("  JA " + r["text"][:width].replace("\n", "⏎"))
elif cmd == "summary":
    sql = """SELECT t.model, x.grp, t.status, COUNT(*) AS n FROM translations t
             LEFT JOIN sets x ON x.string_id = t.string_id AND x.name = 'pilot'
             WHERE t.id IN (SELECT MAX(id) FROM translations GROUP BY string_id, model)
             GROUP BY t.model, x.grp, t.status ORDER BY t.model, MIN(x.pos), t.status"""
    table = {}
    for r in db.execute(sql):
        table.setdefault((r["model"], r["grp"]), {})[r["status"]] = r["n"]
    for (model, grp), counts in table.items():
        print(f"{model:<30}{(grp or ''):<40}" + "  ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    print()
    for r in db.execute("""SELECT r.model, COUNT(c.id) AS calls, SUM(c.input_tokens) AS i, SUM(c.output_tokens) AS o,
                           SUM(CASE WHEN c.error IS NOT NULL THEN 1 ELSE 0 END) AS errors
                           FROM runs r JOIN calls c ON c.run_id = r.id GROUP BY r.model"""):
        print(f"{r['model']:<30}呼び出し {r['calls']} 回、入力 {r['i']}・出力 {r['o']} トークン、失敗 {r['errors']} 回")
elif cmd == "rejudge":
    # 今の検査のルールで、貯めた訳を判定し直す（API は呼ばない）
    import json
    from mctl import markup
    changed = 0
    rows = db.execute("""SELECT t.id, t.text, t.status, s.src_text FROM translations t
                         JOIN strings s ON s.id = t.string_id WHERE t.status <> 'failed'""").fetchall()
    for r in rows:
        ja = markup.repair(r["src_text"], r["text"])
        errors, warnings = markup.check(r["src_text"], ja)
        status = "rejected" if errors else ("same" if "same_as_source" in warnings else "ok")
        if status != r["status"] or ja != r["text"]:
            changed += 1
        db.execute("UPDATE translations SET text = ?, status = ?, problems = ? WHERE id = ?",
                   (ja, status, json.dumps(errors + warnings, ensure_ascii=False), r["id"]))
    db.commit()
    print(f"{len(rows)} 個を判定し直した。変わったのは {changed} 個")
elif cmd == "subset" and arg:
    # 見本 pilot から、何個かに 1 個ずつ取った小さい見本を作る（1 回に 1 文しか訳せない API を試す時用）
    step = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    db.execute("DELETE FROM sets WHERE name = ?", (arg,))
    db.execute("""INSERT INTO sets(name, string_id, grp, pos)
                  SELECT ?, string_id, grp, pos FROM sets WHERE name = 'pilot' AND pos % ? = 0""", (arg, step))
    db.commit()
    print(f"{arg}: {db.execute('SELECT COUNT(*) FROM sets WHERE name = ?', (arg,)).fetchone()[0]} 個")
elif cmd == "reset" and arg:
    runs = [r["id"] for r in db.execute("SELECT id FROM runs WHERE model = ?", (arg,))]
    db.execute("DELETE FROM translations WHERE model = ?", (arg,))
    for run_id in runs:
        db.execute("DELETE FROM calls WHERE run_id = ?", (run_id,))
        db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
    db.commit()
    print(f"{arg}: {len(runs)} 回分の記録を消した")
else:
    print(__doc__)
