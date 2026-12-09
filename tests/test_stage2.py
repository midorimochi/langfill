"""段 2（API のサーバーと、依頼の列を回すワーカー）のテスト。API は呼ばない。翻訳は偽物に差し替える。"""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mctl import bundle, ingest, llm, server, worker  # noqa: E402
from mctl.plan import pending  # noqa: E402
from mctl.store import connect, source_hash  # noqa: E402

LANG = {"item.demo.gear": "Iron Gear", "tooltip.demo.gear": "Turns %s times.", "gui.demo.unit": "RF/t"}


def make_jar(folder, name="demo.jar", lang=LANG, ns="demo"):
    path = os.path.join(folder, name)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"assets/{ns}/lang/en_us.json", json.dumps(lang))
    import hashlib
    return path, hashlib.sha1(open(path, "rb").read()).hexdigest()


def add_translation(db, key, text, label, status="ok"):
    sid = db.execute("SELECT id FROM strings WHERE key = ?", (key,)).fetchone()["id"]
    db.execute("INSERT INTO translations(string_id, locale, text, origin, model, status) VALUES (?, 'ja_jp', ?, 'model', ?, ?)",
               (sid, text, label, status))
    db.commit()


class Stage2Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "store.sqlite")
        self.db = connect(self.db_path, shared=True)
        self.addCleanup(self.db.close)
        self.jars = os.path.join(self.tmp.name, "jars")
        os.mkdir(self.jars)
        self.jar, self.sha1 = make_jar(self.jars)
        self.cfg = server.Config(db_path=self.db_path, labels=["claude", "sara"])


