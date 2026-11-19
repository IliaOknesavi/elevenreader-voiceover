#!/usr/bin/env python3
"""Read a text aloud through ElevenReader: the page's MP3 stream goes to ffplay as it arrives.

  echo "текст" | uv run -q --with playwright python speak.py --voice Ariadna
  uv run -q --with playwright python speak.py --text-file t.txt --voice Ariadna
  python3 speak.py selftest

Markdown is reduced to plain speech first. SIGTERM or SIGINT stops the sound and still deletes the imported document
and restores the account settings; a harder kill leaves a note that the next run cleans up.
Prints "звук пошёл" when playback starts, for callers that show a status.
"""
import argparse, asyncio, json, os, queue, re, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import record as R  # noqa: E402

PENDING = Path.home() / '.local/share/elevenreader-recorder/speak-pending.json'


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


class Tee:
    """File object for Part: keeps the file and hands every chunk to the player queue."""

    def __init__(self, f, q):
        self.f, self.q = f, q

    def write(self, b):
        self.f.write(b); self.q.put(b)

    def flush(self):
        self.f.flush()

    def close(self):
        self.f.close()

    @property
    def closed(self):
        return self.f.closed


def feed(proc, q):
    """Write queued chunks into ffplay at its own pace; None ends the input."""
    try:
        while (b := q.get()) is not None:
            proc.stdin.write(b)
        proc.stdin.close()
    except (BrokenPipeError, ValueError):
        pass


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


async def speak(a, text):
    from playwright.async_api import async_playwright
    stop = asyncio.Event(); loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    parent = os.getppid()

    async def orphaned():  # запускающий процесс убит жёстко: замолкаем и убираем за собой сами
        while not stop.is_set():
            if os.getppid() != parent:
                stop.set()
            await asyncio.sleep(0.5)
    watch = asyncio.create_task(orphaned())
    q, player, writer, t0 = queue.Queue(), None, None, time.monotonic()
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
                part = R.Part(1, text, Path(tmp) / 'speech.mp3')
                part.out = Tee(part.out, q)
                await R.upload(lib, part, 1, 'Озвучка', tmp, reload=False)
                data['reads'].append(part.read_id); pending(data)
                player = subprocess.Popen(['ffplay', '-nodisp', '-autoexit', '-loglevel', 'error', '-i', 'pipe:0'],
                                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
                writer = threading.Thread(target=feed, args=(player, q), daemon=True); writer.start()
                started = asyncio.create_task(R.start(session, part))
                await asyncio.wait([started, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
                if not stop.is_set():
                    started.result()
                    print(f'звук пошёл через {time.monotonic() - t0:.1f} с', flush=True)
                    done = asyncio.create_task(R.finish(part, 1))
                    await asyncio.wait([done, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
                part.out.close()
                if part.error:
                    print('поток оборвался:', part.error, file=sys.stderr)
        finally:
            q.put(None)
            if stop.is_set() and player:
                player.kill()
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
    if player and not stop.is_set():  # браузер закрыт, дочитывает то, что уже скачано
        while player.poll() is None and not stop.is_set():
            await asyncio.sleep(0.2)
        if stop.is_set():
            player.kill()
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
