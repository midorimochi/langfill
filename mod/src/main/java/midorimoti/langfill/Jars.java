package midorimoti.langfill;

import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

import net.neoforged.fml.ModList;
import net.neoforged.neoforgespi.language.IModInfo;
import net.neoforged.neoforgespi.locating.IModFile;

/** 入っている MOD の jar を数える。 */
final class Jars {
	/** 訳を取りに行かない MOD（ゲーム本体・MOD ローダー・自分）。 */
	private static final Set<String> SKIP = Set.of("minecraft", "neoforge", LangFill.MOD_ID);

	private Jars() {
	}

	/**
	 * mods フォルダーなどに置いてある、MOD の jar のファイル。
	 * jar の中に入っている jar（入れ子）と、開発用のフォルダーは数えない（サーバーは外側の jar の SHA-1 で、中の jar の分もまとめて配る）。
	 */
	static List<Path> installed() {
		Set<Path> out = new LinkedHashSet<>();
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
			for (IModInfo info : file.getModInfos()) {
				if (SKIP.contains(info.getModId())) {
					return;
				}
			}
			out.add(path.toAbsolutePath().normalize());
		});
		return new ArrayList<>(out);
	}
}
