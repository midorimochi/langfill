"""jar の取得（`mctl/fetch.py`）と、それを使うワーカー・依頼の API のテスト。外には出ない（通信は偽物に差し替える）。"""
import email.message
import http.server
import io
import json
import os
import sqlite3
import sys
import threading
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mctl import bundle, fetch, server, worker  # noqa: E402
from mctl.store import connect  # noqa: E402
from test_stage2 import FakeRun, Stage2Case  # noqa: E402


def headers_of(pairs):
    msg = email.message.Message()
    for k, v in (pairs or {}).items():
        msg[k] = str(v)
    return msg


class FakeResp:
    def __init__(self, body=b"", headers=None, fail_after=None):
        self.buf, self.status, self.headers = io.BytesIO(body), 200, headers_of(headers)
        self.fail_after, self.given, self.closed = fail_after, 0, False

    def read(self, n=-1):
        if self.fail_after is not None and self.given >= self.fail_after:
            raise ConnectionResetError("cut")
        chunk = self.buf.read(n)
        self.given += len(chunk)
        return chunk

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_error(code, headers=None):
    return lambda url: urllib.error.HTTPError(url, code, "x", headers_of(headers), io.BytesIO(b""))


class FakeNet:
    """`opener().open` の代わり。URL ごとに、答えを作る関数を持つ。"""

    def __init__(self):
        self.routes, self.calls, self.agents = {}, [], []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        self.agents.append(req.get_header("User-agent"))
        out = self.routes[url](url)
        if isinstance(out, Exception):
            raise out
        return out


class FetchCase(Stage2Case):
    CDN = "https://cdn.modrinth.com/data/abc/versions/def/demo-1.0%2Bmc.jar"

    def setUp(self):
        super().setUp()
        self.body = open(self.jar, "rb").read()
        self.api = fetch.Modrinth.API.format(sha1=self.sha1)
        self.fetch_dir = os.path.join(self.tmp.name, "fetch")
        self.empty = os.path.join(self.tmp.name, "empty")
        os.mkdir(self.empty)
        self.net, self.now, self.sleeps, self.log = FakeNet(), [0.0], [], []
        self.labels = ["claude-haiku-5-5", "tr→nano→mini"]

    def modrinth(self, **kw):
        return fetch.Modrinth(self.fetch_dir, open=self.net, clock=lambda: self.now[0], sleep=self.sleeps.append, **kw)

    def serve(self, body=None, filename="demo-1.0+mc.jar", size=None, url=None, sha1=None, headers=None, fail_after=None):
        body = self.body if body is None else body
        files = [
            {"hashes": {"sha1": "9" * 40}, "url": self.CDN + ".other", "filename": "demo-api.jar", "primary": True, "size": 5},
            {"hashes": {"sha1": sha1 or self.sha1, "sha512": "x"}, "url": url or self.CDN, "filename": filename,
             "primary": False, "size": len(self.body) if size is None else size},
        ]
        meta = json.dumps({"id": "v", "files": files}).encode()
        self.net.routes[self.api] = lambda u: FakeResp(meta, {"Content-Type": "application/json"})
        self.net.routes[url or self.CDN] = lambda u: FakeResp(body, headers, fail_after=fail_after)

    def chain(self, m=None):
        return fetch.Chain([fetch.LocalJars(self.empty), m or self.modrinth()])

    def spot(self):
        return worker.Spot(FakeRun(), use_claude=False, use_sarashina=False, log=self.log.append)

    def queue(self, sha1=None):
        self.db.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES (?, 'ja_jp', 'queued')", (sha1 or self.sha1,))
        self.db.commit()

    def rows(self):
        return [(r["state"], r["tries"], r["note"]) for r in self.db.execute("SELECT * FROM requests ORDER BY id")]

    def step(self, fetcher, gate=None):
        return worker.process_one(self.db, fetcher, self.spot(), self.labels, self.log.append, gate=gate)

    def leftovers(self):
        return sorted(n for n in os.listdir(self.fetch_dir) if n != "usage.json")


