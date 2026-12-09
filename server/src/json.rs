//! JSON を書く所。Python の `json.dumps(…, ensure_ascii=False, separators=(",", ":"))` と 1 バイトも違わない形にする
//! （束の version と、訳を引く答えの ETag は、この文字列のハッシュで決まる）。

/// 文字列を JSON の文字列として足す。エスケープするのは Python と同じ（`"`・`\`・U+0000〜U+001F だけ）。
pub fn push_string(out: &mut String, text: &str) {
	out.push('"');
	for c in text.chars() {
		match c {
			'"' => out.push_str("\\\""),
			'\\' => out.push_str("\\\\"),
			'\n' => out.push_str("\\n"),
			'\r' => out.push_str("\\r"),
			'\t' => out.push_str("\\t"),
			'\u{08}' => out.push_str("\\b"),
			'\u{0c}' => out.push_str("\\f"),
			c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
			c => out.push(c),
		}
	}
	out.push('"');
}

pub fn string(text: &str) -> String {
	let mut out = String::with_capacity(text.len() + 2);
	push_string(&mut out, text);
	out
}

/// Python の `repr(round(done / total, 4))`。total が 0 なら 1.0。
pub fn ratio(done: i64, total: i64) -> String {
	if total == 0 {
		return "1.0".into();
	}
	// 小数 4 桁に正しく丸めた文字列（ちょうど半分の時は偶数へ。Python の round と同じ）から、終わりの 0 を落とす
	let fixed = format!("{:.4}", done as f64 / total as f64);
	let trimmed = fixed.trim_end_matches('0');
	if trimmed.ends_with('.') {
		format!("{trimmed}0")
	} else {
		trimmed.to_string()
	}
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn strings_are_escaped_like_python() {
		assert_eq!(string("a\"b\\c\n\r\t\u{08}\u{0c}\u{01}\u{1f}\u{7f}é日本語\u{2028}/"), "\"a\\\"b\\\\c\\n\\r\\t\\b\\f\\u0001\\u001f\u{7f}é日本語\u{2028}/\"");
	}

	#[test]
	fn ratio_matches_python_round() {
		// 期待値は Python の repr(round(a / b, 4))
		let cases = [
			(1, 32, "0.0312"), (3, 32, "0.0938"), (5, 32, "0.1562"), (31, 32, "0.9688"), (1, 20000, "0.0001"),
			(3, 20000, "0.0001"), (1, 3, "0.3333"), (2, 3, "0.6667"), (99999, 100000, "1.0"), (999949, 1000000, "0.9999"),
			(999951, 1000000, "1.0"), (1, 1, "1.0"), (0, 5, "0.0"), (1, 2, "0.5"), (1, 8, "0.125"), (7, 16, "0.4375"),
			(12345, 99999, "0.1235"), (0, 0, "1.0"),
		];
		for (done, total, want) in cases {
			assert_eq!(ratio(done, total), want, "{done}/{total}");
		}
	}
}
