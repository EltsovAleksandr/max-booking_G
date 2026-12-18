// Мини-апп «Запись» — клиентская логика (MVP).


const params = new URLSearchParams(location.search);
const API_BASE = "";
const state = { token: null, uid: null, isOwner: false, ownerId: null,
                businessId: null, services: [], slots: [] };

async function api(path, options = {}) {
  const res = await fetch(API_BASE + path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(state.token ? { Authorization: "Bearer " + state.token } : {}),
      ...(options.headers || {}),
    },
  });
  if (!res.ok) {
    let msg = "Ошибка " + res.status;
    try { msg = (await res.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return res.json();
}

async function getInitData() {
  if (window.WebApp?.initData) return window.WebApp.initData;
  if (params.get("debug_uid")) return "uid=" + params.get("debug_uid");
  return "";
}

function show(el) { el.classList.remove("hidden"); }
function hide(el) { el.classList.add("hidden"); }

function switchTab(name) {
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tab-page").forEach(p => p.classList.add("hidden"));
  show(document.getElementById("tab-" + name));
}

async function init() {
  try {
    const initData = await getInitData();
    let body = { init_data: initData };
    if (initData.startsWith("uid=")) body = { debug_uid: Number(initData.slice(4)) };
    const auth = await api("/api/auth", { method: "POST", body: JSON.stringify(body) });
    state.token = auth.token;
    state.uid = auth.user_id;
    state.isOwner = auth.role === "owner";

    const me = await api("/api/me");
    state.ownerId = me.owner_id;
    if (me.is_owner) {
      document.querySelectorAll(".owner-only").forEach(el => el.classList.remove("hidden"));
      document.getElementById("business-name").value = me.business_name || "";
      if (me.subscription_until) {
        const until = new Date(me.subscription_until + "Z");
        document.getElementById("sub-info").textContent = (until > new Date()
          ? "Подписка до " : "Подписка истекла ") + until.toLocaleString("ru-RU");
      }
    }

    hide(document.getElementById("screen-loading"));
    show(document.getElementById("app"));
    if (state.isOwner) switchTab("owner"); else switchTab("client");

    bindEvents();
    if (state.isOwner) { loadOwnerData(); }
    else { loadOwners(); }
  } catch (e) {
    hide(document.getElementById("screen-loading"));
    show(document.getElementById("screen-error"));
    document.getElementById("error-text").textContent = e.message;
  }
}

/* ---------- Клиент ---------- */

async function loadOwners() {
  const owners = await api("/api/owners");
  const box = document.getElementById("owners-list");
  box.innerHTML = "";
  if (!owners.length) { box.innerHTML = "<p class='muted'>Пока нет зарегистрированных бизнесов.</p>"; return; }
  for (const o of owners) {
    const el = document.createElement("button");
    el.className = "item";
    el.textContent = o.name;
    el.onclick = () => openBusiness(o.id, o.name);
    box.appendChild(el);
  }
}

function backToOwners() {
  show(document.getElementById("client-step-1"));
  hide(document.getElementById("client-step-2"));
  hide(document.getElementById("client-step-3"));
}

async function openBusiness(id, name) {
  state.businessId = id;
  document.getElementById("owner-title").textContent = name;
  hide(document.getElementById("client-step-1"));
  show(document.getElementById("client-step-2"));
  const services = await api("/api/owners/" + id + "/services");
  const box = document.getElementById("services-list");
  box.innerHTML = "";
  if (!services.length) box.innerHTML = "<p class='muted'>Услуг пока нет.</p>";
  for (const s of services) {
    const el = document.createElement("div");
    el.className = "item";
    el.innerHTML = "<b>" + esc(s.title) + "</b>" + (s.price ? " — " + s.price + " ₽" : "");
    box.appendChild(el);
  }
  document.getElementById("slot-date").value = new Date().toISOString().slice(0, 10);
  document.getElementById("slot-date").onchange = loadSlots;
  loadSlots();
}

async function loadSlots() {
  const d = document.getElementById("slot-date").value;
  if (!d || !state.businessId) return;
  const slots = await api("/api/slots?owner_id=" + state.businessId + "&date=" + d);
  const box = document.getElementById("slots-list");
  box.innerHTML = "";
  if (!slots.length) box.innerHTML = "<p class='muted'>На эту дату свободного времени нет.</p>";
  for (const s of slots) {
    const el = document.createElement("button");
    el.className = "item slot";
    el.textContent = s.time + (s.service_title ? " · " + s.service_title : "");
    el.onclick = () => openBookingForm(s);
    box.appendChild(el);
  }
}

function backToSlots() {
  show(document.getElementById("client-step-2"));
  hide(document.getElementById("client-step-3"));
}

function openBookingForm(slot) {
  state.slots = slot;
  document.getElementById("booking-slot").textContent =
    new Date(document.getElementById("slot-date").value).toLocaleDateString("ru-RU") + " в " + slot.time;
  hide(document.getElementById("client-step-2"));
  show(document.getElementById("client-step-3"));
}

async function submitBooking() {
  const name = document.getElementById("client-name").value.trim();
  const phone = document.getElementById("client-phone").value.trim();
  if (!name || !phone) { alert("Заполните имя и телефон"); return; }
  try {
    const r = await api("/api/bookings", {
      method: "POST",
      body: JSON.stringify({ slot_id: state.slots.id, service_id: state.slots.service_id, client_name: name, client_phone: phone }),
    });
    alert("Записали! " + r.date + " в " + r.time);
    backToOwners();
  } catch (e) {
    alert(e.message);
    loadSlots();
    backToSlots();
  }
}

async function loadMyBookings() {
  const rows = await api("/api/my/bookings");
  const box = document.getElementById("my-bookings");
  box.innerHTML = "";
  if (!rows.length) { box.innerHTML = "<p class='muted'>Записей пока нет.</p>"; return; }
  for (const r of rows) {
    const el = document.createElement("div");
    el.className = "item";
    el.innerHTML = "<b>" + r.date + " в " + r.time + "</b><br>" +
      esc(r.business || "") + (r.service ? " · " + esc(r.service) : "");
    box.appendChild(el);
  }
}

/* ---------- Владелец ---------- */

async function loadOwnerData() {
  const services = await api("/api/my/services");
  const box = document.getElementById("owner-services");
  const sel = document.getElementById("slot-service");
  box.innerHTML = "";
  sel.innerHTML = "<option value=''>— без привязки к услуге —</option>";
  for (const s of services) {
    const el = document.createElement("div");
    el.className = "item row-between";
    el.innerHTML = "<span><b>" + esc(s.title) + "</b>" + (s.price ? " — " + s.price + " ₽" : "") +
      "</span><button class='mini-btn' data-id='" + s.id + "'>" + (s.active ? "Скрыть" : "Вернуть") + "</button>";
    el.querySelector("button").onclick = async () => {
      await api("/api/my/services/" + s.id + "?active=" + (!s.active), { method: "PATCH" });
      loadOwnerData();
    };
    box.appendChild(el);
    const opt = document.createElement("option");
    opt.value = s.id; opt.textContent = s.title;
    sel.appendChild(opt);
  }
  const today = new Date().toISOString().slice(0, 10);
  if (!document.getElementById("slot-date-owner").value) document.getElementById("slot-date-owner").value = today;
  if (!document.getElementById("bookings-date").value) document.getElementById("bookings-date").value = today;
  loadOwnerBookings();
}

async function saveBusinessName() {
  const name = document.getElementById("business-name").value.trim();
  if (!name) { alert("Введите название"); return; }
  await api("/api/owner/profile", { method: "POST", body: JSON.stringify({ business_name: name }) });
  alert("Сохранено");
}

async function addService() {
  const title = document.getElementById("svc-title").value.trim();
  if (!title) { alert("Введите название услуги"); return; }
  await api("/api/my/services", {
    method: "POST",
    body: JSON.stringify({
      title: title,
      price: Number(document.getElementById("svc-price").value || 0),
      duration_min: Number(document.getElementById("svc-duration").value || 60),
    }),
  });
  document.getElementById("svc-title").value = "";
  loadOwnerData();
}

async function addSlots() {
  const d = document.getElementById("slot-date-owner").value;
  const times = document.getElementById("slot-times").value.split(",").map(x => x.trim()).filter(Boolean);
  const serviceId = document.getElementById("slot-service").value;
  if (!d || !times.length) { alert("Укажите дату и время"); return; }
  const r = await api("/api/my/slots", {
    method: "POST",
    body: JSON.stringify({ date: d, times: times, service_id: serviceId ? Number(serviceId) : null }),
  });
  document.getElementById("slot-times").value = "";
  alert("Создано слотов: " + r.created);
}

async function loadOwnerBookings() {
  const d = document.getElementById("bookings-date").value;
  if (!d) return;
  const rows = await api("/api/owner/bookings?date=" + d);
  const box = document.getElementById("owner-bookings");
  box.innerHTML = "";
  if (!rows.length) { box.innerHTML = "<p class='muted'>Записей на эту дату нет.</p>"; return; }
  for (const r of rows) {
    const el = document.createElement("div");
    el.className = "item";
    el.innerHTML = "<b>" + r.time + "</b> — " + esc(r.client) + ", " + esc(r.phone) +
      (r.service ? " · " + esc(r.service) : "");
    box.appendChild(el);
  }
}

/* ---------- утилиты ---------- */

function esc(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function bindEvents() {
  document.querySelectorAll(".tab").forEach(t => {
    t.addEventListener("click", () => {
      switchTab(t.dataset.tab);
      if (t.dataset.tab === "my") loadMyBookings();
      if (t.dataset.tab === "owner") loadOwnerData();
    });
  });
  document.getElementById("book-btn").onclick = submitBooking;
  document.getElementById("save-name-btn").onclick = saveBusinessName;
  document.getElementById("add-service-btn").onclick = addService;
  document.getElementById("add-slots-btn").onclick = addSlots;
  document.getElementById("bookings-date").onchange = loadOwnerBookings;
}

init();
