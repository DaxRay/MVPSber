'use strict';
const $ = id => document.getElementById(id);
const names = {healthy:'Обычные операции',slow:'Медленный обработчик',errors:'Ошибки зависимости',queue:'Пауза отчётов',crash_queue:'Переполнение очереди',crash_memory:'Утечка кэша',crash_errors:'Каскад ошибок',crash_latency:'Исчерпан бюджет задержек'};
const statusNames = {idle:'Готов к запуску',running:'Эксперимент идёт',paused:'Пауза между цепочками',finished:'Завершён',failed:'Ошибка запуска',stopped:'Остановлен'};
let state = null;
const format = (n, digits=0) => n === '' || n === null || n === undefined ? '—' : Number(n).toLocaleString('ru-RU',{maximumFractionDigits:digits});
async function command(action) {
  $('error').hidden = true;
  try {
    const r = await fetch('/api/campaign/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-Bank-Lab':'1'},body:JSON.stringify({count:Number($('count').value),seed:Number($('seed').value),mode:$('mode').value})});
    const value = await r.json();
    if (!r.ok) throw new Error(value.error);
    await refresh();
  } catch(e) { $('error').hidden=false; $('error').textContent=e.message; }
}
$('start').onclick=()=>command('start');
$('pause').onclick=()=>command(state?.status==='paused'?'resume':'pause');
$('stop').onclick=()=>command('stop');
$('mode').onchange=()=>{$('mode-hint').textContent=$('mode').value==='research'?'Запросы идут медленнее; перед завершением процесса оставляется время для сбора метрик. Несколько тысяч цепочек могут идти часами.':'Быстрый режим проверяет исполнение и восстановление. Для анализа предвестников сбоев выбери сбор временных рядов.';};
function chart(id, series) {
 const canvas=$(id), box=canvas.getBoundingClientRect(), dpr=window.devicePixelRatio||1;
 canvas.width=box.width*dpr; canvas.height=box.height*dpr;
 const c=canvas.getContext('2d'); c.scale(dpr,dpr);
 const w=box.width,h=box.height,left=32,right=6,top=10,bottom=18;
 const max=Math.max(1,...series.flatMap(s=>s.values.filter(x=>x!==null)))*1.12;
 c.font='10px Segoe UI';c.fillStyle='#5e7184';c.strokeStyle='#27313c';c.lineWidth=.6;
 for(let i=0;i<4;i++){const y=top+(h-top-bottom)*i/3;c.beginPath();c.moveTo(left,y);c.lineTo(w-right,y);c.stroke();c.fillText(format(max*(1-i/3)),1,y+3);}
 const count=Math.max(2,...series.map(s=>s.values.length));
 for(const s of series){c.beginPath();let drawing=false;s.values.forEach((v,i)=>{if(v===null){drawing=false;return;}const x=left+i/(count-1)*(w-left-right),y=h-bottom-v/max*(h-top-bottom);if(!drawing)c.moveTo(x,y);else c.lineTo(x,y);drawing=true;});c.strokeStyle=s.color;c.lineWidth=1.8;c.stroke();}
}
function render(s){
 state=s;const active=['running','paused'].includes(s.status),p=s.total?100*s.completed/s.total:0;
 $('completed').replaceChildren(document.createTextNode(format(s.completed)+' '));const em=document.createElement('em');em.textContent='/ '+format(s.total||Number($('count').value));$('completed').append(em);
 $('healthy').textContent=format(s.healthy);$('degraded').textContent=format(s.degraded);
 $('crashes').textContent=format(s.crashes)+' / '+format(s.restarts);$('unexpected').textContent='Непредвиденных: '+format(s.unexpected);
 $('progress').style.width=p+'%';$('mini-progress').style.width=p+'%';$('percent').textContent=format(p,1)+'%';
 $('status').textContent=statusNames[s.status]||s.status;$('status').className='pill'+(active?' running':'');
 $('start').disabled=active;$('pause').disabled=!active;$('stop').disabled=!active;$('pause').textContent=s.status==='paused'?'Продолжить':'Пауза';
 for(const id of ['count','seed','mode'])$(id).disabled=active;
 $('current-chain').textContent=s.current_chain||'Ожидаем запуск';$('profile').textContent=names[s.current_profile]||'Все средства в сервисе — тестовые';$('step').textContent=active?'Шаг '+s.current_step+' / '+s.steps:'';
 const m=active?s.metrics:(s.live_bank?{...s.metrics,...s.live_bank,up:1}:s.metrics);
 $('bank-up').textContent=m.up===1?'● Работает':'● Нет ответа';$('bank-up').style.color=m.up===1?'#7ce6ce':'#f5bc72';
 $('rps').textContent=format(m.rps,1);$('latency').textContent=m.processing_time===''||m.processing_time===undefined?'—':format(m.processing_time*1000,1)+' мс';$('queue').textContent=format(m.queue_depth);$('memory').textContent=m.memory_bytes?format(m.memory_bytes/1048576,1)+' МБ':'—';
 if(s.ledger_audit){$('audit').textContent=s.ledger_audit.ok?'✓ Балансы и проводки сходятся. SQLite: OK.':'Проверка журнала не пройдена: смотри summary.json';$('audit').className='audit'+(s.ledger_audit.ok?' ok':'');}
 if(s.error){$('error').hidden=false;$('error').textContent=s.error;}
 $('run-id').textContent=s.run_id||'Эксперимент ещё не запускался';
 if(s.recent.length){$('results-body').replaceChildren(...s.recent.slice(0,8).map(r=>{const tr=document.createElement('tr');for(const text of [r.id,names[r.profile]||r.profile,'',r.requests,r.errors_5xx,format(r.seconds,2)+' с']){const td=document.createElement('td');td.textContent=text;tr.append(td);}const pill=document.createElement('span');pill.className='result-pill '+r.observed;pill.textContent={crash:'Сбой → восстановлен',healthy:'Штатно',degraded:'Деградация'}[r.observed];tr.children[2].append(pill);return tr;}));}
 const vals=key=>(s.history||[]).map(r=>r.up!==1||r[key]===''?null:Number(r[key]));
 chart('traffic-chart',[{color:'#7ce6ce',values:vals('rps')}]);chart('pressure-chart',[{color:'#f5bc72',values:vals('queue_depth')},{color:'#fa8b88',values:vals('error_ratio').map(v=>v===null?null:v*100)}]);
}
async function refresh(){try{const r=await fetch('/api/state');if(!r.ok)throw Error('HTTP '+r.status);render(await r.json());$('connection').textContent='Локальный стенд';$('connection-dot').className='ok';}catch(e){$('connection').textContent='Нет связи с панелью';$('connection-dot').className='';}}
fetch('/api/research').then(r=>r.json()).then(v=>{$('research-state').textContent=v.ok?'Исследование без изменений':'Исходные файлы изменены';$('research-sha').textContent=v.files+' файла · '+v.commit.slice(0,10);}).catch(()=>{$('research-state').textContent='Проверка недоступна';});
refresh();setInterval(refresh,1000);window.addEventListener('resize',()=>{if(state)render(state);});
