// ================= TransitOS admin - unified =================

const $ = id => document.getElementById(id);

// ---- sidebar nav ----
const navItems = document.querySelectorAll(".nav-item");
const sections = document.querySelectorAll(".section");
const titles = { dashboard:"Dashboard", passengers:"Passengers", operators:"Operators", cards:"RFID Cards",
  transactions:"Transactions", recharges:"Recharges", routes:"Routes & Fares" };
navItems.forEach(item => item.addEventListener("click", () => {
  navItems.forEach(n => n.classList.remove("active"));
  item.classList.add("active");
  const sec = item.dataset.section;
  sections.forEach(s => s.classList.remove("active"));
  $("sec-" + sec).classList.add("active");
  $("topbar-title").textContent = titles[sec] || sec;
  if (sec === "routes") { loadSettings(); loadRoutes(); }
}));

$("topbar-date").textContent = new Date().toLocaleDateString("en-US",
  {weekday:"long", year:"numeric", month:"long", day:"numeric"});

// ---- helpers ----
const rs = n => "Rs " + Math.round(Number(n) || 0);
function fmt(ts){ if(!ts) return "—"; const d=new Date(String(ts).replace(" ","T"));
  if(isNaN(d)) return ts;
  return d.toLocaleDateString(undefined,{month:"short",day:"numeric"})+" · "+d.toLocaleTimeString(undefined,{hour:"2-digit",minute:"2-digit"}); }
let toastTimer=null;
function toast(m){ const t=$("toast"); t.textContent=m; t.classList.add("show");
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>t.classList.remove("show"),2400); }

// ==========================================================
//  CONSOLE (dashboard / passengers / cards / transactions / recharges)
// ==========================================================
let cards=[], txns=[], recharges=[], operators=[];

async function loadAll(){
  try{ const d = await (await fetch("/api/admin/data")).json();
    cards=d.cards||[]; txns=d.transactions||[]; recharges=d.recharges||[]; operators=d.operators||[];
  } catch(e){ return; }
  renderKPIs(); renderCards(); renderPassengers(); renderOperators(); renderTransactions();
  renderRecharges(); renderRouteBars(); renderRecentRecharges();
}

function renderKPIs(){
  const rides = txns.filter(t=>t.status==="success").length;
  const rejected = txns.filter(t=>t.status==="rejected").length;
  const totalBal = cards.reduce((s,c)=>s+(c.balance||0),0);
  const recharged = recharges.filter(r=>r.status==="success").reduce((s,r)=>s+(r.amount||0),0);
  const active = cards.filter(c=>c.status==="active").length;
  const blocked = cards.filter(c=>c.status==="blocked").length;
  $("kpi-rides").textContent=rides; $("kpi-balance").textContent=rs(totalBal);
  $("kpi-rejected").textContent=rejected; $("kpi-recharged").textContent=rs(recharged);
  $("kpi-active").textContent=active; $("kpi-blocked").textContent=blocked;
}

function renderRouteBars(){
  const box=$("route-bars"); const byBus={};
  txns.filter(t=>t.status==="success").forEach(t=>{ const k=t.bus_no||"Unknown"; byBus[k]=(byBus[k]||0)+(t.amount||0); });
  const entries=Object.entries(byBus).sort((a,b)=>b[1]-a[1]);
  const max=Math.max(1,...entries.map(e=>e[1]));
  box.innerHTML = entries.length ? entries.map(([bus,amt])=>`
    <div class="bar-row"><span class="bar-label">${bus}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${(amt/max*100).toFixed(0)}%"></div></div>
      <span class="bar-val">${rs(amt)}</span></div>`).join("")
    : '<p class="dim" style="padding:10px">No revenue yet.</p>';
}

function renderRecentRecharges(){
  const box=$("recent-recharges");
  const rows=recharges.slice(0,6);
  box.innerHTML = rows.length ? rows.map(r=>`
    <div class="mini-row">
      <div class="mini-icon ${r.status==='success'?'ok':'bad'}"><i class="ti ti-cash"></i></div>
      <div><div class="mini-title">${r.name} — ${rs(r.amount)}</div>
      <div class="mini-sub mono">${r.txn_ref} · ${r.status}</div></div>
      <span class="dim" style="margin-left:auto;font-size:11px">${fmt(r.verified_at||r.initiated_at)}</span>
    </div>`).join("") : '<p class="dim" style="padding:12px">No recharges yet.</p>';
}

