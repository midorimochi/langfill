# LangFill

LangFill fills in missing Japanese translations for Minecraft mods.

Many mods ship without a `ja_jp` language file, or with one that is missing keys. LangFill is a client-side mod that asks a shared translation server for those missing strings and shows them in game. Translations written by the mod authors always take priority; LangFill only fills the gaps.

## Status

In development. Nothing has been released yet.

- This repository contains the **translation server** (Python, in `mctl/`; the part that serves translations also exists as a small Rust binary, in `server/`) and a first version of the **client mod** (NeoForge, Minecraft 1.21.1, in `mod/`).
- The client mod has been tried in a development client and in one real modpack (about 320 mods), both against a test server on the same machine. There is no download yet.
- FTB Quests support is experimental: it has been tried in a development client and in one real modpack, in single player and on one multiplayer server.
- The server has only been run on a private network. There is no public instance.

## How it works

1. The client sends the SHA-1 of each installed mod file to the server.
2. If the server already knows that file, it returns the translations it has, as a bundle keyed by language key and by a hash of the English source text. The client applies a translation only when its own English text has the same hash.
3. If the server does not know the file, the request goes into a queue. A worker fetches the file, reads its English language file, and translates the strings that have no Japanese translation.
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

Requires JDK 21.

```
cd mod
gradlew build
```

The jar is written to `mod/build/libs/`. Unit tests run with `gradlew test`.

- The mod only does something when the game language is Japanese (`ja_jp`).
- It sends the SHA-1 of each installed mod jar and the game language to the translation server. It does not send file names or paths.
- When FTB Quests is installed, the mod also fills in quest titles and descriptions. For that it sends the quest keys (object ids) and a hash of each English quest text; the text itself is never sent. This is on by default and can be turned off with `quests = false`, in which case no quest data is sent. FTB Quests is not needed to build or run the mod.
- The mod has an in-game screen (mod list → LangFill → Config, or a key binding that is unbound by default). It shows whether the server can be reached, how many translations are in use and the status of each mod, and it can turn LangFill, FTB Quests support, notifications and single mods on or off and check the server for updates.
- On the first launch the mod shows a short notice before the title screen: what it does, what it sends and how to turn it off. The notice only informs; it does not change what is sent.
- Settings are in `config/langfill-startup.toml`: `enabled`, `serverUrl`, `disabledNamespaces`, `quests` and `toasts`. There is no public server yet, so `serverUrl` defaults to `http://127.0.0.1:8787` (a server running on the same machine). With an empty `serverUrl` the mod makes no network requests.
- Bundles and quest translations are cached in the `langfill/` folder inside the game directory.

### API

| Call | Purpose |
|---|---|
| `GET /v1/bundle/{locale}/{sha1}.json` | Translations for one mod file |
| `POST /v1/lookup` | Look up translations by namespace, key and source hash |
| `POST /v1/request` | Ask the server to process mod files it does not know yet |
| `GET /v1/health` | Health check |

## License

[0BSD](LICENSE)
