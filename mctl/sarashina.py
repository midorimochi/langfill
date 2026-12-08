"""Sarashina（SB Intuitions）の API を呼ぶ所。チャットのモデルと、翻訳専用の API の 2 つ。

仕様は https://docs.sarashina.ai/ 。レート制限は 60 秒ごとの固定の枠で、越えると 429 と Retry-After が返る。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("SARASHINA_BASE_URL", "https://api.sarashina.ai/v1").rstrip("/")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY_FILE = os.path.join(os.path.dirname(ROOT), "Sarashina_api", "api_key.txt")

TRANSLATE_MODEL = "sarashina3.2-translate"
# 1 分あたりの回数の上限
RPM = {"sarashina3.2-mini-thinking": 30, "sarashina3-nano": 60, TRANSLATE_MODEL: 30}
# 出力トークンの上限（考える分も含む）
MAX_OUTPUT = {"sarashina3.2-mini-thinking": 32768, "sarashina3-nano": 8000}
THINKING = ("sarashina3.2-mini-thinking",)
TRANSLATE_MAX_CHARS = 5000
# 翻訳専用の API に、改行でつないで 1 回で送る量。上限（5,000 文字）の手前で切る
TRANSLATE_GROUP_CHARS = 3500
TRANSLATE_GROUP_LINES = 40

_last_request = {}


class Fatal(Exception):
    """設定の間違いなど、やり直しても同じ結果になる失敗。"""


class Transient(Exception):
    """混雑やサーバーの不調など、後でやり直せる失敗。"""


def _api_key():
    key = os.environ.get("SARASHINA_API_KEY")
    if not key and os.path.isfile(KEY_FILE):
        key = open(KEY_FILE, encoding="utf-8-sig").read().strip()
    if not key:
        raise Fatal("Sarashina の API キーが無い（環境変数 SARASHINA_API_KEY か Sarashina_api/api_key.txt）")
    return key


def _pace(model):
    """同じモデルへの呼び出しの間を、1 分の上限に収まるだけ空ける。"""
    gap = 60.0 / RPM.get(model, 6) * 1.1
    wait = _last_request.get(model, 0) + gap - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request[model] = time.monotonic()


def _post(path, body, model, timeout=600):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    for attempt in range(4):
        _pace(model)
        req = urllib.request.Request(BASE_URL + path, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + _api_key()})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as ex:
            detail = ex.read().decode("utf-8", errors="replace")[:300]
            if ex.code == 429 and attempt < 3:
                time.sleep(min(float(ex.headers.get("Retry-After") or 20), 90) + 1)
                continue
            if ex.code in (400, 401, 403, 404, 413):
                raise Fatal(f"HTTP {ex.code}: {detail}")
            raise Transient(f"HTTP {ex.code}: {detail}")
        except (urllib.error.URLError, TimeoutError) as ex:
            raise Transient(f"通信の失敗: {ex}")
    raise Transient("429 が続いた")


def _parse_json(text):
    text = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if m:
        text = m.group(1)
    return json.loads(text)


def chat(model, effort, system, payload, schema):
    """チャットのモデルで 1 回訳す。返すのは (id → 訳, 使用量, finish_reason)。"""
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": payload}],
        "temperature": 0.2,
        "max_completion_tokens": MAX_OUTPUT.get(model, 8000),
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "translations", "schema": schema, "strict": True}},
    }
    if model in THINKING:
        body["reasoning_effort"] = effort if effort in ("low", "medium", "high") else "high"
    resp = _post("/chat/completions", body, model)
    choice = resp["choices"][0]
    u = resp.get("usage") or {}
    usage = {
        "served_model": resp.get("model") or model,
        "input_tokens": u.get("prompt_tokens"),
        "output_tokens": u.get("completion_tokens"),
        "cache_read": 0, "cache_write": 0,
        "stop_reason": choice.get("finish_reason"),
    }
    if choice.get("finish_reason") == "length":
        return None, usage
    data = _parse_json(choice["message"].get("content") or "")
    return {int(item["id"]): item["ja"] for item in data["translations"]}, usage


def _translate_one(text, style):
    resp = _post("/translate", {"text": text, "source_lang": "en", "target_lang": "ja", "style": style},
                 TRANSLATE_MODEL)
    return resp.get("translated_text", "")


def translate_groups(texts, max_chars=TRANSLATE_GROUP_CHARS, max_lines=TRANSLATE_GROUP_LINES):
    """(番号, 文) を、1 回の要求にまとめて送る組に分ける。中に改行がある文は 1 つだけの組にする。"""
    groups, cur, size = [], [], 0
    for i, text in texts:
        if len(text) > TRANSLATE_MAX_CHARS:
            continue
        if "\n" in text:
            groups.append([(i, text)])
            continue
        if cur and (size + len(text) + 1 > max_chars or len(cur) >= max_lines):
            groups.append(cur)
            cur, size = [], 0
        cur.append((i, text))
        size += len(text) + 1
    if cur:
        groups.append(cur)
    return groups


def translate_each(texts, style="auto", one=_translate_one):
    """翻訳専用の API で (番号, 文) を訳す。キー名・前後の文・指示は渡せない。

    1 回の要求に入れられるのは文章 1 つ（5,000 文字まで）で、配列は受け付けない。
    だから短い文は改行でつないで 1 回で送り、返ってきた行を順に元の文に割り当てる。
    行の数が合わなかった組は、1 つずつ送り直す。5,000 文字を越える文は訳さない。
    style は文体（auto・plain = だ・である・polite = です・ます）。
    """
    answers, calls = {}, 0
    for group in translate_groups(texts):
        lines = []
        if len(group) > 1:
            calls += 1
            lines = [ln.strip() for ln in one("\n".join(t for _, t in group), style).split("\n") if ln.strip()]
        if len(lines) == len(group):
            answers.update({i: ln for (i, _), ln in zip(group, lines)})
            continue
        for i, text in group:
            calls += 1
            answers[i] = one(text, style)
    usage = {"served_model": TRANSLATE_MODEL, "input_tokens": None, "output_tokens": None,
             "cache_read": 0, "cache_write": 0, "stop_reason": "stop", "requests": calls}
    return answers, usage


def list_models():
    req = urllib.request.Request(BASE_URL + "/models", headers={"Authorization": "Bearer " + _api_key()})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return [m.get("id") for m in json.loads(resp.read().decode("utf-8")).get("data", [])]
