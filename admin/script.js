// ============ Operator Dashboard (with Layer 2 stop control) ============

const $ = id => document.getElementById(id);
const BUS = "NP-2847";                 // demo bus
let _lastStopKey = "";                 // tracks current stop to animate scroll only on change

// ---- who is logged in (driver id passed from the operator login page) ----
const params = new URLSearchParams(location.search);
const driverId = params.get("driver") || "";           // e.g. "DRV-005"
let driverName = params.get("name") || "";              // may be empty
const driverNum = parseInt(String(driverId).replace("DRV-", "")) || 0;

// If the login didn't pass the name, fetch it from the server using the id.
async function resolveName(){
  if (driverName) return;
  if (!driverNum) { driverName = "Operator"; return; }
  try {
    const d = await (await fetch(`/api/operator/${driverNum}/profile`)).json();
    driverName = d.name || "Operator";
  } catch(e) { driverName = "Operator"; }
}

const rs = n => "Rs " + Math.round(Number(n) || 0);
function fmt(ts){ if(!ts) return "—"; const d=new Date(String(ts).replace(" ","T"));
  if(isNaN(d)) return ts;
  return d.toLocaleTimeString(undefined,{hour:"2-digit",minute:"2-digit"}); }

let routes = [];
let state = null;

// ---------- load routes into the selectors ----------
async function loadRoutes(){
  routes = (await (await fetch("/api/admin/routes")).json()).routes;
  const sel = $("route-select");
  sel.innerHTML = routes.length
    ? routes.map(r=>`<option value="${r.route_id}">${r.name} (${r.stops.length} stops)</option>`).join("")
    : '<option value="">No routes defined — add one in TransitOS admin</option>';
}

// ---------- live bus state ----------
async function loadState(){
  state = await (await fetch(`/api/operator/bus-state?bus=${BUS}`)).json();
  renderState();
}

function renderState(){
  const hasRoute = state && state.route_id;
  $("route-select-row").style.display = hasRoute ? "none" : "flex";
  $("stop-tracker").style.display = hasRoute ? "block" : "none";
  if(!hasRoute) return;

  const rn = document.getElementById("op-route-name");
  if (rn) rn.textContent = state.route_name || "";
  $("cs-name").textContent = state.current_stop || "—";
  const oc = document.getElementById("onboard-count");
  if (oc) oc.textContent = state.onboard != null ? state.onboard : 0;
  $("stop-updated").textContent = state.updated_at ? "Updated " + fmt(state.updated_at) : "";

  // stop line with current highlighted
  $("stop-line").innerHTML = state.stops.map(s=>{
    const cls = s.seq === state.current_seq ? "stop-dot current"
              : s.seq <  state.current_seq ? "stop-dot passed" : "stop-dot";
    return `<div class="${cls}"><span class="dot"></span><span class="sname">${s.name}</span></div>`;
  }).join('<div class="stop-conn"></div>');

  // auto-scroll the stop line so the current stop stays centered (no manual swipe)
  const key = "op:" + state.route_id + ":" + state.current_seq;
  const changed = key !== _lastStopKey; _lastStopKey = key;
  requestAnimationFrame(()=>{
    const line = $("stop-line");
    const dot = line ? line.querySelector(".stop-dot.current") : null;
    if(line && dot){
      const target = dot.offsetLeft - (line.clientWidth/2) + (dot.clientWidth/2);
      line.scrollTo({ left: Math.max(0, target), behavior: changed ? "smooth" : "auto" });
    }
  });

  // jump dropdown
  $("jump-select").innerHTML = state.stops.map(s=>
    `<option value="${s.seq}" ${s.seq===state.current_seq?"selected":""}>${s.name}</option>`).join("");

  // disable Next at terminus (this is the LAST stop, not the End-route action)
  const lastSeq = state.stops.length ? state.stops[state.stops.length-1].seq : 0;
  $("next-stop-btn").disabled = state.current_seq >= lastSeq;
  $("next-stop-btn").textContent = state.current_seq >= lastSeq ? "At last stop" : "Next stop →";
}

