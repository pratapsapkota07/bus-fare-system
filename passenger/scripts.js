// ==========================================================
//  Passenger dashboard - talks to the real backend:
//  GET  /api/passenger/<uid>        -> {passenger, transactions, recharges}
//  POST /api/passenger/<uid>/deactivate
//  POST /api/passenger/<uid>/profile
//  GET  /api/passenger/<uid>/travel.pdf   &  /recharges.pdf
//  Recharge is handed off to /recharge?uid=&amount=
// ==========================================================

const uid = new URLSearchParams(location.search).get("uid");
if (!uid) { location.href = "/login/passenger"; }

const PAGE_SIZE = 5;

let allTx = [];
let allRecharges = [];

// ---- helpers ----
const rs = n => "Rs " + Math.round(Number(n) || 0);
function fmt(ts) {
  if (!ts) return "—";
  const d = new Date(String(ts).replace(" ", "T"));
  if (isNaN(d)) return ts;
  return d.toLocaleDateString(undefined, {month:"short", day:"numeric"}) +
         " · " + d.toLocaleTimeString(undefined, {hour:"2-digit", minute:"2-digit"});
}

// ---- Load all dashboard data ----
async function loadDashboard() {
  try {
    const res = await fetch(`/api/passenger/${uid}`);
    if (!res.ok) { location.href = "/login/passenger"; return; }
    const data = await res.json();

    const p = data.passenger;
    allTx = data.transactions || [];
    allRecharges = data.recharges || [];
    renderCashDue(data.rides || []);

    document.getElementById("p-name").textContent = p.name || "Unknown";
    document.getElementById("p-sub").textContent = "Card " + p.uid;
    document.getElementById("bal-val").textContent = rs(p.balance);
    document.getElementById("card-uid").textContent = p.uid;

    const isActive = p.status === "active";
    const badge = document.getElementById("p-badge");
    const pill = document.getElementById("card-status");
    badge.textContent = isActive ? "Active" : "Blocked";
    badge.className = "badge " + (isActive ? "live" : "demo");
    pill.textContent = isActive ? "Active" : "Blocked";
    pill.className = "pill " + (isActive ? "ok" : "bad");

    // stats
    let trips = 0, spent = 0, rejected = 0;
    allTx.forEach(t => {
      if (t.status === "success") { trips++; spent += (t.fare_amt || 0); }
      else if (t.status === "rejected") { rejected++; }
    });
    document.getElementById("stat-trips").textContent = trips;
    document.getElementById("stat-spent").textContent = rs(spent);
    document.getElementById("stat-rejected").textContent = rejected;

    renderHistory();
    renderRecharges();
  } catch (e) {
    console.error("Dashboard load failed:", e);
  }
}

// ==========================================================
//  TRAVEL HISTORY  (5 per page + status filter + date filter)
// ==========================================================
let currentFilter = "all";
let txDate = "";
let txPage = 0;

function txFiltered() {
  return allTx.filter(t => {
    if (currentFilter === "success" && t.status !== "success") return false;
    if (currentFilter === "rejected" && t.status !== "rejected") return false;
    if (txDate && !(t.timestamp || "").startsWith(txDate)) return false;
    return true;
  });
}

function renderHistory() {
  const list = document.getElementById("tx-list");
  const rows = txFiltered();
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  if (txPage >= pages) txPage = pages - 1;
  if (txPage < 0) txPage = 0;
  const slice = rows.slice(txPage * PAGE_SIZE, txPage * PAGE_SIZE + PAGE_SIZE);

  if (!rows.length) {
    list.innerHTML = '<p class="empty-msg">No transactions for this filter.</p>';
  } else {
    list.innerHTML = slice.map(t => {
      const ok = t.status === "success";
      const route = (t.board_stop || "—") + (t.dest_stop && t.dest_stop !== "—" ? " → " + t.dest_stop : "");
      return `
        <div class="tx-row">
          <div class="tx-left">
            <span class="tx-route">${route}</span>
            <span class="tx-time">${t.bus_code || "—"} · ${fmt(t.timestamp)}</span>
          </div>
          <div class="tx-right">
            <span class="tx-amount">${ok ? rs(t.fare_amt) : "—"}</span>
            <span class="tx-status ${ok ? "ok" : "bad"}">${ok ? "Success" : "Rejected"}</span>
          </div>
        </div>`;
    }).join("");
  }

  document.getElementById("tx-pageinfo").textContent = `Page ${txPage + 1} of ${pages}`;
  document.getElementById("tx-prev").disabled = txPage === 0;
  document.getElementById("tx-next").disabled = txPage >= pages - 1;
}

