"""Python の版（`mctl serve`）と Rust の版（`server/`）に同じ要求を送って、答えが同じかを確かめる。

    python tools/compare_servers.py --db data/store.sqlite --rust <langfill-server の実行ファイル>

DB はコピーを 2 つ作って使う（元の DB には書かない）。両方のサーバーをこのスクリプトが起動して、終わったら止める。
比べるのは、状態・本文（1 バイトずつ）・ETag などのヘッダーと、終わった後の依頼の列（`requests` 表）。
サーバーが動いている間に、ほかの接続が訳を書き換えた時に、両方の答えが同じに変わることも見る。
違いが無ければ終了コード 0。Rust の版を入れ替える前に、動かす先のマシンで通す。

違ってよい所（比べない）: Date と Server、304 の Content-Length、対応していないメソッドへの答えの本文。
"""
import argparse
import http.client
import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEADERS = ["ETag", "Cache-Control", "Content-Type", "Retry-After", "Connection"]
RESET = "接続が切れた"


def snapshot(src, dst):
    """動いている DB からでも、壊れていないコピーを作る。"""
    a = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    b = sqlite3.connect(dst)
    a.backup(b)
    a.close()
    b.close()


def sha(n):
    return "%040x" % n


def seed(path, ready, partial):
    """依頼の列に、状態と古さの違う行を入れておく（両方のコピーに同じものを入れる）。"""
    db = sqlite3.connect(path)
    db.execute("DELETE FROM requests")
    rows = [
        (sha(0xA1), "queued", 0), (sha(0xA2), "working", 0),
        (sha(0xA3), "done", 1), (sha(0xA4), "done", 30), (sha(0xA5), "failed", 1), (sha(0xA6), "failed", 30),
        (sha(0xA7), "unavailable", 1), (sha(0xA8), "unavailable", 24 * 6), (sha(0xA9), "unavailable", 24 * 8),
    ]
    # 束がある jar（訳が途中）にも、済んだ・失敗した・待っている行を付ける
    for jar, (state, hours) in zip(partial, [("done", 1), ("done", 30), ("failed", 1), ("queued", 0), ("working", 0),
                                             ("unavailable", 1)]):
        rows.append((jar, state, hours))
    for jar in ready[:1]:
        rows.append((jar, "unavailable", 1))
    for jar, state, hours in rows:
        db.execute("""INSERT INTO requests(jar_sha1, locale, state, hits, tries, note, updated)
                      VALUES (?, 'ja_jp', ?, 3, 2, 'seed', datetime('now', ?))""", (jar, state, f"-{hours} hours"))
    db.commit()
    db.close()
    return [r[0] for r in rows]