// ---------- actions ----------
$("set-route-btn").addEventListener("click", async ()=>{
  const rid = parseInt($("route-select").value);
  if(!rid){ return; }
  state = await (await fetch("/api/operator/set-route",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({bus:BUS,route_id:rid})})).json();
  renderState();
});
$("change-route-btn").addEventListener("click", async ()=>{
  await loadRoutes();
  $("route-select-row").style.display="flex";
  $("stop-tracker").style.display="none";
});
$("next-stop-btn").addEventListener("click", async ()=>{
  state = await (await fetch("/api/operator/set-stop",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({bus:BUS,advance:true})})).json();
  renderState();
});
$("jump-select").addEventListener("change", async (e)=>{
  state = await (await fetch("/api/operator/set-stop",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({bus:BUS,seq:parseInt(e.target.value)})})).json();
  renderState();
});

// ---------- stats ----------
async function loadStats(){
  try{
    const s = await (await fetch("/api/bus-stats")).json();
    $("stat-revenue").textContent = rs(s.revenue_today);
    $("stat-passengers").textContent = s.passengers_today;
    $("stat-card-rev").textContent = rs(s.card_revenue);
    $("stat-cash-rev").textContent = rs(s.cash_revenue);
  }catch(e){}
}

// ---------- recent taps (with date filter + pagination) ----------
let allTaps = [];
let tapsPage = 1;
const TAPS_PER_PAGE = 6;

async function loadTaps(){
  try{
    allTaps = await (await fetch("/api/recent-taps")).json();
    renderTaps();
  }catch(e){}
}

function renderTaps(){
  const box = $("tx-list");
  const dateVal = $("taps-date") ? $("taps-date").value : "";
  // filter by date if set (timestamp starts with YYYY-MM-DD)
  let list = allTaps;
  if(dateVal){
    list = allTaps.filter(t => (t.timestamp||"").slice(0,10) === dateVal);
  }
  if(!list.length){
    box.innerHTML = '<p class="empty">'+(dateVal?"No taps on this date.":"No taps yet on this bus.")+'</p>';
    $("taps-pager").innerHTML = "";
    return;
  }
  const pages = Math.ceil(list.length / TAPS_PER_PAGE);
  if(tapsPage > pages) tapsPage = pages;
  const start = (tapsPage-1)*TAPS_PER_PAGE;
  const slice = list.slice(start, start+TAPS_PER_PAGE);

  box.innerHTML = slice.map(t=>{
    const ok = t.status === "OK" || t.status === "CASH" || t.status === "PARTIAL";
    const label = t.status === "OK" ? "Fare" : t.status === "CASH" ? "Cash" :
                  t.status === "PARTIAL" ? "Part" :
                  t.status === "LOW" ? "Low bal" : t.status === "BLOCKED" ? "Blocked" : "Unknown";
    const route = (t.board_stop && t.exit_stop) ? `${t.board_stop} → ${t.exit_stop}` : "";
    return `<div class="tx-row">
      <div class="tx-left"><span class="tx-name">${t.name||"-"}</span>
        <span class="tx-time">${fmt(t.timestamp)}${route?" · "+route:""}</span></div>
      <div class="tx-right"><span class="tx-amt">${ok?rs(t.amount):"—"}</span>
        <span class="tx-status ${ok?"ok":"bad"}">${label}</span></div>
    </div>`;
  }).join("");

  // pager
  if(pages > 1){
    $("taps-pager").innerHTML = `
      <button class="pg-btn" ${tapsPage<=1?"disabled":""} id="tp-prev">‹ Prev</button>
      <span class="pg-info">Page ${tapsPage} / ${pages}</span>
      <button class="pg-btn" ${tapsPage>=pages?"disabled":""} id="tp-next">Next ›</button>`;
    const prev=$("tp-prev"), next=$("tp-next");
    if(prev) prev.onclick=()=>{ if(tapsPage>1){tapsPage--; renderTaps();} };
    if(next) next.onclick=()=>{ if(tapsPage<pages){tapsPage++; renderTaps();} };
  } else {
    $("taps-pager").innerHTML = "";
  }
}

