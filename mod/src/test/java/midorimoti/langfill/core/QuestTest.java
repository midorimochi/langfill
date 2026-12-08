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
		cache.record(asks, answers, NOW);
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
		QuestFiller.Plan plan = QuestFiller.plan(english, target, cache, NOW);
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
		QuestFiller.Plan plan = QuestFiller.plan(english, Map.of(), cache, NOW);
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
		QuestFiller.Plan plan = QuestFiller.plan(Map.of("quest.A.title", "New Title"), Map.of(), cache, NOW);
		assertTrue(plan.additions.isEmpty());
		assertEquals(1, plan.unknown.size());
	}

	@Test
	void missesAreNotAskedAgainForADay() {
		QuestCache cache = new QuestCache();
		Map<String, Object> english = Map.of("quest.A.title", "Nobody Translated This");
		QuestFiller.Plan first = QuestFiller.plan(english, Map.of(), cache, NOW);
		assertEquals(1, first.unknown.size());
		assertEquals(0, cache.record(first.unknown, Map.of(), NOW));
		assertTrue(QuestFiller.plan(english, Map.of(), cache, NOW + 3600).unknown.isEmpty());
		assertEquals(1, QuestFiller.plan(english, Map.of(), cache, NOW + 25 * 3600).unknown.size());
	}

	@Test
	void cacheIgnoresAnswersForAnotherSourceAndSurvivesSaving(@TempDir Path dir) throws Exception {
		QuestCache cache = new QuestCache();
		String hash = Hashing.sourceHash("Title");
		List<QuestFiller.Ask> asks = List.of(new QuestFiller.Ask("quest.A.title", hash), new QuestFiller.Ask("quest.B.title", hash));
		int added = cache.record(asks, Map.of(
				"quest.A.title", new Bundle.Entry(hash, "題"),
				"quest.B.title", new Bundle.Entry(Hashing.sourceHash("Other"), "別の文の訳")), NOW);  // 聞いた原文と違う答えは使わない
		assertEquals(1, added);
		assertEquals("題", cache.get("quest.A.title", hash));
		assertNull(cache.get("quest.B.title", hash));
		assertNull(cache.get("quest.A.title", Hashing.sourceHash("Changed")));

		Path file = dir.resolve("langfill/quests-ja_jp.json");
		cache.save(file);
		QuestCache loaded = QuestCache.load(file);
		assertEquals("題", loaded.get("quest.A.title", hash));
		assertTrue(loaded.missedRecently("quest.B.title", hash, NOW + 10));
		Files.writeString(file, "{broken");
		assertEquals(0, QuestCache.load(file).size());
	}

	@Test
	void lookupSendsOnlyKeysAndHashes(@TempDir Path dir) throws Exception {
		List<String> bodies = new ArrayList<>();
		int[] status = {200};
		HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
		server.createContext("/v1/lookup", exchange -> {
			String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
			bodies.add(body);
			// 最初の 1 件にだけ訳を返す。別の名前空間の答えも混ぜる（使われないこと）
			JsonObject first = JsonParser.parseString(body).getAsJsonObject().getAsJsonArray("items").get(0).getAsJsonObject();
			String answer = "{\"found\":[{\"ns\":\"ftbquests\",\"key\":\"" + first.get("key").getAsString() + "\",\"h\":\""
					+ first.get("h").getAsString() + "\",\"t\":\"訳\"},{\"ns\":\"other\",\"key\":\"x\",\"h\":\"y\",\"t\":\"z\"}],\"asked\":1}";
			byte[] bytes = answer.getBytes(StandardCharsets.UTF_8);
			exchange.sendResponseHeaders(status[0], status[0] == 200 ? bytes.length : -1);
			if (status[0] == 200) {
				exchange.getResponseBody().write(bytes);
			}
			exchange.close();
		});
		server.start();
		try {
			Fetcher fetcher = new Fetcher(new Store(dir), "http://127.0.0.1:" + server.getAddress().getPort(), "ja_jp", "LangFill/test",
					() -> NOW, message -> { });
			List<QuestFiller.Ask> asks = new ArrayList<>();
			for (int i = 0; i < 2500; i++) {
				asks.add(new QuestFiller.Ask("quest." + i + ".title", Hashing.sourceHash("Title " + i)));
			}
			Map<String, Bundle.Entry> found = fetcher.lookup(QuestFiller.NAMESPACE, asks);
			assertEquals(2, bodies.size());  // 2,000 個ずつに分けて送る
			assertEquals(java.util.Set.of("quest.0.title", "quest.2000.title"), found.keySet());
			JsonObject sent = JsonParser.parseString(bodies.get(0)).getAsJsonObject();
			assertEquals(java.util.Set.of("locale", "items"), sent.keySet());
			for (JsonElement item : sent.getAsJsonArray("items")) {
				assertEquals(java.util.Set.of("ns", "key", "h"), item.getAsJsonObject().keySet());  // 文章は送らない
			}
			// サーバーに断られた時は例外（「訳が無かった」とは扱わない）
			status[0] = 429;
			assertThrows(IOException.class, () -> fetcher.lookup(QuestFiller.NAMESPACE, asks.subList(0, 3)));
		} finally {
			server.stop(0);
		}
	}
}
