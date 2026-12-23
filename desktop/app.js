'use strict';
const el = id => document.getElementById(id);
const iso = d => [d.getFullYear(), d.getMonth()+1, d.getDate()].map(x=>String(x).padStart(2,'0')).join('-');
const plus = (d,n) => new Date(d.getFullYear(), d.getMonth(), d.getDate()+n, 12);
const label = (d,opts) => d.toLocaleDateString('ru-RU', opts);
let day = new Date(), mode = innerWidth < 850 ? 'day' : 'week';
let rows = [], seq = 0, active = false;
const tabs = 'BroadcastChannel' in window ? new BroadcastChannel('booking-preview') : null;
if (tabs) tabs.onmessage = event => {
  if (event.data === 'logout') reset();
  if (event.data === 'schedule' && active) refresh();
};
function range() {
  let start = day, size = 1;
  if (mode === 'week') {
    start = plus(day, -(day.getDay()+6)%7);
    size = 7;
  } else if (mode === 'month') {
    const first = new Date(day.getFullYear(), day.getMonth(), 1);
    start = plus(first, -(first.getDay()+6)%7);
    size = 42;
  }
  return Array.from({length:size}, (_,i)=>plus(start,i));
}
async function request(path, data) {
  const res = await fetch('./api/'+path, {
    method: data ? 'POST' : 'GET', cache:'no-store',
    headers:{'X-Booking-Desktop':'1','Content-Type':'application/json'},
    body:data ? JSON.stringify(data) : undefined
  });
  if (!res.ok) throw new Error(String(res.status));
  return res.json();
}
function reset() {
  seq++;
  active = false;
  rows = [];
  el('calendar').replaceChildren();
  el('org').textContent = el('count').textContent = el('search').value = '';
  el('slot').close();
  el('devicesDialog').close();
  el('teamDialog').close();
  el('team').hidden = true;
  clearInvitation();
  el('sessionList').replaceChildren();
  el('profileId').textContent = '';
  el('devices').hidden = el('workspace').hidden = el('exit').hidden = true;
  el('login').hidden = false;
}
function node(tag,text,cls='') {
  const n = document.createElement(tag);
  n.className = cls;
  n.textContent = text;
  return n;
}
function render() {
  const days = range(), grid = el('calendar');
  const term = el('search').value.trim().toLowerCase();
  const matches = rows.filter(r=>
    (mode !== 'month' || r.date.slice(0,7) === iso(day).slice(0,7)) &&
    [r.client,r.service].join(' ').toLowerCase().includes(term));
  const booked = matches.filter(r=>r.client).length;
  el('count').textContent = 'Записей: '+booked+'   ·   Свободных окон: '+(matches.length-booked);
  el('period').textContent = mode === 'month' ? label(day,{month:'long',year:'numeric'}) :
    label(days[0],{day:'numeric', month:'long'})+(days.length===1?'':' — '+label(days.at(-1),{day:'numeric',month:'long'}));
  el('focusDay').value = iso(day);
  document.querySelectorAll('[data-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===mode)));
  grid.className = mode;
  grid.replaceChildren();
  for (const date of days) {
    const key = iso(date), col = node('article','');
    const head = node('button',label(date,{weekday:'short',day:'numeric',month:'short'}),key===iso(new Date())?'current':'');
    head.onclick = ()=>{day=date; mode='day'; change()};
    col.append(head);
    if(mode === 'month' && date.getMonth() !== day.getMonth()) {
      col.className = 'adjacent';
      grid.append(col);
      continue;
    }
    const items = matches.filter(r=>r.date===key);
    if (!items.length) col.append(node('span',term?'Нет совпадений':'Нет окон'));
    for (const item of items) {
      const row = node('div',item.time,item.client?'event':'event free');
      row.append(node('b',item.client || 'Свободно'));
      if (item.service) row.append(node('span',item.service+' · '+item.duration+' мин'));
      col.append(row);
    }
    grid.append(col);
  }
}
async function refresh() {
  const id = ++seq, days = range();
  try {
    const data = await request('schedule?start='+iso(days[0])+'&end='+iso(days.at(-1)));
    if (seq!==id) return;
    const updated = !active || JSON.stringify(rows)!==JSON.stringify(data.rows);
    active = true;
    el('devices').hidden = el('exit').hidden = el('workspace').hidden = false;
    el('login').hidden = true;
    el('org').textContent = data.name+' · '+data.rights.name;
    el('team').hidden = !data.rights.owner;
    if (!data.rights.owner) el('teamDialog').close();
    el('add').hidden = !data.rights.slots;
    if (!data.rights.slots) el('slot').close();
    for(const key of ['search','print','modes','today','prev','next','focusDay']) {
      el(key).hidden = !data.rights.schedule;
    }
    el('calendar').parentElement.hidden = !data.rights.schedule;
    if (!data.rights.schedule) {
      rows = [];
      el('calendar').replaceChildren();
      el('period').textContent = 'Нет доступа к расписанию';
      el('count').textContent = '';
      return;
    }
    rows = data.rows;
    if (updated || !el('calendar').childElementCount) render();
    el('status').textContent = 'Обновлено в '+new Date().toLocaleTimeString('ru-RU');
  } catch (e) {
    if (id!==seq) return;
    if (['401','403'].includes(e.message)) {
      if (active) el('error').textContent='Войдите снова';
      reset();
    } else {
      (active?el('status'):el('error')).textContent='Связь потеряна. Данные могут устареть';
    }
  }
}
function change() {
  rows = [];
  el('calendar').replaceChildren();
  el('count').textContent = el('period').textContent = '';
  el('status').textContent='Загрузка…';
  refresh();
}
el('login').onsubmit=async e=>{
  e.preventDefault();
  el('error').textContent='';
  try {
    await request('login',{code:el('code').value.trim(), label:el('deviceName').value.trim() || 'Браузер'});
    tabs?.postMessage('logout');
    el('code').value='';
    await refresh();
  } catch {el('error').textContent='Код неверный, использован или истёк. Проверьте подключение и запросите новый код.'}
};
el('exit').onclick=async ()=>{
  reset();
  try {await request('logout',{});tabs?.postMessage('logout')}
  catch {el('error').textContent='Выход не подтверждён сервером. Восстановите соединение и повторите вход и выход.'}
};
el('today').onclick=()=>{day=new Date();change()};
el('focusDay').onchange=e=>{if(e.target.value){day=new Date(e.target.value+'T12:00');change()}};
for(const [id,n] of [['prev',-1],['next',1]]) el(id).onclick=()=>{
  day=mode==='month'?new Date(day.getFullYear(),day.getMonth()+n,1):plus(day,n*range().length);
  change();
};
document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{mode=b.dataset.mode;change()});
el('search').oninput=render;
el('theme').onclick=()=>document.documentElement.classList.toggle('dark');
el('print').onclick=()=>window.print();
el('add').onclick=()=>{
  el('when').value=iso(day);
  el('message').textContent='';
  el('slot').showModal();
};
el('close').onclick=()=>el('slot').close();
el('create').onsubmit=async e=>{
  e.preventDefault();
  const date=el('when').value;
  try {
    const result=await request('slots?day='+date+'&at='+el('at').value,{});
    if(!result.created){el('message').textContent='Это время уже есть в расписании';return}
    el('slot').close();
    tabs?.postMessage('schedule');
    day=new Date(date+'T12:00');
    change();
  } catch(e) {
    if(e.message==='401') reset();
    else el('message').textContent='Не удалось добавить время. Обновите расписание.';
  }
};
document.addEventListener('keydown',e=>{
  if(active && !el('slot').open && !el('devicesDialog').open && e.target.tagName!=='INPUT' && e.key==='/'){
    e.preventDefault();el('search').focus();
  }
});
setInterval(()=>{if(active && !document.hidden) refresh()},10000);
document.addEventListener('visibilitychange',()=>{if(active && !document.hidden) refresh()});
if('serviceWorker' in navigator) navigator.serviceWorker.register('./sw.js').catch(()=>{});
refresh();