class BundleTest(Stage2Case):
    def test_bundle_has_only_checked_translations_with_source_hashes(self):
        self.assertIsNone(bundle.build(self.db, self.sha1, ["claude", "sara"]))   # まだ取り込んでいない jar
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "sara")
        add_translation(self.db, "tooltip.demo.gear", "%s 回まわる", "sara", status="rejected")  # 検査に落ちた訳は配らない
        add_translation(self.db, "gui.demo.unit", "RF/t", "sara", status="same")                # 英語のままが正しい
        b = bundle.build(self.db, self.sha1, ["claude", "sara"])
        self.assertEqual(b["entries"], {"demo": {"item.demo.gear": {"h": source_hash("Iron Gear"), "t": "鉄の歯車"}}})
        self.assertEqual((b["total"], b["done"], b["complete"]), (3, 2, 0.6667))
        # 先に書いたラベルの訳を優先する。訳が替わると版も変わる
        add_translation(self.db, "item.demo.gear", "鉄のギア", "claude")
        b2 = bundle.build(self.db, self.sha1, ["claude", "sara"])
        self.assertEqual(b2["entries"]["demo"]["item.demo.gear"]["t"], "鉄のギア")
        self.assertNotEqual(b["version"], b2["version"])

    def test_whole_label_is_switched_per_jar_not_per_namespace(self):
        """MOD 単位で切り替えるラベルの単位は、jar ごとの名前空間。
        同じ名前空間の別の jar（MOD の新しいバージョン）を取り込んでも、前の jar でそろえた訳は配り続ける。"""
        labels, whole = ["claude", "sara"], ["claude"]
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "claude")
        add_translation(self.db, "tooltip.demo.gear", "%s 回まわる", "claude")
        # まだそろっていない間は使わない
        self.assertEqual(bundle.build(self.db, self.sha1, labels, whole=whole)["entries"], {})
        add_translation(self.db, "gui.demo.unit", "RF/t", "claude", status="same")
        first = bundle.build(self.db, self.sha1, labels, whole=whole)
        self.assertEqual(sorted(first["entries"]["demo"]), ["item.demo.gear", "tooltip.demo.gear"])
        # 新しいバージョン: 原文が 2 つ増えた
        jar2, sha2 = make_jar(self.jars, "demo-2.jar", {**LANG, "item.demo.cog": "Steel Cog", "item.demo.axle": "Axle"})
        ingest.ingest_jar(self.db, jar2)
        add_translation(self.db, "item.demo.cog", "鋼の歯車", "claude")
        add_translation(self.db, "item.demo.cog", "スチールコグ", "sara")
        # 前の jar の束は変わらない
        self.assertEqual(bundle.build(self.db, self.sha1, labels, whole=whole), first)
        # 新しい jar の束: 前の jar にもある原文は前の jar でそろっているので使う。
        # 新しい jar にしか無い原文は、新しい jar がそろうまで使わない（ほかのラベルの訳を配る）
        second = bundle.build(self.db, sha2, labels, whole=whole)["entries"]["demo"]
        self.assertEqual({k: v["t"] for k, v in second.items()},
                         {"item.demo.gear": "鉄の歯車", "tooltip.demo.gear": "%s 回まわる", "item.demo.cog": "スチールコグ"})
        ask = [{"ns": "demo", "key": key, "h": source_hash(text)}
               for key, text in (("item.demo.gear", "Iron Gear"), ("item.demo.cog", "Steel Cog"))]
        self.assertEqual({f["key"]: f["t"] for f in bundle.lookup(self.db, ask, labels, whole=whole)},
                         {"item.demo.gear": "鉄の歯車", "item.demo.cog": "スチールコグ"})
        # 新しい jar もそろった
        add_translation(self.db, "item.demo.axle", "車軸", "claude")
        second = bundle.build(self.db, sha2, labels, whole=whole)["entries"]["demo"]
        self.assertEqual((second["item.demo.cog"]["t"], second["item.demo.axle"]["t"]), ("鋼の歯車", "車軸"))

    def test_own_japanese_of_a_newer_jar_does_not_hide_translations_of_the_older_jar(self):
        """MOD 自身の日本語は、それを持っている jar の束にだけ効く。
        新しいバージョンが日本語を持っていても、古いバージョンの束には訳を配り続ける。"""
        labels = ["sara"]
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "sara")
        add_translation(self.db, "tooltip.demo.gear", "%s 回まわる", "sara")
        first = bundle.build(self.db, self.sha1, labels)
        self.assertEqual((first["total"], first["done"]), (3, 2))
        # 新しいバージョン: 同じ英語のまま、歯車の名前だけ自分の日本語を持った
        path = os.path.join(self.jars, "demo-2.jar")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("assets/demo/lang/en_us.json", json.dumps(LANG))
            zf.writestr("assets/demo/lang/ja_jp.json", json.dumps({"item.demo.gear": "アイアンギア"}))
        import hashlib
        sha2 = hashlib.sha1(open(path, "rb").read()).hexdigest()
        ingest.ingest_jar(self.db, path)
        # 古い jar の束は変わらない
        self.assertEqual(bundle.build(self.db, self.sha1, labels), first)
        # 新しい jar の束には、自分の日本語があるキーを入れない（数にも入れない）
        second = bundle.build(self.db, sha2, labels)
        self.assertEqual(sorted(second["entries"]["demo"]), ["tooltip.demo.gear"])
        self.assertEqual((second["total"], second["done"]), (2, 1))
        # jar を決めずに引く時（訳を引く呼び出し・残りの数え方）は、どれかの jar で要れば要る
        ask = [{"ns": "demo", "key": "item.demo.gear", "h": source_hash("Iron Gear")}]
        self.assertEqual([f["t"] for f in bundle.lookup(self.db, ask, labels)], ["鉄の歯車"])
        self.assertEqual(sorted(r["key"] for r in pending(self.db, "sara", ns="demo")), ["gui.demo.unit"])

    def test_lookup_needs_the_same_source_hash(self):
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "sara")
        ask = [{"ns": "demo", "key": "item.demo.gear", "h": source_hash("Iron Gear")},
               {"ns": "demo", "key": "item.demo.gear", "h": source_hash("Iron Gear (changed by a pack)")},
               {"ns": "demo", "key": "tooltip.demo.gear", "h": source_hash("Turns %s times.")}]
        found = bundle.lookup(self.db, ask, ["sara"])
        self.assertEqual(found, [{"ns": "demo", "key": "item.demo.gear", "h": source_hash("Iron Gear"), "t": "鉄の歯車"}])


