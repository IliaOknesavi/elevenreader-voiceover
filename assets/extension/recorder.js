// ElevenReader Recorder: captures the Web Audio output of this ElevenReader tab only
// (no microphone, no desktop capture) and keeps the original PCM buffers.

(function () {
    'use strict';
    // Capture the rendered Web Audio graph, not prefetched network audio.
    // No microphone or desktop capture. PCM travels through the isolated extension bridge.
    const originalConnect = AudioNode.prototype.connect;
    const originalDisconnect = AudioNode.prototype.disconnect;
    const contexts = new WeakMap();
    const graphs = new Set();
    const stores = new Set();
    let armed = false;
    let audible = false;
    let tabMuted=null, tabMuteError='', audibilityRequest=0;
    const mediaElements=new Set();
    const mediaPrototype=typeof HTMLMediaElement==='undefined'?null:HTMLMediaElement.prototype;
    const mutedDescriptor=mediaPrototype&&Object.getOwnPropertyDescriptor(mediaPrototype,'muted');
    const originalMediaPlay=mediaPrototype?.play;
    function muteMedia(element) {
        if (!mutedDescriptor?.set) return;
        if (!mediaElements.has(element)) {
            mediaElements.add(element);
            element.addEventListener('volumechange',()=>{if(!audible&&!element.muted)mutedDescriptor.set.call(element,true);});
        }
        mutedDescriptor.set.call(element,!audible);
    }
    if (mutedDescriptor?.configurable) {
        Object.defineProperty(mediaPrototype,'muted',{...mutedDescriptor,
            set(value){mutedDescriptor.set.call(this,audible?!!value:true);}});
    }
    if (originalMediaPlay) mediaPrototype.play=function(...args){muteMedia(this);return originalMediaPlay.apply(this,args);};
    function muteExistingMedia() {
        for(const element of document.querySelectorAll?.('audio,video')||[])muteMedia(element);
    }
    if(typeof MutationObserver!=='undefined')new MutationObserver(muteExistingMedia).observe(document,{childList:true,subtree:true});

    let fast = false;
    let speed = Math.min(16, Math.max(1, Number(sessionValue('er-local-speed')) || 4));
    let collapsed = readSetting('er-local-panel-collapsed', false);
    const activeFastSources = new Set();
    let downloads = 0;
    let savedSeconds = 0;
    let lastFilename = '';
    let notice = '';
    let ui;
    let job = null, sequence = 0, archiveURL = null, archivePreparing = false, completeReading = false;
    const pendingParts = new Map();
    let saveError = '';
    // Retry the same retained Blob. A receipt, not an attempted send, releases it.
    setInterval(()=>{
        for(const part of pendingParts.values())if(!part.sending)transmit(part);
    },10000);
    function transmit(part) {
        if (job?.transport==='download') { updateUI(); return; }
        part.sending = true;
        part.blob.arrayBuffer().then(buffer => window.postMessage({source:'er-main-v3',kind:'part',
            id:job.id,sequence:part.sequence,total:part.blob.size,buffer},location.origin,[buffer])).catch(error=>{
                part.sending=false; saveError=error.message; notice='Не сохранено: '+error.message; updateUI();
            });
    }
    window.addEventListener('message', async event => {
        if (event.source !== window || event.origin !== location.origin) return;
        const m=event.data;
        if (m?.source!=='er-bridge-v3') return;
        if(m.kind==='audibility-state') {
            if(m.request!==audibilityRequest)return;
            tabMuted=typeof m.muted==='boolean'?m.muted:null;
            tabMuteError=m.error||'';
            updateUI();return;
        }
        if (m.kind==='receipt' && m.id===job?.id) {
            const part=pendingParts.get(m.sequence);
            if (!part) return;
            part.sending=false;
            if (m.ok) {
                pendingParts.delete(m.sequence); downloads++; savedSeconds+=part.seconds;
                lastFilename=m.path; notice='Подтверждено на диске: '+m.path; saveError='';
            } else { saveError=m.error; notice='Не сохранено: '+m.error+'. Часть остаётся в памяти.'; }
            updateUI(); return;
        }
        if (m.kind==='command') {
            try {
                if (m.action==='configure') {
                    if (armed || activeFastSources.size || pendingParts.size || [...stores].some(s=>s.frames))
                        throw Error('Сначала остановите и сохраните предыдущую запись');
                    job=m.job; completeReading=false; if(archiveURL)URL.revokeObjectURL(archiveURL);archiveURL=null; sequence=m.sequence || 0; downloads=sequence;
                    savedSeconds=m.savedSeconds || 0; saveError=''; notice='Проект: '+job.name;
                    fast=true; speed=job.speed; setAudible(false); setArmed(true);
                } else if (m.action==='completed') { job.completed=true; notice='Готово на диске: '+m.path; updateUI(); }
                else if (m.action==='mute-output') { setAudible(false); updateUI(); }
                else if (m.action==='stop') setArmed(false);
                else if (m.action==='prepare-download') { completeReading=!!m.completeReading; await prepareArchive(); }
                else if (m.action==='flush') saveAll();
                else if (m.action==='retry') for (const part of pendingParts.values()) if (!part.sending) transmit(part);
                else throw Error('Неизвестная команда');
                window.postMessage({source:'er-main-v3',kind:'command-result',request:m.request,ok:true},location.origin);
            } catch(error) {
                window.postMessage({source:'er-main-v3',kind:'command-result',request:m.request,ok:false,error:error.message},location.origin);
            }
        }
    });
    const IDLE_MS = 4000;
    const MAX_SECONDS = 600;

    function readSetting(key, fallback) {
        try { const v = sessionStorage.getItem(key); return v === null ? fallback : v === 'true'; }
        catch (_) { return fallback; }
    }
    function sessionValue(key) {
        try { return sessionStorage.getItem(key); } catch (_) { return null; }
    }
    function saveSetting(key, value) {
        try { sessionStorage.setItem(key, String(value)); } catch (_) {}
    }
    function makeStore(rate, channels) {
        const store = {rate, channels, chunks: [], frames: 0, pending: [], pendingFrames: 0, lastSignal: 0};
        stores.add(store);
        return store;
    }
    function reset(store) {
        store.chunks = []; store.frames = 0;
        store.pending = []; store.pendingFrames = 0; store.lastSignal = 0;
    }
    function encode(buffer, channels) {
        const length = buffer.length;
        const bytes = new Uint8Array(length * channels * 3);
        const tracks = Array.from({length: channels}, (_, c) => buffer.getChannelData(Math.min(c, buffer.numberOfChannels - 1)));
        let index = 0, peak = 0;
        for (let i = 0; i < length; i++) {
            for (let c = 0; c < channels; c++) {
                const value = Math.max(-1, Math.min(1, tracks[c][i]));
                peak = Math.max(peak, Math.abs(value));
                const pcm = Math.round(value < 0 ? value * 8388608 : value * 8388607);
                bytes[index++] = pcm & 255;
                bytes[index++] = (pcm >> 8) & 255;
                bytes[index++] = (pcm >> 16) & 255;
            }
        }
        return {bytes, frames: length, peak};
    }
    function capture(store, input) {
        if (!armed || (fast && speed > 1)) return;
        const chunk = encode(input, store.channels);
        // Silence is held separately: preserve pauses within speech, omit an idle tail.
        if (chunk.peak > 0.000001) {
            if (store.frames) {
                store.chunks.push(...store.pending.map(c => c.bytes));
                store.frames += store.pendingFrames;
            }
            store.pending = []; store.pendingFrames = 0;
            store.chunks.push(chunk.bytes); store.frames += chunk.frames;
            store.lastSignal = performance.now();
            if (store.frames / store.rate >= MAX_SECONDS) save(store);
        } else if (store.frames) {
            store.pending.push(chunk); store.pendingFrames += chunk.frames;
            if (store.pendingFrames / store.rate >= IDLE_MS / 1000) save(store);
        }
    }
    function graphFor(context) {
        let graph = contexts.get(context);
        if (graph) return graph;
        // Stereo bus keeps both channels. Mono material remains dual mono in the WAV.
        const bus = context.createGain();
        bus.channelCount = 2;
        bus.channelCountMode = 'explicit';
        const monitor = context.createGain();
        monitor.gain.value = audible ? 1 : 0;
        const processor = context.createScriptProcessor(4096, 2, 2);
        const silent = context.createGain();
        silent.gain.value = 0;
        const store = makeStore(context.sampleRate, 2);
        processor.onaudioprocess = event => capture(store, event.inputBuffer);
        originalConnect.call(bus, monitor);
        originalConnect.call(monitor, context.destination);
        originalConnect.call(bus, processor);
        originalConnect.call(processor, silent);
        originalConnect.call(silent, context.destination);
        const fastStore = makeStore(context.sampleRate, 2);
        graph = {context, bus, monitor, processor, silent, store, fastStore};
        contexts.set(context, graph); graphs.add(graph);
        return graph;
    }
    AudioNode.prototype.connect = function (destination, ...args) {
        if (destination === this.context.destination) {
            try {
                const graph = graphFor(this.context);
                originalConnect.call(this, graph.bus, ...args);
                return destination;
            } catch (error) {
                notice = 'Захват не подключён: ' + error.message;
                // Never reconnect directly to the speakers while monitoring is off.
                if(!audible)throw error;
            }
        }
        return originalConnect.call(this, destination, ...args);
    };
    AudioNode.prototype.disconnect = function (...args) {
        const graph = contexts.get(this.context);
        if (graph && args[0] === this.context.destination) args[0] = graph.bus;
        return originalDisconnect.apply(this, args);
    };
    const originalStart = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args) {
        // Save original PCM before changing playback speed; recording the accelerated
        // graph and slowing it down later would lose information.
        const accelerated = armed && fast && speed > 1 && this.buffer && !this.loop;
        const originalRate = this.playbackRate.value;
        if (accelerated) this.playbackRate.value = speed;
        const result = originalStart.apply(this, args);
        if (accelerated) {
            const graph = contexts.get(this.context);
            if (graph) {
                const buffer = this.buffer;
                const offset = Math.max(0, Number(args[1]) || 0);
                const duration = args[2] === undefined ? buffer.duration - offset : Math.max(0, Number(args[2]));
                const start = Math.min(buffer.length, Math.floor(offset * buffer.sampleRate));
                const end = Math.min(buffer.length, start + Math.floor(duration * buffer.sampleRate));
                if (end > start) {
                    const slice = {length: end - start, numberOfChannels: buffer.numberOfChannels,
                        getChannelData: c => buffer.getChannelData(c).subarray(start, end)};
                    const store = graph.fastStore;
                    if (store.frames && store.rate !== buffer.sampleRate) save(store);
                    store.rate = buffer.sampleRate;
                    const chunk = encode(slice, store.channels);
                    store.chunks.push(chunk.bytes); store.frames += chunk.frames;
                    store.lastSignal = performance.now();
                    if (store.frames / store.rate >= MAX_SECONDS) save(store);
                }
                const entry = {source: this, rate: originalRate};
                activeFastSources.add(entry);
                this.addEventListener('ended', () => activeFastSources.delete(entry), {once:true});
            } else {
                this.playbackRate.value = originalRate;
                notice = `${speed}× не подключён: аудиобуфер не связан с выходом страницы`;
            }
        }
        return result;
    };
    function restoreSpeed() {
        for (const entry of activeFastSources) entry.source.playbackRate.value = entry.rate;
        activeFastSources.clear();
    }
    function wavHeader(store) {
        const size = store.frames * store.channels * 3;
        const bytes = new ArrayBuffer(44), view = new DataView(bytes);
        const str = (offset, text) => { for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i)); };
        str(0, 'RIFF'); view.setUint32(4, size + 36, true); str(8, 'WAVE'); str(12, 'fmt ');
        view.setUint32(16, 16, true); view.setUint16(20, 1, true);
        view.setUint16(22, store.channels, true); view.setUint32(24, store.rate, true);
        view.setUint32(28, store.rate * store.channels * 3, true);
        view.setUint16(32, store.channels * 3, true); view.setUint16(34, 24, true);
        str(36, 'data'); view.setUint32(40, size, true);
        return bytes;
    }
    function save(store) {
        if (!store.frames) return;
        const seconds = store.frames / store.rate;
        const blob = new Blob([wavHeader(store), ...store.chunks], {type: 'audio/wav'});
        if (!job) { notice='Сначала создайте задание через локальный приёмник'; updateUI(); return; }
        const part={sequence:++sequence,blob,seconds,sending:false};
        // Ownership transfers to the pending queue, never to an unconfirmed download.
        pendingParts.set(part.sequence,part); reset(store); transmit(part);
        notice='Передаётся на диск: часть '+part.sequence;
        updateUI();
    }
    async function prepareArchive() {
        if(job?.transport!=='download')throw Error('Это задание использует приёмник');
        if(armed || activeFastSources.size)throw Error('Сначала дождитесь остановки чтения');
        if(archivePreparing)return;
        saveAll();
        if(!pendingParts.size)throw Error('Нет записанного аудио');
        archivePreparing=true;notice='Собирается WAV-пакет с контрольными суммами';updateUI();
        try {
            const result=await ERArchive.recording(job,[...pendingParts.values()],completeReading);
            if(archiveURL)URL.revokeObjectURL(archiveURL);
            archiveURL=URL.createObjectURL(result.blob);
            ui.exportLink.href=archiveURL;ui.exportLink.download='ERREC-'+job.id+'.zip';
            ui.exportLink.hidden=false;
            ui.panel.dataset.archiveId=job.id;
            ui.panel.dataset.readingComplete=String(completeReading);
            notice=completeReading?'Чтение завершено. Скачайте WAV-пакет.':'Частичная запись. Пакет не является полной озвучкой.';
        } finally {archivePreparing=false;updateUI();}
    }
    function confirmDownload() {
        if(!archiveURL || !ui.panel.dataset.downloadAttempted)throw Error('Сначала скачайте и проверьте файл');
        for(const part of pendingParts.values()){downloads++;savedSeconds+=part.seconds;}
        pendingParts.clear();job.completed=completeReading;
        lastFilename=ui.exportLink.download;notice='Файл проверен на диске';saveError='';
        URL.revokeObjectURL(archiveURL);archiveURL=null;ui.exportLink.hidden=true;ui.confirm.hidden=true;
        updateUI();
    }
    function saveAll() { for (const store of stores) save(store); }
    function setArmed(value) {
        if (!value) { saveAll(); restoreSpeed(); }
        armed = value; saveSetting('er-local-autorecord', value);
        if (value && !job) { armed=false; notice='Нет задания: укажите проект и имя через reader.py job'; }
        else if (value) notice = '';
        updateUI();
    }
    function setSpeed(value) {
        const next = Number(String(value).replace(',', '.'));
        if (!Number.isFinite(next) || next < 1 || next > 16) {
            notice = 'Укажи число от 1 до 16'; updateUI(); return;
        }
        if (next === speed) return;
        if (activeFastSources.size) {
            notice = 'Перед изменением ускорения поставь Reader на паузу'; updateUI(); return;
        }
        saveAll(); speed = next; saveSetting('er-local-speed', speed);
        notice = `Ускорение ${speed}× применится при следующем Play`;
        updateUI();
    }
    function setAudible(value) {
        audible = !!value; saveSetting('er-local-audible', audible);
        tabMuted=null;tabMuteError='';
        window.postMessage({source:'er-main-v3',kind:'audibility',audible,request:++audibilityRequest},location.origin);
        for(const element of mediaElements)muteMedia(element);
        for (const graph of graphs) {
            if (graph.context.state !== 'closed') graph.monitor.gain.setValueAtTime(audible ? 1 : 0, graph.context.currentTime);
        }
    }
    function updateUI() {
        if (!ui) return;
        const seconds = [...stores].reduce((sum, store) => sum + store.frames / store.rate, 0);
        ui.status.textContent = job?.completed ? 'Запись сохранена в папке проекта' : !armed ? 'Запись выключена' : seconds > 0 ? `${fast && speed > 1 ? `Исходное аудио ${speed}×` : 'Записывается'}: ${seconds.toFixed(1)} с` : 'Готово — нажми Play в Reader';
        ui.detail.textContent = tabMuteError ? 'Отключение выхода вкладки не подтверждено: '+tabMuteError : notice || (graphs.size ? 'Захват подключён только к звуку этой страницы' : 'Ожидание аудиоплеера');
        ui.heading.textContent = collapsed ? `${armed ? '●' : '○'} Запись · ${fast ? speed : 1}×` : 'Запись проекта · v3.1.1';
        ui.heading.title = ui.status.textContent;
        ui.record.checked = armed; ui.fast.checked = fast; ui.audible.checked = audible;
        if (document.activeElement !== ui.speed) ui.speed.value = String(speed);
        ui.summary.textContent = job?.transport==='download' ? `В памяти: ${pendingParts.size} частей · ${[...pendingParts.values()].reduce((n,p)=>n+p.seconds,0).toFixed(1)} с; на диске подтверждено: ${downloads}` : `На диске: ${downloads} частей · ${savedSeconds.toFixed(1)} с · ожидают: ${pendingParts.size}`;
        ui.lastFile.textContent = lastFilename ? `Последний файл: ${lastFilename}` : '';
        Object.assign(ui.panel.dataset, {version:'3.0.0', armed:String(armed), fast:String(fast),
            speed:String(speed), audible:String(audible), tabMuted:tabMuted===null?'pending':String(tabMuted),
            tabMuteError, muteBuild:'2026-10-13-tab-mute-v5',
            monitorGainMax:String(Math.max(0,...[...graphs].filter(g=>g.context.state!=='closed').map(g=>g.monitor.gain.value))),
            mediaElements:String(mediaElements.size),bufferedSeconds:seconds.toFixed(3),
            downloads:String(downloads), savedSeconds:savedSeconds.toFixed(3), lastFilename,
            activeSources:String(activeFastSources.size), jobId:job?.id || '', sequence:String(sequence),
            pendingParts:String(pendingParts.size), completed:String(!!job?.completed), transport:job?.transport || '', saveError, projectName:job?.name || ''});
    }
    function createUI() {
        if (document.getElementById('er-downloader-panel')) return;
        const panel = document.createElement('section');
        panel.id = 'er-downloader-panel';
        panel.setAttribute('aria-label', 'Запись ElevenReader');
        panel.dataset.testid = 'er-recorder';
        panel.style.cssText = 'position:fixed;right:16px;top:90px;z-index:2147483647;width:280px;max-height:calc(100vh - 120px);overflow:auto;padding:16px;border-radius:14px;background:#172035;color:#f6f7fb;box-shadow:0 8px 30px #0005;font:14px/1.45 system-ui;border:1px solid #56617a';
        const header = document.createElement('div');
        header.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:10px';
        const heading = document.createElement('strong');
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.dataset.testid = 'er-toggle-panel';
        toggle.style.cssText = 'flex:none;border:1px solid #56617a;border-radius:6px;background:#26314a;color:#f6f7fb;padding:3px 8px;cursor:pointer;font:inherit';
        const body = document.createElement('div'); body.id = 'er-downloader-controls';
        toggle.setAttribute('aria-controls', body.id);
        const applyCollapsed = () => {
            body.hidden = collapsed;
            panel.style.width = collapsed ? '190px' : '280px';
            panel.style.padding = collapsed ? '10px' : '16px';
            toggle.textContent = collapsed ? '▾' : '−';
            const label = collapsed ? 'Развернуть панель записи' : 'Свернуть панель записи';
            toggle.title = label; toggle.setAttribute('aria-label', label);
            toggle.setAttribute('aria-expanded', String(!collapsed));
            updateUI();
        };
        toggle.onclick = () => {
            collapsed = !collapsed; saveSetting('er-local-panel-collapsed', collapsed); applyCollapsed();
        };
        header.append(heading, toggle); panel.append(header, body);
        const checkbox = (text, checked, onChange, id) => {
            const label = document.createElement('label'); label.style.cssText = 'display:flex;gap:9px;align-items:start;margin-top:14px;cursor:pointer';
            const input = document.createElement('input'); input.type = 'checkbox'; input.checked = checked;
            input.id = id; input.dataset.testid = id;
            input.style.cssText = 'margin:4px 0 0;accent-color:#a996ff';
            input.onchange = () => onChange(input.checked);
            const span = document.createElement('span'); span.textContent = text;
            label.append(input, span); body.appendChild(label); return input;
        };
        const record = checkbox('Записывать при воспроизведении', armed, setArmed, 'er-record');
        const fastInput = checkbox('Ускоренное сохранение (эксперимент)', false, value => {
            if (activeFastSources.size) {
                notice = 'Перед сменой режима поставь Reader на паузу'; updateUI(); return;
            }
            saveAll(); restoreSpeed(); fast = value;
            notice = value ? 'Включи до Play. Файл сохраняет исходную скорость; может включать конец текущего сегмента.' : '';
            updateUI();
        }, 'er-fast');
        const speedLabel = document.createElement('label');
        speedLabel.htmlFor = 'er-speed'; speedLabel.textContent = 'Ускорение скачивания (1–16×)';
        speedLabel.style.cssText = 'display:block;margin-top:12px';
        const speedInput = document.createElement('input');
        speedInput.type = 'number'; speedInput.id = 'er-speed'; speedInput.dataset.testid = 'er-speed';
        speedInput.min = '1'; speedInput.max = '16'; speedInput.step = 'any'; speedInput.value = String(speed);
        speedInput.style.cssText = 'width:100%;box-sizing:border-box;margin-top:6px;padding:8px;border:1px solid #56617a;border-radius:8px;background:#26314a;color:white;font:inherit';
        speedInput.onchange = () => setSpeed(speedInput.value);
        body.append(speedLabel, speedInput);
        const presets = document.createElement('div'); presets.style.cssText = 'display:flex;gap:6px;margin-top:7px';
        for (const value of [1, 4, 8, 16]) {
            const preset = document.createElement('button'); preset.type = 'button'; preset.textContent = `${value}×`;
            preset.setAttribute('aria-label', `Установить ускорение ${value}×`);
            preset.style.cssText = 'flex:1;padding:5px;border:1px solid #56617a;border-radius:6px;background:#26314a;color:white;cursor:pointer';
            preset.onclick = () => setSpeed(value); presets.appendChild(preset);
        }
        body.appendChild(presets);
        const audibleInput = checkbox('Слышать звук этой вкладки', audible, value => { setAudible(value); updateUI(); }, 'er-audible');
        const status = document.createElement('div'); status.style.cssText = 'margin-top:16px;color:#c9bfff';
        status.dataset.testid = 'er-status'; status.setAttribute('role', 'status');
        const detail = document.createElement('div'); detail.style.cssText = 'font-size:12px;color:#b5bed0;margin-top:6px;overflow-wrap:anywhere';
        const button = document.createElement('button'); button.textContent = 'Сохранить сейчас';
        button.type = 'button'; button.dataset.testid = 'er-save';
        button.style.cssText = 'width:100%;padding:10px;margin-top:14px;border:0;border-radius:8px;background:#927de5;color:white;cursor:pointer';
        button.onclick = () => { if(job?.transport==='download'){prepareArchive().catch(error=>{notice=error.message;updateUI();});return;} saveAll(); for (const part of pendingParts.values()) if (!part.sending) transmit(part); };
        const stop = document.createElement('button'); stop.type = 'button'; stop.textContent = 'Отключить запись и сохранить';
        stop.dataset.testid = 'er-stop'; stop.style.cssText = button.style.cssText + ';background:#36415b';
        stop.onclick = () => setArmed(false);
        const summary = document.createElement('div'); summary.style.cssText = 'font-size:12px;margin-top:10px';
        summary.dataset.testid = 'er-download-summary';
        const lastFile = document.createElement('div'); lastFile.style.cssText = 'font-size:11px;color:#b5bed0;overflow-wrap:anywhere;margin-top:6px';
        lastFile.dataset.testid = 'er-last-file';
        const exportLink=document.createElement('a');exportLink.textContent='Скачать WAV-пакет';exportLink.dataset.testid='er-export';exportLink.hidden=true;exportLink.style.cssText='margin-top:12px;color:#b5deff';
        exportLink.onclick=()=>{panel.dataset.downloadAttempted='true';confirm.hidden=false;notice='Передано в браузер. Подтверждение — после проверки файла на диске.';updateUI();};
        const confirm=document.createElement('button');confirm.type='button';confirm.textContent='Файл проверен на диске';confirm.dataset.testid='er-confirm-download';confirm.hidden=true;confirm.style.cssText=button.style.cssText;confirm.onclick=()=>{try{confirmDownload();}catch(error){notice=error.message;updateUI();}};
        const note = document.createElement('div'); note.style.cssText = 'font-size:11px;color:#aab4c6;margin-top:10px';
        note.textContent = 'WAV 24 бит → папка задания в проекте. Не закрывайте вкладку, пока есть ожидающие части. «Сохранить сейчас» повторяет неудачные передачи без нового чтения.';
        body.append(status, detail, button, stop, summary, lastFile, exportLink, confirm, note); document.body.appendChild(panel);
        ui = {status, detail, heading, panel, record, fast:fastInput, audible:audibleInput, speed:speedInput, summary, lastFile, exportLink, confirm}; muteExistingMedia(); setAudible(false); applyCollapsed();
    }
    setInterval(() => {
        for (const store of stores) {
            if (store.frames && performance.now() - store.lastSignal > IDLE_MS) save(store);
        }
        updateUI();
    }, 500);
    // A paused context no longer invokes the processor; the wall-clock timer flushes it.
    // Reader's cached and newly generated audio both pass through this graph.
    window.addEventListener('beforeunload', event => {
        if (pendingParts.size || [...stores].some(store => store.frames)) {
            event.preventDefault(); event.returnValue = '';
        }
    });
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', createUI, {once:true});
    else createUI();
})();