class ModrinthTest(FetchCase):
    def test_hit_is_downloaded_checked_and_named(self):
        self.serve()
        m = self.modrinth()
        got = m(self.sha1)
        self.assertEqual((got.name, got.temp), ("demo-1.0+mc.jar", True))  # primary でなくても SHA1 が合う物を選ぶ
        self.assertEqual(open(got.path, "rb").read(), self.body)
        self.assertEqual(self.net.calls, [self.api, self.CDN])
        self.assertEqual(set(self.net.agents), {fetch.USER_AGENT})
        self.assertEqual(m.used_today(), len(self.body))
        self.assertEqual(self.sleeps, [0.5])  # 2 つ目の要求の前に間隔を空ける
        fetch.done(got)
        self.assertEqual(self.leftovers(), [])

    def test_404_is_a_plain_miss(self):
        self.net.routes[self.api] = http_error(404)
        self.assertIsNone(self.modrinth()(self.sha1))
        with self.assertRaises(fetch.Missing) as cm:
            self.chain()(self.sha1)
        self.assertEqual(str(cm.exception), "not found: local, modrinth")

    def test_other_answers_are_not_a_miss(self):
        # User-Agent を弾かれた 403 を「無い」に入れると、列の全部が unavailable になる
        for make in (http_error(403), http_error(429), http_error(500), http_error(302, {"Location": "https://x.example/"}),
                     lambda u: urllib.error.URLError("timed out"), lambda u: TimeoutError("timed out")):
            self.net.routes[self.api] = make
            with self.assertRaises(fetch.NotNow) as cm:
                self.modrinth()(self.sha1)
            self.assertFalse(cm.exception.blame)
        self.net.routes[self.api] = lambda u: FakeResp(b"<html>busy</html>")
        with self.assertRaises(fetch.NotNow):
            self.modrinth()(self.sha1)

    def test_429_carries_the_wait(self):
        self.net.routes[self.api] = http_error(429, {"X-Ratelimit-Reset": "42"})
        with self.assertRaises(fetch.NotNow) as cm:
            self.modrinth()(self.sha1)
        self.assertEqual(cm.exception.wait, 42.0)

    def test_refused_by_our_rules_without_downloading(self):
        cases = [
            dict(filename="pack.mrpack"),
            dict(size=200 * fetch.MB),
            dict(url="http://cdn.modrinth.com/data/x.jar"),
            dict(url="https://cdn.modrinth.com.evil.example/data/x.jar"),
            dict(url="https://user@cdn.modrinth.com/data/x.jar"),
            dict(url="https://cdn.modrinth.com:8443/data/x.jar"),
        ]
        for kw in cases:
            self.net.calls.clear()
            self.serve(**kw)
            with self.assertRaises(fetch.Refused, msg=str(kw)):
                self.modrinth()(self.sha1)
            self.assertEqual(self.net.calls, [self.api], kw)  # ダウンロードはしていない

    def test_bad_download_is_thrown_away(self):
        cases = [
            dict(body=self.body[:-3] + b"xyz"),                       # SHA1 が合わない
            dict(body=self.body[:10]),                                # 途中で終わった
            dict(body=self.body + b"more"),                           # 言われた大きさを越えた
            dict(headers={"Content-Length": str(len(self.body) + 1)}),  # 大きさが問い合わせの答えと違う
        ]
        for kw in cases:
            self.serve(**kw)
            with self.assertRaises(fetch.NotNow, msg=str(kw)[:40]) as cm:
                self.modrinth()(self.sha1)
            self.assertTrue(cm.exception.blame)
            self.assertEqual(self.leftovers(), [])
        self.serve(fail_after=0)  # 通信が切れたのは、この jar のせいとは数えない
        with self.assertRaises(fetch.NotNow) as cm:
            self.modrinth()(self.sha1)
        self.assertFalse(cm.exception.blame)
        self.assertEqual(self.leftovers(), [])

    def test_missing_hash_in_answer(self):
        self.serve(sha1="8" * 40)
        with self.assertRaises(fetch.NotNow) as cm:
            self.modrinth()(self.sha1)
        self.assertTrue(cm.exception.blame)

    def test_daily_cap_survives_restart(self):
        self.serve()
        self.modrinth()(self.sha1)
        self.net.calls.clear()
        m = self.modrinth(daily_bytes=len(self.body) + 10)  # 作り直しても、今日の分は残っている
        self.assertEqual(m.used_today(), len(self.body))
        with self.assertRaises(fetch.NotNow) as cm:
            m(self.sha1)
        self.assertEqual((cm.exception.blame, cm.exception.wait), (False, 1800.0))
        self.assertEqual(self.net.calls, [self.api])  # ダウンロードはしていない
        m.today = lambda: "2099-01-01"                # 日付が変わると戻る
        self.assertEqual(m.used_today(), 0)

    def test_sweep_removes_only_own_temp_files(self):
        os.mkdir(self.fetch_dir)
        for name in ("a" * 40 + ".part", "b" * 40 + ".jar", "keep.jar", "usage.json"):
            open(os.path.join(self.fetch_dir, name), "wb").close()
        self.modrinth()
        self.assertEqual(sorted(os.listdir(self.fetch_dir)), ["keep.jar", "usage.json"])

    def test_safe_name(self):
        self.assertEqual(fetch.safe_name("..\\..\\evil/na\nme.jar"), "name.jar")
        self.assertEqual(fetch.safe_name(""), "unknown.jar")

    def test_real_opener_does_not_follow_redirects(self):
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                if self.path.startswith("/a"):
                    self.send_response(302)
                    self.send_header("Location", "/b")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        m = fetch.Modrinth(self.fetch_dir)  # 本物の opener
        m.API = f"http://127.0.0.1:{srv.server_address[1]}/a?{{sha1}}"
        with self.assertRaises(fetch.NotNow):
            m(self.sha1)
        self.assertEqual(hits, [f"/a?{self.sha1}"])  # 行き先（/b）は呼んでいない