class ServerTest(Stage2Case):
    def test_bundle_caching(self):
        status, body, headers = server.handle_bundle(self.cfg, self.db, "ja_jp", self.sha1, None)
        self.assertEqual((status, headers["Cache-Control"]), (404, "no-store"))  # 「まだ無い」はキャッシュさせない
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "sara")
        status, body, headers = server.handle_bundle(self.cfg, self.db, "ja_jp", self.sha1, None)
        self.assertEqual((status, headers["Cache-Control"]), (200, "public, max-age=300"))  # 途中の束は短く
        self.assertEqual(server.handle_bundle(self.cfg, self.db, "ja_jp", self.sha1, headers["ETag"])[0], 304)
        add_translation(self.db, "tooltip.demo.gear", "%s 回まわります。", "sara")
        add_translation(self.db, "gui.demo.unit", "RF/t", "sara", status="same")
        status, body, headers2 = server.handle_bundle(self.cfg, self.db, "ja_jp", self.sha1, headers["ETag"])
        self.assertEqual((status, headers2["Cache-Control"], body["complete"]), (200, "public, max-age=3600", 1.0))

    def test_bad_input_is_refused(self):
        for locale, sha1 in (("ja_jp", "zz"), ("ja_jp", "../" + self.sha1), ("../..", self.sha1), ("xx_xx", self.sha1)):
            with self.assertRaises(server.Refuse):
                server.handle_bundle(self.cfg, self.db, locale, sha1, None)
        for body in ({"locale": "ja_jp", "items": "x"}, {"locale": "ja_jp", "items": [{"ns": "a", "key": "b", "h": "1"}]},
                     {"locale": "ja_jp", "items": [{"ns": "a", "key": "b", "h": "0" * 64}] * 2001}):
            with self.assertRaises(server.Refuse):
                server.handle_lookup(self.cfg, self.db, body)
        for body in ({"locale": "ja_jp", "jars": []}, {"locale": "ja_jp", "jars": ["' OR 1=1 --"]},
                     {"locale": "ja_jp", "jars": ["a" * 40] * 501}):
            with self.assertRaises(server.Refuse):
                server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", body)

    def test_request_goes_into_the_queue_once(self):
        lim = server.Limiter()
        ask = {"locale": "ja_jp", "jars": [self.sha1]}
        self.assertEqual(server.handle_request(self.cfg, self.db, lim, "1.2.3.4", ask)[1]["jars"][self.sha1], "queued")
        self.assertEqual(server.handle_request(self.cfg, self.db, lim, "5.6.7.8", ask)[1]["jars"][self.sha1], "queued")
        rows = self.db.execute("SELECT state, hits FROM requests").fetchall()
        self.assertEqual([(r["state"], r["hits"]) for r in rows], [("queued", 2)])  # 同じ jar は 1 行。回数だけ増える
        # 取り込んで訳がそろえば ready。列には入れない
        self.db.execute("DELETE FROM requests")
        ingest.ingest_jar(self.db, self.jar)
        for key, text, status in (("item.demo.gear", "鉄の歯車", "ok"), ("tooltip.demo.gear", "%s 回まわります。", "ok"),
                                  ("gui.demo.unit", "RF/t", "same")):
            add_translation(self.db, key, text, "sara", status)
        self.assertEqual(server.handle_request(self.cfg, self.db, lim, "1.2.3.4", ask)[1]["jars"][self.sha1], "ready")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)

    def test_limits_stop_requests(self):
        clock = [0.0]
        lim = server.Limiter(clock=lambda: clock[0])
        self.assertTrue(all(lim.allow("request", "1.2.3.4", 6) for _ in range(6)))
        self.assertFalse(lim.allow("request", "1.2.3.4", 6))      # 7 回目は断る
        self.assertTrue(lim.allow("request", "5.6.7.8", 6))       # ほかの IP は別に数える
        clock[0] = 61.0
        self.assertTrue(lim.allow("request", "1.2.3.4", 6))       # 1 分たてば戻る
        # 1 つの IP が 1 日に新しく列に入れられる数と、列の全体の上限
        cfg = server.Config(db_path=self.db_path, labels=["sara"], new_jars_per_day=2, max_queued=3)
        jars = [f"{i:040x}" for i in range(1, 5)]
        out = server.handle_request(cfg, self.db, lim, "9.9.9.9", {"locale": "ja_jp", "jars": jars})[1]["jars"]
        self.assertEqual([out[j] for j in jars], ["queued", "queued", "refused", "refused"])
        out = server.handle_request(cfg, self.db, lim, "8.8.8.8", {"locale": "ja_jp", "jars": jars[2:]})[1]["jars"]
        self.assertEqual([out[j] for j in jars[2:]], ["queued", "refused"])   # 列の全体が 3 で止まる

    def test_over_http(self):
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "sara")
        cfg = server.Config(db_path=self.db_path, labels=["sara"], request_per_min=2)
        httpd = server.make_server(cfg, "127.0.0.1", 0)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def call(path, body=None, headers=None):
            data = None if body is None else json.dumps(body).encode("utf-8")
            req = urllib.request.Request(base + path, data=data, headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read() or b"null"), r.headers
            except urllib.error.HTTPError as ex:
                return ex.code, json.loads(ex.read() or b"null"), ex.headers

        status, body, headers = call(f"/v1/bundle/ja_jp/{self.sha1}.json")
        self.assertEqual((status, body["entries"]["demo"]["item.demo.gear"]["t"]), (200, "鉄の歯車"))
        self.assertEqual(call(f"/v1/bundle/ja_jp/{self.sha1}.json", headers={"If-None-Match": headers["ETag"]})[0], 304)
        self.assertEqual(call("/v1/bundle/ja_jp/" + "0" * 40 + ".json")[0], 404)
        self.assertEqual(call("/v1/nothing")[0], 404)
        lookup = {"locale": "ja_jp", "items": [
            {"ns": "demo", "key": "item.demo.gear", "h": source_hash("Iron Gear")},
            {"ns": "demo", "key": "tooltip.demo.gear", "h": source_hash("Turns %s times.")}]}
        status, body, headers = call("/v1/lookup", lookup)
        self.assertEqual((status, body["found"][0]["t"], len(body["found"])), (200, "鉄の歯車", 1))
        # 確かめ直し: 前の答えの ETag を添えて同じことを聞くと、答えが変わっていなければ本文なしの 304
        status, body, again = call("/v1/lookup", lookup, {"If-None-Match": headers["ETag"]})
        self.assertEqual((status, body, again["ETag"]), (304, None, headers["ETag"]))
        add_translation(self.db, "item.demo.gear", "鉄のギア", "sara")           # 訳が直された
        status, body, changed = call("/v1/lookup", lookup, {"If-None-Match": headers["ETag"]})
        self.assertEqual((status, body["found"][0]["t"]), (200, "鉄のギア"))
        self.assertNotEqual(changed["ETag"], headers["ETag"])
        add_translation(self.db, "tooltip.demo.gear", "%s 回まわります。", "sara")  # 訳が増えた
        status, body, _ = call("/v1/lookup", lookup, {"If-None-Match": changed["ETag"]})
        self.assertEqual((status, len(body["found"])), (200, 2))
        # 聞く中身が違えば、同じ ETag でも 304 にしない
        self.assertEqual(call("/v1/lookup", {"locale": "ja_jp", "items": lookup["items"][:1]},
                              {"If-None-Match": changed["ETag"]})[0], 200)
        ask = {"locale": "ja_jp", "jars": ["b" * 40]}
        self.assertEqual(call("/v1/request", ask)[1], {"jars": {"b" * 40: "queued"}})
        self.assertEqual(call("/v1/request", ask)[0], 200)
        status, body, headers = call("/v1/request", ask)          # 3 回目は 1 分の上限で止まる
        self.assertEqual((status, body, headers["Retry-After"]), (429, {"error": "rate_limited"}, "60"))
        self.assertEqual(call("/v1/request", {"locale": "ja_jp"})[0], 429)  # 止まっている間は中身も見ない
        # 断った POST の本文が、同じ接続の次の要求として読まれない（接続を使い回すトンネルの後ろで壊れない）
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/v1/request", body=json.dumps(ask) * 50, headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        self.assertEqual((r.status, r.getheader("Connection")), (429, "close"))
        r.read()
        conn.close()
        conn.request("GET", "/v1/health")
        r = conn.getresponse()
        self.assertEqual((r.status, json.loads(r.read())), (200, {"ok": True}))


