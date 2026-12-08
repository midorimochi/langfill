"""頼まれた jar を取ってくる部品（段 2 のワーカーが使う）。

取り方（fetcher）は `fetch(sha1)` の形の呼び出しで、答えは 4 通り:
- 取れた: `Fetched(path, name, temp)`（`LocalJars` はパスの文字列をそのまま返す）
- どこにも無い: `None`（`Chain` は `Missing` を投げる）。依頼は `unavailable` になる
- こちらの決まりで断る（大きすぎる・jar でない・ダウンロード元が決まりの外）: `Refused`。依頼は `unavailable` になる
- 今は取れない（通信の失敗・403・429・5xx・途中で切れた・SHA1 が合わない・1 日の上限）: `NotNow`。
  依頼は列に戻る。`unavailable` は長い間そのままなので、「無い」とはっきり分かった時（404）以外はここに入れる

取ってきた jar は展開も実行もしない。ワーカーが lang を読んだら消す（`done`）。
"""
import collections
import datetime
import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# 外に送る名前。プロジェクトや人が分かる情報は入れない（変える時は `mctl work --user-agent`）
USER_AGENT = "jar-lang-fetch/0.1"
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
TEMP_RE = re.compile(r"^[0-9a-f]{40}\.(?:part|jar)$")
MB = 1024 * 1024

Fetched = collections.namedtuple("Fetched", "path name temp")


class Missing(Exception):
    """どこにも無かった。"""


class Refused(Exception):
    """あるが、こちらの決まりで取らない。"""


class NotNow(Exception):
    """今は取れない。wait は次に試すまでの秒（無ければワーカーが決める）。
    blame は「この jar に限った失敗」の印（何回か続いたら、その依頼を failed にする）。"""

    def __init__(self, reason, wait=None, blame=False):
        super().__init__(reason)
        self.wait, self.blame = wait, blame


def safe_name(name):
    """外から来たファイル名を、記録に残せる形にする（フォルダーの部分と制御文字を落とす）。"""
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(name).replace("\\", "/").rsplit("/", 1)[-1])[:200]
    return name or "unknown.jar"


def done(got):
    """取り込みが済んだ後の片付け。自分で作った一時ファイルだけを消す（手元のフォルダーの jar は消さない）。"""
    if got is not None and got.temp:
        try:
            os.remove(got.path)
        except OSError:
            pass


class LocalJars:
    """手元のフォルダーから、SHA1 が合う jar を探す。"""
    name = "local"

    def __init__(self, folder):
        self.folder, self.seen = folder, {}

    def __call__(self, sha1):
        if not os.path.isdir(self.folder):
            return None
        for name in sorted(os.listdir(self.folder)):
            path = os.path.join(self.folder, name)
            if not name.lower().endswith(".jar") or path in self.seen:
                continue
            with open(path, "rb") as f:
                self.seen[path] = hashlib.sha1(f.read()).hexdigest()
        return next((p for p, h in self.seen.items() if h == sha1), None)


class Chain:
    """取り方を順に試す。どれかで取れたらそれを返す。"""

    def __init__(self, fetchers):
        self.fetchers = list(fetchers)

    def __call__(self, sha1):
        missed, later, refused = [], None, None
        for f in self.fetchers:
            try:
                got = f(sha1)
            except NotNow as ex:
                later = later or ex
                continue
            except Refused as ex:
                refused = refused or ex
                continue
            if got is None:
                missed.append(getattr(f, "name", type(f).__name__))
            elif isinstance(got, Fetched):
                return got
            else:
                return Fetched(got, safe_name(got), False)
        if later:  # どこかが「今は取れない」なら、無いとは決めない
            raise later
        if refused:
            raise refused
        raise Missing("not found: " + ", ".join(missed))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # 追わない。呼んだ側には 3xx の HTTPError が届く


def opener():
    """リダイレクトを追わない opener。"""
    return urllib.request.build_opener(_NoRedirect)


def _seconds(headers, *names):
    for name in names:
        try:
            return float(headers.get(name))
        except (TypeError, ValueError):
            continue
    return None


