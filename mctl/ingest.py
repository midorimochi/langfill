"""原文の取り込み。jar の lang ファイルと、FTB Quests の lang ファイル。"""
import hashlib
import io
import json
import re
import zipfile

from . import snbt
from .store import source_hash

LANG_RE = re.compile(r"^assets/([^/]+)/lang/(en_us|ja_jp)\.json$", re.I)
HAS_LETTER = re.compile(r"[A-Za-z]{2,}")
QUEST_NS = "ftbquests"


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def skip_reason(text: str, quest: bool = False):
    """訳さない原文なら、その理由。訳すなら None。"""
    if not HAS_LETTER.search(text):
        return "no_letters"
    t = text.strip()
    if quest and (t.startswith("{image:") or t.startswith("{@")):
        return "directive"
    # JSON の文字の部品（[{"text":"…","color":"green"}, …]）。lang にもある。訳すと色の名前や区切りの
    # カンマまで日本語になって JSON として壊れるので、丸ごと訳さない
    if t[:1] in "{[" and t[-1:] in "}]":
        try:
            if isinstance(json.loads(t), (list, dict)):
                return "json_component"
        except ValueError:
            pass
    return None


def _source(db, kind, sha1, name):
    row = db.execute("SELECT id FROM sources WHERE sha1 = ?", (sha1,)).fetchone()
    if row:
        return row["id"], False
    cur = db.execute("INSERT INTO sources(kind, sha1, name) VALUES (?,?,?)", (kind, sha1, name))
    return cur.lastrowid, True


def _add_string(db, source_id, seq, ns, key, text, kind, quest=False):
    h = source_hash(text)
    db.execute(
        "INSERT OR IGNORE INTO strings(ns, key, src_hash, src_text, kind, skip) VALUES (?,?,?,?,?,?)",
        (ns, key, h, text, kind, skip_reason(text, quest)))
    sid = db.execute("SELECT id FROM strings WHERE ns=? AND key=? AND src_hash=?", (ns, key, h)).fetchone()["id"]
    db.execute("INSERT OR IGNORE INTO string_sources(source_id, string_id, seq) VALUES (?,?,?)",
               (source_id, sid, seq))


def _read_lang_json(data: bytes):
    text = data.decode("utf-8-sig", errors="replace")
    try:
        obj = json.loads(text, strict=False)
    except ValueError:
        obj = json.loads(re.sub(r"(?m)^\s*//.*$", "", text), strict=False)
    return {k: v for k, v in obj.items() if isinstance(v, str)} if isinstance(obj, dict) else {}


# 取り込む時の大きさの上限（展開した後の大きさ）。外から取ってきた jar を読むことがあるので、
# 大きすぎる物は読まずに飛ばす
MAX_LANG_BYTES = 16 * 1024 * 1024
MAX_INNER_JAR_BYTES = 128 * 1024 * 1024


def _walk_jar(zf, found, depth=0):
    for info in zf.infolist():
        name = info.filename
        m = LANG_RE.match(name)
        if m:
            if info.file_size > MAX_LANG_BYTES:
                continue
            try:
                found.append((m.group(1), m.group(2).lower(), _read_lang_json(zf.read(name))))
            except ValueError:
                pass
        elif depth < 2 and name.startswith("META-INF/jarjar/") and name.endswith(".jar"):
            if info.file_size > MAX_INNER_JAR_BYTES:
                continue
            try:
                with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                    _walk_jar(inner, found, depth + 1)
            except zipfile.BadZipFile:
                pass


def ingest_jar(db, path, name=None):
    """jar を取り込む。返すのは (英語のキーの数, 日本語のキーの数)。同じ jar は 2 回取り込まない。"""
    data = open(path, "rb").read()
    source_id, new = _source(db, "jar", _sha1(data), name or path.replace("\\", "/").rsplit("/", 1)[-1])
    if not new:
        return None
    found = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        _walk_jar(zf, found)
    n_en = n_ja = seq = 0
    for ns, lang, table in found:
        for key, text in table.items():
            if lang == "en_us":
                _add_string(db, source_id, seq, ns, key, text, "lang")
                seq += 1
                n_en += 1
            else:
                db.execute("INSERT OR REPLACE INTO existing(key, locale, text, source_id) VALUES (?,?,?,?)",
                           (key, "ja_jp", text, source_id))
                n_ja += 1
    db.commit()
    return n_en, n_ja


