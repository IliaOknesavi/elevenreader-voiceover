#!/usr/bin/env python3
"""Record ElevenReader narration from the page's WebSocket stream: the original MP3 bytes plus per-character timings.

  uv run -q --with playwright python record.py --text-file t.txt --project DIR --name NAME [--voice NAME]
  python3 record.py selftest

Chromium runs as a normal process on the recorder profile (no window unless --window) and Playwright attaches over
CDP. Every run imports a new document, so playback starts at zero. ElevenReader serves about 4x real time per
stream. Accounts that keep two streams per device can split the text with --parts 2 (about 8x); on others the
server closes the older stream.
Sign in once with: uv run -q --with playwright python headless.py window
"""
import argparse, asyncio, base64, hashlib, json, re, socket, subprocess, sys, tempfile, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

PROFILE = Path.home() / '.local/share/elevenreader-recorder/chromium-profile'
LIBRARY = 'https://elevenreader.io/reader/library'
API = 'https://api.elevenlabs.io/v1/reader'
STREAM = '/v1/reader/reads/stream/'
PAGE_SPEED = 64  # страница сразу проигрывает полученное, плеер просит следующий кусок; темп речи задаёт сервер
START_S, STALL_S, FINAL_IDLE_S, CLOSED_IDLE_S, MAX_PARALLEL = 60, 300, 10, 20, 2
SPEED_JS = '''(() => { const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (...a) { try { this.playbackRate.value = %s } catch (e) {} return start.apply(this, a) } })()'''
API_JS = '''async ([url, method, token, body]) => {
  const r = await fetch(url, {method, headers: {authorization: token, 'content-type': 'application/json'},
                              body: body === null ? undefined : JSON.stringify(body)});
  const t = await r.text();
  if (!r.ok) throw new Error(method + ' ' + url + ' -> ' + r.status + ' ' + t.slice(0, 200));
  try { return JSON.parse(t) } catch (e) { return t } }'''

