package midorimoti.langfill.core;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** クエストの訳の、判断・保存・問い合わせのテスト。 */
class QuestTest {
	static final long NOW = 1_000_000;

	static QuestCache cacheWith(Map<String, String[]> entries) {
		QuestCache cache = new QuestCache();
		List<QuestFiller.Ask> asks = new ArrayList<>();
		Map<String, Bundle.Entry> answers = new HashMap<>();
		entries.forEach((key, pair) -> {
			String hash = Hashing.sourceHash(pair[0]);
			asks.add(new QuestFiller.Ask(key, hash));
			answers.put(key, new Bundle.Entry(hash, pair[1]));
		});
		cache.record(asks, answers);
		return cache;
	}

	@Test
	void fillsMissingKeysAndLeavesTheServersOwnTranslations() {
		Map<String, Object> english = new LinkedHashMap<>();
		english.put("quest.A.title", "First Machine");
		english.put("quest.B.title", "Second Machine");
		english.put("quest.C.title", "Third Machine");
		english.put("quest.D.title", "No Translation Yet");
		Map<String, Object> target = Map.of(
				"quest.B.title", "二番目の機械（サーバーの訳）",  // 遊ぶ先のサーバーが訳している → そのまま
				"quest.C.title", "Third Machine");             // 英語のまま入っている → 当てる
		QuestCache cache = cacheWith(Map.of(
				"quest.A.title", new String[] {"First Machine", "最初の機械"},
				"quest.B.title", new String[] {"Second Machine", "二番目の機械"},
				"quest.C.title", new String[] {"Third Machine", "三番目の機械"}));
		QuestFiller.Plan plan = QuestFiller.plan(english, target, cache);
		assertEquals(Map.of("quest.A.title", "最初の機械", "quest.C.title", "三番目の機械"), plan.additions);
		assertEquals(List.of(2, 1), List.of(plan.applied, plan.kept));
		assertEquals(List.of(new QuestFiller.Ask("quest.D.title", Hashing.sourceHash("No Translation Yet"))), plan.unknown);
	}

	@Test
	void listsAreFilledElementByElementAndKeepTheirShape() {
		List<String> desc = List.of("Build a &6Metallurgic Infuser&r.", "", "{@pagebreak}", "It makes alloys.", "{image:foo.png}");
		Map<String, Object> english = Map.of("quest.A.quest_desc", desc);
		QuestCache cache = cacheWith(Map.of(
				"quest.A.quest_desc#0", new String[] {desc.get(0), "&6冶金吹込機&rを作りましょう。"}));
		QuestFiller.Plan plan = QuestFiller.plan(english, Map.of(), cache);
		// 長さと順番は変えない。訳が無い要素は英語のまま
		assertEquals(List.of("&6冶金吹込機&rを作りましょう。", "", "{@pagebreak}", "It makes alloys.", "{image:foo.png}"),
				plan.additions.get("quest.A.quest_desc"));
		// 聞くのは、英字が 2 文字続く要素だけ（空行は聞かない）。番号は位置そのまま
		assertEquals(List.of("quest.A.quest_desc#2", "quest.A.quest_desc#3", "quest.A.quest_desc#4"),
				plan.unknown.stream().map(QuestFiller.Ask::key).toList());
	}

	@Test
	void changedEnglishIsNotFilledAndIsAskedAgain() {
		QuestCache cache = cacheWith(Map.of("quest.A.title", new String[] {"Old Title", "古い題"}));
		QuestFiller.Plan plan = QuestFiller.plan(Map.of("quest.A.title", "New Title"), Map.of(), cache);
		assertTrue(plan.additions.isEmpty());
		assertEquals(1, plan.unknown.size());
	}

