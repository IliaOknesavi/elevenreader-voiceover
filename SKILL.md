---
name: elevenreader-voiceover
description: Narrate a text file through the ElevenReader web app and save the original MP3 stream into the current project, with per-character and per-word timings and a completeness check. Runs Chromium without a window on a dedicated profile and reads the page's audio stream over CDP; an extension-based mode covers browsers without CDP. Use when the user asks to voice, narrate or record a text, lecture or script through ElevenReader. Not a replacement for the ElevenLabs API.
---

# ElevenReader voiceover

`<skill>` below is the directory that holds this file. Shorthands used in the commands:

```sh
REC="uv run -q --with playwright python <skill>/scripts/record.py"
H="uv run -q --with playwright python <skill>/scripts/headless.py"
```

## One-time setup

1. If Playwright has no Chromium yet: `uv run -q --with playwright playwright install chromium`. An already downloaded build is reused when a newer Playwright expects another one.
2. Tell the user a browser window is about to open, then run `$H window`. The user signs in to ElevenReader in that window and closes it. Never type the user's password or one-time codes, and never work around CAPTCHA or sign-in checks. The session stays in `~/.local/share/elevenreader-recorder/chromium-profile`.

## Recording

```sh
$REC --text-file '<text.txt>' --project '<project root>' --name '<name>' --voice '<Voice>'
```

Run it in the background for long texts; it prints progress every 15 s and a JSON summary at the end. What it does:

1. Starts Chromium as a normal process without a window, muted, and attaches over CDP. The window must be closed: one profile, one browser.
2. Sets the account's playback speed to 1× and, with `--voice`, its default voice; both are restored afterwards.
3. Imports the text as a new document, so playback starts at the beginning, and checks the document's voice through the API.
4. Presses Play and records every frame of the page's WebSocket stream: the MP3 bytes exactly as the server sent them and the character timings. The page plays fast so the player keeps requesting; the server reads at normal pace and delivers about 4× real time.
5. Deletes the imported document (`--keep-docs` keeps it).

Output in `<project>/outputs/elevenreader/<name>/<id8>/`:

```text
<name>.mp3        # original stream, 44.1 kHz 128 kbps for the voices tried so far
alignment.json    # chars, start_ms, duration_ms for every character the server voiced
words.json        # [{word, start_ms, end_ms}], server pause tags removed
manifest.json     # status, voice, duration, speed, per-part counts and errors
text.txt, parts/  # source text and the raw MP3 of each part
```

`status: complete` means every part received exactly as many characters as the server counted for the document. Report the duration and speed from the summary. `alignment.json` keeps the server's pause tags such as `<break time="0.6s"/>`.

`--voice` is the exact voice name in Reader; without it the account default stays. If the name is unknown the script lists the available voices.

`--parts 2` splits the text into two documents recorded in parallel, about 8× in total, but only on accounts that keep two streams per device. Elsewhere the server closes the older stream, and the script stops with "сервер закрыл поток … запустите с --parts 1". Use the default single part unless the account is known to keep two.

## Reading aloud

`echo '<text>' | uv run -q --with playwright python <skill>/scripts/speak.py --voice '<Voice>'` plays the text through the speakers as it streams, Markdown reduced to speech. It prints "звук пошёл через N с" when the sound starts; expect about 25–30 s from a cold start. SIGTERM silences it and saves the position while the download finishes and tidies the account; a harder kill is tidied by the next run. The audio is cached for a day in `~/.local/share/elevenreader-recorder/speak-cache/`, so the same text plays again within a second and resumes where it stopped. The recorder rules below apply to it as well.

## Rules

- Record exactly the text the user asked for. Expanding hard-to-read abbreviations is fine; adding tags or content is not.
- Do not bypass site protections (App Check, CAPTCHA, sign-in), do not run extra profiles or accounts to get around the stream limit, and do not switch to a paid API as a hidden substitute.
- `incomplete` is not a finished recording; say which part failed and why.

## When something fails

- "Нет входа в ElevenReader": run `$H window` and let the user sign in.
- "Chromium завершился сразу": the profile is open in another window; close it.
- No audio after Play, or `AppCheck` in the error: the site refused the windowless browser or asked for a captcha. Rerun with `--window` (a visible window where the user can act) and tell the user; never solve or bypass the check.
- ElevenReader limits the amount of narration on an account; around 200,000 characters is the reported ceiling.

## Alternative: extension and local receiver

The older path records the tab's Web Audio output through the ElevenReader Recorder extension into uncompressed WAV. Use it only where CDP is unavailable, such as the Codex desktop built-in browser.

```sh
R="python3 <skill>/scripts/reader.py"
```

1. `$R setup` builds the extension in `~/Downloads/ElevenReader-Recorder` and creates pairing keys in `~/.config/elevenreader-recorder/config.json`. Never print, commit or attach `local-config.js`.
2. Receiver mode: `$R serve` in the background, `$H window` in the background (keep it open), then `$R job --project '<project>' --name '<name>' --url '<https://elevenreader.io/reader/library/u:...>' --voice '<Voice>' --speed 1` and `$R status <id>` until `complete`. A document link comes from `$H prepare --text-file '<text.txt>' --voice '<Voice>'` with the window closed.
3. Codex desktop built-in browser: the user loads the extension folder via Settings, Browser, Extensions, Load unpacked. In the Recorder panel uncheck `er-use-receiver`, fill `er-job-name`, `er-job-id` (32 hex characters) and `er-job-voice`, press `er-start-download`, wait for `data-reading-complete=true`, download `ERREC-<ID>.zip`, then `python3 <skill>/scripts/import-download.py '<zip>' --project '<project>' --name '<name>' --id '<ID>' --voice '<Voice>' --source '<u:... link>'`, and only after a successful import press `er-confirm-download`.

Known issues of this path: speeds above 1× have produced truncated files, parts can arrive at 48 kHz and 44.1 kHz and then need joining with ffmpeg, heavy CPU load breaks the audio, a job left `running` blocks the receiver until `$R stop <id>` is run twice. Details: [references/extension.md](references/extension.md).
