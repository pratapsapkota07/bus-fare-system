// ---- Read uid + amount from URL ----
const params = new URLSearchParams(location.search);
const uid = params.get("uid");
const amount = parseInt(params.get("amount")) || 0;

const RECEIVER = {
  name: "City Transit Pvt. Ltd.",
  bank: "Nepal Investment Bank",
  account: "0123 4567 8901 234"
};

// ---- Validate amount ----
if (!uid || amount < 1) {
  const banner = document.getElementById("errorBanner");
  if (banner) {
    banner.style.display = "block";
    banner.textContent = "No valid amount was provided. Please go back and submit your recharge amount again.";
  }
  const pv = document.getElementById("payView");
  if (pv) pv.style.display = "none";
}

// ---- Fill pay view ----
document.getElementById("receiverName").textContent = RECEIVER.name;
document.getElementById("bankName").textContent = RECEIVER.bank;
document.getElementById("accountNumber").textContent = RECEIVER.account;
document.getElementById("amountValue").textContent = amount.toFixed(2);

// ---- Pay now -> initiate + verify against the REAL backend ----
document.getElementById("payBtn").addEventListener("click", async () => {
  const btn = document.getElementById("payBtn");
  btn.disabled = true;
  btn.classList.add("loading");
  btn.innerHTML = '<span class="spinner"></span> Processing…';

  try {
    // Step 1: initiate — server creates the transaction, returns real ref
    const initRes = await fetch(`/api/passenger/${uid}/recharge/initiate`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({amount})
    });
    const init = await initRes.json();
    if (!initRes.ok) throw new Error(init.error || "initiate failed");

    // Step 2: verify — server credits balance on success, returns result
    const verRes = await fetch(`/api/passenger/${uid}/recharge/verify`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({txn_ref: init.txn_ref})
    });
    const ver = await verRes.json();

    if (ver.status === "success") {
      showReceipt(init.txn_ref, ver.balance);
    } else {
      // payment declined by the mock gateway
      btn.disabled = false;
      btn.classList.remove("loading");
      btn.textContent = "Pay now";
      const banner = document.getElementById("errorBanner");
      banner.style.display = "block";
      banner.textContent = ver.reason || "Payment was declined by the gateway. Please try again.";
    }
  } catch (e) {
    btn.disabled = false;
    btn.classList.remove("loading");
    btn.textContent = "Pay now";
    alert("Could not process payment — is the server running?");
  }
});

// ---- Show the receipt with REAL data from the server ----
function showReceipt(txnRef, newBalance) {
  document.getElementById("rcptReceiver").textContent = RECEIVER.name;
  document.getElementById("rcptBank").textContent = RECEIVER.bank;
  document.getElementById("rcptAccount").textContent = RECEIVER.account;
  document.getElementById("rcptTxn").textContent = txnRef;                 // real server ref, not JS-generated
  document.getElementById("rcptDate").textContent = new Date().toLocaleString();
  document.getElementById("rcptAmount").textContent = "Rs. " + amount.toFixed(2);

  document.getElementById("payView").style.display = "none";
  document.getElementById("receiptView").style.display = "block";
}

// ---- Back to passenger app ----
document.getElementById("doneBtn").addEventListener("click", () => {
  location.href = `/passenger?uid=${uid}`;
});