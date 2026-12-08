#!/usr/bin/env python3
"""MOD の jar を調べて、en_us にあって ja_jp に無いキーを数える（読むだけ）。

使い方: python3 langscan.py <mods フォルダー> [FTB Quests の lang フォルダー] > result.json

- jar の中の assets/<名前空間>/lang/{en_us,ja_jp}.{json,lang} を読む
- META-INF/jarjar/ の中の jar も 2 段まで読む
- ゲームは同じ名前の lang ファイルを全部つなげて読むので、
  「足りない」は全部の jar の ja_jp を合わせたものと比べて決める
"""
import io
import json
import os
import re
import sys
import zipfile

LANG_RE = re.compile(r"^assets/([^/]+)/lang/([A-Za-z]{2,3}_[A-Za-z]{2,4})\.(json|lang)$")
TARGETS = ("en_us", "ja_jp")
HAS_LETTER = re.compile(r"[A-Za-z]{2,}")
# 書式だけ・記号だけの値（訳す必要がない）を見分ける
FORMAT_ONLY = re.compile(r"^(%(\d+\$)?[sd%]|§.|&.|[\s\d\W])*$")


def parse_lang(data, ext):
    text = data.decode("utf-8-sig", errors="replace")
    if ext == "json":
        try:
            obj = json.loads(text)
        except ValueError:
            try:
                obj = json.loads(re.sub(r"(?m)^\s*//.*$", "", text), strict=False)
            except ValueError:
                return None
        if not isinstance(obj, dict):
            return None
        return {k: v for k, v in obj.items() if isinstance(v, str)}
    d = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            d[k.strip()] = v
    return d


def scan_zip(zf, origin, out, errors, depth=0):
    for name in zf.namelist():
        m = LANG_RE.match(name)
        if m:
            ns, lang, ext = m.group(1), m.group(2).lower(), m.group(3).lower()
            if lang in TARGETS:
                d = parse_lang(zf.read(name), ext)
                if d is None:
                    errors.append(f"{origin}:{name}: 読めない")
                else:
                    out.append((origin, ns, lang, d))
        elif depth < 2 and name.startswith("META-INF/jarjar/") and name.endswith(".jar"):
            try:
                with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                    scan_zip(inner, origin + "!" + name.rsplit("/", 1)[1], out, errors, depth + 1)
            except zipfile.BadZipFile:
                errors.append(f"{origin}!{name}: zip ではない")


def needs_translation(text):
    return bool(HAS_LETTER.search(text)) and not FORMAT_ONLY.match(text)


def scan_quests(lang_dir):
    """FTB Quests の文章の大まかな量。

    <言語>.snbt と <言語>/ フォルダーには同じ文章が入っている（ftbquestslangsplitter が分けたもの）。
    キーは両方を合わせて重なりを除き、文字数は 1 つにまとまったファイルがあればそれだけで数える。
    """
    res = {}
    str_re = re.compile(r'"((?:[^"\\]|\\.)*)"')
    key_re = re.compile(r"(?m)^\t([\w.\-]+):\s")
    for lang in ("en_us", "ja_jp"):
        keys, single_chars, folder_chars = set(), None, 0
        single = os.path.join(lang_dir, lang + ".snbt")
        if os.path.isfile(single):
            t = open(single, encoding="utf-8", errors="replace").read()
            keys |= set(key_re.findall(t))
            single_chars = sum(len(x) for x in str_re.findall(t))
        folder = os.path.join(lang_dir, lang)
        if os.path.isdir(folder):
            for root, _, files in os.walk(folder):
                for f in files:
                    t = open(os.path.join(root, f), encoding="utf-8", errors="replace").read()
                    keys |= set(key_re.findall(t))
                    folder_chars += sum(len(x) for x in str_re.findall(t))
        chars = single_chars if single_chars is not None else folder_chars
        res[lang] = {"distinct_keys": len(keys), "chars": chars}
    return res


def main():
    mods_dir = sys.argv[1]
    entries, errors = [], []
    jars = sorted(f for f in os.listdir(mods_dir) if f.endswith(".jar"))
    for jar in jars:
        try:
            with zipfile.ZipFile(os.path.join(mods_dir, jar)) as zf:
                scan_zip(zf, jar, entries, errors)
        except zipfile.BadZipFile:
            errors.append(f"{jar}: zip ではない")

    # 全部の jar の ja_jp を合わせる（ゲームはこう読む）
    ja_all = {}
    for origin, ns, lang, d in entries:
        if lang == "ja_jp":
            ja_all.update(d)

    per_jar = {}
    en_seen = {}  # キー -> 原文（最初に見つけたもの）
    for origin, ns, lang, d in entries:
        top = origin.split("!", 1)[0]
        row = per_jar.setdefault(top, {"jar": top, "namespaces": set(), "en_keys": 0, "ja_keys": 0,
                                        "missing": 0, "missing_chars": 0, "same_as_en": 0,
                                        "has_ja_file": False})
        row["namespaces"].add(ns)
        if lang == "ja_jp":
            row["has_ja_file"] = True
            row["ja_keys"] += len(d)
            continue
        for k, v in d.items():
            if k in en_seen:
                continue  # 別の jar と重なるキーは最初の jar に数える
            en_seen[k] = v
            row["en_keys"] += 1
            if not needs_translation(v):
                continue
            if k not in ja_all:
                row["missing"] += 1
                row["missing_chars"] += len(v)
            elif ja_all[k] == v:
                row["same_as_en"] += 1

    rows = []
    for r in per_jar.values():
        r["namespaces"] = sorted(r["namespaces"])
        if r["en_keys"] == 0 and not r["has_ja_file"]:
            continue
        rows.append(r)
    rows.sort(key=lambda r: -r["missing_chars"])

    no_lang = [j for j in jars if j not in per_jar]
    total_en = sum(r["en_keys"] for r in rows)
    result = {
        "jars": len(jars),
        "jars_with_en": sum(1 for r in rows if r["en_keys"]),
        "jars_without_lang": len(no_lang),
        "total_en_keys": total_en,
        "total_missing": sum(r["missing"] for r in rows),
        "total_missing_chars": sum(r["missing_chars"] for r in rows),
        "total_same_as_en": sum(r["same_as_en"] for r in rows),
        "jars_no_ja_at_all": sum(1 for r in rows if r["en_keys"] and not r["has_ja_file"]),
        "jars_ja_partial": sum(1 for r in rows if r["has_ja_file"] and r["missing"]),
        "jars_ja_complete": sum(1 for r in rows if r["en_keys"] and r["has_ja_file"] and not r["missing"]),
        "rows": rows,
        "errors": errors,
    }
    if len(sys.argv) > 2:
        result["ftbquests"] = scan_quests(sys.argv[2])
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
