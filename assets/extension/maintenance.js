(() => {
 'use strict';
 const routes=new Set(['/bridge/probe','/bridge/claim','/bridge/upload','/bridge/commit','/bridge/state','/bridge/finish']);
 const status=document.getElementById('status');let requests=0,failures=0;
 async function api(path,data){
  if(!routes.has(path))throw Error('Недопустимая команда');
  const r=await fetch(ER_LOCAL.endpoint+path,{method:'POST',cache:'no-store',headers:{Authorization:'Bearer '+ER_LOCAL.token,'Content-Type':'application/json'},body:JSON.stringify(data),signal:AbortSignal.timeout(20000)});
  const result=await r.json();if(!r.ok)throw Error(result.error||'Receiver HTTP '+r.status);
  requests++;failures=0;status.textContent='Приёмник подключён · запросов: '+requests;return result;
 }
 document.getElementById('probe').onclick=()=>api('/bridge/probe',{}).catch(e=>{status.textContent='Соединение недоступно: '+e.message;});
 document.getElementById('reload').onclick=()=>{
  status.textContent='Перезапускается только расширение. Reader с несохранёнными частями не закрывается.';
  chrome.runtime.reload();
 };
 document.getElementById('details').textContent='Версия: '+chrome.runtime.getManifest().version+'\nШтатное обновление: chrome.runtime.reload()';
 document.getElementById('probe').click();
})();
