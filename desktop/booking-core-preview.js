"use strict";
const $ = id => document.getElementById(id);
let token = "", authEpoch = 0, orgEpoch = 0, selectionEpoch = 0;
let organizations = [], org = null, staffAccess = null, catalog = null, offer = null, editor = null, moveOffer = null;
let pending = null, mutationInFlight = false, editorRequest = 0, catalogRequest = 0, catalogReady = false;
let accessRequest = 0, accessWrite = false;
const busyButtons = new Set();
class StaleContext extends Error {}
const pagers = Object.fromEntries(["org", "mine", "calendar", "cards"].map(k => [k, {cursor:null, stack:[], next:null, serial:0}]));
const value = id => $(id).value;
const clear = id => $(id).replaceChildren();
function note(message, error=false){$("message").textContent=message;$("message").classList.toggle("error",error);}
function report(e){if(!(e instanceof StaleContext))note(e.message,true);}
function selected(id){const n=Number(value(id));if(!Number.isSafeInteger(n)||n<=0)throw Error("Выберите значение");return n;}
function path(suffix=""){if(!org)throw Error("Выберите организацию");return "organizations/"+org.id+suffix;}
function staffPath(suffix=""){return path("/staff/"+selected("staff")+suffix);}
function context(){return {auth:authEpoch, org:orgEpoch, selection:selectionEpoch};}
function same(c,scope="selection"){return c.auth===authEpoch&&(scope==="auth"||c.org===orgEpoch)&&(scope!=="selection"||c.selection===selectionEpoch);}
function guard(c,scope){if(!same(c,scope))throw new StaleContext();}
function formatPrice(raw){const n=BigInt(raw);return (n/100n).toLocaleString("ru-RU")+(n%100n===0n?"":","+String(n%100n).padStart(2,"0"))+" ₽";}
function terms(o){return o?o.service_name+" · "+o.staff_name+" · "+formatPrice(o.price_kopecks)+" · "+o.duration_minutes+" мин":"";}
function invalidateOffer(){selectionEpoch++;offer=null;moveOffer=null;clear("slots");$("offerDetails").textContent="";syncControls();}
function editorButtons(){for(const id of ["saveSchedule","closeDay","openDay","saveException"])$(id).disabled=busyButtons.has(id)||!org?.is_owner||!catalogReady||!editor|| (id==="saveSchedule"&&editor.multiple);}
function syncControls(){
    const ready=!!org&&catalogReady&&!!value("staff")&&!!value("day");
    for(const id of ["loadSchedule","refreshSchedule"])$(id).disabled=busyButtons.has(id)||!ready;
    for(const button of $("mine").querySelectorAll("[data-needs-catalog]")){
        button.disabled=!catalogReady||button.hasAttribute("aria-busy");
    }
    $("availability").disabled=busyButtons.has("availability")||!ready||!value("service");
    $("book").disabled=busyButtons.has("book")||!offer||!value("slots")||!!pending||mutationInFlight;
    $("assign").disabled=busyButtons.has("assign")||!org?.is_owner||!catalogReady||!value("staff")||!value("service");
    $("refreshAccess").disabled=busyButtons.has("refreshAccess")||!org?.is_owner||!catalogReady||!value("staff");
    $("grant").disabled=busyButtons.has("grant")||accessWrite||!staffAccess?.can_grant;
    $("revoke").hidden=!staffAccess?.can_revoke;
    $("revoke").disabled=busyButtons.has("revoke")||accessWrite||!staffAccess?.can_revoke;
    editorButtons();
}
function invalidateEditor(){editorRequest++;editor=null;editorButtons();$("editorStatus").textContent="Сначала откройте график.";}
function selectionChanged(){invalidateOffer();invalidateEditor();refreshStaffAccess().catch(report);}
function clearStaffAccess(){accessRequest++;staffAccess=null;$("accessStatus").textContent="";syncControls();}
async function refreshStaffAccess(){
    clearStaffAccess();
    if(!token||!org?.is_owner||!catalogReady||!value("staff"))return;
    const c=context(), request=accessRequest, orgId=org.id, staffId=selected("staff");
    const check=()=>{guard(c,"org");if(request!==accessRequest||org?.id!==orgId||selected("staff")!==staffId)throw new StaleContext();};
    $("accessStatus").textContent="Загрузка доступа…";
    let data;
    try{data=await api(staffPath("/access"));check();}
    catch(e){check();$("accessStatus").textContent="Не удалось обновить доступ. Обновите состояние.";throw e;}
    if(data.organization_id!==orgId||data.staff_id!==staffId)throw Error("Несовпадение выбранного сотрудника");
    staffAccess=Object.freeze(data);
    const statuses={unlinked:"Профиль не связан",not_granted:"Доступ не выдан",active:"Доступ действует",revoked:"Доступ отозван",unavailable:"Доступ недоступен"};
    $("accessStatus").textContent=data.staff_name+" · "+(statuses[data.status]||"Неизвестное состояние");
    syncControls();
}
async function changeStaffAccess(revoke){
    if(accessWrite||!staffAccess||(revoke?!staffAccess.can_revoke:!staffAccess.can_grant))throw Error("Обновите состояние доступа выбранного мастера");
    const snap=staffAccess,c=context(),target=staffPath(revoke?"/revoke-access":"/grant-own-schedule");
    if(snap.organization_id!==org?.id||snap.staff_id!==selected("staff"))throw new StaleContext();
    if(revoke&&!window.confirm("Отозвать доступ сотрудника «"+snap.staff_name+"» в организации «"+org.name+"»?"))return;
    guard(c,"selection");
    accessWrite=true;clearStaffAccess();
    const currentTarget=()=>org?.is_owner&&org.id===snap.organization_id&&catalogReady&&String(snap.staff_id)===value("staff");
    let refreshed=true;
    try{
        const body={profile_id:snap.profile_id};if(revoke)body.member_id=snap.member_id;
        await api(target,"POST",body);
    }catch(e){guard(c,"selection");throw e;}
    finally{
        accessWrite=false;syncControls();
        if(currentTarget()){
            try{await refreshStaffAccess();}
            catch(e){refreshed=false;}
        }
    }
    guard(c,"selection");
    note((revoke?"Доступ отозван":"Мастер получил доступ к своему расписанию")+(refreshed?"":"; обновите состояние доступа"));
}
function option(select,val,label){const node=document.createElement("option");node.value=String(val);node.textContent=label;select.append(node);}
function format(utc,tz=org?.timezone||"UTC"){try{return new Intl.DateTimeFormat("ru-RU",{timeZone:tz,dateStyle:"short",timeStyle:"short"}).format(new Date(utc));}catch{return utc;}}
function isoDay(tz){const parts=new Intl.DateTimeFormat("en-CA",{timeZone:tz,year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(Date.now());const get=t=>parts.find(p=>p.type===t).value;const d=new Date(get("year")+"-"+get("month")+"-"+get("day")+"T00:00:00Z");d.setUTCDate(d.getUTCDate()+1);return d.toISOString().slice(0,10);}
async function api(url,method="GET",body){
    if(!token)throw Error("Войдите в тестовый профиль");
    const epoch=authEpoch;
    let r;try{r=await fetch("/api/v2/"+url,{method,headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body),cache:"no-store",signal:AbortSignal.timeout(15000)});}catch(e){if(epoch!==authEpoch)throw new StaleContext();throw e;}
    const data=await r.json();if(epoch!==authEpoch)throw new StaleContext();
    if(!r.ok){
        const errors={overlap:"Время уже занято",offer_changed:"Условия изменились. Подтвердите заново",offer_unavailable:"Предложение больше недоступно",forbidden:"Нет доступа",stale_version:"Запись уже изменилась",stale_staff_access:"Назначение сотрудника изменилось. Обновите состояние доступа.",existing_membership_requires_review:"Назначение уже существует. Обновите состояние; восстановление доступа не предусмотрено.",stale_schedule:"Другой пользователь изменил график. Ваши значения сохранены. Обновите снимок без сброса введённого.",outside_schedule:"Время вне графика",outside_booking_window:"Время вне допустимого периода",schedule_conflict:"Сначала перенесите или отмените конфликтующую запись",unauthenticated:"Недействительный тестовый вход",cancellation_window:"Слишком поздно для отмены/переноса"};
        const e=Error(errors[data.error]||("Ошибка "+r.status+" · "+(data.error||"неизвестно")));e.status=r.status;e.code=data.error;e.offer=data.offer;throw e;
    }
    return data;
}
function bind(id,fn){$(id).addEventListener("click",async()=>{if(busyButtons.has(id))return;const btn=$(id);busyButtons.add(id);btn.disabled=true;try{await fn();}catch(e){report(e);}finally{busyButtons.delete(id);btn.disabled=false;syncControls();}});}
function row(container,primary,detail,status){const r=document.createElement("div");r.className="row";const text=document.createElement("div");const title=document.createElement("strong");title.textContent=primary;const small=document.createElement("small");small.textContent=detail;text.append(title,small);r.append(text);if(status){const st=document.createElement("span");st.className="state "+(status==="cancelled"?"cancelled":"");st.textContent=status==="cancelled"?"Отменена":status==="confirmed"?"Подтверждена":status;r.append(st);}container.append(r);return r;}
function action(parent,label,fn,style="secondary",needsCatalog=false){
    const button=document.createElement("button");
    button.className=style;
    button.textContent=label;
    if(needsCatalog){
        button.dataset.needsCatalog="";
        button.disabled=!catalogReady;
    }
    button.addEventListener("click",async()=>{
        button.setAttribute("aria-busy","true");
        button.disabled=true;
        try{await fn();}catch(e){report(e);}
        finally{
            button.removeAttribute("aria-busy");
            button.disabled=needsCatalog&&!catalogReady;
        }
    });
    parent.append(button);
}
function resetPager(k){const p=pagers[k];p.serial++;p.cursor=null;p.stack=[];p.next=null;$(k+"Prev").hidden=true;$(k+"Next").hidden=true;$(k+"PageInfo").textContent="";}
function pageInfo(k,count){const p=pagers[k];$(k+"Prev").hidden=p.stack.length===0;$(k+"Next").hidden=p.next===null;$(k+"PageInfo").textContent="Страница "+(p.stack.length+1)+" · "+count+" строк";}
function pageUrl(url,cursor){const q=new URLSearchParams({limit:"50"});if(cursor)q.set("cursor",cursor);return url+(url.includes("?")?"&":"?")+q;}
async function loadPage(k,url,cursor,stack,check,render){
    const p=pagers[k];const serial=++p.serial;
    $(k+"Prev").hidden=true;$(k+"Next").hidden=true;$(k+"PageInfo").textContent="Загрузка…";
    let page;try{page=await api(pageUrl(url,cursor));}catch(e){check();if(serial!==p.serial)throw new StaleContext();throw e;}
    check();if(serial!==p.serial)throw new StaleContext();
    p.cursor=cursor;p.stack=stack;p.next=page.next_cursor;
    await render(page.items,()=>{check();if(serial!==p.serial)throw new StaleContext();});
    if(serial!==p.serial)throw new StaleContext();pageInfo(k,page.items.length);
}
function targetPage(k,direction){const p=pagers[k];if(direction==="next"&&p.next!==null)return [p.next,[...p.stack,p.cursor]];if(direction==="prev"&&p.stack.length)return [p.stack.at(-1),p.stack.slice(0,-1)];return [null,[]];}
async function reloadOrgs(preferred=org?.id,direction=null){
    if(!direction)resetPager("org");const [cursor,stack]=targetPage("org",direction);
    const c=context();await loadPage("org","organizations",cursor,stack,()=>guard(c,"org"),async(items,check)=>{
        let pinned=null;
        if(preferred&&!items.some(o=>o.id===preferred)){try{pinned=await api("organizations/"+preferred);}catch(e){if(e.status!==404)throw e;}check();}
        organizations=pinned?[pinned,...items]:items;clear("org");option($("org"),"","Выберите организацию");
        for(const o of organizations)option($("org"),o.id,o.name+" · "+o.timezone);
        if(preferred&&organizations.some(o=>o.id===preferred))$("org").value=String(preferred);
        else if(organizations.length===1&&cursor===null&&pagers.org.next===null)$("org").value=String(organizations[0].id);
        await chooseOrg();
    });
}
async function chooseOrg(){
    orgEpoch++;catalogReady=false;selectionChanged();org=organizations.find(o=>String(o.id)===value("org"))||null;
    catalog=null;catalogRequest++;syncControls();$("ownerPanel").hidden=!org?.is_owner;$("cardsPanel").hidden=!org?.is_owner;
    resetPager("calendar");resetPager("cards");for(const id of ["slots","staff","service","calendar","cards"])clear(id);
    if(!org)return;const c=context();$("day").value=isoDay(org.timezone);
    await reloadCatalog();guard(c,"org");if(org.is_owner)await cards();
}
async function reloadCatalog(){
    if(!org)return;const c=context(),requestId=++catalogRequest;catalogReady=false;clearStaffAccess();syncControls();
    let data;try{data=await api(path("/catalog"));}catch(e){guard(c,"org");if(requestId!==catalogRequest)throw new StaleContext();throw e;}
    guard(c,"org");if(requestId!==catalogRequest)throw new StaleContext();
    const s=value("staff"),v=value("service");
    catalog=data;clear("staff");clear("service");
    for(const item of catalog.staff)option($("staff"),item.id,item.display_name);
    for(const item of catalog.services)option($("service"),item.id,item.name+" · "+item.duration_minutes+" мин · "+formatPrice(item.price_kopecks_text||item.price_kopecks));
    if(catalog.staff.some(x=>String(x.id)===s))$("staff").value=s;
    if(catalog.services.some(x=>String(x.id)===v))$("service").value=v;
    catalogReady=true;selectionChanged();syncControls();
}

async function available(){
    invalidateOffer();if(!org)return;const c=context();
    const query=new URLSearchParams({staff_id:selected("staff"),service_id:selected("service"),day:value("day")});
    let result;try{result=await api(path("/availability?"+query));}catch(e){guard(c,"selection");throw e;}guard(c,"selection");
    offer=result.offer;for(const at of result.starts)option($("slots"),at,format(at));
    $("offerDetails").textContent="Условия: "+terms(offer);syncControls();
    note(result.starts.length?"Свободных вариантов: "+result.starts.length:"Свободного времени нет");
}
async function availableForMove(b){
    if(org?.id!==b.organization_id)throw Error("Выберите организацию этой записи");
    if(!catalogReady)throw Error("Сначала обновите каталог");
    if(!catalog.staff.some(x=>x.id===b.staff_id)||!catalog.services.some(x=>x.id===b.service_id))throw Error("Мастер или услуга больше недоступны");
    $("staff").value=String(b.staff_id);$("service").value=String(b.service_id);selectionChanged();
    const c=context(),query=new URLSearchParams({day:value("day"),version:b.version});
    let result;try{result=await api(path("/bookings/"+b.id+"/reschedule-options?"+query));}catch(e){guard(c,"selection");throw e;}guard(c,"selection");
    moveOffer=result;for(const start of result.starts)option($("slots"),start,format(start));
    $("offerDetails").textContent="Перенос по исходным условиям: "+formatPrice(result.price_kopecks)+" · "+result.duration_minutes+" мин. Выберите время и нажмите «Перенести».";
    syncControls();note(result.starts.length?"Вариантов переноса: "+result.starts.length:"Свободного времени для переноса нет");
}
async function calendar(direction=null){
    if(!direction)resetPager("calendar");clear("calendar");if(!org)return;
    const c=context(),[cursor,stack]=targetPage("calendar",direction),view=value("calendarView");
    try{await loadPage("calendar",path("/calendar?view="+view),cursor,stack,()=>guard(c,"org"),async events=>{
        if(!events.length)row($("calendar"),"Нет записей","");for(const b of events)row($("calendar"),format(b.starts_at)+" — "+format(b.ends_at),b.client_name||b.label||"Занято",b.status);
    });}catch(e){if(e instanceof StaleContext)throw e;guard(c,"org");clear("calendar");resetPager("calendar");row($("calendar"),e.message,"");}
}
async function mine(direction=null){
    if(!direction)resetPager("mine");clear("mine");const c=context(),[cursor,stack]=targetPage("mine",direction),view=value("mineView");
    await loadPage("mine","me/bookings?view="+view,cursor,stack,()=>guard(c,"auth"),async all=>{
        if(!all.length)row($("mine"),"Нет записей","");
        for(const b of all){
            const r=row($("mine"),org?.id===b.organization_id?format(b.starts_at):b.starts_at,b.client_name+" · версия "+b.version+" · "+formatPrice(b.service_price_kopecks_text||b.service_price_kopecks)+" · "+b.service_duration_minutes+" мин",b.status);
            const actions=document.createElement("div");actions.className="actions";r.append(actions);
            const principalEpoch=authEpoch;
            const ownAction=()=>{if(principalEpoch!==authEpoch)throw new StaleContext();};
            if(view==="upcoming"&&b.status==="confirmed"){
                action(actions,"Подобрать время переноса",async()=>{ownAction();await availableForMove(b);},"secondary",true);
                action(actions,"Перенести",async()=>{ownAction();if(org?.id!==b.organization_id||!moveOffer||moveOffer.booking_id!==b.id||moveOffer.version!==b.version||!value("slots"))throw Error("Сначала подберите время переноса для этой записи");await bookingMutation("organizations/"+b.organization_id+"/bookings/"+b.id+"/reschedule",{version:b.version,starts_at:value("slots")},"Запись перенесена");});
                action(actions,"Отменить",async()=>{ownAction();await bookingMutation("organizations/"+b.organization_id+"/bookings/"+b.id+"/cancel",{version:b.version},"Запись отменена");},"danger");
            }
            action(actions,"История",async()=>{ownAction();const list=await api("organizations/"+b.organization_id+"/bookings/"+b.id+"/history");ownAction();note("История: "+list.map(x=>x.kind+" v"+x.version).join(" → "));});
        }
    });
}
async function cards(direction=null){
    if(!direction)resetPager("cards");clear("cards");if(!org?.is_owner)return;
    const c=context(),[cursor,stack]=targetPage("cards",direction);
    await loadPage("cards",path("/clients"),cursor,stack,()=>guard(c,"org"),async items=>{
        if(!items.length)row($("cards"),"Нет клиентских карточек","");for(const card of items)row($("cards"),card.display_name,"Телефон: "+(card.phone||"не указан"));
    });
}
async function bookingMutation(url,payload,message){
    if(pending||mutationInFlight)throw Error("Сначала повторите запрос с неизвестным результатом");
    pending={url,payload:{...payload,operation_id:crypto.randomUUID()},context:context(),message};syncControls();
    await retryMutation(false);
}
async function retryMutation(retry=true){
    if(!pending||mutationInFlight)throw Error("Запрос уже выполняется или завершён");
    mutationInFlight=true;$("retryBooking").hidden=true;
    const request=pending;let result;
    try{result=await api(request.url,"POST",request.payload);pending=null;}
    catch(e){
        if(e.status>=400&&e.status<500){
            pending=null;
            if((e.code==="offer_changed"||e.code==="offer_unavailable")&&same(request.context)){
                invalidateOffer();
                $("offerDetails").textContent=e.offer?("Новые условия: "+terms(e.offer)+". Получите свободное время и подтвердите заново."):"Предложение недоступно. Обновите каталог.";
            }
            throw e;
        }
        $("retryBooking").hidden=false;
        throw Error("Результат запроса неизвестен. Повторите тот же запрос кнопкой ниже.");
    }finally{mutationInFlight=false;syncControls();}
    // Response was authoritative. A failed subsequent read must not suggest
    // that the mutation failed or cause the operation to be reissued.
    if(result.status==="cancelled")$("mineView").value="history";else $("mineView").value="upcoming";
    try{await mine();if(same(request.context)&&org)await available();}
    catch(e){if(!(e instanceof StaleContext)){note("Операция подтверждена; обновите список и свободное время.");return;}}
    if(same(request.context,"auth"))note(retry?"Результат запроса подтверждён":request.message);
}
function kopecks(raw){const parts=raw.trim().replace(",",".").match(/^(\d+)(?:\.(\d{1,2}))?$/);if(!parts)throw Error("Укажите цену в рублях, не более двух знаков после точки");const result=BigInt(parts[1])*100n+BigInt((parts[2]||"").padEnd(2,"0"));if(result>BigInt(Number.MAX_SAFE_INTEGER))throw Error("Слишком большая сумма для тестовой формы");return Number(result);}
function minutes(hhmm){if(!/^\d\d:\d\d$/.test(hhmm))throw Error("Укажите время");const [h,m]=hhmm.split(":").map(Number);return h*60+m;}
function hhmm(n){return String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0");}
function weekday(){const d=new Date(value("day")+"T00:00:00Z").getUTCDay();return d===0?7:d;}
async function loadEditor(preserve){
    const c=context(),requestId=++editorRequest,weeklyPath=staffPath("/schedule"),exceptionsPath=staffPath("/exceptions/"+value("day"));
    let weekly,exceptions;try{[weekly,exceptions]=await Promise.all([api(weeklyPath),api(exceptionsPath)]);}catch(e){guard(c,"selection");if(requestId!==editorRequest)throw new StaleContext();throw e;}guard(c,"selection");if(requestId!==editorRequest)throw new StaleContext();
    if(weekly.version!==exceptions.version)throw Error("График изменился при загрузке. Повторите обновление.");
    const entries=weekly.weekly.filter(x=>x.weekday===weekday());
    if(!preserve){$("from").value=entries.length?hhmm(entries[0].start_minute):"09:00";$("to").value=entries.length&&entries[0].end_minute<1440?hhmm(entries[0].end_minute):"18:00";}
    // Native time input cannot represent 24:00. Do not silently overwrite it
    // or a day containing multiple intervals with the single-interval form.
    const unsupported=entries.length>1||entries.some(x=>x.end_minute===1440);
    editor={context:c,version:weekly.version,weekly:weekly.weekly,changes:exceptions.changes,multiple:unsupported,weeklyPath,exceptionsPath};
    const hours=entries.map(x=>hhmm(x.start_minute)+"–"+hhmm(x.end_minute)).join(", ")||"нет интервалов";
    const changes=exceptions.changes.map(x=>x.kind==="closed"?"закрыта":x.kind+" "+hhmm(x.start_minute)+"–"+hhmm(x.end_minute)).join(", ")||"нет";
    $("editorStatus").textContent="Версия "+weekly.version+" · график "+hours+" · исключения: "+changes+(unsupported?" · Эту сложную неделю нельзя заменить формой одного интервала.":"")+(preserve?" · Ваши введённые значения сохранены; проверьте перед сохранением.":"");
    editorButtons();note(preserve?"Снимок обновлён, введённые значения сохранены":"График открыт");
}
function getEditor(){if(!catalogReady||!editor)throw Error("Сначала откройте график");guard(editor.context,"org");if(editor.exceptionsPath!==staffPath("/exceptions/"+value("day")))throw Error("Сначала откройте график выбранного мастера и даты");return editor;}
async function writeWeekly(){
    const snap=getEditor();if(snap.multiple)throw Error("Сложный график не помещается в форму одного интервала");
    const d=weekday();
    try{await api(snap.weeklyPath,"PUT",{version:snap.version,intervals:[...snap.weekly.filter(x=>x.weekday!==d),{weekday:d,start_minute:minutes(value("from")),end_minute:minutes(value("to"))}]});}
    catch(e){guard(snap.context,"org");if(editor!==snap)throw new StaleContext();throw e;}
    guard(snap.context,"org");if(editor!==snap)throw new StaleContext();invalidateEditor();invalidateOffer();note("График сохранён");
}
async function writeExceptions(changes,snap=getEditor()){
    try{await api(snap.exceptionsPath,"PUT",{version:snap.version,changes});}
    catch(e){guard(snap.context,"org");if(editor!==snap)throw new StaleContext();throw e;}
    guard(snap.context,"org");if(editor!==snap)throw new StaleContext();invalidateEditor();invalidateOffer();note("Исключения сохранены");
}
bind("login",async()=>{
    if(pending||mutationInFlight)throw Error("Сначала выясните результат записи");
    authEpoch++;orgEpoch++;catalogReady=false;catalogRequest++;selectionChanged();org=null;catalog=null;organizations=[];
    for(const k of Object.keys(pagers))resetPager(k);
    for(const id of ["orgName","staffName","serviceName","staffProof","clientName","phone"])$(id).value="";
    for(const id of ["org","staff","service","slots","mine","calendar","cards"])clear(id);
    token=value("token");$("token").value="";$("workspace").hidden=true;
    $("mineView").value="upcoming";$("calendarView").value="upcoming";
    await reloadOrgs(null);await mine();$("workspace").hidden=false;note("Тестовый профиль подключён");
});
bind("refreshOrgs",()=>reloadOrgs());bind("orgNext",()=>reloadOrgs(org?.id,"next"));bind("orgPrev",()=>reloadOrgs(org?.id,"prev"));
$("org").addEventListener("change",()=>chooseOrg().catch(report));
for(const id of ["staff","service","day"])$(id).addEventListener("change",selectionChanged);$("slots").addEventListener("change",syncControls);
$("mineView").addEventListener("change",()=>mine().catch(report));$("calendarView").addEventListener("change",()=>calendar().catch(report));
bind("newOrg",async()=>{const c=context();const o=await api("organizations","POST",{name:value("orgName"),timezone:value("tz")});guard(c,"auth");await reloadOrgs(o.id);note("Организация создана");});
bind("newStaff",async()=>{const c=context();await api(path("/staff"),"POST",{name:value("staffName"),accepted_link:value("staffProof")||null});guard(c,"org");$("staffProof").value="";await reloadCatalog();note("Мастер добавлен");});
bind("newService",async()=>{const c=context();await api(path("/services"),"POST",{name:value("serviceName"),duration_minutes:Number(value("duration")),price_kopecks:kopecks(value("price"))});guard(c,"org");await reloadCatalog();note("Услуга добавлена");});
bind("assign",async()=>{const c=context(),target=staffPath("/services"),body={service_id:selected("service")};try{await api(target,"PUT",body);}catch(e){guard(c,"selection");throw e;}guard(c,"selection");await reloadCatalog();note("Услуга назначена");});
bind("refreshAccess",refreshStaffAccess);
bind("grant",()=>changeStaffAccess(false));
bind("revoke",()=>changeStaffAccess(true));
bind("loadSchedule",()=>loadEditor(false));bind("refreshSchedule",()=>loadEditor(true));
bind("saveSchedule",writeWeekly);bind("closeDay",()=>writeExceptions([{kind:"closed"}]));bind("openDay",()=>writeExceptions([]));
bind("saveException",()=>{const snap=getEditor();if(snap.changes.some(x=>x.kind==="closed"))throw Error("Сначала явно снимите закрытие даты");return writeExceptions([...snap.changes,{kind:value("exceptionKind"),start_minute:minutes(value("exceptionFrom")),end_minute:minutes(value("exceptionTo"))}],snap);});
bind("availability",available);bind("refreshCatalog",reloadCatalog);
bind("book",async()=>{if(!value("slots")||!offer)throw Error("Сначала получите условия и выберите свободное время");await bookingMutation(path("/bookings"),{staff_id:selected("staff"),service_id:selected("service"),starts_at:value("slots"),client_name:value("clientName"),client_phone:value("phone")||null,offer_token:offer.token},"Запись создана");});
bind("retryBooking",()=>retryMutation(true));
bind("refreshMine",()=>mine());bind("minePrev",()=>mine("prev"));bind("mineNext",()=>mine("next"));
bind("refreshCalendar",()=>calendar());bind("calendarPrev",()=>calendar("prev"));bind("calendarNext",()=>calendar("next"));
bind("refreshCards",()=>cards());bind("cardsPrev",()=>cards("prev"));bind("cardsNext",()=>cards("next"));

syncControls();
