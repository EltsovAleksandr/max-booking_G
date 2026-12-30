"use strict";
const $=id=>document.getElementById(id);
let token="", organizations=[], org=null, member=null, catalog=null, authEpoch=0, selectionEpoch=0, offer=null;
let pending=null, mutationInFlight=false;
function note(message,error=false){$("message").textContent=message;$("message").classList.toggle("error",error);}
function clear(id){$(id).replaceChildren();}
function value(id){return $(id).value;}
function selected(id){const n=Number(value(id));if(!Number.isSafeInteger(n)||n<=0)throw Error("Выберите значение");return n;}
function path(suffix=""){if(!org)throw Error("Выберите организацию");return "organizations/"+org.id+suffix;}
function staffPath(suffix=""){return path("/staff/"+selected("staff")+suffix);}
function operation(){return crypto.randomUUID();}
function formatPrice(raw){const n=BigInt(raw);return (n/100n).toLocaleString("ru-RU")+(n%100n===0n?"":","+String(n%100n).padStart(2,"0"))+" ₽";}
function terms(o){return o?o.service_name+" · "+o.staff_name+" · "+formatPrice(o.price_kopecks)+" · "+o.duration_minutes+" мин":"";}
function invalidateOffer(){selectionEpoch++;offer=null;clear("slots");$("offerDetails").textContent="";}
async function bookingMutation(url,payload){
  if(pending)throw Error("Сначала повторите запрос с неизвестным результатом");
  pending={url,payload:{...payload,operation_id:operation()}};
  return retryMutation();
}
async function retryMutation(){
  if(!pending||mutationInFlight)throw Error("Запрос уже выполняется или завершён");
  mutationInFlight=true;$("retryBooking").hidden=true;
  const request=pending;
  try{const result=await api(request.url,"POST",request.payload);pending=null;return result;}
  catch(e){
    if(e.status>=400&&e.status<500){
      pending=null;
      if(e.code==="offer_changed"||e.code==="offer_unavailable"){
        invalidateOffer();
        $("offerDetails").textContent=e.offer?("Новые условия: "+terms(e.offer)+". Получите свободное время и подтвердите заново."):"Предложение больше недоступно. Обновите каталог.";
      }
    }else{$("retryBooking").hidden=false;}
    throw e;
  }finally{mutationInFlight=false;}
}

