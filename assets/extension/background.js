importScripts('local-config.js');
async function attempt(path, data) {
    const r = await fetch(ER_LOCAL.endpoint + path, {method:'POST',
        headers:{'Authorization':'Bearer '+ER_LOCAL.token,'Content-Type':'application/json'},
        body:JSON.stringify(data), signal:AbortSignal.timeout(20000)});
    const result = await r.json();
    if (!r.ok) throw Error(result.error || 'Receiver HTTP '+r.status);
    return result;
}
async function api(path,data) {
    // Receiver writes are idempotent, including chunk offsets and SHA receipts.
    // A brief network failure must not force an extension reload or lose PCM.
    for(let n=0;n<4;n++) {
        try { return await attempt(path,data); }
        catch(error) {
            if(!/fetch|network|timeout|abort/i.test(error.message)||n===3)throw error;
            await new Promise(resolve=>setTimeout(resolve,Math.min(4000,500*2**n)));
        }
    }
}
chrome.runtime.onMessage.addListener((m, sender, reply) => {
    if (!sender.tab || !sender.url?.startsWith('https://elevenreader.io/')) return;
    (async () => {
        // Mute the complete output of this Reader tab; no job/receiver is needed.
        // Uses only sender.tab.id: a page cannot mute a different tab.
        if (m.kind==='tab-audibility') {
            if (typeof m.audible!=='boolean') throw Error('Некорректное состояние прослушивания');
            const tab=await chrome.tabs.update(sender.tab.id,{muted:!m.audible});
            if (tab?.mutedInfo?.muted!==!m.audible) throw Error('Браузер не подтвердил отключение выхода вкладки');
            return {muted:tab.mutedInfo.muted};
        }
        const owner=chrome.runtime.id+':'+sender.tab.id;
        const key='job-'+sender.tab.id;
        if (m.kind==='claim') {
            const j=await api('/bridge/claim',{owner});
            if (j) await chrome.storage.session.set({[key]:j.id});
            return j;
        }
        const saved=await chrome.storage.session.get(key);
        if (!m.id || saved[key]!==m.id) throw Error('Нет задания для этой вкладки');
        const routes={upload:'/bridge/upload',commit:'/bridge/commit',state:'/bridge/state',finish:'/bridge/finish'};
        if (!routes[m.kind]) throw Error('Неизвестная команда');
        // The page cannot choose a URL, disk path, command or another tab's job.
        const allowed={upload:['sequence','offset','total','data'],commit:['sequence','total','sha256'],
            state:['phase','error'],finish:['count']}[m.kind];
        const data={id:m.id,owner};
        for (const k of allowed) data[k]=m[k];
        return api(routes[m.kind],data);
    })().then(data=>reply({ok:true,data}),error=>reply({ok:false,error:error.message}));
    return true;
});
