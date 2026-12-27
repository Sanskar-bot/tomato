// Tomato Live front end. Plain JavaScript, no build step. Hash routes: #/, #/customer, #/restaurant, #/rider, #/ops
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const view = $("#view");
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
const STATUS_WORDS = { PLACED: "Order placed", ACCEPTED: "Being cooked", READY: "Ready for pickup", PICKED_UP: "On the way", DELIVERED: "Delivered", CANCELLED: "Cancelled" };
const STEPS = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"];
let cleanup = [];  // timers and streams to stop when the screen changes

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "₹" + Number(n).toFixed(0);
const ago = (sec) => sec < 60 ? `${Math.round(sec)} s ago` : `${Math.round(sec / 60)} min ago`;
const fmtTime = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
const meters = (m) => m < 1000 ? `${Math.round(m / 10) * 10} m` : `${(m / 1000).toFixed(1)} km`;
function every(ms, fn) { fn(); const id = setInterval(fn, ms); cleanup.push(() => clearInterval(id)); }
function banner(text) { const b = $("#banner"); b.textContent = text || ""; b.hidden = !text; }

// ---------- API ----------
const session = {
  get(role) { try { return JSON.parse(localStorage.getItem("tl_" + role)); } catch { return null; } },
  set(role, v) { try { localStorage.setItem("tl_" + role, JSON.stringify(v)); } catch {} },
};
async function api(path, { method = "GET", body, role, headers = {} } = {}) {
  const s = role && session.get(role);
  const slow = setTimeout(() => banner("The server is waking up. This can take up to a minute on the free plan…"), 3500);
  try {
    const res = await fetch(path, {
      method, headers: { "Content-Type": "application/json", ...(s ? { Authorization: "Bearer " + s.token } : {}), ...headers },
      body: body ? JSON.stringify(body) : undefined,
    });
    banner("");
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && role) { localStorage.removeItem("tl_" + role); }
    if (!res.ok) throw Object.assign(new Error(data.error?.message || `Request failed (${res.status})`), { code: data.error?.code, status: res.status });
    return data;
  } finally { clearTimeout(slow); }
}
async function login(role) {
  const s = session.get(role);
  if (s) return s;
  const data = await api("/api/auth/demo", { method: "POST", body: { role } });
  session.set(role, { token: data.token, user: data.user });
  return session.get(role);
}
function showError(el, err, retry) {
  el.innerHTML = `<div class="error"><span>${esc(err.message)}</span>${retry ? '<button class="small ghost" type="button">Retry</button>' : ""}</div>`;
  if (retry) $("button", el).onclick = retry;
}
const loader = (text = "Loading…") => `<div class="loader"><div class="road"><div class="scooter"></div></div><span>${esc(text)}</span></div>`;

// ---------- Maps ----------
function makeMap(el, center, zoom = 14) {
  const map = L.map(el, { zoomControl: true, attributionControl: true }).setView(center, zoom);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  cleanup.push(() => map.remove());
  return map;
}
const pinIcon = (cls) => L.divIcon({ className: "", html: `<div class="pin ${cls}"></div>`, iconSize: [16, 16] });
const riderIcon = () => L.divIcon({ className: "rider-icon", html: '<div class="arrow"></div>', iconSize: [28, 28] });

// Glide a marker to its new position over ~5 s (the ping interval). Snap on big jumps or reduced motion.
function glider(marker) {
  let raf = null;
  cleanup.push(() => cancelAnimationFrame(raf));
  return (lat, lng, heading) => {
    const from = marker.getLatLng();
    const el = marker.getElement()?.querySelector(".arrow");
    if (el && heading != null) el.style.transform = `rotate(${heading - 45 + 180}deg)`;
    const far = from.distanceTo([lat, lng]) > 1000;
    cancelAnimationFrame(raf);
    if (reduceMotion || far) { marker.setLatLng([lat, lng]); return; }
    const start = performance.now(), dur = 4800;
    const stepFn = (now) => {
      const t = Math.min(1, (now - start) / dur);
      marker.setLatLng([from.lat + (lat - from.lat) * t, from.lng + (lng - from.lng) * t]);
      if (t < 1) raf = requestAnimationFrame(stepFn);
    };
    raf = requestAnimationFrame(stepFn);
  };
}

