package midorimoti.langfill.core;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import com.google.gson.JsonParseException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** ゲームのクラスに触らない部分のテスト。 */
class CoreTest {
	static final String JAR = "a".repeat(40);

	static String entry(String key, String english, String japanese) {
		return "\"" + key + "\":{\"h\":\"" + Hashing.sourceHash(english) + "\",\"t\":\"" + japanese + "\"}";
	}

	static String bundleJson(String jar, String entries) {
		return "{\"format\":1,\"locale\":\"ja_jp\",\"jar\":\"" + jar + "\",\"version\":\"v1\",\"total\":3,\"done\":3,"
				+ "\"complete\":1.0,\"entries\":{\"demo\":{" + entries + "}}}";
	}

	static Index index(String entries) {
		return Index.of(List.of(Bundle.parse(new StringReader(bundleJson(JAR, entries)), "ja_jp", JAR)));
	}

	// --- ハッシュ ---

	@Test
	void sourceHashMatchesTheServer() {
		// 期待する値は、サーバーの `mctl.store.source_hash` で計算したもの
		assertEquals("68663d6d91f32348bb8d4b3b1b17945d4b24ecef36cc9f2743171fafb24487f9", Hashing.sourceHash("Iron Gear"));
		assertEquals("0b68821fa065f567d79a081c534070deed0767e91d7fb84b9132beda6a9b9c7d", Hashing.sourceHash("Turns %d times."));
		assertEquals("bdc1d59cc6255f3c73cc02ba6fb95d24d6002cd1f9eafb4b539b6c5e60456e10", Hashing.sourceHash(" 前後の空白 "));
		assertEquals("c73ce0a4ccc5a54b0cf76661b7beea5b2f93f5e91d441c6bd3328437ad5e270b", Hashing.sourceHash("§aGreen\nLine 2"));
		assertEquals("53c2bbca83e9f8b55d56a8687056c5027b4245348977848d28fb3aaa01abccff", Hashing.sourceHash("naïve 😀"));
	}

	@Test
	void sha1OfAFile(@TempDir Path dir) throws Exception {
		Path file = dir.resolve("x.jar");
		Files.write(file, "abc".getBytes(StandardCharsets.UTF_8));
		assertEquals("a9993e364706816aba3e25717850c26c9cd0d89d", Hashing.sha1(file));
	}

	// --- lang の読み取り ---

	@Test
	void rawLangReadsLikeTheServer() {
		// サーバーの `ingest._read_lang_json` に同じ中身を渡すと {'a': 'second', 'tab': 'x\ty'} になる
		String json = "﻿{\n  // comment\n  \"a\": \"A %d\",\n  \"n\": 1,\n  \"b\": true,\n  \"arr\": [\"x\"],\n"
				+ "  \"a\": \"second\",\n  \"tab\": \"x\ty\"\n}";
		assertEquals(Map.of("a", "second", "tab", "x\ty"), RawLang.parse(new StringReader(json)));
	}

	@Test
	void asLoadedRewritesNumberFormatsLikeTheGame() {
		assertEquals("%s 個、%s%%、%1$s 回、%s", RawLang.asLoaded("%d 個、%.2f%%、%1$d 回、%s"));
	}

	// --- 束 ---

	@Test
	void bundleDropsBadEntriesButKeepsTheRest() {
		String entries = entry("ok", "Iron Gear", "鉄の歯車")
				+ ",\"badhash\":{\"h\":\"zz\",\"t\":\"x\"}"
				+ ",\"empty\":{\"h\":\"" + Hashing.sourceHash("a") + "\",\"t\":\"\"}"
				+ ",\"notobject\":\"x\""
				+ ",\"number\":{\"h\":\"" + Hashing.sourceHash("a") + "\",\"t\":5}";
		Bundle bundle = Bundle.parse(new StringReader(bundleJson(JAR, entries)), "ja_jp", JAR);
		assertEquals(Set.of("ok"), bundle.entries().get("demo").keySet());
		assertTrue(bundle.isComplete());
		assertEquals(1, bundle.size());
	}

	@Test
	void bundleForAnotherJarOrLocaleIsRefused() {
		String json = bundleJson("b".repeat(40), entry("ok", "Iron Gear", "鉄の歯車"));
		assertThrows(JsonParseException.class, () -> Bundle.parse(new StringReader(json), "ja_jp", JAR));
		assertThrows(JsonParseException.class,
				() -> Bundle.parse(new StringReader(bundleJson(JAR, "")), "ko_kr", JAR));
		assertThrows(JsonParseException.class, () -> Bundle.parse(new StringReader("[1,2]"), "ja_jp", JAR));
		assertThrows(JsonParseException.class,
				() -> Bundle.parse(new StringReader(bundleJson(JAR, "").replace("\"format\":1", "\"format\":2")), "ja_jp", JAR));
	}

	// --- 当てる ---

