# LangFill

LangFill fills in missing Japanese translations for Minecraft mods.

Many mods ship without a `ja_jp` language file, or with one that is missing keys. LangFill is a client-side mod that asks a shared translation server for those missing strings and shows them in game. Translations written by the mod authors always take priority; LangFill only fills the gaps.

## Status

In development. A public translation server is running, but there is no packaged release of the mod yet.

- This repository contains the **translation server** (Python, in `mctl/`; the part that serves translations also exists as a small Rust binary, in `server/`) and first versions of the **client mod**: NeoForge for Minecraft 1.21.1 (in `mod/`) and Forge for Minecraft 1.20.1 (in `mod-forge/`).
- The NeoForge mod has been tried in a development client and in one real modpack (about 320 mods), both against a test server on the same machine. The Forge mod has so far only been tried in a development client, together with FTB Quests. There is no download yet.
- FTB Quests support is experimental: it has been tried in a development client and in one real modpack, in single player and on one multiplayer server.
- A public instance of the server runs at `https://langfill.stratrixa.net`, and the mod uses it by default. For now it only serves translations it already has, prepared ahead of time for the mods of a few NeoForge 1.21.1 modpacks. The worker that translates on demand is switched off there: requests for other mod files are put in the queue, but nothing is translated automatically.

## How it works

1. The client sends the SHA-1 of each installed mod file to the server.
2. If the server already knows that file, it returns the translations it has, as a bundle keyed by language key and by a hash of the English source text. The client applies a translation only when its own English text has the same hash.
3. If the server does not know the file, or has translated only part of it, the request goes into a queue. A worker fetches the file, reads its English language file, and translates the strings that have no Japanese translation.
4. Translation is done by an LLM. Every result goes through mechanical checks before it is stored (format specifiers, colour codes, line breaks, English left untranslated). Results that fail are not served.

## How mod files are handled

LangFill does **not** redistribute mods. The server only serves translated text. Players still download every mod from the original platform.

- A file is looked up by its SHA-1 on Modrinth and downloaded from `cdn.modrinth.com` only.
- The download is checked against the expected size and SHA-1 before it is used.
- The server reads only `assets/*/lang/en_us.json`, `assets/*/lang/ja_jp.json` and the mod metadata (`mods.toml`), including those in jars bundled inside the mod. The jar is never executed, and it is deleted right after it has been read.
- Each unique file is fetched at most once. There is a size limit per file, a daily download limit and a minimum interval between requests.
- CurseForge support is planned. Files whose authors have disabled third-party distribution will not be fetched.

### For mod authors

If you do not want your mod to be translated by LangFill, please open an issue in this repository and it will be excluded.

## Running the server (development)

Requires Python 3.13.

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m mctl serve
.venv\Scripts\python -m mctl work
```

- `mctl serve` runs the API on `127.0.0.1:8787`.
- `mctl work` processes the request queue. It needs API keys for the LLMs (Claude: `ANTHROPIC_API_KEY`, as an environment variable or in a `.env` file in this folder; Sarashina: the `SARASHINA_API_KEY` environment variable).
- `mctl work --once` handles what is waiting and exits; with an empty queue it exits at once and prints nothing, so it can be started from a timer instead of being kept running. Waits (a provider that is unavailable, downloads that are paused) are kept in a small state file so that the next start honours them. When no provider can translate, requests stay in the queue instead of being marked as failed.
- Tests: `.venv\Scripts\python -m unittest discover tests`
- `server/` is the serving side (`mctl serve`) rewritten in Rust, for machines where memory matters: `cargo build --release`, then `langfill-server --db data/store.sqlite`. It takes the same options, reads the same database (create it with `mctl` first) and gives the same responses, byte for byte. `tools/compare_servers.py --rust <binary>` starts both on copies of the database and checks that. Translating (`mctl work`) and reading mod files stay in Python.

The sample data used during development (mod jars, the vanilla language files and modpack quest files) belongs to other people and is not included in this repository. Commands and tests that read from `samples/` will not work without it.

## Building the client mod (development)

There are two builds that share most of their code:

| Folder | Loader | Minecraft | JDK |
|---|---|---|---|
| `mod/` | NeoForge | 1.21.1 | 21 |
| `mod-forge/` | Forge | 1.20.1 | 21 to run Gradle, 17 to compile (Gradle looks for an installed JDK 17) |

```
cd mod
gradlew build
```

```
cd mod-forge
gradlew build
```

The jars are written to `mod/build/libs/` and `mod-forge/build/libs/`. Unit tests run with `gradlew test` in `mod/`.

- `mod/src/core/` (logic that does not touch the game, and the language files) and `mod/src/shared/` (code that uses only game classes that look the same in both versions) are compiled into both builds. Everything else (entry point, settings, screens, mixins, FTB Quests hook) exists once per loader, under the same class names.
- Jars placed in `mod-forge/libs/` are loaded into the Forge development client (`gradlew runClient`). The folder is not part of this repository.

- The mod only does something when the game language is Japanese (`ja_jp`).
- It sends the SHA-1 of each installed mod jar and the game language to the translation server. It does not send file names or paths.
- When FTB Quests is installed, the mod also fills in quest titles and descriptions. For that it sends the quest keys (object ids) and a hash of each English quest text; the text itself is never sent. This is on by default and can be turned off with `quests = false`, in which case no quest data is sent. FTB Quests is not needed to build or run the mod.
- FTB Quests for Minecraft 1.20.1 has no translation table: quest texts are written directly into the pack's quest files. There the mod swaps the text at the moment it is displayed and leaves the quest data itself untouched, so editing quests in game never writes a translation into the pack. It uses the same keys as on 1.21.1 (`quest.<id>.title` and so on). On the server, `mctl ingest --legacy-quests <quests folder>` reads such a pack. Rewards inside reward tables have no id in this format and are not translated.
- The mod has an in-game screen (mod list → LangFill → Config, or a key binding that is unbound by default). It shows whether the server can be reached, how many translations are in use and the status of each mod, and it can turn LangFill, FTB Quests support, notifications and single mods on or off and check the server for updates.
- On the first launch the mod shows a short notice before the title screen: what it does, what it sends and how to turn it off. The notice only informs; it does not change what is sent. If the game is not set to Japanese but the operating system is, the title screen instead shows the notice once in Japanese with a button that switches the game to Japanese; nothing is sent until the game language is Japanese.
- Settings are in `config/langfill-startup.toml`: `enabled`, `serverUrl`, `disabledNamespaces`, `quests` and `toasts`. `serverUrl` defaults to the public server, `https://langfill.stratrixa.net`; a settings file that already exists keeps the address written in it. To use a server of your own, set `serverUrl` to its address (for example `http://127.0.0.1:8787`). With an empty `serverUrl` the mod makes no network requests.
- The public server is reached through Cloudflare. The server program itself keeps visitor addresses only in memory, for rate limiting, and does not write them to its log.
- Bundles and quest translations are cached in the `langfill/` folder inside the game directory.

### API

| Call | Purpose |
|---|---|
| `GET /v1/bundle/{locale}/{sha1}.json` | Translations for one mod file |
| `POST /v1/lookup` | Look up translations by namespace, key and source hash |
| `POST /v1/request` | Ask the server to process mod files it does not know yet or has not finished translating |
| `GET /v1/health` | Health check |

## License

[0BSD](LICENSE)
