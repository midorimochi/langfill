"""日本語のリソースパック（`assets/<名前空間>/lang/ja_jp.json`）の訳を、DB に取り込む。LLM は呼ばない。

リソースパックにはキーと日本語しか無い。DB の原文は「名前空間・キー・英語」で 1 行なので、英語の出どころの jar を
`--jars` で渡し、その jar から入った原文にだけ訳を付ける（同じキーでも、別のバージョンの jar の英語は別の原文）。
jar は先に `mctl ingest --jars <フォルダー>` で取り込んでおく。

- 訳は検査（`markup.repair` → `markup.check`）に掛ける。落ちた訳は rejected で保存して、配らない
- `--lenient` を付けると「英語が残っている」（`untranslated`・`leftover`）では落とさない。人が訳したパック向け
  （人は名前やコマンドをわざと英語のまま残す）。書式コード・プレースホルダーの食い違いは、付けても落とす
- 保存する訳の出どころ（origin）は `pack`、訳したモデルの欄（served_model）にパックの名前を残す
- 同じ原文・同じラベル・同じ訳の行がもうあれば足さない（何度動かしても増えない）
- `--keep-same <ラベル…>` を付けると、そのラベルが「英語のままが正しい」（same）と決めた原文には訳を付けない。
  配る時は ok の訳だけを優先の順で選ぶので、付けないと、上のラベルが英語のまま残した MOD の名前などが、
  下のラベルのパックの訳で出るようになる

ラベルは、人が訳したパックなら `pack-human`、機械が訳したパックなら `pack-machine`
（配る時の優先の順は `mctl/__main__.py` の SERVE_LABELS）。

使い方（mc-translate フォルダーで）:
    python tools/import_pack.py <zip> --label <ラベル> --jars <jar のフォルダー…> [--name <記録に残す名前>] [--lenient]
                                [--keep-same <ラベル…>] [--apply]
"""
import argparse
import collections
import hashlib
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from mctl import markup  # noqa: E402
from mctl.ingest import MAX_LANG_BYTES, _read_lang_json  # noqa: E402
from mctl.store import connect  # noqa: E402

SOFT = ("untranslated", "leftover")


def read_pack(path):
    """名前空間 → {キー: 日本語}。"""
    out = {}
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if len(parts) != 4 or parts[0] != "assets" or parts[2] != "lang" or parts[3].lower() != "ja_jp.json":
                continue
            if info.file_size > MAX_LANG_BYTES:
                print(f"大きすぎるので読まない: {info.filename}")
                continue
            out.setdefault(parts[1], {}).update(_read_lang_json(z.read(info)))
    return out


def sources_of(db, folders):
    """フォルダーの jar の、DB での取り込み元の番号。取り込んでいない jar は名前を返す。"""
    ids, missing = [], []
    for folder in folders:
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".jar"):
                continue
            with open(os.path.join(folder, name), "rb") as f:
                sha1 = hashlib.sha1(f.read()).hexdigest()
            row = db.execute("SELECT id FROM sources WHERE kind = 'jar' AND sha1 = ?", (sha1,)).fetchone()
            if row:
                ids.append(row[0])
            else:
                missing.append(name)
    return ids, missing


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pack")
    p.add_argument("--label", required=True)
    p.add_argument("--jars", nargs="+", required=True, help="英語の出どころの jar が入ったフォルダー")
    p.add_argument("--name", help="記録に残すパックの名前（付けなければファイル名）")
    p.add_argument("--lenient", action="store_true")
    p.add_argument("--keep-same", nargs="+", default=[], help="このラベルが same と決めた原文には訳を付けない")
    p.add_argument("--db", default=os.path.join(ROOT, "data", "store.sqlite"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--show", type=int, default=8, help="見せる例の数")
    args = p.parse_args()

    db = connect(args.db)
    ids, missing = sources_of(db, args.jars)
    if missing:
        sys.exit(f"取り込んでいない jar が {len(missing)} 個ある（先に mctl ingest --jars）: {', '.join(missing[:5])}")
    marks = ",".join("?" * len(ids))
    strings = collections.defaultdict(list)       # (名前空間, キー) → その jar から入った原文
    for r in db.execute(
            f"""SELECT DISTINCT s.id, s.ns, s.key, s.src_text, s.skip FROM strings s
                JOIN string_sources x ON x.string_id = s.id
                WHERE s.kind = 'lang' AND x.source_id IN ({marks})""", ids):
        strings[(r["ns"], r["key"])].append(r)

    kept = set()
    if args.keep_same:
        kept = {r[0] for r in db.execute(
            f"""SELECT DISTINCT string_id FROM translations WHERE locale = 'ja_jp' AND status = 'same'
                AND model IN ({','.join('?' * len(args.keep_same))})""", args.keep_same)}
    name = args.name or os.path.basename(args.pack)
    tally, no_source, rejected = collections.Counter(), collections.Counter(), []
    for ns, table in sorted(read_pack(args.pack).items()):
        for key, ja in table.items():
            tally["キー"] += 1
            rows = strings.get((ns, key))
            if not rows:
                no_source[ns] += 1
                continue
            for r in rows:
                if r["skip"]:
                    tally["訳さない原文"] += 1
                    continue
                if r["id"] in kept:
                    tally["英語のままと決めてある"] += 1
                    continue
                text = markup.repair(r["src_text"], ja)
                errors, warnings = markup.check(r["src_text"], text)
                if args.lenient:
                    warnings = [e for e in errors if e.split(":")[0] in SOFT] + warnings
                    errors = [e for e in errors if e.split(":")[0] not in SOFT]
                status = "rejected" if errors else "same" if text == r["src_text"] else "ok"
                if db.execute("SELECT 1 FROM translations WHERE string_id = ? AND locale = 'ja_jp' AND model = ? AND text = ?",
                              (r["id"], args.label, text)).fetchone():
                    tally["もうある"] += 1
                    continue
                tally[status] += 1
                if errors:
                    rejected.append((ns, key, errors))
                if args.apply:
                    db.execute(
                        """INSERT INTO translations(string_id, locale, text, origin, model, served_model, status, problems)
                           VALUES (?, 'ja_jp', ?, 'pack', ?, ?, ?, ?)""",
                        (r["id"], text, args.label, name, status, json.dumps(errors + warnings, ensure_ascii=False)))
    db.commit()
    print(f"{name}: キー {tally['キー']} 個。{'保存した' if args.apply else '保存する'}訳: ok {tally['ok']}、same {tally['same']}、"
          f"rejected {tally['rejected']}。もうある {tally['もうある']}、訳さない原文 {tally['訳さない原文']}、"
          f"英語のままと決めてある {tally['英語のままと決めてある']}、"
          f"jar に原文が無いキー {sum(no_source.values())}" + ("" if args.apply else "（--apply を付けると保存する）"))
    if no_source:
        print("  jar に原文が無い: " + "、".join(f"{ns} {n}" for ns, n in no_source.most_common(12)))
    why = collections.Counter(e.split(":")[0] for _, _, errors in rejected for e in errors)
    if why:
        print("  rejected の理由: " + "、".join(f"{k} {n}" for k, n in why.most_common()))
    for ns, key, errors in rejected[:args.show]:
        print(f"    {ns} {key[-50:]}: {'; '.join(errors)[:110]}")


if __name__ == "__main__":
    main()
