(() => {
    'use strict';
    if (window.top!==window) return;
    const rpcPending=new Map();
    let active=null, working=false, polling=false, uploads=Promise.resolve(), offlineJob=null;
    const sleep=ms=>new Promise(r=>setTimeout(r,ms));
    let audibilityWrites=Promise.resolve();
    function syncAudibility(audible,request) {
        // Serialize quick checkbox changes so a stale 'unmute' cannot win.
        audibilityWrites=audibilityWrites.catch(()=>{}).then(async()=>{
            try {
                const r=await chrome.runtime.sendMessage({kind:'tab-audibility',audible:!!audible});
                if (!r?.ok) throw Error(r?.error || 'Браузер не подтвердил управление звуком');
                window.postMessage({source:'er-bridge-v3',kind:'audibility-state',request,muted:r.data.muted},location.origin);
            } catch(error) {
                window.postMessage({source:'er-bridge-v3',kind:'audibility-state',request,error:error.message},location.origin);
            }
        });
    }

    async function background(message) {
        if(offlineJob){
            if(message.kind==='state'){offlineJob.phase=message.phase;return {status:'running',phase:message.phase};}
            throw Error('Недопустимая команда для штатного скачивания');
        }
        const r=await chrome.runtime.sendMessage(message);
        if (!r?.ok) throw Error(r?.error || 'Расширение не ответило');
        return r.data;
    }
    function command(action,extra={}) {
        const request=crypto.randomUUID();
        return new Promise((resolve,reject)=>{
            const timer=setTimeout(()=>{rpcPending.delete(request);reject(Error('Рекордер не ответил на '+action));},action==='prepare-download'?120000:5000);
            rpcPending.set(request,{resolve,reject,timer});
            window.postMessage({source:'er-bridge-v3',kind:'command',request,action,...extra},location.origin);
        });
    }
    async function upload(m) {
        if (m.id!==active?.id) throw Error('Часть не принадлежит текущему заданию');
        const data=new Uint8Array(m.buffer);
        if (data.length!==m.total || data.length>600000000) throw Error('Некорректный размер WAV');
        for (let offset=0;offset<data.length;offset+=262144) {
            const bytes=data.subarray(offset,offset+262144);
            let binary=''; for (let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
            await background({kind:'upload',id:m.id,sequence:m.sequence,offset,total:m.total,data:btoa(binary)});
        }
        const hash=await crypto.subtle.digest('SHA-256',m.buffer);
        const sha256=Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
        return background({kind:'commit',id:m.id,sequence:m.sequence,total:m.total,sha256});
    }
    window.addEventListener('message',event=>{
        if (event.source!==window || event.origin!==location.origin || event.data?.source!=='er-main-v3') return;
        const m=event.data;
        if (m.kind==='audibility') { syncAudibility(m.audible,m.request); }
        else if (m.kind==='command-result') {
            const pending=rpcPending.get(m.request); if (!pending) return;
            clearTimeout(pending.timer); rpcPending.delete(m.request);
            m.ok ? pending.resolve() : pending.reject(Error(m.error));
        } else if (m.kind==='part') {
            uploads=uploads.then(()=>upload(m)).then(part=>{
                window.postMessage({source:'er-bridge-v3',kind:'receipt',id:m.id,sequence:m.sequence,ok:true,path:part.path},location.origin);
            }).catch(error=>{
                window.postMessage({source:'er-bridge-v3',kind:'receipt',id:m.id,sequence:m.sequence,ok:false,error:error.message},location.origin);
            });
        }
    });
    const visible=e=>e && e.getClientRects().length>0 && getComputedStyle(e).visibility!=='hidden';
    const buttons=()=>Array.from(document.querySelectorAll('button')).filter(e=>visible(e)&&!e.closest('[data-testid="er-recorder"]'));
    const label=e=>(e.getAttribute('aria-label') || e.textContent).trim();
    const button=name=>buttons().find(e=>label(e)===name);
    function click(name) { const b=button(name); if (!b || b.disabled) throw Error('Не найден доступный элемент: '+name); b.click(); }
    async function waitFor(fn,ms=30000,what='') {
        const end=Date.now()+ms;
        while (Date.now()<end) { const value=fn(); if (value) return value; await sleep(250); }
        throw Error('Reader не перешёл в ожидаемое состояние'+(what?': '+what:''));
    }
    async function state(phase,error=null) {
        return background({kind:'state',id:active.id,phase,error});
    }
    function pause() { button('Pause')?.click(); }
    async function setNormalSpeed() {
        if (button('1x') || button('1×')) return;
        const speed=buttons().find(b=>/^\d+(\.\d+)?[x×]$/.test(label(b)));
        if (!speed) throw Error('Не найдена скорость Reader');
        speed.click(); await sleep(300);
        // С октября 2026 скорость задаётся ползунком «Playback rate», а не меню
        const range=document.querySelector('input[aria-label="Playback rate"]');
        if (range) {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(range,'1');
            range.dispatchEvent(new Event('input',{bubbles:true})); range.dispatchEvent(new Event('change',{bubbles:true}));
            await waitFor(()=>button('1x') || button('1×'));
            document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); return;
        }
        const option=Array.from(document.querySelectorAll('[role="menuitem"],[role="radio"],button')).find(e=>visible(e)&&/^(1x|1×|1\.0x)$/.test(label(e)));
        if (!option) throw Error('Выберите скорость сайта 1×');
        option.click(); await waitFor(()=>button('1x') || button('1×'));
    }
    async function importDocument(j) {
        const direct=j.url?.startsWith('https://elevenreader.io/reader/library/');
        if (direct) {
            if (location.href!==j.url) { await state('navigating'); location.href=j.url; return false; }
            return true;
        }
        if (location.pathname!=='/reader/library') { await state('navigating'); location.href='https://elevenreader.io/reader/library'; return false; }
        await state('importing'); pause();
        const previousTitles=new Set(Array.from(document.querySelectorAll('h3'),e=>e.textContent));
        click('Open Sidebar'); await waitFor(()=>button('Upload your content')); click('Upload your content');
        const area=await waitFor(()=>Array.from(document.querySelectorAll('textarea')).find(e=>visible(e)&&(e.getAttribute('placeholder')||'').startsWith('Paste text or a URL')));
        const content=j.text || j.url;
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(area,content);
        area.dispatchEvent(new Event('input',{bubbles:true})); area.dispatchEvent(new Event('change',{bubbles:true}));
        // Кнопка импорта: раньше «Import», с октября 2026 «Upload» в диалоге
        const submit=()=>{const d=area.closest('[role="dialog"]')||document; return Array.from(d.querySelectorAll('button')).find(b=>visible(b)&&['Import','Upload'].includes(label(b)));};
        await waitFor(()=>submit()&&!submit().disabled); submit().click(); await sleep(500);
        button('Close')?.click();
        // The newly imported card is at the top. Verify its text prefix before opening it.
        const prefix=content.slice(0,30).replace(/\s+/g,' ');
        const heading=await waitFor(()=>Array.from(document.querySelectorAll('h3')).find(e=>visible(e)&&(j.text ? e.textContent.replace(/\s+/g,' ').startsWith(prefix) : !previousTitles.has(e.textContent))),120000);
        let card=heading.parentElement;
        while (card && !Array.from(card.querySelectorAll('button')).some(b=>label(b)==='Play')) card=card.parentElement;
        if (!card) throw Error('Не найдена карточка импортированного текста');
        await waitFor(()=>Array.from(card.querySelectorAll('button')).find(b=>label(b)==='Play'&&!b.disabled),120000);
        // The site may autoplay as it opens a card. Arm first so the first sentence is captured.
        await command('configure',{job:j,sequence:j.parts.length,savedSeconds:j.parts.reduce((n,p)=>n+p.seconds,0)});
        heading.click(); await waitFor(()=>location.pathname.startsWith('/reader/library/u:'),30000);
        await state('ready'); return true;
    }
    async function run(j) {
        active=j; working=true;
        try {
            if (!['queued','navigating','ready'].includes(j.phase)) throw Error('Вкладка была перезагружена во время записи; автоматический повтор запрещён');
            if (!await importDocument(j)) return;
            const actual=await waitFor(()=>{
                // Reader 11.2026: кнопка голоса «Voice: Имя» (aria-label), раньше текст «Read by Имя»
                const v=buttons().find(b=>(b.getAttribute('aria-label')||'').startsWith('Voice:'));
                if (v) return v.getAttribute('aria-label').replace(/^Voice:\s*/,'').trim() || null;
                const b=buttons().find(b=>label(b).startsWith('Read by'));
                const name=b?.textContent.replace(/^Read by\s*/,'').trim();
                return name || null;
            },60000);
            if (actual!==j.voice.trim()) throw Error('Нужен голос «'+j.voice+'», выбран «'+actual+'»');
            if (j.text) {
                const content=document.body.innerText.replace(/\s+/g,' ');
                const first=j.text.slice(0,150).replace(/\s+/g,' '),last=j.text.slice(-150).replace(/\s+/g,' ').trim();
                if (!content.includes(first)||!content.includes(last)) throw Error('Текст открытого документа не совпадает с заданием');
            }
            const panel=await waitFor(()=>document.querySelector('[data-testid="er-recorder"][data-version="3.0.0"]'));
            await command('mute-output');
            await waitFor(()=>panel.dataset.tabMuted==='true'||panel.dataset.tabMuteError,10000);
            if (panel.dataset.tabMuted!=='true') throw Error('Запуск отменён: отключение звука вкладки не подтверждено. '+(panel.dataset.tabMuteError||''));
            if (panel.dataset.jobId!==j.id) {
                // Пока аудио грузится, позиция показывает 00:00, а после загрузки сайт восстанавливает сохранённую и может сам запустить чтение
                await waitFor(()=>button('Pause')||button('Play'),60000,'аудио не загрузилось');
                pause(); await setNormalSpeed();
                if (!document.querySelector('[role="slider"][aria-label="Progress"]')) throw Error('Не найдено управление позицией Reader');
                await waitFor(()=>{
                    const current=document.querySelector('[role="slider"][aria-label="Progress"]');
                    if (!current) return false;
                    if (Number(current.getAttribute('aria-valuenow'))<=14) return true;
                    pause(); current.focus(); current.dispatchEvent(new KeyboardEvent('keydown',{key:'Home',code:'Home',keyCode:36,bubbles:true}));
                    current.dispatchEvent(new KeyboardEvent('keyup',{key:'Home',code:'Home',keyCode:36,bubbles:true}));
                    return false;
                },30000,'позиция не вернулась в начало');
                await command('configure',{job:j,sequence:j.parts.length,savedSeconds:j.parts.reduce((n,p)=>n+p.seconds,0)});
            } else if (!(button('1x')||button('1×'))) throw Error('Скорость Reader должна быть 1×');
            if (!button('Pause')) click('Play');
            await state('playing');
            let heard=false; const startedAt=Date.now();
            while (true) {
                await sleep(2000);
                const st=await state('playing');
                heard ||= Number(panel.dataset.bufferedSeconds)>0 || Number(panel.dataset.sequence)>0;
                if (panel.dataset.saveError) throw Error(panel.dataset.saveError);
                if(j.transport==='download' && panel.dataset.armed!=='true')throw Error('Чтение остановлено до конца; сохраните частичную запись отдельно');
                if (!heard && Date.now()-startedAt>90000) throw Error('Reader не начал выдавать звук. Проверьте загрузку и нажмите Play в обычном интерфейсе; запись остановлена.');
                if (st.status==='stopping') { pause(); break; }
                const ended=heard && button('Play') && /-\s*00\s*:\s*00/.test(document.body.innerText);
                if (ended && Number(panel.dataset.activeSources)===0) break;
            }
            pause(); await command('stop'); await state('saving');
            if(j.transport==='download'){
                await command('prepare-download',{completeReading:true});
                panel.dataset.controllerStatus='ready-download';
                return;
            }
            await waitFor(()=>Number(panel.dataset.pendingParts)===0 && !panel.dataset.saveError,120000);
            await uploads;
            // A cancelled partial reading is saved but never advertised as the full document.
            const st=await state('saving');
            if (st.status==='stopping') { await state('stopped','Чтение остановлено пользователем; сохранены отдельные части'); return; }
            const finished=await background({kind:'finish',id:j.id,count:Number(panel.dataset.sequence)});
            await command('completed',{path:finished.path});
        } catch(error) {
            pause(); try { await command('stop'); } catch (_) {}
            try { await state('error',error.message); } catch (_) {}
            const panel=document.querySelector('[data-testid="er-recorder"]');
            if (panel) panel.dataset.controllerError=error.message;
        } finally { working=false; }
    }
    async function poll() {
        if (polling || working || !location.pathname.startsWith('/reader/')) return;
        polling=true;
        const panel=document.querySelector('[data-testid="er-recorder"]');
        if(panel) panel.dataset.controllerBuild='2026-10-13-tab-mute-v5';
        if(!document.querySelector('[data-testid="er-use-receiver"]')?.checked){polling=false;return;}
        try { const j=await background({kind:'claim'}); if (j) await run(j); }
        catch (error) { const panel=document.querySelector('[data-testid="er-recorder"]'); if(panel) panel.dataset.bridgeError=error.message; }
        finally { polling=false; }
    }
    async function offlineUI(){
        const panel=await waitFor(()=>document.querySelector('[data-testid="er-recorder"]'),60000);
        panel.dataset.controllerBuild='2026-10-13-tab-mute-v5';
        const body=panel.querySelector('#er-downloader-controls');
        const form=document.createElement('form');form.dataset.testid='er-download-form';
        form.style.cssText='border-bottom:1px solid #56617a;padding-bottom:12px;margin-top:12px';
        function input(title,key,value){
            const label=document.createElement('label');label.textContent=title;label.style.cssText='display:block;margin-top:6px';
            const field=document.createElement('input');field.value=value;field.required=true;field.dataset.testid=key;
            field.style.cssText='display:block;width:100%;box-sizing:border-box;background:#26314a;color:white;border:1px solid #56617a;padding:6px';
            label.append(field);form.append(label);return field;
        }
        const name=input('Название записи','er-job-name','');
        const id=input('ID записи','er-job-id',crypto.randomUUID().replaceAll('-',''));
        const voice=input('Голос записи','er-job-voice','');
        const start=document.createElement('button');start.type='submit';start.textContent='Записать этот документ';
        start.dataset.testid='er-start-download';start.style.cssText='margin-top:10px;padding:8px;background:#927de5;color:white;border:0;border-radius:6px';form.append(start);
        const status=document.createElement('div');status.dataset.testid='er-job-status';status.style.fontSize='12px';form.append(status);
        form.onsubmit=async event=>{
            event.preventDefault();
            try{
                if(working)throw Error('Запись уже идёт');
                if(!location.pathname.startsWith('/reader/library/u:'))throw Error('Откройте документ Reader');
                if(!/^[a-f0-9]{32}$/.test(id.value.trim()))throw Error('ID должен содержать 32 шестнадцатеричных символа');
                if(Number(panel.dataset.pendingParts)>0)throw Error('Сначала подтвердите скачивание предыдущей записи');
                const progress=document.querySelector('[role="slider"][aria-label="Progress"]');
                if(!progress || Number(progress.getAttribute('aria-valuenow'))>0)throw Error('Перемотайте документ в начало штатным ползунком');
                const job={id:id.value.trim(),name:name.value.trim(),voice:voice.value.trim(),url:location.href,
                    speed:Number(panel.dataset.speed)||4,parts:[],phase:'ready',transport:'download'};
                delete panel.dataset.controllerError;delete panel.dataset.downloadAttempted;
                offlineJob=job;status.textContent='Записывается через штатное скачивание';
                await run(job);
                status.textContent=panel.dataset.controllerError||'Чтение закончено. WAV-пакет готов к скачиванию.';
                id.value=crypto.randomUUID().replaceAll('-','');
            }catch(error){status.textContent=error.message;}
        };
        const label=document.createElement('label');label.style.cssText='display:block;font-size:11px;margin-top:8px';
        const use=document.createElement('input');use.type='checkbox';use.dataset.testid='er-use-receiver';use.checked=true;
        label.append(use,document.createTextNode(' Использовать локальный приёмник вместо скачивания'));form.append(label);
        body.prepend(form);
    }
    syncAudibility(false,0);
    offlineUI().catch(()=>{});
    setInterval(poll,2000);
})();