function option(select,val,label){const node=document.createElement("option");node.value=String(val);node.textContent=label;select.append(node);}
function format(utc){try{return new Intl.DateTimeFormat("ru-RU",{timeZone:org?.timezone||"UTC",dateStyle:"short",timeStyle:"short"}).format(new Date(utc));}catch{return utc;}}
function isoDay(tz){const parts=new Intl.DateTimeFormat("en-CA",{timeZone:tz,year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(Date.now());const get=t=>parts.find(p=>p.type===t).value;const d=new Date(get("year")+"-"+get("month")+"-"+get("day")+"T00:00:00Z");d.setUTCDate(d.getUTCDate()+1);return d.toISOString().slice(0,10);}
async function api(url,method="GET",body){if(!token)throw Error("Войдите в тестовый профиль");const epoch=authEpoch;const r=await fetch("/api/v2/"+url,{method,headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body),cache:"no-store"});const data=await r.json();if(epoch!==authEpoch)throw Error("Профиль сменён");if(!r.ok){const errors={overlap:"Время уже занято",offer_changed:"Условия изменились. Подтвердите заново",offer_unavailable:"Предложение больше недоступно",forbidden:"Нет доступа",stale_version:"Запись уже изменилась",stale_schedule:"График уже изменился",outside_schedule:"Время вне графика",outside_booking_window:"Время вне допустимого периода",schedule_conflict:"Сначала перенесите или отмените конфликтующую запись",unauthenticated:"Недействительный тестовый вход",cancellation_window:"Слишком поздно для отмены/переноса"};const error=Error(errors[data.error]||("Ошибка "+r.status+" · "+(data.error||"неизвестно")));error.status=r.status;error.code=data.error;error.offer=data.offer;throw error;}return data;}
function bind(id,fn){$(id).addEventListener("click",async()=>{const btn=$(id);btn.disabled=true;try{await fn();}catch(e){note(e.message,true);}finally{btn.disabled=false;}});}
function row(container,primary,detail,status){const r=document.createElement("div");r.className="row";const text=document.createElement("div");const title=document.createElement("strong");title.textContent=primary;const small=document.createElement("small");small.textContent=detail;text.append(title,small);r.append(text);if(status){const st=document.createElement("span");st.className="state "+(status==="cancelled"?"cancelled":"");st.textContent=status==="cancelled"?"Отменена":status==="confirmed"?"Подтверждена":status;r.append(st);}container.append(r);return r;}
function action(parent,label,fn,style="secondary"){const b=document.createElement("button");b.className=style;b.textContent=label;b.addEventListener("click",async()=>{b.disabled=true;try{await fn();}catch(e){note(e.message,true);}finally{b.disabled=false;}});parent.append(b);}
async function reloadOrgs(preferred){organizations=await api("organizations");clear("org");option($("org"),"","Выберите организацию");for(const o of organizations)option($("org"),o.id,o.name+" · "+o.timezone);if(preferred&&organizations.some(o=>o.id===preferred))$("org").value=String(preferred);else if(organizations.length===1)$("org").value=String(organizations[0].id);await chooseOrg();}
async function chooseOrg(){invalidateOffer();org=organizations.find(o=>String(o.id)===value("org"))||null;member=null;$("revoke").hidden=true;$("ownerPanel").hidden=!org?.is_owner;$("cardsPanel").hidden=!org?.is_owner;for(const id of ["slots","staff","service","calendar","cards"])clear(id);if(!org)return;$("day").value=isoDay(org.timezone);await reloadCatalog();if(org.is_owner)await cards();}
async function reloadCatalog(){if(!org)return;const s=value("staff"),v=value("service");catalog=await api(path("/catalog"));clear("staff");clear("service");for(const item of catalog.staff)option($("staff"),item.id,item.display_name);for(const item of catalog.services)option($("service"),item.id,item.name+" · "+item.duration_minutes+" мин");if(catalog.staff.some(x=>String(x.id)===s))$("staff").value=s;if(catalog.services.some(x=>String(x.id)===v))$("service").value=v;invalidateOffer();}
async function available(){invalidateOffer();if(!org)return;const epoch=selectionEpoch;const query=new URLSearchParams({staff_id:selected("staff"),service_id:selected("service"),day:value("day")});const result=await api(path("/availability?"+query));if(epoch!==selectionEpoch)return;offer=result.offer;const list=result.starts;for(const at of list)option($("slots"),at,format(at));$("offerDetails").textContent="Условия: "+terms(offer);note(list.length?"Свободных вариантов: "+list.length:"Свободного времени нет");}
async function calendar(){clear("calendar");if(!org)return;try{const events=await api(path("/calendar"));if(!events.length)row($("calendar"),"Нет записей","");for(const b of events)row($("calendar"),format(b.starts_at)+" — "+format(b.ends_at),b.client_name||b.label||"Занято",b.status);}catch(e){row($("calendar"),e.message,"");}}
async function mine(){clear("mine");const all=await api("me/bookings");if(!all.length)row($("mine"),"Нет записей","");for(const b of all){const matching=org?.id===b.organization_id;const r=row($("mine"),matching?format(b.starts_at):b.starts_at,b.client_name+" · версия "+b.version,b.status);const actions=document.createElement("div");actions.className="actions";r.append(actions);
if(b.status==="confirmed"){action(actions,"Перенести",async()=>{if(!matching||selected("staff")!==b.staff_id||selected("service")!==b.service_id||!value("slots"))throw Error("Выберите ту же организацию, мастера, услугу и новое время");await bookingMutation("organizations/"+b.organization_id+"/bookings/"+b.id+"/reschedule",{version:b.version,starts_at:value("slots")});await mine();await available();note("Запись перенесена");});action(actions,"Отменить",async()=>{await bookingMutation("organizations/"+b.organization_id+"/bookings/"+b.id+"/cancel",{version:b.version});await mine();if(matching)await available();note("Запись отменена");},"danger");}
action(actions,"История",async()=>{const list=await api("organizations/"+b.organization_id+"/bookings/"+b.id+"/history");note("История: "+list.map(x=>x.kind+" v"+x.version).join(" → "));});}}
async function cards(){clear("cards");if(!org?.is_owner)return;const items=await api(path("/clients"));if(!items.length)row($("cards"),"Нет клиентских карточек","");for(const c of items)row($("cards"),c.display_name,"Телефон: "+(c.phone||"не указан"));}
function kopecks(raw){const parts=raw.trim().replace(",",".").match(/^(\d+)(?:\.(\d{1,2}))?$/);if(!parts)throw Error("Укажите цену в рублях, не более двух знаков после точки");const result=BigInt(parts[1])*100n+BigInt((parts[2]||"").padEnd(2,"0"));if(result>BigInt(Number.MAX_SAFE_INTEGER))throw Error("Слишком большая сумма для тестовой формы");return Number(result);}
function minutes(hhmm){const [h,m]=hhmm.split(":").map(Number);return h*60+m;}
function weekday(){const d=new Date(value("day")+"T00:00:00Z").getUTCDay();return d===0?7:d;}
bind("login",async()=>{if(pending||mutationInFlight)throw Error("Сначала выясните результат записи");authEpoch++;invalidateOffer();for(const id of ["orgName","staffName","serviceName"])$(id).value="";token=value("token");$("token").value="";$("staffProof").value="";$("clientName").value="";$("phone").value="";$("workspace").hidden=true;await reloadOrgs();await mine();$("workspace").hidden=false;note("Тестовый профиль подключён");});
bind("refreshOrgs",()=>reloadOrgs(org?.id));
$("org").addEventListener("change",()=>chooseOrg().catch(e=>note(e.message,true)));
for(const id of ["staff","service","day"])$(id).addEventListener("change",invalidateOffer);
bind("newOrg",async()=>{const o=await api("organizations","POST",{name:value("orgName"),timezone:value("tz")});await reloadOrgs(o.id);note("Организация создана");});
bind("newStaff",async()=>{await api(path("/staff"),"POST",{name:value("staffName"),accepted_link:value("staffProof")||null});$("staffProof").value="";await reloadCatalog();note("Мастер добавлен");});
bind("newService",async()=>{await api(path("/services"),"POST",{name:value("serviceName"),duration_minutes:Number(value("duration")),price_kopecks:kopecks(value("price"))});await reloadCatalog();note("Услуга добавлена");});
bind("assign",async()=>{await api(staffPath("/services"),"PUT",{service_id:selected("service")});await reloadCatalog();note("Услуга назначена");});
bind("grant",async()=>{member=(await api(staffPath("/grant-own-schedule"),"POST")).id;$("revoke").hidden=false;note("Мастер получил доступ к своему расписанию");});
bind("revoke",async()=>{if(!member)throw Error("Нет выбранного назначения");await api(path("/members/"+member+"/revoke"),"POST");$("revoke").hidden=true;note("Доступ отозван");});
bind("saveSchedule",async()=>{const current=await api(staffPath("/schedule"));const d=weekday();await api(staffPath("/schedule"),"PUT",{version:current.version,intervals:[...current.weekly.filter(x=>x.weekday!==d),{weekday:d,start_minute:minutes(value("from")),end_minute:minutes(value("to"))}]});note("График сохранён");});
async function exceptions(changes){const current=await api(staffPath("/schedule"));await api(staffPath("/exceptions/"+value("day")),"PUT",{version:current.version,changes});clear("slots");note("Исключения сохранены");}
bind("closeDay",()=>exceptions([{kind:"closed"}]));bind("openDay",()=>exceptions([]));bind("availability",available);
bind("book",async()=>{if(!value("slots")||!offer)throw Error("Сначала получите условия и выберите свободное время");await bookingMutation(path("/bookings"),{staff_id:selected("staff"),service_id:selected("service"),starts_at:value("slots"),client_name:value("clientName"),client_phone:value("phone")||null,offer_token:offer.token});await mine();await available();note("Запись создана");});
bind("retryBooking",async()=>{await retryMutation();await mine();note("Результат запроса подтверждён");});
bind("refreshMine",mine);bind("refreshCalendar",calendar);bind("refreshCards",cards);
