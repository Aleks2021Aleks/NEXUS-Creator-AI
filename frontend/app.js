const yearNode = document.getElementById("year");
if (yearNode) yearNode.textContent = new Date().getFullYear();

const authModal = document.getElementById("authModal");
const paymentModal = document.getElementById("paymentModal");
const authForm = document.getElementById("authForm");
const authMessage = document.getElementById("authMessage");
const paymentStatus = document.getElementById("paymentStatus");
let authMode = "register";
let pendingPlan = null;
let activeOrderId = null;
let paymentPoller = null;

function openModal(modal) {
  modal.classList.add("is-open");
  modal.setAttribute("aria-hidden", "false");
}
function closeModal(modal) {
  modal.classList.remove("is-open");
  modal.setAttribute("aria-hidden", "true");
  if (modal === paymentModal && paymentPoller) {
    clearInterval(paymentPoller);
    paymentPoller = null;
  }
}
document.querySelectorAll("[data-close]").forEach(button => {
  button.addEventListener("click", () => closeModal(document.getElementById(button.dataset.close)));
});
document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
  backdrop.addEventListener("click", event => {
    if (event.target === backdrop) closeModal(backdrop);
  });
});

function setAuthMode(mode) {
  authMode = mode;
  document.getElementById("authTitle").innerHTML = mode === "register" ? 'Welcome to <span>NEXUS</span>' : 'Sign in to <span>NEXUS</span>';
  document.getElementById("authDescription").textContent = mode === "register"
    ? "Create an account to start your 3-day free trial."
    : "Sign in to continue to your Creator AI workspace.";
  document.getElementById("authSubmit").textContent = mode === "register" ? "Create account" : "Sign in";
  document.getElementById("switchAuth").textContent = mode === "register"
    ? "Already have an account? Sign in"
    : "New to NEXUS? Create an account";
  document.getElementById("authPassword").autocomplete = mode === "register" ? "new-password" : "current-password";
  authMessage.textContent = "";
}
document.getElementById("switchAuth").addEventListener("click", () => {
  setAuthMode(authMode === "register" ? "login" : "register");
});

function openAuth(plan = null) {
  pendingPlan = plan;
  setAuthMode("register");
  if (localStorage.getItem("nexus_access_token")) {
    if (plan) createPaymentOrder(plan);
    else closeModal(authModal);
    return;
  }
  openModal(authModal);
}
document.getElementById("startTrial").addEventListener("click", () => openAuth());
document.getElementById("buyMonthly").addEventListener("click", () => openAuth("monthly"));
document.getElementById("buyYearly").addEventListener("click", () => openAuth("yearly"));

async function apiRequest(path, options = {}) {
  const token = localStorage.getItem("nexus_access_token");
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { ...options, headers });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.detail || payload.message || "Request failed. Please try again.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

authForm.addEventListener("submit", async event => {
  event.preventDefault();
  const button = document.getElementById("authSubmit");
  button.disabled = true;
  authMessage.textContent = "Please wait…";
  try {
    const email = document.getElementById("authEmail").value.trim();
    const password = document.getElementById("authPassword").value;
    if (authMode === "register") {
      const result = await apiRequest("/api/v1/auth/register", {
        method: "POST", body: JSON.stringify({ email, password })
      });
      authMessage.textContent = result.message || "Check your email to verify your account, then sign in.";
      setAuthMode("login");
      authMessage.textContent = "Account created. Check your email for the verification link, then sign in here.";
    } else {
      const result = await apiRequest("/api/v1/auth/login", {
        method: "POST", body: JSON.stringify({ email, password })
      });
      localStorage.setItem("nexus_access_token", result.access_token);
      closeModal(authModal);
      if (pendingPlan) createPaymentOrder(pendingPlan);
      else authMessage.textContent = "";
    }
  } catch (error) {
    authMessage.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function createPaymentOrder(plan) {
  try {
    const order = await apiRequest("/api/v1/payments/orders", {
      method: "POST", body: JSON.stringify({ plan })
    });
    activeOrderId = order.order_id;
    document.getElementById("paymentPlan").textContent =
      `${order.plan_name} subscription · ${order.subscription_days} days`;
    document.getElementById("paymentAmount").textContent = `${order.amount_usdt} USDT`;
    document.getElementById("paymentAddress").value = order.receiver_address;
    document.getElementById("paymentExpiry").textContent =
      `Payment window ends: ${new Date(order.expires_at).toLocaleString()}`;
    paymentStatus.textContent = "Waiting for your USDT transfer…";
    openModal(paymentModal);
    if (paymentPoller) clearInterval(paymentPoller);
    paymentPoller = setInterval(checkPaymentStatus, 12000);
    checkPaymentStatus();
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      localStorage.removeItem("nexus_access_token");
      openAuth(plan);
    } else {
      alert(error.message);
    }
  }
}

async function checkPaymentStatus() {
  if (!activeOrderId) return;
  try {
    const result = await apiRequest(`/api/v1/payments/orders/${activeOrderId}`);
    if (result.status === "paid") {
      if (paymentPoller) clearInterval(paymentPoller);
      paymentPoller = null;
      paymentStatus.textContent = "Payment confirmed! Your NEXUS Creator AI subscription is active.";
      paymentStatus.classList.add("success-message");
    } else if (result.status === "expired") {
      if (paymentPoller) clearInterval(paymentPoller);
      paymentPoller = null;
      paymentStatus.textContent = "This payment request expired. Close this window and create a new order.";
    }
  } catch (error) {
    paymentStatus.textContent = error.message;
  }
}
document.getElementById("copyAddress").addEventListener("click", async () => {
  const address = document.getElementById("paymentAddress").value;
  try {
    await navigator.clipboard.writeText(address);
    document.getElementById("copyAddress").textContent = "Copied";
  } catch {
    document.getElementById("paymentAddress").select();
    document.execCommand("copy");
    document.getElementById("copyAddress").textContent = "Copied";
  }
});


async function restorePendingCheckout() {
  if (!localStorage.getItem("nexus_access_token")) return;
  try {
    const order = await apiRequest("/api/v1/payments/current-order");
    activeOrderId = order.order_id;
    document.getElementById("paymentPlan").textContent = `${order.plan_name} subscription`;
    document.getElementById("paymentAmount").textContent = `${order.amount_usdt} USDT`;
    document.getElementById("paymentAddress").value = order.receiver_address;
    document.getElementById("paymentExpiry").textContent = `Payment window ends: ${new Date(order.expires_at).toLocaleString()}`;
    paymentStatus.classList.remove("success-message");
    paymentStatus.textContent = order.status === "paid"
      ? "Payment confirmed! Your NEXUS Creator AI subscription is active."
      : order.status === "expired"
        ? "This payment request expired."
        : "Waiting for your USDT transfer…";
    openModal(paymentModal);
    if (order.status === "pending") {
      if (paymentPoller) clearInterval(paymentPoller);
      paymentPoller = setInterval(checkPaymentStatus, 12000);
    } else if (paymentPoller) {
      clearInterval(paymentPoller);
      paymentPoller = null;
    }
  } catch (error) {
    // No open order is normal; expired sessions are handled at next sign-in.
    if (error.status === 401) localStorage.removeItem("nexus_access_token");
  }
}
restorePendingCheckout();