class WorkerFetchTest(FetchCase):
    def test_fetched_jar_is_ingested_named_and_removed(self):
        self.serve()
        self.queue()
        self.assertTrue(self.step(self.chain()))
        self.assertEqual(self.rows(), [("done", 0, "left 3")])  # 翻訳を切ってあるので 3 個とも残る
        self.assertEqual(bundle.source_of(self.db, self.sha1)["name"], "demo-1.0+mc.jar")  # 一時ファイルの名前ではない
        self.assertEqual(self.leftovers(), [])
        # 取り込んだ後は、もう取りに行かない
        self.net.calls.clear()
        self.db.execute("UPDATE requests SET state = 'queued'")
        self.step(self.chain())
        self.assertEqual(self.net.calls, [])

    def test_local_jar_is_not_removed(self):
        self.queue()
        self.step(fetch.Chain([fetch.LocalJars(self.jars), self.modrinth()]))
        self.assertEqual(self.rows()[0][0], "done")
        self.assertTrue(os.path.exists(self.jar))  # 手元のフォルダーの jar は消さない
        self.assertEqual(self.net.calls, [])       # 手元にあれば外に聞かない

    def test_miss_and_refusal_become_unavailable_with_a_note(self):
        self.net.routes[self.api] = http_error(404)
        self.queue()
        self.step(self.chain())
        self.assertEqual(self.rows(), [("unavailable", 0, "not found: local, modrinth")])
        self.db.execute("DELETE FROM requests")
        self.serve(size=200 * fetch.MB)
        self.queue()
        self.step(self.chain())
        self.assertEqual(self.rows(), [("unavailable", 0, "refused: modrinth: 大きすぎる（200 MB）")])

    def test_not_a_zip_becomes_unavailable(self):
        import hashlib
        junk = b"not a zip at all"
        self.sha1 = hashlib.sha1(junk).hexdigest()
        self.api = fetch.Modrinth.API.format(sha1=self.sha1)
        self.serve(body=junk, size=len(junk))
        self.queue()
        self.step(self.chain())
        self.assertEqual(self.rows(), [("unavailable", 0, "refused: not a zip")])
        self.assertIsNone(bundle.source_of(self.db, self.sha1))
        self.assertEqual(self.leftovers(), [])

    def test_not_now_goes_back_to_the_queue_and_pauses_fetching(self):
        other = "d" * 40
        self.net.routes[self.api] = http_error(403)
        self.queue()
        self.queue(other)
        gate = worker.Gate(base=60, clock=lambda: self.now[0])
        chain = self.chain()
        self.assertTrue(self.step(chain, gate))
        self.assertEqual(self.rows()[0][:2], ("queued", 0))  # unavailable にしない。この jar のせいとも数えない
        self.assertTrue(self.rows()[0][2].startswith("later: modrinth: 問い合わせが 403"))
        # 取得を待っている間は、取り込みが要る依頼を試さない
        self.net.calls.clear()
        self.assertFalse(self.step(chain, gate))
        self.assertEqual(self.net.calls, [])
        # 待ちが明けると試す。続けて失敗すると待ちが倍になる
        self.now[0] = 61.0
        self.net.routes[fetch.Modrinth.API.format(sha1=other)] = http_error(500)
        self.assertTrue(self.step(chain, gate))
        self.assertEqual(len(self.net.calls), 1)
        self.assertEqual(gate.until, 61.0 + 120.0)
        self.assertEqual([r[0] for r in self.rows()], ["queued", "queued"])

    def test_ingested_requests_run_while_fetching_is_paused(self):
        from mctl import ingest
        ingest.ingest_jar(self.db, self.jar)
        self.queue("d" * 40)
        self.queue()
        self.db.execute("UPDATE requests SET updated = datetime('now', '-1 minute') WHERE jar_sha1 = ?", ("d" * 40,))
        gate = worker.Gate(clock=lambda: self.now[0])
        gate.block()
        self.assertTrue(self.step(self.chain(), gate))
        self.assertEqual([r[0] for r in self.rows()], ["queued", "done"])
        self.assertEqual(self.net.calls, [])

    def test_wait_from_the_other_side_is_used(self):
        self.net.routes[self.api] = http_error(429, {"Retry-After": "7"})
        self.queue()
        gate = worker.Gate(base=60, clock=lambda: self.now[0])
        self.step(self.chain(), gate)
        self.assertEqual((gate.until, gate.wait), (7.0, 60))

    def test_repeated_bad_download_fails_and_api_says_so(self):
        self.serve(body=self.body[:-1] + b"!")
        self.queue()
        chain = self.chain()
        for expected in ("queued", "queued", "failed"):
            self.step(chain)
            self.assertEqual(self.rows()[0][0], expected)
        self.assertEqual(self.rows()[0][1], 3)
        # 束が無いので partial とは答えない。時間がたつまで列にも入れ直さない
        out = server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", {"locale": "ja_jp", "jars": [self.sha1]})
        self.assertEqual(out[1]["jars"], {self.sha1: "failed"})
        self.assertEqual(self.rows()[0][0], "failed")
        # 時間がたってから頼まれると、回数を 0 に戻して列に入る
        self.db.execute("UPDATE requests SET updated = datetime('now', '-25 hours')")
        out = server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4", {"locale": "ja_jp", "jars": [self.sha1]})
        self.assertEqual(out[1]["jars"], {self.sha1: "queued"})
        self.assertEqual(self.rows(), [("queued", 0, None)])

    def test_deferred_request_goes_behind_the_others(self):
        self.serve(body=self.body[:-1] + b"!")
        self.queue()
        self.queue("d" * 40)
        self.db.execute("UPDATE requests SET updated = datetime('now', '-1 minute')")
        self.net.routes[fetch.Modrinth.API.format(sha1="d" * 40)] = http_error(404)
        chain = self.chain()
        self.step(chain)  # 先頭を後回しにする
        self.step(chain)  # 次は、後ろにいた依頼
        self.assertEqual([r[0] for r in self.rows()], ["queued", "unavailable"])

    def test_unavailable_is_retried_after_some_days(self):
        self.net.routes[self.api] = http_error(404)
        self.queue()
        self.step(self.chain())
        ask = lambda: server.handle_request(self.cfg, self.db, server.Limiter(), "1.2.3.4",  # noqa: E731
                                            {"locale": "ja_jp", "jars": [self.sha1]})[1]["jars"][self.sha1]
        self.db.execute("UPDATE requests SET updated = datetime('now', '-6 days')")
        self.assertEqual(ask(), "unavailable")
        self.db.execute("UPDATE requests SET updated = datetime('now', '-8 days')")
        self.assertEqual(ask(), "queued")
        self.assertEqual(self.rows(), [("queued", 0, None)])


