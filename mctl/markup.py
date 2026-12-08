"""訳の検査。原文にある書式の記号が、訳にも同じだけ残っているかを見る。

見る記号（mc2 の MOD とクエストを調べて、実際に出てきたもの）:
- 書式指定 `%s` `%d` `%1$s` `%.2f`、`%%`
- 色コード `§a`、`&a`、`&#RRGGBB`
- 本の色づけ `[#](8B0000)`…`[#]()`、リンクの行き先 `](...)`
- Patchouli のマクロ `$(...)`
- タグ `<r>` `<imp>` `<item>`
- 波かっこ `{@pagebreak}` `{image:...}`
- 改行の 3 つの書き方（バックスラッシュ + 本物の改行、バックスラッシュ + n、本物の改行だけ）
"""
import re
import unicodedata
from collections import Counter

TOKEN_RE = re.compile(
    r"(?P<pct>%%)"
    r"|(?P<fmt>%(?:(?P<idx>\d+)\$)?(?P<conv>[-+0,]*\d*(?:\.\d+)?[sdfxX]))"
    r"|(?P<sect>§[0-9a-fk-orA-FK-OR])"
    r"|(?P<amphex>&#[0-9A-Fa-f]{6})"
    r"|(?P<amp>&[0-9a-fk-or])"
    r"|(?P<mdcolor>\[#\]\([0-9A-Fa-f]*\))"
    r"|(?P<mdlink>\]\([^)\s]*\))"
    r"|(?P<macro>\$\([^)]*\))"
    r"|(?P<tag></?[A-Za-z][A-Za-z0-9_]*>)"
    r"|(?P<brace>\{[^{}\s][^{}]*\})"
    r"|(?P<bsnl>\\\n)"
    r"|(?P<bsn>\\n)"
    r"|(?P<nl>\n)"
)
# 改行の 3 つの書き方: バックスラッシュ + 本物の改行、バックスラッシュ + n の 2 文字、本物の改行だけ
BREAKS = ("bsnl", "bsn", "nl")
JAPANESE_RE = re.compile(r"[぀-ヿ一-鿿]")
# 数が合わなければ訳を捨てる記号
STRICT = ("pct", "sect", "amphex", "amp", "mdcolor", "mdlink", "macro", "tag", "brace")


def tokens(text):
    """記号の種類ごとの数え上げ。書式指定は (引数の番号, 変換) の組で数える。"""
    out = {name: Counter() for name in STRICT + ("fmt",) + BREAKS}
    implicit = 0
    for m in TOKEN_RE.finditer(text):
        kind = m.lastgroup
        if kind == "fmt":
            if m.group("idx"):
                idx = int(m.group("idx"))
            else:
                implicit += 1
                idx = implicit
            out["fmt"][(idx, m.group("conv"))] += 1
        elif kind == "sect" or kind == "amp":
            out[kind][m.group().lower()] += 1
        else:
            out[kind][m.group()] += 1
    return out


BARE_NL_RE = re.compile(r"(?<!\\)\n")


def repair(src, dst):
    """機械的に直せるものを直す。

    - JSON でやり取りする間にエスケープが 1 段落ちた改行を戻す（バックスラッシュ + n が本物の改行になった、
      バックスラッシュ + 改行のバックスラッシュが消えた）
    - 原文に無いのに訳の最後に足された、書式を戻すコード（&r・§r）を取る
    - 前後の空白を原文に合わせる
    """
    a = tokens(src)
    n = {k: sum(a[k].values()) for k in BREAKS}
    if n["nl"] == 0 and n["bsn"] > 0 and n["bsnl"] == 0:
        dst = BARE_NL_RE.sub(lambda m: "\\n", dst)
    elif n["nl"] == 0 and n["bsnl"] > 0 and n["bsn"] == 0:
        dst = BARE_NL_RE.sub(lambda m: "\\\n", dst)
    for reset in ("&r", "§r"):
        if dst.rstrip().endswith(reset) and not src.rstrip().endswith(reset) \
                and dst.count(reset) == src.count(reset) + 1:
            dst = dst.rstrip()[: -len(reset)]
    lead = src[: len(src) - len(src.lstrip())]
    trail = src[len(src.rstrip()):]
    return lead + dst.strip() + trail