// ---------- Landing ----------
async function landing() {
  view.innerHTML = `
    <section class="hero">
      <div>
        <h1>Know where your food is, and why.</h1>
        <p class="lead">Tomato Live matches every ready order to the nearest free rider, then shows you the ride as it happens. When it's late, it tells you the real reason.</p>
        <button id="order-test" type="button">Order a test meal</button>
        <p class="muted" style="margin-top:10px">Or open a role: <a href="#/restaurant">restaurant</a> · <a href="#/rider">rider</a> · <a href="#/ops">ops</a></p>
      </div>
      <div class="map" id="city"><span class="demo-label">Demo simulation · bot riders</span></div>
    </section>
    <section class="how">
      <div><span>1</span><h3>You order</h3><p class="muted">Pay with the test provider. The restaurant starts only after payment arrives.</p></div>
      <div><span>2</span><h3>Kitchen cooks</h3><p class="muted">When food is ready, dispatch starts. Never inside a web request.</p></div>
      <div><span>3</span><h3>One rider, one offer</h3><p class="muted">The nearest free rider gets 30 seconds. No reply? The next rider gets it.</p></div>
      <div><span>4</span><h3>You watch, and ask</h3><p class="muted">Live map, an ETA range, and support that only says what the data shows.</p></div>
    </section>`;
  $("#order-test").onclick = () => { location.hash = "#/customer"; };
  try {
    const city = await api("/api/public/city");
    const map = makeMap($("#city"), [city.center.lat, city.center.lng], 13);
    city.restaurants.forEach((r) => L.marker([r.lat, r.lng], { icon: pinIcon("rest"), title: r.name }).addTo(map).bindTooltip(r.name));
    const markers = {};
    every(5000, async () => {
      const c = await api("/api/public/city").catch(() => null);
      if (!c) return;
      c.riders.forEach((r) => {
        if (!markers[r.rider_id]) {
          const m = L.marker([r.lat, r.lng], { icon: L.divIcon({ className: "", html: '<div class="bot"></div>', iconSize: [12, 12] }) }).addTo(map);
          markers[r.rider_id] = { m, glide: glider(m) };
        } else markers[r.rider_id].glide(r.lat, r.lng);
      });
    });
  } catch (e) { showError($("#city"), e, landing); }
}

