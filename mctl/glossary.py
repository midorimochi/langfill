"""用語集。バニラの訳、MOD 自身の訳、先に機械で訳した名前から、英語 → 日本語の辞書を作る。

辞書の値は (英語, 日本語, 出どころ)。出どころは "mod"（MOD 自身の訳）・"names"（機械で訳した名前）・"vanilla"。
同じ英語が重なった時は、この順で先のものを使う。
"""
import hashlib
import json
import os
import re

from .ingest import QUEST_NS, quest_object_id
from .markup import JAPANESE_RE, TOKEN_RE
from .prep import TERM_KEY_PREFIX, term_key
from .store import NEEDS_SQL

VANILLA_PREFIXES = (
    "block.minecraft.", "item.minecraft.", "entity.minecraft.", "effect.minecraft.",
    "enchantment.minecraft.", "biome.minecraft.", "color.minecraft.", "attribute.name.",
    "itemGroup.", "gamerule.category.", "container.",
)
NAME_PREFIXES = ("block.minecraft.", "item.minecraft.", "entity.minecraft.", "biome.minecraft.")
# バニラの 1 語の名前のうち、ふつうの単語として使われることが多いので用語にしないもの
VANILLA_STOP = {"light", "air"}
# 物の名前のキーの頭
NAME_KEY_HEADS = {"item", "block", "entity", "fluid", "fluid_type", "chemical", "gas", "infuse_type", "pigment",
                  "slurry", "parttype"}
MAX_TERM_CHARS = 40
SMALL_WORDS = {"of", "the", "and", "for", "in", "on", "to", "a", "an", "with"}
# この語で始まる短い文字列は、物の名前ではなく状態の表示（"No Network" = ネットワークなし）。名前として
# 用語集に入れると、"No networks yet" のような文の頭に当たって、語順の崩れた訳（「ネットワークなし まだ」）になる
NOT_NAME_FIRST = {"no", "not", "none", "never", "cannot", "can't"}
WORD_RE = re.compile(r"[A-Za-z][A-Za-z']*")
# 記号に囲まれた語句と同じ形（英字・空白・アポストロフィ・ハイフンだけ）の英語
WRAPPED_EN_RE = re.compile(r"^[A-Za-z][A-Za-z' \-]*$")


def name_like(key, text):
    """その文字列が「名前」として用語集に使えるか。

    - 1 語: 物の名前のキー（item.・block.・entity. など）の時だけ。
      画面の言葉（"Armor" = 防御力 など）が文章に当たらないようにするため
    - 2 語以上: どのキーでもよいが、各語が大文字で始まり（of・the などは除く）、記号も文末の句読点も無いもの
    - No・Not などで始まるものは名前にしない（`NOT_NAME_FIRST`）
    """
    if not text or len(text) > MAX_TERM_CHARS or TOKEN_RE.search(text) or text != text.strip():
        return False
    words = WORD_RE.findall(text)
    if not words or not words[0][0].isupper() or re.search(r"[.!?:;,]$", text) or re.search(r"[%{}<>=\[\]]", text):
        return False
    if words[0].lower() in NOT_NAME_FIRST:
        return False
    if len(words) == 1:
        return key.split(".", 1)[0] in NAME_KEY_HEADS
    return len(words) <= 5 and all(w[0].isupper() or w.lower() in SMALL_WORDS for w in words)


