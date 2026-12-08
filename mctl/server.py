"""翻訳サーバーの API（段 2）。標準ライブラリだけで動く。

    GET  /v1/bundle/{言語}/{jar の SHA1}.json   その jar の束
    POST /v1/lookup                             (名前空間, キー, 原文のハッシュ) で訳を引く
    POST /v1/request                            訳の依頼を列に入れる（訳すのはワーカー。`worker.py`）
    GET  /v1/health                             動いているかの確認

サーバーは訳さない。DB を読んで配り、依頼を列（`requests` 表）に入れるだけ。
受け取る値は、形を確かめてから使う。SQL には値を埋め込まず、必ず引数で渡す。
"""
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import bundle
from .store import connect

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
LOCALE_RE = re.compile(r"^[a-z]{2,3}_[a-z]{2,4}$")
BUNDLE_RE = re.compile(r"^/v1/bundle/([^/]+)/([^/]+)\.json$")


class Config:
    """サーバーの設定。数字は `mctl serve` の引数で変えられる。"""

    def __init__(self, **kw):
        self.db_path = kw["db_path"]
        self.labels = list(kw["labels"])          # 配る時のラベルの優先の順
        self.whole = list(kw.get("whole") or [])  # MOD 単位で切り替えるラベル
        self.locales = set(kw.get("locales") or ["ja_jp"])
        self.trust_cf = bool(kw.get("trust_cf"))  # CF-Connecting-IP を信じるか（トンネルの後ろに置く時だけ）
        # 1 つの IP が 1 分にできる回数
        self.bundle_per_min = kw.get("bundle_per_min", 600)
        self.lookup_per_min = kw.get("lookup_per_min", 30)
        self.request_per_min = kw.get("request_per_min", 6)
        # 1 回の呼び出しの大きさ
        self.max_body = kw.get("max_body", 1_000_000)
        self.max_lookup_items = kw.get("max_lookup_items", 2000)
        self.max_request_jars = kw.get("max_request_jars", 500)
        # 列の長さ。1 つの IP が 1 日に新しく列に入れられる数と、待っている依頼の全体の上限
        self.new_jars_per_day = kw.get("new_jars_per_day", 600)
        self.max_queued = kw.get("max_queued", 5000)
        # 処理の済んだ jar を、もう一度列に入れるまでの時間
        self.requeue_hours = kw.get("requeue_hours", 24)
        # jar が無かった（unavailable）依頼を、頼まれた時にもう一度列に入れるまでの日数（後から配布元に載ることがある）
        self.retry_unavailable_days = kw.get("retry_unavailable_days", 7)
        # キャッシュの期限（秒）。そろった束・途中の束
        self.cache_complete = kw.get("cache_complete", 3600)
        self.cache_partial = kw.get("cache_partial", 300)


class Limiter:
    """IP ごとの回数の制限。メモリーの中にだけ持ち、時間が過ぎた分は捨てる（IP を保存しない）。"""

    def __init__(self, clock=time.monotonic):
        self.clock, self.lock, self.hits = clock, threading.Lock(), {}

    def allow(self, name, ip, limit, window=60.0, cost=1):
        """その IP の、window 秒の中の合計が limit を越えなければ数えて True。越えるなら数えずに False。"""
        now = self.clock()
        with self.lock:
            if len(self.hits) > 20000:  # 古い記録を掃除する
                for key in [k for k, v in self.hits.items() if not v or now - v[-1][0] > 86400]:
                    del self.hits[key]
            log = self.hits.setdefault((name, ip), [])
            while log and now - log[0][0] > window:
                log.pop(0)
            if sum(c for _, c in log) + cost > limit:
                return False
            log.append((now, cost))
            return True


class Refuse(Exception):
    """呼び出しを断る。(HTTP の状態, 理由の名前)。"""


