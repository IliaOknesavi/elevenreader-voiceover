# ElevenReader Voiceover

[Русская версия](README.ru.md)

Save ElevenReader narration of your own text as the original MP3 stream, with a timestamp for every character and word, either by asking an AI coding agent (Claude Code or Codex) or from the command line.

The ElevenReader web app reads documents aloud with ElevenLabs voices but only plays the audio. This project imports your text as a new document, plays it in a browser without a window, and records the audio stream the server sends to the page.

> Unofficial project. It is not affiliated with or endorsed by ElevenLabs. Read the ElevenReader terms before you use the recordings, especially for anything commercial.

## How it works

```text
record.py ──CDP──► Chromium (own profile, no window, muted) ──► elevenreader.io
    ▲                                                   │
    └──── WebSocket frames: MP3 bytes + character timings ┘
                         │
                         ▼
   <project>/outputs/elevenreader/<name>/<id>/
      <name>.mp3   alignment.json   words.json   manifest.json
```

1. `record.py` starts Chromium as an ordinary process on a dedicated profile and attaches to it over the Chrome DevTools Protocol.
2. It imports the text as a new ElevenReader document, so playback starts at the beginning, and sets the account to 1× and the requested voice (both are restored afterwards).
3. It presses Play and reads every frame of the page's WebSocket stream. Each frame carries a piece of MP3 and the start time and duration of each character in it.
4. The MP3 pieces are written to disk as they arrive, byte for byte. The timings are shifted by the duration of everything before them and saved per character and per word.
5. When the number of characters received equals the number the server counted for the document, the recording is complete and the imported document is deleted.

The page plays the audio much faster than real time so that the player keeps asking for more. The server reads at normal pace and delivers about 4× real time, so an hour of speech takes about 15 minutes.

## Features

- The audio is the server's own MP3 stream (44.1 kHz, 128 kbps for the voices tried so far), without decoding or re-encoding.
- Character and word timings from the server's alignment, ready for subtitles or video editing.
- A completeness check: the received character count must match the document's.
- No window, no sound from the speakers, and your everyday browser stays untouched.
- The imported document is removed and the account's voice and speed are restored after the run.
- An agent skill for Claude Code and Codex in the same folder.
- An older extension-based mode that records the tab's Web Audio output to WAV, for browsers without DevTools access such as the Codex desktop built-in browser.

## Requirements

- macOS. The Python parts should also run on Linux, but only macOS has been used so far.
- Python 3.9 or newer and [uv](https://docs.astral.sh/uv/) (or `pip install playwright`).
- Playwright's Chromium: `uv run -q --with playwright playwright install chromium`.
- An ElevenReader account.

## Installation

### As an agent skill

Claude Code:

```bash
git clone https://github.com/IliaOknesavi/elevenreader-voiceover ~/.claude/skills/elevenreader-voiceover
```

Codex:

```bash
git clone https://github.com/IliaOknesavi/elevenreader-voiceover ~/.codex/skills/elevenreader-voiceover
```

For both agents, clone into one of these folders and link the other one to it:

```bash
ln -s ~/.claude/skills/elevenreader-voiceover ~/.codex/skills/elevenreader-voiceover
```

Then ask the agent something like "record chapter1.txt through ElevenReader with the voice Adam". The skill tells the agent how to set up the browser, when to ask you to sign in, and how to read the result. Codex also reads `agents/openai.yaml` for the display name and the default prompt.

### Manual

```bash
git clone https://github.com/IliaOknesavi/elevenreader-voiceover
cd elevenreader-voiceover
uv run -q --with playwright playwright install chromium
```

## Usage

Sign in once. A window opens; sign in to ElevenReader and close it.

```bash
uv run -q --with playwright python scripts/headless.py window
```

Record:

```bash
uv run -q --with playwright python scripts/record.py --text-file chapter1.txt \
  --project ~/my-audiobook --name "Chapter 1" --voice "<voice name>"
```

The output:

```text
~/my-audiobook/outputs/elevenreader/Chapter 1/<id8>/
  Chapter 1.mp3     # the recording
  alignment.json    # {"chars": [...], "start_ms": [...], "duration_ms": [...]}
  words.json        # [{"word": "...", "start_ms": 0.0, "end_ms": 46.0}, ...]
  manifest.json     # status, voice, duration, speed, per-part details
  text.txt          # the source text
  parts/01.mp3      # raw stream of each part
```

Options:

- `--voice` is the voice name as Reader shows it. Without it the account's default voice is used.
- `--window` shows the browser window, for when the site refuses to play in a windowless browser or asks for a captcha.
- `--keep-docs` keeps the imported document in your library.
- `--parts 2` splits the text into two documents recorded in parallel, about 8× in total. This needs an account that keeps two streams per device; on other accounts the server closes the first stream when the second opens, and the script stops with a message saying so.

### Reading aloud

`scripts/speak.py` takes text on stdin (or `--text-file`), reduces Markdown to speech and plays the stream through `ffplay` as it arrives, without saving a file:

```bash
echo "Hello from ElevenReader" | uv run -q --with playwright python scripts/speak.py --voice "<voice name>"
```

From a cold start the first sound comes after about 25–30 seconds: starting the browser, importing the document and the site's own checks take most of it. Stopping it with SIGTERM or Ctrl+C silences the sound at once and remembers the position; the download finishes in the background, deletes the document and restores the account settings. The audio stays in `~/.local/share/elevenreader-recorder/speak-cache/` for a day after its last use, so reading the same text again starts within a second, from a second and a half before the place where it stopped.

### Extension mode

`scripts/reader.py` and the extension in `assets/extension/` record the tab's Web Audio output into uncompressed WAV parts with SHA-256 receipts, through a local receiver on `127.0.0.1:10940` or as a downloadable ZIP. It is kept for browsers where DevTools access is not available. The setup and the panel are described in [SKILL.md](SKILL.md) and [references/extension.md](references/extension.md).

## Known issues

- ElevenReader changes its interface often. The import dialog and the Play button are found by their labels in `scripts/record.py`.
- One stream per account device is common; see `--parts` above.
- `alignment.json` keeps the server's pause tags such as `<break time="0.6s"/>`; `words.json` leaves them out.
- The messages printed by the scripts are in Russian.

## Security and privacy

- The browser profile with your ElevenReader session lives in `~/.local/share/elevenreader-recorder/` and is used only by these scripts.
- `record.py` talks to ElevenReader only through the page itself, with the page's own sign-in. It does not store tokens.
- The tools do not automate sign-in and do not bypass CAPTCHA or App Check.
- The extension mode's receiver listens on `127.0.0.1` only, with separate random keys for the agent and the extension.

## Acknowledgements

The extension started from [Eleven Downloader Pro](https://github.com/jdcampolargo/ElevenDownloaderPro) by jdcampolargo, a Tampermonkey userscript that speeds up ElevenReader playback and saves the audio. The panel id `er-downloader-panel` and the trick of raising playback speed come from it. Recording the WebSocket stream with character timings follows the approach of the ElevenReader engine in [AniShift](https://github.com/MattyMroz/AniShift) by MattyMroz; no code was taken from either project.

## License

[MIT](LICENSE)
