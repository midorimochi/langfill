"""LLM に渡す前の下ごしらえと、返ってきた訳の仕上げ。記号と用語をプログラムの側で扱う。

1. 記号（色コード・タグ・書式指定・改行など）を、番号つきの目印 ⟦0⟧ ⟦1⟧ … に置き換える。
   文の頭と末尾にある記号は LLM に渡さず、プログラムが付け直す。
2. 用語集にある名前を、渡す前に日本語に置き換える。
3. 訳が返ってきたら、目印を元の記号に戻す。目印が欠けたり増えたりしていたら、その訳は使わない。
"""
import re

from .markup import TOKEN_RE

PH_RE = re.compile(r"⟦\s*(\d+)\s*⟧")
# 段落の区切り: 改行（本物の改行、バックスラッシュ + n、バックスラッシュ + 改行）と <n> タグの並び
BREAK_RE = re.compile(r"((?:[ \t]*(?:\\\n|\\n|\n|<n>)[ \t]*)+)")


def split_breaks(text):
    """文を段落に分ける。返すのは (段落, その後ろの区切り) のリスト。区切りは LLM に渡さず、プログラムがつなぎ直す。"""
    parts = BREAK_RE.split(text)
    return [(parts[i], parts[i + 1] if i + 1 < len(parts) else "") for i in range(0, len(parts), 2)]
WORD_RE = re.compile(r"[A-Za-z][A-Za-z']*")
MAX_NGRAM = 5


class Masked:
    """prefix + core + suffix が原文。core の中の記号は目印になっている。"""

    def __init__(self, prefix, core, suffix, slots, fmt_slots):
        self.prefix, self.core, self.suffix = prefix, core, suffix
        self.slots = slots          # 目印の番号 → 元の記号の文字列
        self.fmt_slots = fmt_slots  # 書式指定の目印の番号（原文の順）


def mask(text):
    # 文を「ふつうの文字」と「記号」の列に分ける。隣り合う記号は 1 つにまとめる（書式指定だけは 1 つずつ）
    segs, pos = [], 0  # (種類, 文字列)。種類は "text"・"tok"・"fmt"
    for m in TOKEN_RE.finditer(text):
        if m.start() > pos:
            segs.append(("text", text[pos:m.start()]))
        kind = "fmt" if m.lastgroup == "fmt" else "tok"
        if kind == "tok" and segs and segs[-1][0] == "tok":
            segs[-1] = ("tok", segs[-1][1] + m.group())
        else:
            segs.append((kind, m.group()))
        pos = m.end()
    if pos < len(text):
        segs.append(("text", text[pos:]))

    def edge(seg):
        return seg[0] == "tok" or (seg[0] == "text" and not seg[1].strip())

    start, end = 0, len(segs)
    while start < end and edge(segs[start]):
        start += 1
    while end > start and edge(segs[end - 1]):
        end -= 1
    # 頭と末尾の記号をプログラムが預かるのは、間に記号が残らない時だけ（"&6Cardboard Box&r" など）。
    # 間に記号がある文で頭の色コードだけ預かると、訳で語順が変わった時に色の付く範囲がずれる
    if any(kind != "text" for kind, _ in segs[start:end]):
        start, end = 0, len(segs)
    prefix ="".join(s for _, s in segs[:start])
    suffix = "".join(s for _, s in segs[end:])
    slots, fmt_slots, parts = [], [], []
    for kind, s in segs[start:end]:
        if kind == "text":
            parts.append(s)
        else:
            if kind == "fmt":
                fmt_slots.append(len(slots))
            parts.append(f"⟦{len(slots)}⟧")
            slots.append(s)
    core = "".join(parts)
    lead = core[: len(core) - len(core.lstrip())]
    trail = core[len(core.rstrip()):]
    return Masked(prefix + lead, core.strip(), trail + suffix, slots, fmt_slots)