def read_json(handler, max_body):
    length = handler.headers.get("Content-Length") or ""
    if not length.isdigit():
        raise Refuse(411, "length_required")
    if int(length) > max_body:
        raise Refuse(413, "too_large")
    try:
        data = json.loads(handler.rfile.read(int(length)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Refuse(400, "bad_json")
    if not isinstance(data, dict):
        raise Refuse(400, "bad_json")
    return data


def check_locale(cfg, value):
    if not isinstance(value, str) or not LOCALE_RE.match(value):
        raise Refuse(400, "bad_locale")
    if value not in cfg.locales:
        raise Refuse(404, "unsupported_locale")
    return value


def handle_bundle(cfg, db, locale, sha1, etag):
    """返すのは (状態, 本文の辞書か None, ヘッダー)。"""
    check_locale(cfg, locale)
    if not SHA1_RE.match(sha1):
        raise Refuse(400, "bad_sha1")
    data = bundle.build(db, sha1, cfg.labels, locale, cfg.whole)
    if data is None:  # まだ無い。キャッシュさせない
        return 404, {"error": "unknown_jar"}, {"Cache-Control": "no-store"}
    tag = f'"{data["version"]}-{data["done"]}"'
    age = cfg.cache_complete if data["complete"] >= 1.0 else cfg.cache_partial
    headers = {"ETag": tag, "Cache-Control": f"public, max-age={age}"}
    if etag == tag:
        return 304, None, headers
    return 200, data, headers


def handle_lookup(cfg, db, body, etag=None):
    """訳を引く。答えには ETag を付ける。同じ中身の要求に、前と同じ答えを返す時は、本文なしの 304 にする
    （クライアントが、手元に保存した訳が変わっていないかを確かめ直すのに使う）。"""
    locale = check_locale(cfg, body.get("locale"))
    items = body.get("items")
    if not isinstance(items, list) or len(items) > cfg.max_lookup_items:
        raise Refuse(400, "bad_items")
    clean = []
    for it in items:
        if not (isinstance(it, dict) and isinstance(it.get("ns"), str) and isinstance(it.get("key"), str)
                and isinstance(it.get("h"), str) and HASH_RE.match(it["h"])
                and 0 < len(it["ns"]) <= 64 and 0 < len(it["key"]) <= 400):
            raise Refuse(400, "bad_items")
        clean.append({"ns": it["ns"], "key": it["key"], "h": it["h"]})
    found = sorted(bundle.lookup(db, clean, cfg.labels, locale, cfg.whole), key=lambda f: (f["ns"], f["key"]))
    # 聞かれた中身も混ぜる（別のことを聞いて、たまたま同じ訳が返る時に 304 にしない）
    digest = hashlib.sha1(json.dumps([clean, found], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    headers = {"ETag": f'"{digest[:16]}"', "Cache-Control": "no-store"}
    if etag == headers["ETag"]:
        return 304, None, headers
    return 200, {"found": found, "asked": len(clean)}, headers


def handle_request(cfg, db, limiter, ip, body):
    """依頼を列に入れる。返す状態は jar ごとに:
    ready（束がそろっている）・partial（束はあるが訳が途中。列に入れた）・queued（列に入れた、または入っている）・
    unavailable（jar が無かった、または取らないと決めた。何日かたつまで試し直さない）・
    failed（少し前に処理に失敗して、束が無い。時間がたつまで入れ直さない）・refused（上限で入れなかった）。"""
    locale = check_locale(cfg, body.get("locale"))
    jars = body.get("jars")
    if not isinstance(jars, list) or not jars or len(jars) > cfg.max_request_jars:
        raise Refuse(400, "bad_jars")
    if not all(isinstance(j, str) and SHA1_RE.match(j) for j in jars):
        raise Refuse(400, "bad_sha1")
    out, queued_now = {}, db.execute("SELECT COUNT(*) FROM requests WHERE state = 'queued'").fetchone()[0]
    for sha1 in dict.fromkeys(jars):
        row = db.execute("""SELECT id, state, updated > datetime('now', ?) AS recent,
                                   updated > datetime('now', ?) AS missed_lately FROM requests
                              WHERE jar_sha1 = ? AND locale = ?""",
                         (f"-{cfg.requeue_hours} hours", f"-{cfg.retry_unavailable_days} days", sha1, locale)).fetchone()
        source = bundle.source_of(db, sha1)
        left = bundle.pending_count(db, source["id"], cfg.labels, locale) if source else None
        if source and left == 0:
            out[sha1] = "ready"
            continue
        if row and row["state"] == "unavailable" and row["missed_lately"]:
            out[sha1] = "unavailable"
            continue
        if row and row["state"] in ("queued", "working"):
            db.execute("UPDATE requests SET hits = hits + 1 WHERE id = ?", (row["id"],))
            out[sha1] = "partial" if source else "queued"
            continue
        if row and row["state"] in ("done", "failed") and row["recent"]:
            # 少し前に処理した jar。検査を通らない原文が残っているだけなので、すぐには列に入れ直さない。
            # 取り込む前に失敗した jar は束が無いので、partial とは答えない
            out[sha1] = "partial" if source else "failed"
            continue
        # 新しく列に入れる（前に done・failed・unavailable になったものは、時間がたっていれば入れ直す）
        if queued_now >= cfg.max_queued or not limiter.allow("newjar", ip, cfg.new_jars_per_day, 86400.0):
            out[sha1] = "refused"
            continue
        if row:
            db.execute("""UPDATE requests SET state = 'queued', hits = hits + 1, tries = 0, note = NULL,
                                 updated = datetime('now') WHERE id = ?""", (row["id"],))
        else:
            db.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES (?, ?, 'queued')", (sha1, locale))
        queued_now += 1
        out[sha1] = "partial" if source else "queued"
    db.commit()
    return 200, {"jars": out}, {"Cache-Control": "no-store"}


def make_handler(cfg, limiter):
    class Handler(BaseHTTPRequestHandler):
        server_version = "mctl"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = 30  # 何も送ってこない接続を持ち続けない（秒）

        def log_message(self, fmt, *args):  # IP を記録に残さない
            pass

        def _ip(self):
            if cfg.trust_cf and self.headers.get("CF-Connecting-IP"):
                return self.headers["CF-Connecting-IP"][:64]
            return self.client_address[0]

        def _send(self, status, body, headers=None):
            data = b"" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if status != 304:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _run(self, work):
            # DB の接続は呼び出しごとに開いて閉じる（スレッドは接続ごとに作られるので、持ち続けない）
            opened = []

            def db():
                if not opened:
                    opened.append(connect(cfg.db_path, shared=True))
                return opened[0]
            try:
                self._send(*work(db))
            except Refuse as ex:
                status, reason = ex.args
                headers = {"Cache-Control": "no-store"}
                if self.command == "POST":
                    # 本文を読まずに断った時、同じ接続を使い回すと、残った本文が次の要求として読まれる。
                    # 断った POST の後は接続を閉じる
                    self.close_connection = True
                    headers["Connection"] = "close"
                if status == 429:
                    headers["Retry-After"] = "60"
                self._send(status, {"error": reason}, headers)
            except Exception as ex:  # 中の失敗は外に出さない（種類の名前だけを手元に出す）
                print(f"[server] {self.command} {self.path.split('?')[0][:80]}: {type(ex).__name__}", flush=True)
                self._send(500, {"error": "internal"}, {"Cache-Control": "no-store"})
            finally:
                for conn in opened:
                    conn.close()

        def do_GET(self):
            path = self.path.split("?", 1)[0]

            def work(db):
                if path == "/v1/health":
                    return 200, {"ok": True}, {"Cache-Control": "no-store"}
                m = BUNDLE_RE.match(path)
                if not m:
                    raise Refuse(404, "not_found")
                if not limiter.allow("bundle", self._ip(), cfg.bundle_per_min):
                    raise Refuse(429, "rate_limited")
                return handle_bundle(cfg, db(), m.group(1), m.group(2), self.headers.get("If-None-Match"))
            self._run(work)

        do_HEAD = do_GET

        def do_POST(self):
            path = self.path.split("?", 1)[0]

            def work(db):
                if path == "/v1/lookup":
                    if not limiter.allow("lookup", self._ip(), cfg.lookup_per_min):
                        raise Refuse(429, "rate_limited")
                    return handle_lookup(cfg, db(), read_json(self, cfg.max_body), self.headers.get("If-None-Match"))
                if path == "/v1/request":
                    if not limiter.allow("request", self._ip(), cfg.request_per_min):
                        raise Refuse(429, "rate_limited")
                    return handle_request(cfg, db(), limiter, self._ip(), read_json(self, cfg.max_body))
                raise Refuse(404, "not_found")
            self._run(work)

    return Handler


def make_server(cfg, host="127.0.0.1", port=8787, limiter=None):
    return ThreadingHTTPServer((host, port), make_handler(cfg, limiter or Limiter()))