document.getElementById("filter-group").addEventListener("click", (e) => {
  if (!e.target.classList.contains("filter-btn")) return;
  document.querySelectorAll("#filter-group .filter-btn").forEach(b => b.classList.remove("active"));
  e.target.classList.add("active");
  currentFilter = e.target.dataset.filter;
  txPage = 0;
  renderHistory();
});
document.getElementById("tx-date").addEventListener("change", (e) => {
  txDate = e.target.value; txPage = 0; renderHistory();
});
document.getElementById("tx-prev").addEventListener("click", () => { if (txPage > 0) { txPage--; renderHistory(); } });
document.getElementById("tx-next").addEventListener("click", () => { txPage++; renderHistory(); });

// ==========================================================
//  RECHARGE HISTORY  (5 per page + status filter + date filter)
// ==========================================================
let currentRFilter = "all";
let rDate = "";
let rPage = 0;

function rFiltered() {
  return allRecharges.filter(r => {
    if (currentRFilter === "success" && r.status !== "success") return false;
    if (currentRFilter === "failed" && r.status !== "failed") return false;
    if (rDate) {
      const ts = r.verified_at || r.initiated_at || "";
      if (!ts.startsWith(rDate)) return false;
    }
    return true;
  });
}

function renderRecharges() {
  const list = document.getElementById("recharge-list");
  if (!list) return;
  const rows = rFiltered();
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  if (rPage >= pages) rPage = pages - 1;
  if (rPage < 0) rPage = 0;
  const slice = rows.slice(rPage * PAGE_SIZE, rPage * PAGE_SIZE + PAGE_SIZE);

  if (!rows.length) {
    list.innerHTML = '<p class="empty-msg">No recharges for this filter.</p>';
  } else {
    list.innerHTML = slice.map(r => {
      const ok = r.status === "success";
      const cls = ok ? "ok" : r.status === "failed" ? "bad" : "warn";
      const label = ok ? "Success" : r.status === "failed" ? "Failed" : r.status;
      return `
        <div class="tx-row">
          <div class="tx-left">
            <span class="tx-route">${r.txn_ref}</span>
            <span class="tx-time">${fmt(r.verified_at || r.initiated_at)}</span>
          </div>
          <div class="tx-right">
            <span class="tx-amount">${rs(r.amount)}</span>
            <span class="tx-status ${cls}">${label}</span>
          </div>
        </div>`;
    }).join("");
  }

  document.getElementById("recharge-pageinfo").textContent = `Page ${rPage + 1} of ${pages}`;
  document.getElementById("recharge-prev").disabled = rPage === 0;
  document.getElementById("recharge-next").disabled = rPage >= pages - 1;
}

const rFilterGroup = document.getElementById("recharge-filter-group");
rFilterGroup.addEventListener("click", (e) => {
  if (!e.target.classList.contains("filter-btn")) return;
  rFilterGroup.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
  e.target.classList.add("active");
  currentRFilter = e.target.dataset.rfilter;
  rPage = 0;
  renderRecharges();
});
document.getElementById("recharge-date").addEventListener("change", (e) => {
  rDate = e.target.value; rPage = 0; renderRecharges();
});
document.getElementById("recharge-prev").addEventListener("click", () => { if (rPage > 0) { rPage--; renderRecharges(); } });
document.getElementById("recharge-next").addEventListener("click", () => { rPage++; renderRecharges(); });

// ==========================================================
//  Recharge modal -> hand off to Confirm & Pay page
// ==========================================================
const rechargeOverlay = document.getElementById("recharge-overlay");
document.getElementById("recharge-btn").addEventListener("click", () => {
  document.getElementById("recharge-info").textContent = "Card: " + uid;
  document.getElementById("recharge-error").textContent = "";
  rechargeOverlay.classList.add("open");
});
document.getElementById("recharge-cancel-btn").addEventListener("click", () => {
  rechargeOverlay.classList.remove("open");
});
document.getElementById("recharge-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const amount = parseInt(document.getElementById("recharge-amount").value);
  const err = document.getElementById("recharge-error");
  if (!amount || amount < 1) { err.textContent = "Enter a valid amount"; return; }
  err.textContent = "";
  location.href = `/recharge?uid=${uid}&amount=${amount}`;
});

