#!/usr/bin/env python3
"""Separate Chromium profile with the ElevenReader Recorder extension.

  uv run -q --with playwright python headless.py window       # normal window: sign in once; keep it open while recording
  uv run -q --with playwright python headless.py probe        # headless: signed in? Recorder panel present?
  uv run -q --with playwright python headless.py prepare --text-file t.txt --voice NAME
                                                              # headless: import text, select voice and 1x, print the u:... link
  uv run -q --with playwright python headless.py run --job ID # headless: keep a Reader tab open until the job ends

The profile is separate from the user's browsers: ~/.local/share/elevenreader-recorder/chromium-profile.
Jobs are queued by reader.py (serve + job); the extension pulls them from the receiver at 127.0.0.1:10940.
"""
import argparse, json, re, subprocess, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import browser_exe  # noqa: E402

EXT = Path.home() / 'Downloads/ElevenReader-Recorder'
PROFILE = Path.home() / '.local/share/elevenreader-recorder/chromium-profile'
LIBRARY = 'https://elevenreader.io/reader/library'
READER = Path(__file__).resolve().parent / 'reader.py'
PANEL = '[data-testid="er-recorder"]'
# кнопки сайта без панели Recorder: у панели свои кнопки скорости «1×»
SITE_BUTTONS = "[...document.querySelectorAll('button')].filter(b=>!b.closest('#er-downloader-panel'))"


def launch(p, headless):
    PROFILE.mkdir(parents=True, exist_ok=True)
    # channel=chromium: полноценный Chromium в новом headless-режиме, расширения в нём работают
    return p.chromium.launch_persistent_context(
        str(PROFILE), executable_path=browser_exe(p), headless=headless,
        args=[f'--disable-extensions-except={EXT}', f'--load-extension={EXT}', '--autoplay-policy=no-user-gesture-required'],
        viewport={'width': 1400, 'height': 900})


def panel_state(page):
    return page.evaluate('''(sel) => { const e = document.querySelector(sel); if (!e) return null;
        const o = {}; for (const a of e.getAttributeNames()) if (a.startsWith('data-')) o[a] = e.getAttribute(a); return o; }''', PANEL)


def logged_in(page):
    return '/reader/library' in page.url and 'sign' not in page.url and 'login' not in page.url


def cmd_login(a):
    # Вход — в обычном Chromium без CDP и флагов автоматизации: Google отвергает управляемые браузеры.
    # --use-mock-keychain как у Playwright, иначе куки зашифруются ключом Связки и headless их не прочтёт.
    with sync_playwright() as p:
        exe = browser_exe(p)
    PROFILE.mkdir(parents=True, exist_ok=True)
    print('Окно открыто. При первом запуске войдите в ElevenReader; во время записи держите окно открытым, затем закройте его (Cmd+Q).', flush=True)
    subprocess.run([exe, f'--user-data-dir={PROFILE}', '--use-mock-keychain', '--no-first-run', '--no-default-browser-check',
                    '--autoplay-policy=no-user-gesture-required', '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows',
                    f'--disable-extensions-except={EXT}', f'--load-extension={EXT}', LIBRARY])
    print('окно закрыто', flush=True)


def cmd_probe(a):
    with sync_playwright() as p:
        ctx = launch(p, headless=True)
        page = ctx.new_page()
        page.goto(LIBRARY, wait_until='domcontentloaded')
        page.wait_for_timeout(8000)
        out = {'url': page.url, 'logged_in': logged_in(page), 'panel': panel_state(page)}
        if a.shot: page.screenshot(path=a.shot)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        ctx.close()


