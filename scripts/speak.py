#!/usr/bin/env python3
"""Read a text aloud through ElevenReader and keep the audio for a day, so a second press resumes where it stopped.

  echo "текст" | uv run -q --with playwright python speak.py --voice Ariadna
  uv run -q --with playwright python speak.py --text-file t.txt --voice Ariadna
  python3 speak.py selftest

Markdown is reduced to plain speech first. The MP3 goes to ~/.local/share/elevenreader-recorder/speak-cache as it
streams and ffplay plays it from there. SIGTERM or SIGINT stops the sound and saves the position; a download still
running finishes quietly, so the next press plays from the cache. Entries unused for a day are removed.
Prints "звук пошёл" when the sound starts, for callers that show a status.
"""
import argparse, asyncio, hashlib, json, os, re, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import record as R  # noqa: E402

PENDING = Path.home() / '.local/share/elevenreader-recorder/speak-pending.json'
CACHE = Path.home() / '.local/share/elevenreader-recorder/speak-cache'
KEEP_S = 24 * 3600
BACK_MS = 1500  # продолжаем чуть раньше места остановки, чтобы не начать с середины слова


# Признаки кода в `строке`: пути, расширения, флаги, ключи, смесь букв и цифр, camelCase, латиница через дефис.
CODE_LIKE = re.compile(r'[/\\_=<>{}$@#|~]|\.\w|^-|:\S|\(\)|[a-z][A-Z]|\d[A-Za-z]|[A-Za-z]\d|[A-Za-z]-[A-Za-z]')
FILE_EXT = r'py|js|mjs|ts|tsx|jsx|json|md|html|css|sh|zsh|mp3|wav|txt|ya?ml|toml|lock|png|jpe?g|svg|zip|asar|plist|log'
# Что голосом не читается: пути, имена файлов, хеши, ID из букв и цифр, snake_case, эмодзи.
NOISE = [
    (r'(?<![\w/])(?:~|\.{1,2})?/(?:[\w.\-~@]+/)*[\w.\-~@]*[\w\-~@]', ''),
    (rf'\b[\w\-]+\.(?:{FILE_EXT})\b', ''),
    (r'\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b', ''),
    (r'\b[a-z]+:[A-Za-z0-9]{6,}\b', ''),
    (r'\b(?=\w*\d)(?=\w*[A-Za-z])[A-Za-z0-9]{8,}\b', ''),
    (r'\b\w+_\w+\b', ''),
    (r'[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]', ''),
    (r'\s*→\s*', ', '),
]


def to_speech(md: str) -> str:
    """Markdown to text worth hearing: code, tables, link targets, paths, hashes and ids go, the words stay."""
    t = re.sub(r'```.*?```', ' ', md, flags=re.S)
    t = re.sub(r'^[ \t]*\|.*\|[ \t]*$', '', t, flags=re.M)  # строки таблиц
    t = re.sub(r'^[ \t]*(?:-{3,}|\*{3,})[ \t]*$', '', t, flags=re.M)
    t = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', t)
    t = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', t)
    t = re.sub(r'https?://\S+', ' ', t)
    t = re.sub(r'`([^`\n]*)`', lambda m: '' if CODE_LIKE.search(m.group(1).strip()) else m.group(1), t)
    t = re.sub(r'^[ \t]{0,3}#{1,6}[ \t]*', '', t, flags=re.M)
    t = re.sub(r'^[ \t]*(?:[-*+]|\d+[.)])[ \t]+', '', t, flags=re.M)
    t = re.sub(r'^[ \t]*>[ \t]?', '', t, flags=re.M)
    t = re.sub(r'(\*\*|__|\*|~~)', '', t)
    for pattern, repl in NOISE:
        t = re.sub(pattern, repl, t)
    t = re.sub(r'\(\s*(?:(?:см|напр)\.?)?\s*[,.;:]?\s*\)', '', t)  # скобки, оставшиеся пустыми или с одним «см.»
    t = re.sub(r'[ \t]+([,.;:!?)])', r'\1', re.sub(r'\([ \t]+', '(', t))
    t = re.sub(r'([,;:])(?:[ \t]*[,;:])+', r'\1', t)
    t = re.sub(r'^[ \t]*[,.;:][ \t]*', '', t, flags=re.M)
    t = re.sub(r'^[ \t]+|[ \t]+$', '', re.sub(r'[ \t]+', ' ', t), flags=re.M)
    return re.sub(r'\n{3,}', '\n\n', t).strip()