def _alnum(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _ja_name_ok(text):
    return bool(text) and not re.search(r"[：:。、.!?！？]$", text)


class Glossary:
    def __init__(self, vanilla_dir):
        en = json.load(open(os.path.join(vanilla_dir, "en_us.json"), encoding="utf-8"))
        ja_path = os.path.join(vanilla_dir, "ja_jp.json")
        ja = json.load(open(ja_path, encoding="utf-8"))
        self.version = hashlib.sha1(open(ja_path, "rb").read()).hexdigest()[:12]
        self._existing = {}
        self._human = {}
        self._mod_names = {}
        self._human_by_mod = {}
        self.vanilla = {}
        # 色の名前（Cyan = 青緑色 など）。記号に囲まれた語句にだけ使う
        self.vanilla_colors = {term_key(text): ja[key] for key, text in en.items()
                               if key.startswith("color.minecraft.") and key in ja and ja[key] != text}
        for key, text in en.items():
            if not (key.startswith(VANILLA_PREFIXES) and key in ja and len(text) <= MAX_TERM_CHARS and ja[key] != text):
                continue
            if key.startswith(NAME_PREFIXES):
                # 物の名前そのもののキーだけ（`item.minecraft.x.desc` のような付け足しのキーは使わない）
                if key.count(".") != 2 or text.lower() in VANILLA_STOP:
                    continue
            elif " " not in text:
                # エンチャントや効果の 1 語の名前（Power・Efficiency・Strength など）は、
                # ふつうの文の中の同じ単語と意味が違うので入れない
                continue
            self.vanilla.setdefault(text.lower(), (text, ja[key], "vanilla"))

    def term_dict(self, db, ns, models, locale="ja_jp", skip=()):
        """その名前空間の文を訳す時に使う辞書。使うのは `name_like` を通る短い文字列だけ。
        クエストの文を訳す時は、行ごとに辞書を決める `term_lookup` を使う（ここが返すのは、絞る前の全部）。

        - MOD 自身の訳: 同じ名前空間のもの。クエストの時は、取り込んだ全部の MOD のもの
        - 親の MOD 自身の訳（`parents`）: 自分の MOD 自身の訳に無い名前だけ。機械の訳よりは優先する
          （アドオンに出てくる親の機械の名前を、親と同じ訳にするため）
        - 機械で訳した名前: models（先に書いたものを優先）が訳して、検査を通ったもの
        skip は、クエストの文を訳す時に使わない訳: (ラベル, 名前空間) の集まり。訳し直しの途中で、
        まだ配っていない MOD の名前をクエストの文に入れないために使う。MOD の文を訳す時は見ない。
        """
        scope = "s.kind = 'lang'" + ("" if ns == QUEST_NS else " AND s.ns = :ns")
        params = {"locale": locale, "ns": ns, "max": MAX_TERM_CHARS}
        terms = dict(self.vanilla)
        names = {}
        for model in models:
            rows = db.execute(
                f"""SELECT s.id, s.ns, s.key, s.src_text AS en, t.text AS ja FROM strings s
                    JOIN translations t ON t.string_id = s.id AND t.locale = :locale AND t.status = 'ok'
                         AND t.model = :model
                    WHERE {scope} AND length(s.src_text) <= :max ORDER BY t.id DESC""",
                {**params, "model": model})
            for r in rows:
                if ns == QUEST_NS and (model, r["ns"]) in skip:
                    continue
                if name_like(r["key"], r["en"]) and _ja_name_ok(r["ja"]):
                    # 4 つ目はその訳が付いている原文の id、5 つ目はその訳のラベル
                    # （同じラベルでの自分自身の前の訳を、用語として引かないために使う）
                    names.setdefault(r["en"].lower(), (r["en"], r["ja"], "names", r["id"], model))
        terms.update(names)
        # MOD の名前は訳さない。機械の訳（「実際に追加」）より優先し、MOD 自身の訳があればそちらを使う
        terms.update(self.mod_names(db, ns))
        if ns != QUEST_NS:
            for parent in reversed(self.parents(db, ns)):  # 親がいくつもあれば、名前の順で先のものを優先
                terms.update({k: (v[0], v[1], "parent") for k, v in self._human_names(db, parent, locale).items()})
        terms.update(self._human_names(db, ns, locale))
        return terms

    def term_lookup(self, db, ns, models, locale="ja_jp", skip=()):
        """原文の行 → その行を訳す時に使う辞書（`term_dict` と同じ形）を返す関数。

        MOD の文は、どの行も `term_dict` の辞書。クエストの文は、行ごとに違う。取り込んだ全部の MOD の名前を
        どのクエストにも当てると、関係のない MOD の 1 語の名前が、ふつうの文の単語に当たる
        （ある MOD のアイテム Mine = 地雷 が、"it doesn't Mine" に当たった）。そこで:

        - そのクエストが扱う MOD（`related_mods`）と、その親の MOD の名前: `name_like` を通るもの全部
        - ほかの MOD の名前: 物の名前のキー（item.・block. など）に付いた、2 語以上の名前だけ。
          MOD によって訳が違う名前は入れない（どの MOD の物を指しているか分からない）。バニラに同じ名前があれば、バニラの訳
        - バニラの名前と、MOD の名前（英語のまま）: どのクエストにも
        """
        if ns != QUEST_NS:
            terms = self.term_dict(db, ns, models, locale, skip)
            return lambda row: terms
        human, machine = self._names_by_mod(db, models, locale, skip)
        shared = self._shared_names(human, machine)
        mod_names = self.mod_names(db, ns)
        cache = {}

        def lookup(row):
            mods = self.related_mods(db, row["ns"], row["key"])
            if mods not in cache:
                parents = sorted({p for m in mods for p in self.parents(db, m)} - set(mods))
                # 後に入れたものが勝つ。親より扱う MOD、機械の訳より MOD 自身の訳。名前の順で先の MOD を優先する
                groups = [m for group in (parents, mods) for m in reversed(group)]
                terms = dict(shared)
                terms.update(self.vanilla)  # ほかの MOD の名前より、バニラの名前（Dragon's Breath = ドラゴンブレス）
                for m in groups:
                    terms.update({k: v[:5] for k, v in machine.get(m, {}).items()})
                terms.update(mod_names)
                for m in groups:
                    terms.update({k: v[:3] for k, v in human.get(m, {}).items()})
                cache[mods] = terms
            return cache[mods]
        return lookup

    def _names_by_mod(self, db, models, locale, skip=()):
        """名前として使える訳を、MOD ごとに分けたもの。返すのは (MOD 自身の訳, 機械の訳)。
        どちらも 名前空間 → 小文字の英語 → 値。値は `term_dict` と同じ並びで、最後にその名前のキーを足してある。"""
        machine = {}
        if locale not in self._human_by_mod:  # MOD 自身の訳は、動いている間に変わらない
            human = self._human_by_mod[locale] = {}
            for r in db.execute(
                    """SELECT s.ns, s.key, s.src_text AS en, e.text AS ja FROM strings s
                       JOIN existing e ON e.key = s.key AND e.locale = :locale
                       WHERE s.kind = 'lang' AND length(s.src_text) <= :max AND e.text <> s.src_text""",
                    {"locale": locale, "max": MAX_TERM_CHARS}):
                if name_like(r["key"], r["en"]) and _ja_name_ok(r["ja"]):
                    human.setdefault(r["ns"], {}).setdefault(r["en"].lower(), (r["en"], r["ja"], "mod", r["key"]))
        human = self._human_by_mod[locale]
        for model in models:
            for r in db.execute(
                    """SELECT s.id, s.ns, s.key, s.src_text AS en, t.text AS ja FROM strings s
                       JOIN translations t ON t.string_id = s.id AND t.locale = :locale AND t.status = 'ok'
                            AND t.model = :model
                       WHERE s.kind = 'lang' AND length(s.src_text) <= :max ORDER BY t.id DESC""",
                    {"locale": locale, "max": MAX_TERM_CHARS, "model": model}):
                if (model, r["ns"]) in skip:
                    continue
                if name_like(r["key"], r["en"]) and _ja_name_ok(r["ja"]):
                    machine.setdefault(r["ns"], {}).setdefault(
                        r["en"].lower(), (r["en"], r["ja"], "names", r["id"], model, r["key"]))
        return human, machine

    @staticmethod
    def _shared_names(human, machine):
        """どのクエストにも使う、MOD の物の名前。物の名前のキーに付いた 2 語以上の名前のうち、訳が 1 通りのもの。
        MOD 自身の訳がある名前は、機械の訳を見ない。"""
        def pool(by_mod):
            found = {}
            for names in by_mod.values():
                for low, value in names.items():
                    if len(value[0].split()) >= 2 and value[-1].split(".", 1)[0] in NAME_KEY_HEADS:
                        found.setdefault(low, {}).setdefault(value[1], value)
            return found

        by_human, out = pool(human), {}
        for low, translations in pool(machine).items():
            if low not in by_human and len(translations) == 1:
                out[low] = next(iter(translations.values()))[:5]
        for low, translations in by_human.items():
            if len(translations) == 1:
                out[low] = next(iter(translations.values()))[:3]
        return out

    def mod_names(self, db, ns):
        """MOD の名前。小文字の英語 → (英語, 英語, "modname")。英語のまま使う（訳さない）。

        MOD の名前と見なすのは、その名前空間の lang の原文のうち、英数字だけを比べると名前空間と同じもの
        （actuallyadditions の "Actually Additions"、ars_nouveau の "Ars Nouveau"）。クリエイティブのタブや
        キー設定の分類の名前として入っている。クエストの名前空間を渡すと、取り込んだ全部の MOD のもの。
        """
        if ns not in self._mod_names:
            scope = "" if ns == QUEST_NS else " AND ns = :ns"
            rows = db.execute(
                f"SELECT DISTINCT ns, src_text FROM strings WHERE kind = 'lang' AND length(src_text) <= :max{scope}",
                {"ns": ns, "max": MAX_TERM_CHARS})
            self._mod_names[ns] = {
                r["src_text"].lower(): (r["src_text"], r["src_text"], "modname") for r in rows
                if r["src_text"] == r["src_text"].strip() and _alnum(r["src_text"]) == _alnum(r["ns"])}
        return self._mod_names[ns]

    def _human_names(self, db, ns, locale):
        """その MOD 自身の訳のうち、名前として使えるもの。小文字の英語 → (英語, 日本語, "mod")。
        クエストの名前空間を渡すと、取り込んだ全部の MOD のもの。"""
        if (ns, locale) not in self._existing:
            scope = "s.kind = 'lang'" + ("" if ns == QUEST_NS else " AND s.ns = :ns")
            rows = db.execute(
                f"""SELECT s.key, s.src_text AS en, e.text AS ja FROM strings s
                    JOIN existing e ON e.key = s.key AND e.locale = :locale
                    WHERE {scope} AND length(s.src_text) <= :max AND e.text <> s.src_text""",
                {"locale": locale, "ns": ns, "max": MAX_TERM_CHARS})
            cached = {}
            for r in rows:
                if name_like(r["key"], r["en"]) and _ja_name_ok(r["ja"]):
                    cached.setdefault(r["en"].lower(), (r["en"], r["ja"], "mod"))
            self._existing[(ns, locale)] = cached
        return self._existing[(ns, locale)]

    def parents(self, db, ns):
        """その MOD の親（その MOD が無いと動かない MOD。`ingest.ingest_mod_parents`）。名前の順。"""
        return tuple(r["parent"] for r in db.execute("SELECT parent FROM mod_parents WHERE ns = ? ORDER BY parent", (ns,)))

    def wrapped_dict(self, db, ns, models, locale="ja_jp"):
        """記号に囲まれた語句（`prep.wrapped_spans`）の訳。`prep.term_key` の名前 → 日本語。

        使うのは、その名前空間の語句を models（先に書いたものを優先）が訳して、検査を通ったものだけ。
        先のモデルが「英語のままが正しい」と答えた語句（Minecraft など）は、後のモデルの訳を使わず英語のままにする。
        """
        out, decided = {}, set()
        for model in models:
            rows = db.execute(
                """SELECT s.key, t.text, t.status FROM strings s
                   JOIN translations t ON t.string_id = s.id AND t.locale = ? AND t.model = ?
                        AND t.status IN ('ok', 'same')
                   WHERE s.kind = 'term' AND s.ns = ? ORDER BY t.id DESC""", (locale, model, ns))
            answered = set()
            for r in rows:
                name = r["key"][len(TERM_KEY_PREFIX):]
                if name in decided or name in answered:
                    continue
                answered.add(name)  # このモデルの最新の答えで決める
                if r["status"] == "ok" and _ja_name_ok(r["text"]) and JAPANESE_RE.search(r["text"]):
                    out[name] = r["text"]
            decided |= answered
        return out

    def related_mods(self, db, ns, key):
        """その原文が扱っている MOD。MOD の文ならその MOD。クエストの文なら、クエストの定義から取り込んだもの
        （`ingest.ingest_quest_defs`。取り込んでいなければ空）。"""
        if ns != QUEST_NS:
            return (ns,)
        obj_id = quest_object_id(key)
        if obj_id is None:
            return ()
        return tuple(r["ns"] for r in db.execute("SELECT ns FROM quest_mods WHERE obj_id = ? ORDER BY ns", (obj_id,)))

    def human_for(self, db, ns, key, locale="ja_jp"):
        """その原文に使う、囲まれた語句の「人の訳」。扱っている MOD の訳と、その親の MOD の訳（`human_wrapped`）。"""
        mods = self.related_mods(db, ns, key)
        parents = tuple(sorted({p for m in mods for p in self.parents(db, m)} - set(mods)))
        return self.human_wrapped(db, mods, locale, parents)

    def human_wrapped(self, db, namespaces, locale="ja_jp", fallback=()):
        """記号に囲まれた語句に使う「人の訳」。`prep.term_key` の名前 → 日本語。

        - namespaces の MOD 自身の訳のうち、英語の全体がその語句と同じもの（大文字と小文字、単数と複数は同じ扱い）
        - 訳が 1 通りに決まる語句だけ。訳が分かれている語句（Input = 搬入・入力 など）は入れず、機械の訳に任せる
        - fallback の MOD（親の MOD）の訳は、namespaces の MOD に訳が 1 つも無い語句だけに使う。
          namespaces の MOD で訳が分かれている語句を、親の訳で決めることはしない
        - MOD に無い色の名前は、バニラの訳（color.minecraft.*）を使う
        そのほかの MOD の訳は使わない（同じ英語でも、MOD が違えば指すものが違う）。
        """
        namespaces, fallback = tuple(namespaces), tuple(fallback)
        if (namespaces, fallback, locale) in self._human:
            return self._human[(namespaces, fallback, locale)]

        def collect(group):
            found = {}
            for ns in group:
                rows = db.execute(
                    """SELECT s.src_text AS en, e.text AS ja FROM strings s
                       JOIN existing e ON e.key = s.key AND e.locale = ?
                       WHERE s.kind = 'lang' AND s.ns = ? AND length(s.src_text) <= ? AND e.text <> s.src_text""",
                    (locale, ns, MAX_TERM_CHARS))
                for r in rows:
                    if WRAPPED_EN_RE.match(r["en"]) and _ja_name_ok(r["ja"]) and JAPANESE_RE.search(r["ja"]):
                        found.setdefault(term_key(r["en"]), set()).add(r["ja"])
            return found

        own = collect(namespaces)
        found = {name: texts for name, texts in collect(fallback).items() if name not in own}
        found.update(own)
        out = dict(self.vanilla_colors)
        for name, texts in found.items():
            if len(texts) == 1:
                out[name] = next(iter(texts))
            else:
                out.pop(name, None)
        self._human[(namespaces, fallback, locale)] = out
        return out

    def wrapped_lookup(self, db, ns, models, locale="ja_jp"):
        """原文の行 → その行に使う、囲まれた語句の訳。機械の訳（`wrapped_dict`）に人の訳（`human_wrapped`）を重ねたもので、
        人の訳を優先する。"""
        machine = self.wrapped_dict(db, ns, models, locale)

        def lookup(row):
            found = {**machine, **self.human_for(db, row["ns"], row["key"], locale)}
            # MOD の名前は、囲まれていても訳さない（`mod_names`）
            for name in self.mod_name_keys(db, row["ns"]):
                found.pop(name, None)
            return found
        return lookup

    def mod_name_keys(self, db, ns):
        """MOD の名前（`mod_names`）の、囲まれた語句としての名前（`prep.term_key`）の集まり。"""
        return {term_key(v[0]) for v in self.mod_names(db, ns).values() if WRAPPED_EN_RE.match(v[0])}

    def untranslated_names(self, db, namespaces, model, locale="ja_jp"):
        """人の訳が無く、model もまだ訳していない名前。小文字の英語 → 原文の行（最初の 1 つ）。
        namespaces が None なら全部の MOD。model で 2 回試して通らなかった名前は入れない。
        """
        scope = "" if namespaces is None else " AND s.ns IN (%s)" % ",".join("?" * len(namespaces))
        sql = f"""SELECT s.id, s.ns, s.key, s.src_text FROM strings s JOIN string_sources x ON x.string_id = s.id
                  WHERE s.kind = 'lang' AND length(s.src_text) <= {MAX_TERM_CHARS}
                    AND {NEEDS_SQL.replace(':locale', "'" + locale + "'")}{scope}
                    AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = '{locale}'
                                    AND t.model = ? AND t.status IN ('ok', 'same'))
                    AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = '{locale}'
                         AND t.model = ?) < 2
                  GROUP BY s.id ORDER BY s.ns, MIN(x.source_id), MIN(x.seq)"""
        out = {}
        for r in db.execute(sql, list(namespaces or []) + [model, model]):
            if name_like(r["key"], r["src_text"]):
                out.setdefault(r["src_text"].lower(), r)
        return out