// ---------- Customer ----------
async function customer() {
  view.innerHTML = loader("Getting the menu…");
  let s;
  try { s = await login("customer"); } catch (e) { return showError(view, e, customer); }
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  if (params.get("order")) return trackOrder(Number(params.get("order")));
  const active = await api("/api/orders?active=true", { role: "customer" }).catch(() => ({ orders: [] }));
  const { restaurants } = await api("/api/restaurants");
  const cart = {};
  view.innerHTML = `
    <p class="next"><b>What happens next:</b> pick a dish, place the order, then pay with the test provider.</p>
    ${active.orders.length ? `<div class="panel" style="margin-bottom:16px">You have ${active.orders.length} active order(s): ${active.orders.map((o) => `<a href="#/customer?order=${o.id}">#${o.id} · ${STATUS_WORDS[o.status]}</a>`).join(" · ")}</div>` : ""}
    <div class="grid2">
      <div>${restaurants.map((r) => `
        <section class="rest panel"><h3>${esc(r.name)}</h3>
          ${r.menu.map((m) => `<div class="item"><div>${esc(m.name)}<div class="muted">${money(m.price)}</div></div>
            <div class="qty"><button class="ghost" data-dec="${m.id}" aria-label="Remove one ${esc(m.name)}" type="button">−</button>
            <span id="q${m.id}" aria-live="polite">0</span>
            <button data-inc="${m.id}" data-rest="${r.id}" aria-label="Add one ${esc(m.name)}" type="button">+</button></div></div>`).join("")}
        </section>`).join("")}</div>
      <aside class="cart panel" id="cart"></aside>
    </div>`;
  const prices = Object.fromEntries(restaurants.flatMap((r) => r.menu.map((m) => [m.id, { ...m, rest: r.id, restName: r.name }])));
  let restId = null;
  const renderCart = () => {
    const lines = Object.entries(cart).filter(([, q]) => q > 0);
    const total = lines.reduce((t, [id, q]) => t + prices[id].price * q, 0);
    $("#cart").innerHTML = lines.length
      ? `<h3>Your order · ${esc(prices[lines[0][0]].restName)}</h3>${lines.map(([id, q]) => `<div class="item"><span>${q} × ${esc(prices[id].name)}</span><span>${money(prices[id].price * q)}</span></div>`).join("")}
         <p><b>Total ${money(total)}</b> <span class="muted">(the server recalculates this)</span></p>
         <button id="place" type="button" style="width:100%">Place order</button><div id="place-err"></div>`
      : `<h3>Your order</h3><p class="muted">Empty for now. Tap + on any dish to add it. One restaurant per order.</p>`;
    const btn = $("#place");
    if (btn) btn.onclick = async () => {
      btn.disabled = true; btn.textContent = "Placing…";
      const key = sessionStorage.getItem("tl_pending_key") || crypto.randomUUID();
      sessionStorage.setItem("tl_pending_key", key);  // a retry after a network error reuses the key
      try {
        const order = await api("/api/orders", { method: "POST", role: "customer", headers: { "Idempotency-Key": key },
          body: { restaurant_id: restId, items: lines.map(([id, q]) => ({ menu_item_id: Number(id), quantity: q })) } });
        sessionStorage.removeItem("tl_pending_key");
        location.hash = `#/customer?order=${order.id}`;
      } catch (e) { btn.disabled = false; btn.textContent = "Try again"; showError($("#place-err"), e); }
    };
  };
  const onClick = (ev) => {
    const inc = ev.target.dataset.inc, dec = ev.target.dataset.dec;
    if (inc) {
      if (restId && restId !== Number(ev.target.dataset.rest)) { Object.keys(cart).forEach((k) => { cart[k] = 0; $("#q" + k).textContent = 0; }); }
      restId = Number(ev.target.dataset.rest); cart[inc] = (cart[inc] || 0) + 1; $("#q" + inc).textContent = cart[inc];
    }
    if (dec && cart[dec]) { cart[dec]--; $("#q" + dec).textContent = cart[dec]; }
    if (inc || dec) { sessionStorage.removeItem("tl_pending_key"); renderCart(); }
  };
  view.addEventListener("click", onClick);
  cleanup.push(() => view.removeEventListener("click", onClick));
  renderCart();
}

const NEXT_LINE = {
  PLACED: (o) => o.paid ? "The restaurant will accept your order in a moment." : "Pay to send your order to the kitchen.",
  ACCEPTED: () => "The kitchen is cooking. When it's ready, we'll find the nearest free rider.",
  READY: (o) => o.rider_id ? "Your rider is heading to the restaurant." : "Food is ready. We're offering it to the nearest free rider.",
  PICKED_UP: () => "Your rider has the food and is heading to you.",
  DELIVERED: () => "Enjoy your meal. You can order again any time.",
  CANCELLED: () => "This order was cancelled. You can place a new one.",
};