def frame_at(buf, i):
    """(size, ms) of the MPEG Layer III frame at buf[i]; (0, 0) when no frame starts there; None until it is whole."""
    if i + 4 > len(buf):
        return None
    b1, b2 = buf[i + 1], buf[i + 2]
    ver, layer, br, sr = (b1 >> 3) & 3, (b1 >> 1) & 3, b2 >> 4, (b2 >> 2) & 3
    if buf[i] != 0xFF or b1 & 0xE0 != 0xE0 or ver == 1 or layer != 1 or br in (0, 15) or sr == 3:
        return 0, 0.0
    rate, samples = R.HZ[ver][sr], 1152 if ver == 3 else 576
    size = samples // 8 * R.KBPS[ver == 3][br] * 1000 // rate + ((b2 >> 1) & 1)
    return (size, samples * 1000 / rate) if i + size <= len(buf) else None


class Entry:
    """One cached reading: <key>.mp3, <key>.json (complete, pos_ms) and <key>.lock (pid of the download)."""

    def __init__(self, key):
        self.mp3, self.meta, self.lock = (CACHE / f'{key}{x}' for x in ('.mp3', '.json', '.lock'))

    def read(self):
        try:
            return json.loads(self.meta.read_text())
        except (OSError, ValueError):
            return {}

    def write(self, **kw):
        tmp = self.meta.with_suffix('.tmp')
        tmp.write_text(json.dumps({**self.read(), **kw})); tmp.replace(self.meta)

    def downloading(self):
        try:
            os.kill(int(self.lock.read_text()), 0)
            return True
        except (OSError, ValueError):
            return False


def prune():
    for meta in CACHE.glob('*.json'):
        e = Entry(meta.stem)
        if time.time() - meta.stat().st_mtime > KEEP_S and not e.downloading():
            for f in (e.mp3, e.meta, e.lock):
                f.unlink(missing_ok=True)


