"""用語集（物の名前・囲まれた語句）が変わった時に、見本（pilot）か MOD のうち今の用語集と合わなくなった訳だけを、別の名前に移す。

移した原文は、同じラベルで `mctl translate` を流すと訳し直される。今の用語集と合っている訳はそのまま残るので、
訳し直さない。何度動かしても、合っている訳は動かさない。比べる時は「ラベル」と「ラベル + 付け足し」の列を並べる。

「合わなくなった」と見なすのは、そのラベルの最新の訳（検査を通ったもの）が次のどれかに当たる時:
- LLM を呼ばずに訳が決まる原文（文の全体が用語集の名前）なのに、その訳と違う
- 今の下ごしらえで文に入れる日本語（物の名前・囲まれた語句）が、訳に入っていない
- そのラベルの機械の訳だけで下ごしらえした時にだけ入る日本語が、訳に残っている

今の下ごしらえは `mctl translate --label <ラベル> [--names-model <モデル>]` と同じ。

使い方（mc-translate フォルダーで）:
    python tools/setaside.py <ラベル> <付け足し。例: " (v3)"> [--ns <名前空間>] [--names-model <モデル>] [--dry-run]

--ns を付けるとその MOD の訳が要る原文が対象。付けなければ見本（pilot）。
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import llm, prep  # noqa: E402
from mctl.plan import _scope_rows, holdout_ids, labels  # noqa: E402
from mctl.glossary import Glossary  # noqa: E402
from mctl.store import connect  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("label")
p.add_argument("suffix")
p.add_argument("--names-model")
p.add_argument("--ns")
p.add_argument("--dry-run", action="store_true")
args = p.parse_args()

db = connect(os.path.join(ROOT, "data", "store.sqlite"))
glossary = Glossary(os.path.join(ROOT, "samples", "vanilla"))
if args.ns:
    rows = [dict(r, grp=args.ns) for r in _scope_rows(db, None, args.ns)]
else:
    rows = [dict(r) for r in db.execute(
        """SELECT s.id, s.ns, s.key, s.src_text, x.grp FROM sets x JOIN strings s ON s.id = x.string_id
           WHERE x.name = 'pilot' AND s.skip IS NULL ORDER BY x.pos""")]
held = holdout_ids(db, rows)
now_models = labels(None, args.label, args.names_model)[2]


def words(item):
    return list(dict.fromkeys(w for c in item.chunks for w in c.terms + c.wrapped))


changed, groups = [], {}
for r in rows:
    stored = db.execute("""SELECT text FROM translations WHERE string_id = ? AND model = ? AND status IN ('ok', 'same')
                           ORDER BY id DESC LIMIT 1""", (r["id"], args.label)).fetchone()
    if stored is None:
        continue
    ns = r["ns"]
    lookup = dict(glossary.term_dict(db, ns, now_models))
    # この原文自身（や、同じ英語・単数と複数だけが違う英語の原文）のこのラベルでの訳は、用語として引かない。
    # 引くと、名前の中に入る用語（親の MOD の名前など）が変わっても気付けない
    text = r["src_text"].lower()
    last = prep.WORD_RE.search(text[::-1])
    cut = len(text) - last.end() if last else len(text)
    for k in {text, text[:cut] + prep._singular(text[cut:])}:
        own = lookup.get(k)
        if own is not None and len(own) > 4 and own[4] == args.label:
            del lookup[k]
    now = llm.prepare([r], lookup, held, glossary.wrapped_lookup(db, ns, now_models), args.label)[0]
    if now.direct is not None:
        why = [] if stored["text"] == now.direct else [f"{stored['text']} → {now.direct}"]
    else:
        alone = llm.prepare([r], glossary.term_dict(db, ns, [args.label]), held,
                            glossary.wrapped_dict(db, ns, [args.label]))[0]
        missing = [w for w in words(now) if w not in stored["text"]]
        rest = stored["text"]
        for w in sorted(words(now), key=len, reverse=True):
            rest = rest.replace(w, " ")
        stale = [w for w in words(alone) if w not in words(now) and w in rest]
        why = (["入っていない: " + "、".join(missing)] if missing else []) + \
              (["残っている: " + "、".join(stale)] if stale else [])
    if why:
        changed.append(r["id"])
        groups[r["grp"]] = groups.get(r["grp"], 0) + 1
        print(f"  {r['key'][:55]}: {'／'.join(why)}")
print(f"{args.label}: {args.ns or '見本'} の {len(rows)} 個のうち、今の用語集と合わない訳は {len(changed)} 個")
for grp, n in groups.items():
    print(f"  {grp}: {n} 個")
if not args.dry_run:
    moved = 0
    for string_id in changed:
        moved += db.execute("UPDATE translations SET model = ? WHERE model = ? AND string_id = ?",
                            (args.label + args.suffix, args.label, string_id)).rowcount
    db.commit()
    print(f"{moved} 個の訳を「{args.label + args.suffix}」に移した")