def unmask(masked, translated):
    """目印を元の記号に戻す。目印の過不足があれば ValueError。"""
    found = [int(n) for n in PH_RE.findall(translated)]
    if sorted(found) != list(range(len(masked.slots))):
        missing = sorted(set(range(len(masked.slots))) - set(found))
        extra = sorted(n for n in set(found) if found.count(n) > 1 or n >= len(masked.slots))
        raise ValueError(f"placeholder: 欠け {missing} 余り {extra}")
    slots = list(masked.slots)
    # 書式指定の順番が入れ替わっていたら、番号つきの形（%1$s）に書き換えて、値が正しい所に入るようにする
    order = [n for n in found if n in masked.fmt_slots]
    if len(order) >= 2 and order != masked.fmt_slots and all("$" not in slots[n] for n in masked.fmt_slots):
        for rank, n in enumerate(masked.fmt_slots, 1):
            slots[n] = f"%{rank}${slots[n][1:]}"
    out = PH_RE.sub(lambda m: slots[int(m.group(1))], translated.strip())
    if "⟦" in out or "⟧" in out:
        raise ValueError("placeholder: 壊れた目印が残っている")
    return masked.prefix + out + masked.suffix


def _singular(word):
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("es") and len(word) > 3 and word[-3] in "sxz":
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


# 辞書の値の出どころ（3 つ目）のうち、もっと長い名前の一部でも当てるもの。
# 親の MOD 自身の訳の名前は、"Squeezer Information" の Squeezer のような所にも当てる
# （アドオンでは、親の機械の名前に言葉を足した名前が多い）。
# MOD 自身の訳の名前（"mod"）は入れていない。入れると、見本ではクエストの 3 個で送る文が変わる
IN_LONGER_NAMES = ("parent",)


def _from_mod(value):
    return isinstance(value, tuple) and len(value) > 2 and value[2] in IN_LONGER_NAMES


# 辞書の値の出どころのうち、1 語の時は文の中に当てないもの（文の全体がその 1 語の時だけ使う）。
# 1 語の MOD の名前（"Create"）は、文の頭の動詞（"Create a new network."）と区別が付かない
ONE_WORD_WHOLE_ONLY = ("modname",)


def _whole_only(value):
    return isinstance(value, tuple) and len(value) > 2 and value[2] in ONE_WORD_WHOLE_ONLY


def find_terms(text, lookup):
    """text の中の用語を、左から、長いものを先にして探す。返すのは (始まり, 終わり, 辞書の値) のリスト。

    lookup は 小文字の英語 → 値。複数形（最後の語の s・es・ies）も同じ用語として扱う。
    当てるのは、名前として書かれている所だけ:
    - 大文字で始まっている
    - もっと長い名前の一部ではない（"Coal Generator" の Coal、"Light Green" の Green は当てない）。
      すぐ後ろの語が大文字で始まる時と、すぐ前の語が大文字で始まる時（文の頭の語と冠詞は除く）は当てない。
      出どころが `IN_LONGER_NAMES` に入っている値は、この決まりを外して当てる
    """
    words = [(m.start(), m.end()) for m in WORD_RE.finditer(text)]
    lowered = text.lower()

    def capital(k):
        return text[words[k][0]].isupper()

    def joined(k):  # k 番目の語が、前の語と空白 1 つでつながっているか
        return k > 0 and text[words[k - 1][1]:words[k][0]] == " "

    def sentence_start(k):
        return k == 0 or re.search(r"[.!?]\s+$", text[words[k - 1][1]:words[k][0]]) is not None

    def part_of_longer_name(i, n):
        last = i + n - 1
        if last + 1 < len(words) and joined(last + 1) and capital(last + 1):
            return True
        if joined(i) and capital(i - 1) and lowered[words[i - 1][0]:words[i - 1][1]] not in ("the", "a", "an") \
                and not sentence_start(i - 1):
            return True
        return False

    hits, i = [], 0
    while i < len(words):
        hit = None
        for n in range(min(MAX_NGRAM, len(words) - i), 0, -1):
            start, end = words[i][0], words[i + n - 1][1]
            phrase = lowered[start:end]
            if not capital(i):
                continue
            value = lookup.get(phrase)
            if value is None:
                last_start = words[i + n - 1][0]
                value = lookup.get(lowered[start:last_start] + _singular(lowered[last_start:end]))
            if value is not None and part_of_longer_name(i, n) and not _from_mod(value):
                value = None
            if value is not None and n == 1 and len(words) > 1 and _whole_only(value):
                value = None
            if value is not None:
                hit = (start, end, value, n)
                break
        if hit:
            hits.append(hit[:3])
            i += hit[3]
        else:
            i += 1
    return hits


def apply_terms(core, lookup):
    """core の中の用語を日本語に置き換える。返すのは (置き換えた文, 使った日本語のリスト)。"""
    out, used, pos = [], [], 0
    for start, end, value in find_terms(core, lookup):
        out.append(core[pos:start])
        out.append(value[1])
        used.append(value[1])
        pos = end
    out.append(core[pos:])
    return "".join(out), used


