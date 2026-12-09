"""コマンド。`python -m mctl <コマンド>` で使う。"""
import argparse
import datetime
import json
import os
import sys
import time

from . import export, ingest, llm, retranslate, sarashina, snbt
from .glossary import Glossary
from .plan import LOCALE, holdout_ids, labels, needed_names, needed_terms, own_names, pending  # noqa: F401
from .store import NEEDS_SQL, connect, save_judged

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "store.sqlite")
VANILLA_DIR = os.path.join(ROOT, "samples", "vanilla")
RETRANSLATE_DIR = os.path.join(ROOT, "out", "retranslate")
PILOT_CHAPTER = os.path.join(ROOT, "samples", "quests", "chapters", "mekanism.snbt")

# 読み比べ用の見本: (グループ名, 条件, 引数, 数, 列のどの辺りから取るか, 訳が要るものだけか)
PILOT = [
    ("型どおりの名前（chipped）", "s.ns = 'chipped'", (), 20, 0.4, True),
    ("型どおりの名前（rechiseled）", "s.ns = 'rechiseled'", (), 10, 0.5, True),
    ("途中まで訳がある MOD（ars_nouveau）", "s.ns = 'ars_nouveau'", (), 20, 0.3, True),
    ("本の長い文章（neovitae）", "s.ns = 'neovitae' AND s.key LIKE 'book.%' AND length(s.src_text) > 200", (), 8, 0.2, True),
    ("タグ入りの文章（actuallyadditions）", "s.ns = 'actuallyadditions' AND s.src_text LIKE '%<imp>%'", (), 8, 0.3, True),
    ("書式指定のあるツールチップ（logisticsnetworks）", "s.ns = 'logisticsnetworks' AND s.src_text LIKE '%\\%s%' ESCAPE '\\'", (), 15, 0.2, True),
    ("色コード入り（integrateddynamics）", "s.ns = 'integrateddynamics' AND s.src_text LIKE '%&%'", (), 8, 0.1, True),
    # クエストは、取り込んだ MOD（Mekanism）の章から取る。物の名前が MOD の訳とそろうかを見るため
    ("クエスト（Mekanism の章）", "s.kind = 'quest' AND " + "(CASE WHEN instr(s.key, '#') > 0 THEN substr(s.key, 1, instr(s.key, '#') - 1) "
     "ELSE s.key END) IN (SELECT key FROM temp.chapter_keys)", (), 40, 0.2, True),
    ("人の訳と比べる: 名前（mekanism）", "s.ns = 'mekanism' AND length(s.src_text) < 40", (), 12, 0.3, False),
    ("人の訳と比べる: 文章（mekanism）", "s.ns = 'mekanism' AND length(s.src_text) > 80", (), 10, 0.3, False),
]


def cmd_ingest(db, args):
    for folder in args.jars or []:
        for name in sorted(os.listdir(folder)):
            if name.endswith(".jar"):
                r = ingest.ingest_jar(db, os.path.join(folder, name))
                # 親の MOD は、原文を取り込み済みの jar からも読む
                n = ingest.ingest_mod_parents(db, os.path.join(folder, name))
                print(f"{name}: " + ("取り込み済み" if r is None else f"英語 {r[0]} キー、日本語 {r[1]} キー")
                      + (f"、親が分かった MOD {n} 個" if n else ""))
    for path in args.quests or []:
        r = ingest.ingest_quests(db, path)
        print(f"{path}: " + ("取り込み済み" if r is None else f"{r} 個の原文"))
    for folder in args.legacy_quests or []:
        r = ingest.ingest_legacy_quests(db, folder)
        print(f"{folder}: " + ("取り込み済み" if r is None else f"{r} 個の原文"))
    for folder in args.quest_defs or []:
        for name in sorted(os.listdir(folder)):
            if name.endswith(".snbt"):
                n = ingest.ingest_quest_defs(db, os.path.join(folder, name))
                print(f"{name}: 扱う MOD が分かったクエストとタスク {n} 個")