// ==========================================================
//  Deactivate card
// ==========================================================
const deactOverlay = document.getElementById("deactivate-overlay");
document.getElementById("deactivate-btn").addEventListener("click", () => {
  document.getElementById("deactivate-info").textContent = "Card: " + uid;
  deactOverlay.classList.add("open");
});
document.getElementById("deactivate-cancel-btn").addEventListener("click", () => {
  deactOverlay.classList.remove("open");
});
document.getElementById("deactivate-confirm-btn").addEventListener("click", async () => {
  try {
    const r = await fetch(`/api/passenger/${uid}/deactivate`, {method: "POST"});
    if (!r.ok) throw new Error();
    deactOverlay.classList.remove("open");
    loadDashboard();
  } catch (e) {
    alert("Server error — try again");
  }
});

// ==========================================================
//  Download report (server-generated CSV)
// ==========================================================
// ---- statement downloads (respect the date filter, like the operator dashboard) ----
document.getElementById("report-btn").addEventListener("click", () => {
  const d = document.getElementById("tx-date").value;
  window.open(`/api/passenger/${uid}/travel.pdf` + (d ? `?date=${d}` : ""), "_blank");
});

const rechargeReportBtn = document.getElementById("recharge-report-btn");
if (rechargeReportBtn) rechargeReportBtn.addEventListener("click", () => {
  const d = document.getElementById("recharge-date").value;
  window.open(`/api/passenger/${uid}/recharges.pdf` + (d ? `?date=${d}` : ""), "_blank");
});

// ==========================================================
//  Logout
// ==========================================================
document.getElementById("logout-btn").addEventListener("click", () => {
  location.href = "/login/passenger";
});

// ==========================================================
//  Edit Profile
// ==========================================================
const profileOverlay = document.getElementById("profile-overlay");
document.getElementById("edit-profile-btn").addEventListener("click", () => {
  document.getElementById("profile-name").value = document.getElementById("p-name").textContent;
  document.getElementById("profile-pin").value = "";
  document.getElementById("profile-info").textContent = "Card: " + uid;
  document.getElementById("profile-error").textContent = "";
  profileOverlay.classList.add("open");
});
document.getElementById("profile-cancel-btn").addEventListener("click", () => {
  profileOverlay.classList.remove("open");
});
document.getElementById("profile-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = document.getElementById("profile-name").value.trim();
  const new_pin = document.getElementById("profile-pin").value.trim();
  const err = document.getElementById("profile-error");
  if (!name) { err.textContent = "Name cannot be empty"; return; }
  try {
    const res = await fetch(`/api/passenger/${uid}/profile`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name, new_pin})
    });
    const data = await res.json();
    if (res.ok && data.ok) {
      profileOverlay.classList.remove("open");
      loadDashboard();
    } else {
      err.textContent = data.error || "Update failed";
    }
  } catch (e2) {
    err.textContent = "Server error — try again";
  }
});

// ==========================================================
//  Cash Due — unsettled shortfall rides (show code to operator)
// ==========================================================
function renderCashDue(rides) {
  const panel = document.getElementById("cashdue-panel");
  const body  = document.getElementById("cashdue-body");
  const due = rides.filter(r => r.shortfall > 0 && !r.settled && r.ride_code);
  if (!due.length) { panel.style.display = "none"; return; }
  panel.style.display = "block";
  body.innerHTML = due.map(r => `
    <div class="cashdue-item">
      <div class="cashdue-code">${r.ride_code}</div>
      <div class="cashdue-info">
        <p class="cashdue-route">${r.board_stop} → ${r.exit_stop}</p>
        <p class="cashdue-amt">Pay <b>Rs ${r.shortfall}</b> cash to the operator</p>
      </div>
      <span class="cashdue-badge">Unpaid</span>
    </div>`).join("");
}