class CommandTest(FetchCase):
    def queue_ingested(self):
        """もう取り込んである jar の依頼を 1 つ入れる（取りに行かないので、外には出ない）。"""
        from mctl import ingest
        ingest.ingest_jar(self.db, self.jar)
        self.queue()
        self.db.commit()

    def test_work_command_builds_the_fetchers(self):
        # `mctl work` の引数から取り方が組み立てられる所だけを見る
        import contextlib
        from mctl import __main__ as cli
        self.queue_ingested()
        argv, out = sys.argv, io.StringIO()
        sys.argv = ["mctl", "--db", self.db_path, "work", "--once", "--no-claude", "--no-sarashina",
                    "--jars-dir", self.empty, "--fetch-dir", self.fetch_dir, "--max-jar-mb", "64"]
        try:
            with contextlib.redirect_stdout(out):
                cli.main()
        finally:
            sys.argv = argv
        self.assertIn("→ Modrinth（1 個 64 MB まで、1 日 4096 MB まで）", out.getvalue())
        self.assertTrue(os.path.isdir(self.fetch_dir))
        self.assertEqual(self.rows()[0][0], "done")

    def test_work_once_says_nothing_when_the_queue_is_empty(self):
        # タイマーで繰り返し起動する時に、依頼が無い回は何も出さない（取り方も組み立てない）
        import contextlib
        from mctl import __main__ as cli
        argv, out = sys.argv, io.StringIO()
        sys.argv = ["mctl", "--db", self.db_path, "work", "--once", "--jars-dir", self.empty, "--fetch-dir", self.fetch_dir]
        try:
            with contextlib.redirect_stdout(out):
                cli.main()
        finally:
            sys.argv = argv
        self.assertEqual(out.getvalue(), "")
        self.assertFalse(os.path.exists(os.path.join(self.fetch_dir, "worker-state.json")))

    def test_fetch_pause_survives_a_restart(self):
        # `--once` を繰り返し起動する時も、前の回に決めた待ちを守る（待ちはファイルに残す）
        path = os.path.join(self.fetch_dir, "worker-state.json")
        now = [1000.0]
        gate = worker.Gate(base=60, clock=lambda: now[0], state=worker.State(path))
        self.assertEqual(gate.block(), 60)
        self.assertEqual(gate.block(), 120)
        again = worker.Gate(base=60, clock=lambda: now[0], state=worker.State(path))
        self.assertTrue(again.blocked())
        self.assertEqual((again.until, again.wait), (1120.0, 240.0))
        now[0] = 1121.0
        self.assertFalse(again.blocked())
        again.opened()
        self.assertEqual(worker.Gate(base=60, state=worker.State(path)).wait, 60)

    def test_work_command_passes_a_real_user_agent(self):
        from unittest import mock
        from mctl import __main__ as cli
        seen = {}

        def fake_modrinth(folder, **kw):
            seen.update(kw, folder=folder)
            return lambda sha1: None

        self.queue_ingested()
        argv = sys.argv
        sys.argv = ["mctl", "--db", self.db_path, "work", "--once", "--no-claude", "--no-sarashina",
                    "--jars-dir", self.empty, "--fetch-dir", self.fetch_dir]
        try:
            with mock.patch.object(fetch, "Modrinth", fake_modrinth), mock.patch("builtins.print"):
                cli.main()
        finally:
            sys.argv = argv
        self.assertEqual(seen["user_agent"], fetch.USER_AGENT)  # 付けなければ汎用の名前（None を渡さない）
        self.assertEqual((seen["max_bytes"], seen["daily_bytes"], seen["interval"]), (128 * fetch.MB, 4096 * fetch.MB, 0.5))


class MigrationTest(unittest.TestCase):
    def test_old_requests_table_gets_the_tries_column(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.sqlite")
            raw = sqlite3.connect(path)
            raw.execute("""CREATE TABLE requests(
                id INTEGER PRIMARY KEY, jar_sha1 TEXT NOT NULL, locale TEXT NOT NULL, state TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 1, note TEXT,
                created TEXT NOT NULL DEFAULT (datetime('now')), updated TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(jar_sha1, locale))""")
            raw.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES ('a', 'ja_jp', 'queued')")
            raw.commit()
            raw.close()
            for _ in range(2):  # 2 回開いても同じ
                db = connect(path, shared=True)
                self.assertEqual(db.execute("SELECT tries FROM requests").fetchone()["tries"], 0)
                db.close()


if __name__ == "__main__":
    unittest.main()