function renderCards(){
  const q=($("card-search").value||"").toUpperCase();
  $("card-tbody").innerHTML = cards
    .filter(c=>c.uid.toUpperCase().includes(q)||(c.name||"").toUpperCase().includes(q))
    .map(c=>`<tr>
      <td class="mono">${c.uid}</td><td>${c.name}</td>
      <td>${c.card_type==='master'?'<span class="pill pill-blue">MASTER</span>':'<span class="pill">passenger</span>'}</td>
      <td>${rs(c.balance)}</td>
      <td><span class="status-pill ${c.status==='active'?'ok':'bad'}">${c.status}</span></td>
      <td>${c.status==='active'
        ? `<button class="btn-ghost btn-sm" onclick="blockCard('${c.uid}')">Block</button>`
        : `<button class="btn-ghost btn-sm" onclick="unblockCard('${c.uid}')">Unblock</button>`}</td>
    </tr>`).join("") || '<tr><td colspan="6" class="dim">No cards.</td></tr>';
}
$("card-search").addEventListener("input", renderCards);
async function blockCard(uid){ await fetch(`/api/admin/card/${uid}/block`,{method:"POST"}); toast(`Card ${uid} blocked`); loadAll(); }
async function unblockCard(uid){ await fetch(`/api/admin/card/${uid}/unblock`,{method:"POST"}); toast(`Card ${uid} unblocked`); loadAll(); }
window.blockCard=blockCard; window.unblockCard=unblockCard;

function renderPassengers(){
  const q=($("passenger-search").value||"").toUpperCase();
  $("passenger-tbody").innerHTML = cards
    .filter(c=>(c.name||"").toUpperCase().includes(q)||c.uid.toUpperCase().includes(q)||(c.phone||"").includes(q))
    .map(c=>`<tr>
      <td>${c.name}</td>
      <td>${c.phone||'<span class="dim">—</span>'}</td>
      <td>${c.email||'<span class="dim">—</span>'}</td>
      <td class="mono">${c.uid}</td>
      <td>${rs(c.balance)}</td>
      <td><span class="status-pill ${c.status==='active'?'ok':'bad'}">${c.status}</span></td>
      <td class="row-actions">
        <button class="btn-ghost btn-sm" onclick='editPassenger(${JSON.stringify(c).replace(/'/g,"&#39;")})'>Edit</button>
        ${c.status==='active'
        ? `<button class="btn-ghost btn-sm" onclick="blockCard('${c.uid}')">Block</button>`
        : `<button class="btn-ghost btn-sm" onclick="unblockCard('${c.uid}')">Unblock</button>`}</td>
    </tr>`).join("") || '<tr><td colspan="7" class="dim">No passengers.</td></tr>';
}
$("passenger-search").addEventListener("input", renderPassengers);

function renderOperators(){
  $("operator-tbody").innerHTML = operators.length ? operators.map(o=>`<tr>
      <td>${o.name.replace(/^Master-/,'')}</td>
      <td class="mono">${o.uid}</td>
      <td><span class="pill pill-blue">${o.login_id||'—'}</span></td>
      <td><span class="status-pill ${o.status==='active'?'ok':'bad'}">${o.status}</span></td>
      <td>${o.status==='active'
        ? `<button class="btn-ghost btn-sm" onclick="blockCard('${o.uid}')">Block</button>`
        : `<button class="btn-ghost btn-sm" onclick="unblockCard('${o.uid}')">Unblock</button>`}</td>
    </tr>`).join("") : '<tr><td colspan="5" class="dim">No operators registered. Operators sign up via the operator portal.</td></tr>';
}

