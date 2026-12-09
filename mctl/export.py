"""書き出し。リソースパックと、モデルの読み比べの表。"""
import html
import json
import os
import zipfile

from .llm import cost_usd
from .store import NEEDS_SQL, unfinished_namespaces, unfinished_units

PACK_FORMAT = 34  # Minecraft 1.21.1 のリソースパックの番号（クライアントの jar の version.json で確かめた）


def served(db, models, locale="ja_jp", whole=()):
    """配る訳を選ぶ。返すのは (名前空間, キー) → 行（id・ns・key・src_text・text・model）。

    models は、先に書いたラベルの訳を優先する。
    whole に入れたラベルは MOD 単位で切り替える: その MOD の訳が全部そろうまでは、その MOD に使わない
    （名前を訳し直した MOD で、訳し直す前の文と名前が食い違わないようにするため）。
    「MOD」の単位は、取り込み元（jar・クエストのパック）ごとの名前空間（`store.unfinished_units`）。
    原文がいくつかの取り込み元に入っている時は、そのどれか 1 つでそろっていれば使う
    （MOD の新しいバージョンに原文が増えても、前のバージョンでそろえた訳は配り続ける）。
    """
    return served_where(db, models, locale, whole, "s.kind = 'lang'", {})


def served_where(db, models, locale, whole, where, params, needs=NEEDS_SQL):
    """`served` と同じ選び方で、where（`strings s` への条件）に当たる原文だけを見る。
    API の束（jar ごと）と、訳を引く呼び出しが使う。needs は「訳が要る」の条件（束は、その jar で見る `store.needs_in`）。"""
    order = {m: i for i, m in enumerate(models)}
    units = {m: unfinished_units(db, m, locale) for m in whole}
    rows = db.execute(
        f"""SELECT s.id, s.ns, s.key, s.src_text, s.src_hash, t.text, t.model FROM strings s
            JOIN translations t ON t.string_id = s.id AND t.locale = :locale AND t.status = 'ok'
            WHERE {where} AND {needs} ORDER BY t.id""",
        {**params, "locale": locale}).fetchall()
    homes, namespaces = {}, {}
    if any(r["model"] in units for r in rows):
        # 原文 → それが入っている取り込み元
        for x in db.execute(
                f"""SELECT x.string_id, x.source_id FROM string_sources x JOIN strings s ON s.id = x.string_id
                    WHERE {where}""", params):
            homes.setdefault(x[0], []).append(x[1])
        # 取り込み元の無い原文（用語など）は、名前空間の全体で見る
        namespaces = {m: unfinished_namespaces(db, m, locale) for m in whole}

    def held(r):
        """MOD 単位で切り替えるラベルの訳で、その MOD がまだそろっていない。"""
        unit = units.get(r["model"])
        if unit is None:
            return False
        sources = homes.get(r["id"])
        if not sources:
            return r["ns"] in namespaces[r["model"]]
        return all((source, r["ns"]) in unit for source in sources)

    best = {}
    for r in rows:
        if r["model"] not in order or held(r):
            continue
        cur = best.get((r["ns"], r["key"]))
        if cur is None or order[r["model"]] <= order[cur["model"]]:
            best[(r["ns"], r["key"])] = r
    return best


def write_pack(db, out_path, models, locale="ja_jp", whole=(), only_ns=None):
    """足りないキーの訳だけを入れたリソースパックを作る。訳の選び方は `served`。
    only_ns を渡すと、その名前空間（MOD）だけを入れる。"""
    best = served(db, models, locale, whole)
    by_ns = {}
    for (ns, key), r in best.items():
        if only_ns is None or ns in only_ns:
            by_ns.setdefault(ns, {})[key] = r["text"]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pack.mcmeta", json.dumps(
            {"pack": {"pack_format": PACK_FORMAT, "description": "機械翻訳の日本語（試作）"}},
            ensure_ascii=False, indent=2))
        for ns, table in sorted(by_ns.items()):
            zf.writestr(f"assets/{ns}/lang/{locale}.json",
                        json.dumps(dict(sorted(table.items())), ensure_ascii=False, indent=2))
    return {ns: len(t) for ns, t in by_ns.items()}