def check(src, dst):
    """(捨てる理由のリスト, 注意のリスト) を返す。捨てる理由が空なら配ってよい。"""
    errors, warnings = [], []
    if not dst.strip():
        return ["empty"], warnings
    a, b = tokens(src), tokens(dst)
    if a["fmt"] != b["fmt"]:
        errors.append(f"fmt: {_show(a['fmt'])} -> {_show(b['fmt'])}")
    for kind in STRICT:
        if a[kind] != b[kind]:
            errors.append(f"{kind}: {_show(a[kind])} -> {_show(b[kind])}")
    # 改行は、書き方が変わったら捨てる（例: バックスラッシュ + n が本物の改行になった）。数だけの違いは注意にとどめる
    for kind in BREAKS:
        na, nb = sum(a[kind].values()), sum(b[kind].values())
        if (na == 0) != (nb == 0):
            errors.append(f"{kind}: {na} -> {nb}")
        elif na != nb:
            warnings.append(f"{kind}: {na} -> {nb}")
    # 名前だけ置き換えて、文の大半が英語のまま残っている訳は捨てる
    src_words, dst_words = _latin_words(src), _latin_words(dst)
    if src_words >= 6 and dst_words > src_words * 0.5:
        errors.append(f"untranslated: {src_words} -> {dst_words}")
    if _bare_percent(src) != _bare_percent(dst):
        warnings.append("bare_percent")
    if dst == src:
        warnings.append("same_as_source")
    elif not JAPANESE_RE.search(dst):
        warnings.append("no_japanese")
    if len(src) >= 20 and not (0.15 <= len(dst) / len(src) <= 3.0):
        warnings.append(f"length: {len(src)} -> {len(dst)}")
    # 原文の一部を落とした訳は捨てる。記号を除いた文字数の比で見る
    vs, vd = _visible(src), _visible(dst)
    for min_chars, ratio in OMITTED:
        if len(vs) >= min_chars:
            if len(vd) < len(vs) * ratio:
                errors.append(f"omitted: {len(vs)} -> {len(vd)}")
            break
    # 表示の幅が原文よりずっと広い訳に印を付ける（捨てない。枠に収まるかは原文の側からは分からない）
    ws, wd = width(vs), width(vd)
    if len(vs) >= WIDE_MIN_CHARS and wd > ws * WIDE_RATIO:
        warnings.append(f"wide: {ws} -> {wd}")
    # 日本語の訳の中に、原文の語句が英語のまま残っている訳は捨てる
    left = leftover(src, dst)
    if left:
        errors.append("leftover: " + " / ".join(left[:4]))
    return errors, warnings


# (記号を除いた原文の文字数がこれ以上, 訳の文字数の比がこれ未満なら捨てる)。長い方から当てる。
# 保存済みの訳で測った値: 日本語の訳は原文の 0.5 倍前後。欠けの無い訳の一番小さい比は、
# 200 文字以上で 0.36（392 個）、80〜199 文字で 0.28（196 個）。前半を落とした訳は 0.20 だった
OMITTED = ((200, 0.30), (80, 0.25))
# 幅の印を付ける範囲。保存済みの訳では、20 文字以上の原文 2,074 個のうち 1.5 倍を越えるのは 46 個（全部 80 文字未満）
WIDE_MIN_CHARS = 20
WIDE_RATIO = 1.5


# 訳に残った英語（`leftover`）。ふつうの小文字の英単語: 前後が英数字・_ : . / \ - や引用符でない
# （識別子・パス・コマンド・引用符の中の例は数えない）
_PLAIN_WORD = (r"(?<![A-Za-z0-9_:./\\\-'\"“”])[a-z]{2,}(?:'[a-z]+)?"
               r"(?![A-Za-z0-9_:/\\\-\"“”]|\.[A-Za-z0-9])")
