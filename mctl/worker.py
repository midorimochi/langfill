"""依頼の列を回すワーカー（段 2）。API のサーバー（`server.py`）とは別のプロセスで動かす。

1 つの依頼 = 1 つの jar。順に:
1. jar をまだ取り込んでいなければ、取りに行って取り込む（取り方は `fetch.py`。手元のフォルダー → Modrinth の順）
2. その jar の名前空間ごとに、訳が要る原文を「その場の翻訳」で訳す

その場の翻訳（`Spot`）: Claude の API が使える間は Claude で訳し、使えない時と残った分は Sarashina の 3 段構えで訳す。
- 使えない = API キーが無い、認証に失敗した、クレジットが無い（`llm.Unavailable`）、1 日の上限に達した
- 使えないと分かったら、しばらく（cooldown 秒）は Claude を試さない
- Sarashina も使えない（キーが無い・認証の失敗・呼び出しが全部「今は無理」で終わった）時は、依頼を列に残して、
  その回を止める（`Paused`）。依頼を failed や done にしない（サーバーは、それらを 24 時間は列に入れ直さない）

待ち（Claude・Sarashina・jar の取得）は `State` のファイルにも書く。`--once` を繰り返し起動する動かし方でも、
前の回の待ちを守る。
"""
import argparse
import datetime
import json
import os
import time
import zipfile

from . import bundle, ingest, llm, sarashina
from . import fetch as fetching
from .fetch import LocalJars  # noqa: F401（前からの名前で使えるように）
from .plan import pending

SARASHINA_STAGES = (
    # (モデル, effort, 1 回に渡す数, 1 回に渡す文字数)
    (sarashina.TRANSLATE_MODEL, "low", 60, 6000),
    ("sarashina3-nano", "low", 10, 2500),
    ("sarashina3.2-mini-thinking", "low", 60, 6000),
)


class OverBudget(llm.Fatal):
    """その場の翻訳の、1 日の上限に達した。"""


class ProviderDown(llm.Fatal):
    """呼び出しが続けて失敗した。そのプロバイダーを、しばらく使えない扱いにする。"""


class Paused(Exception):
    """その場の翻訳が、今はどれも使えない。依頼は列に残して、後の回でやり直す。"""


class State:
    """起動をまたいで覚えておく待ち（JSON の 1 ファイル。path が無ければメモリーの中だけ）。"""

    def __init__(self, path=None):
        self.path, self.data = path, {}
        if path and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self.data = data if isinstance(data, dict) else {}
            except (ValueError, OSError):
                self.data = {}

    def get(self, name, default=0.0):
        value = self.data.get(name, default)
        return float(value) if isinstance(value, (int, float)) else default

    def set(self, **values):
        self.data.update(values)
        if self.path:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(self.path + ".tmp", self.path)


def _clock(clock, state):
    """ファイルに残す待ちは、起動をまたいで比べられる時計（time.time）で数える。"""
    return clock or (time.time if state is not None and state.path else time.monotonic)


def make_args(**kw):
    """`mctl translate` の引数と同じ形の入れ物（コマンドを通さずに同じ処理を呼ぶため）。"""
    base = dict(model=None, effort="low", set=None, ns=None, limit=None, max_entries=60, max_chars=6000,
                names_max_entries=60, names_max_chars=6000, dry_run=False, show=0, show_batches=0,
                names_model=None, no_names=False, only_names=False, label=None, translate_min_chars=100,
                style="polite", no_fallback=True, plain=False, done_labels=None, guard=None)
    base.update(kw)
    return argparse.Namespace(**base)


def spend_today(db, label, model, today=None):
    """その label で今日（このPCの日付）使った Claude の費用（ドル）。`runs` と `calls` の記録から出す。"""
    today = today or datetime.date.today().isoformat()
    row = db.execute(
        """SELECT SUM(c.input_tokens) AS i, SUM(c.output_tokens) AS o, SUM(c.cache_read) AS r, SUM(c.cache_write) AS w
           FROM calls c JOIN runs r ON r.id = c.run_id WHERE r.model = ? AND substr(r.started, 1, 10) = ?""",
        (label, today)).fetchone()
    return llm.cost_usd(model, row["i"] or 0, row["o"] or 0, row["r"] or 0, row["w"] or 0) or 0.0