async function trackOrder(orderId) {
  view.innerHTML = `
    <p class="next"><b>What happens next:</b> <span id="next">…</span></p>
    <div class="grid2">
      <div><div class="map tall" id="tmap"><div class="skel" style="height:100%"></div></div>
        <p class="muted" id="fresh" aria-live="polite"></p></div>
      <div class="panel">
        <p class="muted" style="margin:0">Order #${orderId} · <a href="#/customer">new order</a></p>
        <h2 id="status-word">…</h2>
        <div class="eta" id="eta"><span class="skel" style="display:inline-block;width:160px;height:40px"></span></div>
        <ol class="steps" id="steps">${STEPS.map((s) => `<li data-s="${s}">${STATUS_WORDS[s]}</li>`).join("")}</ol>
        <div id="action"></div>
        <h3 style="margin-top:16px">Ask about this order</h3>
        <button class="leaf" id="why" type="button">Why is it late?</button>
        <form class="ask" id="ask"><input type="text" id="q" placeholder="Ask anything about this order" aria-label="Your question"><button class="ghost" type="submit">Ask</button></form>
        <div id="answer" aria-live="polite"></div>
        <h3 style="margin-top:16px">Timeline</h3><ul class="timeline" id="timeline"></ul>
      </div>
    </div>`;
  let state = null, map = null, riderMarker = null, glide = null, lastPing = null, route = null;

  const render = () => {
    const o = state.order;
    $("#status-word").textContent = o.status === "PLACED" && !o.paid ? "Waiting for payment" : STATUS_WORDS[o.status];
    $("#next").textContent = NEXT_LINE[o.status](o);
    const idx = STEPS.indexOf(o.status);
    document.querySelectorAll("#steps li").forEach((li, i) => { li.className = i < idx || o.status === "DELIVERED" ? "done" : i === idx ? "now" : ""; });
    $("#eta").textContent = state.eta ? state.eta.text : (o.status === "CANCELLED" ? "—" : "Working it out…");
    $("#timeline").innerHTML = state.timeline.map((e) => `<li><b>${STATUS_WORDS[e.to_status]}</b> ${e.reason && e.reason !== "order placed" ? "· " + esc(e.reason) : ""} <span class="muted">${fmtTime(e.at)}</span></li>`).join("");
    const act = $("#action");
    if (o.status === "PLACED" && !o.paid) {
      act.innerHTML = `<button id="pay" type="button" style="width:100%">Pay ${money(o.total)} (test provider)</button><div id="pay-err"></div>`;
      $("#pay").onclick = async (ev) => {
        ev.target.disabled = true; ev.target.textContent = "Waiting for the payment provider…";
        try { await api("/api/payments/mock", { method: "POST", role: "customer", body: { order_id: o.id } }); state.order.paid = true; render(); }
        catch (e) { ev.target.disabled = false; ev.target.textContent = "Retry payment"; showError($("#pay-err"), e); }
      };
    } else act.innerHTML = `<p class="muted">${o.paid ? "Paid " + money(o.total) : ""}</p>`;
  };

  const drawMap = () => {
    const { restaurant, customer: home } = state;
    if (map) return;
    $("#tmap").innerHTML = "";
    map = makeMap($("#tmap"), [restaurant.lat, restaurant.lng], 14);
    L.marker([restaurant.lat, restaurant.lng], { icon: pinIcon("rest") }).addTo(map).bindTooltip(esc(restaurant.name));
    if (home.lat != null) {
      L.marker([home.lat, home.lng], { icon: pinIcon("home") }).addTo(map).bindTooltip("You");
      route = L.polyline([[restaurant.lat, restaurant.lng], [home.lat, home.lng]], { color: "#1F6B45", weight: 4, dashArray: "6 8" }).addTo(map);
      map.fitBounds(route.getBounds().pad(0.4));
    }
  };
  const showRider = (r) => {
    if (!r || !map) return;
    lastPing = r.at;
    if (!riderMarker) { riderMarker = L.marker([r.lat, r.lng], { icon: riderIcon() }).addTo(map).bindTooltip("Your rider"); glide = glider(riderMarker); }
    glide(r.lat, r.lng, r.heading);
  };
  every(1000, () => {
    if (!lastPing || !state) return;
    const age = Date.now() / 1000 - lastPing;
    const o = state.order;
    let dist = "";
    if (riderMarker && o.status === "PICKED_UP" && state.customer.lat != null) dist = `Your rider is ${meters(riderMarker.getLatLng().distanceTo([state.customer.lat, state.customer.lng]))} away. `;
    if (riderMarker && o.status === "READY") dist = `Your rider is ${meters(riderMarker.getLatLng().distanceTo([state.restaurant.lat, state.restaurant.lng]))} from the restaurant. `;
    $("#fresh").textContent = dist + (age > 12 ? `Last updated ${ago(age)}. We show the last real position, never a guess.` : `Live · updated ${ago(age)}`);
  });

  let es = null;
  const connect = async () => {
    try {
      const { token } = await api(`/api/orders/${orderId}/stream-token`, { method: "POST", role: "customer" });
      es = new EventSource(`/api/orders/${orderId}/track?token=${encodeURIComponent(token)}`);
      es.addEventListener("snapshot", (e) => { state = JSON.parse(e.data); drawMap(); render(); showRider(state.rider); });
      es.addEventListener("status", (e) => {
        const d = JSON.parse(e.data);
        if (d.paid) state.order.paid = true;
        if (d.status !== state.order.status) { state.order.status = d.status; state.timeline.push({ to_status: d.status, at: d.at }); }
        render();
      });
      es.addEventListener("rider_assigned", (e) => { const d = JSON.parse(e.data); state.order.rider_id = d.rider_id; state.timeline.push({ to_status: "READY", reason: "rider assigned", at: new Date().toISOString() }); render(); showRider(d.rider); });
      es.addEventListener("location", (e) => showRider(JSON.parse(e.data)));
      es.addEventListener("eta", (e) => { state.eta = JSON.parse(e.data); render(); });
      es.onerror = () => { es.close(); setTimeout(connect, 3000); };  // reconnect gets a fresh snapshot
    } catch (e) { showError(view, e, () => trackOrder(orderId)); }
  };
  cleanup.push(() => es && es.close());
  connect();

  const ask = async (question) => {
    $("#answer").innerHTML = `<div class="answer skel" style="height:60px"></div>`;
    try {
      const a = await api("/api/support/ask", { method: "POST", role: "customer", body: { order_id: orderId, question } });
      $("#answer").innerHTML = `<div class="answer">${esc(a.answer)}<div class="muted" style="margin-top:6px"><span class="tag ${a.reason_code === "ON_TIME" ? "good" : "warn"}">${a.reason_code}</span> answered from order data${a.source === "template" ? " (template)" : ""}</div></div>`;
    } catch (e) { showError($("#answer"), e, () => ask(question)); }
  };
  $("#why").onclick = () => ask("Why is it late?");
  $("#ask").onsubmit = (ev) => { ev.preventDefault(); const q = $("#q").value.trim(); if (q) ask(q); };
}

