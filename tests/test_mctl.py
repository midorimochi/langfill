"""API を呼ばない所のテスト。`python -m unittest discover tests` で動かす。"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mctl import ingest, llm, markup, prep, snbt  # noqa: E402
from mctl.store import source_hash  # noqa: E402

QUESTS = os.path.join(ROOT, "samples", "quests", "en_us.snbt")
VANILLA = os.path.join(ROOT, "samples", "vanilla")


class MarkupTest(unittest.TestCase):
    def ok(self, src, dst):
        errors, _ = markup.check(src, dst)
        self.assertEqual(errors, [], f"{src!r} -> {dst!r}")

    def bad(self, src, dst, kind):
        errors, _ = markup.check(src, dst)
        self.assertTrue(any(e.startswith(kind) for e in errors), f"{src!r} -> {dst!r}: {errors}")

    def test_plain(self):
        self.ok("Iron Ingot", "鉄インゴット")

    def test_format_kept(self):
        self.ok("Stored: %s / %s FE", "蓄電量: %s / %s FE")

    def test_format_reordered_with_numbers(self):
        self.ok("%s was slain by %s", "%1$sは%2$sに倒された")
        self.ok("%s was slain by %s", "%2$sが%1$sを倒した")
        self.bad("%s was slain by %s", "%1$sが%1$sを倒した", "fmt")

    def test_format_dropped(self):
        self.bad("Stored: %s / %s FE", "蓄電量: %s FE", "fmt")

    def test_format_swapped_without_numbers_is_same_multiset(self):
        # 番号なしのまま順番だけ変わっても、数と種類が同じなら通す（意味の入れ替わりは機械では見分けられない）
        self.ok("%s of %d", "%s の %d")

    def test_format_type_changed(self):
        self.bad("Level %d", "レベル %s", "fmt")

    def test_fullwidth_percent(self):
        self.bad("Speed: %s", "速度: ％ｓ", "fmt")

    def test_escaped_percent(self):
        self.ok("Reduces damage by up to 80%%.", "ダメージを最大80%%軽減する。")
        self.bad("Reduces damage by up to 80%%.", "ダメージを最大80%軽減する。", "pct")

    def test_section_codes(self):
        self.ok("§aActive§r", "§a稼働中§r")
        self.bad("§aActive§r", "稼働中", "sect")

    def test_ampersand_codes(self):
        self.ok("&5Budding Amethyst&r can be useful", "&5芽生えたアメジスト&rは役に立つ")
        self.bad("&5Budding Amethyst&r can be useful", "&5芽生えたアメジストは役に立つ", "amp")
        self.ok("react &#C2C969Iron Dust&r with Steam", "&#C2C969鉄の粉&rを蒸気と反応させる")
        self.bad("react &#C2C969Iron Dust&r with Steam", "&#C2C96A鉄の粉&rを蒸気と反応させる", "amphex")

    def test_book_colour_markup(self):
        src = "the [#](8B0000)Alchemy Array[#]() is old"
        self.ok(src, "[#](8B0000)錬金術陣[#]()は古い")
        self.bad(src, "[#](8B0000)錬金術陣は古い", "mdcolor")

    def test_tags(self):
        self.ok("The <item>Atomic Reconstructor<r> is <imp>great<r>", "<item>原子再構成機<r>は<imp>すごい<r>")
        self.bad("The <item>Atomic Reconstructor<r>", "<item>原子再構成機", "tag")

    def test_braces(self):
        self.ok("Read on. {@pagebreak}", "続きを読もう。{@pagebreak}")
        self.bad("Read on. {@pagebreak}", "続きを読もう。", "brace")

    def test_newline_count_is_only_warned(self):
        errors, warnings = markup.check("One\nTwo\nThree", "一\n二と三")
        self.assertEqual(errors, [])
        self.assertTrue(any(w.startswith("nl") for w in warnings))

    def test_newline_form_must_not_change(self):
        self.ok("One\\nTwo", "一\\n二")
        self.bad("One\\nTwo", "一\n二", "bsn")          # バックスラッシュ + n が本物の改行になった
        self.bad("One\nTwo", "一と二", "nl")            # 改行が消えた
        self.ok("One\\\n\\\nTwo", "一\\\n\\\n二")        # バックスラッシュ + 本物の改行（本の文章）
        self.bad("One\\\n\\\nTwo", "一\n\n二", "bsnl")

    def test_mostly_english_is_rejected(self):
        src = "The <item>Coal Generator<r> generates power through the use of everything that burns."
        self.bad(src, "The <item>石炭発電機<r> generates power through the use of everything that burns.", "untranslated")
        self.ok(src, "<item>石炭発電機<r>は、燃える物なら何でも使って電力を生み出す。")
        # 短い文や、英語の名前がいくつか残るだけの文は通す
        self.ok("Stored: %s FE", "蓄電量: %s FE")
        self.ok("Requires Applied Energistics and Mekanism to be installed for this feature.",
                "この機能には Applied Energistics と Mekanism の導入が必要です。")

    def test_omitted_is_rejected(self):
        src = ("The <item>Feeder<r> is a good alternative to a manual animal farm. <n>Place it in the middle of "
               "an animal pen and supply it with some wheat, seeds or carrots, depending on the animal you want "
               "to feed, and just wait. <n>It will stop on its own when there are enough animals nearby.")
        full = ("<item>フィーダー<r>は手動の動物農場に代わる便利な装置です。 <n>動物の囲いの中央に置き、"
                "餌を与えたい動物に合わせて小麦・種・ニンジンを入れて待つだけです。 <n>近くに動物が十分いると自動で止まります。")
        self.ok(src, full)
        # 後ろの 2 文を落とした訳。記号の数が合っていても捨てる
        self.bad(src, "<item>フィーダー<r>は手動の動物農場に代わる便利な装置です。 <n> <n>", "omitted")
        # 短い原文は、訳が短くても通す（比が安定しない）
        self.ok("Amount of heat produced per fuel tick.", "燃料の熱量")
        # 80〜199 文字の段。欠けの無い訳で比が一番小さかった実物（83 文字 → 23 文字、0.28）は通す
        self.ok("Amount of heat produced per fuel tick of a fuel's burn time in the Fuelwood Heater.",
                "薪木ストーブで燃料ティックごとに生成される熱量")
        self.bad("Amount of heat produced per fuel tick of a fuel's burn time in the Fuelwood Heater.",
                 "薪木ストーブで生成される熱量", "omitted")
        # 記号が長いだけの原文は、記号を除いた長さで比べる
        self.ok("&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969Iron",
                "&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969&#C2C969鉄")

    def test_wide_is_only_warned(self):
        errors, warnings = markup.check("This block is blacklisted", "このブロックはブラックリストに登録されています")
        self.assertEqual(errors, [])
        self.assertTrue(any(w.startswith("wide") for w in warnings), warnings)
        _, warnings = markup.check("This block is blacklisted", "このブロックは禁止されています")
        self.assertFalse(any(w.startswith("wide") for w in warnings), warnings)
        self.assertEqual(markup.width("鉄 RF"), 5)

    def test_leftover_english_is_rejected(self):
        # 強調した語句が英語のまま（2 語以上・1 語だけ）
        self.bad("It will <imp>stop generating<r> when powered by <imp>Redstone<r>.",
                 "<imp>レッドストーン<r>で動力が入ると<imp>stop generating<r>します。", "leftover")
        self.ok("It will <imp>stop generating<r> when powered by <imp>Redstone<r>.",
                "<imp>レッドストーン<r>で動力が入ると<imp>発電を止めます<r>。")
        self.bad("The <item>Drill<r> can also be <imp>dyed<r> in Minecraft's 16 colors.",
                 "<item>ドリル<r>は、Minecraftの16色で<imp>dyed<r>することもできます。", "leftover")
        # 記号の無い文の中に、小文字の英単語が 2 つ以上続いて残っている
        self.bad("The relay doesn't exist anymore or it is too far away!",
                 "リレーがもう存在しないか、または too far 離れています！", "leftover")
        self.assertEqual(markup.leftover("all the things this mod has to offer.", "このMODの has to offer.（提供するもの）"),
                         ["has to offer"])
        # 原文と違う並びに書き換えて残した英語も捨てる
        self.bad('Or "Booklet", if you will', "または「ブックレット」、そう you would like すれば", "leftover")
        # 残してよいもの: 大文字で始まる名前、単位、コマンド、式、引用符の中の例、識別子
        self.ok("Uses <imp>Redstone Flux<r> to work.", "<imp>Redstone Flux<r>で動きます。")
        # 名前の中のつなぎの語（of the）と、スラッシュコマンドの引数
        self.ok("The <item>Lens of the Miner<r> is useful.", "<item>Lens of the Miner<r>は便利です。")
        self.ok("Use the Staff of the Sea to swim.", "Staff of the Sea を使うと泳げます。")
        self.ok("Run /ftbteams party create to make a party.", "パーティーを作るには /ftbteams party create を実行します。")
        # つなぎの語でも、名前に挟まれていなければ捨てる
        self.bad("Works with &aEnergy&f and &eItems&f.", "&aエネルギー&f and &eアイテム&fで動きます。", "leftover")
        self.bad("The Lens of the Killer drops loot.", "レンズ of the 殺し屋は戦利品を落とします。", "leftover")
        self.ok("Energy: %s FE / pulse", "エネルギー: %s FE / pulse")
        self.ok("Run &o\\integrateddynamics networkdiagnostics&r to enable this.",
                "有効にするには、コマンド&o\\integrateddynamics networkdiagnostics&rを実行します。")
        self.ok("Select fields with &4[fieldA,fieldB]&0 or &4*&0", "&4[fieldA,fieldB]&0か&4*&0でフィールドを選べます")
        self.ok("Applying it to &3{ a: ”some value” }&0 gives a string.", "&3{ a: ”some value” }&0に適用すると文字列になります。")
        self.ok("Set the config option max_items to change this.", "設定の max_items で変えられます。")
        # 日本語の無い訳（英語のままが正しいもの）は、この検査では見ない
        self.assertEqual(markup.leftover("Sneak %s to open", "Sneak %s to open"), [])
        # 限界: 記号の無い文の中に 1 語だけ残った英語は見つけない
        self.assertEqual(markup.leftover("No Network online", "ネットワークなし online"), [])

    def test_same_and_empty(self):
        errors, warnings = markup.check("RF/t", "RF/t")
        self.assertEqual(errors, [])
        self.assertIn("same_as_source", warnings)
        self.assertEqual(markup.check("Iron", "  ")[0], ["empty"])

    def test_repair_whitespace(self):
        self.assertEqual(markup.repair(" Energy: ", "エネルギー:"), " エネルギー: ")

    def test_repair_lost_escape(self):
        # バックスラッシュ + n が本物の改行になって返ってきたら戻す
        self.assertEqual(markup.repair("One\\n\\nTwo", "一\n\n二"), "一\\n\\n二")
        # バックスラッシュ + 改行のバックスラッシュが消えたら戻す
        self.assertEqual(markup.repair("One\\\n\\\nTwo", "一\n\n二"), "一\\\n\\\n二")
        # 原文が本物の改行なら触らない
        self.assertEqual(markup.repair("One\nTwo", "一\n二"), "一\n二")

    def test_repair_trailing_reset(self):
        self.assertEqual(markup.repair("&6&lThermal Plant", "&6&l熱プラント&r"), "&6&l熱プラント")
        self.assertEqual(markup.repair("&6Box&r", "&6箱&r"), "&6箱&r")
        self.assertEqual(markup.repair("&6A&r and &6B", "&6A と &6B&r"), "&6A と &6B&r")  # 数が同じなら触らない

    def test_judge_status(self):
        batch = [{"id": 10, "ns": "m", "key": "a", "src_text": "Speed: %s"},
                 {"id": 11, "ns": "m", "key": "b", "src_text": "RF"},
                 {"id": 12, "ns": "m", "key": "c", "src_text": "Iron"},
                 {"id": 13, "ns": "m", "key": "d", "src_text": "Gold"}]
        items = llm.prepare(batch, {})
        self.assertEqual(items[0].sent, "Speed: ⟦0⟧")
        out = llm.judge(items, {0: "速度", 1: "RF", 2: "鉄"})
        self.assertEqual(out[10][1], "rejected")   # 目印が欠けた
        self.assertEqual(out[11][1], "same")
        self.assertEqual(out[12][1], "ok")
        self.assertNotIn(13, out)
        self.assertEqual(llm.judge(items, {0: "速度: ⟦0⟧"})[10][:2], ("速度: %s", "ok"))


LOOKUP = {
    "coal generator": ("Coal Generator", "石炭発電機", "names"),
    "lava": ("Lava", "溶岩", "vanilla"),
    "furnace": ("Furnace", "かまど", "vanilla"),
    "iron ingot": ("Iron Ingot", "鉄インゴット", "vanilla"),
    "metallurgic infuser": ("Metallurgic Infuser", "冶金吹込機", "mod"),
}


class SarashinaTest(unittest.TestCase):
    def test_translate_api_sends_lines_together(self):
        from mctl import sarashina

        def fake(text, style):
            lines = text.split("\n")
            if "merge" in text and len(lines) > 1:
                return "まとめた答え"  # 行の数が合わない答え
            return "\n\n".join("訳:" + ln for ln in lines)  # 空行が挟まっても、行の対応は崩れない

        # 短い文は 1 回で送る。5,000 文字を越える文は訳さない
        answers, usage = sarashina.translate_each([(0, "Iron"), (1, "Gold"), (2, "x" * 6000)], one=fake)
        self.assertEqual(answers, {0: "訳:Iron", 1: "訳:Gold"})
        self.assertEqual(usage["requests"], 1)
        # 行の数が合わなかった組は、1 つずつ送り直す
        answers, usage = sarashina.translate_each([(0, "merge a"), (1, "b")], one=fake)
        self.assertEqual(answers, {0: "訳:merge a", 1: "訳:b"})
        self.assertEqual(usage["requests"], 3)
        # 1 回に入れる量で組を分ける。中に改行がある文は 1 つだけの組
        groups = sarashina.translate_groups([(i, "a" * 1000) for i in range(5)] + [(9, "a\nb")])
        self.assertEqual(sorted([i for i, _ in g] for g in groups), [[0, 1, 2], [3, 4], [9]])

    def test_name_ending_with_symbol_is_taken_whole(self):
        # 記号で終わる名前も「名前そのもの」として扱い、別のラベルで訳してある訳をそのまま使う（LLM に渡さない）
        lookup = {
            "handy manual (wip)": ("Handy Manual (WIP)", "便利マニュアル (WIP)", "names", 7, "names-model"),
            "handy": ("Handy", "ハンディ", "names", 8, "names-model"),
        }
        rows = [{"id": 7, "ns": "m", "key": "item.m.manual", "src_text": "Handy Manual (WIP)"}]
        items = llm.prepare(rows, lookup, label="body")
        self.assertEqual(items[0].direct, "便利マニュアル (WIP)")
        # 同じラベルの自分の前の訳は使わない（訳し直すため）
        self.assertIsNone(llm.prepare(rows, lookup, label="names-model")[0].direct)

    def test_only_long_plain_text_goes_to_translate_api(self):
        long_plain = "This machine slowly turns any item you put into it into a pile of dust, " \
                     "and it needs a lot of power to keep running."
        rows = [
            {"id": 1, "ns": "m", "key": "a", "src_text": long_plain},
            {"id": 2, "ns": "m", "key": "b", "src_text": long_plain.replace("any item", "§aany item§r")},  # 記号がある
            {"id": 3, "ns": "m", "key": "c", "src_text": "Turns items into dust."},                        # 短い
            {"id": 4, "ns": "m", "key": "d", "src_text": "§e" + long_plain},                               # 頭の記号は預かる
            {"id": 5, "ns": "m", "key": "e", "src_text": "First short line.\nSecond short line.\n" + long_plain},
        ]
        items = llm.prepare(rows, {})
        self.assertEqual([it.row["id"] for it in items if llm.for_translate_api(it, 100)], [1, 4, 5])
        self.assertEqual([it.row["id"] for it in items if llm.for_translate_api(it, 0)], [1, 3, 4, 5])


class PrepTest(unittest.TestCase):
    def roundtrip(self, src):
        m = prep.mask(src)
        self.assertEqual(prep.unmask(m, m.core), src)
        return m

    def test_mask_strips_edges_and_numbers_the_rest(self):
        m = self.roundtrip("&9&lMetallurgic Infuser")
        self.assertEqual((m.prefix, m.core, m.suffix), ("&9&l", "Metallurgic Infuser", ""))
        m = self.roundtrip("&6Cardboard Box&r")
        self.assertEqual((m.prefix, m.core, m.suffix), ("&6", "Cardboard Box", "&r"))
        m = self.roundtrip("The <item>Coal Generator<r> makes <imp><rf> CF/t<r>. <n>Note")
        self.assertEqual(m.core, "The ⟦0⟧Coal Generator⟦1⟧ makes ⟦2⟧ CF/t⟦3⟧. ⟦4⟧Note")
        self.assertEqual(m.slots[2], "<imp><rf>")       # 隣り合う記号は 1 つの目印
        m = self.roundtrip("&c&lChemical &eOxidizer")    # 間に記号がある時は、頭の記号も目印にする
        self.assertEqual((m.prefix, m.core), ("", "⟦0⟧Chemical ⟦1⟧Oxidizer"))
        self.roundtrip(" Energy: %s / %s FE ")
        self.roundtrip("One\\n\\nTwo [#](8B0000)red[#]() end\\\n")
        self.roundtrip("%s")

    def test_unmask_rejects_missing_or_extra(self):
        m = prep.mask("The <item>Coal Generator<r> works")
        self.assertEqual(prep.unmask(m, "⟦0⟧石炭発電機⟦1⟧は動く"), "<item>石炭発電機<r>は動く")
        self.assertEqual(prep.unmask(m, "⟦ 0 ⟧石炭発電機⟦1⟧は動く"), "<item>石炭発電機<r>は動く")
        for bad in ("石炭発電機は動く", "⟦0⟧石炭発電機は動く", "⟦0⟧石炭⟦1⟧発電機⟦1⟧", "⟦0⟧石炭発電機⟦1⟧⟦2⟧"):
            with self.assertRaises(ValueError):
                prep.unmask(m, bad)

    def test_unmask_numbers_reordered_format_specifiers(self):
        m = prep.mask("%s was slain by %s")
        self.assertEqual(prep.unmask(m, "⟦0⟧は⟦1⟧に倒された"), "%sは%sに倒された")
        self.assertEqual(prep.unmask(m, "⟦1⟧が⟦0⟧を倒した"), "%2$sが%1$sを倒した")
        self.assertEqual(markup.check("%s was slain by %s", "%2$sが%1$sを倒した")[0], [])

    def test_terms(self):
        text, used = prep.apply_terms("Put Iron Ingots and lava into the Coal Generator, not a Furnace.", LOOKUP)
        self.assertEqual(text, "Put 鉄インゴット and lava into the 石炭発電機, not a かまど.")
        self.assertEqual(used, ["鉄インゴット", "石炭発電機", "かまど"])   # 複数形も当たる。小文字の 1 語は当てない

    def test_prepare_direct_and_holdout(self):
        rows = [{"id": 1, "ns": "ftbquests", "key": "quest.A.title", "src_text": "&9&lMetallurgic Infuser"},
                {"id": 2, "ns": "mekanism", "key": "block.mekanism.metallurgic_infuser", "src_text": "Metallurgic Infuser"},
                {"id": 3, "ns": "m", "key": "t", "src_text": "Needs a Furnace"}]
        items = llm.prepare(rows, LOOKUP, holdout_ids={2})
        self.assertEqual(items[0].direct, "&9&l冶金吹込機")     # 文全体が用語集の名前なら LLM を呼ばない
        self.assertIsNone(items[1].direct)                       # 人の訳と比べる原文は、自分の訳を引かない
        self.assertEqual(items[1].sent, "Metallurgic Infuser")
        self.assertEqual(items[2].sent, "Needs かまど")           # 置き換えた名前の前の冠詞は取る
        self.assertEqual([i for i, _, _ in llm.entries(items)], [0, 1])   # LLM に渡すのは 2 つだけ
        out = llm.judge(items, {0: "冶金注入機", 1: "炉が必要"})
        self.assertEqual(out[1][:2], ("&9&l冶金吹込機", "ok"))
        self.assertEqual(out[2][1], "ok")
        self.assertEqual(out[3][1], "rejected")                  # 決まっている名前（かまど）を使わなかった
        self.assertTrue(out[3][2][0].startswith("term"))
        # 自分自身の前の訳は用語として引かない（訳し直しにならないため）。同じ文の別の原文の訳は引く
        own = {"gold block": ("Gold Block", "金ブロック", "names", 5)}
        rows = [{"id": 5, "ns": "r", "key": "block.r.a", "src_text": "Gold Block"},
                {"id": 6, "ns": "r", "key": "block.r.b", "src_text": "Gold Block"}]
        items = llm.prepare(rows, own)
        self.assertIsNone(items[0].direct)
        self.assertEqual(items[1].direct, "金ブロック")

    def test_terms_skip_parts_of_longer_names(self):
        for text in ("The Coal Generators Mk Two", "a Light Green Slot", "Use the Dark Lava Pit"):
            self.assertEqual(prep.apply_terms(text, LOOKUP | {"green": ("Green", "緑色", "vanilla")})[1], [], text)
        self.assertEqual(prep.apply_terms("the toll rises", {"the toll": ("The Toll", "料金", "mod")})[1], [])

    def test_paragraphs_are_sent_separately(self):
        src = "&6Heat&r is made here. \\n\\nUse a Furnace.\\n\\n{@pagebreak}"
        rows = [{"id": 7, "ns": "ftbquests", "key": "quest.B.quest_desc#0", "src_text": src}]
        items = llm.prepare(rows, LOOKUP)
        self.assertEqual([text for _, _, text in llm.entries(items)], ["⟦0⟧Heat⟦1⟧ is made here.", "Use かまど."])
        out = llm.judge(items, {0: "⟦0⟧熱⟦1⟧はここで作られます。", 1: "かまどを使います。"})
        self.assertEqual(out[7][:2], ("&6熱&rはここで作られます。 \\n\\nかまどを使います。\\n\\n{@pagebreak}", "ok"))
        # 1 つの段落でも目印が欠けたら、その原文は使わない
        self.assertEqual(llm.judge(items, {0: "熱はここで作られます。", 1: "かまどを使います。"})[7][1], "rejected")
        self.assertNotIn(7, llm.judge(items, {0: "⟦0⟧熱⟦1⟧はここで作られます。"}))

    def test_articles_before_japanese_names_are_dropped(self):
        for src, want in (
                ("The ⟦0⟧エネベーター⟦1⟧ uses the 金床 and an 鉄インゴット.", "⟦0⟧エネベーター⟦1⟧ uses 金床 and 鉄インゴット."),
                ("Place a block near the machine", "Place a block near the machine"),   # 英語の前の冠詞は残す
                ("Use a ⟦0⟧%s⟦1⟧ here", "Use a ⟦0⟧%s⟦1⟧ here"),
                ("Mana 石 and Alpha 石", "Mana 石 and Alpha 石")):                      # 単語の一部の a は取らない
            self.assertEqual(prep.drop_articles(src), want)

    def wrapped(self, src):
        m = prep.mask(src)
        return m, [text for _, _, text in prep.wrapped_spans(m.core, m)]

    def test_wrapped_spans(self):
        _, found = self.wrapped("Some &5Machines&r can also use &8Upgrades&r and &9Blue&f or &3Cyan Bars&r.")
        self.assertEqual(found, ["Machines", "Upgrades", "Blue", "Cyan Bars"])
        # 色を変えながら続く名前は、色ごとに拾う
        self.assertEqual(self.wrapped("The &b&lDynamic &cTanks&r are big")[1], ["Dynamic", "Tanks"])
        self.assertEqual(self.wrapped("An <item>Enervator<r> and [#](8B0000)Orb of Vitae[#]() here")[1],
                         ["Enervator", "Orb of Vitae"])
        # 拾わないもの: 小文字で始まる強調、記号と記号の間のつなぎの文、書式指定の後ろ、長い文
        for src, want in (("It is &olazy&r here", []), ("The &5Machine&r Will Go &4Here&r", ["Machine", "Here"]),
                          ("Has %s Items %s left", []), ("<imp>natural resources<r> are used", []),
                          ("Gives [#](8B0000)EV[#]() and &lDUMP&r", ["DUMP"]),      # 短い略語は拾わない
                          ("<imp>Place The Refined Canola Oil On Ground<r> now", [])):
            self.assertEqual(self.wrapped(src)[1], want, src)

    def test_term_key_joins_case_and_plural(self):
        self.assertEqual({prep.term_key(t) for t in ("Machine", "Machines", "MACHINES")}, {"machine"})
        self.assertEqual(prep.term_key("Cyan Bars"), "cyan_bar")
        self.assertEqual(prep.term_key("Gas"), "gas")
        self.assertEqual(prep.term_key("Infuse Types"), "infuse_type")

    def test_wrapped_words_are_replaced_only_where_wrapped(self):
        src = "The &5Machines&r are great. Machines need the &6Heat&r of a Furnace."
        rows = [{"id": 8, "ns": "ftbquests", "key": "quest.C.quest_desc", "src_text": src}]
        items = llm.prepare(rows, LOOKUP, wrapped={"machine": "機械", "heat": "熱"})
        self.assertEqual(items[0].sent, "⟦0⟧機械⟦1⟧ are great. Machines need ⟦2⟧熱⟦3⟧ of かまど.")
        good = llm.judge(items, {0: "⟦0⟧機械⟦1⟧は素晴らしいです。機械には、かまどの⟦2⟧熱⟦3⟧が必要です。"})
        self.assertEqual(good[8][:2], ("&5機械&rは素晴らしいです。機械には、かまどの&6熱&rが必要です。", "ok"))
        bad = llm.judge(items, {0: "⟦0⟧マシン⟦1⟧は素晴らしいです。マシンには、かまどの⟦2⟧熱⟦3⟧が必要です。"})
        self.assertEqual((bad[8][1], bad[8][2][0]), ("rejected", "wrapped: 機械"))

    def test_context_goes_with_wrapped_words(self):
        m = prep.mask("Some &5Machines&r can also use &8Upgrades&r!")
        self.assertEqual(prep.context_of(m, "Upgrades"), "Some Machines can also use Upgrades !")
        rows = [{"id": 9, "ns": "ftbquests", "key": "mctl.term.upgrade", "src_text": "Upgrades", "is_name": True,
                 "context": prep.context_of(m, "Upgrades")}]
        payload = json.loads(llm.build_payload(llm.prepare(rows, LOOKUP)))
        self.assertEqual(payload["entries"], [{"id": 0, "key": "mctl.term.upgrade", "en": "Upgrades",
                                               "context": "Some Machines can also use Upgrades !"}])
        rows = [{"id": 3, "ns": "m", "key": "t", "src_text": "Needs a Furnace"}]
        self.assertNotIn("context", json.loads(llm.build_payload(llm.prepare(rows, LOOKUP)))["entries"][0])


class GlossaryTest(unittest.TestCase):
    def test_name_like(self):
        from mctl.glossary import name_like
        self.assertTrue(name_like("block.aa.coal_generator", "Coal Generator"))
        self.assertTrue(name_like("item.aa.canola", "Canola"))
        self.assertTrue(name_like("container.aa.solarPanel", "Solar Panel"))     # 2 語以上はどのキーでもよい
        self.assertTrue(name_like("parttype.id.display_panel", "Display Panel"))
        self.assertTrue(name_like("item.x.orb", "Orb of Vitae"))
        self.assertFalse(name_like("gui.mek.armor", "Armor"))                    # 1 語は物の名前のキーだけ
        self.assertFalse(name_like("tooltip.x", "Stored energy: %s"))
        self.assertFalse(name_like("book.x.title", "The Toll:"))
        self.assertFalse(name_like("tooltip.x", "Extends the duration"))
        self.assertFalse(name_like("item.x.y", "§aGreen Thing"))
        # 状態の表示は名前にしない（"No networks yet" の頭に当たって語順が崩れた）
        self.assertFalse(name_like("gui.ln.node.network.none", "No Network"))
        self.assertFalse(name_like("gui.aa.uncompleted", "Not Completed"))
        self.assertTrue(name_like("block.x.note_block", "Note Block"))

    @unittest.skipUnless(os.path.isdir(VANILLA), "バニラの lang が無い")
    def test_mod_name_stays_in_english(self):
        from mctl.glossary import Glossary
        from mctl.store import connect
        db = connect(":memory:")
        for key, en in (("itemGroup.actuallyadditions", "Actually Additions"),
                        ("tooltip.actuallyadditions.sub", "the features that Actually Additions")):
            db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES ('actuallyadditions',?,?,?,'lang')",
                       (key, source_hash(en), en))
        sid = db.execute("SELECT id FROM strings WHERE key = 'itemGroup.actuallyadditions'").fetchone()["id"]
        db.execute("INSERT INTO translations(string_id, locale, text, origin, model, status) "
                   "VALUES (?, 'ja_jp', '実際に追加', 'model', 'names', 'ok')", (sid,))
        g = Glossary(VANILLA)
        # 機械が訳した名前（「実際に追加」）より、MOD の名前は英語のまま、を優先する
        terms = g.term_dict(db, "actuallyadditions", ["names"])
        self.assertEqual(terms["actually additions"][:3], ("Actually Additions", "Actually Additions", "modname"))
        rows = [dict(r) for r in db.execute("SELECT id, ns, key, src_text FROM strings ORDER BY id")]
        items = llm.prepare(rows, terms)
        self.assertEqual(items[0].direct, "Actually Additions")                    # 名前そのものは英語のまま
        self.assertIn("Actually Additions", items[1].chunks[0].sent)               # 文の中でも置き換えない
        self.assertEqual(items[1].chunks[0].terms, ["Actually Additions"])         # 訳に残っているかを検査で見る
        # 強調されていても、囲まれた語句として訳さない（語句の候補にも、置き換えにも入れない）
        from mctl import plan
        en = "Most items from <imp>Actually Additions<r> need <imp>Crystals<r>."
        db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES ('actuallyadditions','booklet.aa.t',?,?,'lang')",
                   (source_hash(en), en))
        db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) "
                   "VALUES ('actuallyadditions','mctl.term.actually_addition','x','Actually Additions','term')")
        tid = db.execute("SELECT id FROM strings WHERE kind = 'term'").fetchone()["id"]
        db.execute("INSERT INTO translations(string_id, locale, text, origin, model, status) "
                   "VALUES (?, 'ja_jp', '実際に追加', 'model', 'names', 'ok')", (tid,))
        row = dict(db.execute("SELECT id, ns, key, src_text FROM strings WHERE key = 'booklet.aa.t'").fetchone())
        needed = plan.needed_terms(db, g, [row], ["names"], "names", create=False)
        self.assertEqual([r["src_text"] for r in needed], ["Crystals"])
        item = llm.prepare([row], terms, wrapped=g.wrapped_lookup(db, "actuallyadditions", ["names"]))[0]
        self.assertIn("Actually Additions", item.chunks[0].sent)
        self.assertNotIn("実際に追加", item.chunks[0].sent)

    def test_one_word_mod_name_is_not_applied_inside_a_sentence(self):
        lookup = {"create": ("Create", "Create", "modname"), "ars nouveau": ("Ars Nouveau", "Ars Nouveau", "modname")}
        self.assertEqual(prep.find_terms("Create a new network.", lookup), [])     # 文の頭の動詞に当てない
        self.assertEqual(len(prep.find_terms("Create", lookup)), 1)                # 名前そのものは英語のまま
        self.assertEqual(len(prep.find_terms("Added by Ars Nouveau.", lookup)), 1)  # 2 語以上は文の中でも当てる

    @unittest.skipUnless(os.path.isdir(VANILLA), "バニラの lang が無い")
    def test_wrapped_words_use_the_translation_of_the_mod_the_text_is_about(self):
        from mctl.glossary import Glossary
        from mctl.store import connect
        db = connect(":memory:")
        lang = [("mek", "gui.mek.speed", "Speed", "スピード"), ("mek", "side.mek.extra", "Extra", "その他"),
                ("mek", "side.mek.input", "Input", "搬入"), ("mek", "bool.mek.input", "Input", "入力"),
                ("mek", "color.mek.orange", "Orange", "橙"), ("mek", "tip.mek.full", "Speed: %s", "速さ: %s"),
                ("other", "book.other.advanced", "Advanced", "上級者向け"), ("other", "gui.other.speed", "Speed", "速度")]
        for i, (ns, key, en, ja) in enumerate(lang):
            db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES (?,?,?,?,'lang')",
                       (ns, key, source_hash(en), en))
            db.execute("INSERT INTO existing(key, locale, text, source_id) VALUES (?,'ja_jp',?,1)", (key, ja))
        db.execute("INSERT INTO quest_mods(obj_id, ns) VALUES ('0A1B', 'mek')")
        g = Glossary(VANILLA)
        human = g.human_wrapped(db, ("mek",))
        self.assertEqual((human["speed"], human["extra"], human["orange"]), ("スピード", "その他", "橙"))
        self.assertNotIn("input", human)       # 同じ MOD の中で訳が分かれている語句は使わない
        self.assertNotIn("advanced", human)    # ほかの MOD の訳は使わない
        self.assertEqual(human["cyan"], "青緑色")  # MOD に無い色の名前はバニラの訳
        # クエストの文は、定義から取り込んだ「扱っている MOD」の訳を使う。分からないクエストは色の名前だけ
        self.assertEqual(g.related_mods(db, "ftbquests", "quest.0a1b.quest_desc#2"), ("mek",))
        self.assertEqual(g.related_mods(db, "ftbquests", "quest.FFFF.title"), ())
        self.assertEqual(g.related_mods(db, "mek", "gui.mek.speed"), ("mek",))
        lookup = g.wrapped_lookup(db, "ftbquests", [])
        rows = [{"id": 1, "ns": "ftbquests", "key": "quest.0A1B.title", "src_text": "Use &eSpeed&r and &bAdvanced&r"},
                {"id": 2, "ns": "ftbquests", "key": "quest.FFFF.title", "src_text": "Use &eSpeed&r and &3Cyan&r"}]
        items = llm.prepare(rows, {}, wrapped=lookup)
        self.assertEqual(items[0].sent, "Use ⟦0⟧スピード⟦1⟧ and ⟦2⟧Advanced⟦3⟧")
        self.assertEqual(items[1].sent, "Use ⟦0⟧Speed⟦1⟧ and ⟦2⟧青緑色⟦3⟧")
        # 機械の訳: 先のモデルが「英語のまま」と答えた語句は、後のモデルの訳を使わない
        tid = db.execute("""INSERT INTO strings(ns, key, src_hash, src_text, kind)
                            VALUES ('ftbquests', 'mctl.term.minecraft', 'h', 'Minecraft', 'term')""").lastrowid
        for model, text, status in (("nano", "マインクラフト", "ok"), ("mini", "Minecraft", "same")):
            db.execute("""INSERT INTO translations(string_id, locale, text, origin, model, status)
                          VALUES (?, 'ja_jp', ?, 'model', ?, ?)""", (tid, text, model, status))
        self.assertEqual(g.wrapped_dict(db, "ftbquests", ["nano"]), {"minecraft": "マインクラフト"})
        self.assertEqual(g.wrapped_dict(db, "ftbquests", ["mini", "nano"]), {})

    @unittest.skipUnless(os.path.isdir(VANILLA), "バニラの lang が無い")
    def test_addon_uses_the_parent_mods_own_translation(self):
        from mctl.glossary import Glossary
        from mctl.store import connect
        db = connect(":memory:")
        lang = [("base", "block.base.squeezer", "Squeezer", "圧搾器"), ("base", "block.base.basin", "Drying Basin", "乾燥槽"),
                ("base", "gui.base.fluid", "Fluid", "流体"), ("base", "gui.base.mode", "Mode", "モード"),
                ("addon", "block.addon.basin", "Drying Basin", "乾燥皿"), ("addon", "gui.addon.mode", "Mode", "様式"),
                ("addon", "gui.addon.mode2", "Mode", "方式"), ("addon", "block.addon.squeezer", "Squeezer", None),
                ("other", "block.other.squeezer", "Squeezer", "しぼり機")]
        ids = {}
        for ns, key, en, ja in lang:
            ids[key] = db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES (?,?,?,?,'lang')",
                                  (ns, key, source_hash(en), en)).lastrowid
            if ja:
                db.execute("INSERT INTO existing(key, locale, text, source_id) VALUES (?,'ja_jp',?,1)", (key, ja))
        db.execute("INSERT INTO mod_parents(ns, parent) VALUES ('addon', 'base')")
        db.execute("""INSERT INTO translations(string_id, locale, text, origin, model, status)
                      VALUES (?, 'ja_jp', '圧搾機', 'model', 'm', 'ok')""", (ids["block.addon.squeezer"],))
        g = Glossary(VANILLA)
        self.assertEqual(g.parents(db, "addon"), ("base",))
        terms = g.term_dict(db, "addon", ["m"])
        self.assertEqual(terms["squeezer"][1:3], ("圧搾器", "parent"))     # 親の人の訳は、自分の機械の訳より優先
        self.assertEqual(terms["drying basin"][1:3], ("乾燥皿", "mod"))    # 自分の MOD 自身の訳があれば、そちら
        self.assertEqual(g.term_dict(db, "base", ["m"])["squeezer"][1], "圧搾器")
        self.assertNotIn("squeezer", g.term_dict(db, "other2", ["m"]))     # 親でない MOD の訳は使わない
        # 親の名前は、後ろに大文字の語が続く所（もっと長い名前の一部）にも当てる。自分の MOD の名前は当てない
        rows = [{"id": 90, "ns": "addon", "key": "gui.addon.a", "src_text": "Squeezer Information"},
                {"id": 91, "ns": "addon", "key": "gui.addon.b", "src_text": "Drying Basin Information"}]
        items = llm.prepare(rows, terms)
        self.assertEqual([it.sent for it in items], ["圧搾器 Information", "Drying Basin Information"])
        # 囲まれた語句: 親は、自分の MOD に訳が無い語句だけを埋める
        human = g.human_for(db, "addon", "gui.addon.x")
        self.assertEqual(human["fluid"], "流体")
        self.assertEqual(human["drying_basin"], "乾燥皿")
        self.assertNotIn("mode", human)   # 自分の MOD で訳が分かれている語句を、親の訳で決めない
        self.assertEqual(g.human_for(db, "base", "gui.base.x")["mode"], "モード")
        # クエストの文: 扱っている MOD（addon）の訳と、その親（base）の訳を同じ決まりで使う
        db.execute("INSERT INTO quest_mods(obj_id, ns) VALUES ('0A1B', 'addon')")
        quest = g.human_for(db, "ftbquests", "quest.0A1B.quest_desc#0")
        self.assertEqual((quest["fluid"], quest["drying_basin"]), ("流体", "乾燥皿"))
        self.assertNotIn("mode", quest)
        self.assertNotIn("fluid", g.human_for(db, "ftbquests", "quest.FFFF.title"))

    def test_own_translation_under_another_label_is_used_as_is(self):
        lookup = {"enervator": ("Enervator", "エナベーター", "names", 5, "mini")}
        rows = [{"id": 5, "ns": "aa", "key": "block.aa.enervator", "src_text": "Enervator"}]
        self.assertIsNone(llm.prepare(rows, lookup, label="mini")[0].direct)   # 同じラベルなら訳し直す
        self.assertEqual(llm.prepare(rows, lookup, label="two-step")[0].direct, "エナベーター")

    @unittest.skipUnless(os.path.isdir(VANILLA), "バニラの lang が無い")
    def test_quest_text_uses_the_names_of_the_mods_the_quest_is_about(self):
        from mctl import plan
        from mctl.glossary import Glossary
        from mctl.store import connect
        db = connect(":memory:")
        lang = [("cr", "block.cr.belt", "Belt", "メカニカルベルト"), ("cr", "block.cr.press", "Mechanical Press", "メカニカルプレス"),
                ("cr", "cr.tooltip.when_used", "When Used", "ブレイズバーナーに使ったとき"),
                ("boom", "item.boom.mine", "Mine", "地雷"), ("boom", "item.boom.launcher", "Rocket Launcher", "ロケットランチャー"),
                ("a", "block.a.tank", "Steel Tank", "鋼鉄タンク"), ("b", "block.b.tank", "Steel Tank", "スチールタンク"),
                ("lib", "item.lib.wrench", "Wrench", "レンチ"), ("addon", "item.addon.core", "Core", None)]
        ids = {}
        for ns, key, en, ja in lang:
            ids[key] = db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES (?,?,?,?,'lang')",
                                  (ns, key, source_hash(en), en)).lastrowid
            if ja:
                db.execute("INSERT INTO existing(key, locale, text, source_id) VALUES (?,'ja_jp',?,1)", (key, ja))
        db.execute("""INSERT INTO translations(string_id, locale, text, origin, model, status)
                      VALUES (?, 'ja_jp', 'コア', 'model', 'm', 'ok')""", (ids["item.addon.core"],))
        db.execute("INSERT INTO mod_parents(ns, parent) VALUES ('cr', 'lib')")
        db.executemany("INSERT INTO quest_mods(obj_id, ns) VALUES (?,?)", [("0A1B", "cr"), ("0C2D", "addon")])
        g = Glossary(VANILLA)
        lookup = g.term_lookup(db, "ftbquests", ["m"])
        about_cr = lookup({"ns": "ftbquests", "key": "quest.0A1B.quest_desc#0"})
        other = lookup({"ns": "ftbquests", "key": "quest.FFFF.title"})
        # 扱う MOD の名前は、1 語でも、物の名前のキーでなくても使う。親の MOD の名前も使う
        self.assertEqual((about_cr["belt"][1], about_cr["when used"][1], about_cr["wrench"][1]),
                         ("メカニカルベルト", "ブレイズバーナーに使ったとき", "レンチ"))
        self.assertEqual(lookup({"ns": "ftbquests", "key": "task.0C2D.title"})["core"][1:3], ("コア", "names"))  # 機械の訳も
        # ほかの MOD の名前は、物の名前のキーに付いた 2 語以上のものだけ。1 語の名前は当てない
        for name in ("belt", "mine", "when used", "wrench", "core"):
            self.assertNotIn(name, other)
        self.assertEqual((other["mechanical press"][1], other["rocket launcher"][1]), ("メカニカルプレス", "ロケットランチャー"))
        self.assertNotIn("mine", about_cr)
        # MOD によって訳が違う名前は、どちらも扱わないクエストには当てない
        self.assertNotIn("steel tank", other)
        # バニラの名前は、どのクエストにも
        self.assertEqual(other["water"][1], "水")
        # MOD の文は、今までどおり 1 つの辞書（その MOD の名前だけ）
        self.assertEqual(set(g.term_lookup(db, "cr", ["m"])({"ns": "cr", "key": "x"})) - set(g.vanilla),
                         {"belt", "mechanical press", "when used", "wrench"})
        # 下ごしらえと、囲まれた語句の拾い方も、行ごとの辞書を使う
        rows = [{"id": 1, "ns": "ftbquests", "key": "quest.0A1B.title", "src_text": "It doesn't Mine, but &eBelts&r move items"},
                {"id": 2, "ns": "ftbquests", "key": "quest.FFFF.title", "src_text": "It doesn't Mine, but &eBelts&r move items"}]
        items = llm.prepare(rows, lookup)
        self.assertEqual([it.sent for it in items], ["It doesn't Mine, but ⟦0⟧メカニカルベルト⟦1⟧ move items",
                                                     "It doesn't Mine, but ⟦0⟧Belts⟦1⟧ move items"])
        needed = plan.needed_terms(db, g, rows, ["m"], "m", create=False)
        self.assertEqual([r["src_text"] for r in needed], ["Belts"])   # 扱わないクエストの Belts は、語句として訳す


class SnbtTest(unittest.TestCase):
    def test_parse(self):
        t = snbt.parse_lang('{\n\ta.title: "He said \\"hi\\""\n\tb.desc: [\n\t\t"one\\\\ntwo"\n\t\t""\n\t]\n\tc: ["x"]\n}\n')
        self.assertEqual(t["a.title"], 'He said "hi"')
        self.assertEqual(t["b.desc"], ["one\\ntwo", ""])
        self.assertEqual(t["c"], ["x"])

    def test_parse_any_and_quest_mods(self):
        chapter = snbt.parse("""{
            filename: "mek"
            images: [{ height: 1.0d, image: "atm:textures/a.png" }]
            quests: [
                { id: "0A1B", size: 1.5d, tasks: [{ id: "11AA", item: { count: 1, id: "mekanism:metallurgic_infuser" }, type: "item" }]
                  rewards: [{ id: "22BB", item: "ae2:drive", type: "item" }] }
                { id: "0C2D", tasks: [{ id: "33CC", type: "item", item: { components: { "ftbfiltersystem:filter": "or(item(mekanism:basic_tank)item_tag(c:ingots/steel)item(alltheores:steel_ingot))" }, id: "ftbfiltersystem:smart_filter" } }] }
                { id: "0E3F", tasks: [{ id: "44DD", item: "minecraft:iron_ingot", type: "item" }, { id: "55EE", type: "checkmark" }] }
            ]
            ids: [I; 1, 2]
        }""")
        self.assertEqual(chapter["quests"][0]["size"], "1.5d")
        self.assertEqual(chapter["ids"], ["1", "2"])
        mods = ingest.quest_mods_of(chapter)
        self.assertEqual(mods["0A1B"], {"mekanism"})                  # 報酬のアイテム（ae2）は見ない
        self.assertEqual(mods["11AA"], {"mekanism"})                  # タスクの id にも付ける
        self.assertEqual(mods["0C2D"], {"mekanism", "alltheores"})    # フィルターの中のアイテムを見る
        self.assertNotIn("0E3F", mods)                                # バニラのアイテムだけのクエスト
        self.assertEqual(ingest.quest_object_id("quest.0a1b.quest_desc#3"), "0A1B")
        self.assertIsNone(ingest.quest_object_id("mctl.term.speed"))
        # 章の主な MOD: 扱う MOD が分かるクエスト（2 個）の 10% 以上が扱っている MOD を、章の中の id の全部に付ける
        chapter["id"] = "7F7F"
        main = ingest.chapter_mods_of(chapter)
        self.assertEqual(main["0E3F"], {"mekanism", "alltheores"})    # タスクにバニラのアイテムしか無いクエストにも付く
        self.assertEqual(set(main), {"7F7F", "0A1B", "0C2D", "0E3F", "11AA", "33CC", "44DD", "55EE"})   # 報酬の id には付けない
        # 何でも少しずつ出てくる章では、多く出てくる MOD だけを拾う
        quests = [{"id": f"A{i:03X}", "tasks": [{"id": f"B{i:03X}", "item": "bees:comb", "type": "item"}]} for i in range(20)]
        quests[0]["tasks"].append({"id": "C000", "item": "rare:ingot", "type": "item"})
        self.assertEqual(ingest.chapter_mods_of({"id": "9E9E", "quests": quests})["9E9E"], {"bees"})
        self.assertEqual(ingest.chapter_mods_of({"id": "1D1D", "quests": [{"id": "2E2E", "tasks": []}]}), {})

    def test_mod_parents(self):
        toml = '''
modLoader = "javafml"
[[mods]]
modId = "base"
[[mods]]
modId = "addon"
[[dependencies.base]]
modId = "minecraft"
type = "required"
[[dependencies.base]]
modId = "corelib"
type = "required"
[[dependencies.addon]]
modId = "neoforge"
type = "required"
[[dependencies.addon]]
modId = "base"
type = "required"
[[dependencies.addon]]
modId = "jei"
type = "optional"
[[dependencies.addon]]
modId = "badmod"
type = "incompatible"
[[dependencies.old]]
modId = "curios"
mandatory = true
[[dependencies.old]]
modId = "patchouli"
mandatory = false
'''
        # required（古い書き方では mandatory = true）の依存先だけ。ゲーム本体と MOD ローダーは除く
        self.assertEqual(ingest.mod_parents_of(toml), {"base": {"corelib"}, "addon": {"base"}, "old": {"curios"}})
        self.assertEqual(ingest.mod_parents_of("これは TOML ではない = = ="), {})

    @unittest.skipUnless(os.path.isfile(QUESTS), "クエストの見本が無い")
    def test_roundtrip_real_file(self):
        text = open(QUESTS, encoding="utf-8").read()
        table = snbt.parse_lang(text)
        self.assertGreater(len(table), 6000)
        self.assertEqual(snbt.dump_lang(table), text)


class IngestTest(unittest.TestCase):
    def test_skip(self):
        self.assertEqual(ingest.skip_reason("%s / %s"), "no_letters")
        self.assertIsNone(ingest.skip_reason("Iron Ingot"))
        self.assertEqual(ingest.skip_reason("{image:atm:textures/a.png width:100}", quest=True), "directive")
        self.assertEqual(ingest.skip_reason("{@pagebreak}", quest=True), "directive")
        self.assertEqual(ingest.skip_reason('{"text":"Click","color":"red"}', quest=True), "json_component")
        self.assertIsNone(ingest.skip_reason("{s} is not JSON but prose", quest=True))
        # lang にも JSON の文字の部品がある（訳すと色の名前と区切りまで日本語になって壊れた）
        self.assertEqual(ingest.skip_reason('[{"text":"["},{"text":"Click for Changelog","color":"green"}]'),
                         "json_component")
        self.assertIsNone(ingest.skip_reason("[Sneak] to open"))
        self.assertIsNone(ingest.skip_reason("[WIP]"))

    def test_legacy_quests_use_the_keys_of_the_new_format(self):
        """FTB Quests 2001 系まで（文がクエストのファイルに直接入っている形）を、2101 系の翻訳の表と同じキーで取り込む。"""
        import tempfile
        from mctl import store
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "chapters"))
            os.makedirs(os.path.join(tmp, "reward_tables"))
            files = {
                "data.snbt": '{ title: "&dExample Pack&r", version: 13 }',
                "chapter_groups.snbt": '{ chapter_groups: [{ id: "00000000000000A1", title: "Main Story" }] }',
                os.path.join("chapters", "first.snbt"): """{
                    id: "00000000000000B2"
                    title: "First Steps"
                    subtitle: ["For beginners"]
                    quests: [
                        { id: "00000000000000C3", title: "Hello", subtitle: "Start here",
                          description: ["Read this.", "", "{image:a:b.png width:10 height:10}", "{@pagebreak}", "More."],
                          tasks: [{ id: "0abc", title: "Click Once Read", type: "checkmark" }, { id: "0ABD", type: "checkmark" }],
                          rewards: [{ id: "00000000000000D4", item: "minecraft:bread", title: "Bread", type: "item" }] }
                        { id: "00000000000000E5", tasks: [ ] }
                    ]
                }""",
                os.path.join("reward_tables", "loot.snbt"): """{
                    id: "00000000000000F6", title: "Common Loot",
                    rewards: [{ item: "minecraft:stick", title: "A Stick", type: "item" }]
                }""",
            }
            for name, text in files.items():
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    f.write(text)
            table, sha1 = ingest.legacy_quest_table(tmp)
            self.assertEqual(table, {
                "file.0000000000000001.title": "&dExample Pack&r",
                "chapter_group.00000000000000A1.title": "Main Story",
                "chapter.00000000000000B2.title": "First Steps",
                "chapter.00000000000000B2.chapter_subtitle": ["For beginners"],
                "quest.00000000000000C3.title": "Hello",
                "quest.00000000000000C3.quest_subtitle": "Start here",
                # 説明文は行の数と順番を変えない（空行・画像・ページの区切りも 1 行）
                "quest.00000000000000C3.quest_desc": ["Read this.", "", "{image:a:b.png width:10 height:10}", "{@pagebreak}", "More."],
                # id は 16 桁の大文字にそろえる。タイトルが無い物は入れない
                "task.0000000000000ABC.title": "Click Once Read",
                "reward.00000000000000D4.title": "Bread",
                # 報酬テーブルの中の報酬は id が無いので入れない
                "reward_table.00000000000000F6.title": "Common Loot",
            })
            db = store.connect(":memory:")
            self.assertEqual(ingest.ingest_legacy_quests(db, tmp), 14)
            self.assertIsNone(ingest.ingest_legacy_quests(db, tmp))  # 同じ中身は 2 回入れない
            rows = {r["key"]: r["skip"] for r in db.execute("SELECT key, skip FROM strings WHERE ns = 'ftbquests'")}
            self.assertIsNone(rows["quest.00000000000000C3.quest_desc#0"])
            self.assertEqual(rows["quest.00000000000000C3.quest_desc#1"], "no_letters")
            self.assertEqual(rows["quest.00000000000000C3.quest_desc#2"], "directive")
            self.assertEqual(rows["quest.00000000000000C3.quest_desc#3"], "directive")
            # 中身が変わると、別の物として入る
            with open(os.path.join(tmp, "data.snbt"), "w", encoding="utf-8") as f:
                f.write('{ title: "Renamed" }')
            self.assertNotEqual(ingest.legacy_quest_table(tmp)[1], sha1)

    def test_hash_is_untrimmed_utf8_sha256(self):
        import hashlib
        self.assertEqual(source_hash("鉄 Iron"), hashlib.sha256("鉄 Iron".encode("utf-8")).hexdigest())
        self.assertNotEqual(source_hash("Iron"), source_hash("Iron "))
        self.assertEqual(len(source_hash("鉄")), 64)

    def test_labels(self):
        from mctl.__main__ import labels
        self.assertEqual(labels("nano"), ("nano", "nano", ["nano"]))
        self.assertEqual(labels("nano", "two-step"), ("two-step", "two-step", ["two-step"]))
        # 名前を訳すモデルを別にした時は、そのモデルの名前で記録して、その訳を先に使う
        self.assertEqual(labels("nano", "two-step", "mini"), ("two-step", "mini", ["mini", "two-step"]))
        self.assertEqual(labels("nano", None, "mini"), ("nano", "mini", ["mini", "nano"]))

    def test_batches(self):
        rows = [{"ns": "a", "src_text": "x" * 10}] * 5 + [{"ns": "b", "src_text": "y"}]
        self.assertEqual([len(b) for b in llm.make_batches(rows, max_entries=2, max_chars=1000)], [2, 2, 1, 1])
        self.assertEqual([len(b) for b in llm.make_batches(rows, max_entries=10, max_chars=25)], [2, 2, 1, 1])


@unittest.skipUnless(os.path.isdir(VANILLA), "バニラの lang が無い")
class RetranslateTest(unittest.TestCase):
    """Claude Code での訳し直し: 書き出し → 訳を書く → 取り込み、の往復。"""

    def setUp(self):
        import tempfile
        from mctl.glossary import Glossary
        from mctl.store import connect
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, "rt")
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.g = Glossary(VANILLA)
        lang = [("item.aa.enervator", "Enervator"), ("item.aa.furnace", "Furnace"),
                ("tooltip.aa.use", "Use the &6Enervator&r to get %s.")]
        for seq, (key, en) in enumerate(lang):
            sid = self.db.execute("INSERT INTO strings(ns, key, src_hash, src_text, kind) VALUES ('aa',?,?,?,'lang')",
                                  (key, source_hash(en), en)).lastrowid
            self.db.execute("INSERT INTO string_sources(source_id, string_id, seq) VALUES (1,?,?)", (sid, seq))

    def export(self):
        from mctl import retranslate
        return retranslate.export_stage(self.db, self.g, self.folder, ns="aa")

    def answer(self, job, translations):
        path = os.path.join(self.folder, "jobs", job + ".out.json")
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(translations, str):
                f.write(translations)
            else:
                json.dump({"translations": [{"id": i, "ja": ja} for i, ja in translations.items()]}, f,
                          ensure_ascii=False)

    def load(self, job):
        with open(os.path.join(self.folder, "jobs", job + ".in.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_round_trip(self):
        from mctl import export as pack, retranslate
        from mctl.store import unfinished_namespaces
        # 1 段目は物の名前。バニラの名前そのもの（Furnace）は書き出さずに保存する
        r = self.export()
        self.assertEqual((r["stage"], r["jobs"], r["entries"], r["direct"]), ("names", ["0001"], 1, 1))
        self.assertEqual(self.load("0001")["entries"], [{"id": 0, "key": "item.aa.enervator", "en": "Enervator"}])
        self.assertIn('{"translations"', open(os.path.join(self.folder, "prompt.md"), encoding="utf-8").read())
        # 取り込む前にもう一度書き出そうとすると止まる
        self.assertRaises(RuntimeError, self.export)
        # 訳がまだ無い・JSON が壊れているジョブは、試した回数に数えずに残す
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "m")[0], [("0001", "訳がまだ無い")])
        self.answer("0001", '{"translations": [{"id": 0, "ja": "エナ')
        self.assertIn("出力が読めない", retranslate.import_jobs(self.db, self.g, self.folder, "m")[0][0][1])
        self.assertEqual(retranslate.waiting_jobs(self.folder), ["0001"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM translations WHERE origin = 'model'").fetchone()[0], 0)
        self.answer("0001", {0: "エナベーター", 7: "ジョブに無い id"})
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "m")[1]["ok"], 1)
        # 同じジョブは 2 回取り込めない
        self.assertEqual(retranslate.waiting_jobs(self.folder), [])
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "m"), ([], {"ok": 0, "same": 0,
                                                                                         "rejected": 0, "failed": 0}))
        self.assertTrue(os.path.isfile(os.path.join(self.folder, "done", "0001.meta.json")))
        self.assertIn("aa", unfinished_namespaces(self.db, "claude-code"))
        zip_path = os.path.join(self.tmp.name, "p.zip")
        self.assertEqual(pack.write_pack(self.db, zip_path, ["claude-code"], whole=["claude-code"]), {})
        # 次の段は本体。先に訳した名前が日本語で入り、記号は目印になっている
        r = self.export()
        self.assertEqual((r["stage"], r["jobs"]), ("body", ["0002"]))
        self.assertEqual(self.load("0002")["entries"][0]["en"], "Use ⟦0⟧エナベーター⟦1⟧ to get ⟦2⟧.")
        # 目印の欠けた訳は検査で落ちて、もう一度書き出される。2 回落ちたら対象から外れる
        self.answer("0002", {0: "エナベーターを使うと⟦2⟧が手に入る。"})
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "m")[1]["rejected"], 1)
        r = self.export()
        self.assertEqual((r["stage"], r["jobs"]), ("body", ["0003"]))
        self.answer("0003", {0: "⟦0⟧エナベーター⟦1⟧を使うと⟦2⟧が手に入る。"})
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "served")[1]["ok"], 1)
        row = self.db.execute("""SELECT text, model, served_model FROM translations
                                 WHERE status = 'ok' ORDER BY id DESC LIMIT 1""").fetchone()
        self.assertEqual(tuple(row), ("&6エナベーター&rを使うと%sが手に入る。", "claude-code", "served"))
        r = self.export()
        self.assertEqual((r["stage"], r["left"]), (None, 0))
        # MOD の訳が全部そろったので、MOD 単位の切り替えでも配られる
        self.assertNotIn("aa", unfinished_namespaces(self.db, "claude-code"))
        self.assertEqual(pack.write_pack(self.db, zip_path, ["claude-code"], whole=["claude-code"]), {"aa": 3})

    def test_names_are_retranslated_even_when_the_base_label_has_them(self):
        from mctl import retranslate
        # 今配っているラベル（base）にこの MOD の名前の訳があっても、それを写さずに訳し直す
        sid = self.db.execute("SELECT id FROM strings WHERE key = 'item.aa.enervator'").fetchone()[0]
        self.db.execute("""INSERT INTO translations(string_id, locale, text, origin, model, status)
                           VALUES (?, 'ja_jp', 'エネベーター', 'model', 'old', 'ok')""", (sid,))
        r = retranslate.export_stage(self.db, self.g, self.folder, ns="aa", base=["old"])
        self.assertEqual((r["stage"], r["entries"]), ("names", 1))
        self.assertEqual(self.load("0001")["entries"][0]["en"], "Enervator")

    def test_limit_keeps_the_same_strings_across_rounds(self):
        from mctl import retranslate
        # 対象は先頭の 2 個（名前 2 つ）だけ。Furnace はその場で決まり、Enervator を訳したら終わる
        r = retranslate.export_stage(self.db, self.g, self.folder, ns="aa", limit=2)
        self.assertEqual((r["stage"], r["entries"], r["direct"]), ("names", 1, 1))
        self.answer("0001", {0: "エナベーター"})
        retranslate.import_jobs(self.db, self.g, self.folder, "m")
        r = retranslate.export_stage(self.db, self.g, self.folder, ns="aa", limit=2)
        self.assertEqual((r["stage"], r["left"]), (None, 0))

    def test_missing_answer_counts_as_a_try(self):
        from mctl import retranslate
        self.export()
        self.answer("0001", {})
        self.assertEqual(retranslate.import_jobs(self.db, self.g, self.folder, "m")[1]["failed"], 1)
        self.export()
        self.answer("0002", {})
        retranslate.import_jobs(self.db, self.g, self.folder, "m")
        # 2 回試した名前は外れて、本体の段に進む（名前は英語のまま文に入る）
        r = self.export()
        self.assertEqual(r["stage"], "terms")


if __name__ == "__main__":
    unittest.main()
