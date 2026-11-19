# ElevenReader Recorder internals

## Components

- `assets/extension/recorder.js` runs in the page's MAIN world. It hooks the site's own Web Audio graph, keeps the original PCM buffers and draws the Recorder panel. It has no access to the microphone or the desktop.
- `assets/extension/bridge.js` runs in the ISOLATED world. It drives import and playback through the site's DOM, checks the voice and the start position, and sends WAV parts in 256 KiB blocks with SHA-256, waiting for a receipt for each part.
- `assets/extension/archive.js` builds the `ERREC-<ID>.zip` package (WAV parts plus a manifest with order, duration and SHA-256) for download mode.
- `assets/extension/background.js` is the service worker. It only talks to the fixed address `127.0.0.1:10940`, and its commands are limited to the current job of the tab. It accepts no arbitrary URLs or paths.
- `scripts/reader.py` is the job CLI and the receiver. The agent and the extension get separate keys. The server sends no CORS headers, so ordinary websites cannot call it. Files and manifests survive a server restart.

Pairing keys live in `~/.config/elevenreader-recorder/config.json`, the job registry in `~/.local/share/elevenreader-recorder/jobs/`. Keys never reach the MAIN-world code or the site.

The split between MAIN and ISOLATED worlds and the service-worker network access follow the Chrome documentation on [content scripts](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts) and [cross-origin requests](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests).

## Transports

The receiver mode is on by default (`er-use-receiver` checked). Parts go to `reader.py serve`, which verifies size, SHA-256 and WAV headers, writes them to `<project>/outputs/elevenreader/<name>/<id8>/parts/`, and joins them into `<name>.wav` once Reader has finished and every part is confirmed. Retransmitting a part is idempotent.

Download mode (receiver unchecked) makes no requests to the receiver. The tab keeps the audio until `import-download.py` has written and verified the package on disk and the user presses `er-confirm-download`.

## Panel attributes

`reader.py probe` checks the receiver, not the installed extension. The extension itself is visible through the panel `[data-testid="er-recorder"]` and its attributes:

- `data-version`, `data-controller-build`, `data-job-id`, `data-project-name`
- `data-armed`, `data-fast`, `data-speed`, `data-audible`, `data-tab-muted`, `data-tab-mute-error`
- `data-buffered-seconds`, `data-active-sources`
- `data-sequence`, `data-pending-parts`, `data-downloads` (confirmed parts), `data-saved-seconds`
- `data-reading-complete`, `data-completed`
- `data-save-error`, `data-controller-error`, `data-bridge-error`

Manual controls keep their test ids: `er-save`, `er-stop`, `er-record`, `er-speed`, `er-fast`, `er-audible`. Recording is armed only by a job. `er-stop` stops capture; pause Reader first.

Neither panel attributes nor panel messages replace the receipt from the disk.

## Updating an installed copy

After changing the files, run `reader.py setup` again, reload the extension in the browser's extension settings, then reload the Reader tab. A plain page reload can keep a cached controller. Compare `data-controller-build` with the value in `bridge.js` to confirm the new build is running.

## Troubleshooting

- `queued` that never starts: the extension is missing or old, the tab is not on `/reader/library`, the session is signed out, or another job is still `running`.
- `Failed to fetch` does not by itself mean an old extension. Check `reader.py probe`, then whether the browser can reach `http://127.0.0.1:10940/health`.
- `net::ERR_BLOCKED_BY_CLIENT` with a working receiver means the browser blocks the request. Use download mode there; reinstalling the extension does not help.
- The controller tries to rewind an existing document to the start and checks for position 0. Reader restores the saved position only after audio loads and may start playing by itself, so the controller waits for loading and repeats Home until the position returns. If it still fails, press Home on the Progress slider by hand and start a new job.
- At high speed a Pause can leave the tail of a segment already in flight. For an exact fragment use 1× or trim by content.