class Player:
    """Plays the cached MP3 from start_ms through ffplay, following the file while the download still writes it."""

    def __init__(self, entry, start_ms, finished):
        self.entry, self.start_ms, self.finished = entry, start_ms, finished
        self.began, self.stopped = None, threading.Event()
        self.proc = subprocess.Popen(['ffplay', '-nodisp', '-autoexit', '-loglevel', 'error', '-i', 'pipe:0'],
                                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        threading.Thread(target=self.pump, daemon=True).start()

    def pump(self):
        try:
            while not self.entry.mp3.exists() and not self.finished() and not self.stopped.is_set():
                time.sleep(0.1)
            buf, ms = b'', 0.0
            with self.entry.mp3.open('rb') as f:
                while not self.stopped.is_set():
                    more = f.read(1 << 16)
                    if not more:
                        if self.finished():
                            break
                        time.sleep(0.1); continue
                    buf += more; i = 0
                    while (fr := frame_at(buf, i)) is not None:
                        size, d = fr
                        if not size:
                            i += 1; continue
                        if ms + d > self.start_ms:
                            if self.began is None:
                                self.began = time.monotonic(); print('звук пошёл', flush=True)
                            self.proc.stdin.write(buf[i:i + size])
                        ms += d; i += size
                    buf = buf[i:]
            self.proc.stdin.close()
        except (OSError, ValueError):  # проигрыватель закрыт или файла нет
            pass

    def position_ms(self):
        return self.start_ms if self.began is None else self.start_ms + (time.monotonic() - self.began) * 1000

    def stop(self):
        self.stopped.set(); self.proc.kill()


async def keep_playing(player, entry, stop):
    """Save the position every 2 s; on stop keep it for the next press, on the natural end start over next time."""
    while True:
        for _ in range(4):
            await asyncio.sleep(0.5)
            if stop.is_set():
                player.stop(); entry.write(pos_ms=round(player.position_ms())); return
            if player.proc.poll() is not None:
                entry.write(pos_ms=0 if player.began else entry.read().get('pos_ms', 0)); return
        entry.write(pos_ms=round(player.position_ms()))


def pending(update=None):
    try:
        data = json.loads(PENDING.read_text())
    except (OSError, ValueError):
        data = {}
    if update is not None:
        data = update
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        PENDING.write_text(json.dumps(data))
    return data


async def tidy(session, page, data):
    """Delete the imported document and put the account settings back; forget what is done."""
    if data.get('restore'):
        cur = await session.api(page, 'GET', '/user_config')
        await session.api(page, 'POST', '/user_config', {**cur, **data['restore']})
    for rid in data.get('reads', []):
        try:
            await session.api(page, 'DELETE', f'/reads/{quote(rid, safe="")}')
        except Exception as e:  # уже удалён: не мешает
            if ' 404 ' not in str(e):
                raise
    pending({})


async def download(a, text, entry, start_ms, stop):
    """Stream the text into the cache file, playing it meanwhile; a stop silences the sound, the download goes on."""
    from playwright.async_api import async_playwright
    downloaded = threading.Event()
    entry.lock.write_text(str(os.getpid())); entry.write(complete=False)
    playing = None
    async with async_playwright() as p:
        proc, browser = await R.launch(p, a.chrome or R.browser_exe(p), False)
        session = R.Session(browser.contexts[0]); lib = session.watch(await session.ctx.new_page())
        data = {}
        try:
            await lib.goto(R.LIBRARY, wait_until='domcontentloaded')
            for _ in range(60):
                if session.token or 'sign' in lib.url:
                    break
                await asyncio.sleep(0.5)
            if not session.token:
                sys.exit('Нет входа в ElevenReader: uv run -q --with playwright python headless.py window')
            if pending():
                await tidy(session, lib, pending())  # хвосты прошлого запуска
            cfg, voices = await asyncio.gather(session.api(lib, 'GET', '/user_config'),
                                               session.api(lib, 'GET', '/voices') if a.voice else asyncio.sleep(0))
            want = {'playback_speed_rate': 1}
            if a.voice:
                names = R.voice_ids(voices)
                vid = next((v for n, v in names.items() if n.casefold() == a.voice.casefold()), None)
                if not vid:
                    sys.exit(f'Голос «{a.voice}» не найден')
                want['default_voice_id'] = vid
            data = pending({'restore': {k: cfg.get(k) for k, v in want.items() if cfg.get(k) != v}, 'reads': []})
            if data['restore']:
                await session.api(lib, 'POST', '/user_config', {**cfg, **want})
            with tempfile.TemporaryDirectory() as tmp:
                part = R.Part(1, text, entry.mp3)
                await R.upload(lib, part, 1, 'Озвучка', tmp, reload=False)
                data['reads'].append(part.read_id); pending(data)
                if not stop.is_set():
                    playing = asyncio.create_task(keep_playing(Player(entry, start_ms, downloaded.is_set), entry, stop))
                await R.start(session, part)
                await R.finish(part, 1)
                part.out.close()
                entry.write(complete=part.complete)
                if part.error:
                    print('поток оборвался:', part.error, file=sys.stderr)
        finally:
            downloaded.set()
            try:
                await tidy(session, lib, data)
            except Exception as e:
                print('уборка не удалась, доделается при следующем запуске:', e, file=sys.stderr)
            try:
                await (await browser.new_browser_cdp_session()).send('Browser.close')
            except Exception:
                pass
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.terminate()
            entry.lock.unlink(missing_ok=True)
    if playing:  # браузер закрыт, звук доигрывает из кэша
        await playing


async def speak(a, text):
    CACHE.mkdir(parents=True, exist_ok=True); prune()
    entry = Entry(hashlib.sha1(f'{a.voice}\n{text}'.encode()).hexdigest()[:20])
    stop = asyncio.Event(); loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    parent = os.getppid()

    async def orphaned():  # запускающий процесс убит жёстко: замолкаем, докачиваем и убираем за собой сами
        while not stop.is_set():
            if os.getppid() != parent:
                stop.set()
            await asyncio.sleep(0.5)
    watch = asyncio.create_task(orphaned())
    meta = entry.read()
    start_ms = max(0, meta.get('pos_ms', 0) - BACK_MS) if meta.get('pos_ms') else 0
    if meta.get('complete') and entry.mp3.exists():
        await keep_playing(Player(entry, start_ms, lambda: True), entry, stop)
    elif entry.downloading():  # прошлый запуск ещё качает: играем следом за файлом
        finished = lambda: entry.read().get('complete') or not entry.downloading()  # noqa: E731
        await keep_playing(Player(entry, start_ms, finished), entry, stop)
    else:
        await download(a, text, entry, start_ms, stop)
    watch.cancel()
    return 0


def selftest():
    md = '## Итог\n\n**Важно:** см. [README](https://x.y/z) и `record.py`.\n\n```py\nprint(1)\n```\n\n| a | b |\n|---|---|\n\n- пункт один\n1. пункт два\n> цитата'
    assert to_speech(md) == 'Итог\n\nВажно: см. README и.\n\nпункт один\nпункт два\nцитата', repr(to_speech(md))
    cases = {
        'Сам мод лежит в [/Users/hatiko/.claude/dev-mods/abc/ariadna-voice](/Users/hatiko/.claude/dev-mods/abc/ariadna-voice).': 'Сам мод лежит в.',
        'Коммиты `c32fdf8` и `0e75941` есть только локально.': 'Коммиты и есть только локально.',
        'Документ u:HMYK79v7hS удалён, голос cgbQ41PLifC0kaT2z34d вернулся \U0001F50A.': 'Документ удалён, голос вернулся.',
        'Пишу `speak.py` и правлю `--voice`, статус `complete`, путь ~/.claude/skills (см. speak.py).': 'Пишу и правлю, статус complete, путь.',
        'Частоты 48/44,1 кГц, и/или 1/2, дата 20.11.2026, ElevenReader → ffmpeg.': 'Частоты 48/44,1 кГц, и/или 1/2, дата 20.11.2026, ElevenReader, ffmpeg.',
        'Поле snake_case_name и `ariadna-voice` и `Разказчик`.': 'Поле и и Разказчик.',
    }
    for src, want in cases.items():
        assert to_speech(src) == want, (src, to_speech(src))
    frame = bytes([0xFF, 0xFB, 0x90, 0x64]) + bytes(413)
    assert frame_at(frame, 0) == (417, 1152 * 1000 / 44100) and frame_at(frame[:300], 0) is None
    assert frame_at(b'xx' + frame, 0) == (0, 0.0)
    print('selftest ok')


if __name__ == '__main__':
    if sys.argv[1:] == ['selftest']:
        selftest(); sys.exit(0)
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--chrome')
    a = ap.parse_args()
    text = to_speech(Path(a.text_file).read_text(encoding='utf-8') if a.text_file else sys.stdin.read())
    if not text:
        sys.exit('Нечего читать')
    try:
        sys.exit(asyncio.run(speak(a, text)))
    except RuntimeError as e:  # понятные ошибки сайта из record.py
        sys.exit(str(e))