// ---------- Restaurant ----------
async function restaurant() {
  view.innerHTML = loader("Opening the kitchen…");
  let s;
  try { s = await login("restaurant"); } catch (e) { return showError(view, e, restaurant); }
  view.innerHTML = `
    <h2>${esc(s.user.name)}</h2>
    <p class="next"><b>What happens next:</b> accept paid orders, then mark them ready. Dispatch finds a rider on its own.</p>
    <div id="err"></div><div class="board" id="board"></div>`;
  const cols = [["PLACED", "New"], ["ACCEPTED", "Cooking"], ["READY", "Ready, waiting for rider"], ["PICKED_UP", "Out for delivery"]];
  const act = { PLACED: ["ACCEPTED", "Accept order"], ACCEPTED: ["READY", "Mark ready"] };
  const load = async () => {
    try {
      const { orders } = await api("/api/orders?active=true", { role: "restaurant" });
      const details = await Promise.all(orders.map((o) => api(`/api/orders/${o.id}`, { role: "restaurant" })));
      $("#err").innerHTML = "";
      $("#board").innerHTML = cols.map(([st, label]) => {
        const list = details.filter((o) => o.status === st);
        return `<section class="col"><h3>${label} <span class="tag">${list.length}</span></h3>${list.map((o) => `
          <article class="ticket ${o.paid ? "paid" : ""}"><b>#${o.id}</b> · ${money(o.total)} <span class="tag ${o.paid ? "good" : "warn"}">${o.paid ? "Paid" : "Unpaid"}</span>
          <ul>${o.items.map((i) => `<li>${i.quantity} × ${esc(i.name)}</li>`).join("")}</ul>
          ${act[st] ? `<button data-id="${o.id}" data-to="${act[st][0]}" ${st === "PLACED" && !o.paid ? "disabled" : ""} type="button">${st === "PLACED" && !o.paid ? "Waiting for payment" : act[st][1]}</button>` : ""}
          ${st === "READY" ? `<p class="muted">${o.rider_id ? "Rider #" + o.rider_id + " is coming" : "Finding the nearest free rider…"}</p>` : ""}
          </article>`).join("") || `<p class="muted">${st === "PLACED" ? "No new orders. Place one from the Customer tab." : "Nothing here."}</p>`}</section>`;
      }).join("");
    } catch (e) { showError($("#err"), e, load); }
  };
  $("#board").onclick = async (ev) => {
    const b = ev.target.closest("button[data-id]");
    if (!b) return;
    b.disabled = true;
    try { await api(`/api/orders/${b.dataset.id}/status`, { method: "POST", role: "restaurant", body: { status: b.dataset.to } }); }
    catch (e) { showError($("#err"), e); }
    load();
  };
  every(3000, load);
}

