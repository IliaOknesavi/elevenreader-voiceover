// A standard ZIP download, containing PCM WAV parts and a SHA-256 manifest.
// No network, filesystem permissions, compression or third-party library.
(function (root) {
    'use strict';
    const table = new Uint32Array(256);
    for (let n=0;n<256;n++) {
        let c=n; for(let k=0;k<8;k++) c=(c&1)?0xedb88320^(c>>>1):c>>>1;
        table[n]=c>>>0;
    }
    function crc32(bytes) {
        let c=0xffffffff;
        for(const b of bytes) c=table[(c^b)&255]^(c>>>8);
        return (c^0xffffffff)>>>0;
    }
    async function pack(entries) {
        const local=[], central=[]; let offset=0;
        for(const entry of entries) {
            const name=new TextEncoder().encode(entry.name);
            const blob=entry.blob instanceof Blob?entry.blob:new Blob([entry.blob]);
            if(blob.size>0xffffffff || offset+blob.size>0xffffffff) throw Error('ZIP превышает 4 ГиБ');
            const bytes=new Uint8Array(await blob.arrayBuffer());
            const crc=crc32(bytes);
            const h=new Uint8Array(30+name.length), v=new DataView(h.buffer);
            v.setUint32(0,0x04034b50,true);v.setUint16(4,20,true);v.setUint16(6,0x800,true);
            v.setUint32(14,crc,true);v.setUint32(18,blob.size,true);v.setUint32(22,blob.size,true);
            v.setUint16(26,name.length,true);h.set(name,30);
            local.push(h,blob);
            const c=new Uint8Array(46+name.length), d=new DataView(c.buffer);
            d.setUint32(0,0x02014b50,true);d.setUint16(4,20,true);d.setUint16(6,20,true);d.setUint16(8,0x800,true);
            d.setUint32(16,crc,true);d.setUint32(20,blob.size,true);d.setUint32(24,blob.size,true);
            d.setUint16(28,name.length,true);d.setUint32(42,offset,true);c.set(name,46);
            central.push(c); offset+=h.length+blob.size;
        }
        const length=central.reduce((n,c)=>n+c.length,0);
        const end=new Uint8Array(22), v=new DataView(end.buffer);
        v.setUint32(0,0x06054b50,true);v.setUint16(8,entries.length,true);v.setUint16(10,entries.length,true);
        v.setUint32(12,length,true);v.setUint32(16,offset,true);
        return new Blob([...local,...central,end],{type:'application/zip'});
    }
    async function recording(job, parts, completeReading) {
        const manifest={format:'elevenreader-download-v1',id:job.id,name:job.name,voice:job.voice,
            source_url:job.url,capture_speed:job.speed,complete_reading:!!completeReading,
            created_at:new Date().toISOString(),parts:[]};
        const entries=[];
        for(const part of parts) {
            const bytes=await part.blob.arrayBuffer();
            const hash=await crypto.subtle.digest('SHA-256',bytes);
            const sha256=Array.from(new Uint8Array(hash),x=>x.toString(16).padStart(2,'0')).join('');
            const filename='parts/'+String(part.sequence).padStart(4,'0')+'.wav';
            manifest.parts.push({sequence:part.sequence,filename,seconds:part.seconds,bytes:part.blob.size,sha256});
            entries.push({name:filename,blob:part.blob});
        }
        entries.unshift({name:'manifest.json',blob:JSON.stringify(manifest,null,2)});
        return {blob:await pack(entries),manifest};
    }
    root.ERArchive={pack,recording};
    if(typeof module!=='undefined')module.exports=root.ERArchive;
})(typeof window==='undefined'?globalThis:window);