# ---- 記号に囲まれた語句（色を付けて強調されている語句。"&5Machine&r" の Machine など）

SMALL_WORDS = {"of", "the", "and", "for", "in", "on", "to", "a", "an", "with"}
MAX_WRAPPED_WORDS = 4
TERM_KEY_PREFIX = "mctl.term."
# 目印と目印の間が、英字・空白・アポストロフィ・ハイフンだけの所
SPAN_RE = re.compile(r"⟦(\d+)⟧([ \t]*)([A-Za-z][A-Za-z' \-]*?)([ \t]*)(?=⟦\d+⟧)")
# 色や書式を元に戻す記号。その後ろの語句は「囲まれている」とは見なさない
RESET_RE = re.compile(r"(?:[&§][rR]|<r>|\[#\]\(\)|</[A-Za-z][A-Za-z0-9_]*>|\$\(\))$")


def wrapped_spans(sent, masked):
    """sent（目印に置き換えた後の文）の中で、記号に囲まれている名前らしい語句。返すのは (始まり, 終わり, 語句) のリスト。

    拾うのは次の全部に当てはまる所だけ:
    - 前の目印が、色や書式を始める記号（元に戻す記号や書式指定ではない）
    - 1〜4 語で、最初の語が大文字で始まり、ほかの語も大文字で始まるか of・the などの短い語
    - 3 文字までの大文字だけの 1 語（略語）ではない
    小文字で始まる所（強調しただけの文の一部や、記号と記号の間のつなぎの文）は拾わない。
    """
    out = []
    for m in SPAN_RE.finditer(sent):
        n = int(m.group(1))
        if n >= len(masked.slots) or n in masked.fmt_slots or RESET_RE.search(masked.slots[n]):
            continue
        text = m.group(3)
        words = WORD_RE.findall(text)
        if len(text) < 2 or not 1 <= len(words) <= MAX_WRAPPED_WORDS or not words[0][0].isupper():
            continue
        if len(words) == 1 and len(text) <= 3 and text.isupper():  # EV・FE・GUI のような略語は訳さない
            continue
        if all(w[0].isupper() or w.lower() in SMALL_WORDS for w in words):
            out.append((m.start(3), m.end(3), text))
    return out


def term_key(text):
    """囲まれた語句をまとめる時の名前。大文字と小文字、単数と複数（最後の語）を同じものとして扱う。"""
    words = [w.lower() for w in WORD_RE.findall(text)]
    words[-1] = _singular(words[-1])
    return "_".join(words)


def apply_wrapped(sent, masked, lookup):
    """囲まれた語句を日本語に置き換える。lookup は term_key → 日本語。置き換えるのは囲まれている所だけで、
    ふつうの文の中の同じ単語には当てない。返すのは (置き換えた文, 使った日本語のリスト)。"""
    out, used, pos = [], [], 0
    for start, end, text in wrapped_spans(sent, masked):
        ja = lookup.get(term_key(text))
        if ja is None:
            continue
        out.append(sent[pos:start])
        out.append(ja)
        used.append(ja)
        pos = end
    out.append(sent[pos:])
    return "".join(out), used


def context_of(masked, text, width=240):
    """囲まれた語句を訳す時に、意味の手がかりとして渡す文。目印を除いた英語で、長ければ語句の周りだけ。"""
    plain = re.sub(r"\s+", " ", PH_RE.sub(" ", masked.core)).strip()
    if len(plain) <= width:
        return plain
    at = max(plain.find(text), 0)
    start = max(0, min(at - width // 2, len(plain) - width))
    return ("…" if start else "") + plain[start:start + width] + ("…" if start + width < len(plain) else "")


# 日本語に置き換えた名前のすぐ前に残った冠詞。そのまま渡すと、冠詞が「の」などに訳されることがある
ARTICLE_RE = re.compile(r"(?<![A-Za-z])(?:the|an?)[ \t]+((?:⟦\d+⟧)?)(?=[぀-ヿ一-鿿])", re.IGNORECASE)


def drop_articles(sent):
    """日本語（先に置き換えた名前）のすぐ前にある the・a・an を取る。間に目印が 1 つあってもよい。"""
    return ARTICLE_RE.sub(r"\1", sent)
