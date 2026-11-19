#!/usr/bin/env python3
"""Durable loopback receiver and job CLI for the ElevenReader extension."""
import argparse, base64, hashlib, hmac, json, os, re, secrets, shutil, struct, threading, urllib.request, uuid, wave
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home()
CONFIG = HOME / '.config/elevenreader-recorder/config.json'
STATE = HOME / '.local/share/elevenreader-recorder/jobs'
ASSETS = Path(__file__).resolve().parents[1] / 'assets/extension'
PORT = 10940

def now(): return datetime.now(timezone.utc).isoformat()
def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    with temp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2); f.flush(); os.fsync(f.fileno())
    temp.replace(path)
def config(): return json.loads(CONFIG.read_text())
def safe_name(s):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', s)[:90].strip(' .') or 'Запись'
def request(path, data=None):
    cfg = config()
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}',
        data=None if data is None else json.dumps(data, ensure_ascii=False).encode(),
        headers={'Authorization':'Bearer '+cfg['admin_token'], 'Content-Type':'application/json'})
    with urllib.request.urlopen(req, timeout=20) as r: return json.load(r)

class Engine:
    def __init__(self, registry=STATE):
        self.registry = registry; registry.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs = {p.stem:json.loads(p.read_text()) for p in registry.glob('*.json')}
    def save(self, j):
        j['updated_at']=now(); atomic(self.registry/(j['id']+'.json'),j)
        atomic(Path(j['directory'])/'manifest.json',j)
    def create(self, data):
        root=Path(data['project']).expanduser().resolve(strict=True)
        if not root.is_dir(): raise ValueError('Проект должен быть существующей папкой')
        text=data.get('text',''); url=data.get('url','')
        if bool(text)==bool(url): raise ValueError('Укажите ровно один источник: текст или URL')
        if url and not url.startswith('https://'): raise ValueError('Источник URL должен использовать HTTPS')
        if not str(data.get('voice','')).strip(): raise ValueError('Укажите голос записи (--voice)')
        speed=float(data.get('speed',1))
        if not 1<=speed<=16: raise ValueError('Ускорение должно быть от 1 до 16')
        jid=uuid.uuid4().hex
        directory=root/'outputs/elevenreader'/safe_name(data['name'])/jid[:8]
        directory.mkdir(parents=True); (directory/'parts').mkdir()
        j={'id':jid,'name':data['name'],'directory':str(directory),'text':text,'url':url,
           'source_sha256':hashlib.sha256(text.encode()).hexdigest() if text else None,
           'voice':data['voice'].strip(),'speed':speed,'status':'queued','owner':None,
           'phase':'queued','parts':[], 'created_at':now(),'error':None}
        if text: (directory/'text.txt').write_text(text,encoding='utf-8')
        self.jobs[jid]=j; self.save(j); return j
    def get(self, jid):
        if jid not in self.jobs: raise ValueError('Задание не найдено')
        return self.jobs[jid]
    def owned(self,d):
        j=self.get(d['id'])
        if not j['owner'] or j['owner']!=d.get('owner'): raise ValueError('Задание принадлежит другой вкладке')
        return j
    def claim(self, d):
        owner=d['owner']
        # A live job owns the receiver; no second tab or second queued job runs alongside it.
        live=[j for j in self.jobs.values() if j['status'] in ('running','stopping')]
        if live: return next((j for j in live if j['owner']==owner),None)
        j=next((j for j in self.jobs.values() if j['status']=='queued'),None)
        if j: j.update(status='running',owner=owner); self.save(j)
        return j
    def upload(self,d):
        j=self.owned(d)
        if j['status'] not in ('running','stopping','error'): raise ValueError('Запись закрыта')
        seq=int(d['sequence']); offset=int(d['offset']); total=int(d['total'])
        if not 1<=seq<=10000 or not 44<=total<=600_000_000 or offset<0: raise ValueError('Некорректная часть')
        raw=base64.b64decode(d['data'],validate=True)
        if not raw or len(raw)>262144 or offset+len(raw)>total: raise ValueError('Некорректный пакет')
        folder=Path(j['directory'])/'parts'
        final=folder/f'{seq:04d}.wav'; temp=folder/f'{seq:04d}.wav.partial'
        target=final if final.exists() else temp
        size=target.stat().st_size if target.exists() else 0
        if offset<size:
            with target.open('rb') as f: f.seek(offset); existing=f.read(len(raw))
            if existing!=raw: raise ValueError('Повторный пакет отличается от уже сохранённого')
        elif offset==size and not final.exists():
            with temp.open('ab') as f: f.write(raw); f.flush(); os.fsync(f.fileno())
        else: raise ValueError(f'Ожидается смещение {size}, получено {offset}')
        return {'bytes':target.stat().st_size,'sequence':seq}
    def commit(self,d):
        j=self.owned(d); seq=int(d['sequence']); folder=Path(j['directory'])/'parts'
        final=folder/f'{seq:04d}.wav'; temp=folder/f'{seq:04d}.wav.partial'
        target=final if final.exists() else temp
        if not target.exists(): raise ValueError('Часть ещё не получена')
        digest=hashlib.sha256(target.read_bytes()).hexdigest()
        if target.stat().st_size!=int(d['total']) or digest!=d['sha256']: raise ValueError('Размер или контрольная сумма не совпадают')
        with wave.open(str(target),'rb') as f:
            if f.getsampwidth()!=3 or f.getnchannels() not in (1,2): raise ValueError('Ожидается WAV PCM 24 бит')
            fmt={'rate':f.getframerate(),'channels':f.getnchannels(),'frames':f.getnframes()}
            expected=fmt['frames']*fmt['channels']*3
            if len(f.readframes(fmt['frames']))!=expected: raise ValueError('WAV обрезан')
        if not final.exists(): temp.replace(final)
        part={'sequence':seq,'path':str(final),'bytes':final.stat().st_size,'sha256':digest,
              'seconds':fmt['frames']/fmt['rate'],**fmt}
        old=next((p for p in j['parts'] if p['sequence']==seq),None)
        if old and old!=part: raise ValueError('Часть уже сохранена с другими параметрами')
        if not old: j['parts'].append(part); j['parts'].sort(key=lambda p:p['sequence'])
        self.save(j); return part
    def finish(self,d):
        j=self.owned(d)
        if j['status']=='complete': return j
        parts=j['parts']; count=int(d['count'])
        if not parts or [p['sequence'] for p in parts]!=list(range(1,count+1)):
            raise ValueError('Не все части подтверждены; завершение запрещено')
        fmt={(p['rate'],p['channels']) for p in parts}
        if len(fmt)!=1: raise ValueError('Форматы частей различаются; нужна явная конвертация')
        dest=Path(j['directory'])/(safe_name(j['name'])+'.wav'); temp=dest.with_suffix('.wav.partial')
        rate,channels=next(iter(fmt))
        if sum(p['frames']*channels*3 for p in parts)>0xFFFFFFFF-36: raise ValueError('WAV больше 4 ГБ: оставлены отдельные части')
        with wave.open(str(temp),'wb') as out:
            out.setparams((channels,3,rate,0,'NONE','not compressed'))
            for p in parts:
                with wave.open(p['path'],'rb') as source:
                    while raw:=source.readframes(65536): out.writeframesraw(raw)
        temp.replace(dest)
        j.update(status='complete',phase='complete',path=str(dest),seconds=sum(p['seconds'] for p in parts),error=None)
        self.save(j); return j
    def handle(self,path,d,role):
        with self.lock:
            if role=='admin':
                if path=='/jobs': return self.create(d)
                if path=='/status': return self.get(d['id']) if d.get('id') else list(self.jobs.values())
                if path=='/stop':
                    j=self.get(d['id']); j['status']='stopping' if j['status']=='running' else 'cancelled'; self.save(j); return j
                if path=='/probe': return {'ready':True,'version':'3.0.0','jobs':len(self.jobs)}
            else:
                if path=='/bridge/probe': return {'ready':True,'version':'3.0.1'}
                if path=='/bridge/claim': return self.claim(d)
                if path=='/bridge/upload': return self.upload(d)
                if path=='/bridge/commit': return self.commit(d)
                if path=='/bridge/finish': return self.finish(d)
                if path=='/bridge/state':
                    j=self.owned(d)
                    if j['status']!='complete':
                        j.update(phase=d.get('phase',j['phase']),error=d.get('error'))
                        if d.get('error'): j['status']='error'
                        self.save(j)
                    return j
            raise ValueError('Недопустимая команда')

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        if self.path!='/health': self.send_error(404); return
        body=b'{"ready":true,"version":"3.0.1"}'
        self.send_response(200); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store')
        self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        cfg=self.server.cfg; auth=self.headers.get('Authorization','')
        role=next((r for r in ('admin','bridge') if hmac.compare_digest(auth,'Bearer '+cfg[r+'_token'])),None)
        if self.headers.get('Host')!=f'127.0.0.1:{self.server.server_port}' or not role:
            self.send_error(403); return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=2_000_000: raise ValueError('Слишком большой запрос')
            data=json.loads(self.rfile.read(size))
            reply=self.server.engine.handle(self.path,data,role); code=200
        except (ValueError,KeyError,OSError,wave.Error) as e: reply={'error':str(e)}; code=400
        body=json.dumps(reply,ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store')
        self.end_headers(); self.wfile.write(body)

def main():
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='command',required=True)
    init=sub.add_parser('setup'); init.add_argument('--extension-dir',type=Path,default=HOME/'Downloads/ElevenReader-Recorder')
    sub.add_parser('serve'); sub.add_parser('probe')
    job=sub.add_parser('job'); job.add_argument('--project',required=True); job.add_argument('--name',required=True)
    src=job.add_mutually_exclusive_group(required=True); src.add_argument('--text-file',type=Path); src.add_argument('--url')
    job.add_argument('--voice',required=True); job.add_argument('--speed',type=float,default=1)
    status=sub.add_parser('status'); status.add_argument('id',nargs='?')
    stop=sub.add_parser('stop'); stop.add_argument('id')
    a=p.parse_args()
    if a.command=='setup':
        cfg=config() if CONFIG.exists() else {'admin_token':secrets.token_urlsafe(32),'bridge_token':secrets.token_urlsafe(32)}
        atomic(CONFIG,cfg); CONFIG.chmod(0o600)
        folder=a.extension_dir.expanduser(); folder.mkdir(parents=True,exist_ok=True)
        for f in ASSETS.iterdir():
            if f.is_file(): shutil.copy2(f,folder/f.name)
        (folder/'local-config.js').write_text('const ER_LOCAL = '+json.dumps({'endpoint':f'http://127.0.0.1:{PORT}','token':cfg['bridge_token']})+';\n')
        (folder/'local-config.js').chmod(0o600)
        print(json.dumps({'extension_directory':str(folder.resolve()),'version':json.loads((folder/'manifest.json').read_text())['version']},ensure_ascii=False)); return
    if a.command=='serve':
        s=ThreadingHTTPServer(('127.0.0.1',PORT),Handler); s.cfg=config(); s.engine=Engine()
        print(f'ElevenReader receiver: 127.0.0.1:{PORT}',flush=True); s.serve_forever(); return
    if a.command=='job':
        d={'project':a.project,'name':a.name,'voice':a.voice,'speed':a.speed}
        if a.text_file: d['text']=a.text_file.read_text(encoding='utf-8')
        else: d['url']=a.url
        result=request('/jobs',d)
    elif a.command=='probe': result=request('/probe',{})
    elif a.command=='status': result=request('/status',{'id':a.id})
    else: result=request('/stop',{'id':a.id})
    # Keep the potentially long source text out of terminal status output.
    if isinstance(result,list): result=[{k:v for k,v in j.items() if k!='text'} for j in result]
    elif isinstance(result,dict): result={k:v for k,v in result.items() if k!='text'}
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__': main()