// ---------- Rider ----------
async function rider() {
  view.innerHTML = loader("Starting your shift…");
  let s;
  try { s = await login("rider"); } catch (e) { return showError(view, e, rider); }
  const id = s.user.id;
  view.innerHTML = `
    <h2>${esc(s.user.name)}</h2>
    <p class="next"><b>What happens next:</b> <span id="rnext">go online to start getting offers.</span></p>
    <div class="grid2">
      <div><div class="map" id="rmap"></div>
        <div class="toggle" style="margin-top:10px"><button id="online" type="button">Go online</button>
        <label><input type="checkbox" id="auto" checked> Simulate riding (demo device)</label></div>
        <p class="muted" id="ping-info"></p></div>
      <div><div class="panel" id="offer"><p class="muted">No offers yet. Stay online; offers last 30 seconds.</p></div>
        <div class="panel" id="jobs" style="margin-top:12px"></div><div id="err"></div></div>
    </div>`;
  // Start within ~100 m of Ember & Rice (the demo restaurant) so this rider is usually nearest and gets offers.
  let pos = session.get("rider_pos") || [12.9776 + (Math.random() - .5) * .0015, 77.5906 + (Math.random() - .5) * .0015];
  let online = false, target = null, heading = 0, jobs = [];
  const map = makeMap($("#rmap"), pos, 14);
  const me = L.marker(pos, { icon: riderIcon() }).addTo(map);
  const glide = glider(me);
  $("#online").onclick = () => {
    online = !online;
    $("#online").textContent = online ? "Go offline" : "Go online";
    $("#online").className = online ? "ghost" : "";
    $("#rnext").textContent = online ? "wait for an offer, then accept it within 30 seconds." : "go online to start getting offers.";
  };
  every(5000, async () => {  // one ping every 5 s while online
    if (!online) return;
    if ($("#auto").checked && target) {
      const d = L.latLng(pos).distanceTo(target), stepM = 120;
      heading = (Math.atan2(target[1] - pos[1], target[0] - pos[0]) * 180 / Math.PI + 360) % 360;
      pos = d <= stepM ? [...target] : [pos[0] + (target[0] - pos[0]) * stepM / d, pos[1] + (target[1] - pos[1]) * stepM / d];
    }
    session.set("rider_pos", pos);
    glide(pos[0], pos[1], heading);
    try { await api(`/api/riders/${id}/location`, { method: "POST", role: "rider", body: { lat: pos[0], lng: pos[1], heading } }); $("#ping-info").textContent = `Location sent at ${new Date().toLocaleTimeString()}`; }
    catch (e) { $("#ping-info").textContent = "Could not send location: " + e.message; }
  });
  let shown = null, ringTimer = null;
  const renderOffer = (o) => {
    if (!o) { $("#offer").innerHTML = `<p class="muted">${online ? "Online. Waiting for an offer…" : "No offers yet. Go online to receive them."}</p>`; shown = null; return; }
    if (shown === o.offer_id) return;
    shown = o.offer_id;
    const C = 2 * Math.PI * 34;
    $("#offer").innerHTML = `<div class="offer">
      <svg class="ring" viewBox="0 0 84 84" aria-hidden="true"><circle class="bg" cx="42" cy="42" r="34"/><circle class="fg" id="arc" cx="42" cy="42" r="34" stroke-dasharray="${C}"/><text id="secs" x="42" y="50" text-anchor="middle">30</text></svg>
      <div><h3>New order #${o.order_id} · ${money(o.total)}</h3><p class="muted" style="margin:0">Pick up at ${esc(o.restaurant.name)}, ${meters(o.distance_m)} away</p>
      <p style="margin:6px 0 0"><span id="secs-text">30</span> s left to accept</p></div></div>
      <div style="display:flex;gap:8px;margin-top:12px"><button id="acc" type="button" style="flex:1">Accept</button><button class="ghost" id="dec" type="button">Decline</button></div>`;
    clearInterval(ringTimer);
    const tick = () => {
      const left = Math.max(0, (new Date(o.expires_at) - Date.now()) / 1000);
      $("#arc") && ($("#arc").style.strokeDashoffset = C * (1 - left / 30));
      $("#secs") && ($("#secs").textContent = Math.ceil(left)); $("#secs-text") && ($("#secs-text").textContent = Math.ceil(left));
      if (left <= 0) { clearInterval(ringTimer); renderOffer(null); }
    };
    tick(); ringTimer = setInterval(tick, 250); cleanup.push(() => clearInterval(ringTimer));
    $("#acc").onclick = async () => {
      try { await api(`/api/riders/${id}/offers/${o.offer_id}/accept`, { method: "POST", role: "rider" }); renderOffer(null); loadJobs(); }
      catch (e) { showError($("#err"), e); renderOffer(null); }
    };
    $("#dec").onclick = async () => { await api(`/api/riders/${id}/offers/${o.offer_id}/decline`, { method: "POST", role: "rider" }).catch(() => {}); renderOffer(null); };
  };
  const loadJobs = async () => {
    const { orders } = await api("/api/orders?active=true", { role: "rider" }).catch(() => ({ orders: [] }));
    jobs = orders;
    const rests = await api("/api/restaurants").then((r) => Object.fromEntries(r.restaurants.map((x) => [x.id, x]))).catch(() => ({}));
    const j = jobs[0];
    target = j ? (j.status === "READY" && rests[j.restaurant_id] ? [rests[j.restaurant_id].lat, rests[j.restaurant_id].lng] : [j.lat, j.lng]) : null;
    $("#jobs").innerHTML = jobs.length ? jobs.map((o) => `<div class="item"><div><b>#${o.id}</b> · ${STATUS_WORDS[o.status]}</div>
      <button data-id="${o.id}" data-to="${o.status === "READY" ? "PICKED_UP" : "DELIVERED"}" type="button">${o.status === "READY" ? "Picked up" : "Delivered"}</button></div>`).join("")
      : `<p class="muted">No active deliveries.</p>`;
    if (j) $("#rnext").textContent = j.status === "READY" ? "ride to the restaurant, then tap Picked up." : "ride to the customer, then tap Delivered.";
  };
  $("#jobs").onclick = async (ev) => {
    const b = ev.target.closest("button[data-id]"); if (!b) return;
    b.disabled = true;
    try { await api(`/api/orders/${b.dataset.id}/status`, { method: "POST", role: "rider", body: { status: b.dataset.to } }); } catch (e) { showError($("#err"), e); }
    loadJobs();
  };
  every(2000, async () => {
    const { offers } = await api(`/api/riders/${id}/offers`, { role: "rider" }).catch(() => ({ offers: [] }));
    renderOffer(offers[0]);
  });
  every(5000, loadJobs);
}

