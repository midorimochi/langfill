package midorimoti.langfill.core;

import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 手元にある束を全部まとめた、名前空間 → キー → 訳の候補。
 *
 * 同じキーに、原文が違う訳がいくつか付くことがある（同じ MOD の版違いの jar など）。当てる時に、
 * 手元の英語のハッシュと合う候補を選ぶ。
 */
public final class Index {
	private final Map<String, Map<String, List<Bundle.Entry>>> byNamespace = new HashMap<>();
	private int size;

	public void add(Bundle bundle) {
		for (Map.Entry<String, Map<String, Bundle.Entry>> ns : bundle.entries().entrySet()) {
			Map<String, List<Bundle.Entry>> keys = byNamespace.computeIfAbsent(ns.getKey(), k -> new HashMap<>());
			for (Map.Entry<String, Bundle.Entry> e : ns.getValue().entrySet()) {
				List<Bundle.Entry> list = keys.computeIfAbsent(e.getKey(), k -> new ArrayList<>(1));
				if (!list.contains(e.getValue())) {
					list.add(e.getValue());
					size++;
				}
			}
		}
	}

	public Set<String> namespaces() {
		return byNamespace.keySet();
	}

	public Map<String, List<Bundle.Entry>> keys(String namespace) {
		return byNamespace.getOrDefault(namespace, Map.of());
	}

	public int size() {
		return size;
	}

	public boolean isEmpty() {
		return size == 0;
	}

	public static Index of(Collection<Bundle> bundles) {
		Index index = new Index();
		bundles.forEach(index::add);
		return index;
	}
}