def check_price(model):
    """値段が分からないモデルは断る（費用が 0 と数えられて、1 日の上限が効かなくなる）。"""
    if llm.is_claude(model) and model not in llm.PRICES:
        raise llm.Fatal(f"{model} の値段が分からないので、1 日の上限を数えられない（`llm.PRICES` に足す）")


class Spot:
    """その場の翻訳。Claude が使えれば Claude、使えなければ Sarashina。"""

    def __init__(self, run, claude_model="claude-haiku-5-5", claude_effort="low", claude_label=None, plain=False,
                 sarashina_label="tr→nano→mini", names_model="sarashina3.2-mini-thinking",
                 daily_usd=25.0, cooldown=3600.0, use_claude=True, use_sarashina=True, served_labels=(),
                 clock=None, log=print, state=None):
        if use_claude:
            check_price(claude_model)
        self.run = run  # run(db, args): `mctl translate` と同じ処理
        self.claude_model, self.claude_effort, self.plain = claude_model, claude_effort, plain
        self.claude_label = claude_label or claude_model
        self.sarashina_label, self.names_model = sarashina_label, names_model
        self.state = state if state is not None else State()
        self.daily_usd, self.cooldown, self.clock, self.log = daily_usd, cooldown, _clock(clock, state), log
        self.use_claude, self.use_sarashina = use_claude, use_sarashina
        # 配っているラベル。このどれかで検査を通った訳がある原文は、その場の翻訳では訳さない
        # （その場の翻訳は足りない所を埋めるだけ。もう訳がある MOD を丸ごと訳し直さない）
        self.served_labels = list(served_labels)

    @property
    def blocked_until(self):
        """Claude を試さない間の終わり。"""
        return self.state.get("claude_blocked_until")

    @blocked_until.setter
    def blocked_until(self, value):
        self.state.set(claude_blocked_until=value)

    @property
    def sarashina_blocked_until(self):
        return self.state.get("sarashina_blocked_until")

    def sarashina_ok(self):
        return self.use_sarashina and self.clock() >= self.sarashina_blocked_until

    def paused(self, db):
        """使うことにしているプロバイダーが、今はどれも使えない。"""
        if not (self.use_claude or self.use_sarashina):
            return False  # どちらも使わない設定（取り込みだけ）
        return not self.sarashina_ok() and not self.claude_ok(db)

    def sarashina_guard(self, db, before, limit=3):
        """Sarashina の呼び出しが続けて limit 回「今は無理」（回数の制限・サーバーの不調・通信の失敗）で終わったら止める。
        大きい MOD の途中で無料枠が尽きた時に、残りの全部の回で断られる呼び出しを出し続けないため。"""
        def check(model):
            rows = db.execute("SELECT error FROM calls WHERE id > ? ORDER BY id DESC LIMIT ?", (before, limit)).fetchall()
            if len(rows) == limit and all((r[0] or "").startswith("transient:") for r in rows):
                raise ProviderDown(f"続けて {limit} 回の呼び出しが失敗した")
        return check

    def _sarashina_down(self, ns, why):
        self.state.set(sarashina_blocked_until=self.clock() + self.cooldown)
        self.log(f"[worker] {ns}: Sarashina が使えない（{why}）。{int(self.cooldown)} 秒は試さない")
        raise Paused(f"sarashina: {why}")

    def _others(self, label):
        return [m for m in dict.fromkeys([*self.served_labels, self.claude_label, self.sarashina_label]) if m != label]

    def guard(self, db):
        def check(model):
            if llm.is_claude(model) and spend_today(db, self.claude_label, self.claude_model) >= self.daily_usd:
                raise OverBudget(f"1 日の上限 {self.daily_usd} ドルに達した")
        return check

    def claude_ok(self, db):
        if not self.use_claude or self.clock() < self.blocked_until:
            return False
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            return False
        return spend_today(db, self.claude_label, self.claude_model) < self.daily_usd

    def translate_ns(self, db, ns):
        """その名前空間の訳が要る原文を訳す。返すのは、使ったプロバイダーの名前のリスト。
        どのプロバイダーも使えなくて訳が残る時は `Paused` を投げる。"""
        used = []
        if self.paused(db):
            raise Paused("no provider")
        if self.claude_ok(db):
            used.append("claude")
            try:
                # 同じ原文を訳すのは 2 回まで。2 回目は、1 回目に検査を通らなかった原文だけが対象になる
                for _ in range(2):
                    if not pending(db, self.claude_label, ns=ns, done_labels=self._others(self.claude_label)):
                        break
                    # 物の名前と語句は、Sarashina の時と同じラベル（names_model）の訳を使う。Claude のラベルで
                    # 訳し直すと、配る時にそちらが勝って、もう配っている文の中の名前と食い違う。
                    # 下ごしらえをしない時（plain）は用語集を使わないので、名前をそろえる手段が無い
                    self.run(db, make_args(model=self.claude_model, effort=self.claude_effort, ns=ns,
                                           label=self.claude_label, plain=self.plain, guard=self.guard(db),
                                           names_model=None if self.plain else self.names_model,
                                           done_labels=self._others(self.claude_label)))
            except OverBudget as ex:
                self.log(f"[worker] {ns}: {ex}。残りは Sarashina に回す")
            except llm.Fatal as ex:  # キーが無い・認証の失敗・クレジットが無い・要求が通らない
                self.blocked_until = self.clock() + self.cooldown
                self.log(f"[worker] {ns}: Claude が使えない（{type(ex).__name__}: {ex}）。"
                         f"{int(self.cooldown)} 秒は Sarashina に回す")
        others = self._others(self.sarashina_label)
        if self.use_sarashina and pending(db, self.sarashina_label, ns=ns, done_labels=others):
            if not self.sarashina_ok():
                raise Paused("sarashina: waiting")
            used.append("sarashina")
            before = db.execute("SELECT COALESCE(MAX(id), 0) FROM calls").fetchone()[0]
            try:
                for model, effort, max_entries, max_chars in SARASHINA_STAGES:
                    self.run(db, make_args(model=model, effort=effort, ns=ns, label=self.sarashina_label,
                                           names_model=self.names_model, max_entries=max_entries, max_chars=max_chars,
                                           done_labels=others, guard=self.sarashina_guard(db, before)))
            except llm.Fatal as ex:  # キーが無い・認証の失敗・要求が通らない・続けて失敗した
                self._sarashina_down(ns, f"{type(ex).__name__}: {ex}"[:200])
            # 呼び出しが 1 つ残らず「今は無理」（回数の制限・サーバーの不調・通信の失敗）で終わった時も、使えない扱いにする
            calls, bad = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(error LIKE 'transient:%'), 0) FROM calls WHERE id > ?", (before,)).fetchone()
            if calls and bad == calls:
                self._sarashina_down(ns, f"{calls} 回の呼び出しが全部失敗した")
        return used