let invitationTimer, deviceSeq = 0;
function clearInvitation() {
  clearInterval(invitationTimer);
  el('pairCode').value = '';
  el('pairing').hidden = true;
}
function showInvitation(data) {
  clearInvitation();
  const end = Date.now() + data.seconds * 1000;
  el('pairCode').value = data.code;
  el('pairing').hidden = false;
  function tick() {
    const left = Math.ceil((end-Date.now())/1000);
    if (left<=0) clearInvitation();
    else el('seconds').textContent = 'Осталось '+left+' с';
  }
  invitationTimer = setInterval(tick,1000);
  tick();
}
function devicesList(data) {
  el('profileId').textContent = 'Демопрофиль · '+data.profile;
  el('sessionList').replaceChildren();
  el('others').disabled = data.sessions.length < 2;
  for (const item of data.sessions) {
    const line = node('div','','line device');
    const info = node('div','');
    info.append(node('b',item.label+(item.current?' · Здесь':'')),
      node('span','Вход '+new Date(item.created).toLocaleString('ru-RU')),
      node('span','Последний запрос '+new Date(item.seen).toLocaleTimeString('ru-RU')));
    line.append(info);
    if (!item.current) {
      const btn = node('button','Завершить');
      btn.onclick = ()=>deviceAction('/revoke?target='+encodeURIComponent(item.id));
      line.append(btn);
    }
    el('sessionList').append(line);
  }
  if (!data.sessions.some(s=>s.current && s.pending)) clearInvitation();
}
async function deviceAction(action='') {
  const id = ++deviceSeq;
  try {
    const result = await request('sessions'+action, action ? {} : undefined);
    if (!active || id!==deviceSeq || !el('devicesDialog').open) return;
    el('deviceMessage').textContent='';
    if (action==='/invite') showInvitation(result);
    else devicesList(result);
  } catch(e) {
    if (e.message==='401' || e.message==='403') reset();
    else el('deviceMessage').textContent='Не удалось обновить список. Проверьте соединение.';
  }
}
el('devices').onclick=()=>{
  el('sessionList').replaceChildren();
  el('others').disabled=true;
  el('devicesDialog').showModal();
  deviceAction();
};
el('invite').onclick=()=>deviceAction('/invite');
el('cancelCode').onclick=()=>deviceAction('/cancel');
el('pairCode').onclick=e=>e.target.select();
el('others').onclick=()=>deviceAction('/revoke');
el('done').onclick=()=>el('devicesDialog').close();
el('devicesDialog').onclose=()=>{
  deviceSeq++;
  if (el('pairCode').value) request('sessions/cancel',{}).catch(()=>{});
  clearInvitation();
};
setInterval(()=>{
  if (active && el('devicesDialog').open && !document.hidden) deviceAction();
},4000);
