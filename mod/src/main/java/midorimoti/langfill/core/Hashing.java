package midorimoti.langfill.core;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;

/** サーバーと同じ決め方のハッシュ。決め方を変えると、貯めてある訳が引けなくなる。 */
public final class Hashing {
	private Hashing() {
	}

	/**
	 * 原文のハッシュ。lang ファイルを読んで得た文字列そのもの（前後の空白も削らない。ゲームが `%d` を `%s` に
	 * 書き換える前の値）を UTF-8 にして SHA-256 を取り、16 進の小文字で表す。サーバーの `store.source_hash` と同じ。
	 */
	public static String sourceHash(String text) {
		return HexFormat.of().formatHex(digest("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));
	}

	/** jar のファイル全体の SHA-1（16 進の小文字）。サーバーはこれで jar を見分ける。 */
	public static String sha1(Path file) throws IOException {
		MessageDigest md = digest("SHA-1");
		byte[] buffer = new byte[1 << 16];
		try (InputStream in = Files.newInputStream(file)) {
			for (int n; (n = in.read(buffer)) > 0; ) {
				md.update(buffer, 0, n);
			}
		}
		return HexFormat.of().formatHex(md.digest());
	}

	private static MessageDigest digest(String name) {
		try {
			return MessageDigest.getInstance(name);
		} catch (NoSuchAlgorithmException e) {
			throw new IllegalStateException(e);
		}
	}
}