MODS_TOML_RE = re.compile(r"^META-INF/(?:neoforge\.)?mods\.toml$", re.I)
# 依存先のうち、MOD の「親」として数えないもの（ゲーム本体と MOD ローダー）
PLATFORM = {"minecraft", "neoforge", "forge"}


def mod_parents_of(toml_text):
    """mods.toml の中身から、modId → 親の MOD（required の依存先）の集まり。

    見るのは `[[dependencies.<modId>]]` の `type = "required"` と、古い書き方の `mandatory = true`。
    ゲーム本体と MOD ローダーは除く。ライブラリの MOD は除かない（区別する手がかりが無い）。
    """
    import tomllib
    try:
        data = tomllib.loads(toml_text)
    except tomllib.TOMLDecodeError:
        return {}
    out = {}
    deps = data.get("dependencies")
    for mod, entries in (deps.items() if isinstance(deps, dict) else []):
        for dep in entries if isinstance(entries, list) else []:
            if not isinstance(dep, dict) or not isinstance(dep.get("modId"), str):
                continue
            required = dep.get("type") == "required" if "type" in dep else dep.get("mandatory") is True
            parent = dep["modId"].lower()
            if required and parent not in PLATFORM and parent != mod.lower():
                out.setdefault(mod.lower(), set()).add(parent)
    return out


def _walk_tomls(zf, found, depth=0):
    for name in zf.namelist():
        if MODS_TOML_RE.match(name):
            found.append(zf.read(name).decode("utf-8-sig", errors="replace"))
        elif depth < 2 and name.startswith("META-INF/jarjar/") and name.endswith(".jar"):
            try:
                with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                    _walk_tomls(inner, found, depth + 1)
            except zipfile.BadZipFile:
                pass


def ingest_mod_parents(db, path):
    """jar の mods.toml から、MOD の親を取り込む。返すのは、親が分かった MOD の数。

    原文の取り込み（`ingest_jar`）とは別に、何度でも動かせる（取り込み済みの jar にも使う）。
    MOD の名前（modId）と lang の名前空間は同じものとして扱う。
    """
    tomls = []
    with zipfile.ZipFile(path) as zf:
        _walk_tomls(zf, tomls)
    count = 0
    for text in tomls:
        for mod, parents in mod_parents_of(text).items():
            db.executemany("INSERT OR IGNORE INTO mod_parents(ns, parent) VALUES (?,?)",
                           [(mod, p) for p in sorted(parents)])
            count += 1
    db.commit()
    return count


ITEM_ID_RE = re.compile(r"^([a-z0-9_.-]+):[a-z0-9_./-]+$")
QUEST_KEY_RE = re.compile(r"^[a-z_]+\.([0-9A-Fa-f]+)\.")


FILTER_ITEM_RE = re.compile(r"\b(?:item|item_tag)\(([a-z0-9_.-]+):")
# MOD の名前空間として数えないもの（バニラ、タグの共通の名前空間、フィルターの入れ物）
NOT_MODS = {None, "minecraft", "c", "neoforge", "forge", "ftbfiltersystem"}


def _item_namespaces(value):
    """タスクのアイテムの指定（"mod:名前" か {id: "mod:名前"}）から、名前空間の集まりを取る。

    FTB Filter System のフィルター（いくつかのアイテムのどれか、という指定）は、中に書かれたアイテムを見る。
    """
    found = set()
    if isinstance(value, dict):
        expr = (value.get("components") or {}).get("ftbfiltersystem:filter") \
            if isinstance(value.get("components"), dict) else None
        if isinstance(expr, str):
            found.update(FILTER_ITEM_RE.findall(expr))
        value = value.get("id")
    m = ITEM_ID_RE.match(value) if isinstance(value, str) else None
    if m:
        found.add(m.group(1))
    return found - NOT_MODS