class FakeRun:
    """`mctl translate` の代わり。対象の原文に、決まった訳を付けて、使った量を記録する。"""

    def __init__(self, fail=None, tokens=(1000, 1000), reject=()):
        self.calls, self.fail, self.tokens, self.reject = [], dict(fail or {}), tokens, set(reject)

    def __call__(self, db, args):
        label = args.label or args.model
        self.calls.append((args.model, label, args.ns, bool(args.plain)))
        if args.guard:
            args.guard(args.model)
        if args.model in self.fail:
            raise self.fail[args.model]
        run_id = db.execute("INSERT INTO runs(started, model, effort) VALUES (datetime('now', 'localtime'), ?, 'low')",
                            (label,)).lastrowid
        db.execute("INSERT INTO calls(run_id, served_model, input_tokens, output_tokens) VALUES (?,?,?,?)",
                   (run_id, args.model, *self.tokens))
        for r in pending(db, label, ns=args.ns, done_labels=args.done_labels or ()):
            status = "rejected" if (args.model, r["key"]) in self.reject else "ok"
            db.execute("INSERT INTO translations(string_id, locale, text, origin, model, status) "
                       "VALUES (?, 'ja_jp', ?, 'model', ?, ?)", (r["id"], f"訳:{r['key']}", label, status))
        db.commit()


