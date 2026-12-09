"""Claude Code での訳し直し（`RETRANSLATE.md`）を、たくさんの MOD にまとめてかける時の道具。

MOD（名前空間）ごとにジョブのフォルダーを分けて、書き出しと取り込みをまとめて行う。訳すのは今までどおり
Claude Code のサブエージェントで、このスクリプトは LLM を呼ばない。

    python tools/retranslate_batch.py status --root out/retranslate-all
    python tools/retranslate_batch.py export --root out/retranslate-all --base "nano→mini" sarashina3.2-mini-thinking
    python tools/retranslate_batch.py import --root out/retranslate-all --served-model <訳したモデルの ID>

- export: まだ訳が残っている MOD ごとに、次の段（物の名前 → 語句 → 本体）のジョブを `<root>/<名前空間>/` に書き出す。
  取り込んでいないジョブが残っている MOD は、書き出さずにそのジョブをもう一度並べる。
  サブエージェントに渡す組（ジョブをいくつかまとめたもの）を `<root>/round.json` に書く
  （同じ中身の短い形が `<root>/round-specs.json`）
- import: 訳の書かれたジョブを、MOD ごとに検査して取り込む
- status: MOD ごとの、残っている原文の数

MOD の文を訳す時に使う名前は、その MOD のものと、親の MOD 自身の訳だけなので、MOD どうしは順番に関係なく進められる。
クエスト（`ftbquests`）は対象にしない（MOD を訳し終えてから、`mctl retranslate-export --ns ftbquests` で別に行う）。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mctl import ingest, retranslate  # noqa: E402
from mctl.__main__ import DEFAULT_DB, VANILLA_DIR  # noqa: E402
from mctl.glossary import Glossary  # noqa: E402
from mctl.plan import LOCALE, PENDING_SQL  # noqa: E402
from mctl.store import NEEDS_SQL, connect  # noqa: E402


def left_by_namespace(db, label):
    """MOD（名前空間）ごとの、まだ label の訳が無い原文の数と文字数。"""
    rows = db.execute(
        f"""SELECT s.ns, COUNT(*) AS n, SUM(length(s.src_text)) AS chars FROM strings s
            WHERE s.kind = 'lang' AND s.ns <> :quest AND {NEEDS_SQL} AND {PENDING_SQL}
              AND s.id IN (SELECT string_id FROM string_sources)
            GROUP BY s.ns ORDER BY s.ns""", {"locale": LOCALE, "model": label, "quest": ingest.QUEST_NS})
    return {r["ns"]: (r["n"], r["chars"]) for r in rows}


def folder_of(root, ns):
    if not ns or any(c in ns for c in "/\\:") or ns.startswith("."):
        raise ValueError(f"名前空間の形が違う: {ns!r}")
    return os.path.join(root, ns)


def untranslated(folder):
    """取り込んでいないジョブのうち、訳がまだ書かれていないもの。"""
    jobs_dir = os.path.join(folder, "jobs")
    return [name for name in retranslate.waiting_jobs(folder)
            if not os.path.isfile(os.path.join(jobs_dir, name + ".out.json"))]


def job_size(folder, name):
    return os.path.getsize(os.path.join(folder, "jobs", name + ".in.json"))


def stage_of(folder, name):
    with open(os.path.join(folder, "meta", name + ".json"), encoding="utf-8") as f:
        return json.load(f)["stage"]


def make_groups(root, per_ns, max_jobs, max_bytes):
    """サブエージェント 1 つに渡す組を作る。同じ MOD のジョブは番号の順に同じ組へ入れ、小さい MOD はいくつかまとめる。

    組の形: {"chain": 名前空間か None, "jobs": [{"ns", "stage", "job", "in", "out"}], "prompt": prompt.md の場所}
    chain が同じ組は、順番に（前の組が終わってから）動かす: 物の名前の段で、同じ MOD の表記をそろえるため。
    """
    def entry(ns, name):
        folder = folder_of(root, ns)
        base = os.path.join(folder, "jobs", name).replace("\\", "/")
        return {"ns": ns, "stage": stage_of(folder, name), "job": name, "in": base + ".in.json", "out": base + ".out.json",
                "prompt": os.path.join(folder, "prompt.md").replace("\\", "/"), "bytes": job_size(folder, name)}

    groups, small = [], []
    for ns, names in sorted(per_ns.items()):
        entries = [entry(ns, name) for name in names]
        if len(entries) == 1 and entries[0]["bytes"] <= max_bytes // 3:
            small.append(entries[0])
            continue
        part, size = [], 0
        chained = entries[0]["stage"] == "names" and len(entries) > 1
        for e in entries:
            if part and (len(part) >= max_jobs or size + e["bytes"] > max_bytes):
                groups.append({"chain": ns if chained else None, "jobs": part})
                part, size = [], 0
            part.append(e)
            size += e["bytes"]
        if part:
            groups.append({"chain": ns if chained else None, "jobs": part})
    part, size = [], 0
    for e in small:
        if part and (len(part) >= max_jobs or size + e["bytes"] > max_bytes):
            groups.append({"chain": None, "jobs": part})
            part, size = [], 0
        part.append(e)
        size += e["bytes"]
    if part:
        groups.append({"chain": None, "jobs": part})
    return groups


def short_specs(groups):
    """組を短い形にする（ワークフローなどに引数で渡す用）。1 つの組は {"c": chain か "", "s": "名前空間:1-4;名前空間:2"}。"""
    out = []
    for g in groups:
        per = {}
        for j in g["jobs"]:
            per.setdefault(j["ns"], []).append(int(j["job"]))
        parts = []
        for ns, nums in per.items():
            nums.sort()
            runs, start, prev = [], nums[0], nums[0]
            for n in nums[1:]:
                if n != prev + 1:
                    runs.append((start, prev))
                    start = n
                prev = n
            runs.append((start, prev))
            parts.append(ns + ":" + ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs))
        out.append({"c": g["chain"] or "", "s": ";".join(parts)})
    return out


def cmd_status(db, args):
    left = left_by_namespace(db, args.label)
    total_n = sum(n for n, _ in left.values())
    total_chars = sum(c for _, c in left.values())
    for ns, (n, chars) in sorted(left.items(), key=lambda kv: -kv[1][1])[:args.top]:
        waiting = retranslate.waiting_jobs(folder_of(args.root, ns)) if os.path.isdir(folder_of(args.root, ns)) else []
        print(f"  {ns}: 原文 {n} 個、{chars} 文字" + (f"、取り込み待ちのジョブ {len(waiting)} 個" if waiting else ""))
    print(f"残っている MOD {len(left)} 個、原文 {total_n} 個、{total_chars} 文字")


def cmd_export(db, args):
    glossary = Glossary(VANILLA_DIR)
    left = left_by_namespace(db, args.label)
    targets = [ns for ns in (args.ns or sorted(left)) if ns in left or os.path.isdir(folder_of(args.root, ns))]
    if args.max_namespaces:
        targets = targets[:args.max_namespaces]
    per_ns, stages, direct = {}, {}, 0
    for ns in targets:
        folder = folder_of(args.root, ns)
        if retranslate.waiting_jobs(folder):
            names = untranslated(folder)  # 訳が書かれていて取り込みを待っているジョブは、並べない
            if names:
                per_ns[ns] = names
                stages[stage_of(folder, names[0])] = stages.get(stage_of(folder, names[0]), 0) + len(names)
            continue
        if ns not in left:
            continue
        r = retranslate.export_stage(db, glossary, folder, args.label, None, ns, None, args.base or (),
                                     args.max_entries, args.max_chars)
        direct += r["direct"]
        if r["jobs"]:
            per_ns[ns] = r["jobs"]
            stages[r["stage"]] = stages.get(r["stage"], 0) + len(r["jobs"])
    groups = make_groups(args.root, per_ns, args.group_jobs, args.group_bytes)
    os.makedirs(args.root, exist_ok=True)
    with open(os.path.join(args.root, "round.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"groups": groups}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(args.root, "round-specs.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(short_specs(groups), f, ensure_ascii=False, separators=(",", ":"))
    jobs = sum(len(names) for names in per_ns.values())
    print(f"LLM を呼ばずに決まった原文 {direct} 個を保存した")
    print(f"MOD {len(per_ns)} 個、ジョブ {jobs} 個（" + "、".join(f"{retranslate.STAGES[k]} {v}" for k, v in stages.items())
          + f"）、組 {len(groups)} 個。{os.path.join(args.root, 'round.json')} に書いた")
    if not jobs:
        after = left_by_namespace(db, args.label)
        print("残りなし: 訳し直しは終わった" if not after else f"書き出す物が無い（残っている MOD {len(after)} 個）")


def cmd_import(db, args):
    glossary = Glossary(VANILLA_DIR)
    total = {"ok": 0, "same": 0, "rejected": 0, "failed": 0}
    bad, waiting, done = [], 0, 0
    for ns in sorted(os.listdir(args.root)):
        folder = os.path.join(args.root, ns)
        if not os.path.isdir(folder) or not retranslate.waiting_jobs(folder):
            continue
        reports, tally = retranslate.import_jobs(db, glossary, folder, args.served_model)
        for k in total:
            total[k] += tally[k]
        for name, text in reports:
            if text == "訳がまだ無い":
                waiting += 1
            elif "出力が読めない" in text:
                bad.append(f"{ns}/{name}: {text}")
            else:
                done += 1
    for line in bad:
        print("  " + line)
    print(f"取り込んだジョブ {done} 個: " + "、".join(f"{k} {v}" for k, v in total.items()))
    print(f"出力が読めないジョブ {len(bad)} 個、訳がまだ無いジョブ {waiting} 個")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("status", "export", "import"):
        a = sub.add_parser(name)
        a.add_argument("--root", required=True, help="MOD ごとのジョブのフォルダーを置く場所")
        a.add_argument("--label", default=retranslate.DEFAULT_LABEL)
        if name == "status":
            a.add_argument("--top", type=int, default=15)
        if name == "export":
            a.add_argument("--ns", nargs="+", help="対象の MOD（書かなければ、残っている MOD の全部）")
            a.add_argument("--max-namespaces", type=int, help="対象の先頭からこの数の MOD だけ")
            a.add_argument("--base", nargs="+")
            a.add_argument("--max-entries", type=int, default=60)
            a.add_argument("--max-chars", type=int, default=6000)
            a.add_argument("--group-jobs", type=int, default=6, help="サブエージェント 1 つに渡すジョブの数の上限")
            a.add_argument("--group-bytes", type=int, default=90_000, help="サブエージェント 1 つに渡すジョブの大きさの上限")
        if name == "import":
            a.add_argument("--served-model", required=True)
    args = ap.parse_args()
    db = connect(args.db)
    {"status": cmd_status, "export": cmd_export, "import": cmd_import}[args.cmd](db, args)


if __name__ == "__main__":
    main()