// ==========================================================
//  Live section: all routes (off board) OR route tracker (on board)
// ==========================================================
function stopLineHTML(stops, currentSeq, boardSeq){
  return stops.map(st => {
    let cls = st.seq === currentSeq ? "pax-stop current"
            : st.seq <  currentSeq ? "pax-stop passed" : "pax-stop";
    const board = (boardSeq != null && st.seq === boardSeq) ? '<span class="board-tag">You boarded</span>' : '';
    return `<div class="${cls}"><span class="pdot"></span><span class="pname">${st.name}</span>${board}</div>`;
  }).join('<div class="pax-conn"></div>');
}

// keep the current stop centered in its horizontal scroller (so the bus
// appears to "move" on narrow/mobile screens as the operator advances stops)
let _lastCenterKey = "";
function centerCurrentStop(container, animate){
  if(!container) return;
  const dot = container.querySelector(".pax-stop.current");
  if(!dot) return;
  const target = dot.offsetLeft - (container.clientWidth / 2) + (dot.clientWidth / 2);
  container.scrollTo({ left: Math.max(0, target), behavior: animate ? "smooth" : "auto" });
}
function centerAllStopLines(root, changed){
  (root || document).querySelectorAll(".pax-stop-line").forEach(c => centerCurrentStop(c, changed));
}

async function loadLiveView() {
  const title = document.getElementById("live-title");
  const body  = document.getElementById("live-body");
  const upd   = document.getElementById("live-updated");
  try {
    const d = await (await fetch(`/api/passenger/${uid}/live-view`)).json();

    if (d.on_board) {
      // ----- ON BOARD: focused tracker of their bus -----
      title.textContent = "Your Bus";
      upd.textContent = d.updated_at ? "Updated " + fmt(d.updated_at) : "";
      const onboard = d.onboard != null ? d.onboard : 0;
      body.innerHTML = `
        <div class="live-hero">
          <div class="live-hero-main">
            <p class="bus-at">Bus <b>${d.bus_no}</b> · ${d.route_name || ""}</p>
            <p class="bus-current">Now at: <b>${d.current_stop || "—"}</b></p>
          </div>
          <div class="onboard-box">
            <span class="onboard-num">${onboard}</span>
            <span class="onboard-lbl">on board</span>
          </div>
        </div>
        <div class="pax-stop-line">${stopLineHTML(d.stops || [], d.current_seq, d.board_seq)}</div>`;
      const key = "on:" + d.bus_no + ":" + d.current_seq;
      const changed = key !== _lastCenterKey; _lastCenterKey = key;
      requestAnimationFrame(() => centerAllStopLines(body, changed));
      return;
    }

    // ----- OFF BOARD: all routes, live or empty -----
    title.textContent = "Live Bus Locations";
    upd.textContent = "";
    const routes = d.routes || [];
    if (!routes.length) {
      body.innerHTML = '<p class="dim" style="text-align:center;padding:10px 0">No routes yet. Ask the admin to add routes.</p>';
      return;
    }
    body.innerHTML = routes.map(r => {
      if (r.live) {
        const onboard = r.onboard != null ? r.onboard : 0;
        return `<div class="route-live">
          <div class="route-live-head">
            <span class="route-name">${r.route_name}</span>
            <span class="route-tags">
              <span class="route-badge onboard">${onboard} on board</span>
              <span class="route-badge live">${r.bus_no} • live</span>
            </span>
          </div>
          <p class="bus-current sm">Now at: <b>${r.current_stop || "—"}</b></p>
          <div class="pax-stop-line">${stopLineHTML(r.stops || [], r.current_seq, null)}</div>
        </div>`;
      }
      return `<div class="route-live empty">
        <div class="route-live-head">
          <span class="route-name">${r.route_name}</span>
          <span class="route-badge">no bus running</span>
        </div>
      </div>`;
    }).join("");
    const key = "off:" + routes.map(r => r.live ? r.route_id + "-" + r.current_seq : "").join(",");
    const changed = key !== _lastCenterKey; _lastCenterKey = key;
    requestAnimationFrame(() => centerAllStopLines(body, changed));
  } catch (e) { /* server offline */ }
}

// ==========================================================
//  Initial load + live refresh
// ==========================================================
loadDashboard();
loadLiveView();
setInterval(loadDashboard, 3000);
setInterval(loadLiveView, 3000);