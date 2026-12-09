"""配る物を作る所。jar ごとの束（`/v1/bundle`）と、原文ごとに訳を引く答え（`/v1/lookup`）。

訳の選び方はリソースパックと同じ（`export.served`）: 検査を通った訳だけを、ラベルの優先の順で選ぶ。
"""
import hashlib
import json

from . import export
from .store import needs_in

FORMAT = 1


def source_of(db, sha1):
    """その SHA1 の jar を取り込んであれば、その行（id・name）。無ければ None。"""
    return db.execute("SELECT id, name FROM sources WHERE kind = 'jar' AND sha1 = ?", (sha1,)).fetchone()


def counts(db, source_id, labels, locale):
    """その jar の、訳が要る原文の数え上げ。返すのは (訳が要る数, 片付いた数)。

    片付いた = 配る訳がある、または「英語のままが正しい」と答えが出ている（配る物には入れない）。
    """
    marks = ",".join("?" * len(labels))
    row = db.execute(
        f"""SELECT COUNT(*) AS total,
                   SUM(EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = ?
                               AND t.status IN ('ok', 'same') AND t.model IN ({marks}))) AS done
            FROM strings s JOIN string_sources x ON x.string_id = s.id AND x.source_id = ?
            WHERE s.kind = 'lang' AND {needs_in('x.source_id').replace(':locale', '?')}""",
        (locale, *labels, source_id, locale)).fetchone()
    return row["total"], row["done"] or 0


def pending_count(db, source_id, labels, locale):
    """その jar の訳が要る原文のうち、まだ片付いていない数。"""
    total, done = counts(db, source_id, labels, locale)
    return total - done


def build(db, sha1, labels, locale="ja_jp", whole=()):
    """その jar の束。jar を取り込んでいなければ None。

    中身: 名前空間 → キー → {"h": 原文のハッシュ, "t": 訳}。クライアントは手元の英語のハッシュが同じ時だけ当てる。
    version は中身から作る（訳が増える・替わると変わる）。complete は片付いた割合（0〜1）。
    """
    source = source_of(db, sha1)
    if source is None:
        return None
    best = export.served_where(
        db, labels, locale, whole,
        "s.kind = 'lang' AND s.id IN (SELECT string_id FROM string_sources WHERE source_id = :source)",
        {"source": source["id"]}, needs_in(":source"))
    entries = {}
    for (ns, key), r in sorted(best.items()):
        entries.setdefault(ns, {})[key] = {"h": r["src_hash"], "t": r["text"]}
    total, done = counts(db, source["id"], labels, locale)
    body = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "format": FORMAT, "locale": locale, "jar": sha1,
        "version": hashlib.sha1(body.encode("utf-8")).hexdigest()[:16],
        "total": total, "done": done, "complete": round(done / total, 4) if total else 1.0,
        "entries": entries,
    }


def lookup(db, items, labels, locale="ja_jp", whole=()):
    """(名前空間, キー, 原文のハッシュ) の一覧で訳を引く。返すのは、訳があったものの一覧。

    クエストと、jar で引けなかった MOD の文に使う。原文のハッシュが合うものだけを返す。
    """
    ids = []
    for start in range(0, len(items), 300):
        part = items[start:start + 300]
        cond = " OR ".join("(s.ns = ? AND s.key = ? AND s.src_hash = ?)" for _ in part)
        flat = [v for it in part for v in (it["ns"], it["key"], it["h"])]
        ids += [r["id"] for r in db.execute(f"SELECT s.id FROM strings s WHERE {cond}", flat)]
    if not ids:
        return []
    # 訳を選ぶのは 1 回にまとめる（選ぶたびに「そろっていない MOD」を調べるので、分けると遅い）
    best = export.served_where(db, labels, locale, whole, "s.id IN (%s)" % ",".join(str(int(i)) for i in ids), {})
    return [{"ns": ns, "key": key, "h": r["src_hash"], "t": r["text"]} for (ns, key), r in best.items()]
