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