class Server:
    def __init__(self, name, command, port, cwd=None):
        self.name, self.port = name, port
        self.proc = subprocess.Popen(command, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                return
            except OSError:
                if self.proc.poll() is not None or time.time() > deadline:
                    self.stop()
                    raise SystemExit(f"{name} のサーバーが起動しない: {' '.join(command)}")
                time.sleep(0.1)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def call(self, method, path, body=None, headers=None):
        """返すのは (状態, 比べるヘッダー, 本文)。接続が切れた時は (RESET, {}, b"")。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            data = r.read()
            return r.status, {h: r.getheader(h) for h in HEADERS}, data
        except (ConnectionError, http.client.HTTPException, socket.timeout):
            return RESET, {}, b""
        finally:
            conn.close()

    def raw(self, text):
        """ヘッダーを自分で書いた要求を送る。返すのは (状態, {}, 本文)。"""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        try:
            s.sendall(text)
            data = b""
            while True:
                part = s.recv(65536)
                if not part:
                    break
                data += part
        except OSError:
            return RESET, {}, b""
        finally:
            s.close()
        head, _, body = data.partition(b"\r\n\r\n")
        try:
            return int(head.split(b" ")[1]), {}, body
        except (IndexError, ValueError):
            return RESET, {}, b""


class Compare:
    def __init__(self, py, rs):
        self.py, self.rs, self.same, self.diff, self.reset, self.seen = py, rs, 0, [], 0, {}

    def check(self, label, a, b, status_only=False):
        if RESET in (a[0], b[0]):
            # 断られた POST は、答えを読む前に接続が切れることがある（どちらの版でも起きる）。数えるだけ
            self.reset += 1
            return a
        self.seen[a[0]] = self.seen.get(a[0], 0) + 1
        if a[0] == b[0] and (status_only or (a[1] == b[1] and a[2] == b[2])):
            self.same += 1
            return a
        note = [f"状態 {a[0]} / {b[0]}"]
        note += [f"{h}: {a[1].get(h)!r} / {b[1].get(h)!r}" for h in HEADERS if a[1].get(h) != b[1].get(h)]
        if a[2] != b[2]:
            at = next((i for i, (x, y) in enumerate(zip(a[2], b[2])) if x != y), min(len(a[2]), len(b[2])))
            note.append(f"本文 {len(a[2])} / {len(b[2])} バイト、{at} バイト目から違う: "
                        f"{a[2][max(0, at - 30):at + 40]!r} / {b[2][max(0, at - 30):at + 40]!r}")
        self.diff.append(f"{label}: " + "、".join(note))
        return a

    def call(self, label, method, path, body=None, headers=None, status_only=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return self.check(label, self.py.call(method, path, body, headers), self.rs.call(method, path, body, headers),
                          status_only)

    def raw(self, label, text):
        return self.check(label, self.py.raw(text), self.rs.raw(text))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=os.path.join(ROOT, "data", "store.sqlite"))
    ap.add_argument("--rust", required=True, help="langfill-server の実行ファイル")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--ports", nargs=2, type=int, default=[18787, 18788])
    ap.add_argument("--bundles", type=int, default=0, help="比べる束の数（0 は全部）")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    work = tempfile.mkdtemp(prefix="langfill-compare-")
    a, b = os.path.join(work, "python.sqlite"), os.path.join(work, "rust.sqlite")
    snapshot(args.db, a)
    # 表やインデックスを今の形にしてから比べる（本番でも、DB は mctl が先に開く。Rust の版は作らない）
    sys.path.insert(0, ROOT)
    from mctl.store import connect
    connect(a).close()
    shutil.copyfile(a, b)
    db = sqlite3.connect(a)
    labels = ["claude-code", "claude-haiku-5-5", "tr→nano→mini", "sarashina3.2-mini-thinking", "nano→mini"]
    jars = [r[0] for r in db.execute("SELECT sha1 FROM sources WHERE kind = 'jar' ORDER BY sha1")]
    quests = db.execute("SELECT ns, key, src_hash FROM strings WHERE kind = 'quest' ORDER BY key").fetchall()
    langs = db.execute("SELECT ns, key, src_hash FROM strings WHERE kind = 'lang' ORDER BY id").fetchall()
    db.close()
    rng = random.Random(20261209)
    print(f"DB: jar {len(jars)} 個、クエストの文 {len(quests)} 個、lang の文 {len(langs)} 個")

    def start(extra):
        py = Server("Python", [args.python, "-m", "mctl", "--db", a, "serve", "--port", str(args.ports[0])] + extra,
                    args.ports[0], cwd=ROOT)
        try:
            rs = Server("Rust", [args.rust, "--db", b, "--port", str(args.ports[1])] + extra, args.ports[1])
        except SystemExit:
            py.stop()
            raise
        return py, rs

    total_diff, total_same, total_reset = [], 0, 0

    def finish(c, title):
        nonlocal total_same, total_reset
        c.py.stop()
        c.rs.stop()
        total_diff.extend(f"[{title}] {d}" for d in c.diff)
        total_same += c.same
        total_reset += c.reset
        seen = "、".join(f"{k}: {v}" for k, v in sorted(c.seen.items()))
        print(f"{title}: 同じ {c.same}、違う {len(c.diff)}、接続が切れた {c.reset}（状態ごとの数 {seen}）")

    def items(rows):
        return [{"ns": ns, "key": key, "h": h} for ns, key, h in rows]

    try:
        # ---- 1: ふつうの上限より広げて、答えの中身を比べる
        c = Compare(*start(["--bundle-per-min", "1000000", "--lookup-per-min", "1000000", "--request-per-min", "1000000",
                            "--new-jars-per-day", "1000000"]))
        # 束がそろっている jar と途中の jar を調べて、依頼の列に行を入れる（サーバーが動く前の DB と同じ中身で）
        states = {}
        for jar in jars:
            st, _, body = c.rs.call("GET", f"/v1/bundle/ja_jp/{jar}.json")
            if st == 200:
                states[jar] = json.loads(body)["complete"] >= 1.0
        ready = [j for j in jars if states.get(j)]
        partial = [j for j in jars if states.get(j) is False]
        c.py.stop()
        c.rs.stop()
        seeded = seed(a, ready, partial)
        seed(b, ready, partial)
        c = Compare(*start(["--bundle-per-min", "1000000", "--lookup-per-min", "1000000", "--request-per-min", "1000000",
                            "--new-jars-per-day", "1000000"]))

        for method, path in [("GET", "/v1/health"), ("HEAD", "/v1/health"), ("GET", "/v1/health?x=1"), ("GET", "/"),
                             ("GET", "/v1/nope"), ("GET", "/v1/bundle/ja_jp"), ("GET", "/v1/bundle/ja_jp/x/y.json"),
                             ("GET", "/v1/lookup"), ("HEAD", "/v1/nope")]:
            c.call(f"{method} {path}", method, path)
        c.call("POST 知らない所", "POST", "/v1/nope", {"a": 1})
        c.call("PUT", "PUT", "/v1/health", status_only=True)
        c.call("DELETE", "DELETE", "/v1/bundle/ja_jp/x.json", status_only=True)

        took = {"Python": 0.0, "Rust": 0.0}
        chosen = jars if not args.bundles else jars[:args.bundles]
        for jar in chosen:
            path = f"/v1/bundle/ja_jp/{jar}.json"
            t0 = time.perf_counter()
            x = c.py.call("GET", path)
            t1 = time.perf_counter()
            y = c.rs.call("GET", path)
            took["Python"] += t1 - t0
            took["Rust"] += time.perf_counter() - t1
            c.check(f"束 {jar[:8]}", x, y)
            if x[0] == 200:
                c.call(f"束 {jar[:8]} の 304", "GET", path, headers={"If-None-Match": x[1]["ETag"]})
        print(f"束 {len(chosen)} 個にかかった時間: Python {took['Python']:.1f} 秒、Rust {took['Rust']:.1f} 秒")
        if chosen:
            c.call("束の HEAD", "HEAD", f"/v1/bundle/ja_jp/{chosen[0]}.json")
            c.call("束の ETag が違う", "GET", f"/v1/bundle/ja_jp/{chosen[0]}.json", headers={"If-None-Match": '"x"'})
            c.call("束の URL にクエリー", "GET", f"/v1/bundle/ja_jp/{chosen[0]}.json?v=1")
            for locale in ["JA_JP", "x", "en_us", "fr_fr", "ja_jp_x", "ja%5Fjp"]:
                c.call(f"束の言語 {locale}", "GET", f"/v1/bundle/{locale}/{chosen[0]}.json")
        for name in [sha(0xDEAD), sha(0xDEAD).upper(), "abc", sha(1)[:39], sha(1) + "0", "%41" * 40]:
            c.call(f"束の SHA1 {name[:12]}", "GET", f"/v1/bundle/ja_jp/{name}.json")

        def lookup(label, body, **kw):
            return c.call(label, "POST", "/v1/lookup", body, **kw)

        for start_at in range(0, len(quests), 2000):
            body = {"locale": "ja_jp", "items": items(quests[start_at:start_at + 2000])}
            x = lookup(f"クエスト {start_at}〜", body)
            if x[0] == 200:
                lookup(f"クエスト {start_at}〜 の 304", body, headers={"If-None-Match": x[1]["ETag"]})
                lookup(f"クエスト {start_at}〜 の ETag が違う", body, headers={"If-None-Match": '"0123456789abcdef"'})
        for n in range(6):
            lookup(f"lang の見本 {n}", {"locale": "ja_jp", "items": items(rng.sample(langs, min(2000, len(langs))))})
        some = rng.sample(quests, min(50, len(quests))) + rng.sample(langs, min(50, len(langs)))
        wrong = [(ns, key, "%064x" % rng.getrandbits(256)) for ns, key, _ in some]
        lookup("ハッシュが違う", {"locale": "ja_jp", "items": items(wrong)})
        lookup("同じキーを 2 回と、違うハッシュ", {"locale": "ja_jp", "items": items(some + some[:10] + wrong[:10])})
        lookup("知らない名前空間", {"locale": "ja_jp", "items": items([("nope", "a.b", "0" * 64), ("日本語", "鍵\n\"\\", "f" * 64)])})
        lookup("空の一覧", {"locale": "ja_jp", "items": []})
        one = items(some[:1])[0]
        bad = {
            "一覧でない": {"locale": "ja_jp", "items": {"a": 1}}, "一覧が無い": {"locale": "ja_jp"},
            "2001 個": {"locale": "ja_jp", "items": [one] * 2001}, "2000 個": {"locale": "ja_jp", "items": [one] * 2000},
            "h が無い": {"locale": "ja_jp", "items": [{"ns": "a", "key": "b"}]},
            "h が大文字": {"locale": "ja_jp", "items": [dict(one, h=one["h"].upper())]},
            "h が短い": {"locale": "ja_jp", "items": [dict(one, h=one["h"][:63])]},
            "h の後に改行": {"locale": "ja_jp", "items": [dict(one, h=one["h"] + "\n")]},
            "h が数字": {"locale": "ja_jp", "items": [dict(one, h=1)]},
            "ns が空": {"locale": "ja_jp", "items": [dict(one, ns="")]},
            "ns が 64 文字": {"locale": "ja_jp", "items": [dict(one, ns="あ" * 64)]},
            "ns が 65 文字": {"locale": "ja_jp", "items": [dict(one, ns="あ" * 65)]},
            "ns が文字列でない": {"locale": "ja_jp", "items": [dict(one, ns=None)]},
            "key が 400 文字": {"locale": "ja_jp", "items": [dict(one, key="k" * 400)]},
            "key が 401 文字": {"locale": "ja_jp", "items": [dict(one, key="k" * 401)]},
            "key が空": {"locale": "ja_jp", "items": [dict(one, key="")]},
            "項目が文字列": {"locale": "ja_jp", "items": ["x"]}, "項目に余計な値": {"locale": "ja_jp", "items": [dict(one, x=[1])]},
            "言語が無い": {"items": []}, "言語が数字": {"locale": 1, "items": []}, "言語の形が違う": {"locale": "JA", "items": []},
            "対応していない言語": {"locale": "en_us", "items": []}, "言語の後に改行": {"locale": "ja_jp\n", "items": []},
            "本文が一覧": [1, 2], "本文が文字列": "x",
        }
        for label, body in bad.items():
            lookup(f"訳を引く: {label}", body)
        for label, body in {"JSON でない": b"{", "UTF-8 でない": b'{"locale":"\xff"}', "空": b"", "BOM 付き": b'\xef\xbb\xbf{}',
                            "同じ名前が 2 回": b'{"locale":"en_us","locale":"ja_jp","items":[]}'}.items():
            lookup(f"訳を引く: {label}", body)
        c.raw("長さが書いていない", b"POST /v1/lookup HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        c.raw("長さが大きすぎる", b"POST /v1/lookup HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: 1000001\r\n\r\n{}")
        c.raw("長さがちょうど上限", b"POST /v1/lookup HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: 1000000\r\n\r\n"
              + b'{"locale":"ja_jp","items":[]}' + b" " * (1000000 - 29))

        def request(label, body, **kw):
            return c.call(label, "POST", "/v1/request", body, **kw)

        fresh = [sha(0xB000 + n) for n in range(40)]
        mixed = seeded + ready[:20] + partial[:20] + fresh[:20] + fresh[:5] + seeded[:3]
        rng.shuffle(mixed)
        request("依頼: いろいろ", {"locale": "ja_jp", "jars": mixed})
        request("依頼: 同じものをもう一度", {"locale": "ja_jp", "jars": mixed})
        request("依頼: 500 個", {"locale": "ja_jp", "jars": [sha(0xC000 + n) for n in range(500)]})
        request("依頼: 501 個", {"locale": "ja_jp", "jars": [sha(0xD000 + n) for n in range(501)]})
        request("依頼: 全部の jar", {"locale": "ja_jp", "jars": jars[:500]})
        for label, body in {
            "一覧でない": {"locale": "ja_jp", "jars": "x"}, "空の一覧": {"locale": "ja_jp", "jars": []},
            "一覧が無い": {"locale": "ja_jp"}, "文字列でない": {"locale": "ja_jp", "jars": [1]},
            "SHA1 が大文字": {"locale": "ja_jp", "jars": [sha(0xE1).upper()]},
            "SHA1 が短い": {"locale": "ja_jp", "jars": [sha(0xE2), "abc"]},
            "SHA1 の後に改行": {"locale": "ja_jp", "jars": [sha(0xE3) + "\n", sha(0xE3)]},
            "言語が無い": {"jars": [sha(0xE4)]}, "対応していない言語": {"locale": "en_us", "jars": [sha(0xE5)]},
        }.items():
            request(f"依頼: {label}", body)
        request("依頼: JSON でない", b"[")
        finish(c, "1 中身")

        def table(path):
            d = sqlite3.connect(path)
            rows = d.execute("""SELECT jar_sha1, locale, state, hits, tries, note, updated > datetime('now', '-5 minutes')
                                FROM requests ORDER BY jar_sha1, locale""").fetchall()
            d.close()
            return rows
        ta, tb = table(a), table(b)
        if ta == tb:
            print(f"依頼の列: 同じ（{len(ta)} 行）")
        else:
            only = [r for r in set(ta) ^ set(tb)][:6]
            total_diff.append(f"依頼の列が違う（Python {len(ta)} 行、Rust {len(tb)} 行）: {only}")

        # ---- 2: サーバーが動いている間に、ほかの接続が訳を書き換えた時（ワーカーや訳し直しの取り込みと同じ形）
        # Rust の版は「そろっていない所」を使い回すので、書き換えの後に Python の版と同じ答えに変わることを見る。
        # MOD 単位で切り替える単位は、取り込み元（jar）ごとの名前空間。1 つの jar の 1 つの名前空間の中で確かめる
        # （その jar にしか入っていない原文だけを使う。ほかの jar にも入っている原文は、そちらでそろっていれば配られ続ける）
        d = sqlite3.connect(a)
        whole = labels[0]
        alone = "(SELECT COUNT(*) FROM string_sources y WHERE y.string_id = s.id) = 1"
        top = d.execute(f"""SELECT x.source_id, s.ns, src.sha1, COUNT(*) FROM strings s
                            JOIN string_sources x ON x.string_id = s.id JOIN sources src ON src.id = x.source_id
                            JOIN translations t ON t.string_id = s.id
                            WHERE src.kind = 'jar' AND s.kind = 'lang' AND t.model = ? AND t.status = 'ok'
                              AND t.locale = 'ja_jp' AND {alone}
                            GROUP BY x.source_id, s.ns ORDER BY COUNT(*) DESC LIMIT 1""", (whole,)).fetchone()
        if top is None:
            print(f"2 書き換え: ラベル {whole} の訳が無いので飛ばす")
            d.close()
        else:
            source, ns, jar = top[0], top[1], (top[2],)
            rows = d.execute(f"""SELECT s.id, s.ns, s.key, s.src_hash FROM strings s
                                 JOIN string_sources x ON x.string_id = s.id AND x.source_id = ?
                                 JOIN translations t ON t.string_id = s.id
                                 WHERE s.ns = ? AND s.kind = 'lang' AND t.model = ? AND t.status = 'ok' AND {alone}
                                 GROUP BY s.id ORDER BY s.key LIMIT 1500""", (source, ns, whole)).fetchall()
            asked = [r[1:] for r in rows]
            victim = min(r[0] for r in rows)
            kept = d.execute("SELECT * FROM translations WHERE string_id = ? AND model = ?", (victim, whole)).fetchall()
            d.close()
            c = Compare(*start(["--bundle-per-min", "1000000", "--lookup-per-min", "1000000"]))
            body = {"locale": "ja_jp", "items": items(asked)}
            paths = [f"/v1/bundle/ja_jp/{jar[0]}.json"] if jar else []

            def write(sql, rows):
                for path in (a, b):
                    w = sqlite3.connect(path, timeout=30)
                    w.executemany(sql, rows)
                    w.commit()
                    w.close()

            def ask(when):
                got = [lookup(f"{when}: {ns} の訳を引く", body)]
                got += [c.call(f"{when}: {ns} の束", "GET", path) for path in paths]
                return got

            first = ask("書き換える前")
            lookup("書き換える前: 304", body, headers={"If-None-Match": first[0][1].get("ETag") or ""})
            # 1 つの原文から、MOD 単位で切り替えるラベルの訳を全部消す → その jar のその名前空間は「そろっていない」になる
            write("DELETE FROM translations WHERE string_id = ? AND model = ?", [(victim, whole)])
            second = ask("訳を消した後")
            lookup("訳を消した後: 前の ETag", body, headers={"If-None-Match": first[0][1].get("ETag") or ""})
            write("INSERT INTO translations VALUES (%s)" % ",".join("?" * len(kept[0])), kept)
            third = ask("訳を戻した後")
            if any(x[2] == y[2] for x, y in zip(first, second)):
                c.diff.append(f"{ns} の訳を消しても、Python の版の答えが変わらない（確かめになっていない）")
            if any(x[2] != y[2] for x, y in zip(first, third)):
                c.diff.append(f"{ns} の訳を戻しても、Python の版の答えが元に戻らない")
            finish(c, f"2 書き換え（{ns}、{len(asked)} 個）")

        # ---- 3: 上限（回数の制限・新しい jar の数）と、Cloudflare の後ろに置いた時の IP の見分け
        c = Compare(*start(["--bundle-per-min", "3", "--lookup-per-min", "2", "--request-per-min", "3",
                            "--new-jars-per-day", "5", "--trust-cf"]))
        for n in range(5):
            c.call(f"束の回数 {n + 1}", "GET", f"/v1/bundle/ja_jp/{jars[0]}.json")
        for n in range(2):
            c.call(f"別の IP の束 {n + 1}", "GET", f"/v1/bundle/ja_jp/{jars[0]}.json", headers={"CF-Connecting-IP": "203.0.113.9"})
        c.call("回数の制限の外の確認", "GET", "/v1/health")
        for n in range(4):
            lookup(f"訳を引く回数 {n + 1}", {"locale": "ja_jp", "items": []})
        lookup("別の IP で訳を引く", {"locale": "ja_jp", "items": []}, headers={"CF-Connecting-IP": "203.0.113.9"})
        request("新しい jar を 8 個（5 個まで）", {"locale": "ja_jp", "jars": [sha(0xF000 + n) for n in range(8)]})
        request("別の IP で新しい jar", {"locale": "ja_jp", "jars": [sha(0xF100 + n) for n in range(3)]},
                headers={"CF-Connecting-IP": "203.0.113.9"})
        request("上限の後の新しい jar", {"locale": "ja_jp", "jars": [sha(0xF200), sha(0xF000)]})
        request("依頼の回数 3", {"locale": "ja_jp", "jars": [sha(0xF300)]})
        request("依頼の回数 4（断られる）", {"locale": "ja_jp", "jars": [sha(0xF301)]})
        finish(c, "3 上限")

        # ---- 4: 待っている依頼の全体の上限
        c = Compare(*start(["--max-queued", "1", "--request-per-min", "100"]))
        request("列がいっぱい", {"locale": "ja_jp", "jars": [sha(0xF400), sha(0xA1)] + ready[:2] + partial[:2]})
        finish(c, "4 列の上限")
        ta, tb = table(a), table(b)
        if ta != tb:
            total_diff.append(f"上限の確認の後の依頼の列が違う: {[r for r in set(ta) ^ set(tb)][:6]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"合計: 同じ {total_same}、違う {len(total_diff)}、接続が切れた {total_reset}")
    for d in total_diff[:40]:
        print("  違い:", d)
    sys.exit(1 if total_diff else 0)


if __name__ == "__main__":
    main()
