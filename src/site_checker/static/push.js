// BraveRave: колокольчик на карте. Включает и выключает пуш-уведомления на этом устройстве.
// Подключается, только когда в «Настройки → Оповещения» включены пуши.
(function () {
  const btn = document.getElementById("pushBtn");
  const panel = document.getElementById("pushPanel");
  if (!btn || !panel) return;
  const L = window.PUSH_L || {};
  const isAdmin = !document.body.classList.contains("viewer");
  const ua = navigator.userAgent;
  const ios = /iphone|ipad|ipod/i.test(ua) || (/macintosh/i.test(ua) && navigator.maxTouchPoints > 1);
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function keyBytes(b64) {
    const s = (b64 + "=".repeat((4 - (b64.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
  }
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return r.json().catch(() => ({}));
  }
  function el(tag, text, cls) { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; }

  let reg = null;
  async function current() {
    if (!reg) reg = await navigator.serviceWorker.getRegistration("/");
    if (!reg) return null;
    return reg.pushManager.getSubscription();
  }

  async function render(note) {
    panel.replaceChildren();
    const sub = supported && window.isSecureContext ? await current().catch(() => null) : null;
    btn.classList.toggle("on", !!sub);
    let text = L.push_off_text, actions = [];
    if (!window.isSecureContext) text = L.push_https;
    else if (ios && !standalone) text = L.push_ios;
    else if (!supported) text = L.push_unsupported;
    else if (Notification.permission === "denied") text = L.push_denied;
    else if (sub) {
      text = L.push_on_text;
      actions.push([L.push_disable, async () => {
        await post("/api/push/unsubscribe", { endpoint: sub.endpoint });
        await sub.unsubscribe().catch(() => {});
        render();
      }]);
      if (isAdmin) actions.push([L.push_test, async () => {
        const r = await post("/api/alerts/test", { channel: "push", endpoint: sub.endpoint });
        render(r.ok ? L.push_test_sent : (r.error || "error"));
      }]);
    } else {
      actions.push([L.push_enable, async () => {
        try {
          if ((await Notification.requestPermission()) !== "granted") return render();
          reg = reg || await navigator.serviceWorker.register("/sw.js", { scope: "/" });
          await navigator.serviceWorker.ready;
          const k = await fetch("/api/push/key").then((r) => r.json());
          const s = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(k.key) });
          const r = await post("/api/push/subscribe", { subscription: s.toJSON() });
          render(r.ok ? "" : (r.error || "error"));
        } catch (e) { render(String(e && e.message || e)); }
      }]);
    }
    panel.append(el("div", text, "push-text"));
    if (note) panel.append(el("div", note, "push-note"));
    if (actions.length) {
      const row = el("div", "", "push-actions");
      for (const [label, fn] of actions) { const b = el("button", label); b.addEventListener("click", fn); row.append(b); }
      panel.append(row);
    }
  }

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    panel.classList.toggle("open");
    if (panel.classList.contains("open")) render();
  });
  document.addEventListener("click", (e) => { if (!panel.contains(e.target) && e.target !== btn) panel.classList.remove("open"); });

  if (supported && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).then((r) => { reg = r; return current(); })
      .then((s) => btn.classList.toggle("on", !!s)).catch(() => {});
  }
})();
