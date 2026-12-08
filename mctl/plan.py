"""何を、どの順で訳すかを決める所。その場の翻訳（`mctl translate`）と、Claude Code での訳し直し（`retranslate.py`）で共通。

順番は「物の名前 → 記号に囲まれた語句 → 本体」。先に訳したものを、後の文の下ごしらえに使う。
"""
from . import ingest, prep
from .glossary import name_like
from .store import NEEDS_SQL, source_hash

LOCALE = "ja_jp"


def labels(model, label=None, names_model=None):
    """訳を記録する時の名前。返すのは (本体の名前, 物の名前と語句の名前, 用語集に使ってよい名前のリスト)。

    - 本体: --label を付けるとその名前。モデルが違う何回かの実行を 1 つの列にまとめられる
      （nano で訳して、検査に落ちた分を mini thinking で訳す、など）
    - 物の名前と語句: --names-model を付けた時はそのモデルの名前、付けなければ本体と同じ。
      こうすると、別の実行でそのモデルが訳した名前と語句をそのまま使い回せる
    - 用語集に使う機械の訳は、この 2 つの名前のものだけ（名前を訳すモデルの訳を優先する）
    """
    label = label or model
    names_label = names_model or label
    return label, names_label, list(dict.fromkeys([names_label, label]))


PENDING_SQL = """
    NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                AND t.model = :model AND t.status IN ('ok', 'same'))
    AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
         AND t.model = :model) < 2
"""


def _scope_rows(db, set_name, ns, extra="1", params=None):
    """対象の原文を、訳す順（名前空間ごとに、名前を先・文章を後。クエストはファイルの順のまま）に並べて返す。"""
    params = dict(params or {}, locale=LOCALE)
    if set_name:
        scope = "s.id IN (SELECT string_id FROM sets WHERE name = :set) AND s.skip IS NULL"
        params["set"] = set_name
    else:
        scope = NEEDS_SQL
        if ns:
            scope += " AND s.ns = :ns"
            params["ns"] = ns
    sql = f"""SELECT s.id, s.ns, s.key, s.src_text, s.kind
              FROM strings s JOIN string_sources x ON x.string_id = s.id
              WHERE {scope} AND {extra}
              GROUP BY s.id ORDER BY s.ns, MIN(x.source_id), MIN(x.seq)"""
    rows = [dict(r) for r in db.execute(sql, params)]
    for r in rows:
        r["is_name"] = r["kind"] == "lang" and name_like(r["key"], r["src_text"])
    rows.sort(key=lambda r: (r["ns"], not r["is_name"]))
    return rows


def pending(db, label, set_name=None, ns=None, limit=None, first=None, done_labels=()):
    """まだ label の訳で検査を通ったものが無く、試した回数が 2 回より少ない原文。

    set_name を渡すとその見本だけ、ns を渡すとその名前空間の訳が要る分だけ。
    - limit: 残っているものの先頭から limit 個（動かすたびに次の limit 個に進む）
    - first: 対象の先頭から first 個だけを対象にする（訳し終わった分も数えるので、何度動かしても同じ first 個）
    - done_labels: ここに書いたラベルで検査を通った訳がある原文は外す（その場の翻訳で、Claude が訳した原文を
      Sarashina でもう一度訳さないために使う）
    """
    extra, params = PENDING_SQL, {"model": label}
    for i, other in enumerate(done_labels):
        extra += f""" AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                                      AND t.model = :done{i} AND t.status IN ('ok', 'same'))"""
        params[f"done{i}"] = other
    rows = _scope_rows(db, set_name, ns, extra, params)
    if first:
        keep = {r["id"] for r in _scope_rows(db, set_name, ns)[:first]}
        rows = [r for r in rows if r["id"] in keep]
    return rows[:limit] if limit else rows


def needed_names(db, glossary, rows, model):
    """rows の文に出てくる物の名前のうち、まだ日本語が無いもの（rows に入っているものは除く）。"""
    quest = any(r["ns"] == ingest.QUEST_NS for r in rows)
    cands = glossary.untranslated_names(db, None if quest else sorted({r["ns"] for r in rows}), model)
    own = {r["id"] for r in rows}
    found = {}
    for r in rows:
        for chunk, _ in prep.split_breaks(r["src_text"]):
            for _, _, cand in prep.find_terms(prep.mask(chunk).core, cands):
                if cand["id"] not in own and (r["ns"] == ingest.QUEST_NS or cand["ns"] == r["ns"]):
                    found[cand["id"]] = dict(cand, is_name=True)
    return sorted(found.values(), key=lambda c: (c["ns"], c["id"]))


