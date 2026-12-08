"""原文を英語の文字列で探して、キー・人の訳・機械の訳を見る。

使い方（mc-translate フォルダーで）: python tools/find.py "Item Repairer" ["Solar Panel" ...]
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl.store import connect  # noqa: E402

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
for text in sys.argv[1:]:
    print(f"== {text}")
    for s in db.execute("SELECT id, ns, key, skip FROM strings WHERE src_text = ? COLLATE NOCASE", (text,)):
        human = [r["text"] for r in db.execute("SELECT text FROM existing WHERE key = ?", (s["key"],))]
        machine = [f"{r['model']}:{r['status']}:{r['text']}" for r in db.execute(
            "SELECT model, status, text FROM translations WHERE string_id = ?", (s["id"],))]
        print(f"  {s['ns']} / {s['key']}  人: {human}  機械: {machine}")
