package midorimoti.langfill;

import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

import net.neoforged.neoforge.common.ModConfigSpec;

/**
 * 設定（config/langfill-startup.toml）。言語の読み込みは起動の早い段階で起きるので、
 * 登録した時にすぐ読み込まれる種類（STARTUP）にしている。
 * ゲームの中の画面（{@code gui.StatusScreen}）からも変えられる。ファイルを書き換えた時は、ゲームを起動し直すと効く。
 */
final class Config {
	/** 公開の翻訳サーバー。開発用のサーバーを使う時は、設定の serverUrl を http://127.0.0.1:8787 などに書き換える。 */
	static final String DEFAULT_SERVER = "https://langfill.stratrixa.net";

	private static final ModConfigSpec.Builder BUILDER = new ModConfigSpec.Builder();

	private static final ModConfigSpec.BooleanValue ENABLED = BUILDER
			.comment("false にすると LangFill は何もしない（訳を当てない。サーバーにもつながない）")
			.define("enabled", true);

	private static final ModConfigSpec.ConfigValue<String> SERVER_URL = BUILDER
			.comment("翻訳サーバーの URL。空にするとサーバーにつながず、手元に保存してある訳だけを使う。",
					"サーバーに送るのは、入っている MOD の jar の SHA-1 と、ゲームの言語。",
					"quests が true で FTB Quests が入っている時は、quests の説明にある物も送る")
			.define("serverUrl", DEFAULT_SERVER);

	private static final ModConfigSpec.ConfigValue<List<? extends String>> DISABLED_NAMESPACES = BUILDER
			.comment("訳を当てない MOD（lang の名前空間。例: [\"mekanism\", \"create\"]）")
			.defineListAllowEmpty("disabledNamespaces", List.of(), () -> "", o -> o instanceof String);

	private static final ModConfigSpec.BooleanValue QUESTS = BUILDER
			.comment("true の時は、FTB Quests のクエストの文にも訳を当てる（FTB Quests が入っていなければ何もしない）。",
					"この時は、クエストのキー（番号）と原文のハッシュもサーバーに送る（文章そのものは送らない）。",
					"false にすると、クエストには触らず、クエストのキーとハッシュも送らない")
			.define("quests", true);

	private static final ModConfigSpec.BooleanValue TOASTS = BUILDER
			.comment("true の時は、新しい訳が届いた時に、画面の右上に短い通知を出す")
			.define("toasts", true);

	static final ModConfigSpec SPEC = BUILDER.build();

	private Config() {
	}

	/** 設定が読める状態か（NeoForge の STARTUP の設定は、登録した時に読み込まれる）。 */
	static boolean ready() {
		return SPEC.isLoaded();
	}

	static boolean enabled() {
		try {
			return ENABLED.get();
		} catch (IllegalStateException e) { // 設定がまだ読み込まれていない
			return true;
		}
	}

	static String serverUrl() {
		try {
			return SERVER_URL.get().strip();
		} catch (IllegalStateException e) {
			return "";  // 読めない時は、つながない側に倒す
		}
	}

	static boolean quests() {
		try {
			return QUESTS.get();
		} catch (IllegalStateException e) {
			return false;
		}
	}

	static boolean toasts() {
		try {
			return TOASTS.get();
		} catch (IllegalStateException e) {
			return false;
		}
	}

	static Set<String> disabledNamespaces() {
		try {
			return new HashSet<>(DISABLED_NAMESPACES.get());
		} catch (IllegalStateException e) {
			return Set.of();
		}
	}

	// ---- 画面からの書き換え。保存できなかった時は false（その時は、値も変わっていないことがある）

	static boolean setEnabled(boolean value) {
		return write(() -> ENABLED.set(value));
	}

	static boolean setQuests(boolean value) {
		return write(() -> QUESTS.set(value));
	}

	static boolean setToasts(boolean value) {
		return write(() -> TOASTS.set(value));
	}

	/** その名前空間の訳を切る（disabled = true）・戻す（false）。 */
	static boolean setNamespacesDisabled(Collection<String> namespaces, boolean disabled) {
		return write(() -> {
			Set<String> all = new TreeSet<>(DISABLED_NAMESPACES.get());
			if (disabled) {
				all.addAll(namespaces);
			} else {
				all.removeAll(namespaces);
			}
			DISABLED_NAMESPACES.set(new ArrayList<>(all));
		});
	}

	private static boolean write(Runnable change) {
		try {
			change.run();
			SPEC.save();
			return true;
		} catch (RuntimeException e) {
			LangFill.LOGGER.warn("LangFill: 設定を保存できなかった（{}）", e.toString());
			return false;
		}
	}
}
