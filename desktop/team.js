'use strict';
(() => {
  let team, generation = 0, timer;
  const keys = ['schedule','names','slots','corrections','refunds'];
  const dialog = el('teamDialog');
  function clearCode() {
    clearTimeout(timer);
    el('employeeCode').value = '';
    el('employeeCode').hidden = true;
  }
  function dependencies() {
    for (const id of ['names','slots']) {
      el(id).disabled = !el('schedule').checked;
      if (el(id).disabled) el(id).checked = false;
    }
  }
  function edit() {
    const role = team.roles.find(r=>r.id===Number(el('rolePick').value));
    el('roleName').value = role?.name ?? '';
    el('discount').value = role?.discount ?? 0;
    for(const key of keys) el(key).checked = Boolean(role?.[key]);
    dependencies();
  }
  function fill(data,selected) {
    team = data;
    const options = () => data.roles.map(r=>new Option(r.name,String(r.id)));
    el('rolePick').replaceChildren(new Option('+ Новая должность',''),...options());
    el('rolePick').value = selected ?? '';
    edit();
    el('members').replaceChildren();
    for(const m of data.members) {
      const row = node('form','');
      const pick = node('select','');
      pick.setAttribute('aria-label','Должность · '+m.name);
      pick.append(new Option('Отключить доступ',''),...options());
      pick.value=m.role??'';
      const limit = node('input','');
      limit.type='number'; limit.min='0';
      limit.setAttribute('aria-label','Лимит скидки · '+m.name);
      function updateLimit() {
        const role = data.roles.find(r=>r.id===Number(pick.value));
        limit.disabled=!role;
        limit.max=String(role?.discount??0);
        limit.placeholder='Скидка до '+limit.max+'% по должности';
        limit.value=!role || m.discount===null ? '' : Math.min(m.discount,role.discount);
      }
      pick.onchange=updateLimit;
      updateLimit();
      limit.title='Очистите поле, чтобы использовать максимум должности';
      const code=node('button','Код входа');
      code.type='button';
      code.disabled=!m.role;
      code.onclick=()=>load('/members/'+m.id+'/code',{});
      row.append(node('b',m.name),pick,limit,node('button','Применить','primary'),code);
      row.onsubmit=e=>{
        e.preventDefault();
        load('/members/'+m.id,{role:Number(pick.value)||null,
          discount:limit.value===''?null:Number(limit.value),revision:data.revision});
      };
      el('members').append(row);
    }
  }
  async function load(path='',body) {
    const id=++generation;
    clearCode();
    el('teamStatus').textContent='Загрузка…';
    try {
      const data=await request('team'+path,body);
      if(!dialog.open || generation!==id) return;
      if(data.code) {
        el('employeeCode').value=data.code;
        el('employeeCode').hidden=false;
        el('employeeCode').select();
        timer=setTimeout(clearCode,120000);
        el('teamStatus').textContent='Скопируйте код для входа сотрудника.';
      } else {
        const selected=path==='/roles'?data.roles.at(-1).id:el('rolePick').value;
        fill(data,selected);
        el('teamStatus').textContent=body?'Изменения сохранены':'';
      }
    } catch(e) {
      if(generation!==id) return;
      if(['401','403'].includes(e.message)) {reset();return}
      el('teamStatus').textContent=e.message==='409'?
        'Конфликт настроек или названия. Откройте раздел заново.':
        'Не удалось сохранить данные. Проверьте значения и соединение.';
    }
  }
  el('team').onclick=()=>{
    dialog.showModal();
    load();
  };
  el('teamClose').onclick=()=>dialog.close();
  dialog.onclose=()=>{
    generation++;
    team=null;
    clearCode();
    el('members').replaceChildren();
    el('rolePick').replaceChildren();
    el('roleForm').reset();
  };
  el('employeeCode').onclick=e=>e.target.select();
  el('rolePick').onchange=edit;
  el('schedule').onchange=dependencies;
  el('roleForm').onsubmit=e=>{
    e.preventDefault();
    if(!team) return;
    const key=el('rolePick').value;
    const body={name:el('roleName').value,discount:Number(el('discount').value),revision:team.revision};
    for(const k of keys) body[k]=el(k).checked;
    load('/roles'+(key?'?key='+key:''),body);
  };
})();
