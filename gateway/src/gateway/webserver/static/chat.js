"use strict";

const ISSUER = "http://127.0.0.1:8080/realms/demo";
const CLIENT_ID = "demo-cli";
const SCOPE = "openid";
const TOKEN_KEY = "demo_chat_token";
const ID_TOKEN_KEY = "demo_chat_id_token";
const VERIFIER_KEY = "demo_chat_pkce_verifier";
const STATE_KEY = "demo_chat_pkce_state";
let pending = null;
// Bumped on logout or expiry, so late responses of the old session are never shown.
let session = 0;
let sending = false;

const els = {
  login: document.getElementById("login"),
  logout: document.getElementById("logout"),
  authStatus: document.getElementById("auth-status"),
  message: document.getElementById("message"),
  model: document.getElementById("model"),
  send: document.getElementById("send"),
  chatError: document.getElementById("chat-error"),
  answer: document.getElementById("answer"),
  tools: document.getElementById("tools"),
  usage: document.getElementById("usage"),
  trace: document.getElementById("trace"),
  trail: document.getElementById("trail"),
  document: document.getElementById("document"),
  upload: document.getElementById("upload"),
  uploadError: document.getElementById("upload-error"),
  uploadOk: document.getElementById("upload-ok"),
  usageButton: document.getElementById("usage-button"),
  usageError: document.getElementById("usage-error"),
  usageView: document.getElementById("usage-view"),
};

function redirectUri() {
  return window.location.origin + window.location.pathname;
}

function base64UrlEncode(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary)
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
}

function randomString(length) {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  const values = crypto.getRandomValues(new Uint8Array(length));
  let out = "";
  for (let i = 0; i < values.length; i += 1) {
    out += chars[values[i] % chars.length];
  }
  return out;
}

function token() {
  return sessionStorage.getItem(TOKEN_KEY);
}

function setToken(value) {
  if (value) {
    sessionStorage.setItem(TOKEN_KEY, value);
  } else {
    sessionStorage.removeItem(TOKEN_KEY);
  }
}

function updateAuthUI() {
  const loggedIn = !!token();
  els.login.hidden = loggedIn;
  // An expired session still has an identity provider session to end.
  els.logout.hidden = !loggedIn && !sessionStorage.getItem(ID_TOKEN_KEY);
  els.authStatus.textContent = loggedIn ? "Logged in." : "Not logged in.";
  els.send.disabled = sending || !loggedIn || els.message.value.length === 0;
  els.upload.disabled = !loggedIn || els.document.files.length === 0;
}

function clearQuery() {
  window.history.replaceState(null, document.title, window.location.pathname);
}