let txFilter="all";
function renderTransactions(){
  let rows=txns;
  if(txFilter==="success") rows=txns.filter(t=>t.status==="success");
  else if(txFilter==="rejected") rows=txns.filter(t=>t.status==="rejected");
  $("tx-tbody").innerHTML = rows.map(t=>`
    <tr><td>T-${String(t.transaction_id).padStart(4,'0')}</td>
    <td>${t.name}</td><td>${t.bus_no||"—"}</td>
    <td>${t.status==="rejected"?"—":rs(t.amount)}</td>
    <td><span class="status-pill ${t.status==='success'?'ok':'bad'}">${t.status}</span></td>
    <td class="dim">${fmt(t.timestamp)}</td></tr>`).join("")
    || '<tr><td colspan="6" class="dim">No transactions.</td></tr>';
}
$("tx-filter").addEventListener("click", e=>{
  if(!e.target.classList.contains("ftab")) return;
  document.querySelectorAll(".ftab").forEach(b=>b.classList.remove("active"));
  e.target.classList.add("active"); txFilter=e.target.dataset.f; renderTransactions();
});

function renderRecharges(){
  $("recharge-tbody").innerHTML = recharges.map(r=>{
    const cls=r.status==='success'?'ok':r.status==='failed'?'bad':'warn';
    return `<tr><td class="mono">${r.txn_ref}</td><td>${r.name}</td><td class="mono">${r.uid}</td>
      <td>${rs(r.amount)}</td><td><span class="status-pill ${cls}">${r.status}</span></td>
      <td class="dim">${fmt(r.initiated_at)}</td><td class="dim">${fmt(r.verified_at)}</td></tr>`;
  }).join("") || '<tr><td colspan="7" class="dim">No recharges yet.</td></tr>';
}

// add / edit passenger modal
let editingUid = null;   // null = add mode, else = editing that uid

$("add-passenger-btn").addEventListener("click", ()=>{
  editingUid = null;
  $("modal-passenger-title").textContent = "Add Passenger";
  ["f-name","f-phone","f-email","f-uid","f-balance"].forEach(id=>$(id).value="");
  $("row-uid").style.display=""; $("row-balance").style.display="";
  $("f-uid").readOnly=false;
  $("save-passenger-btn").textContent="Save Passenger";
  $("modal-passenger").classList.add("open"); $("modal-backdrop").classList.add("open");
});

function editPassenger(c){
  editingUid = c.uid;
  $("modal-passenger-title").textContent = "Edit Passenger";
  $("f-name").value = c.name || "";
  $("f-phone").value = c.phone || "";
  $("f-email").value = c.email || "";
  $("f-uid").value = c.uid;
  $("row-uid").style.display="";           // show UID read-only for reference
  $("f-uid").readOnly=true;
  $("row-balance").style.display="none";   // balance edited elsewhere, not here
  $("save-passenger-btn").textContent="Save Changes";
  $("modal-passenger").classList.add("open"); $("modal-backdrop").classList.add("open");
}
window.editPassenger = editPassenger;

$("save-passenger-btn").addEventListener("click", async ()=>{
  const name=$("f-name").value.trim(), phone=$("f-phone").value.trim(), email=$("f-email").value.trim();
  if(!name){ toast("Name required"); return; }

  if(editingUid){
    // EDIT existing
    const r=await fetch(`/api/admin/passenger/${editingUid}`,{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({name,phone,email})});
    if(r.ok){ toast(`Updated ${name}`); closeModals(); loadAll(); }
    else { const e=await r.json();
      toast(e.error==="phone_exists"?"Phone already in use":e.error==="email_exists"?"Email already in use":"Could not update"); }
  } else {
    // ADD new
    const uid=$("f-uid").value.trim(), balance=$("f-balance").value||0;
    if(!uid){ toast("Card UID required"); return; }
    const r=await fetch("/api/admin/passenger",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({name,phone,email,uid,balance})});
    if(r.ok){ toast(`Passenger ${name} added`); closeModals(); loadAll(); }
    else { const e=await r.json();
      toast(e.error==="uid_exists"?"That UID already exists":e.error==="phone_exists"?"Phone already in use":"Could not add passenger"); }
  }
});
function closeModals(){ document.querySelectorAll(".modal").forEach(m=>m.classList.remove("open")); $("modal-backdrop").classList.remove("open"); }
document.querySelectorAll("[data-modal]").forEach(b=>b.addEventListener("click", closeModals));
$("modal-backdrop").addEventListener("click", closeModals);