	@Test
	void everythingIsAskedAgainOnceADay() {
		QuestCache cache = new QuestCache();
		Map<String, Object> english = new LinkedHashMap<>();
		english.put("quest.A.title", "Translated Title");
		english.put("quest.B.title", "Nobody Translated This");
		english.put("quest.C.title", "123");   // 英字が無い文は聞かない
		QuestFiller.Plan first = QuestFiller.plan(english, Map.of(), cache);
		assertEquals(2, first.unknown.size());
		assertEquals(2, first.all.size());
		assertTrue(!cache.fresh(NOW));  // まだ一度も確かめていない
		String hash = Hashing.sourceHash("Translated Title");
		assertEquals(1, cache.record(first.all, Map.of("quest.A.title", new Bundle.Entry(hash, "訳された題"))));
		cache.checked(NOW, Map.of());
		// 確かめた後は、訳があるものも無かったものも、しばらくは聞かない
		QuestFiller.Plan second = QuestFiller.plan(english, Map.of(), cache);
		assertTrue(second.unknown.isEmpty());
		assertEquals(2, second.all.size());   // 確かめ直す時に聞くのは、訳を持っているものも含めた全部
		assertTrue(cache.fresh(NOW + 3600));
		assertTrue(!cache.fresh(NOW + 25 * 3600));
		// 新しく増えた文だけは、すぐ聞く
		english.put("quest.D.title", "Added Later");
		assertEquals(List.of("quest.D.title"), QuestFiller.plan(english, Map.of(), cache).unknown.stream().map(QuestFiller.Ask::key).toList());
	}

	@Test
	void changedAndWithdrawnTranslationsReplaceTheSavedOnes() {
		QuestCache cache = new QuestCache();
		String hash = Hashing.sourceHash("Mine some ore");
		List<QuestFiller.Ask> asks = List.of(new QuestFiller.Ask("quest.A.desc#0", hash));
		assertEquals(1, cache.record(asks, Map.of("quest.A.desc#0", new Bundle.Entry(hash, "鉱石を地雷します"))));
		assertEquals(0, cache.record(asks, Map.of("quest.A.desc#0", new Bundle.Entry(hash, "鉱石を地雷します"))));  // 同じ訳なら変わらない
		assertEquals(1, cache.record(asks, Map.of("quest.A.desc#0", new Bundle.Entry(hash, "鉱石を掘ります"))));    // サーバーの訳が直された
		assertEquals("鉱石を掘ります", cache.get("quest.A.desc#0", hash));
		assertEquals(1, cache.record(asks, Map.of()));                                                              // サーバーが訳を下げた
		assertNull(cache.get("quest.A.desc#0", hash));
		assertTrue(cache.missed("quest.A.desc#0", hash));
		assertEquals(0, cache.record(asks, Map.of()));
	}

	@Test
	void cacheIgnoresAnswersForAnotherSourceAndSurvivesSaving(@TempDir Path dir) throws Exception {
		QuestCache cache = new QuestCache();
		String hash = Hashing.sourceHash("Title");
		List<QuestFiller.Ask> asks = List.of(new QuestFiller.Ask("quest.A.title", hash), new QuestFiller.Ask("quest.B.title", hash));
		int added = cache.record(asks, Map.of(
				"quest.A.title", new Bundle.Entry(hash, "題"),
				"quest.B.title", new Bundle.Entry(Hashing.sourceHash("Other"), "別の文の訳")));  // 聞いた原文と違う答えは使わない
		assertEquals(1, added);
		assertEquals("題", cache.get("quest.A.title", hash));
		assertNull(cache.get("quest.B.title", hash));
		assertNull(cache.get("quest.A.title", Hashing.sourceHash("Changed")));
		cache.checked(NOW, Map.of(Hashing.sourceHash("request body"), "\"abc123\""));

		Path file = dir.resolve("langfill/quests-ja_jp.json");
		cache.save(file);
		QuestCache loaded = QuestCache.load(file);
		assertEquals("題", loaded.get("quest.A.title", hash));
		assertTrue(loaded.missed("quest.B.title", hash));
		assertTrue(loaded.fresh(NOW + 10));
		assertEquals(Map.of(Hashing.sourceHash("request body"), "\"abc123\""), loaded.etags());
		// 前の版の保存（確かめ直した時刻が無い）は、訳はそのまま使い、次に全部を確かめ直す
		Files.writeString(file, "{\"found\":{\"quest.A.title\":{\"h\":\"" + hash + "\",\"t\":\"題\"}},\"missed\":{},\"missedAt\":" + NOW + "}");
		QuestCache old = QuestCache.load(file);
		assertEquals("題", old.get("quest.A.title", hash));
		assertTrue(!old.fresh(NOW + 10));
		Files.writeString(file, "{broken");
		assertEquals(0, QuestCache.load(file).size());
	}

