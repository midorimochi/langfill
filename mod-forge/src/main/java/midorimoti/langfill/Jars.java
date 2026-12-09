package midorimoti.langfill;

import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import net.minecraftforge.fml.ModList;
import net.minecraftforge.forgespi.language.IModInfo;
import net.minecraftforge.forgespi.locating.IModFile;

/** 入っている MOD の jar を数える。 */
final class Jars {
	/** 訳を取りに行かない MOD（ゲーム本体・MOD ローダー・自分）。 */
	private static final Set<String> SKIP = Set.of("minecraft", "forge", LangFill.MOD_ID);

	private Jars() {
	}

	/**
	 * mods フォルダーなどに置いてある、MOD の jar のファイル → 画面に出す名前（その jar の MOD の名前。このPCの外には出さない）。
	 * jar の中に入っている jar（入れ子）と、開発用のフォルダーは数えない（サーバーは外側の jar の SHA-1 で、中の jar の分もまとめて配る）。
	 */
	static Map<Path, String> installed() {
		Map<Path, String> out = new LinkedHashMap<>();
		ModList.get().forEachModFile(file -> {
			if (file.getType() != IModFile.Type.MOD) {
				return;
			}
			Path path = file.getFilePath();
			if (path == null || path.getFileSystem() != FileSystems.getDefault() || !Files.isRegularFile(path)) {
				return;
			}
			if (!path.getFileName().toString().toLowerCase(Locale.ROOT).endsWith(".jar")) {
				return;
			}
			List<IModInfo> mods = file.getModInfos();
			for (IModInfo info : mods) {
				if (SKIP.contains(info.getModId())) {
					return;
				}
			}
			String name = mods.isEmpty() ? path.getFileName().toString() : mods.get(0).getDisplayName();
			if (mods.size() > 1) {
				name += " +" + (mods.size() - 1);
			}
			out.putIfAbsent(path.toAbsolutePath().normalize(), name);
		});
		return out;
	}
}