LEFTOVER_RUN_RE = re.compile(_PLAIN_WORD + r"(?: " + _PLAIN_WORD + r")+")
# ふつうの語だけでできた区間（英数字・空白・ハイフン・アポストロフィ・読点。最後の句読点は許す）
LEFTOVER_SPAN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 '\-]|, )*[.,:;!?]*")
LOWER_WORD_RE = re.compile(r"(?<![A-Za-z])[a-z]{3,}")
# 名前の中に入るつなぎの語（Lens of the Miner）。大文字で始まる語に挟まれている時は残してよい
JOIN_WORDS = frozenset("of the and in for to on a an with from by at or".split())
# スラッシュコマンド（/ftbteams party create）。後ろに続く小文字の語は引数として扱い、並びに数えない
COMMAND_RE = re.compile(r"(?<![A-Za-z0-9])/[a-z][a-z_]*(?: [a-z][a-z_]*)*")
_CAP_BEFORE_RE = re.compile(r"[A-Z][A-Za-z0-9']* $")
_CAP_AFTER_RE = re.compile(r" [A-Z]")


def _name_like(segment):
    """大文字で始まる語があり、ほかの語が全部つなぎの語か数字（名前らしい区間）。"""
    words = [w.strip(".,:;!?") for w in segment.split()]
    return any(w[:1].isupper() for w in words) and all(
        w[:1].isupper() or w[:1].isdigit() or w in JOIN_WORDS for w in words if w)


def segments(text):
    """記号と記号の間（と両端）の文字列。空のものは入れない。"""
    out, pos = [], 0
    for m in TOKEN_RE.finditer(text):
        out.append(text[pos:m.start()])
        pos = m.end()
    out.append(text[pos:])
    return [s.strip() for s in out if s.strip()]


def leftover(src, dst):
    """日本語の訳の中に、英語のまま残った原文の語句のリスト。見るのは 2 つ:

    - 記号に挟まれた区間（強調した語句など）が、原文の区間と同じ英語のまま。ふつうの語だけでできていて、
      小文字で始まる 3 文字以上の語がある区間だけ（単位・コマンド・式と、名前らしい区間は残してよい。
      名前らしい区間 = 大文字で始まる語があり、ほかの語が全部つなぎの語: Redstone Flux、Lens of the Miner）
    - 小文字の英単語が 2 つ以上続いている（原文と同じ並びでなくても数える）。大文字で始まる語に挟まれた
      つなぎの語（Staff of the Sea の of the）と、スラッシュコマンドの引数は数えない

    記号の無い文の中に 1 語だけ残った英語は見つけない（名前や単位と区別が付かない）。
    """
    if not JAPANESE_RE.search(dst):
        return []
    found = []
    src_segs, dst_segs = set(segments(src)), segments(dst)
    if len(dst_segs) > 1:
        for seg in dst_segs:
            if seg in found or seg not in src_segs:
                continue
            if LEFTOVER_SPAN_RE.fullmatch(seg) and LOWER_WORD_RE.search(seg) and not _name_like(seg):
                found.append(seg)
    # 記号をまたいだ並びは数えない（記号の所に、語にならない文字を置く）。原文に無い並びも数える
    # （「if you will」を「you would like」と書き換えて残した訳があった）
    plain = COMMAND_RE.sub(" 　 ", TOKEN_RE.sub(" 　 ", dst))
    for m in LEFTOVER_RUN_RE.finditer(plain):
        run = m.group(0)
        in_name = all(w in JOIN_WORDS for w in run.split()) \
            and _CAP_BEFORE_RE.search(plain[:m.start()]) and _CAP_AFTER_RE.match(plain[m.end():])
        if not in_name and not any(run in f for f in found):
            found.append(run)
    return found


def _visible(text):
    """記号を除いて、空白をまとめた文。"""
    return re.sub(r"\s+", " ", TOKEN_RE.sub(" ", text)).strip()


def width(text):
    """表示の幅の目安。全角の文字を 2、ほかを 1 と数える（Patchouli の本の字の幅に近い。
    ツールチップなどの字では全角が 1.5 ほどなので、広めに出る）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _latin_words(text):
    """記号を除いた所にある、3 文字以上の英単語の数。"""
    return len(re.findall(r"[A-Za-z]{3,}", TOKEN_RE.sub(" ", text)))


def _bare_percent(text):
    return TOKEN_RE.sub("", text).count("%")


def _show(counter):
    return "[" + " ".join(f"{k}x{v}" if v > 1 else str(k) for k, v in sorted(counter.items(), key=str)) + "]"
