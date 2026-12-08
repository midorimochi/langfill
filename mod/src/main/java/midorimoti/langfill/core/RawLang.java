package midorimoti.langfill.core;

import java.io.Reader;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Pattern;

import com.google.gson.JsonElement;
import com.google.gson.JsonParser;

/**
 * lang の JSON を、ゲームが書き換える前の形で読む。
 *
 * ゲームは読み込む時に `%d`・`%.2f` などを `%s` に書き換える（`Language.loadFromJson`）。原文のハッシュは
 * 書き換える前の値で取るので、ゲームの言語の表からではなく、ファイルを自分で読む。
 */
public final class RawLang {
	/** ゲームの `Language.UNSUPPORTED_FORMAT_PATTERN` と同じ。 */
	private static final Pattern UNSUPPORTED_FORMAT = Pattern.compile("%(\\d+\\$)?[\\d.]*[df]");

	private RawLang() {
	}

	/**
	 * キー → 値。値が文字列のものだけを返す（サーバーも文字列の値だけを原文として取り込む。
	 * ゲームは数や真偽の値も文字列に直して読むが、それらは訳の対象ではない）。同じキーが 2 回あれば後の方。
	 */
	public static Map<String, String> parse(Reader reader) {
		Map<String, String> out = new LinkedHashMap<>();
		JsonElement root = JsonParser.parseReader(reader);
		if (!root.isJsonObject()) {
			return out;
		}
		for (Map.Entry<String, JsonElement> e : root.getAsJsonObject().entrySet()) {
			JsonElement v = e.getValue();
			if (v.isJsonPrimitive() && v.getAsJsonPrimitive().isString()) {
				out.put(e.getKey(), v.getAsString());
			}
		}
		return out;
	}

	/** ゲームが lang を読み込む時にかける書き換え（`%d` → `%s` など）。 */
	public static String asLoaded(String raw) {
		return UNSUPPORTED_FORMAT.matcher(raw).replaceAll("%$1s");
	}
}
