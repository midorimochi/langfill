package midorimoti.langfill.core;

import java.io.Reader;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Pattern;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;

/**
 * サーバーが配る、jar 1 つ分の訳の束。
 *
 * 形: {@code {format, locale, jar, version, total, done, complete, entries: {名前空間: {キー: {h: 原文のハッシュ, t: 訳}}}}}
 * 外から来たデータなので、形が違う所は捨てる（1 つの悪いエントリで束の全部は捨てない）。
 */
public record Bundle(String locale, String jar, String version, double complete,
		Map<String, Map<String, Entry>> entries) {
	public static final int FORMAT = 1;
	/** 訳 1 つの長さの上限（文字）。これより長い値は読まない。 */
	public static final int MAX_TEXT = 32_768;
	private static final Pattern HASH = Pattern.compile("[0-9a-f]{64}");
	private static final Pattern SHA1 = Pattern.compile("[0-9a-f]{40}");

	/** 原文のハッシュ h と、訳 t。 */
	public record Entry(String h, String t) {
	}

	public boolean isComplete() {
		return complete >= 1.0;
	}

	public int size() {
		return entries.values().stream().mapToInt(Map::size).sum();
	}

	/**
	 * 束を読む。言語か jar が頼んだ物と違う時・形が束でない時は {@link JsonParseException}。
	 */
	public static Bundle parse(Reader reader, String wantLocale, String wantJar) {
		JsonElement rootEl = JsonParser.parseReader(reader);
		if (!rootEl.isJsonObject()) {
			throw new JsonParseException("束がオブジェクトでない");
		}
		JsonObject root = rootEl.getAsJsonObject();
		if (!root.has("format") || !isNumber(root.get("format")) || root.get("format").getAsInt() != FORMAT) {
			throw new JsonParseException("束の format が違う");
		}
		String locale = string(root.get("locale"));
		String jar = string(root.get("jar"));
		if (!wantLocale.equals(locale) || jar == null || !SHA1.matcher(jar).matches() || !wantJar.equals(jar)) {
			throw new JsonParseException("束の言語か jar が、頼んだ物と違う");
		}
		String version = string(root.get("version"));
		double complete = isNumber(root.get("complete")) ? root.get("complete").getAsDouble() : 0.0;
		Map<String, Map<String, Entry>> entries = new LinkedHashMap<>();
		JsonElement all = root.get("entries");
		if (all != null && all.isJsonObject()) {
			for (Map.Entry<String, JsonElement> ns : all.getAsJsonObject().entrySet()) {
				if (!ns.getValue().isJsonObject()) {
					continue;
				}
				Map<String, Entry> keys = new LinkedHashMap<>();
				for (Map.Entry<String, JsonElement> k : ns.getValue().getAsJsonObject().entrySet()) {
					if (!k.getValue().isJsonObject()) {
						continue;
					}
					String h = string(k.getValue().getAsJsonObject().get("h"));
					String t = string(k.getValue().getAsJsonObject().get("t"));
					if (h != null && t != null && HASH.matcher(h).matches() && !t.isEmpty() && t.length() <= MAX_TEXT) {
						keys.put(k.getKey(), new Entry(h, t));
					}
				}
				if (!keys.isEmpty()) {
					entries.put(ns.getKey(), keys);
				}
			}
		}
		return new Bundle(locale, jar, version == null ? "" : version, complete, entries);
	}

	private static boolean isNumber(JsonElement e) {
		return e != null && e.isJsonPrimitive() && e.getAsJsonPrimitive().isNumber();
	}

	private static String string(JsonElement e) {
		return e != null && e.isJsonPrimitive() && e.getAsJsonPrimitive().isString() ? e.getAsString() : null;
	}
}
