package midorimoti.langfill.core;

import java.util.ArrayList;
import java.util.List;
import java.util.function.ToIntFunction;

/**
 * 文章を幅に合わせて折り返す。日本語と英語が混ざった文のための物。
 * ゲームの折り返しは「空白があれば空白で切る」ので、日本語の中に英語の単語があると、行の右が大きく空く。
 * ここでは、英語の単語の途中では切らず、それ以外はどの文字の間でも切る。行の頭に句読点や閉じかっこは置かない。
 */
public final class Wrap {
	/** 行の頭に置かない文字（前の文字に付ける） */
	private static final String NO_START = "、。，．）」』】！？・ー,.!?)]:;";
	/** 行の終わりに置かない文字（次の文字に付ける） */
	private static final String NO_END = "（「『【([";

	private Wrap() {
	}

	/**
	 * @param width 文字列の幅を測る関数
	 * @return 行のリスト。text の中の改行は、そのまま行の区切りになる
	 */
	public static List<String> wrap(String text, int maxWidth, ToIntFunction<String> width) {
		List<String> lines = new ArrayList<>();
		for (String paragraph : text.split("\n", -1)) {
			StringBuilder line = new StringBuilder();
			for (String unit : units(paragraph)) {
				if (line.isEmpty() && unit.isBlank()) {
					continue;  // 行の頭の空白は捨てる
				}
				if (!line.isEmpty() && width.applyAsInt(line + unit) > maxWidth && !unit.isBlank()) {
					lines.add(line.toString().stripTrailing());
					line.setLength(0);
				}
				line.append(unit);
			}
			lines.add(line.toString().stripTrailing());
		}
		return lines;
	}

	/** 途中で切らないまとまりに分ける。 */
	static List<String> units(String text) {
		List<String> units = new ArrayList<>();
		StringBuilder current = new StringBuilder();
		for (int i = 0; i < text.length(); ) {
			int cp = text.codePointAt(i);
			String ch = new String(Character.toChars(cp));
			i += ch.length();
			boolean glue = !current.isEmpty() && (NO_START.contains(ch)                 // 句読点・閉じかっこは前に付ける
					|| NO_END.contains(last(current))                                      // 開きかっこの後は続ける
					|| word(cp) && word(current.codePointBefore(current.length())));  // 英語の単語の途中
			if (!glue && !current.isEmpty()) {
				units.add(current.toString());
				current.setLength(0);
			}
			current.append(ch);
		}
		if (!current.isEmpty()) {
			units.add(current.toString());
		}
		return units;
	}

	private static String last(StringBuilder text) {
		return new String(Character.toChars(text.codePointBefore(text.length())));
	}

	/** 空白でない ASCII の文字（英語の単語・数字・記号） */
	private static boolean word(int cp) {
		return cp > 0x20 && cp < 0x7F;
	}
}