async function exchangeCode(code, verifier) {
  const response = await fetch(`${ISSUER}/protocol/openid-connect/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: redirectUri(),
      client_id: CLIENT_ID,
      code_verifier: verifier,
    }),
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error_description || `Token exchange failed (${response.status}).`);
  }
  if (!data.access_token) {
    throw new Error("Token exchange returned no access token.");
  }
  return data;
}

async function handleLogin() {
  const verifier = randomString(64);
  const state = randomString(24);
  sessionStorage.setItem(VERIFIER_KEY, verifier);
  sessionStorage.setItem(STATE_KEY, state);

  const params = new URLSearchParams({
    response_type: "code",
    client_id: CLIENT_ID,
    redirect_uri: redirectUri(),
    scope: SCOPE,
    state,
    code_challenge: base64UrlEncode(
      await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))
    ),
    code_challenge_method: "S256",
  });
  window.location.href = `${ISSUER}/protocol/openid-connect/auth?${params}`;
}

async function handleRedirect() {
  const query = new URLSearchParams(window.location.search);
  const error = query.get("error");
  const code = query.get("code");
  const state = query.get("state");

  if (error) {
    els.authStatus.textContent = `Login cancelled: ${error}.`;
    clearQuery();
    updateAuthUI();
    return;
  }
  if (code) {
    const expectedState = sessionStorage.getItem(STATE_KEY);
    const verifier = sessionStorage.getItem(VERIFIER_KEY);
    if (!expectedState || !verifier || state !== expectedState) {
      sessionStorage.removeItem(STATE_KEY);
      sessionStorage.removeItem(VERIFIER_KEY);
      els.authStatus.textContent = "Login rejected: state did not match.";
      clearQuery();
      updateAuthUI();
      return;
    }
    try {
      const data = await exchangeCode(code, verifier);
      setToken(data.access_token);
      if (data.id_token) {
        sessionStorage.setItem(ID_TOKEN_KEY, data.id_token);
      }
      els.authStatus.textContent = "Logged in.";
    } catch (err) {
      els.authStatus.textContent = `Login failed: ${err.message}.`;
    }
    sessionStorage.removeItem(STATE_KEY);
    sessionStorage.removeItem(VERIFIER_KEY);
    clearQuery();
  }
  updateAuthUI();
}

function logout() {
  const idToken = sessionStorage.getItem(ID_TOKEN_KEY);
  sessionStorage.removeItem(ID_TOKEN_KEY);
  setToken(null);
  clearSensitive();
  updateAuthUI();
  els.authStatus.textContent = "Logged out.";
  const params = new URLSearchParams({ client_id: CLIENT_ID, post_logout_redirect_uri: redirectUri() });
  if (idToken) params.set("id_token_hint", idToken);
  window.location.href = `${ISSUER}/protocol/openid-connect/logout?${params}`;
}

function errorPanel(panel, title, message) {
  panel.hidden = false;
  panel.textContent = "";
  if (title) {
    const line = document.createElement("div");
    line.textContent = title;
    panel.appendChild(line);
  }
  if (message) {
    const line = document.createElement("div");
    line.textContent = message;
    panel.appendChild(line);
  }
}

function clearPanel(panel) {
  panel.hidden = true;
  panel.textContent = "";
}

function clearSensitive() {
  session += 1;
  pending = null;
  els.message.value = "";
  els.document.value = "";
  els.answer.textContent = "";
  els.tools.textContent = "";
  els.usage.textContent = "";
  els.trace.textContent = "";
  els.trail.textContent = "";
  els.uploadOk.textContent = "";
  els.usageView.textContent = "";
  clearPanel(els.chatError);
  clearPanel(els.uploadError);
  clearPanel(els.usageError);
}

function expireSession() {
  setToken(null);
  clearSensitive();
  updateAuthUI();
  els.authStatus.textContent = "Session expired - log in again.";
}

function serverError(body) {
  const error = body && body.error ? body.error : {};
  return { code: error.code || "error", message: error.message || String(body) };
}

function showError(panel, body, status) {
  const parsed = serverError(body);
  const requestId = body && body.error && body.error.request_id ? ` (request ${body.error.request_id})` : "";
  errorPanel(panel, `[${status}] ${parsed.code}${requestId}`, parsed.message);
}

async function api(path, { method = "GET", headers: extraHeaders, body } = {}) {
  const headers = {};
  const tokenValue = token();
  if (tokenValue) {
    headers["Authorization"] = `Bearer ${tokenValue}`;
  }
  if (body !== undefined) {
    headers["content-type"] = "application/json";
  }
  Object.assign(headers, extraHeaders);
  const started = session;
  const response = await fetch(path, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }
  if (started !== session) {
    const error = { code: "session_expired", message: "Session expired - log in again." };
    return { response: { ok: false, status: 401 }, data: { error } };
  }
  return { response, data };
}

function formatArgs(args) {
  if (args === undefined || args === null) {
    return "—";
  }
  if (typeof args === "string") {
    return args;
  }
  return JSON.stringify(args, null, 2);
}

function renderAnswer(text) {
  els.answer.textContent = "";
  if (!text) {
    return;
  }
  const pre = document.createElement("pre");
  pre.textContent = text;
  els.answer.appendChild(pre);
}

function renderTools(calls) {
  els.tools.textContent = "";
  if (!Array.isArray(calls) || calls.length === 0) {
    return;
  }
  const heading = document.createElement("h3");
  heading.textContent = "Tool calls";
  els.tools.appendChild(heading);
  const list = document.createElement("ul");
  for (const call of calls) {
    const item = document.createElement("li");
    const name = document.createElement("div");
    name.textContent = `name: ${call.name ?? "—"}`;
    const args = document.createElement("div");
    args.textContent = `args: ${formatArgs(call.args)}`;
    const summary = document.createElement("div");
    summary.textContent = `result_summary: ${call.result_summary ?? "—"}`;
    item.appendChild(name);
    item.appendChild(args);
    item.appendChild(summary);
    list.appendChild(item);
  }
  els.tools.appendChild(list);
}

function renderTrail(data) {
  els.trail.textContent = "";
  const outcome = data && data.outcome;
  const trail = Array.isArray(data && data.trail) ? data.trail : [];
  const citations = Array.isArray(data && data.citations) ? data.citations : [];
  if (outcome === undefined && trail.length === 0 && citations.length === 0) {
    return;
  }
  if (outcome !== undefined) {
    const line = document.createElement("div");
    line.textContent = `Outcome: ${outcome}`;
    els.trail.appendChild(line);
  }
  if (trail.length > 0) {
    const heading = document.createElement("h3");
    heading.textContent = "Steps";
    els.trail.appendChild(heading);
    const list = document.createElement("ol");
    for (const step of trail) {
      const item = document.createElement("li");
      const fields = [
        `agent: ${step && step.agent !== undefined ? step.agent : "-"}`,
        `framework: ${step && step.framework !== undefined ? step.framework : "-"}`,
        `status: ${step && step.status !== undefined ? step.status : "-"}`,
        `summary: ${step && step.summary !== undefined ? step.summary : "-"}`,
        `ms: ${step && step.ms !== undefined ? step.ms : "-"}`,
      ];
      for (const text of fields) {
        const div = document.createElement("div");
        div.textContent = text;
        item.appendChild(div);
      }
      list.appendChild(item);
    }
    els.trail.appendChild(list);
  }
  if (citations.length > 0) {
    const heading = document.createElement("h3");
    heading.textContent = "Citations";
    els.trail.appendChild(heading);
    const list = document.createElement("ul");
    for (const id of citations) {
      const item = document.createElement("li");
      item.textContent = id;
      list.appendChild(item);
    }
    els.trail.appendChild(list);
  }
}

function renderUsage(usage) {
  els.usage.textContent = "";
  if (!usage) {
    return;
  }
  const lines = [];
  if (usage.input_tokens !== undefined) {
    lines.push(`input_tokens: ${usage.input_tokens}`);
  }
  if (usage.output_tokens !== undefined) {
    lines.push(`output_tokens: ${usage.output_tokens}`);
  }
  if (usage.cost !== undefined) {
    lines.push(`cost (micro-units): ${usage.cost}`);
  }
  if (lines.length === 0) {
    return;
  }
  const heading = document.createElement("h3");
  heading.textContent = "Usage";
  els.usage.appendChild(heading);
  const pre = document.createElement("pre");
  pre.textContent = lines.join("\n");
  els.usage.appendChild(pre);
}

function renderTrace(traceId) {
  els.trace.textContent = "";
  if (!traceId) {
    return;
  }
  const heading = document.createElement("h3");
  heading.textContent = "Trace";
  els.trace.appendChild(heading);
  const link = document.createElement("a");
  link.href = `http://127.0.0.1:16686/trace/${traceId}`;
  link.textContent = traceId;
  const wrapper = document.createElement("div");
  wrapper.textContent = "";
  wrapper.appendChild(link);
  els.trace.appendChild(wrapper);
}

async function sendChat() {
  if (sending) return;
  clearPanel(els.chatError);
  els.answer.textContent = "";
  els.tools.textContent = "";
  els.usage.textContent = "";
  els.trace.textContent = "";
  els.trail.textContent = "";

  const body = {
    message: els.message.value,
    model: els.model.value,
  };
  const payload = JSON.stringify(body);
  if (pending === null || pending.payload !== payload) {
    pending = { key: crypto.randomUUID(), payload };
  }

  sending = true;
  updateAuthUI();
  try {
    const { response, data } = await api("/api/chat", {
      method: "POST",
      headers: { "Idempotency-Key": pending.key },
      body,
    });

    // The key survives anything but a readable answer, so a retry cannot run twice.
    if (response.ok && typeof data?.answer === "string") {
      pending = null;
      renderAnswer(data.answer);
      renderTools(data.tool_calls);
      renderUsage(data.usage);
      renderTrace(data.trace_id);
      renderTrail(data);
    } else if (response.ok) {
      errorPanel(els.chatError, "Request failed", "Incomplete response. Send again to retry safely.");
    } else {
      if (response.status === 401) expireSession();
      // The server asks for a new key: this one can only ever fail again.
      if (data?.error?.code === "request_failed") pending = null;
      showError(els.chatError, data, response.status);
    }
  } catch (err) {
    errorPanel(els.chatError, "Request failed", "No response. Send again to retry safely.");
  } finally {
    sending = false;
    updateAuthUI();
  }
}

async function uploadDocument() {
  clearPanel(els.uploadError);
  els.uploadOk.textContent = "";

  const file = els.document.files[0];
  if (!file) {
    return;
  }
  const text = await file.text();
  const response = await api("/api/documents", {
    method: "POST",
    body: { name: file.name, content: text },
  });

  if (!response.response.ok) {
    if (response.response.status === 401) expireSession();
    showError(els.uploadError, response.data, response.response.status);
    return;
  }
  els.uploadOk.textContent = `Uploaded ${file.name}.`;
}

async function loadUsage() {
  clearPanel(els.usageError);
  els.usageView.textContent = "";

  const response = await api("/api/usage/me");

  if (!response.response.ok) {
    if (response.response.status === 401) {
      expireSession();
    }
    showError(els.usageError, response.data, response.response.status);
    return;
  }

  const data = response.data || {};
  els.usageView.textContent = "";

  const budget = document.createElement("div");
  budget.textContent =
    data.budget instanceof Object
      ? `Budget (micro-units): limit ${data.budget.limit}, used ${data.budget.used}, reserved ${data.budget.reserved}`
      : "Budget: none";
  els.usageView.appendChild(budget);

  const models = Array.isArray(data.models) ? data.models : [];
  if (models.length > 0) {
    const heading = document.createElement("h3");
    heading.textContent = "Per model";
    els.usageView.appendChild(heading);
    const list = document.createElement("ul");
    for (const row of models) {
      const item = document.createElement("li");
      const parts = [];
      if (row.model !== undefined) parts.push(`model: ${row.model}`);
      if (row.input_tokens !== undefined) parts.push(`input_tokens: ${row.input_tokens}`);
      if (row.output_tokens !== undefined) parts.push(`output_tokens: ${row.output_tokens}`);
      if (row.cost !== undefined) parts.push(`cost: ${row.cost}`);
      item.textContent = parts.join("  ");
      list.appendChild(item);
    }
    els.usageView.appendChild(list);
  }
}

els.login.addEventListener("click", handleLogin);
els.logout.addEventListener("click", logout);
els.message.addEventListener("input", updateAuthUI);
els.document.addEventListener("input", updateAuthUI);
els.send.addEventListener("click", sendChat);
els.upload.addEventListener("click", uploadDocument);
els.usageButton.addEventListener("click", loadUsage);

handleRedirect();
updateAuthUI();
