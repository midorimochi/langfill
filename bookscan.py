import zipfile, os, sys, re, collections
d = sys.argv[1]
pat = re.compile(r'^(assets|data)/[^/]+/(patchouli_books|modonomicon/books|guideme|lexicon|guide)[^ ]*/(en_us|ja_jp)/.*\.(json|md|snbt)$')
agg = collections.defaultdict(lambda: {"en_files":0,"en_bytes":0,"ja_files":0})
for jar in sorted(os.listdir(d)):
    if not jar.endswith('.jar'): continue
    with zipfile.ZipFile(os.path.join(d,jar)) as z:
        for i in z.infolist():
            m = pat.match(i.filename)
            if not m: continue
            a = agg[jar]
            if m.group(3)=='en_us': a["en_files"]+=1; a["en_bytes"]+=i.file_size
            else: a["ja_files"]+=1
# also guideme-style books without a lang folder are skipped
tot_en = sum(a["en_bytes"] for a in agg.values())
print("jars_with_books", len(agg), "en_bytes_total", tot_en, "jars_with_ja_book", sum(1 for a in agg.values() if a["ja_files"]))
for jar,a in sorted(agg.items(), key=lambda x:-x[1]["en_bytes"])[:15]:
    print(a["en_files"], a["en_bytes"], "ja" if a["ja_files"] else "-", jar)