// ---------- Ops ----------
async function ops() {
  view.innerHTML = loader("Loading the city…");
  try { await login("admin"); } catch (e) { return showError(view, e, ops); }
  view.innerHTML = `
    <h2>City operations</h2>
    <p class="next"><b>What happens next:</b> watch waiting orders. Click one to see why each rider was or wasn't chosen.</p>
    <div class="tiles" id="tiles"></div>
    <div class="grid2"><div><div class="map tall" id="omap"></div></div>
      <div class="panel"><h3>Open orders</h3><div class="scroll"><table><thead><tr><th>Order</th><th>Status</th><th>Reason</th></tr></thead><tbody id="rows"></tbody></table></div>
      <div id="why"></div></div></div><div id="err"></div>`;
  const map = makeMap($("#omap"), [12.9716, 77.5946], 13);
  const markers = {};
  every(4000, async () => {
    try {
      const d = await api("/api/ops/overview", { role: "admin" });
      const unsafe = d.safety.double_assignments + d.safety.riders_over_capacity + d.safety.orders_rider_mismatch;
      $("#tiles").innerHTML = `
        <div class="tile ${unsafe ? "unsafe" : "safe"}"><span class="muted">Double assignments</span><b>${d.safety.double_assignments}</b><span class="muted">over capacity: ${d.safety.riders_over_capacity}</span></div>
        <div class="tile"><span class="muted">Riders online</span><b>${d.riders.length}</b></div>
        <div class="tile"><span class="muted">Ready → rider (p50)</span><b>${d.dispatch_speed.p50_s ?? "—"}${d.dispatch_speed.p50_s != null ? " s" : ""}</b><span class="muted">p95 ${d.dispatch_speed.p95_s ?? "—"} s, last hour</span></div>
        <div class="tile"><span class="muted">Dispatch queue</span><b>${d.queue_length}</b></div>
        <div class="tile"><span class="muted">Worker</span><b>${d.worker_alive ? "Running" : "Down"}</b></div>`;
      $("#rows").innerHTML = d.orders.map((o) => `<tr class="clickable" data-id="${o.id}" tabindex="0"><td>#${o.id}</td><td>${STATUS_WORDS[o.status]}${o.rider_id ? " · rider " + o.rider_id : ""}</td>
        <td><span class="tag ${o.reason === "ON_TIME" ? "good" : "warn"}" title="${esc(o.why)}">${o.reason}</span></td></tr>`).join("") || `<tr><td colspan="3" class="muted">No open orders. Place one from the Customer tab.</td></tr>`;
      const seen = new Set();
      d.riders.forEach((r) => {
        seen.add(r.rider_id);
        if (!markers[r.rider_id]) { const m = L.marker([r.lat, r.lng], { icon: L.divIcon({ className: "", html: '<div class="bot"></div>', iconSize: [12, 12] }) }).addTo(map).bindTooltip("Rider " + r.rider_id); markers[r.rider_id] = { m, glide: glider(m) }; }
        else markers[r.rider_id].glide(r.lat, r.lng);
      });
      Object.keys(markers).forEach((k) => { if (!seen.has(Number(k))) { markers[k].m.remove(); delete markers[k]; } });
      $("#err").innerHTML = "";
    } catch (e) { showError($("#err"), e); }
  });
  const why = async (id) => {
    const d = await api(`/api/ops/orders/${id}/dispatch`, { role: "admin" });
    $("#why").innerHTML = `<h3 style="margin-top:14px">Why this rider? · #${id}</h3>` + (d.offers.length
      ? `<table><thead><tr><th>Rider</th><th>Distance</th><th>Load cap</th><th>Result</th></tr></thead><tbody>${d.offers.map((f) => `<tr><td>${esc(f.name)}</td><td>${f.distance_m != null ? meters(f.distance_m) : "—"}</td><td>${f.capacity}</td><td><span class="tag ${f.status === "accepted" ? "good" : f.status === "pending" ? "" : "bad"}">${f.status === "expired" ? "timed out" : f.status}</span></td></tr>`).join("")}</tbody></table>`
      : `<p class="muted">No offers yet. Dispatch starts when the order is READY.</p>`);
  };
  $("#rows").onclick = (ev) => { const tr = ev.target.closest("tr[data-id]"); if (tr) why(tr.dataset.id); };
  $("#rows").onkeydown = (ev) => { const tr = ev.target.closest("tr[data-id]"); if (tr && ev.key === "Enter") why(tr.dataset.id); };
}

