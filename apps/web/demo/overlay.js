// Injected into every demo page: a visible cursor, click ripples and hidden scrollbars.
// Headless Playwright video has no OS cursor, so viewers need this to follow actions.
(() => {
  if (window.__demoOverlay) return;
  window.__demoOverlay = true;
  // Modal <dialog>s render in the top layer above any z-index, so overlay parts must live inside the open one.
  const host = () => document.querySelector("dialog[open]") || document.body;
  window.__demoHost = host;
  const rehome = () => {
    const h = host();
    for (const el of document.querySelectorAll("#demo-cursor, .demo-spot, #demo-trace, .demo-ripple"))
      if (el.parentElement !== h) h.appendChild(el);
  };
  const install = () => {
    if (!document.body || document.getElementById("demo-cursor")) return;
    const style = document.createElement("style");
    style.textContent = `
      #demo-cursor{position:fixed;left:0;top:0;width:26px;height:26px;margin:-4px 0 0 -4px;z-index:2147483647;
        pointer-events:none;transition:transform .08s ease-out;filter:drop-shadow(0 2px 4px rgba(0,0,0,.45))}
      #demo-cursor.down{transform:scale(.82)}
      .demo-ripple{position:fixed;z-index:2147483646;pointer-events:none;width:44px;height:44px;margin:-22px 0 0 -22px;
        border-radius:50%;border:3px solid rgba(255,196,0,.95);background:rgba(255,196,0,.25);animation:demo-ripple .55s ease-out forwards}
      @keyframes demo-ripple{from{transform:scale(.3);opacity:1}to{transform:scale(1.6);opacity:0}}
      html{scrollbar-width:none;zoom:${location.protocol === "file:" ? 1 : window.__demoZoom || 1}} ::-webkit-scrollbar{display:none}
      .demo-spot{position:fixed;z-index:2147483645;pointer-events:none;border:3px solid #ffc400;border-radius:12px;
        box-shadow:0 0 0 9999px rgba(0,0,0,.35);transition:all .35s ease}`;
    document.head.appendChild(style);
    const cursor = document.createElement("div");
    cursor.id = "demo-cursor";
    cursor.innerHTML = `<svg viewBox="0 0 24 24" width="26" height="26"><path d="M3 2l7.5 19 2.6-7.6L21 10.8z" fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>`;
    let pos = { x: innerWidth / 2, y: innerHeight / 2 };
    try { pos = JSON.parse(sessionStorage.getItem("demoCursor")) || pos; } catch { /* first page */ }
    cursor.style.left = pos.x + "px";
    cursor.style.top = pos.y + "px";
    host().appendChild(cursor);
  };
  const move = (x, y) => {
    try { sessionStorage.setItem("demoCursor", JSON.stringify({ x, y })); } catch { /* opaque origin */ }
    const c = document.getElementById("demo-cursor");
    if (c) { c.style.left = x + "px"; c.style.top = y + "px"; }
  };
  // Mouse coordinates are in device px; elements inside zoomed <html> are positioned in zoomed px.
  const Z = () => location.protocol === "file:" ? 1 : window.__demoZoom || 1;
  addEventListener("mousemove", e => move(e.clientX / Z(), e.clientY / Z()), true);
  addEventListener("mousedown", e => {
    document.getElementById("demo-cursor")?.classList.add("down");
    const r = document.createElement("div");
    r.className = "demo-ripple";
    r.style.left = e.clientX / Z() + "px";
    r.style.top = e.clientY / Z() + "px";
    host().appendChild(r);
    setTimeout(() => r.remove(), 600);
  }, true);
  addEventListener("mouseup", () => document.getElementById("demo-cursor")?.classList.remove("down"), true);
  // Highlight box used by scenes to point at a result (window.__demoSpot(rect) / null).
  window.__demoSpot = rect => {
    let s = document.querySelector(".demo-spot");
    if (!rect) { s?.remove(); return; }
    if (!s) { s = document.createElement("div"); s.className = "demo-spot"; host().appendChild(s); }
    const z = location.protocol === "file:" ? 1 : window.__demoZoom || 1;
    Object.assign(s.style, { left: rect.x / z - 8 + "px", top: rect.y / z - 8 + "px", width: rect.width / z + 16 + "px", height: rect.height / z + 16 + "px" });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
  new MutationObserver(() => { install(); rehome(); }).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ["open"] });
})();
