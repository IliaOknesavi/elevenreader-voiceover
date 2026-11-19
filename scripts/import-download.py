#!/usr/bin/env python3
"""Validate a native Reader download and save its PCM in this project's folder."""
from pathlib import Path
import argparse,hashlib,json,re,shutil,tempfile,wave,zipfile

p=argparse.ArgumentParser()
p.add_argument('archive',type=Path)
p.add_argument('--project',required=True,type=Path)
p.add_argument('--name',required=True)
p.add_argument('--voice',required=True)
p.add_argument('--source',required=True)
p.add_argument('--id',required=True)
p.add_argument('--allow-partial',action='store_true')
a=p.parse_args()
with zipfile.ZipFile(a.archive) as z:
    m=json.loads(z.read('manifest.json'))
    if m.get('format')!='elevenreader-download-v1':raise ValueError('Неизвестный формат записи')
    for key,expected in [('id',a.id),('name',a.name),('voice',a.voice),('source_url',a.source)]:
        if m.get(key)!=expected:raise ValueError(f'Не совпадает {key}')
    if not m.get('complete_reading') and not a.allow_partial:raise ValueError('Чтение не завершено')
    if not re.fullmatch(r'[a-f0-9]{32}',a.id):raise ValueError('Некорректный ID')
    parts=m.get('parts',[])
    if not parts or len(parts)>10000:raise ValueError('Некорректное количество частей')
    expected_files={'manifest.json'}|{f'parts/{i:04d}.wav' for i in range(1,len(parts)+1)}
    if set(z.namelist())!=expected_files or len(z.namelist())!=len(expected_files):raise ValueError('Лишние или повторные файлы ZIP')
    slug=re.sub(r'[/\\\x00-\x1f]','_',a.name).strip()[:160]
    target=a.project.resolve()/'outputs/elevenreader'/slug/a.id[:8]
    if target.exists():raise ValueError(f'Папка уже существует: {target}')
    target.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='reader-import-',dir=target.parent))
    try:
        (stage/'parts').mkdir();params=None
        combined=stage/(slug+'.wav')
        with wave.open(str(combined),'wb') as out:
            for i,part in enumerate(parts,1):
                filename=f'parts/{i:04d}.wav'
                if part.get('sequence')!=i or part.get('filename')!=filename:raise ValueError('Нарушен порядок частей')
                raw=z.read(filename)
                if len(raw)!=part['bytes'] or hashlib.sha256(raw).hexdigest()!=part['sha256']:raise ValueError(f'Повреждена часть {i}')
                path=stage/filename;path.write_bytes(raw)
                with wave.open(str(path),'rb') as src:
                    fmt=(src.getnchannels(),src.getsampwidth(),src.getframerate())
                    if src.getcomptype()!='NONE' or fmt[1]!=3:raise ValueError('Ожидался PCM WAV 24 бит')
                    if params is None:
                        params=fmt;out.setnchannels(fmt[0]);out.setsampwidth(fmt[1]);out.setframerate(fmt[2])
                    if fmt!=params:raise ValueError('Разные форматы PCM')
                    seconds=src.getnframes()/src.getframerate()
                    if abs(seconds-part['seconds'])>1/src.getframerate():raise ValueError('Не совпадает длительность')
                    frames=src.readframes(src.getnframes())
                    if len(frames)!=src.getnframes()*fmt[0]*fmt[1]:raise ValueError('Обрезанный PCM')
                    out.writeframes(frames)
                part['path']=str(target/filename)
        m.update(status='complete' if m['complete_reading'] else 'cancelled',path=str(target/combined.name),
            transport='native-download',archive_path=str(a.archive.resolve()))
        (stage/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2))
        stage.rename(target)
    except BaseException:
        shutil.rmtree(stage);raise
print(json.dumps({'folder':str(target),'path':m['path'],'id':m['id'],'status':m['status'],
    'seconds':sum(x['seconds'] for x in parts)},ensure_ascii=False))