def cost_rows(db):
    """モデルごとの、使った量と費用。"""
    rows = db.execute(
        """SELECT r.model, r.effort, COUNT(c.id) AS calls, SUM(c.n_strings) AS n_strings,
                  SUM(c.src_chars) AS src_chars, SUM(c.input_tokens) AS input_tokens,
                  SUM(c.output_tokens) AS output_tokens, SUM(c.cache_read) AS cache_read,
                  SUM(c.cache_write) AS cache_write,
                  SUM(CASE WHEN c.served_model <> r.model THEN 1 ELSE 0 END) AS other_model,
                  SUM(CASE WHEN c.error IS NOT NULL THEN 1 ELSE 0 END) AS errors
           FROM runs r JOIN calls c ON c.run_id = r.id GROUP BY r.model, r.effort""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["cost"] = cost_usd(r["model"], r["input_tokens"] or 0, r["output_tokens"] or 0,
                             r["cache_read"] or 0, r["cache_write"] or 0)
        out.append(d)
    return out


def write_compare(db, set_name, out_path, locale="ja_jp", only=None):
    """見本の原文について、人の訳と各モデルの訳を横に並べた HTML を作る。only を渡すと、その列だけをその順に並べる。"""
    strings = db.execute(
        """SELECT s.id, s.ns, s.key, s.src_text, x.grp,
                  (SELECT e.text FROM existing e WHERE e.key = s.key AND e.locale = ? AND e.text <> s.src_text
                   LIMIT 1) AS human
           FROM sets x JOIN strings s ON s.id = x.string_id WHERE x.name = ? ORDER BY x.pos""",
        (locale, set_name)).fetchall()
    models = [r["model"] for r in db.execute(
        """SELECT DISTINCT t.model FROM translations t JOIN sets x ON x.string_id = t.string_id
           WHERE x.name = ? AND t.locale = ? ORDER BY t.model""", (set_name, locale))]
    if only:
        models = [m for m in only if m in models]
    latest = {}
    for t in db.execute(
            """SELECT t.string_id, t.model, t.served_model, t.text, t.status, t.problems FROM translations t
               JOIN sets x ON x.string_id = t.string_id WHERE x.name = ? AND t.locale = ? ORDER BY t.id""",
            (set_name, locale)):
        latest[(t["string_id"], t["model"])] = t

    e = html.escape
    parts = ["<!doctype html><meta charset='utf-8'><title>訳の読み比べ</title>",
             "<style>body{font-family:sans-serif;margin:16px}table{border-collapse:collapse;width:100%}"
             "td,th{border:1px solid #bbb;padding:4px 6px;vertical-align:top;font-size:13px;white-space:pre-wrap}"
             "th{background:#eee;position:sticky;top:0}.key{color:#666;font-size:11px;word-break:break-all}"
             ".rejected,.failed{background:#fdd}.same{background:#eef}.prob{color:#a00;font-size:11px}"
             "tr.grp td{background:#333;color:#fff;font-weight:bold}</style>",
             f"<h1>訳の読み比べ（{e(set_name)}）</h1>"]
    costs = cost_rows(db)
    if costs:
        parts.append("<table><tr><th>モデル</th><th>effort</th><th>呼び出し</th><th>原文の数</th><th>原文の文字数</th>"
                     "<th>入力トークン</th><th>出力トークン</th><th>費用（ドル）</th><th>100 万文字あたり</th>"
                     "<th>別のモデルが答えた回</th><th>失敗</th></tr>")
        for c in costs:
            per = (c["cost"] / c["src_chars"] * 1e6) if c["cost"] is not None and c["src_chars"] else None
            parts.append("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in (
                c["model"], c["effort"], c["calls"], c["n_strings"], c["src_chars"], c["input_tokens"],
                c["output_tokens"], "-" if c["cost"] is None else f"{c['cost']:.4f}",
                "-" if per is None else f"{per:.2f}", c["other_model"], c["errors"])) + "</tr>")
        parts.append("</table><p>費用は、この見本を訳した時の実際の使用量から計算したもの。</p>")
    head = "<th>キー / 英語</th><th>MOD 自身の訳（人）</th>" + "".join(f"<th>{e(m)}</th>" for m in models)
    parts.append(f"<table><tr>{head}</tr>")
    grp = None
    for s in strings:
        if s["grp"] != grp:
            grp = s["grp"]
            parts.append(f"<tr class='grp'><td colspan='{2 + len(models)}'>{e(grp or '')}</td></tr>")
        cells = [f"<td><div class='key'>{e(s['ns'])} / {e(s['key'])}</div>{e(s['src_text'])}</td>",
                 f"<td>{e(s['human'] or '')}</td>"]
        for m in models:
            t = latest.get((s["id"], m))
            if t is None:
                cells.append("<td></td>")
                continue
            problems = json.loads(t["problems"] or "[]")
            if t["served_model"] and t["served_model"] != m:
                problems.insert(0, f"答えたのは {t['served_model']}")
            prob = f"<div class='prob'>{e('; '.join(problems))}</div>" if problems else ""
            cells.append(f"<td class='{e(t['status'])}'>{e(t['text'])}{prob}</td>")
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</table>")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    open(out_path, "w", encoding="utf-8").write("\n".join(parts))
    return len(strings), models
