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