def cmd_stats(db, args):
    rows = db.execute(
        f"""SELECT s.ns, COUNT(*) AS total,
                   SUM(CASE WHEN {NEEDS_SQL} THEN 1 ELSE 0 END) AS needs,
                   SUM(CASE WHEN {NEEDS_SQL} THEN length(s.src_text) ELSE 0 END) AS chars,
                   SUM(CASE WHEN s.skip IS NOT NULL THEN 1 ELSE 0 END) AS skipped
            FROM strings s WHERE s.kind <> 'term' GROUP BY s.ns ORDER BY chars DESC""", {"locale": LOCALE})
    print(f"{'名前空間':<24}{'原文':>8}{'訳が要る':>10}{'文字数':>10}{'飛ばす':>8}")
    for r in rows:
        print(f"{r['ns']:<24}{r['total']:>8}{r['needs']:>10}{r['chars']:>10}{r['skipped']:>8}")


def cmd_sample(db, args):
    db.execute("DELETE FROM sets WHERE name = ?", (args.name,))
    db.execute("CREATE TEMP TABLE chapter_keys(key TEXT PRIMARY KEY)")
    if os.path.isfile(PILOT_CHAPTER):
        keys = snbt.parse_lang(open(PILOT_CHAPTER, encoding="utf-8-sig").read())
        db.executemany("INSERT OR IGNORE INTO chapter_keys VALUES (?)", [(k,) for k in keys])
    pos = 0
    for grp, where, params, n, frac, needs in PILOT:
        cond = f"({where}) AND " + (NEEDS_SQL if needs else "s.skip IS NULL")
        rows = db.execute(
            f"""SELECT s.id FROM strings s JOIN string_sources x ON x.string_id = s.id
                WHERE {cond} GROUP BY s.id ORDER BY MIN(x.source_id), MIN(x.seq)""",
            {"locale": LOCALE}).fetchall()
        start = min(int(len(rows) * frac), max(0, len(rows) - n))
        picked = rows[start:start + n]
        for r in picked:
            db.execute("INSERT OR IGNORE INTO sets(name, string_id, grp, pos) VALUES (?,?,?,?)",
                       (args.name, r["id"], grp, pos))
            pos += 1
        print(f"{grp}: {len(picked)} 個（候補 {len(rows)} 個）")
    db.commit()
    chars = db.execute("SELECT SUM(length(s.src_text)) FROM sets x JOIN strings s ON s.id = x.string_id WHERE x.name = ?",
                       (args.name,)).fetchone()[0]
    print(f"合計 {pos} 個、{chars} 文字")


def cmd_translate(db, args):
    plain = getattr(args, "plain", False)
    if plain:  # 下ごしらえをしない時は、物の名前と語句を先に訳さない（用語集を使わないので意味が無い）
        args.no_names = True
    rows = pending(db, args.label or args.model, args.set, args.ns, args.limit,
                   done_labels=getattr(args, "done_labels", None) or ())
    batches = llm.make_batches(rows, args.max_entries, args.max_chars)
    glossary = Glossary(VANILLA_DIR)
    names_model = args.names_model or args.model
    label, names_label, term_models = labels(args.model, args.label, args.names_model)
    names = [] if args.no_names else needed_names(db, glossary, rows, names_label)
    if names_label != label and not args.no_names:
        names = sorted(own_names(db, rows, names_label) + names, key=lambda r: r["ns"])
    held = holdout_ids(db, rows)
    print(f"原文 {len(rows)} 個、{sum(len(r['src_text']) for r in rows)} 文字、{len(batches)} 回に分けて訳す")
    if names:
        print(f"その前に、文に出てくる物の名前 {len(names)} 個を {names_model} で訳す")
    # 翻訳専用の API には、記号が無くて長い原文だけを回す。ほかの原文は試した記録を残さず、次のモデルに任せる
    only = None
    if args.model == sarashina.TRANSLATE_MODEL and not (args.names_model or args.no_names):
        sys.exit("翻訳専用の API で訳す時は --names-model（物の名前を訳すモデル）か --no-names を付ける。"
                 "付けないと、物の名前と語句を全部このモデルで訳してしまう")
    if args.model == sarashina.TRANSLATE_MODEL:
        def only(item):
            return llm.for_translate_api(item, args.translate_min_chars)

    def prepared(batch):
        if plain:
            return llm.prepare_plain(batch)
        ns = batch[0]["ns"]
        items = llm.prepare(batch, glossary.term_lookup(db, ns, term_models), held,
                            glossary.wrapped_lookup(db, ns, term_models), label)
        return [it for it in items if only(it)] if only else items

    if args.dry_run:
        if not args.no_names:
            terms = needed_terms(db, glossary, rows, term_models, names_label, create=False)
            print(f"記号に囲まれた語句で、まだ訳が無いもの {len(terms)} 個（物の名前を訳す前の数）: "
                  + "、".join(t["src_text"] for t in terms[:40]))
        for batch in batches[: args.show_batches]:
            items = prepared(batch)
            payload = llm.build_payload(items) or ""
            direct = sum(1 for it in items if it.direct is not None)
            print(f"--- {batch[0]['ns']}: {len(items)} 個（LLM を呼ばずに決まるもの {direct} 個、"
                  f"LLM に渡す段落 {len(llm.entries(items))} 個）、{len(payload)} 文字")
            print(payload[: args.show])
        total = sum(len(llm.entries(prepared(b))) for b in batches)
        print(f"LLM に渡す段落は全部で {total} 個")
        return
    llm.load_env(os.path.join(ROOT, ".env"))
    scope = args.set or args.ns or "all"
    if names:
        print("物の名前:")
        run_batches(db, args, names_model, names_label,
                    llm.make_batches(names, args.names_max_entries, args.names_max_chars),
                    glossary, f"names for {scope}", set(), [names_label])
    # 記号に囲まれた語句は、物の名前を訳した後で集める（名前で置き換えられる所は、語句として訳さなくてよい）
    terms = [] if args.no_names else needed_terms(db, glossary, rows, term_models, names_label)
    if terms:
        print(f"記号に囲まれた語句 {len(terms)} 個を {names_model} で訳す:")
        run_batches(db, args, names_model, names_label,
                    llm.make_batches(terms, args.names_max_entries, args.names_max_chars),
                    glossary, f"terms for {scope}", set(), [names_label])
    if args.only_names:
        return
    print("本体:")
    run_batches(db, args, args.model, label, batches, glossary, scope, held, term_models, only)
    for c in export.cost_rows(db):
        if c["model"] == label:
            print(f"このモデルの累計: 入力 {c['input_tokens']}・出力 {c['output_tokens']} トークン、"
                  + ("費用は不明" if c["cost"] is None else f"{c['cost']:.4f} ドル"))