class Modrinth:
    """Modrinth から、SHA1 が合うファイルを取る。

    1. `GET /v2/version_file/{sha1}?algorithm=sha1` でそのファイルを含むバージョンを引く（無ければ 404）
    2. `files[]` から SHA1 が合うものを選ぶ（primary とは限らない）
    3. 名前が `.jar`、大きさが上限の中、URL が https の `cdn.modrinth.com`、の 3 つを確かめてからダウンロードする
    4. 受け取ったバイト数と SHA1 を確かめる。合わなければ捨てる
    """
    name = "modrinth"
    API = "https://api.modrinth.com/v2/version_file/{sha1}?algorithm=sha1"
    HOSTS = ("cdn.modrinth.com",)
    META_MAX = 2 * MB

    def __init__(self, folder, user_agent=USER_AGENT, max_bytes=128 * MB, daily_bytes=4096 * MB, interval=0.5,
                 timeout=30.0, deadline=300.0, open=None, clock=time.monotonic, sleep=time.sleep,
                 today=lambda: datetime.date.today().isoformat()):
        self.folder, self.user_agent = folder, user_agent
        self.max_bytes, self.daily_bytes = max_bytes, daily_bytes
        self.interval, self.timeout, self.deadline = interval, timeout, deadline
        self.open = open or opener().open
        self.clock, self.sleep, self.today = clock, sleep, today
        self.last = None
        os.makedirs(folder, exist_ok=True)
        self.sweep()

    def sweep(self):
        """前に動かした時に残った一時ファイルを消す（自分が付ける名前の物だけ）。"""
        for name in os.listdir(self.folder):
            if TEMP_RE.match(name):
                try:
                    os.remove(os.path.join(self.folder, name))
                except OSError:
                    pass

    # --- 1 日のダウンロードの量（このフォルダーの usage.json に持つ。ワーカーを止めても消えない） ---

    def _usage_path(self):
        return os.path.join(self.folder, "usage.json")

    def used_today(self):
        try:
            with open(self._usage_path(), encoding="utf-8") as f:
                data = json.load(f)
            return int(data["bytes"]) if data.get("day") == self.today() else 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return 0

    def _add_usage(self, n):
        data = {"day": self.today(), "bytes": self.used_today() + n}
        with open(self._usage_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)

    # --- HTTP ---

    def _request(self, url, accept):
        """要求を 1 つ送る。返すのは (ステータス, ヘッダー, 読める答え。200 でなければ None)。"""
        if self.last is not None:
            gap = self.interval - (self.clock() - self.last)
            if gap > 0:
                self.sleep(gap)
        self.last = self.clock()
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent, "Accept": accept})
        try:
            resp = self.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as ex:
            status, headers = ex.code, ex.headers
            ex.close()
            return status, headers, None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as ex:
            raise NotNow(f"modrinth: 通信の失敗（{type(ex).__name__}）")
        status = getattr(resp, "status", 200)
        if status != 200:
            headers = resp.headers
            resp.close()
            return status, headers, None
        return status, resp.headers, resp

    def _not_ok(self, what, status, headers):
        """200 でも 404 でもない答え。User-Agent を弾かれた 403 も、混んでいる 429 も、無いとは決めない。"""
        wait = _seconds(headers, "Retry-After", "X-Ratelimit-Reset") if status == 429 else None
        if wait is not None:
            wait = min(max(wait, 1.0), 3600.0)
        return NotNow(f"modrinth: {what}が {status}", wait=wait)

    def _meta(self, sha1):
        status, headers, resp = self._request(self.API.format(sha1=sha1), "application/json")
        if status == 404:
            return None
        if resp is None:
            raise self._not_ok("問い合わせ", status, headers)
        try:
            with resp:
                raw = resp.read(self.META_MAX + 1)
        except (http.client.HTTPException, OSError) as ex:
            raise NotNow(f"modrinth: 通信の失敗（{type(ex).__name__}）")
        if len(raw) > self.META_MAX:
            raise NotNow("modrinth: 問い合わせの答えが大きすぎる", blame=True)
        try:
            data = json.loads(raw.decode("utf-8"))
            files = data["files"]
            if not isinstance(files, list):
                raise TypeError("files")
        except (ValueError, KeyError, TypeError):
            raise NotNow("modrinth: 問い合わせの答えが読めない", blame=True)
        return files

    def _download(self, sha1, url, size):
        if self.used_today() + size > self.daily_bytes:
            raise NotNow("modrinth: 1 日のダウンロードの上限", wait=1800.0)
        status, headers, resp = self._request(url, "application/octet-stream")
        if resp is None:
            # 問い合わせでは「ある」と言われたのに 404。この jar に限った失敗として数える
            if status in (404, 410) or 300 <= status < 400:
                raise NotNow(f"modrinth: ダウンロードが {status}", blame=True)
            raise self._not_ok("ダウンロード", status, headers)
        part = os.path.join(self.folder, sha1 + ".part")
        digest, total, started, ok = hashlib.sha1(), 0, self.clock(), False
        try:
            with resp, open(part, "wb") as out:
                declared = _seconds(headers, "Content-Length")
                if declared is not None and int(declared) != size:
                    raise NotNow("modrinth: 大きさが問い合わせの答えと違う", blame=True)
                while True:
                    try:
                        chunk = resp.read(65536)
                    except (http.client.HTTPException, OSError) as ex:
                        raise NotNow(f"modrinth: ダウンロードの途中で切れた（{type(ex).__name__}）")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size:
                        raise NotNow("modrinth: 大きさが問い合わせの答えを越えた", blame=True)
                    if self.clock() - started > self.deadline:
                        raise NotNow("modrinth: ダウンロードが時間切れ")
                    digest.update(chunk)
                    out.write(chunk)
            if total != size:
                raise NotNow("modrinth: ダウンロードが途中で切れた", blame=True)
            if digest.hexdigest() != sha1:
                raise NotNow("modrinth: SHA1 が合わない", blame=True)
            path = os.path.join(self.folder, sha1 + ".jar")
            os.replace(part, path)
            ok = True
            return path
        finally:
            self._add_usage(total)
            if not ok:
                try:
                    os.remove(part)
                except OSError:
                    pass

    def __call__(self, sha1):
        if not SHA1_RE.match(sha1):
            raise Refused("modrinth: SHA1 の形が違う")
        files = self._meta(sha1)
        if files is None:
            return None
        entry = next((f for f in files if isinstance(f, dict) and isinstance(f.get("hashes"), dict)
                      and str(f["hashes"].get("sha1", "")).lower() == sha1), None)
        if entry is None:
            raise NotNow("modrinth: 答えの中に SHA1 が合うファイルが無い", blame=True)
        name, size, url = safe_name(entry.get("filename", "")), entry.get("size"), entry.get("url")
        if not name.lower().endswith(".jar"):
            raise Refused("modrinth: jar ではない")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise NotNow("modrinth: 大きさが読めない", blame=True)
        if size > self.max_bytes:
            raise Refused(f"modrinth: 大きすぎる（{size // MB} MB）")
        parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
        if parts.scheme != "https" or parts.netloc not in self.HOSTS:  # netloc で比べるので、ポートや user@ 付きも外れる
            raise Refused("modrinth: ダウンロード元が決まりの外")
        return Fetched(self._download(sha1, url, size), name, True)
