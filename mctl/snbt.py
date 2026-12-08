"""FTB Quests の lang ファイル（SNBT）の読み書き。

形は `{ キー: "文字列" }` か `{ キー: ["文字列" "文字列"] }`。区切りは空白か改行で、コンマは無い。
文字列の中のエスケープは `\\\\`（バックスラッシュ）と `\\"`（引用符）だけを解く。
`\\n` のようなものは、バックスラッシュと n の 2 文字のまま残す（FTB Quests が表示の時に改行として扱う）。
"""


class SnbtError(ValueError):
    pass


def _skip_ws(t, i):
    n = len(t)
    while i < n and (t[i].isspace() or t[i] == ","):
        i += 1
    return i


def _read_string(t, i):
    if t[i] != '"':
        raise SnbtError(f"位置 {i}: 文字列の始まりの引用符が無い")
    i += 1
    out = []
    n = len(t)
    while i < n:
        c = t[i]
        if c == "\\" and i + 1 < n:
            d = t[i + 1]
            out.append(d if d in '"\\' else c + d)
            i += 2
        elif c == '"':
            return "".join(out), i + 1
        else:
            out.append(c)
            i += 1
    raise SnbtError("文字列が閉じていない")


def parse_lang(text):
    """キー → 文字列、またはキー → 文字列のリスト。ファイルの中の順番を保つ。"""
    i = _skip_ws(text, 0)
    if i >= len(text) or text[i] != "{":
        raise SnbtError("先頭に { が無い")
    i += 1
    out = {}
    n = len(text)
    while True:
        i = _skip_ws(text, i)
        if i >= n:
            raise SnbtError("} で終わっていない")
        if text[i] == "}":
            return out
        if text[i] == '"':
            key, i = _read_string(text, i)
        else:
            j = text.index(":", i)
            key, i = text[i:j].strip(), j
        i = _skip_ws(text, i)
        if text[i] != ":":
            raise SnbtError(f"位置 {i}: キー {key!r} の後に : が無い")
        i = _skip_ws(text, i + 1)
        if text[i] == "[":
            items = []
            i += 1
            while True:
                i = _skip_ws(text, i)
                if text[i] == "]":
                    i += 1
                    break
                s, i = _read_string(text, i)
                items.append(s)
            out[key] = items
        else:
            out[key], i = _read_string(text, i)


def parse(text):
    """SNBT の全体を読む（クエストの定義のファイル用）。返すのは dict・list・str の入れ子。

    引用符の無い値（数・true など）は文字列のまま返す。`[I; 1, 2]` のような型つきの配列は、型の印を捨ててリストにする。
    """
    value, i = _read_value(text, _skip_ws(text, 0))
    if _skip_ws(text, i) != len(text):
        raise SnbtError(f"位置 {i}: 値の後ろに余分な文字がある")
    return value


def _read_value(t, i):
    n = len(t)
    if i >= n:
        raise SnbtError("値が無い")
    if t[i] == "{":
        out, i = {}, i + 1
        while True:
            i = _skip_ws(t, i)
            if i >= n:
                raise SnbtError("} で終わっていない")
            if t[i] == "}":
                return out, i + 1
            if t[i] == '"':
                key, i = _read_string(t, i)
            else:
                j = t.index(":", i)
                key, i = t[i:j].strip(), j
            i = _skip_ws(t, i)
            if i >= n or t[i] != ":":
                raise SnbtError(f"位置 {i}: キー {key!r} の後に : が無い")
            out[key], i = _read_value(t, _skip_ws(t, i + 1))
    if t[i] == "[":
        out, i = [], i + 1
        if t[i:i + 2] in ("I;", "L;", "B;"):
            i += 2
        while True:
            i = _skip_ws(t, i)
            if i >= n:
                raise SnbtError("] で終わっていない")
            if t[i] == "]":
                return out, i + 1
            value, i = _read_value(t, i)
            out.append(value)
    if t[i] == '"':
        return _read_string(t, i)
    j = i
    while j < n and not t[j].isspace() and t[j] not in ",]}":
        j += 1
    if j == i:
        raise SnbtError(f"位置 {i}: 読めない文字 {t[i]!r}")
    return t[i:j], j


def _quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump_lang(table):
    """parse_lang の逆。FTB Quests が書くのと同じ形にする。"""
    lines = ["{"]
    for key, value in table.items():
        if isinstance(value, list):
            if len(value) <= 1:
                lines.append(f"\t{key}: [{''.join(_quote(v) for v in value)}]")
            else:
                lines.append(f"\t{key}: [")
                lines.extend("\t\t" + _quote(v) for v in value)
                lines.append("\t]")
        else:
            lines.append(f"\t{key}: {_quote(value)}")
    lines.append("}")
    return "\n".join(lines) + "\n"