// date filter wiring
if($("taps-date")) $("taps-date").addEventListener("change", ()=>{ tapsPage=1; renderTaps(); });
if($("taps-clear")) $("taps-clear").addEventListener("click", ()=>{ $("taps-date").value=""; tapsPage=1; renderTaps(); });
if($("taps-download")) $("taps-download").addEventListener("click", ()=>{
  const d=$("taps-date").value; window.open("/api/operator/taps.pdf"+(d?"?date="+d:""), "_blank");
});

// ---------- end route (operator can end anytime) ----------
$("end-route-btn").addEventListener("click", async ()=>{
  if(!confirm("End this route now? The bus will have no active route until you start one.")) return;
  state = await (await fetch("/api/operator/end-route",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({bus:BUS})})).json();
  await loadRoutes();
  renderState();
});

// ---------- profile edit ----------
const profileOverlay = $("profile-overlay");
$("edit-profile-btn").addEventListener("click", ()=>{
  $("pf-name").value = (driverName && driverName !== "Operator") ? driverName : "";
  $("pf-pin").value = "";
  $("pf-error").textContent = "";
  profileOverlay.classList.add("open");
});
$("pf-cancel").addEventListener("click", ()=> profileOverlay.classList.remove("open"));
$("pf-save").addEventListener("click", async ()=>{
  const name = $("pf-name").value.trim();
  const new_pin = $("pf-pin").value.trim();
  const err = $("pf-error");
  if(!name){ err.textContent = "Name cannot be empty"; return; }
  if(!driverNum){ err.textContent = "No operator id — log in again"; return; }
  try{
    const res = await fetch(`/api/operator/${driverNum}/profile`,{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({name,new_pin})});
    const data = await res.json();
    if(res.ok && data.ok){
      driverName = data.name;
      $("op-driver").textContent = data.name;
      profileOverlay.classList.remove("open");
    } else { err.textContent = data.error || "Update failed"; }
  }catch(e){ err.textContent = "Server error — try again"; }
});

// ---------- cash settlement (Layer 3) ----------
let currentRideCode = null;

$("lookup-code-btn").addEventListener("click", lookupCode);
$("ride-code-input").addEventListener("keydown", e=>{ if(e.key==="Enter") lookupCode(); });

let settlePoll = null;

async function lookupCode(){
  let entered = $("ride-code-input").value.trim().toUpperCase().replace(/^RIDE-?/,"");
  const err = $("settle-error");
  err.textContent = "";
  $("ride-detail").style.display = "none";
  $("settle-done").style.display = "none";
  if(settlePoll){ clearInterval(settlePoll); settlePoll=null; }
  if(!entered){ err.textContent = "Enter the ride code"; return; }
  const code = "RIDE-" + entered;
  try{
    const res = await fetch(`/api/operator/ride-code/${code}`);
    if(!res.ok){ err.textContent = "Ride code not found"; return; }
    const r = await res.json();
    currentRideCode = r.ride_code;
    $("rd-passenger").textContent = r.passenger || r.uid;
    $("rd-route").textContent = `${r.board_stop} → ${r.exit_stop}`;
    $("rd-fare").textContent = "Rs " + r.fare;
    $("rd-paid").textContent = "Rs " + r.paid_balance;
    $("rd-shortfall").textContent = "Rs " + r.shortfall;
    $("ride-detail").style.display = "block";
    if(r.settled){
      $("settle-action").style.display = "none";
      $("settle-done").style.display = "block";
    } else {
      $("settle-action").style.display = "block";
      $("settle-done").style.display = "none";
      // ARM settlement: the next master tap on the reader settles this code
      await fetch("/api/operator/settle-arm",{method:"POST",
        headers:{"Content-Type":"application/json"},body:JSON.stringify({ride_code:currentRideCode})});
      // poll to see if the operator tapped the master card
      settlePoll = setInterval(async ()=>{
        try{
          const p = await (await fetch("/api/operator/settle-poll")).json();
          if(p.done && p.ok){
            clearInterval(settlePoll); settlePoll=null;
            settleSuccess();
          }
        }catch(e){}
      }, 1200);
    }
  }catch(e){ err.textContent = "Server error — try again"; }
}

function settleSuccess(){
  $("settle-action").style.display = "none";
  $("settle-done").style.display = "block";
  $("ride-code-input").value = ""; $("master-uid-input").value = "";
  loadStats(); loadSettlements();
}