	@Test
	void fillsOnlyWhereTheTableStillShowsTheSameEnglish() {
		Index index = index(entry("item.gear", "Iron Gear", "鉄の歯車") + "," + entry("item.rod", "Iron Rod", "鉄の棒") + ","
				+ entry("item.changed", "Old Text", "古い文") + "," + entry("item.gone", "Gone", "消えた"));
		Map<String, Map<String, String>> english = Map.of("demo",
				Map.of("item.gear", "Iron Gear", "item.rod", "Iron Rod", "item.changed", "New Text"));
		Map<String, String> table = new HashMap<>(Map.of(
				"item.gear", "Iron Gear",       // 英語のまま → 当てる
				"item.rod", "アイアンロッド",     // MOD の ja_jp かリソースパックが訳している → そのまま
				"item.changed", "New Text"));   // 英語が、訳の元と違う → 当てない
		Filler.Stats stats = Filler.fill(table, english, index, Set.of());
		assertEquals(Map.of("item.gear", "鉄の歯車", "item.rod", "アイアンロッド", "item.changed", "New Text"), table);
		assertEquals(List.of(1, 1, 1, 1), List.of(stats.applied, stats.kept, stats.changedSource, stats.noSource));
		assertEquals(List.of("demo:item.changed"), stats.changedSample);
	}

	@Test
	void numberFormatsAreComparedAndWrittenInTheLoadedForm() {
		// ファイルの英語は %d。ゲームの表には %s に書き換えた形で入っている。訳の %d も同じように書き換えて入れる
		Index index = index(entry("tip", "Turns %d times.", "%d 回まわる"));
		Map<String, String> table = new HashMap<>(Map.of("tip", "Turns %s times."));
		Filler.fill(table, Map.of("demo", Map.of("tip", "Turns %d times.")), index, Set.of());
		assertEquals("%s 回まわる", table.get("tip"));
	}

	@Test
	void disabledNamespaceIsLeftAlone() {
		Index index = index(entry("item.gear", "Iron Gear", "鉄の歯車"));
		Map<String, String> table = new HashMap<>(Map.of("item.gear", "Iron Gear"));
		Filler.Stats stats = Filler.fill(table, Map.of("demo", Map.of("item.gear", "Iron Gear")), index, Set.of("demo"));
		assertEquals("Iron Gear", table.get("item.gear"));
		assertEquals(0, stats.applied);
	}

	@Test
	void sameKeyWithTwoSourcesPicksTheMatchingOne() {
		Index index = new Index();
		index.add(Bundle.parse(new StringReader(bundleJson(JAR, entry("k", "Old", "古い"))), "ja_jp", JAR));
		String other = "b".repeat(40);
		index.add(Bundle.parse(new StringReader(bundleJson(other, entry("k", "New", "新しい"))), "ja_jp", other));
		Map<String, String> table = new HashMap<>(Map.of("k", "New"));
		Filler.fill(table, Map.of("demo", Map.of("k", "New")), index, Set.of());
		assertEquals("新しい", table.get("k"));
	}

	// --- 保存 ---

	@Test
	void storeKeepsBundlesAndHashes(@TempDir Path dir) throws Exception {
		Store store = new Store(dir.resolve("langfill"));
		assertNull(store.readBundle("ja_jp", JAR));
		store.writeBundle("ja_jp", JAR, bundleJson(JAR, entry("k", "Iron Gear", "鉄の歯車")).getBytes(StandardCharsets.UTF_8));
		assertEquals(1, store.loadIndex("ja_jp", List.of(JAR, "c".repeat(40))).size());
		// 壊れた束は、無い物として扱う
		Files.writeString(dir.resolve("langfill/bundles/ja_jp/" + "c".repeat(40) + ".json"), "{broken");
		assertNull(store.readBundle("ja_jp", "c".repeat(40)));
		// ファイル名に使えない形は断る
		assertThrows(IllegalArgumentException.class, () -> store.readBundle("../x", JAR));
		assertThrows(IllegalArgumentException.class, () -> store.readBundle("ja_jp", "../../x"));

		Path jar = dir.resolve("mod.jar");
		Files.writeString(jar, "abc");
		assertEquals("a9993e364706816aba3e25717850c26c9cd0d89d", store.jarHashes(List.of(jar)).get(jar));
		// 大きさと更新時刻が同じなら、前の値を使う（中身を読み直さない）
		String saved = Files.readString(dir.resolve("langfill/jars.json")).replace("a9993e364706816aba3e25717850c26c9cd0d89d", "d".repeat(40));
		Files.writeString(dir.resolve("langfill/jars.json"), saved);
		assertEquals("d".repeat(40), store.jarHashes(List.of(jar)).get(jar));
		// 無い jar は答えに入らない
		assertFalse(store.jarHashes(List.of(dir.resolve("none.jar"))).containsKey(dir.resolve("none.jar")));
	}
}
