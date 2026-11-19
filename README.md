# ElevenReader Voiceover

[Русская версия](README.ru.md)

Record ElevenReader narration to lossless WAV files in your project folder, either by asking an AI coding agent (Claude Code or Codex) or from the command line.

The ElevenReader web app reads documents aloud with ElevenLabs voices but only plays the audio. This project adds a browser extension that captures the audio of one ElevenReader tab and a local receiver that writes it to disk with checksums.

> Unofficial project. It is not affiliated with or endorsed by ElevenLabs. Read the ElevenReader terms before you use the recordings, especially for anything commercial.

## How it works

```text
reader.py job ──► receiver 127.0.0.1:10940 ◄── Recorder extension ──► elevenreader.io
                         │                     (separate Chromium profile:
                         ▼                      plays the document, captures Web Audio)
        <project>/outputs/elevenreader/<name>/<id>/
            manifest.json   parts/*.wav   <name>.wav
```

1. `reader.py job` queues a job with the project folder, a name, the ElevenReader document, the voice and the playback speed.
2. The extension runs in its own Chromium profile. It takes the job, opens the document, checks the voice and the start position, mutes the tab and starts playback.
3. It captures the tab's Web Audio output as the original PCM, with no microphone or screen recording, and sends WAV parts with SHA-256 to the receiver.
4. The receiver confirms every part on disk and joins the parts into one WAV after reading has finished.

## Features

- 24-bit PCM WAV at the source sample rate.
- A part counts as saved only after its size, SHA-256 and WAV format are checked on disk. Sending a part twice does not duplicate audio.
- A dedicated browser profile, so your everyday browser stays untouched.
- The tab is muted while recording, and playback can run up to 16× real time.
- The recording stops with an error if the document uses a different voice than the one requested.
- A download mode (ZIP plus an import script) for browsers that block requests to localhost.
- One skill folder that works as a Claude Code skill and as a Codex skill.

## Requirements

- macOS. The Python and Playwright parts should also run on Linux, but only macOS has been used so far; the Accessibility helper `scripts/reload-recorder.applescript` is macOS only.
- Python 3.9 or newer.
- [uv](https://docs.astral.sh/uv/) to run Playwright without a global install (or `pip install playwright`).
- An ElevenReader account.
- Optional: ffmpeg and Whisper to check recordings.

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

Then ask the agent something like "record chapter1.txt through ElevenReader with the voice Adam". On first use the skill guides the agent through building the extension, opening a window where you sign in to ElevenReader yourself, recording, and checking the result. Codex also reads `agents/openai.yaml` for the display name and the default prompt.

### Manual

```bash
git clone https://github.com/IliaOknesavi/elevenreader-voiceover
cd elevenreader-voiceover
python3 scripts/reader.py setup
uv run -q --with playwright playwright install chromium
```

`reader.py setup` builds the unpacked extension in `~/Downloads/ElevenReader-Recorder` and creates the pairing keys in `~/.config/elevenreader-recorder/config.json`. The generated `local-config.js` contains the extension's key, so keep it private.

## Usage

```bash
R="python3 scripts/reader.py"
H="uv run -q --with playwright python scripts/headless.py"

$H window     # first run: sign in to ElevenReader in the window, then close it
$H probe      # prints "logged_in": true and the Recorder panel state
```

Import a text file as a new document. The recorder window must be closed while `prepare` runs.

```bash
$H prepare --text-file chapter1.txt --voice "<voice name>"   # prints the document URL (u:...)
```

Record it:

```bash
$R serve &        # local receiver
$H window &       # keep this window open while recording
$R job --project ~/my-audiobook --name "Chapter 1" \
  --url "https://elevenreader.io/reader/library/u:..." --voice "<voice name>" --speed 1
$R status <id>    # queued, running, complete, error, ...
```

`--voice` is the name Reader shows on the document's voice button. `--speed` sets playback speed from 1 to 16. Speed 1 is the most reliable; faster runs save time, but some have produced truncated files, so check the duration afterwards. The output looks like this:

```text
<project>/outputs/elevenreader/<name>/<id8>/
  text.txt          # only when the job was created from text
  manifest.json     # source, voice, status, confirmed parts
  parts/0001.wav …  # original PCM parts
  <name>.wav        # joined file, written at status complete
```

`complete` means every part was confirmed and joined. It does not prove that the site played the whole document, so compare the duration with the text and spot-check with Whisper if you can.

### Download mode

If the browser blocks requests to `127.0.0.1` (for example the built-in browser of the Codex desktop app), uncheck "Использовать локальный приёмник вместо скачивания" in the Recorder panel, fill in the name, a 32-character hex ID and the voice, and press "Записать этот документ". When reading finishes, download the `ERREC-<ID>.zip` package and import it:

```bash
python3 scripts/import-download.py ERREC-<ID>.zip --project ~/my-audiobook \
  --name "Chapter 1" --id <ID> --voice "<voice name>" --source "https://elevenreader.io/reader/library/u:..."
```

The script checks the package before it writes anything to the project. After it succeeds, press "Файл проверен на диске" in the panel to free the audio held by the tab.

## Known issues

- ElevenReader changes its interface often, and every change can break the selectors in `assets/extension/bridge.js` and `scripts/headless.py`.
- In headless Chromium the site may reject playback with `AppCheck: 403`. Recording in the visible window works.
- Parts of one recording sometimes arrive at different sample rates (48 kHz and 44.1 kHz). The receiver then refuses to join them; the parts are intact and can be joined with ffmpeg (`aresample`).
- A job left `running` after its tab was closed blocks new jobs. Run `reader.py stop <id>` twice.
- Heavy CPU load during recording, such as video rendering, breaks the audio into fragments.
- The panel labels and the error messages are in Russian.

[references/extension.md](references/extension.md) describes the extension's components, the panel attributes and more troubleshooting steps.

## Security and privacy

- The receiver listens on `127.0.0.1` only. The agent and the extension use separate random keys, stored with mode 600.
- The extension asks only for the `storage` permission and for access to `http://127.0.0.1`. Its content scripts run on `elevenreader.io` only.
- Audio is taken from the page's own Web Audio graph. The extension cannot reach the microphone, other tabs or the screen.
- Your ElevenReader session lives in the dedicated Chromium profile under `~/.local/share/elevenreader-recorder/`.
- The tools do not automate sign-in and do not bypass CAPTCHA or App Check.

## Acknowledgements

The Recorder started from [Eleven Downloader Pro](https://github.com/jdcampolargo/ElevenDownloaderPro) by jdcampolargo, a Tampermonkey userscript that speeds up ElevenReader playback and saves the audio. The panel id `er-downloader-panel` and the trick of raising playback speed to 16× come from it. Audio capture, the receiver and the checks were written separately.

## License

[MIT](LICENSE)