// manual fallback: operator types the master UID instead of tapping
$("settle-btn").addEventListener("click", async ()=>{
  const err = $("settle-error"); err.textContent = "";
  const master_uid = $("master-uid-input").value.trim().toUpperCase();
  if(!currentRideCode){ err.textContent = "Look up a ride code first"; return; }
  if(!master_uid){ err.textContent = "Tap your master card, or type its UID"; return; }
  try{
    const res = await fetch("/api/operator/settle-ride",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({ride_code:currentRideCode, master_uid})});
    const data = await res.json();
    if(res.ok && data.ok){
      if(settlePoll){ clearInterval(settlePoll); settlePoll=null; }
      settleSuccess();
    } else {
      err.textContent = data.error === "not a master card" ? "That isn't a master card"
        : data.error === "already settled" ? "This ride is already settled"
        : data.error || "Settlement failed";
    }
  }catch(e){ err.textContent = "Server error — try again"; }
});

// recent shortfall rides (context for the operator)
let allSettlements = [];
let settlePage = 1;
const SETTLE_PER_PAGE = 2;   // keep the panel short so columns end level

async function loadSettlements(){
  try{
    const d = await (await fetch("/api/operator/settlements")).json();
    allSettlements = d.settlements || [];
    renderSettlements();
  }catch(e){}
}

function renderSettlements(){
  const box = $("settle-list");
  if(!box) return;
  const dateVal = $("settle-date") ? $("settle-date").value : "";
  let list = allSettlements;
  if(dateVal) list = allSettlements.filter(s => (s.exited_at||"").slice(0,10) === dateVal);
  if(!list.length){
    box.innerHTML = '<p class="empty">'+(dateVal?"No settlements on this date.":"No cash settlements yet.")+'</p>';
    $("settle-pager").innerHTML = ""; return;
  }
  const pages = Math.ceil(list.length / SETTLE_PER_PAGE);
  if(settlePage > pages) settlePage = pages;
  const slice = list.slice((settlePage-1)*SETTLE_PER_PAGE, settlePage*SETTLE_PER_PAGE);
  box.innerHTML = slice.map(s=>`
    <div class="tx-row">
      <div class="tx-left"><span class="tx-name">${s.name} · ${s.ride_code}</span>
        <span class="tx-time">${s.board_stop} → ${s.exit_stop} · Rs ${s.shortfall} cash</span></div>
      <div class="tx-right">
        <span class="tx-status ${s.settled?'ok':'bad'}">${s.settled?'Settled':'Pending'}</span></div>
    </div>`).join("");
  $("settle-pager").innerHTML = pages>1 ? `
    <button class="pg-btn" ${settlePage<=1?"disabled":""} id="sp-prev">‹</button>
    <span class="pg-info">${settlePage}/${pages}</span>
    <button class="pg-btn" ${settlePage>=pages?"disabled":""} id="sp-next">›</button>` : "";
  const sp=$("sp-prev"), sn=$("sp-next");
  if(sp) sp.onclick=()=>{ if(settlePage>1){settlePage--;renderSettlements();} };
  if(sn) sn.onclick=()=>{ if(settlePage<pages){settlePage++;renderSettlements();} };
}

if($("settle-date")) $("settle-date").addEventListener("change", ()=>{ settlePage=1; renderSettlements(); });
if($("settle-clear")) $("settle-clear").addEventListener("click", ()=>{ $("settle-date").value=""; settlePage=1; renderSettlements(); });
if($("settle-download")) $("settle-download").addEventListener("click", ()=>{
  const d=$("settle-date").value; window.open("/api/operator/settlements.pdf"+(d?"?date="+d:""), "_blank");
});

// ---------- init + poll ----------
async function init(){
  await resolveName();
  document.getElementById("op-driver").textContent = driverName;
  document.getElementById("op-driver-id").textContent = driverId ? "ID " + driverId : "";
  document.getElementById("op-bus").textContent = BUS;
  await loadRoutes(); await loadState(); loadStats(); loadTaps(); loadSettlements();
}

// logout -> back to operator login
document.getElementById("logout-btn").addEventListener("click", () => {
  location.href = "/login/operator";
});

init();
setInterval(()=>{ loadState(); loadStats(); loadTaps(); }, 3000);