class Gate:
    """jar の取得が「今は取れない」になった後の待ち。待っている間は、もう取り込んである jar の依頼だけを処理する。
    待ちは続けて失敗するたびに倍にする（base 秒から cap 秒まで）。取れたら base に戻す。"""

    def __init__(self, base=60.0, cap=3600.0, clock=None, state=None):
        self.base, self.cap, self.clock = base, cap, _clock(clock, state)
        self.state = state if state is not None else State()

    @property
    def wait(self):
        return self.state.get("fetch_wait", self.base)

    @wait.setter
    def wait(self, value):
        self.state.set(fetch_wait=value)

    @property
    def until(self):
        return self.state.get("fetch_until")

    @until.setter
    def until(self, value):
        self.state.set(fetch_until=value)

    def blocked(self):
        return self.clock() < self.until

    def block(self, wait=None):
        """次に取得を試すまで待つ。wait（相手が言ってきた秒）が無ければ、自分の待ちを使って倍にする。"""
        used = self.wait if wait is None else wait
        if wait is None:
            self.wait = min(self.wait * 2, self.cap)
        self.until = self.clock() + used
        return used

    def opened(self):
        if self.wait != self.base:
            self.wait = self.base


def process_one(db, fetch, spot, labels, log=print, gate=None, max_tries=3):
    """列の先頭の依頼を 1 つ処理する。処理したら True、今できる依頼が無ければ False。

    列の順は「最後に触った時刻」の古い順（後回しにした依頼は列の後ろに回る）。
    fetch の答えは `fetch.py` の 4 通り。「今は取れない」の時は依頼を列に戻して、gate があれば取得をしばらく止める。
    """
    if spot.paused(db):  # 訳せるプロバイダーが無い間は、依頼に触らない
        return False
    blocked = gate is not None and gate.blocked()
    row = db.execute(
        "SELECT r.id, r.jar_sha1, r.locale, r.tries FROM requests r WHERE r.state = 'queued'"
        + (" AND EXISTS (SELECT 1 FROM sources s WHERE s.kind = 'jar' AND s.sha1 = r.jar_sha1)" if blocked else "")
        + " ORDER BY r.updated, r.id LIMIT 1").fetchone()
    if row is None:
        return False

    def finish(state, note=None, tries=None):
        db.execute("UPDATE requests SET state = ?, note = ?, tries = ?, updated = datetime('now') WHERE id = ?",
                   (state, note, row["tries"] if tries is None else tries, row["id"]))
        db.commit()

    finish("working")
    sha1, got = row["jar_sha1"], None
    try:
        source = bundle.source_of(db, sha1)
        if source is None:
            try:
                got = fetch(sha1)
                if got is None:
                    raise fetching.Missing("not found")
            except fetching.Missing as ex:
                log(f"[worker] {sha1[:12]}: jar が無い（{ex}）")
                finish("unavailable", str(ex)[:200])
                return True
            except fetching.Refused as ex:
                log(f"[worker] {sha1[:12]}: jar を取らない（{ex}）")
                finish("unavailable", f"refused: {ex}"[:200])
                return True
            except fetching.NotNow as ex:
                tries = row["tries"] + (1 if ex.blame else 0)
                wait = gate.block(ex.wait) if gate is not None else None
                if tries >= max_tries:
                    log(f"[worker] {sha1[:12]}: jar を {tries} 回取れなかったのでやめる（{ex}）")
                    finish("failed", f"fetch: {ex}"[:200], tries)
                else:
                    log(f"[worker] {sha1[:12]}: 今は jar を取れない（{ex}）。列に戻す"
                        + (f"。取得は {int(wait)} 秒止める" if wait is not None else ""))
                    finish("queued", f"later: {ex}"[:200], tries)
                return True
            if gate is not None:
                gate.opened()
            if not isinstance(got, fetching.Fetched):
                got = fetching.Fetched(got, fetching.safe_name(got), False)
            try:
                ingest.ingest_jar(db, got.path, name=got.name)
                ingest.ingest_mod_parents(db, got.path)
            except zipfile.BadZipFile:
                db.rollback()
                log(f"[worker] {sha1[:12]}: zip として読めない")
                finish("unavailable", "refused: not a zip")
                return True
            db.commit()
            source = bundle.source_of(db, sha1)
            if source is None:  # 取ってきた物の SHA1 が頼まれた物と違う
                finish("unavailable", "sha1 mismatch")
                return True
        namespaces = [r["ns"] for r in db.execute(
            """SELECT DISTINCT s.ns FROM strings s JOIN string_sources x ON x.string_id = s.id
               WHERE x.source_id = ? AND s.kind = 'lang' ORDER BY s.ns""", (source["id"],))]
        for ns in namespaces:
            used = spot.translate_ns(db, ns)
            log(f"[worker] {sha1[:12]} {ns}: " + ("・".join(used) if used else "訳すものなし"))
        left = bundle.pending_count(db, source["id"], labels, row["locale"])
        finish("done", f"left {left}")
    except Paused as ex:  # 訳せるプロバイダーが無い。依頼は列に残して、この回はここまで
        db.rollback()
        finish("queued", f"later: {ex}"[:200])
        return False
    except Exception as ex:  # 1 つの依頼の失敗で、ワーカーを止めない
        db.rollback()
        log(f"[worker] {sha1[:12]}: 失敗（{type(ex).__name__}: {ex}）")
        finish("failed", f"{type(ex).__name__}: {ex}"[:200])
    finally:
        fetching.done(got)  # 自分で取ってきた jar は、取り込んだら（失敗しても）消す
    return True


def run_forever(db, fetch, spot, labels, idle=5.0, once=False, log=print, gate=None):
    # 前に動かした時に処理の途中で止まった依頼を、列に戻す
    db.execute("UPDATE requests SET state = 'queued' WHERE state = 'working'")
    db.commit()
    gate = gate or Gate()
    while True:
        if not process_one(db, fetch, spot, labels, log, gate=gate):
            if once:  # 取得を待っている依頼が残っていても終わる
                return
            time.sleep(idle)
