package midorimoti.langfill.core;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.EnumMap;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 画面に出す、MOD（jar）ごとの状態。手元の保存（束と、サーバーに確かめた記録）だけから作る。通信はしない。
 */
public final class ModStatus {
	private ModStatus() {
	}

	/** 並べる順（訳がある物を上に）。 */
	public enum State {
		/** 訳があって、そろっている */
		TRANSLATED,
		/** 訳があるが、サーバーの側でまだ途中 */
		PARTIAL,
		/** サーバーが訳す順番の列に入れた、と答えた（訳はまだ無い） */
		QUEUED,
		/** サーバーはこの jar を知っているが、訳がまだ 1 つも無い（列に入っているかは分からない） */
		UNTRANSLATED,
		/** サーバーの上限で、今は頼めなかった */
		REFUSED,
		/** まだサーバーに確かめていない・確かめられなかった */
		UNKNOWN,
		/** サーバーの側で処理に失敗した */
		FAILED,
		/** サーバーがその jar を手に入れられない（配布元で見つからない） */
		UNAVAILABLE,
		/** 足りない訳が無い（MOD 自身の日本語でそろっている・訳す文が無い） */
		COMPLETE
	}

	/** 束の、画面に要る所だけ。 */
	public record Info(int size, double complete, List<String> namespaces) {
		public static Info of(Bundle bundle) {
			return new Info(bundle.size(), bundle.complete(), List.copyOf(bundle.entries().keySet()));
		}
	}

	/**
	 * @param name 画面に出す名前
	 * @param translations 束に入っている訳の数
	 * @param percent サーバーの側で片付いた割合（0〜100）
	 * @param namespaces 訳を切る時に対象にする名前空間。この jar の束だけにある名前空間
	 *        （ほかの jar の束にもある名前空間は入れない。入れると、片方を切った時にもう片方の訳も切れて、表示と食い違う）。
	 *        この jar だけの名前空間が 1 つも無い時は、束の名前空間の全部
	 * @param disabled namespaces が全部、設定で切ってある
	 */
	public record Row(String name, String sha1, State state, int translations, int percent, List<String> namespaces,
			boolean disabled) {
	}

	/** 状態ごとの数。 */
	public record Summary(int total, Map<State, Integer> counts) {
		public int count(State state) {
			return counts.getOrDefault(state, 0);
		}
	}

	public static State state(Info info, Store.Check check) {
		if (info != null) {
			if (info.size() > 0) {
				return info.complete() >= 1.0 ? State.TRANSLATED : State.PARTIAL;
			}
			return info.complete() >= 1.0 ? State.COMPLETE : State.UNTRANSLATED;
		}
		String status = check == null ? null : check.status;
		if (status == null) {
			return State.UNKNOWN;
		}
		return switch (status) {
			// ok・partial は「束がある」という答え。束がまだ手元に無いだけなので、待っている扱いにする
			case "ok", "partial", "queued" -> State.QUEUED;
			case "refused" -> State.REFUSED;
			case "failed" -> State.FAILED;
			case "unavailable" -> State.UNAVAILABLE;
			default -> State.UNKNOWN;
		};
	}

	/**
	 * @param names jar の SHA-1 → 画面に出す名前（入っている jar の全部）
	 * @param infos jar の SHA-1 → 手元の束（無い jar は入っていない）
	 * @param checks jar の SHA-1 → サーバーに確かめた記録
	 * @param disabled 設定で訳を切ってある名前空間
	 */
	public static List<Row> rows(Map<String, String> names, Map<String, Info> infos, Map<String, Store.Check> checks,
			Set<String> disabled) {
		// 名前空間 → それを持つ jar の数（入っている jar の束だけを数える）
		Map<String, Integer> holders = new HashMap<>();
		for (String sha1 : names.keySet()) {
			Info info = infos.get(sha1);
			if (info != null) {
				info.namespaces().forEach(ns -> holders.merge(ns, 1, Integer::sum));
			}
		}
		List<Row> out = new ArrayList<>(names.size());
		for (Map.Entry<String, String> e : names.entrySet()) {
			Info info = infos.get(e.getKey());
			List<String> namespaces = info == null ? List.of() : info.namespaces();
			List<String> own = namespaces.stream().filter(ns -> holders.get(ns) == 1).toList();
			if (!own.isEmpty()) {
				namespaces = own;
			}
			out.add(new Row(e.getValue(), e.getKey(), state(info, checks.get(e.getKey())), info == null ? 0 : info.size(),
					info == null ? 0 : (int) Math.max(0, Math.min(100, Math.floor(info.complete() * 100))), namespaces,
					!namespaces.isEmpty() && disabled.containsAll(namespaces)));
		}
		out.sort(Comparator.comparing(Row::state).thenComparing(row -> row.name().toLowerCase(Locale.ROOT)));
		return out;
	}

	public static Summary summary(List<Row> rows) {
		Map<State, Integer> counts = new EnumMap<>(State.class);
		for (Row row : rows) {
			counts.merge(row.state(), 1, Integer::sum);
		}
		return new Summary(rows.size(), counts);
	}
}