def quest_mods_of(chapter):
    """章の定義（`snbt.parse` の結果）から、id → そのクエストが扱っている MOD の集まり。

    見るのは、タスクのアイテム ID の名前空間（minecraft は除く）。報酬は見ない（関係のないアイテムが多い）。
    クエストの id とタスクの id の両方に付ける（文章のキーが quest.<id>.… と task.<id>.… の 2 通りあるため）。
    """
    out = {}
    for quest in chapter.get("quests", []):
        tasks = [t for t in quest.get("tasks", []) if isinstance(t, dict)]
        mods = set().union(*[_item_namespaces(t.get("item")) for t in tasks]) if tasks else set()
        if not mods:
            continue
        for obj in [quest] + tasks:
            if isinstance(obj.get("id"), str):
                out[obj["id"].upper()] = mods
    return out


# 章の「主な MOD」と見なす割合。扱う MOD が分かるクエストのうち、これ以上の割合が扱っている MOD
CHAPTER_MOD_SHARE = 0.10


def chapter_mods_of(chapter):
    """章の定義から、id → その章の主な MOD の集まり。

    タスクにアイテムが無いクエスト（チェックを付けるだけの説明のクエストなど）は、`quest_mods_of` では
    扱う MOD が分からない。そういうクエストの文にも章の MOD の名前を当てられるように、章の主な MOD を
    章・クエスト・タスク・画像の id の全部に付ける。主な MOD は、扱う MOD が分かるクエストのうち
    `CHAPTER_MOD_SHARE` 以上が扱っているもの（何でも少しずつ出てくる章で、全部の MOD を拾わないため）。
    """
    quests = [q for q in chapter.get("quests", []) if isinstance(q, dict)]
    own = quest_mods_of(chapter)
    counts, known = {}, 0
    for quest in quests:
        mods = own.get(quest["id"].upper()) if isinstance(quest.get("id"), str) else None
        if mods:
            known += 1
            for mod in mods:
                counts[mod] = counts.get(mod, 0) + 1
    main = {mod for mod, n in counts.items() if n >= CHAPTER_MOD_SHARE * known}
    if not main:
        return {}
    objects = [chapter] + quests + [i for i in chapter.get("images", []) or [] if isinstance(i, dict)]
    for quest in quests:
        objects += [t for t in quest.get("tasks", []) if isinstance(t, dict)]
    return {obj["id"].upper(): main for obj in objects if isinstance(obj.get("id"), str)}


def ingest_quest_defs(db, path):
    """クエストの定義（`quests/chapters/` の章のファイル）を取り込む。返すのは、扱う MOD が分かったクエストとタスクの数。

    クエストごとの MOD（`quest_mods_of`）と、章の主な MOD（`chapter_mods_of`）の両方を入れる。
    """
    chapter = snbt.parse(open(path, encoding="utf-8-sig").read())
    mods = quest_mods_of(chapter)
    for found in (mods, chapter_mods_of(chapter)):
        for obj_id, namespaces in found.items():
            db.executemany("INSERT OR IGNORE INTO quest_mods(obj_id, ns) VALUES (?,?)",
                           [(obj_id, ns) for ns in sorted(namespaces)])
    db.commit()
    return len(mods)


def quest_object_id(key):
    """クエストの文章のキー（quest.<id>.title・task.<id>.title など）から、id を取る。無ければ None。"""
    m = QUEST_KEY_RE.match(key)
    return m.group(1).upper() if m else None


def ingest_quests(db, path, name=None):
    """FTB Quests の en_us.snbt を取り込む。リストの値は、1 つの要素を 1 つの原文にする（キーは `元のキー#番号`）。"""
    data = open(path, "rb").read()
    source_id, new = _source(db, "quests", _sha1(data), name or "ftbquests/en_us.snbt")
    if not new:
        return None
    table = snbt.parse_lang(data.decode("utf-8-sig"))
    seq = 0
    for key, value in table.items():
        if isinstance(value, list):
            for i, item in enumerate(value):
                _add_string(db, source_id, seq, QUEST_NS, f"{key}#{i}", item, "quest", quest=True)
                seq += 1
        else:
            _add_string(db, source_id, seq, QUEST_NS, key, value, "quest", quest=True)
            seq += 1
    db.commit()
    return seq