def cmd_prepare(a):
    """Импорт текста новым документом, выбор голоса и скорости 1×; печатает ссылку u:… для reader.py job --url."""
    text = Path(a.text_file).read_text(encoding='utf-8').strip()
    prefix = ' '.join(text.split())[:30]
    with sync_playwright() as p:
        ctx = launch(p, headless=True)
        page = ctx.new_page()
        page.goto(LIBRARY, wait_until='domcontentloaded'); page.wait_for_timeout(6000)
        if not logged_in(page): sys.exit(f'нет входа: {page.url}; запустите login')
        page.add_style_tag(content='#er-downloader-panel{display:none!important}')  # панель перекрывает кнопки сайта
        if not a.skip_import:
            page.get_by_role('button', name='Import', exact=True).first.click(); page.wait_for_timeout(1500)
            area = page.locator('textarea[placeholder^="Paste text"]').first
            area.fill(text); page.wait_for_timeout(800)
            page.get_by_role('button', name=re.compile(r'^(Import|Upload)$')).last.click()  # «Upload» пока поле пустое, «Import» после вставки
            print('загружено, жду документ…', flush=True)
        # заголовок карточки — начало текста, обрезанное «...»: ищем h3, чей текст без многоточия является префиксом
        find = '''(t)=>{const n=s=>s.replace(/\\s+/g,' ').trim();const hs=[...document.querySelectorAll('h3')];
          const i=hs.findIndex(h=>{const k=n(h.textContent).replace(/(\\.\\.\\.|…)$/,'').trim();return k.length>=8&&n(t).startsWith(k);});return i;}'''
        idx = -1
        for i in range(60):  # до 10 минут: документ может обрабатываться
            idx = page.evaluate(find, text)
            if idx >= 0: break
            page.wait_for_timeout(10000)
            if i % 3 == 2: page.reload(wait_until='domcontentloaded'); page.wait_for_timeout(5000); page.add_style_tag(content='#er-downloader-panel{display:none!important}')
        if idx < 0: sys.exit('документ не появился в библиотеке')
        page.locator('h3').nth(idx).click(); page.wait_for_url('**/reader/library/u:*', timeout=60000, wait_until='commit'); page.wait_for_timeout(5000)
        page.add_style_tag(content='#er-downloader-panel{display:none!important}')
        url = page.url
        voice_now = page.evaluate("()=>{const b=[...document.querySelectorAll('button')].find(b=>(b.getAttribute('aria-label')||'').startsWith('Voice:')||b.textContent.trim().startsWith('Read by'));return b?((b.getAttribute('aria-label')||'')+' '+b.textContent):''}")  # Reader 11.2026: «Voice: Имя», раньше «Read by Имя»
        if a.voice not in voice_now:
            page.evaluate("()=>[...document.querySelectorAll('button')].find(b=>(b.getAttribute('aria-label')||'').startsWith('Voice:')||b.textContent.trim().startsWith('Read by')).click()"); page.wait_for_timeout(2500)
            page.get_by_role('dialog').get_by_text(a.voice, exact=True).first.click(); page.wait_for_timeout(800)
            page.get_by_role('dialog').get_by_role('button', name='Save').click(); page.wait_for_timeout(3000)
        speed = page.evaluate("()=>" + SITE_BUTTONS + ".map(b=>b.textContent.trim()).find(t=>/^[0-9.]+[x×]$/.test(t))||''")
        if speed not in ('1x', '1×'):
            page.get_by_role('button', name=speed, exact=True).first.click(); page.wait_for_timeout(1200)
            rate = page.locator('input[type=number][aria-label="Playback rate"]').first  # программный setter сайт игнорирует, нужен ввод в поле
            rate.fill('1'); rate.press('Enter')
            page.wait_for_timeout(800); page.keyboard.press('Escape'); page.wait_for_timeout(800)
        state = page.evaluate("()=>" + SITE_BUTTONS + ".map(b=>b.getAttribute('aria-label')||b.textContent.trim()).filter(t=>/^(Voice:|Read by)/.test(t)||/^[0-9.]+[x×]$/.test(t))")
        print(json.dumps({'url': url, 'state': state}, ensure_ascii=False), flush=True)
        ctx.close()


def cmd_run(a):
    with sync_playwright() as p:
        ctx = launch(p, headless=True)
        page = ctx.new_page()
        page.goto(LIBRARY, wait_until='domcontentloaded')
        page.wait_for_timeout(5000)
        if not logged_in(page): sys.exit(f'нет входа: {page.url}; запустите login')
        st = panel_state(page)
        if not st: sys.exit('панель Recorder не появилась')
        print('panel', json.dumps(st, ensure_ascii=False), flush=True)
        # режим приёмника: штатный флажок панели, по умолчанию выключен
        page.locator('[data-testid="er-use-receiver"]').check(timeout=60000)
        end = time.time() + a.minutes * 60
        last = None
        while time.time() < end:
            page.wait_for_timeout(5000)
            try:  # после перехода на документ панель рождается заново, флажок приёмника снят
                cb = page.locator('[data-testid="er-use-receiver"]')
                if cb.count() and not cb.is_checked(): cb.check(timeout=5000)
            except Exception:
                pass
            st = panel_state(page) or {}
            brief = {k: st.get(k) for k in ('data-job-id', 'data-armed', 'data-buffered-seconds', 'data-saved-seconds',
                                            'data-pending-parts', 'data-completed', 'data-reading-complete',
                                            'data-controller-error', 'data-save-error', 'data-bridge-error')}
            if brief != last: print(time.strftime('%H:%M:%S'), json.dumps(brief, ensure_ascii=False), flush=True); last = brief
            if a.job:
                j = json.loads(subprocess.run([sys.executable, str(READER), 'status', a.job], capture_output=True, text=True).stdout or '{}')
                if j.get('status') in ('complete', 'error', 'stopped'):
                    print(json.dumps({k: j.get(k) for k in ('status', 'phase', 'error')}, ensure_ascii=False), flush=True); break
        if a.shot: page.screenshot(path=a.shot)
        ctx.close()


ap = argparse.ArgumentParser()
sp = ap.add_subparsers(dest='cmd', required=True)
sp.add_parser('window', aliases=['login'])
pp = sp.add_parser('probe'); pp.add_argument('--shot')
pr = sp.add_parser('prepare'); pr.add_argument('--text-file', required=True); pr.add_argument('--voice', required=True); pr.add_argument('--skip-import', action='store_true')
rp = sp.add_parser('run'); rp.add_argument('--minutes', type=float, default=60); rp.add_argument('--job'); rp.add_argument('--shot')
a = ap.parse_args()
{'window': cmd_login, 'login': cmd_login, 'probe': cmd_probe, 'prepare': cmd_prepare, 'run': cmd_run}[a.cmd](a)