def own_names(db, rows, names_label):
    """rows の中の物の名前のうち、names_label の訳がまだ無いもの。

    名前を訳すモデルが本体と違う時は、本体に入っている物の名前もそのモデルで先に訳す。こうしないと、
    文の中の名前（名前を訳すモデルの訳）と、名前そのものの訳（本体のモデルの訳）が食い違う。
    """
    out = []
    for r in rows:
        if not r["is_name"]:
            continue
        state = db.execute(
            """SELECT COUNT(*) AS tried, SUM(status IN ('ok', 'same')) AS passed FROM translations
               WHERE string_id = ? AND locale = ? AND model = ?""", (r["id"], LOCALE, names_label)).fetchone()
        if not state["passed"] and state["tried"] < 2:
            out.append(r)
    return out


def needed_terms(db, glossary, rows, term_models, label, create=True, skip=()):
    """rows の文で記号に囲まれている語句（`prep.wrapped_spans`）のうち、label の訳がまだ無いもの。

    語句は原文と同じ表（kind = 'term'、キーは `mctl.term.<名前>`）に入れる。名前空間ごとに 1 つの訳を持ち、
    大文字と小文字、単数と複数は同じ語句として扱う。意味の手がかりに、最初に出てきた文を一緒に渡す。
    その文が扱っている MOD 自身の訳で決まる語句（`Glossary.human_wrapped`）は、訳さない。
    skip は `Glossary.term_lookup` に渡す（使わない訳）。
    """
    found, dicts = {}, {}
    for r in rows:
        ns = r["ns"]
        if ns not in dicts:
            dicts[ns] = glossary.term_lookup(db, ns, term_models, skip=skip)
        human = glossary.human_for(db, ns, r["key"])
        for chunk, _ in prep.split_breaks(r["src_text"]):
            masked = prep.mask(chunk)
            sent, _ = prep.apply_terms(masked.core, dicts[ns](r))
            for _, _, text in prep.wrapped_spans(sent, masked):
                if prep.term_key(text) in human:
                    continue
                # MOD の名前は訳さない（英語のまま残してあるので、ここで語句として拾わない）
                if prep.term_key(text) in glossary.mod_name_keys(db, ns):
                    continue
                name = (ns, prep.term_key(text))
                # 単数形（短い方）が出てきたら、そちらを訳す
                if name not in found or len(text) < len(found[name][0]):
                    context = found[name][1] if name in found else prep.context_of(masked, text)
                    found[name] = (text, context)
    out = []
    for (ns, name), (text, context) in sorted(found.items()):
        key = prep.TERM_KEY_PREFIX + name
        state = db.execute(
            """SELECT COUNT(*) AS tried, SUM(t.status IN ('ok', 'same')) AS passed
               FROM strings s JOIN translations t ON t.string_id = s.id AND t.locale = ? AND t.model = ?
               WHERE s.kind = 'term' AND s.ns = ? AND s.key = ?""", (LOCALE, label, ns, key)).fetchone()
        if state["passed"] or state["tried"] >= 2:
            continue
        row = db.execute("SELECT id, src_text FROM strings WHERE kind = 'term' AND ns = ? AND key = ? ORDER BY id",
                         (ns, key)).fetchone()
        if row is None and not create:  # --dry-run の時は表に何も足さない
            string_id = None
        elif row is None:
            string_id = db.execute(
                "INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES (?,?,?,?,'term')",
                (ns, key, source_hash(text), text)).lastrowid
        else:
            string_id, text = row["id"], row["src_text"]
        out.append({"id": string_id, "ns": ns, "key": key, "src_text": text, "kind": "term", "is_name": True,
                    "context": context})
    db.commit()
    return out


def holdout_ids(db, rows):
    """rows のうち、MOD 自身の訳がある原文（人の訳と比べるためのもの）。"""
    ids = {r["id"] for r in rows}
    return {r["id"] for r in db.execute(
        """SELECT s.id FROM strings s JOIN existing e ON e.key = s.key AND e.locale = ?
           WHERE e.text <> s.src_text""", (LOCALE,)) if r["id"] in ids}