	@Test
	void lookupSendsOnlyKeysAndHashesAndRechecksWithEtags(@TempDir Path dir) throws Exception {
		List<String> bodies = new ArrayList<>();
		List<String> conditions = new ArrayList<>();
		int[] status = {200};
		String[] translation = {"訳"};
		HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
		server.createContext("/v1/lookup", exchange -> {
			String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
			bodies.add(body);
			String condition = exchange.getRequestHeaders().getFirst("If-None-Match");
			conditions.add(condition);
			// 最初の 1 件にだけ訳を返す。別の名前空間の答えも混ぜる（使われないこと）
			JsonObject first = JsonParser.parseString(body).getAsJsonObject().getAsJsonArray("items").get(0).getAsJsonObject();
			String key = first.get("key").getAsString();
			String etag = "\"" + key + "-" + translation[0].length() + "\"";
			String answer = "{\"found\":[{\"ns\":\"ftbquests\",\"key\":\"" + key + "\",\"h\":\""
					+ first.get("h").getAsString() + "\",\"t\":\"" + translation[0] + "\"},{\"ns\":\"other\",\"key\":\"x\",\"h\":\"y\",\"t\":\"z\"}],\"asked\":1}";
			byte[] bytes = answer.getBytes(StandardCharsets.UTF_8);
			exchange.getResponseHeaders().add("ETag", etag);
			if (status[0] == 200 && etag.equals(condition)) {
				exchange.sendResponseHeaders(304, -1);
			} else {
				exchange.sendResponseHeaders(status[0], status[0] == 200 ? bytes.length : -1);
				if (status[0] == 200) {
					exchange.getResponseBody().write(bytes);
				}
			}
			exchange.close();
		});
		server.start();
		try {
			Fetcher fetcher = new Fetcher(new Store(dir), "http://127.0.0.1:" + server.getAddress().getPort(), "ja_jp", "LangFill/test",
					() -> NOW, message -> { });
			List<QuestFiller.Ask> asks = new ArrayList<>();
			for (int i = 2499; i >= 0; i--) {  // 渡す順番が違っても、同じ分け方になる
				asks.add(new QuestFiller.Ask(String.format("quest.%04d.title", i), Hashing.sourceHash("Title " + i)));
			}
			Fetcher.Lookup first = fetcher.lookup(QuestFiller.NAMESPACE, asks, Map.of());
			assertEquals(2, bodies.size());  // 2,000 個ずつに分けて送る
			assertEquals(java.util.Set.of("quest.0000.title", "quest.2000.title"), first.found.keySet());
			assertEquals(List.of(2500, 0, 2), List.of(first.answered.size(), first.unchanged, first.etags.size()));
			assertEquals(java.util.Arrays.asList(null, null), conditions);  // 初めて聞く時は、条件を付けない
			JsonObject sent = JsonParser.parseString(bodies.get(0)).getAsJsonObject();
			assertEquals(java.util.Set.of("locale", "items"), sent.keySet());
			for (JsonElement item : sent.getAsJsonArray("items")) {
				assertEquals(java.util.Set.of("ns", "key", "h"), item.getAsJsonObject().keySet());  // 文章は送らない
			}
			// 確かめ直し: 前の ETag を付けて同じものを聞く。答えが前と同じなら、何も返ってこない
			java.util.Collections.reverse(asks);
			Fetcher.Lookup second = fetcher.lookup(QuestFiller.NAMESPACE, asks, first.etags);
			assertEquals(List.of(0, 2500, 0), List.of(second.answered.size(), second.unchanged, second.found.size()));
			assertEquals(first.etags, second.etags);
			assertEquals(bodies.subList(0, 2), bodies.subList(2, 4));  // 送る中身は、初めての時と同じ
			// サーバーの訳が変わった分だけ、答えが返ってくる
			translation[0] = "直した訳";
			Fetcher.Lookup third = fetcher.lookup(QuestFiller.NAMESPACE, asks, second.etags);
			assertEquals(List.of(2500, 0), List.of(third.answered.size(), third.unchanged));
			assertEquals("直した訳", third.found.get("quest.0000.title").t());
			// サーバーに断られた時は例外（「訳が無かった」とは扱わない）
			status[0] = 429;
			assertThrows(IOException.class, () -> fetcher.lookup(QuestFiller.NAMESPACE, asks.subList(0, 3), Map.of()));
		} finally {
			server.stop(0);
		}
	}
}
