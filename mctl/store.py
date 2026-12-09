"""保存（SQLite の 1 ファイル）。

訳の単位は (名前空間, キー, 原文のハッシュ)。1 つの原文に、モデルや回ごとの訳の候補をいくつも持てる。
"""
import hashlib
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, sha1 TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS strings(
    id INTEGER PRIMARY KEY, ns TEXT NOT NULL, key TEXT NOT NULL, src_hash TEXT NOT NULL,
    src_text TEXT NOT NULL, kind TEXT NOT NULL, skip TEXT,
    UNIQUE(ns, key, src_hash));
CREATE TABLE IF NOT EXISTS string_sources(
    source_id INTEGER NOT NULL, string_id INTEGER NOT NULL, seq INTEGER NOT NULL,
    PRIMARY KEY(source_id, string_id));
-- 原文から、それが入っている取り込み元を引く（配る訳を選ぶ時に使う。Rust の版はこれが無いと起動しない）
CREATE INDEX IF NOT EXISTS string_sources_string ON string_sources(string_id, source_id);
-- MOD 自身が持っている訳（人の訳として扱う）
CREATE TABLE IF NOT EXISTS existing(
    key TEXT NOT NULL, locale TEXT NOT NULL, text TEXT NOT NULL, source_id INTEGER NOT NULL,
    PRIMARY KEY(key, locale, source_id));
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY, started TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL,
    glossary_ver TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS calls(
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, served_model TEXT, n_strings INTEGER,
    src_chars INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read INTEGER, cache_write INTEGER,
    stop_reason TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS translations(
    id INTEGER PRIMARY KEY, string_id INTEGER NOT NULL, locale TEXT NOT NULL, text TEXT NOT NULL,
    origin TEXT NOT NULL, model TEXT, served_model TEXT, run_id INTEGER, status TEXT NOT NULL, problems TEXT,
    created TEXT NOT NULL DEFAULT (datetime('now')));
CREATE INDEX IF NOT EXISTS translations_string ON translations(string_id, locale);
-- クエスト（とそのタスク）が扱っている MOD。クエストの定義の、タスクのアイテム ID から取る
CREATE TABLE IF NOT EXISTS quest_mods(
    obj_id TEXT NOT NULL, ns TEXT NOT NULL, PRIMARY KEY(obj_id, ns));
-- MOD の「親」: その MOD が無いと動かない MOD（mods.toml の required の依存先）。アドオンの名前を親の訳にそろえるのに使う
CREATE TABLE IF NOT EXISTS mod_parents(
    ns TEXT NOT NULL, parent TEXT NOT NULL, PRIMARY KEY(ns, parent));
-- 名前を付けた原文の集まり（読み比べ用の見本など）
CREATE TABLE IF NOT EXISTS sets(
    name TEXT NOT NULL, string_id INTEGER NOT NULL, grp TEXT, pos INTEGER NOT NULL,
    PRIMARY KEY(name, string_id));
-- 訳の依頼の列（API の /v1/request）。1 行 = 1 つの jar と言語。
-- state: queued（待っている）・working（ワーカーが処理中）・done（訳した）・unavailable（jar が無い、または取らない）・
--        failed（処理が失敗した）。hits は頼まれた回数、tries はその jar に限った取得の失敗の回数
CREATE TABLE IF NOT EXISTS requests(
    id INTEGER PRIMARY KEY, jar_sha1 TEXT NOT NULL, locale TEXT NOT NULL, state TEXT NOT NULL,
    hits INTEGER NOT NULL DEFAULT 1, note TEXT, tries INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT (datetime('now')), updated TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(jar_sha1, locale));
CREATE INDEX IF NOT EXISTS requests_state ON requests(state, id);
"""


def source_hash(text: str) -> str:
    """原文のハッシュ。

    lang の JSON（またはクエストの SNBT）を読んで得た文字列そのものを、前後の空白も削らずに
    UTF-8 にして SHA-256 を取り、16 進の小文字で表す。クライアントの MOD も同じ計算をする。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def connect(path: str, shared: bool = False) -> sqlite3.Connection:
    """DB を開く。shared を付けると、API のサーバーとワーカーが同時に使える設定にする
    （WAL にして、ほかの接続が書いている間は待つ）。接続はスレッドごとに 1 つ開く。"""
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    if shared:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    if "tries" not in {r["name"] for r in db.execute("PRAGMA table_info(requests)")}:  # 前の形の DB
        try:
            db.execute("ALTER TABLE requests ADD COLUMN tries INTEGER NOT NULL DEFAULT 0")
            db.commit()
        except sqlite3.OperationalError:  # 同時に開いたほかの接続が先に足した
            pass
    return db


# 訳が要る原文: 飛ばす印が無く、人の訳（MOD 自身の ja_jp）が無いか、人の訳が英語のまま。
# 人の訳は「その原文が入っている jar が持っている訳」だけを見る。同じ MOD の新しいバージョンが日本語を持っていても、
# 古いバージョンの jar には無いので、古い jar の原文には訳が要る（キーだけで見ると、新しいバージョンを取り込んだ時に
# 古いバージョンの訳が配られなくなる）。


def needs_in(source):
    """その取り込み元（jar）で訳が要る原文の条件。source は取り込み元の id を表す SQL の式（`x.source_id`・`:source`）。
    束（jar ごと）と、「そろっていない単位」に使う。"""
    return f"""
    s.skip IS NULL AND NOT EXISTS (
        SELECT 1 FROM existing e
        WHERE e.key = s.key AND e.locale = :locale AND e.source_id = {source} AND e.text <> s.src_text)
"""


# 取り込み元を決めずに見る時: その原文が入っている取り込み元のどれか 1 つで訳が要れば、訳が要る。
# 取り込み元の無い原文（用語）は、どの jar の訳でも、同じキーの訳があれば訳不要
NEEDS_SQL = """
    s.skip IS NULL AND CASE WHEN EXISTS (SELECT 1 FROM string_sources x0 WHERE x0.string_id = s.id)
        THEN EXISTS (
            SELECT 1 FROM string_sources x0 WHERE x0.string_id = s.id AND NOT EXISTS (
                SELECT 1 FROM existing e
                WHERE e.key = s.key AND e.locale = :locale AND e.source_id = x0.source_id AND e.text <> s.src_text))
        ELSE NOT EXISTS (
            SELECT 1 FROM existing e
            WHERE e.key = s.key AND e.locale = :locale AND e.text <> s.src_text) END
"""


def save_judged(db, run_id, label, locale, batch, judged, served_model, missing=None):
    """検査の済んだ訳（`llm.judge` の結果）を保存する。返すのは状態ごとの数（"direct" は LLM を呼ばずに決まった数）。

    judged に無い原文は、missing が None なら何も残さない（まだ試していない扱い）。
    missing に理由を渡すと、その理由で「失敗」として残す（試した回数に数える）。
    """
    import json
    tally = {"ok": 0, "same": 0, "rejected": 0, "failed": 0, "direct": 0}
    for row in batch:
        if row["id"] in judged:
            ja, status, problems = judged[row["id"]]
        elif missing is not None:
            ja, status, problems = "", "failed", [missing]
        else:
            continue
        direct = problems == ["direct"]
        db.execute(
            """INSERT INTO translations(string_id, locale, text, origin, model, served_model, run_id,
                                        status, problems) VALUES (?,?,?,?,?,?,?,?,?)""",
            (row["id"], locale, ja, "glossary" if direct else "model", label, None if direct else served_model,
             run_id, status, json.dumps(problems, ensure_ascii=False)))
        tally[status] += 1
        tally["direct"] += direct
    return tally


def unfinished_namespaces(db, label, locale="ja_jp"):
    """label の訳がまだそろっていない名前空間の集まり。

    訳が要る原文のうち、label で検査を通った訳が無く、試した回数が 2 回より少ないものが 1 つでも残っていれば、
    その名前空間は「そろっていない」。label の訳が 1 つも無い名前空間もここに入る。
    """
    rows = db.execute(
        f"""SELECT DISTINCT s.ns FROM strings s
            WHERE s.kind IN ('lang', 'quest') AND {NEEDS_SQL}
              AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                              AND t.model = :label AND t.status IN ('ok', 'same'))
              AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                   AND t.model = :label) < 2""", {"locale": locale, "label": label})
    return {r["ns"] for r in rows}


def unfinished_units(db, label, locale="ja_jp"):
    """label の訳がまだそろっていない「単位」の集まり。単位は (取り込み元の id, 名前空間)。

    取り込み元は jar か、クエストのパック。そろっていないの決め方は `unfinished_namespaces` と同じで、
    見る範囲だけが違う（名前空間の全体ではなく、その取り込み元に入っている分だけ）。
    訳が要るかも、その取り込み元で見る（`needs_in`。その jar が自分の日本語を持っているキーは数えない）。
    同じ名前空間を持つ別の jar（MOD の別のバージョン・別のパックのクエスト）を取り込んでも、
    前にそろえた jar の訳はそのまま配れる。
    """
    rows = db.execute(
        f"""SELECT DISTINCT x.source_id, s.ns FROM strings s JOIN string_sources x ON x.string_id = s.id
            WHERE s.kind IN ('lang', 'quest') AND {needs_in('x.source_id')}
              AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                              AND t.model = :label AND t.status IN ('ok', 'same'))
              AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                   AND t.model = :label) < 2""", {"locale": locale, "label": label})
    return {(r[0], r[1]) for r in rows}