def run_batches(db, args, model, label, batches, glossary, note, held, term_models, only=None):
    """batches を model で順に訳して、label の名前で保存する。

    term_models は、機械で訳した名前を用語集に使ってよいラベル。
    only を渡すと、下ごしらえの済んだ原文のうち only(item) が真のものだけを訳す（ほかは何も残さない）。
    """
    client = llm.new_client() if llm.is_claude(model) else None
    run_id = db.execute("INSERT INTO runs(started, model, effort, glossary_ver, note) VALUES (?,?,?,?,?)",
                        (datetime.datetime.now().isoformat(timespec="seconds"), label, args.effort,
                         glossary.version, f"{note} / {model}")).lastrowid
    db.commit()
    queue = list(batches)
    done = 0
    started = time.monotonic()
    tally = {"ok": 0, "same": 0, "rejected": 0, "failed": 0, "direct": 0}
    while queue:
        batch = queue.pop(0)
        guard = getattr(args, "guard", None)
        if guard:  # その場の翻訳の、1 日の上限の見張り。越えていたら llm.Fatal の仲間を投げて止める
            guard(model)
        if getattr(args, "plain", False):
            items = llm.prepare_plain(batch)
        else:
            items = llm.prepare(batch, glossary.term_lookup(db, batch[0]["ns"], term_models), held,
                                glossary.wrapped_lookup(db, batch[0]["ns"], term_models), label)
        if only:
            items = [it for it in items if only(it)]
            batch = [it.row for it in items]
            if not batch:
                continue
        src_chars = sum(len(r["src_text"]) for r in batch)
        usage, error, answers = {}, None, {}
        try:
            answers, usage = llm.translate_batch(client, model, args.effort, items,
                                                 use_fallback=not args.no_fallback, style=args.style,
                                                 plain=getattr(args, "plain", False))
        except llm.Truncated as ex:
            usage, error = ex.args[0], "max_tokens"
            if len(batch) > 1:  # 長すぎたので半分に分けてやり直す
                half = len(batch) // 2
                queue[:0] = [batch[:half], batch[half:]]
        except llm.Refused as ex:
            usage, error = ex.args[0], "refusal"
        except llm.Fatal as ex:  # 止める。コマンドの入口（main）かワーカーが受ける
            db.execute("INSERT INTO calls(run_id, n_strings, src_chars, error) VALUES (?,?,?,?)",
                       (run_id, len(batch), src_chars, f"fatal: {ex}"[:300]))
            db.commit()
            raise
        except llm.Transient as ex:  # 回数の制限・サーバーの不調・通信の失敗
            error = f"transient: {ex}"[:300]
        except (ValueError, KeyError, TypeError) as ex:
            error = f"bad_json: {ex}"
        if usage.get("stop_reason") != "no_call":  # 全部が用語集で決まった回は、呼び出しの記録を残さない
            db.execute(
                """INSERT INTO calls(run_id, served_model, n_strings, src_chars, input_tokens, output_tokens,
                                     cache_read, cache_write, stop_reason, error) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (run_id, usage.get("served_model"), len(batch), src_chars, usage.get("input_tokens"),
                 usage.get("output_tokens"), usage.get("cache_read"), usage.get("cache_write"),
                 usage.get("stop_reason"), error))
        judged = llm.judge(items, answers)
        # やり直しても同じ結果になりそうな失敗は、「試した」として残す（同じ原文に何度もお金を払わないため）。
        # 回数の制限や通信の失敗は残さない。長すぎて分け直す回も残さない
        counted_failure = error == "refusal" or (error or "").startswith("bad_json") or \
            (error == "max_tokens" and len(batch) == 1)
        saved = save_judged(db, run_id, label, LOCALE, batch, judged, usage.get("served_model") or model,
                            (error or "missing") if counted_failure or not error else None)
        for k, v in saved.items():
            tally[k] += v
        db.commit()
        done += 1
        print(f"  {done} 回目: {batch[0]['ns']} {len(batch)} 個"
              + (f"（失敗: {error}）" if error else f"、要求 {usage['requests']} 回" if "requests" in usage
                 else f"、入力 {usage['input_tokens']}・出力 {usage['output_tokens']} トークン"))
    print(f"結果（{model}、{time.monotonic() - started:.0f} 秒）:",
          "、".join(f"{k} {v}" for k, v in tally.items() if k != "direct"),
          f"（うち LLM を呼ばずに決まったもの {tally['direct']}）")


def cmd_compare(db, args):
    n, models = export.write_compare(db, args.set, args.out, only=args.models)
    print(f"{args.out}: 原文 {n} 個、モデル {len(models)} 個（{', '.join(models) or 'まだ無い'}）")


def cmd_pack(db, args):
    counts = export.write_pack(db, args.out, args.models, whole=args.whole or (), only_ns=args.ns)
    print(f"{args.out}: " + ("訳が無い" if not counts else "、".join(f"{ns} {n} キー" for ns, n in counts.items())))


def cmd_retranslate_export(db, args):
    if not (args.set or args.ns):
        sys.exit("--ns か --set のどちらかで対象を指定する")
    try:
        r = retranslate.export_stage(db, Glossary(VANILLA_DIR), args.dir, args.label, args.set, args.ns, args.limit,
                                     args.base or (), args.max_entries, args.max_chars)
    except RuntimeError as ex:
        sys.exit(str(ex))
    if r["direct"]:
        print(f"LLM を呼ばずに決まった原文 {r['direct']} 個を保存した")
    if r["stage"] is None:
        print("残りなし: この対象の訳し直しは終わった" if not r["left"]
              else f"書き出す物が無い（残り {r['left']} 個）")
        return
    print(f"段: {retranslate.STAGES[r['stage']]}（{r['stage']}）")
    print(f"ジョブ {len(r['jobs'])} 個（{r['jobs'][0]}〜{r['jobs'][-1]}）、訳す段落 {r['entries']} 個。"
          f"フォルダー: {args.dir}")
    print("次: jobs の *.in.json を訳して *.out.json に書き、retranslate-import を動かす")


def cmd_retranslate_import(db, args):
    reports, total = retranslate.import_jobs(db, Glossary(VANILLA_DIR), args.dir, args.served_model)
    for name, text in reports:
        print(f"  {name}: {text}")
    print("取り込んだ結果: " + "、".join(f"{k} {v}" for k, v in total.items()))
    left = retranslate.waiting_jobs(args.dir)
    print(f"まだ取り込んでいないジョブ: {len(left)} 個" + ("。訳を書いてから、もう一度取り込む" if left
                                                else "。次: retranslate-export をもう一度動かす"))


# 配る時のラベルの優先の順。pack-human は人が訳したリソースパック、pack-machine は機械が訳したリソースパック
# （`tools/import_pack.py` で取り込む）。Rust の版（`server/src/main.rs`）と同じにする
SERVE_LABELS = ["pack-human", "claude-code", "pack-machine", "claude-haiku-5-5", "tr→nano→mini", "sarashina3.2-mini-thinking", "nano→mini"]
SERVE_WHOLE = ["claude-code"]


def cmd_serve(db, args):
    from . import server
    db.close()
    cfg = server.Config(
        db_path=args.db, labels=args.labels, whole=args.whole, trust_cf=args.trust_cf,
        bundle_per_min=args.bundle_per_min, lookup_per_min=args.lookup_per_min,
        request_per_min=args.request_per_min, new_jars_per_day=args.new_jars_per_day, max_queued=args.max_queued)
    httpd = server.make_server(cfg, args.host, args.port)
    print(f"http://{args.host}:{args.port}/ で待っている（止めるには Ctrl+C）。配るラベルの順: {'、'.join(cfg.labels)}",
          flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def cmd_work(db, args):
    from . import fetch, worker
    db.close()
    db = connect(args.db, shared=True)
    if args.once and not db.execute("SELECT 1 FROM requests WHERE state IN ('queued', 'working') LIMIT 1").fetchone():
        db.close()  # 依頼が無い。何も出さずに終わる（タイマーで繰り返し起動する時に、記録を埋めない）
        return
    llm.load_env(os.path.join(ROOT, ".env"))
    state = worker.State(args.state_file or os.path.join(args.fetch_dir, "worker-state.json"))
    spot = worker.Spot(
        cmd_translate, claude_model=args.claude_model, claude_effort=args.claude_effort, plain=args.plain,
        claude_label=args.claude_label, sarashina_label=args.sarashina_label, daily_usd=args.daily_usd,
        cooldown=args.cooldown, use_claude=not args.no_claude, use_sarashina=not args.no_sarashina,
        served_labels=args.labels, state=state)
    print(f"列を回す。その場の翻訳: "
          + ("Claude は使わない" if args.no_claude else
             f"{args.claude_model}（effort {args.claude_effort}、1 日 {args.daily_usd} ドルまで、"
             f"下ごしらえ{'なし' if args.plain else 'あり'}）")
          + "、" + ("Sarashina は使わない" if args.no_sarashina else f"残りは Sarashina（{args.sarashina_label}）"),
          flush=True)
    fetchers = [fetch.LocalJars(args.jars_dir)]
    if not args.no_modrinth:
        fetchers.append(fetch.Modrinth(
            args.fetch_dir, user_agent=args.user_agent or fetch.USER_AGENT, max_bytes=int(args.max_jar_mb * fetch.MB),
            daily_bytes=int(args.fetch_daily_mb * fetch.MB), interval=args.fetch_interval))
    print("jar の取り方: 手元のフォルダー（" + args.jars_dir + "）"
          + ("だけ" if args.no_modrinth else
             f" → Modrinth（1 個 {args.max_jar_mb:g} MB まで、1 日 {args.fetch_daily_mb:g} MB まで）"), flush=True)
    try:
        worker.run_forever(db, fetch.Chain(fetchers), spot, args.labels, once=args.once, gate=worker.Gate(state=state))
    except KeyboardInterrupt:
        pass
    finally:
        db.close()


def main():
    p = argparse.ArgumentParser(prog="mctl")
    p.add_argument("--db", default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ingest", help="jar とクエストの原文を取り込む")
    a.add_argument("--jars", action="append", help="jar が入ったフォルダー")
    a.add_argument("--quests", action="append", help="FTB Quests の en_us.snbt")
    a.add_argument("--legacy-quests", action="append",
                   help="FTB Quests 2001 系まで（Minecraft 1.20.1 まで）の quests フォルダー。文がクエストのファイルに直接入っている形")
    a.add_argument("--quest-defs", action="append",
                   help="FTB Quests の章の定義（quests/chapters）が入ったフォルダー。クエストごとに扱う MOD を取り込む")
    sub.add_parser("stats", help="名前空間ごとの、訳が要る量")
    a = sub.add_parser("sample", help="読み比べ用の見本を選ぶ")
    a.add_argument("--name", default="pilot")
    a = sub.add_parser("translate", help="Claude で訳す（費用がかかる）")
    a.add_argument("--model", required=True)
    a.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])
    a.add_argument("--set", help="見本の名前。指定すると、その見本だけを訳す")
    a.add_argument("--ns", help="名前空間。指定すると、その MOD の訳が要る分だけを訳す")
    a.add_argument("--limit", type=int)
    a.add_argument("--max-entries", type=int, default=60)
    a.add_argument("--max-chars", type=int, default=6000)
    a.add_argument("--names-max-entries", type=int, default=60,
                   help="物の名前と語句を訳す時の、1 回の数（本体の --max-entries とは別。分けるほど表記が揺れる）")
    a.add_argument("--names-max-chars", type=int, default=6000)
    a.add_argument("--dry-run", action="store_true", help="API を呼ばずに、送る中身を見る")
    a.add_argument("--show", type=int, default=1500)
    a.add_argument("--show-batches", type=int, default=1, help="--dry-run で中身を見る回の数")
    a.add_argument("--names-model", help="文に出てくる物の名前と、記号に囲まれた語句を先に訳すモデル（指定しなければ --model と同じ）。"
                                         "訳はそのモデルの名前で記録して、ほかの実行でも使い回す")
    a.add_argument("--no-names", action="store_true", help="物の名前と、記号に囲まれた語句を先に訳さない")
    a.add_argument("--only-names", action="store_true", help="物の名前と、記号に囲まれた語句だけを訳して止まる")
    a.add_argument("--label", help="訳を記録する時の名前（付けなければモデル名）。同じ名前で別のモデルを続けて流すと、"
                                   "前のモデルで検査を通らなかった原文だけを訳す")
    a.add_argument("--translate-min-chars", type=int, default=100,
                   help="翻訳専用の API（sarashina3.2-translate）に回す原文の、LLM に渡す文字数の下限。"
                        "このモデルでは、記号が無くてこの長さ以上の原文だけを訳す")
    a.add_argument("--style", default="polite", choices=["auto", "plain", "polite"],
                   help="翻訳専用の API の文体（polite = です・ます、plain = だ・である、auto = API に任せる）。"
                        "ほかのモデルの文体はプロンプトで です・ます に決めてある")
    a.add_argument("--no-fallback", action="store_true", help="断られた時に別のモデルへ回さない")
    a.add_argument("--plain", action="store_true",
                   help="下ごしらえをしない（記号を目印にせず、用語集も使わず、原文をそのまま渡す）。"
                        "返ってきた後の検査は同じ。Claude のモデルだけ")
    a.add_argument("--done-labels", nargs="+",
                   help="ここに書いたラベルで検査を通った訳がある原文は訳さない")
    a = sub.add_parser("compare", help="読み比べの表（HTML）を作る")
    a.add_argument("--set", default="pilot")
    a.add_argument("--out", default=os.path.join(ROOT, "out", "compare-pilot.html"))
    a.add_argument("--models", nargs="+", help="並べる列（訳を記録した時の名前）。指定しなければ全部")
    a = sub.add_parser("pack", help="リソースパックを作る")
    a.add_argument("--models", nargs="+", required=True, help="使うモデル。先に書いたものを優先する")
    a.add_argument("--out", default=os.path.join(ROOT, "out", "mctl-ja.zip"))
    a.add_argument("--ns", nargs="+", help="入れる MOD の名前空間。指定しなければ、訳がある MOD を全部入れる")
    a.add_argument("--whole", nargs="+", help="MOD 単位で切り替えるラベル。その MOD の訳が全部そろうまでは使わない"
                                              "（Claude Code で訳し直したラベルに使う）")
    a = sub.add_parser("retranslate-export", help="Claude Code で訳し直すジョブを書き出す（手順は RETRANSLATE.md）")
    a.add_argument("--ns", help="訳し直す MOD の名前空間")
    a.add_argument("--set", help="見本の名前（試す時に使う）")
    a.add_argument("--label", default=retranslate.DEFAULT_LABEL, help="訳を記録する時の名前")
    a.add_argument("--dir", default=RETRANSLATE_DIR, help="ジョブを置くフォルダー")
    a.add_argument("--base", nargs="+", help="今配っているラベル（先に書いたものを優先）。クエストの文に入れる"
                                             "物の名前のうち、まだ訳し直していない MOD の分に使う")
    a.add_argument("--limit", type=int, help="対象の先頭からこの数の原文だけを訳し直す（試す時に使う。"
                                             "何度書き出しても同じ原文が対象）")
    a.add_argument("--max-entries", type=int, default=60)
    a.add_argument("--max-chars", type=int, default=6000)
    a = sub.add_parser("retranslate-import", help="Claude Code が書いた訳を検査して取り込む")
    a.add_argument("--dir", default=RETRANSLATE_DIR)
    a.add_argument("--served-model", required=True, help="訳したモデルの名前（記録に残す）")
    a = sub.add_parser("serve", help="API のサーバーを動かす（訳を配る・依頼を列に入れる。訳すのは work）")
    a.add_argument("--host", default="127.0.0.1", help="待つアドレス。既定はこのPCの中だけ")
    a.add_argument("--port", type=int, default=8787)
    a.add_argument("--labels", nargs="+", default=SERVE_LABELS, help="配る時のラベルの優先の順")
    a.add_argument("--whole", nargs="*", default=SERVE_WHOLE, help="MOD 単位で切り替えるラベル")
    a.add_argument("--trust-cf", action="store_true",
                   help="CF-Connecting-IP を呼び出し元の IP として信じる（Cloudflare のトンネルの後ろに置く時だけ）")
    a.add_argument("--bundle-per-min", type=int, default=600, help="1 つの IP が 1 分に束を取れる回数")
    a.add_argument("--lookup-per-min", type=int, default=30, help="1 つの IP が 1 分に訳を引ける回数")
    a.add_argument("--request-per-min", type=int, default=6, help="1 つの IP が 1 分に依頼を出せる回数")
    a.add_argument("--new-jars-per-day", type=int, default=600, help="1 つの IP が 1 日に新しく列に入れられる jar の数")
    a.add_argument("--max-queued", type=int, default=5000, help="待っている依頼の全体の上限")
    a = sub.add_parser("work", help="依頼の列を回して、その場の翻訳をする（費用がかかることがある）")
    a.add_argument("--jars-dir", default=os.path.join(ROOT, "samples", "jars"),
                   help="頼まれた jar を探す手元のフォルダー（SHA1 が合うものを使う）")
    a.add_argument("--labels", nargs="+", default=SERVE_LABELS, help="配る時のラベル（残りの数え方に使う）")
    a.add_argument("--claude-model", default="claude-haiku-5-5")
    a.add_argument("--claude-effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])
    a.add_argument("--claude-label", help="Claude の訳を記録する時の名前（付けなければモデル名）")
    a.add_argument("--plain", action="store_true", help="Claude に下ごしらえをせずに渡す")
    a.add_argument("--sarashina-label", default="tr→nano→mini")
    a.add_argument("--daily-usd", type=float, default=25.0, help="その場の翻訳で 1 日に使ってよい Claude の費用（ドル）")
    a.add_argument("--cooldown", type=float, default=3600.0, help="Claude が使えないと分かった後、試さない時間（秒）")
    a.add_argument("--no-claude", action="store_true", help="Claude を使わない（Sarashina だけ）")
    a.add_argument("--no-sarashina", action="store_true", help="Sarashina を使わない（Claude だけ）")
    a.add_argument("--once", action="store_true", help="今できる依頼が無くなったら終わる")
    a.add_argument("--state-file", default=None,
                   help="待ち（プロバイダーが使えない・取得を止めている）を覚えておくファイル。付けなければ --fetch-dir の中")
    a.add_argument("--no-modrinth", action="store_true", help="Modrinth から jar を取らない（手元のフォルダーだけ）")
    a.add_argument("--fetch-dir", default=os.path.join(ROOT, "data", "fetch"),
                   help="取ってきた jar を一時的に置くフォルダー（取り込んだら消す）")
    a.add_argument("--user-agent", default=None, help="Modrinth に送る User-Agent（付けなければ LangFillBot）")
    a.add_argument("--max-jar-mb", type=float, default=128.0, help="取りに行く jar の大きさの上限（MB）")
    a.add_argument("--fetch-daily-mb", type=float, default=4096.0, help="1 日にダウンロードしてよい量（MB）")
    a.add_argument("--fetch-interval", type=float, default=0.5, help="Modrinth への要求の間隔（秒）")
    args = p.parse_args()
    os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    db = connect(args.db)
    try:
        {"ingest": cmd_ingest, "stats": cmd_stats, "sample": cmd_sample, "translate": cmd_translate,
         "compare": cmd_compare, "pack": cmd_pack, "retranslate-export": cmd_retranslate_export,
         "retranslate-import": cmd_retranslate_import, "serve": cmd_serve, "work": cmd_work}[args.cmd](db, args)
    except llm.Fatal as ex:
        print(f"API に断られたので止める: {ex}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
