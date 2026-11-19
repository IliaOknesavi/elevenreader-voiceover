---
name: elevenreader-voiceover
description: Narrate a text file or an existing ElevenReader document through the ElevenReader web app and save lossless WAV into the current project, with SHA-256 checks on disk. Uses the ElevenReader Recorder extension in a separate Chromium profile and a local receiver on 127.0.0.1:10940. Use when the user asks to voice, narrate or record a text, lecture or script through ElevenReader. Not a replacement for the ElevenLabs API.
---

# ElevenReader voiceover

`<skill>` below is the directory that holds this file. Shorthands used in the commands:

```sh
R="python3 <skill>/scripts/reader.py"
H="uv run -q --with playwright python <skill>/scripts/headless.py"
```

Recording runs in its own Chromium profile (`~/.local/share/elevenreader-recorder/chromium-profile`), separate from the user's browsers. The extension captures the Web Audio output of one ElevenReader tab, sends WAV parts to the local receiver in 256 KiB chunks with SHA-256, and the receiver writes them into the project and joins them.

## One-time setup

1. `$R setup` builds the unpacked extension in `~/Downloads/ElevenReader-Recorder` and creates the pairing keys in `~/.config/elevenreader-recorder/config.json` (mode 600). The build folder's `local-config.js` holds the extension key: never print it, commit it or attach it to reports.
2. If Playwright's Chromium is missing: `uv run -q --with playwright playwright install chromium`.
3. Tell the user a browser window is about to open, then run `$H window`. The user signs in to ElevenReader in that window and closes it. Never type the user's password or one-time codes, and never work around CAPTCHA or sign-in checks.
4. `$H probe` (headless) must print `"logged_in": true` and a `panel` object with `data-controller-build`.

## Recording

1. Pick the project root. Output goes to `<project>/outputs/elevenreader/<name>/<id8>/`.
2. Get the document link. An existing document already has one: `https://elevenreader.io/reader/library/u:...`. For a text file, with the recorder window closed (the profile can be open only once), run `$H prepare --text-file '<text.txt>' --voice '<Voice>'`. It imports the text as a new document, selects the voice and 1× playback, and prints `{"url": ...}`. If the import went through and a later step failed, rerun with `--skip-import` so the text is not imported twice.
3. Start `$R serve` in the background, then check it with `$R probe`.
4. Start `$H window` in the background and leave the window open. The extension in it pulls jobs from the receiver.
5. `$R job --project '<project>' --name '<name>' --url '<u:... link>' --voice '<Voice>' --speed 1` prints the job `id`. Status `queued` means the job is waiting for the tab.
6. Wait for the background processes to finish and check `$R status <id>` now and then. The recording is finished only at `complete`, with `manifest.json`, `parts/*.wav` and the joined `<name>.wav` on disk.
7. Stop `serve` and close the window.

`--voice` is the exact voice name that Reader shows on the document (`Voice: <name>`). If the document uses another voice, the controller stops with an error. Switch the voice in Reader (Voice, pick, Save) or with `prepare`; never record with a different voice silently.

A run takes about the speech duration divided by `--speed`. Speed 1 is the reliable setting. Speeds up to 16 work, but some runs above 1× produced truncated files, so verify the length after every fast run.

`$H run --job <id> --minutes <N>` does step 4 without a window. ElevenReader may refuse audio playback in headless Chromium (see below), so prefer the window.

## Verification

`complete` alone does not prove the audio is whole. Compare the WAV duration in `manifest.json` with the expected length of the text. When Whisper is available, transcribe a few points and the ending and compare them with the source. Report exactly which of these holds: signed in, panel present, job accepted, reading finished, file on disk, audio checked.

## Rules

- Record exactly the text the user asked for. Expanding hard-to-read abbreviations is fine; adding tags or content is not.
- While recording, do not seek, press Play again, reload the tab or close it with unconfirmed parts. That duplicates or loses audio.
- `error`, `stopping` and a set of saved parts are not a finished recording.
- Do not bypass site protections (App Check, CAPTCHA, sign-in) and do not switch to a paid API as a hidden substitute.

## Known site behaviour

- ElevenReader changes its interface often. Selectors live in `assets/extension/bridge.js` and `scripts/headless.py`; the panel exposes its controller build in `data-controller-build`.
- In headless Chromium the site may answer `AppCheck: 403` and never start audio (controller error "Reader не начал выдавать звук"). Use the window.
- A job left `running` after its tab closed blocks the receiver, and new jobs stay `queued`. Run `$R stop <id>` twice (running, stopping, cancelled).
- Parts of one recording can arrive with different sample rates (48 kHz and 44.1 kHz). The receiver then refuses to join them ("Форматы частей различаются"). The parts are intact: join them with ffmpeg and `aresample`, then verify.
- Heavy CPU load during recording, such as video rendering, breaks the audio into fragments.
- ElevenReader limits the amount of narration; around 200,000 characters is the reported ceiling.

## Codex desktop: built-in browser without the receiver

In the Codex desktop app the extension can also run in Codex's built-in browser and hand over a ZIP instead of talking to the receiver.

1. `$R setup`, then the user loads `~/Downloads/ElevenReader-Recorder` in Settings, Browser, Extensions, Load unpacked. Later updates: `python3 <skill>/scripts/update-recorder.py` copies the files and presses the extension's native Update button through Accessibility. Run it only when the user asks.
2. Open the document under `https://elevenreader.io/reader/library`, pause, press Home on the Progress slider and check that Progress is 0.
3. In the Recorder panel uncheck `er-use-receiver`, fill `er-job-name`, `er-job-id` (32 hex characters) and `er-job-voice`, then press `er-start-download`. Wait for `data-reading-complete=true` and the `er-export` link.
4. Download `ERREC-<ID>.zip` with the normal browser download, then import it:

   ```sh
   python3 <skill>/scripts/import-download.py '<ERREC-ID.zip>' --project '<project>' \
     --name '<name>' --id '<ID>' --voice '<Voice>' --source '<u:... link>'
   ```

   The script checks the id, name, voice, source, part order, SHA-256 and PCM format before it publishes the folder.
5. Press `er-confirm-download` only after a successful import. It frees the audio buffers held by the tab.

Extension internals, panel attributes and troubleshooting: [references/extension.md](references/extension.md).
