// Shared by the dashboard and the 3D view: API calls, login, realtime stream, DOM helpers.
// Nothing here uses innerHTML: every value from the server is placed with textContent.

export class AuthError extends Error {}

export async function api(path, { method = "GET", body, anonymous = false } = {}) {
  const response = await fetch(path, {
    method,
    credentials: anonymous ? "omit" : "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : `Request failed (${response.status})`;
    const error = response.status === 401 && !anonymous ? new AuthError(detail) : new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value === null || value === undefined) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) if (child) node.append(child);
  return node;
}

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

let toastTimer;
export function toast(message, kind = "info") {
  let box = document.getElementById("toast");
  if (!box) { box = el("div", { id: "toast", role: "status" }); document.body.append(box); }
  box.textContent = message;
  box.className = `show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.className = ""; }, 4500);
}

// Resolves with the current user. Shows a login form first if there is no valid session.
export async function ensureLogin() {
  try { return await api("/api/auth/me"); } catch (error) { if (!(error instanceof AuthError)) throw error; }
  return new Promise((resolve) => {
    const message = el("p", { class: "login-error", role: "alert" });
    const username = el("input", { name: "username", autocomplete: "username", required: true, autocapitalize: "none" });
    const password = el("input", { name: "password", type: "password", autocomplete: "current-password", required: true });
    const submit = el("button", { class: "primary", type: "submit", text: "Sign in" });
    const form = el("form", { class: "login-card" },
      el("h1", { text: "HomePulse" }),
      el("p", { class: "muted", text: "Sign in to your home hub." }),
      el("label", {}, "Username", username),
      el("label", {}, "Password", password),
      message, submit);
    const overlay = el("div", { class: "login-overlay" }, form);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      submit.disabled = true;
      try {
        const me = await api("/api/auth/login", { method: "POST", body: { username: username.value, password: password.value } });
        overlay.remove();
        resolve(me);
      } catch (error) {
        message.textContent = error.message;
        password.value = "";
        submit.disabled = false;
      }
    });
    document.body.append(overlay);
    username.focus();
  });
}

export async function logout() {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  location.reload();
}

// Realtime stream with reconnect. `onStatus(true|false)` lets the page show whether it is live.
export function connect(onMessage, onStatus) {
  let delay = 1000;
  let closedByUs = false;
  let socket;
  const open = () => {
    socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    socket.onopen = () => { delay = 1000; onStatus(true); };
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.type !== "ping" && message.type !== "hello") onMessage(message);
    };
    socket.onclose = (event) => {
      onStatus(false);
      if (closedByUs) return;
      if (event.code === 4401) { location.reload(); return; }   // session ended: back to the login form
      setTimeout(open, delay);
      delay = Math.min(delay * 2, 15000);
    };
  };
  open();
  return () => { closedByUs = true; socket.close(); };
}

// Demo buttons shared by the dashboard and the 3D view. Returns update(status) to feed "demo" stream messages into.
export async function mountDemo(container, canRun, canBreak) {
  const { scenarios, status, timeScale, faults } = await api("/api/demo");
  const note = el("p", { class: "demo-note" });
  const bar = el("div", { class: "demo-progress" }, el("i", {}));
  const stop = el("button", { class: "button", text: "Stop", onclick: () => api("/api/demo", { method: "DELETE" }).catch((e) => toast(e.message, "error")) });
  const buttons = scenarios.map((scenario) => el("button", {
    class: "button", title: scenario.summary, disabled: !canRun, "data-id": scenario.id, text: `▶ ${scenario.title}`,
    onclick: () => api(`/api/demo/${scenario.id}`, { method: "POST" }).catch((e) => toast(e.message, "error")),
  }));
  const faultButtons = faults.map((fault) => el("button", {
    class: "button danger", title: fault.summary, disabled: !canBreak, text: `⚡ ${fault.title}`,
    onclick: async () => {
      try { await api(`/api/demo/faults/${fault.id}`, { method: "POST" }); toast(`${fault.title}. ${fault.summary}`); }
      catch (e) { toast(e.message, "error"); }
    },
  }));
  container.replaceChildren(
    el("div", { class: "demo-buttons" }, el("strong", { text: "Demo" }), buttons, stop),
    el("div", { class: "demo-buttons" }, el("strong", { text: "Break it" }), faultButtons),
    bar, note);
  const idle = `Pick a scenario. Demo time is compressed: 5 minutes take ${Math.round(300 / timeScale)} seconds. `
             + "The room is simulated; decisions and the fan are real.";
  const update = (s) => {
    const running = !!s.running;
    for (const button of buttons) {
      const active = running && button.dataset.id === s.scenario;
      button.classList.toggle("primary", active);
      button.textContent = `${active ? "↻" : "▶"} ${scenarios.find((x) => x.id === button.dataset.id).title}`;
    }
    stop.hidden = !running;
    bar.firstChild.style.width = running ? `${(100 * s.elapsedSeconds / s.durationSeconds).toFixed(1)}%` : "0%";
    note.textContent = running ? `${s.title}: ${s.note}` : (s.note || idle);
  };
  update(status);
  return update;
}

export const timeOf =(iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export const FAULT_TEXT = { over_temperature: "over-temperature", over_current: "over-current", sensor_timeout: "sensor timeout",
                            boot_loop: "restarting again and again" };

// Alerts as system notifications while a HomePulse page is open. (Notifications with every page closed need
// Web Push, which browsers only allow over HTTPS; see the README.)
export const notificationsAvailable = () => "Notification" in window;
export async function enableNotifications() {
  return notificationsAvailable() && (await Notification.requestPermission()) === "granted";
}
export function notify(event) {
  if (!notificationsAvailable() || Notification.permission !== "granted" || event.severity === "info") return;
  new Notification("HomePulse", { body: event.message, tag: event.id });
}