# Layer III: битрейт (кбит/с) и частота по полю версии (3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5)
KBPS = {True: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
        False: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
HZ = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def strip_id3(data: bytes) -> bytes:
    """Drop a leading ID3v2 tag; the stream repeats one at its segment starts, mid-file it breaks decoders."""
    if data[:3] == b'ID3' and len(data) >= 10:
        return data[10 + ((data[6] & 0x7f) << 21 | (data[7] & 0x7f) << 14 | (data[8] & 0x7f) << 7 | data[9] & 0x7f):]
    return data


def mp3_ms(data: bytes) -> float:
    """Duration of the MPEG Layer III frames in data, in milliseconds; ID3 tags and bytes between frames are skipped."""
    data = strip_id3(data); i, ms, n = 0, 0.0, len(data)
    while i + 4 <= n:
        b1, b2 = data[i + 1], data[i + 2]
        ver, layer, br, sr = (b1 >> 3) & 3, (b1 >> 1) & 3, b2 >> 4, (b2 >> 2) & 3
        if data[i] != 0xFF or b1 & 0xE0 != 0xE0 or ver == 1 or layer != 1 or br in (0, 15) or sr == 3:
            i += 1; continue
        rate, samples = HZ[ver][sr], 1152 if ver == 3 else 576
        ms += samples * 1000 / rate
        i += samples // 8 * KBPS[ver == 3][br] * 1000 // rate + ((b2 >> 1) & 1)
    return ms


def split_text(text: str, parts: int) -> list[str]:
    """Split into about equal parts at the paragraph, line, sentence or word boundary nearest each share."""
    text = text.strip(); cuts = [0]
    for k in range(1, parts):
        target = len(text) * k // parts
        for sep in ('\n\n', '\n', '. ', ' '):
            found = [p + len(sep) for p in (text.rfind(sep, cuts[-1] + 1, target), text.find(sep, target))
                     if p > cuts[-1] and p + len(sep) < len(text)]
            if found:
                cuts.append(min(found, key=lambda p: abs(p - target))); break
    cuts.append(len(text))
    return [text[a:b].strip() for a, b in zip(cuts, cuts[1:]) if text[a:b].strip()]


def words(chars, starts, durs):
    """Group non-space characters into words with start and end in milliseconds."""
    out, cur, tag = [], None, False
    for c, s, d in zip(chars, starts, durs):
        if tag or c == '<':  # метки сервера вроде <break time="0.6s"/> словами не считаются
            tag, cur = c != '>', None; continue
        if c.isspace():
            cur = None; continue
        if cur is None:
            cur = {'word': '', 'start_ms': s}; out.append(cur)
        cur['word'] += c; cur['end_ms'] = round(s + d, 1)
    return out


def safe_name(s):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', s)[:90].strip(' .') or 'recording'


class Part:
    """One document of the recording: its stream frames go to an MP3 file, its alignment into lists."""

    def __init__(self, index, text, path):
        self.index, self.text, self.path = index, text, path
        self.out = path.open('wb')
        self.ms, self.bytes, self.dupes = 0.0, 0, 0
        self.chars, self.starts, self.durs = [], [], []
        self.seen, self.final, self.last = set(), False, time.monotonic()
        self.read_id = self.char_count = self.voice = self.error = None
        self.closed = False

    def frame(self, payload):
        if not isinstance(payload, str) or self.out.closed:  # запись остановлена, поток ещё шлёт кадры
            return
        try:
            d = json.loads(payload)
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        if d.get('isFinal'):
            self.final = True
        if not d.get('audio'):
            return
        chunk = strip_id3(base64.b64decode(d['audio']))
        al = d.get('alignment') or d.get('normalizedAlignment') or {}
        chars = al.get('chars') or []
        key = hashlib.sha1(chunk + json.dumps(chars).encode()).digest()
        if key in self.seen:  # повтор после переподключения потока
            self.dupes += 1; return
        self.seen.add(key)
        self.out.write(chunk); self.out.flush(); self.bytes += len(chunk)
        for c, s, du in zip(chars, al.get('charStartTimesMs') or [], al.get('charDurationsMs') or []):
            self.chars.append(c); self.starts.append(round(self.ms + s, 1)); self.durs.append(round(du, 1))
        self.ms += mp3_ms(chunk); self.last = time.monotonic()

    @property
    def complete(self):
        return bool(self.char_count) and len(self.chars) == self.char_count and not self.error


class Session:
    def __init__(self, ctx):
        self.ctx, self.token, self.refused = ctx, None, False

    def watch(self, page):
        def on_request(r):
            if 'api.elevenlabs.io' in r.url and r.headers.get('authorization'):
                self.token = r.headers['authorization']  # свежий токен страницы; Firebase обновляет его сам
        def on_console(m):
            if 'AppCheck' in m.text or 'appCheck/' in m.text:
                self.refused = True
        page.on('request', on_request); page.on('console', on_console)
        return page

    async def api(self, page, method, path, body=None):
        return await page.evaluate(API_JS, [API + path, method, self.token, body])


def voice_ids(data):
    """Map voice name to voice_id for every voice anywhere in the voices reply."""
    found, stack = {}, [data]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            if isinstance(x.get('name'), str) and isinstance(x.get('voice_id'), str):
                found.setdefault(x['name'].strip(), x['voice_id'])
            stack.extend(v for v in x.values() if isinstance(v, (list, dict)))
    return found


def browser_exe(p):
    """Playwright's Chromium, or the newest one already downloaded when this Playwright expects a newer build."""
    exe = Path(p.chromium.executable_path)
    if exe.exists():
        return str(exe)
    k = next((i for i, s in enumerate(exe.parts) if s.startswith('chromium-')), None)
    if k is not None:
        root, rest = Path(*exe.parts[:k]), Path(*exe.parts[k + 1:])
        builds = [d for d in root.glob('chromium-*') if d.name[9:].isdigit() and (d / rest).exists()]
        if builds:
            return str(max(builds, key=lambda d: int(d.name[9:])) / rest)
    sys.exit('Chromium для Playwright не найден: uv run -q --with playwright playwright install chromium')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


async def launch(p, exe, window):
    port = free_port()
    args = [exe, f'--remote-debugging-port={port}', f'--user-data-dir={PROFILE}', '--use-mock-keychain', '--no-first-run',
            '--no-default-browser-check', '--mute-audio', '--autoplay-policy=no-user-gesture-required',
            '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
            '--disable-backgrounding-occluded-windows', '--window-size=1400,900']
    proc = subprocess.Popen(args + ([] if window else ['--headless=new']) + ['about:blank'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(150):
        if proc.poll() is not None:
            sys.exit('Chromium завершился сразу: профиль, вероятно, занят другим окном (headless.py window). Закройте его.')
        try:
            return proc, await p.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
        except Exception:
            await asyncio.sleep(0.2)
    proc.terminate(); sys.exit('Не удалось подключиться к Chromium по CDP')


async def upload(page, part, total, name, tmp, reload=True):
    f = Path(tmp) / f'{safe_name(name)} {part.index}-{total}.txt'
    f.write_text(part.text, encoding='utf-8')
    if reload:  # после прошлого импорта диалог надо сбросить
        await page.goto(LIBRARY, wait_until='domcontentloaded')
    await page.get_by_role('button', name='Import', exact=True).first.click(timeout=60000)
    async with page.expect_response(lambda r: '/v1/reader/reads/add' in r.url and r.request.method == 'POST', timeout=120000) as reply:
        await page.locator('input[type=file]').first.set_input_files(str(f))
        await page.get_by_role('button', name=re.compile(r'^(Upload|Import)$')).filter(visible=True).last.click()
    r = await reply.value
    body = await r.json() if r.ok else None
    if not isinstance(body, dict) or not body.get('read_id') or not body.get('char_count'):
        raise RuntimeError(f'импорт части {part.index} не удался: HTTP {r.status}')
    part.read_id, part.char_count = str(body['read_id']), int(body['char_count'])


async def start(session, part):
    page = session.watch(await session.ctx.new_page())
    await page.add_init_script(SPEED_JS % PAGE_SPEED)
    def on_ws(ws):
        if STREAM in ws.url:
            part.closed = False
            ws.on('framereceived', part.frame)
            ws.on('close', lambda _: setattr(part, 'closed', True))
    page.on('websocket', on_ws)
    await page.goto(f'{LIBRARY}/{part.read_id}', wait_until='domcontentloaded')
    play = page.get_by_role('button', name='Play', exact=True).filter(visible=True)
    await play.first.wait_for(timeout=120000)
    for _ in range(3):
        if session.refused:
            raise RuntimeError('ElevenReader отказал браузеру (App Check). Обходить не нужно: попробуйте --window')
        if await play.count():
            await play.first.click()
        t = time.monotonic()
        while time.monotonic() - t < START_S and not part.bytes and not session.refused:
            await asyncio.sleep(1)
        if part.bytes:
            part.last = time.monotonic(); return page
    raise RuntimeError(f'часть {part.index}: после Play нет звука (капча или сбой сайта?), попробуйте --window')


async def finish(part, total):
    while True:
        await asyncio.sleep(1)
        idle = time.monotonic() - part.last
        if part.char_count and len(part.chars) >= part.char_count:
            return
        if part.closed and idle > CLOSED_IDLE_S:
            hint = '; аккаунт, видимо, держит один поток: запустите с --parts 1' if total > 1 else ''
            part.error = f'сервер закрыл поток на {len(part.chars)}/{part.char_count} зн{hint}'; return
        if part.final and idle > FINAL_IDLE_S:
            return
        if idle > STALL_S:
            part.error = f'поток молчит {STALL_S} с'; return


async def record(a):
    from playwright.async_api import async_playwright
    text = Path(a.text_file).read_text(encoding='utf-8')
    root = Path(a.project).expanduser().resolve(strict=True)
    out = root / 'outputs/elevenreader' / safe_name(a.name) / uuid.uuid4().hex[:8]
    parts = []
    async with async_playwright() as p:
        proc, browser = await launch(p, a.chrome or browser_exe(p), a.window)
        session = Session(browser.contexts[0]); lib = session.watch(await session.ctx.new_page())
        restore, began, expect = {}, None, None
        try:
            await lib.goto(LIBRARY, wait_until='domcontentloaded')
            for _ in range(60):
                if session.token or 'sign' in lib.url:
                    break
                await asyncio.sleep(0.5)
            if not session.token:
                sys.exit(f'Нет входа в ElevenReader ({lib.url}). Войдите: uv run -q --with playwright python headless.py window')
            cfg = await session.api(lib, 'GET', '/user_config')
            want = {'playback_speed_rate': 1}  # сервер читает в обычном темпе, ускоряется только страница
            if a.voice:
                names = voice_ids(await session.api(lib, 'GET', '/voices'))
                vid = next((v for n, v in names.items() if n.casefold() == a.voice.strip().casefold()), None)
                if not vid:
                    sys.exit(f'Голос «{a.voice}» не найден. Есть: {", ".join(sorted(names)[:40])}')
                want['default_voice_id'] = vid
            expect = want.get('default_voice_id') or cfg.get('default_voice_id')
            restore = {k: cfg.get(k) for k, v in want.items() if cfg.get(k) != v}
            if restore:
                await session.api(lib, 'POST', '/user_config', {**cfg, **want})
            (out / 'parts').mkdir(parents=True)
            (out / 'text.txt').write_text(text, encoding='utf-8')
            parts += [Part(i + 1, c, out / 'parts' / f'{i + 1:02d}.mp3') for i, c in enumerate(split_text(text, a.parts))]
            with tempfile.TemporaryDirectory() as tmp:
                for part in parts:
                    await upload(lib, part, len(parts), a.name, tmp)
                    info = await session.api(lib, 'GET', f'/reads/{quote(part.read_id, safe="")}')
                    part.voice = (info.get('voice_id') if isinstance(info, dict) else None) or expect  # пусто = голос аккаунта
                    if part.voice != expect:
                        raise RuntimeError(f'у документа {part.read_id} голос {part.voice}, ожидался {expect}')
                    print(f'часть {part.index}/{len(parts)}: документ {part.read_id}, {part.char_count} знаков', flush=True)
            sem = asyncio.Semaphore(MAX_PARALLEL); lock = asyncio.Lock()

            async def run(part):
                nonlocal began
                async with sem:
                    async with lock:  # потоки открываются по очереди, пишутся параллельно
                        await start(session, part)
                        began = began or time.monotonic()
                    await finish(part, len(parts))

            async def progress():
                while True:
                    await asyncio.sleep(15)
                    print(time.strftime('%H:%M:%S'), ' | '.join(f'{x.index}: {len(x.chars)}/{x.char_count} зн, {x.ms / 1000:.0f} с' for x in parts), flush=True)

            ticker = asyncio.create_task(progress())
            results = await asyncio.gather(*(run(x) for x in parts), return_exceptions=True)
            ticker.cancel()
            for part, r in zip(parts, results):
                if isinstance(r, BaseException):
                    part.error = str(r)
        finally:
            wall = time.monotonic() - began if began else 0
            for part in parts:
                part.out.close()
            try:
                if restore and session.token:
                    cur = await session.api(lib, 'GET', '/user_config')
                    await session.api(lib, 'POST', '/user_config', {**cur, **restore})
                if not a.keep_docs and session.token:
                    for part in parts:
                        if part.read_id:
                            await session.api(lib, 'DELETE', f'/reads/{quote(part.read_id, safe="")}')
            except Exception as e:
                print('уборка в аккаунте не удалась:', e, file=sys.stderr)
            try:
                await (await browser.new_browser_cdp_session()).send('Browser.close')  # штатный выход сохраняет куки
            except Exception:
                pass
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.terminate()
    return write_result(a, out, parts, wall, expect) if parts else 1


def write_result(a, out, parts, wall, voice_id):
    mp3 = out / f'{safe_name(a.name)}.mp3'
    chars, starts, durs, offset = [], [], [], 0.0
    with mp3.open('wb') as o:
        for part in parts:
            o.write(part.path.read_bytes())
            chars += part.chars; starts += [round(s + offset, 1) for s in part.starts]; durs += part.durs
            offset += part.ms
    (out / 'alignment.json').write_text(json.dumps({'chars': chars, 'start_ms': starts, 'duration_ms': durs}, ensure_ascii=False))
    (out / 'words.json').write_text(json.dumps(words(chars, starts, durs), ensure_ascii=False, indent=0))
    ok = all(x.complete for x in parts)
    manifest = {
        'name': a.name, 'status': 'complete' if ok else 'incomplete', 'created_at': datetime.now(timezone.utc).isoformat(),
        'voice': a.voice, 'voice_id': voice_id, 'audio': mp3.name, 'duration_s': round(offset / 1000, 3),
        'wall_s': round(wall, 1), 'speed_x': round(offset / 1000 / wall, 2) if wall else None,
        'parts': [{'index': x.index, 'read_id': x.read_id, 'voice_id': x.voice, 'char_count': x.char_count,
                   'chars_received': len(x.chars), 'bytes': x.bytes, 'duration_s': round(x.ms / 1000, 3),
                   'duplicates_skipped': x.dupes, 'complete': x.complete, 'error': x.error} for x in parts]}
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(json.dumps({'status': manifest['status'], 'audio': str(mp3), 'duration_s': manifest['duration_s'],
                      'wall_s': manifest['wall_s'], 'speed_x': manifest['speed_x']}, ensure_ascii=False))
    return 0 if ok else 1


def selftest():
    frame = bytes([0xFF, 0xFB, 0x90, 0x64]) + bytes(413)  # MPEG-1 Layer III, 128 кбит/с, 44,1 кГц: 417 байт, 26,12 мс
    assert abs(mp3_ms(frame * 10) - 261.2) < 0.1, mp3_ms(frame * 10)
    assert abs(mp3_ms(b'ID3\x04\x00\x00\x00\x00\x00\x02xx' + frame) - 26.12) < 0.01
    assert strip_id3(b'ID3\x04\x00\x00\x00\x00\x00\x02xx' + frame) == frame and strip_id3(frame) == frame
    t = 'Первый абзац. Ещё фраза.\n\nВторой абзац подлиннее. И ещё одна фраза тут.'
    assert split_text(t, 2) == ['Первый абзац. Ещё фраза.', 'Второй абзац подлиннее. И ещё одна фраза тут.'], split_text(t, 2)
    assert ''.join(split_text(t, 3)).replace(' ', '') == t.replace('\n', '').replace(' ', '')
    assert words(list('ab c'), [0, 10, 20, 30], [10, 10, 10, 5]) == [
        {'word': 'ab', 'start_ms': 0, 'end_ms': 20}, {'word': 'c', 'start_ms': 30, 'end_ms': 35}]
    assert words(list('a <b t="1"/> c'), range(14), [1] * 14) == [
        {'word': 'a', 'start_ms': 0, 'end_ms': 1}, {'word': 'c', 'start_ms': 13, 'end_ms': 14}]
    assert voice_ids({'voices': [{'name': 'Adam ', 'voice_id': 'x1', 'samples': [{'name': 's'}]}]}) == {'Adam': 'x1'}
    print('selftest ok')


if __name__ == '__main__':
    if sys.argv[1:] == ['selftest']:
        selftest(); sys.exit(0)
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--text-file', required=True); ap.add_argument('--project', required=True); ap.add_argument('--name', required=True)
    ap.add_argument('--voice', help='имя голоса в Reader; без него остаётся голос аккаунта по умолчанию')
    ap.add_argument('--parts', type=int, default=1, help='делить текст на столько документов и писать по 2 сразу; нужен аккаунт, который держит 2 потока')
    ap.add_argument('--window', action='store_true', help='показать окно браузера (если сайт не пускает без окна)')
    ap.add_argument('--keep-docs', action='store_true', help='не удалять импортированные документы из библиотеки')
    ap.add_argument('--chrome', help='путь к другому Chrome или Chromium')
    sys.exit(asyncio.run(record(ap.parse_args())))