// ---------- Tour ----------
const TOUR = [
  ["Pick a role", "Use the tabs at the top. Each role logs in with one tap; these are demo accounts."],
  ["Place an order", "As the customer, add a dish, place the order and pay with the test provider."],
  ["Watch dispatch", "Leaf Bowl and Mustard Tiffin cook on their own. When food is ready, the nearest free rider gets a 30-second offer."],
  ["Ask support", "Tap “Why is it late?”. The answer comes only from your order's real data."],
];
function tour(step = 0) {
  const el = $("#tour");
  const done = () => { el.hidden = true; try { localStorage.setItem("tl_tour_done", "1"); } catch {} };
  if (step >= TOUR.length) return done();
  el.hidden = false;
  el.innerHTML = `<div class="card"><p class="muted" style="margin:0">Step ${step + 1} of ${TOUR.length}</p><h2 id="tour-title">${TOUR[step][0]}</h2><p>${TOUR[step][1]}</p>
    <div class="row"><div class="dots">${TOUR.map((_, i) => `<i class="${i === step ? "on" : ""}"></i>`).join("")}</div>
    <div><button class="ghost small" id="t-skip" type="button">Skip</button> <button class="small" id="t-next" type="button">${step === TOUR.length - 1 ? "Start" : "Next"}</button></div></div></div>`;
  $("#t-skip").onclick = done;
  $("#t-next").onclick = () => tour(step + 1);
  $("#t-next").focus();
}
$("#replay-tour").onclick = () => tour(0);

// ---------- Router ----------
const routes = { "": landing, customer, restaurant, rider, ops };
function route() {
  cleanup.forEach((fn) => { try { fn(); } catch {} });
  cleanup = [];
  const name = location.hash.replace(/^#\/?/, "").split("?")[0];
  document.querySelectorAll(".top nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#/" + name));
  (routes[name] || landing)();
  view.focus({ preventScroll: true });
}
addEventListener("hashchange", route);
route();
try { if (!localStorage.getItem("tl_tour_done")) tour(0); } catch {}