class WorkerTest(Stage2Case):
    def setUp(self):
        super().setUp()
        os.environ["ANTHROPIC_API_KEY"] = "test-key-not-real"
        self.addCleanup(os.environ.pop, "ANTHROPIC_API_KEY", None)
        self.log = []
        self.labels = ["claude-haiku-5-5", "tr→nano→mini"]

    def spot(self, run, **kw):
        return worker.Spot(run, log=self.log.append, **kw)

    def queue(self, sha1=None):
        self.db.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES (?, 'ja_jp', 'queued')", (sha1 or self.sha1,))
        self.db.commit()

    def state(self):
        return [r["state"] for r in self.db.execute("SELECT state FROM requests ORDER BY id")]

    def test_request_is_fetched_ingested_and_translated(self):
        run = FakeRun()
        self.queue()
        self.assertTrue(worker.process_one(self.db, worker.LocalJars(self.jars), self.spot(run), self.labels, self.log.append))
        self.assertEqual(self.state(), ["done"])
        self.assertEqual(run.calls, [("claude-haiku-5-5", "claude-haiku-5-5", "demo", False)])  # Claude だけで済んだ
        b = bundle.build(self.db, self.sha1, self.labels)
        self.assertEqual((b["complete"], len(b["entries"]["demo"])), (1.0, 3))
        self.assertFalse(worker.process_one(self.db, worker.LocalJars(self.jars), self.spot(run), self.labels, self.log.append))

    def test_unknown_jar_becomes_unavailable(self):
        self.queue("c" * 40)
        worker.process_one(self.db, worker.LocalJars(self.jars), self.spot(FakeRun()), self.labels, self.log.append)
        self.assertEqual(self.state(), ["unavailable"])
        # 取れなかった jar は、頼まれても列に入れ直さない
        out = server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", {"locale": "ja_jp", "jars": ["c" * 40]})
        self.assertEqual(out[1]["jars"], {"c" * 40: "unavailable"})

    def test_no_credit_falls_back_to_sarashina_and_stays_off_claude(self):
        run = FakeRun(fail={"claude-haiku-5-5": llm.Unavailable("APIStatusError 402 billing_error")})
        now = [0.0]
        spot = self.spot(run, clock=lambda: now[0], cooldown=3600)
        ingest.ingest_jar(self.db, self.jar)
        self.assertEqual(spot.translate_ns(self.db, "demo"), ["claude", "sarashina"])
        self.assertEqual([c[0] for c in run.calls],
                         ["claude-haiku-5-5", "sarashina3.2-translate", "sarashina3-nano", "sarashina3.2-mini-thinking"])
        self.assertEqual(bundle.build(self.db, self.sha1, self.labels)["complete"], 1.0)
        # 使えないと分かった後は、時間がたつまで Claude を試さない
        self.assertFalse(spot.claude_ok(self.db))
        now[0] = 3601.0
        self.assertTrue(spot.claude_ok(self.db))

    def test_sarashina_down_keeps_the_request_in_the_queue(self):
        # Claude も Sarashina も使えない時は、依頼を failed・done にしない（サーバーが 24 時間入れ直さなくなる）
        os.environ.pop("ANTHROPIC_API_KEY")
        run = FakeRun(fail={"sarashina3.2-translate": llm.Fatal("HTTP 401: bad key")})
        now = [0.0]
        spot = self.spot(run, clock=lambda: now[0], cooldown=3600)
        self.queue()
        fetch = worker.LocalJars(self.jars)
        self.assertFalse(worker.process_one(self.db, fetch, spot, self.labels, self.log.append))
        self.assertEqual(self.state(), ["queued"])
        self.assertEqual(self.db.execute("SELECT note, tries FROM requests").fetchone()[:], ("later: sarashina: Fatal: HTTP 401: bad key", 0))
        self.assertEqual(len(run.calls), 1)
        # 待っている間は、依頼にも API にも触らない
        self.assertTrue(spot.paused(self.db))
        self.assertFalse(worker.process_one(self.db, fetch, spot, self.labels, self.log.append))
        self.assertEqual(len(run.calls), 1)
        # 待ちが明けたら訳す
        now[0] = 3601.0
        run.fail.clear()
        self.assertTrue(worker.process_one(self.db, fetch, spot, self.labels, self.log.append))
        self.assertEqual(self.state(), ["done"])
        self.assertEqual(bundle.build(self.db, self.sha1, self.labels)["complete"], 1.0)

    def test_sarashina_calls_that_all_fail_pause_the_worker(self):
        # 回数の制限・サーバーの不調・通信の失敗は、呼び出しの記録に transient と残るだけで、例外にはならない。
        # 1 つ残らずそうだった時は、列の jar を次々に done にせず、止める
        os.environ.pop("ANTHROPIC_API_KEY")

        class Down(FakeRun):
            def __call__(self, db, args):
                self.calls.append((args.model, args.label, args.ns, False))
                run_id = db.execute("INSERT INTO runs(started, model, effort) VALUES (datetime('now'), ?, 'low')",
                                    (args.label,)).lastrowid
                db.execute("INSERT INTO calls(run_id, n_strings, error) VALUES (?, 3, 'transient: HTTP 503')", (run_id,))
                db.commit()

        spot = self.spot(Down())
        self.queue()
        self.assertFalse(worker.process_one(self.db, worker.LocalJars(self.jars), spot, self.labels, self.log.append))
        self.assertEqual(self.state(), ["queued"])
        self.assertTrue(spot.paused(self.db))

    def test_sarashina_stops_in_the_middle_after_failures_in_a_row(self):
        # 回ごとの見張り（guard）が Sarashina の実行にも渡っていて、続けて 3 回失敗したら、残りの回を試さずに止まる
        os.environ.pop("ANTHROPIC_API_KEY")
        tried = []

        def run(db, args):
            run_id = db.execute("INSERT INTO runs(started, model, effort) VALUES (datetime('now'), ?, 'low')",
                                (args.label,)).lastrowid
            for n in range(10):  # 10 回に分けて訳す MOD
                args.guard(args.model)
                tried.append((args.model, n))
                db.execute("INSERT INTO calls(run_id, n_strings, error) VALUES (?, 3, 'transient: HTTP 429')", (run_id,))
                db.commit()

        spot = self.spot(run)
        ingest.ingest_jar(self.db, self.jar)
        with self.assertRaises(worker.Paused):
            spot.translate_ns(self.db, "demo")
        self.assertEqual(tried, [("sarashina3.2-translate", 0), ("sarashina3.2-translate", 1), ("sarashina3.2-translate", 2)])
        self.assertTrue(spot.paused(self.db))
        # うまくいった回が間にあれば止めない
        self.db.execute("DELETE FROM calls")
        self.db.execute("INSERT INTO calls(run_id, n_strings, error) VALUES (1, 3, 'transient: x'), (1, 3, NULL), (1, 3, 'transient: x')")
        spot.sarashina_guard(self.db, 0)("sarashina3-nano")

    def test_waits_survive_a_restart(self):
        # `--once` を繰り返し起動する時も、前の回の待ちを守る
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "state.json")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        run = FakeRun(fail={"claude-haiku-5-5": llm.Unavailable("APIStatusError 402 billing_error")})
        now = [5000.0]
        ingest.ingest_jar(self.db, self.jar)
        self.spot(run, clock=lambda: now[0], cooldown=3600, state=worker.State(path)).translate_ns(self.db, "demo")
        again = self.spot(FakeRun(), clock=lambda: now[0], state=worker.State(path))
        self.assertFalse(again.claude_ok(self.db))
        self.assertFalse(again.paused(self.db))  # Sarashina は使える
        now[0] = 8601.0
        self.assertTrue(again.claude_ok(self.db))

    def test_missing_sdk_means_claude_is_unavailable(self):
        from unittest import mock
        with mock.patch.dict(sys.modules, {"anthropic": None}):
            with self.assertRaises(llm.Unavailable):
                llm.new_client()

    def test_no_api_key_uses_sarashina_only(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        run = FakeRun()
        ingest.ingest_jar(self.db, self.jar)
        self.assertEqual(self.spot(run).translate_ns(self.db, "demo"), ["sarashina"])

    def test_daily_cap_stops_claude(self):
        # 1 回の実行で 100 万トークンずつ使う偽物（Haiku 5.5 の値段で 0.6 ドル）。上限は 1 ドル
        run = FakeRun(tokens=(1_000_000, 1_000_000), reject={("claude-haiku-5-5", "tooltip.demo.gear")})
        spot = self.spot(run, daily_usd=1.0)
        ingest.ingest_jar(self.db, self.jar)
        used = spot.translate_ns(self.db, "demo")
        # 1 回目 0.6 ドル、検査に落ちた 1 個のための 2 回目で 1.2 ドル。ここで上限を越える
        self.assertAlmostEqual(worker.spend_today(self.db, "claude-haiku-5-5", "claude-haiku-5-5"), 1.2)
        self.assertEqual(used, ["claude", "sarashina"])            # Claude で通らなかった 1 個は Sarashina が訳す
        self.assertFalse(spot.claude_ok(self.db))                  # 今日はもう Claude を使わない
        run.calls.clear()
        self.db.execute("DELETE FROM translations")
        self.assertEqual(spot.translate_ns(self.db, "demo"), ["sarashina"])
        self.assertNotIn("claude-haiku-5-5", [c[0] for c in run.calls])

    def test_only_missing_strings_are_translated(self):
        # もう配る訳がある原文は、その場の翻訳では訳さない（MOD を丸ごと訳し直さない）
        ingest.ingest_jar(self.db, self.jar)
        add_translation(self.db, "item.demo.gear", "鉄の歯車", "tr→nano→mini")
        add_translation(self.db, "gui.demo.unit", "RF/t", "old-label", status="same")
        run = FakeRun()
        self.spot(run, served_labels=["claude-code", "claude-haiku-5-5", "tr→nano→mini", "old-label"]).translate_ns(self.db, "demo")
        rows = self.db.execute("""SELECT s.key FROM translations t JOIN strings s ON s.id = t.string_id
                                  WHERE t.model = 'claude-haiku-5-5'""").fetchall()
        self.assertEqual([r["key"] for r in rows], ["tooltip.demo.gear"])
        self.assertEqual([c[0] for c in run.calls], ["claude-haiku-5-5"])

    def test_done_request_is_not_requeued_right_away(self):
        ingest.ingest_jar(self.db, self.jar)   # 訳が 1 つも無いまま「処理済み」になった jar
        self.db.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES (?, 'ja_jp', 'done')", (self.sha1,))
        ask = {"locale": "ja_jp", "jars": [self.sha1]}
        self.assertEqual(server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", ask)[1]["jars"][self.sha1], "partial")
        self.assertEqual(self.state(), ["done"])
        self.db.execute("UPDATE requests SET updated = datetime('now', '-2 days')")
        server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", ask)
        self.assertEqual(self.state(), ["queued"])   # 時間がたてば入れ直す

    def test_claude_uses_the_shared_names_label(self):
        # 物の名前は、Sarashina の時と同じラベルの訳を使う（Claude のラベルで訳し直さない）
        seen = []
        run = FakeRun()
        ingest.ingest_jar(self.db, self.jar)
        self.spot(lambda db, a: (seen.append((a.model, a.names_model)), run(db, a))).translate_ns(self.db, "demo")
        self.assertEqual(seen, [("claude-haiku-5-5", "sarashina3.2-mini-thinking")])
        seen.clear()
        self.db.execute("DELETE FROM translations")
        self.spot(lambda db, a: (seen.append((a.model, a.names_model)), run(db, a)), plain=True).translate_ns(self.db, "demo")
        self.assertEqual(seen, [("claude-haiku-5-5", None)])   # 下ごしらえなしは用語集を使わない
        with self.assertRaises(llm.Fatal):                      # 値段が分からないモデルは、上限を数えられないので断る
            self.spot(run, claude_model="claude-unknown-9")

    def test_sarashina_does_not_redo_what_claude_translated(self):
        run = FakeRun(reject={("claude-haiku-5-5", "tooltip.demo.gear")})
        ingest.ingest_jar(self.db, self.jar)
        self.spot(run).translate_ns(self.db, "demo")
        rows = self.db.execute("""SELECT s.key, t.model FROM translations t JOIN strings s ON s.id = t.string_id
                                  WHERE t.status = 'ok' ORDER BY s.key""").fetchall()
        self.assertEqual([(r["key"], r["model"]) for r in rows],
                         [("gui.demo.unit", "claude-haiku-5-5"), ("item.demo.gear", "claude-haiku-5-5"),
                          ("tooltip.demo.gear", "tr→nano→mini")])


class ClaudeErrorTest(unittest.TestCase):
    def test_errors_are_classified_by_status_and_type(self):
        class Err(Exception):
            def __init__(self, status_code=None, type=None, message=""):
                self.status_code, self.type, self.message = status_code, type, message

        for status, kind in ((402, "billing_error"), (401, "authentication_error"), (403, "permission_error")):
            self.assertIsInstance(llm.classify_claude_error(Err(status, kind)), llm.Unavailable)
        # 残高が無い時の実際の返事は 400 だった
        low = Err(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API.")
        self.assertIsInstance(llm.classify_claude_error(low), llm.Unavailable)
        bad = llm.classify_claude_error(Err(400, "invalid_request_error", "bad schema"))
        self.assertTrue(isinstance(bad, llm.Fatal) and not isinstance(bad, llm.Unavailable))
        for status, kind in ((429, "rate_limit_error"), (529, "overloaded_error"), (None, None)):
            self.assertIsInstance(llm.classify_claude_error(Err(status, kind)), llm.Transient)

    def test_plain_mode_sends_the_source_as_is_and_still_checks_it(self):
        rows = [{"id": 1, "ns": "demo", "key": "tooltip.demo.gear", "src_text": "Turns &a%s&r times.\\nHold <imp>Shift<r>."},
                {"id": 2, "ns": "demo", "key": "item.demo.gear", "src_text": "Iron Gear"}]
        items = llm.prepare_plain(rows)
        payload = json.loads(llm.build_payload(items))
        self.assertEqual([e["en"] for e in payload["entries"]], [r["src_text"] for r in rows])  # 目印にも日本語にもしない
        good = llm.judge(items, {0: "&a%s&r 回まわります。\\n<imp>Shift<r> を押します。", 1: "鉄の歯車"})
        self.assertEqual([good[1][1], good[2][1]], ["ok", "ok"])
        bad = llm.judge(items, {0: "%s 回まわります。<imp>Shift<r> を押します。", 1: "鉄の歯車"})
        self.assertEqual(bad[1][1], "rejected")   # 色コードと改行を落とした訳は、補助なしでも検査で捨てる


if __name__ == "__main__":
    unittest.main()
