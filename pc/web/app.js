/* ==========================================================================
   leeeed 3.0 — Unified 60 FPS Obsidian Pulse Controller
   Supports: Windows PyWebView · Android WebView · Wi-Fi LAN Remote
   ========================================================================== */
(() => {
  const isAndroid = Boolean(window.LuminaNative);
  function hasPyWebView() { return Boolean(window.pywebview && window.pywebview.api); }
  function isBrowserRemote() { return !isAndroid && !hasPyWebView() && location.protocol.startsWith("http"); }

  if (isAndroid) document.body.classList.add("platform-android");

  let wifiRemoteUrl = isAndroid ? (localStorage.getItem("leeeed_wifi_pc_url") || localStorage.getItem("lumina_wifi_pc_url") || "") : "";
  let useWifiRemote = isAndroid && (localStorage.getItem("leeeed_use_wifi") === "1" || localStorage.getItem("lumina_use_wifi") === "1") && Boolean(wifiRemoteUrl);

  const $ = (id) => document.getElementById(id);

  function syncPlatformClasses() {
    $("ym").classList.toggle("hidden", useWifiRemote || isBrowserRemote());
    document.body.classList.toggle("browser-remote", isBrowserRemote());
    document.body.classList.toggle("wifi-remote-active", useWifiRemote);
    const isAndroidBle = isAndroid && !useWifiRemote;
    $("automation-nav-label").textContent = isAndroidBle ? "Автоматизация" : "Умный ПК";
    if (isAndroidBle) {
      document.querySelectorAll(".subtab-btn.active.pc-feature").forEach((btn) => {
        selectSubtab(btn.closest(".subtab-bar").querySelector(".subtab-btn:not(.pc-feature)"));
      });
    }
    const badge = $("platform-badge");
    if (badge) badge.textContent = isAndroid ? (useWifiRemote ? "Wi-Fi → ПК" : "Android BLE") : (isBrowserRemote() ? "Wi-Fi Пульт" : "PC · BLE");
    const modeBadge = $("android-conn-mode-badge");
    if (modeBadge) modeBadge.textContent = useWifiRemote ? "Wi-Fi → ПК" : "Bluetooth";
    const rstBtn = $("btn-reset-bt");
    if (rstBtn && !rstBtn.disabled) {
      rstBtn.textContent = (isAndroid && !useWifiRemote) ? "Сброс кэша" : "Сбросить BT";
    }
    const mh = $("music-heading"), ms = $("music-sub");
    if (mh && ms) {
      if (isAndroid && !useWifiRemote) {
        mh.textContent = "Цветомузыка телефона";
        ms.textContent = "Цифровой захват с колонки / BT без микрофона или с микрофона";
      } else {
        mh.textContent = "Студийная цветомузыка ПК";
        ms.textContent = "16 полос · раздельный анализ саб-баса и ударных · WASAPI";
      }
    }
  }

  // Async non-blocking Wi-Fi proxy for Android (zero UI-thread freeze during LAN HTTP calls!)
  const wifiPending = new Map();
  let wifiReqSeq = 1;
  window.__onWifiProxyResp = (reqId, rawStr) => {
    const entry = wifiPending.get(reqId);
    if (!entry) return;
    wifiPending.delete(reqId);
    try {
      const parsed = rawStr ? JSON.parse(rawStr) : null;
      if (parsed && parsed.ok) entry.resolve(parsed.result);
      else entry.reject(new Error(parsed?.error || "Wi-Fi ошибка"));
    } catch (e) {
      entry.reject(e);
    }
  };

  async function wifiHttpCall(baseUrl, method, args) {
    if (window.LuminaNative && window.LuminaNative.wifi_proxy_call_async) {
      const reqId = wifiReqSeq++;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          if (wifiPending.delete(reqId)) reject(new Error("Wi-Fi таймаут"));
        }, 5500);
        wifiPending.set(reqId, {
          resolve: (v) => { clearTimeout(timer); resolve(v); },
          reject: (e) => { clearTimeout(timer); reject(e); },
        });
        try {
          window.LuminaNative.wifi_proxy_call_async(reqId, baseUrl, method, JSON.stringify(args));
        } catch (err) {
          clearTimeout(timer);
          wifiPending.delete(reqId);
          reject(err);
        }
      });
    }
    if (window.LuminaNative && window.LuminaNative.wifi_proxy_call) {
      const raw = window.LuminaNative.wifi_proxy_call(baseUrl, method, JSON.stringify(args));
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed && parsed.ok) return parsed.result;
      throw new Error(parsed?.error || "Wi-Fi ошибка");
    }
    const res = await fetch(baseUrl.replace(/\/+$/, "") + "/api/call", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ method, args }),
      signal: method === "get_live_tick" ? AbortSignal.timeout?.(5000) : undefined,
    });
    const data = await res.json();
    if (data && data.ok) return data.result;
    throw new Error(data?.error || "HTTP ошибка");
  }

  const Bridge = {
    async call(method, ...args) {
      if (isAndroid && useWifiRemote && wifiRemoteUrl) {
        try { return await wifiHttpCall(wifiRemoteUrl, method, args); } catch { return null; }
      }
      if (window.LuminaNative) {
        const fn = window.LuminaNative[method];
        if (!fn) return null;
        const raw = fn.apply(
          window.LuminaNative,
          args.map((a) => (typeof a === "object" && a !== null ? JSON.stringify(a) : a))
        );
        if (raw === undefined || raw === null || raw === "") return null;
        try { return JSON.parse(raw); } catch { return raw; }
      }
      if (window.pywebview && window.pywebview.api && window.pywebview.api[method]) {
        return await window.pywebview.api[method](...args);
      }
      if (location.protocol.startsWith("http")) {
        try { return await wifiHttpCall(location.origin, method, args); } catch { return null; }
      }
      return null;
    },
    fireFast(fastNativeMethod, fallbackMethod, ...args) {
      if (window.LuminaNative && !useWifiRemote && typeof window.LuminaNative[fastNativeMethod] === "function") {
        try { window.LuminaNative[fastNativeMethod](args[0]); return; } catch {}
      }
      this.call(fallbackMethod, ...args);
    },
  };

  // ==================== COLOR MATH (MATCHES PYTHON/KOTLIN LINEAR-LIGHT + CATMULL-ROM) ====================
  function hexToRgb(hex) {
    const clean = (hex || "#ffffff").trim().replace("#", "");
    const full = clean.length === 3 ? clean.split("").map((c) => c + c).join("") : clean;
    if (!/^[0-9a-fA-F]{6}$/.test(full)) return [255, 255, 255];
    const n = parseInt(full, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function rgbToHex(r, g, b) {
    return "#" + [r, g, b].map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0")).join("");
  }

  function srgbToLin(c) {
    const x = Math.max(0, Math.min(1, c));
    return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
  }

  function linToSrgb(c) {
    const x = Math.max(0, Math.min(1, c));
    return x <= 0.0031308 ? 12.92 * x : 1.055 * Math.pow(x, 1 / 2.4) - 0.055;
  }

  function lerpLinearRgb(c1, c2, t) {
    const k = Math.max(0, Math.min(1, t));
    return [0, 1, 2].map((i) => {
      const l1 = srgbToLin(c1[i] / 255), l2 = srgbToLin(c2[i] / 255);
      return Math.round(linToSrgb(l1 + (l2 - l1) * k) * 255);
    });
  }

  function catmullRomLinearRgb(p0, p1, p2, p3, u) {
    const k = Math.max(0, Math.min(1, u)), k2 = k * k, k3 = k2 * k;
    return [0, 1, 2].map((i) => {
      const l0 = srgbToLin(p0[i] / 255), l1 = srgbToLin(p1[i] / 255);
      const l2 = srgbToLin(p2[i] / 255), l3 = srgbToLin(p3[i] / 255);
      const v = 0.5 * (2 * l1 + (-l0 + l2) * k + (2 * l0 - 5 * l1 + 4 * l2 - l3) * k2 + (-l0 + 3 * l1 - 3 * l2 + l3) * k3);
      return Math.round(linToSrgb(v) * 255);
    });
  }

  function hsvToRgb(h, s, v) {
    h = ((h % 1) + 1) % 1;
    const i = Math.floor(h * 6), f = h * 6 - i;
    const p = v * (1 - s), q = v * (1 - f * s), t = v * (1 - (1 - f) * s);
    const m = i % 6;
    return [
      Math.round([v, q, p, p, t, v][m] * 255),
      Math.round([t, v, v, q, p, p][m] * 255),
      Math.round([p, p, t, v, v, q][m] * 255),
    ];
  }

  function rgbToHsv(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    let h = 0;
    const s = max === 0 ? 0 : d / max;
    if (d !== 0) {
      if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
      else if (max === g) h = ((b - r) / d + 2) / 6;
      else h = ((r - g) / d + 4) / 6;
    }
    return [h, s, max];
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  // ==================== INTERACTIVE OBSIDIAN TOOLTIPS ([data-tip]) ====================
  const tipPop = $("tip-popover");
  let activeTipTarget = null;
  function showTooltip(el) {
    if (!tipPop || !el || !el.dataset.tip) return;
    activeTipTarget = el;
    tipPop.textContent = el.dataset.tip;
    tipPop.classList.add("show");
    const rect = el.getBoundingClientRect();
    const tw = tipPop.offsetWidth || 250;
    const th = tipPop.offsetHeight || 54;
    let left = rect.left + rect.width / 2 - tw / 2;
    let top = rect.top - th - 10;
    if (top < 10) top = rect.bottom + 10;
    left = Math.max(10, Math.min(window.innerWidth - tw - 10, left));
    tipPop.style.left = `${Math.round(left)}px`;
    tipPop.style.top = `${Math.round(top)}px`;
  }
  function hideTooltip() {
    activeTipTarget = null;
    if (tipPop) tipPop.classList.remove("show");
  }
  document.addEventListener("pointerover", (e) => {
    const t = e.target.closest && e.target.closest("[data-tip]");
    if (t) showTooltip(t);
  });
  document.addEventListener("pointerout", (e) => {
    if (!activeTipTarget) return;
    const rel = e.relatedTarget;
    if (!rel || !activeTipTarget.contains(rel)) hideTooltip();
  });
  document.addEventListener("click", (e) => {
    const t = e.target.closest && e.target.closest(".tip-q[data-tip]");
    if (t) {
      e.preventDefault();
      e.stopPropagation();
      if (activeTipTarget === t) hideTooltip();
      else showTooltip(t);
    } else if (activeTipTarget) {
      hideTooltip();
    }
  });
  window.addEventListener("scroll", hideTooltip, true);

  // ==================== FILLED RANGE TRACK SYNC & PER-SLIDER RESET ====================
  const sliderResetBtns = new WeakMap();

  function isSliderDirty(input) {
    if (!input || input.type !== "range") return false;
    const defStr = input.dataset.defaultVal ?? input.defaultValue;
    const defVal = parseFloat(defStr);
    const curVal = parseFloat(input.value);
    if (Number.isNaN(defVal) || Number.isNaN(curVal)) return false;
    const step = parseFloat(input.step || "1");
    const tol = Math.max(0.0005, (Number.isNaN(step) ? 1 : step) * 0.25);
    return Math.abs(curVal - defVal) > tol;
  }

  function syncSliderFill(input) {
    if (!input || input.type !== "range") return;
    const min = parseFloat(input.min || "0");
    const max = parseFloat(input.max || "100");
    const val = parseFloat(input.value || "0");
    const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
    input.style.setProperty("--pct", Math.max(0, Math.min(100, pct)).toFixed(1) + "%");

    const resetBtn = sliderResetBtns.get(input);
    if (resetBtn) {
      const dirty = isSliderDirty(input);
      resetBtn.classList.toggle("dirty", dirty);
      const defLabel = input.dataset.defaultLabel || input.defaultValue;
      resetBtn.dataset.tip = dirty
        ? `Сбросить на ${defLabel} (или двойной клик по ползунку)`
        : `Стандартное значение (${defLabel})`;
      resetBtn.setAttribute("aria-disabled", dirty ? "false" : "true");
    }
  }

  function resetSingleSlider(input, silent = false) {
    if (!input || input.type !== "range") return false;
    if (!isSliderDirty(input)) return false;
    const defStr = input.dataset.defaultVal ?? input.defaultValue;
    input.value = defStr;
    syncSliderFill(input);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    if (activeTipTarget && activeTipTarget === sliderResetBtns.get(input)) hideTooltip();
    if (!silent) {
      const defLabel = input.dataset.defaultLabel || defStr;
      showToast(`Сброшено на ${defLabel}`);
    }
    return true;
  }

  function initSliderResets() {
    document.querySelectorAll('input[type="range"]').forEach((input) => {
      if (sliderResetBtns.has(input)) return;
      input.dataset.defaultVal = input.value;

      // Capture human-readable default text before backend state overwrites badges
      let defLabel = input.defaultValue;
      const row = input.closest(".slider-row");
      const dock = input.closest(".dock-slider");
      const customSlots = {
        "kelvin-slider": { slot: $("kelvin-val-wrap"), badge: $("kelvin-val"), cls: "inline-reset" },
        "ed-intensity": { slot: $("ed-intensity-label"), badge: $("ed-intensity-val"), cls: "inline-reset" },
      };
      const custom = customSlots[input.id];
      const badgeEl = custom?.badge || row?.querySelector(".val-badge") || dock?.querySelector(".dock-val");
      if (badgeEl && badgeEl.textContent.trim()) defLabel = badgeEl.textContent.trim();
      input.dataset.defaultLabel = defLabel;

      // Double-click any range slider to snap straight back to its studio default
      input.addEventListener("dblclick", (e) => {
        e.preventDefault();
        resetSingleSlider(input);
      });

      const mount = row || dock || custom?.slot;
      if (mount) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "slider-reset-btn" + (dock ? " dock-reset" : custom?.cls ? " " + custom.cls : "");
        btn.textContent = "↺";
        btn.setAttribute("aria-label", `Сбросить на ${defLabel}`);
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          resetSingleSlider(input);
        });
        mount.appendChild(btn);
        sliderResetBtns.set(input, btn);
      }
    });
  }

  function syncAllSliders() {
    document.querySelectorAll('input[type="range"]').forEach(syncSliderFill);
  }
  document.addEventListener("input", (e) => {
    if (e.target && e.target.type === "range") syncSliderFill(e.target);
  });

  // ==================== STATE ====================
  let appState = null;
  let selectedCategory = "all";
  let sceneSearchQuery = "";
  let favEditMode = false;
  let pendingDeleteId = null;
  let editingSceneId = null;
  let focusedStepIdx = 0;
  let editorSteps = [
    { color: "#ff0026", duration: 2.6, transition: "flow" },
    { color: "#8c00ff", duration: 1.8, transition: "flow" },
    { color: "#0044ff", duration: 2.6, transition: "flow" },
  ];
  let editorPalette = ["#00ff9d", "#00ccff", "#3a42ff", "#9f00ff"];
  let editorPreviewRunning = true;
  let editorPreviewStart = performance.now();
  let jsonMode = "export";
  let lastColorPush = 0;

  // 60 FPS Client Visual State (smoothly glides toward incoming backend ticks)
  let targetRgb = [255, 30, 66];
  let smoothRgb = [255, 30, 66];
  let livePower = true;
  let liveBrightness = 100;
  let liveMode = "solid";
  let liveAudioBands = new Array(16).fill(0);
  let peakHold = new Array(16).fill(0);
  // Ring buffer of recent RGBs so the 4 'e's in leeeed display a real trailing wave!
  const waveHistory = Array.from({ length: 48 }, () => [255, 30, 66]);
  let waveHead = 0;

  // ==================== NAVIGATION & SUB-TABS ====================
  let lastBleEventSeq = -1;
  async function refreshBleLog(force = false) {
    const box = $("ble-log-list");
    if (!box) return;
    if (!force && !$("page-device")?.classList.contains("active")) return;
    try {
      const res = await Bridge.call("get_ble_log");
      if (!res) return;
      if (res.log_path && $("ble-log-path-label")) {
        $("ble-log-path-label").textContent = `Файл лога: ${res.log_path}`;
      }
      const events = Array.isArray(res.events) ? res.events : [];
      if (!events.length) {
        box.innerHTML = `<div class="ble-log-empty">Журнал пуст</div>`;
        return;
      }
      box.innerHTML = "";
      events.forEach((ev) => {
        const line = document.createElement("div");
        line.className = "ble-log-line " + (ev.level || "info");
        const ts = document.createElement("span");
        ts.className = "ble-log-ts";
        ts.textContent = ev.ts || "";
        const msg = document.createElement("span");
        msg.className = "ble-log-msg";
        msg.textContent = ev.msg || "";
        line.appendChild(ts);
        line.appendChild(msg);
        box.appendChild(line);
      });
      box.scrollTop = box.scrollHeight;
    } catch {}
  }

  let lastTickObj = null;

  function switchTab(tab) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + tab));
    const pagesEl = document.querySelector(".pages");
    if (pagesEl) pagesEl.scrollTop = 0;
    hideTooltip();
    if (lastTickObj) applyLiveTick(lastTickObj);
    if (tab !== "music" && selectedBand >= 0) selectBand(-1);
    if (tab === "device") refreshBleLog(true);
    if (tab === "ambilight" && $("ambi-monitor") && $("ambi-monitor").options.length === 0) {
      refreshMonitors();
    }
    if (tab === "music" && $("audio-device-select") && $("audio-device-select").options.length <= 1) {
      refreshAudioDevices();
    }
    if (tab !== "editor" && $("ed-live-strip-toggle")?.checked) {
      $("ed-live-strip-toggle").checked = false;
      Bridge.call("stop_scene_preview");
    }
  }
  document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.gotoSub) {
        selectSubtab($("page-" + btn.dataset.goto).querySelector('[data-sub="' + btn.dataset.gotoSub + '"]'));
      }
      switchTab(btn.dataset.goto);
    });
  });
  $("brand-home")?.addEventListener("click", () => switchTab("color"));

  function selectSubtab(btn) {
    if (!btn || getComputedStyle(btn).display === "none") return false;
    const bar = btn.closest(".subtab-bar");
    const page = btn.closest(".page");
    bar.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
    page.querySelectorAll(":scope > .subtab-pane").forEach((p) => p.classList.toggle("active", p.id === "sub-" + btn.dataset.sub));
    hideTooltip();
    return true;
  }
  document.querySelectorAll(".subtab-bar .subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => selectSubtab(btn));
  });

  // ==================== HiDPI COLOR WHEEL & HARMONIES (GPU-ACCELERATED) ====================
  const wheelCanvas = $("color-wheel");
  const wheelCtx = wheelCanvas.getContext("2d");
  const wheelCursorEl = $("wheel-cursor");

  function drawColorWheel() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const size = Math.round(244 * dpr);
    wheelCanvas.width = size;
    wheelCanvas.height = size;
    const cx = size / 2, cy = size / 2, radius = size / 2 - 2;

    if (typeof wheelCtx.createConicGradient === "function") {
      // Sub-millisecond GPU conic gradient matching (atan2(dy, dx) + PI) / 2PI angle mapping
      wheelCtx.clearRect(0, 0, size, size);
      wheelCtx.save();
      wheelCtx.beginPath();
      wheelCtx.arc(cx, cy, radius, 0, Math.PI * 2);
      wheelCtx.closePath();
      wheelCtx.clip();

      const conic = wheelCtx.createConicGradient(Math.PI, cx, cy);
      conic.addColorStop(0 / 6, "#ff0000");
      conic.addColorStop(1 / 6, "#ffff00");
      conic.addColorStop(2 / 6, "#00ff00");
      conic.addColorStop(3 / 6, "#00ffff");
      conic.addColorStop(4 / 6, "#0000ff");
      conic.addColorStop(5 / 6, "#ff00ff");
      conic.addColorStop(6 / 6, "#ff0000");
      wheelCtx.fillStyle = conic;
      wheelCtx.fillRect(0, 0, size, size);

      const radial = wheelCtx.createRadialGradient(cx, cy, 0, cx, cy, radius);
      radial.addColorStop(0, "rgba(255,255,255,1)");
      radial.addColorStop(1, "rgba(255,255,255,0)");
      wheelCtx.fillStyle = radial;
      wheelCtx.fillRect(0, 0, size, size);
      wheelCtx.restore();
      return;
    }

    const img = wheelCtx.createImageData(size, size);
    const data = img.data;
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        const dx = x - cx, dy = y - cy, dist = Math.sqrt(dx * dx + dy * dy);
        if (dist <= radius) {
          const sat = Math.min(1, dist / radius);
          const angle = (Math.atan2(dy, dx) + Math.PI) / (2 * Math.PI);
          const [r, g, b] = hsvToRgb(angle, sat, 1);
          const idx = (y * size + x) * 4;
          data[idx] = r; data[idx + 1] = g; data[idx + 2] = b;
          data[idx + 3] = dist > radius - 1.8 ? Math.max(0, Math.round((radius - dist) * 140)) : 255;
        }
      }
    }
    wheelCtx.putImageData(img, 0, 0);
  }

  function setWheelCursorPos(px, py, hex) {
    if (!wheelCursorEl) return;
    wheelCursorEl.style.transform = `translate3d(${px.toFixed(1)}px, ${py.toFixed(1)}px, 0) translate(-50%, -50%)`;
    wheelCursorEl.style.background = hex;
  }

  function positionWheelCursorFromRgb(r, g, b) {
    const [h, s] = rgbToHsv(r, g, b);
    const size = wheelCanvas.getBoundingClientRect().width || 244;
    const radius = size / 2 - 4;
    const angle = h * 2 * Math.PI - Math.PI;
    setWheelCursorPos(size / 2 + Math.cos(angle) * s * radius, size / 2 + Math.sin(angle) * s * radius, rgbToHex(r, g, b));
  }

  // Reuse 5 harmony button nodes in-place (zero DOM teardown/recreation while dragging color wheel!)
  const HARMONY_OFFSETS = [-0.083, 0.083, 0.333, 0.5, 0.667];
  const HARMONY_LABELS = ["Аналоговый -30°", "Аналоговый +30°", "Триада +120°", "Комплементарный", "Триада -120°"];
  let harmonyDotsCache = null;

  function renderHarmonies(r, g, b) {
    const box = $("harmony-dots");
    if (!box) return;
    if (!harmonyDotsCache) {
      box.innerHTML = "";
      harmonyDotsCache = HARMONY_LABELS.map((lbl) => {
        const dot = document.createElement("button");
        dot.className = "harmony-dot";
        dot.addEventListener("click", () => {
          if (dot.dataset.hex) selectSolidColor(dot.dataset.hex, false);
        });
        box.appendChild(dot);
        return dot;
      });
    }
    const [h, s, v] = rgbToHsv(r, g, b);
    for (let i = 0; i < HARMONY_OFFSETS.length; i++) {
      const [hr, hg, hb] = hsvToRgb(h + HARMONY_OFFSETS[i], Math.max(0.45, s), Math.max(0.85, v));
      const hx = rgbToHex(hr, hg, hb);
      const dot = harmonyDotsCache[i];
      if (dot.dataset.hex !== hx) {
        dot.dataset.hex = hx;
        dot.style.background = hx;
        dot.title = `${HARMONY_LABELS[i]} (${hx.toUpperCase()})`;
      }
    }
  }

  let lastHarmonyTs = 0;
  function updateColorInputs(r, g, b, skipHarmonies = false) {
    const hex = rgbToHex(r, g, b);
    $("input-r").value = r;
    $("input-g").value = g;
    $("input-b").value = b;
    $("native-color-picker").value = hex;
    if (document.activeElement !== $("hex-input")) {
      $("hex-input").value = hex.toUpperCase();
    }
    $("hex-dot").style.background = hex;
    if (!isAndroid) $("hex-dot").style.boxShadow = `0 0 10px ${hex}`;
    const upHex = hex.toUpperCase();
    document.querySelectorAll("#favorite-swatches .swatch").forEach((sw) => {
      sw.classList.toggle("active-swatch", (sw.dataset.hex || "") === upHex);
    });
    const now = performance.now();
    if (!skipHarmonies || now - lastHarmonyTs > 90) {
      lastHarmonyTs = now;
      renderHarmonies(r, g, b);
    }
  }

  function selectSolidColor(hex, instant = false) {
    const [r, g, b] = hexToRgb(hex);
    updateColorInputs(r, g, b, false);
    positionWheelCursorFromRgb(r, g, b);
    targetRgb = [r, g, b];
    livePower = true;
    liveMode = "solid";
    Bridge.fireFast("set_solid_color_fast", "set_solid_color", rgbToHex(r, g, b), instant);
  }

  let cachedWheelRect = null;
  function pickColorFromPointer(clientX, clientY, force = false) {
    const rect = cachedWheelRect || wheelCanvas.getBoundingClientRect();
    const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2, radius = rect.width / 2 - 2;
    const dx = clientX - cx, dy = clientY - cy, dist = Math.sqrt(dx * dx + dy * dy);
    const clamped = Math.min(dist, radius);
    const [r, g, b] = hsvToRgb((Math.atan2(dy, dx) + Math.PI) / (2 * Math.PI), clamped / radius, 1);
    const hex = rgbToHex(r, g, b);

    setWheelCursorPos(rect.width / 2 + (dist ? (dx / dist) * clamped : 0), rect.height / 2 + (dist ? (dy / dist) * clamped : 0), hex);
    updateColorInputs(r, g, b, !force);
    targetRgb = [r, g, b];
    livePower = true;
    liveMode = "solid";

    const now = performance.now();
    const minGap = isAndroid ? (useWifiRemote ? 45 : 32) : 26;
    if (force || now - lastColorPush > minGap) {
      lastColorPush = now;
      Bridge.fireFast("set_solid_color_fast", "set_solid_color", hex, !force);
    }
  }

  let wheelDragging = false;
  wheelCanvas.addEventListener("pointerdown", (e) => {
    wheelDragging = true;
    cachedWheelRect = wheelCanvas.getBoundingClientRect();
    wheelCanvas.setPointerCapture(e.pointerId);
    pickColorFromPointer(e.clientX, e.clientY, true);
  });
  wheelCanvas.addEventListener("pointermove", (e) => {
    if (wheelDragging) pickColorFromPointer(e.clientX, e.clientY, false);
  });
  wheelCanvas.addEventListener("pointerup", (e) => {
    if (wheelDragging) {
      wheelDragging = false;
      pickColorFromPointer(e.clientX, e.clientY, true);
      cachedWheelRect = null;
    }
  });
  wheelCanvas.addEventListener("pointercancel", () => { wheelDragging = false; cachedWheelRect = null; });

  ["input-r", "input-g", "input-b"].forEach((id) => {
    $(id).addEventListener("input", () => {
      const r = parseInt($("input-r").value || "0", 10);
      const g = parseInt($("input-g").value || "0", 10);
      const b = parseInt($("input-b").value || "0", 10);
      selectSolidColor(rgbToHex(r, g, b), true);
    });
  });

  $("hex-input").addEventListener("change", () => {
    let raw = $("hex-input").value.trim().replace(/[^0-9a-fA-F#]/g, "");
    if (!raw.startsWith("#")) raw = "#" + raw;
    if (/^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(raw)) {
      selectSolidColor(raw, false);
    }
  });

  $("native-color-picker").addEventListener("input", (e) => selectSolidColor(e.target.value, true));

  // Windows Screen Eyedropper (2-second countdown so user can hover anywhere on screen)
  $("btn-eyedropper")?.addEventListener("click", () => {
    const btn = $("btn-eyedropper");
    if (btn.disabled) return;
    btn.disabled = true;
    showToast("Наведите курсор на любой цвет на экране (2 сек)...");
    setTimeout(async () => {
      const res = await Bridge.call("pick_screen_color");
      btn.disabled = false;
      if (res && res.ok && res.hex) {
        const [r, g, b] = hexToRgb(res.hex);
        updateColorInputs(r, g, b);
        positionWheelCursorFromRgb(r, g, b);
        targetRgb = [r, g, b];
        showToast(`Захвачен цвет ${res.hex.toUpperCase()}`);
      } else {
        showToast("Не удалось захватить цвет с экрана");
      }
    }, 2000);
  });

  // Brightness, Kelvin & Transition Smoothness (throttled fast-path on drag, exact commit on release)
  let lastBriPush = 0, lastKelPush = 0;
  $("brightness-slider").addEventListener("input", (e) => {
    const v = parseInt(e.target.value, 10);
    liveBrightness = v;
    $("brightness-val").textContent = v + "%";
    const now = performance.now();
    if (now - lastBriPush >= (isAndroid ? 36 : 22)) {
      lastBriPush = now;
      Bridge.fireFast("set_brightness_fast", "set_brightness", v);
    }
  });
  $("brightness-slider").addEventListener("change", (e) => {
    const v = parseInt(e.target.value, 10);
    liveBrightness = v;
    Bridge.fireFast("set_brightness_fast", "set_brightness", v);
  });

  $("kelvin-slider").addEventListener("input", (e) => {
    const k = parseInt(e.target.value, 10);
    $("kelvin-val").textContent = k + "K";
    const now = performance.now();
    if (now - lastKelPush >= (isAndroid ? 40 : 24)) {
      lastKelPush = now;
      Bridge.fireFast("set_kelvin_fast", "set_kelvin", k);
    }
  });
  $("kelvin-slider").addEventListener("change", (e) => {
    Bridge.fireFast("set_kelvin_fast", "set_kelvin", parseInt(e.target.value, 10));
  });

  document.querySelectorAll("[data-kelvin]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = parseInt(btn.dataset.kelvin, 10);
      $("kelvin-slider").value = k;
      $("kelvin-val").textContent = k + "K";
      syncSliderFill($("kelvin-slider"));
      Bridge.call("set_kelvin", k);
    });
  });

  document.querySelectorAll("#transition-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#transition-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      const ms = parseInt(btn.dataset.ms, 10);
      Bridge.call("set_transition_ms", ms);
      showToast(ms === 0 ? "Переходы: мгновенно" : `Плавный кроссфейд: ${ms} мс`);
    });
  });

  // Favorite Colors
  function renderFavorites(colors) {
    const box = $("favorite-swatches");
    box.classList.toggle("editing", favEditMode);
    box.innerHTML = "";
    const curHex = ($("native-color-picker")?.value || "").toUpperCase();
    (colors || []).forEach((hex, idx) => {
      const upHex = String(hex || "").toUpperCase();
      const sw = document.createElement("button");
      sw.className = "swatch" + (upHex === curHex ? " active-swatch" : "");
      sw.dataset.hex = upHex;
      sw.style.background = hex;
      sw.title = upHex;
      sw.innerHTML = `<span class="swatch-del">✕</span>`;
      sw.addEventListener("click", async () => {
        if (favEditMode) {
          const next = colors.filter((_, i) => i !== idx);
          appState.favorite_colors = (await Bridge.call("set_favorite_colors", next)) || next;
          renderFavorites(appState.favorite_colors);
          showToast("Цвет удалён");
          return;
        }
        selectSolidColor(hex, false);
      });
      box.appendChild(sw);
    });
  }

  $("toggle-fav-edit").addEventListener("click", () => {
    favEditMode = !favEditMode;
    $("toggle-fav-edit").textContent = favEditMode ? "Готово" : "Удалить";
    $("favorite-swatches").classList.toggle("editing", favEditMode);
  });

  $("add-fav-color").addEventListener("click", async () => {
    const hex = $("native-color-picker").value;
    const list = [...(appState?.favorite_colors || [])];
    if (!list.includes(hex)) {
      list.unshift(hex);
      appState.favorite_colors = (await Bridge.call("set_favorite_colors", list.slice(0, 12))) || list.slice(0, 12);
      renderFavorites(appState.favorite_colors);
      showToast("Цвет сохранён");
    }
  });

  // ==================== SCENES GALLERY & QUICK SCENES ====================
  function sceneGradientCss(scene) {
    const cols = scene.type === "generator"
      ? (scene.palette || ["#ff0026", "#0044ff"])
      : (scene.steps || []).map((s) => s.color);
    if (!cols.length) return "#ff0026";
    return cols.length === 1 ? cols[0] : `linear-gradient(90deg, ${cols.join(", ")}, ${cols[0]})`;
  }

  function sceneTypeBadge(sc) {
    if (sc.type === "generator") return "Генератор";
    const t = sc.steps?.[0]?.transition || "flow";
    if (t === "flow") return "Поток 50fps";
    if (t === "step") return "Ритм";
    return "Градиент";
  }

  function renderQuickScenes() {
    const box = $("quick-scenes-grid");
    if (!box || !appState) return;
    box.innerHTML = "";
    const all = appState.scenes || [];
    const favIds = appState.favorite_scene_ids || [];
    const ordered = [
      ...favIds.map((id) => all.find((s) => s.id === id)).filter(Boolean),
      ...all.filter((s) => !favIds.includes(s.id)),
    ].slice(0, 6);

    ordered.forEach((sc) => {
      const btn = document.createElement("button");
      btn.className = "quick-scene-btn" + (appState.mode === "scene" && appState.active_scene_id === sc.id ? " active" : "");
      btn.innerHTML = `
        <div class="quick-scene-bar" style="background-image:${sceneGradientCss(sc)}"></div>
        <div class="quick-scene-name">${sc.name}</div>
      `;
      btn.addEventListener("click", () => activateScene(sc));
      box.appendChild(btn);
    });
  }

  async function activateScene(sc) {
    await Bridge.call("start_scene", sc.id);
    if (appState) {
      appState.mode = "scene";
      appState.active_scene_id = sc.id;
    }
    liveMode = "scene";
    const slider = $("scene-speed-slider");
    slider.max = ["sparkle", "storm", "heartbeat", "fire", "candle"].includes(sc.engine) ? "1.25" : "3";
    const spd = Math.min(Number(slider.max), sc.speed || 1.0);
    slider.value = spd;
    $("scene-speed-val").textContent = spd.toFixed(2) + "×";
    syncSliderFill($("scene-speed-slider"));
    renderScenes();
    renderQuickScenes();
  }

  function renderScenes() {
    const grid = $("scenes-grid");
    if (!grid || !appState) return;
    const allScenes = appState.scenes || [];
    const allBtn = $("btn-all-scenes-count");
    if (allBtn) {
      const n = allScenes.length;
      const m10 = n % 10, m100 = n % 100;
      const word = (m10 === 1 && m100 !== 11) ? "сцена" : (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) ? "сцены" : "сцен";
      allBtn.textContent = `Все ${n} ${word} →`;
    }
    grid.innerHTML = "";
    const favIds = appState.favorite_scene_ids || [];
    const q = sceneSearchQuery.trim().toLowerCase();
    const scenes = allScenes.filter((s) => {
      const catOk =
        selectedCategory === "all" ||
        (selectedCategory === "__fav__" ? favIds.includes(s.id) : s.category === selectedCategory);
      const searchOk = !q || (s.name || "").toLowerCase().includes(q) || (s.description || "").toLowerCase().includes(q);
      return catOk && searchOk;
    });

    if (!scenes.length) {
      grid.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;"><p class="sub">Сцены по фильтру не найдены.</p></div>`;
      return;
    }

    scenes.forEach((sc) => {
      const card = document.createElement("div");
      const confirming = pendingDeleteId === sc.id;
      const isFav = favIds.includes(sc.id);
      card.className = "scene-card" + (appState.mode === "scene" && appState.active_scene_id === sc.id ? " active" : "");
      card.innerHTML = `
        <div class="scene-banner" style="background-image:${sceneGradientCss(sc)}"></div>
        <div class="scene-head-row">
          <div class="scene-title">${sc.name}</div>
          <button class="star-btn ${isFav ? "fav" : ""}" data-star="${sc.id}" title="В избранное">${isFav ? "★" : "☆"}</button>
        </div>
        <div class="scene-desc">${sc.description || ""}</div>
        <div class="scene-foot">
          <span class="scene-tag">${sceneTypeBadge(sc)}</span>
          <div class="row-gap" style="gap:5px;">
            <button class="icon-mini" data-dup="${sc.id}" title="Дублировать">Копия</button>
            <button class="icon-mini" data-edit="${sc.id}">Изм.</button>
            <button class="icon-mini ${confirming ? "confirm-del" : ""}" data-del="${sc.id}">${confirming ? "Точно?" : "✕"}</button>
          </div>
        </div>
      `;
      card.addEventListener("click", async (e) => {
        if (e.target.dataset.star) {
          e.stopPropagation();
          const res = await Bridge.call("toggle_favorite_scene", sc.id);
          if (Array.isArray(res)) appState.favorite_scene_ids = res;
          else {
            const cur = appState.favorite_scene_ids || [];
            appState.favorite_scene_ids = cur.includes(sc.id) ? cur.filter((x) => x !== sc.id) : [sc.id, ...cur];
          }
          renderScenes();
          renderQuickScenes();
          return;
        }
        if (e.target.dataset.dup) {
          e.stopPropagation();
          const copy = JSON.parse(JSON.stringify(sc));
          copy.id = "custom_" + Date.now();
          copy.name = sc.name + " (копия)";
          copy.category = "Мои";
          appState.scenes = (await Bridge.call("save_scene", copy)) || appState.scenes;
          renderScenes(); renderQuickScenes(); renderHotkeySlots();
          showToast(`Создана копия «${copy.name}»`);
          return;
        }
        if (e.target.dataset.edit) {
          e.stopPropagation();
          openSceneInEditor(sc);
          return;
        }
        if (e.target.dataset.del) {
          e.stopPropagation();
          if (pendingDeleteId !== sc.id) {
            pendingDeleteId = sc.id;
            renderScenes();
            setTimeout(() => {
              if (pendingDeleteId === sc.id) { pendingDeleteId = null; renderScenes(); }
            }, 3000);
            return;
          }
          pendingDeleteId = null;
          appState.scenes = (await Bridge.call("delete_scene", sc.id)) || appState.scenes;
          renderScenes(); renderQuickScenes(); renderHotkeySlots();
          showToast(`Сцена «${sc.name}» удалена`);
          return;
        }
        await activateScene(sc);
      });
      grid.appendChild(card);
    });
  }

  $("scene-search").addEventListener("input", (e) => {
    sceneSearchQuery = e.target.value;
    renderScenes();
  });

  document.querySelectorAll("#scene-categories .chip").forEach((ch) => {
    ch.addEventListener("click", () => {
      selectedCategory = ch.dataset.cat;
      document.querySelectorAll("#scene-categories .chip").forEach((c) => c.classList.toggle("active", c === ch));
      renderScenes();
    });
  });

  $("scene-speed-slider").addEventListener("input", (e) => {
    const v = parseFloat(e.target.value);
    $("scene-speed-val").textContent = v.toFixed(2) + "×";
    Bridge.call("set_scene_speed", v);
  });

  $("btn-new-scene").addEventListener("click", () => { resetEditor(); switchTab("editor"); });

  $("btn-reset-defaults").addEventListener("click", async () => {
    const res = await Bridge.call("reset_default_scenes");
    if (res) {
      appState.scenes = res;
      renderScenes(); renderQuickScenes(); renderHotkeySlots();
      showToast("Стандартные сцены восстановлены");
    }
  });

  // ==================== VISUAL TIMELINE & GENERATOR EDITOR ====================
  function buildDraftScene() {
    const name = $("ed-name").value.trim() || "Моя сцена";
    const type = $("ed-type").value;
    const scene = {
      id: editingSceneId || "custom_" + Date.now(),
      name,
      category: $("ed-category").value,
      description: type === "generator" ? "Свой генератор эффекта" : `${editorSteps.length} цветовых узлов`,
      type,
      speed: 1.0,
    };
    if (type === "generator") {
      scene.engine = $("ed-engine").value;
      scene.intensity = parseFloat($("ed-intensity").value);
      scene.palette = [...editorPalette];
    } else {
      scene.steps = editorSteps.map((s) => ({ ...s }));
    }
    return scene;
  }

  function pushLiveEditorPreview() {
    if ($("ed-live-strip-toggle")?.checked) {
      Bridge.call("preview_scene_live", buildDraftScene());
    }
  }

  function renderTimelineSegments() {
    const box = $("ed-timeline-segments");
    if (!box) return;
    box.innerHTML = "";
    const type = $("ed-type").value;
    if (type === "generator") {
      const seg = document.createElement("div");
      seg.className = "tl-seg";
      seg.style.flex = "1";
      seg.style.background = editorPalette.length > 1 ? `linear-gradient(90deg, ${editorPalette.join(", ")})` : editorPalette[0] || "#fff";
      seg.textContent = $("ed-engine").selectedOptions[0]?.textContent || "Генератор";
      box.appendChild(seg);
      return;
    }

    editorSteps.forEach((st, idx) => {
      const nxt = editorSteps[(idx + 1) % editorSteps.length];
      const seg = document.createElement("div");
      seg.className = "tl-seg";
      seg.style.flexGrow = String(Math.max(0.2, Number(st.duration) || 1));
      seg.style.flexBasis = "0";
      seg.style.background = st.transition === "step"
        ? st.color
        : `linear-gradient(90deg, ${st.color}, ${nxt.color})`;
      seg.textContent = `${Number(st.duration).toFixed(1)}с`;
      seg.title = `Шаг ${idx + 1}: ${st.color} (${st.duration}с)`;
      seg.addEventListener("click", () => {
        focusedStepIdx = idx;
        renderEditorSteps();
      });
      box.appendChild(seg);
    });
  }

  function evaluateEditorPreview(elapsedSec) {
    const type = $("ed-type").value;
    if (type === "generator") {
      const eng = $("ed-engine").value;
      const pal = editorPalette.map(hexToRgb);
      if (!pal.length) return { rgb: [255, 255, 255], progress: 0 };
      const progress = (elapsedSec * 0.14) % 1;
      if (eng === "rainbow") return { rgb: hsvToRgb(progress, 0.95, 1), progress };
      if (eng === "breathe") {
        const k = Math.pow(0.5 - 0.5 * Math.cos((elapsedSec / 4) * Math.PI * 2), 1.35);
        const c = pal[Math.floor(elapsedSec / 4) % pal.length];
        return { rgb: c.map((x) => Math.round(x * (0.1 + 0.9 * k))), progress: (elapsedSec / 4) % 1 };
      }
      if (eng === "fire" || eng === "candle") {
        const fl = 0.65 + 0.35 * Math.sin(elapsedSec * 9.5) * Math.cos(elapsedSec * 4.2);
        return { rgb: lerpLinearRgb(pal[0], pal[pal.length - 1], fl), progress };
      }
      if (eng === "storm") {
        const flash = Math.sin(elapsedSec * 2.1) > 0.93 ? 1 : 0;
        return { rgb: lerpLinearRgb(pal[0], pal[pal.length - 1] || [225, 240, 255], flash), progress };
      }
      if (eng === "heartbeat") {
        const cyc = (elapsedSec * 0.92) % 1;
        const b1 = Math.exp(-Math.pow((cyc - 0.14) / 0.042, 2));
        const b2 = 0.72 * Math.exp(-Math.pow((cyc - 0.30) / 0.055, 2));
        return { rgb: lerpLinearRgb(pal[0], pal[pal.length - 1] || [255, 8, 56], Math.min(1, b1 + b2)), progress: cyc };
      }
      const n = pal.length;
      const pos = (elapsedSec * 0.25) % n;
      const i = Math.floor(pos) % n;
      const u = pos - Math.floor(pos);
      const rgb = n >= 3
        ? catmullRomLinearRgb(pal[(i - 1 + n) % n], pal[i], pal[(i + 1) % n], pal[(i + 2) % n], u)
        : lerpLinearRgb(pal[i], pal[(i + 1) % n], 0.5 - 0.5 * Math.cos(u * Math.PI));
      return { rgb, progress: pos / n };
    }

    const n = editorSteps.length;
    if (!n) return { rgb: [255, 255, 255], progress: 0 };
    if (n === 1) return { rgb: hexToRgb(editorSteps[0].color), progress: 0 };
    const durs = editorSteps.map((s) => Math.max(0.08, Number(s.duration) || 1.5));
    const total = durs.reduce((a, b) => a + b, 0);
    const t = elapsedSec % total;
    let acc = 0, idx = 0, lt = 0;
    for (let i = 0; i < n; i++) {
      if (t < acc + durs[i] || i === n - 1) { idx = i; lt = (t - acc) / durs[i]; break; }
      acc += durs[i];
    }
    const cur = editorSteps[idx], nxt = editorSteps[(idx + 1) % n];
    const c1 = hexToRgb(cur.color), c2 = hexToRgb(nxt.color);
    let rgb;
    if (cur.transition === "step") rgb = c1;
    else if (cur.transition === "flow" && n >= 3) {
      rgb = catmullRomLinearRgb(
        hexToRgb(editorSteps[(idx - 1 + n) % n].color), c1, c2, hexToRgb(editorSteps[(idx + 2) % n].color), lt
      );
    } else if (cur.transition === "linear") rgb = lerpLinearRgb(c1, c2, lt);
    else if (cur.transition === "ease") {
      const e = lt < 0.5 ? 4 * lt * lt * lt : 1 - Math.pow(-2 * lt + 2, 3) / 2;
      rgb = lerpLinearRgb(c1, c2, e);
    } else if (cur.transition === "pulse") {
      if (lt < 0.5) {
        const k = 0.5 - 0.5 * Math.cos((1 - lt * 2) * Math.PI);
        rgb = c1.map((x) => Math.round(x * k));
      } else {
        const k = 0.5 - 0.5 * Math.cos((lt - 0.5) * 2 * Math.PI);
        rgb = c2.map((x) => Math.round(x * k));
      }
    } else {
      rgb = lerpLinearRgb(c1, c2, 0.5 - 0.5 * Math.cos(lt * Math.PI));
    }
    return { rgb, progress: t / total };
  }

  function renderEditorSteps() {
    const box = $("ed-steps-list");
    box.innerHTML = "";
    editorSteps.forEach((st, idx) => {
      const row = document.createElement("div");
      row.className = "step-row" + (idx === focusedStepIdx ? " focused" : "");
      row.innerHTML = `
        <input type="color" value="${st.color}" data-f="color" />
        <span class="step-hex">${String(st.color || "#ffffff").toUpperCase()}</span>
        <div class="dur-wrap">
          <input type="number" step="0.2" min="0.1" max="30" value="${st.duration}" data-f="duration" />
          <span>сек</span>
        </div>
        <select data-f="transition">
          <option value="flow" ${st.transition === "flow" ? "selected" : ""}>Шёлковый поток (Flow)</option>
          <option value="smooth" ${st.transition === "smooth" ? "selected" : ""}>Косинус (Smooth)</option>
          <option value="linear" ${st.transition === "linear" ? "selected" : ""}>Линейный</option>
          <option value="ease" ${st.transition === "ease" ? "selected" : ""}>Мягкий (Ease)</option>
          <option value="step" ${st.transition === "step" ? "selected" : ""}>Резкое переключение</option>
          <option value="pulse" ${st.transition === "pulse" ? "selected" : ""}>Через затухание</option>
        </select>
        <div class="row-gap" style="gap:4px;">
          <button class="icon-mini" data-up="${idx}" title="Выше">↑</button>
          <button class="icon-mini" data-dn="${idx}" title="Ниже">↓</button>
          <button class="icon-mini" data-rm="${idx}" title="Удалить">✕</button>
        </div>
      `;
      row.querySelector('[data-f="color"]').addEventListener("input", (e) => {
        editorSteps[idx].color = e.target.value;
        const hxEl = row.querySelector(".step-hex");
        if (hxEl) hxEl.textContent = e.target.value.toUpperCase();
        renderTimelineSegments();
        pushLiveEditorPreview();
      });
      row.querySelector('[data-f="duration"]').addEventListener("input", (e) => {
        editorSteps[idx].duration = Math.max(0.1, parseFloat(e.target.value) || 1.0);
        renderTimelineSegments();
        pushLiveEditorPreview();
      });
      row.querySelector('[data-f="transition"]').addEventListener("change", (e) => {
        editorSteps[idx].transition = e.target.value;
        renderTimelineSegments();
        pushLiveEditorPreview();
      });
      row.querySelector("[data-up]").addEventListener("click", () => {
        if (idx === 0) return;
        [editorSteps[idx - 1], editorSteps[idx]] = [editorSteps[idx], editorSteps[idx - 1]];
        focusedStepIdx = idx - 1;
        renderEditorSteps(); pushLiveEditorPreview();
      });
      row.querySelector("[data-dn]").addEventListener("click", () => {
        if (idx >= editorSteps.length - 1) return;
        [editorSteps[idx + 1], editorSteps[idx]] = [editorSteps[idx], editorSteps[idx + 1]];
        focusedStepIdx = idx + 1;
        renderEditorSteps(); pushLiveEditorPreview();
      });
      row.querySelector("[data-rm]").addEventListener("click", () => {
        if (editorSteps.length <= 1) return;
        editorSteps.splice(idx, 1);
        focusedStepIdx = Math.min(focusedStepIdx, editorSteps.length - 1);
        renderEditorSteps(); pushLiveEditorPreview();
      });
      box.appendChild(row);
    });
    renderTimelineSegments();
  }

  function renderEditorPalette() {
    const box = $("ed-pal-list");
    box.innerHTML = "";
    editorPalette.forEach((hex, idx) => {
      const item = document.createElement("div");
      item.className = "pal-item";
      item.innerHTML = `<input type="color" value="${hex}" /><button class="icon-mini">✕</button>`;
      item.querySelector("input").addEventListener("input", (e) => {
        editorPalette[idx] = e.target.value;
        renderTimelineSegments(); pushLiveEditorPreview();
      });
      item.querySelector("button").addEventListener("click", () => {
        if (editorPalette.length <= 1) return;
        editorPalette.splice(idx, 1);
        renderEditorPalette(); pushLiveEditorPreview();
      });
      box.appendChild(item);
    });
    renderTimelineSegments();
  }

  function syncEditorTypeUi() {
    const isGen = $("ed-type").value === "generator";
    $("ed-timeline-panel").classList.toggle("hidden", isGen);
    $("ed-generator-panel").classList.toggle("hidden", !isGen);
    renderTimelineSegments();
    pushLiveEditorPreview();
  }

  function openSceneInEditor(sc) {
    editingSceneId = sc.id;
    $("ed-name").value = sc.name || "";
    $("ed-category").value = sc.category || "Мои";
    $("ed-type").value = sc.type === "generator" ? "generator" : "timeline";
    if (sc.type === "generator") {
      $("ed-engine").value = sc.engine || "aurora";
      $("ed-intensity").value = sc.intensity ?? 0.8;
      $("ed-intensity-val").textContent = Math.round((sc.intensity ?? 0.8) * 100) + "%";
      syncSliderFill($("ed-intensity"));
      editorPalette = [...(sc.palette || ["#ff0026", "#0044ff"])];
      renderEditorPalette();
    } else {
      editorSteps = (sc.steps || []).map((s) => ({ ...s }));
      focusedStepIdx = 0;
      renderEditorSteps();
    }
    syncEditorTypeUi();
    switchTab("editor");
  }

  function resetEditor() {
    editingSceneId = null;
    $("ed-name").value = "";
    $("ed-category").value = "Мои";
    $("ed-type").value = "timeline";
    editorSteps = [
      { color: "#ff0026", duration: 2.6, transition: "flow" },
      { color: "#8c00ff", duration: 1.8, transition: "flow" },
      { color: "#0044ff", duration: 2.6, transition: "flow" },
    ];
    editorPalette = ["#00ff9d", "#00ccff", "#3a42ff", "#9f00ff"];
    $("ed-intensity").value = "0.8";
    $("ed-intensity-val").textContent = "80%";
    syncSliderFill($("ed-intensity"));
    focusedStepIdx = 0;
    renderEditorSteps(); renderEditorPalette(); syncEditorTypeUi();
  }

  // Editor Templates
  const TEMPLATES = {
    duo: { type: "timeline", name: "Двойной шёлк", steps: [{ color: "#ff0038", duration: 3.0, transition: "smooth" }, { color: "#0055ff", duration: 3.0, transition: "smooth" }] },
    ny: { type: "timeline", name: "Новогодний поток", steps: [{ color: "#ff0026", duration: 2.8, transition: "flow" }, { color: "#8c00ff", duration: 1.8, transition: "flow" }, { color: "#0044ff", duration: 2.8, transition: "flow" }, { color: "#00c8ff", duration: 1.6, transition: "flow" }] },
    dawn: { type: "timeline", name: "Мягкий рассвет", steps: [{ color: "#0a1650", duration: 3.5, transition: "flow" }, { color: "#9c1e6e", duration: 3.0, transition: "flow" }, { color: "#ff7e29", duration: 3.5, transition: "flow" }, { color: "#ffe3a4", duration: 3.5, transition: "flow" }] },
    pulse: { type: "timeline", name: "Ритм-пульс", steps: [{ color: "#ff0044", duration: 1.4, transition: "pulse" }, { color: "#0088ff", duration: 1.4, transition: "pulse" }, { color: "#00ff99", duration: 1.4, transition: "pulse" }] },
  };
  document.querySelectorAll("[data-tpl]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tpl = TEMPLATES[btn.dataset.tpl];
      if (!tpl) return;
      editingSceneId = null;
      $("ed-name").value = tpl.name;
      $("ed-type").value = tpl.type;
      editorSteps = tpl.steps.map((s) => ({ ...s }));
      renderEditorSteps(); syncEditorTypeUi();
      showToast(`Шаблон «${tpl.name}» загружен`);
    });
  });

  $("ed-type").addEventListener("change", syncEditorTypeUi);
  $("ed-engine").addEventListener("change", () => { renderTimelineSegments(); pushLiveEditorPreview(); });
  $("ed-intensity").addEventListener("input", (e) => {
    $("ed-intensity-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%";
    pushLiveEditorPreview();
  });
  $("ed-add-step").addEventListener("click", () => {
    editorSteps.push({ color: "#00e5ff", duration: 2.2, transition: "flow" });
    focusedStepIdx = editorSteps.length - 1;
    renderEditorSteps(); pushLiveEditorPreview();
  });
  $("ed-add-pal").addEventListener("click", () => {
    editorPalette.push("#00e5ff");
    renderEditorPalette(); pushLiveEditorPreview();
  });
  $("ed-reset-new").addEventListener("click", resetEditor);
  $("ed-toggle-preview").addEventListener("click", () => {
    editorPreviewRunning = !editorPreviewRunning;
    $("ed-toggle-preview").textContent = editorPreviewRunning ? "Пауза" : "Старт";
  });
  $("ed-live-strip-toggle").addEventListener("change", (e) => {
    if (e.target.checked) {
      pushLiveEditorPreview();
      showToast("Живой тест на ленте включён");
    } else {
      Bridge.call("stop_scene_preview");
      showToast("Живой тест остановлен");
    }
  });

  async function saveEditorScene(andRun) {
    const scene = buildDraftScene();
    appState.scenes = (await Bridge.call("save_scene", scene)) || appState.scenes;
    editingSceneId = scene.id;
    $("ed-live-strip-toggle").checked = false;
    renderScenes(); renderQuickScenes(); renderHotkeySlots();
    showToast(`Сцена «${scene.name}» сохранена`);
    if (andRun) await activateScene(scene);
  }
  $("ed-save-run").addEventListener("click", () => saveEditorScene(true));
  $("ed-save-only").addEventListener("click", () => saveEditorScene(false));

  // JSON Export / Import
  $("btn-export-scenes").addEventListener("click", async () => {
    jsonMode = "export";
    const raw = await Bridge.call("export_scenes");
    $("json-box-title").textContent = "Экспорт сцен";
    $("json-textarea").value = typeof raw === "string" ? raw : JSON.stringify(raw, null, 2);
    $("json-action-btn").textContent = "Скопировать";
    $("json-status").textContent = "";
    $("json-transfer-box").classList.remove("hidden");
  });
  $("btn-import-scenes").addEventListener("click", () => {
    jsonMode = "import";
    $("json-box-title").textContent = "Импорт сцен (JSON)";
    $("json-textarea").value = "";
    $("json-action-btn").textContent = "Импортировать";
    $("json-status").textContent = "";
    $("json-transfer-box").classList.remove("hidden");
  });
  $("json-box-close").addEventListener("click", () => $("json-transfer-box").classList.add("hidden"));
  $("json-action-btn").addEventListener("click", async () => {
    if (jsonMode === "export") {
      try { await navigator.clipboard.writeText($("json-textarea").value); } catch { $("json-textarea").select(); document.execCommand("copy"); }
      showToast("JSON скопирован");
    } else {
      const res = await Bridge.call("import_scenes", $("json-textarea").value);
      if (res && res.ok) {
        appState.scenes = res.scenes;
        renderScenes(); renderQuickScenes();
        $("json-transfer-box").classList.add("hidden");
        showToast("Сцены импортированы!");
      } else {
        $("json-status").textContent = "Ошибка: " + (res?.error || "неверный JSON");
      }
    }
  });

  // ==================== 16-BAND SPECTRUM WITH PEAK-HOLD CAPS ====================
  const bandEdges = [24, 44, 64, 92, 130, 190, 280, 410, 600, 900, 1350, 2000, 3000, 4500, 6500, 9600, 14800];
  const drumChannels = ["kick", "snare", "hat", "ride", "crash"];
  let bandGains = new Array(16).fill(1);
  let selectedBand = -1;
  let soloBand = -1;
  const specFills = [];

  function bandLabel(index) {
    return `${bandEdges[index]}–${bandEdges[index + 1]} Гц`;
  }

  function displayRange(index) {
    $("spectrum-range").textContent = index < 0 ? "Выберите полосу для настройки" : bandLabel(index);
  }

  function setSolo(index) {
    if (soloBand !== index) {
      soloBand = index;
      Bridge.call("configure_audio", { solo_band: index });
    }
    $("band-solo").setAttribute("aria-pressed", String(index >= 0));
    $("band-solo").textContent = index >= 0 ? "Вернуть микс" : "На ленту";
  }

  function selectBand(index) {
    selectedBand = index;
    displayRange(index);
    $("band-editor").classList.toggle("hidden", index < 0);
    specFills.forEach((fill, i) => fill.parentNode.setAttribute("aria-pressed", String(i === index)));
    if (soloBand >= 0) setSolo(index);
    if (index < 0) return;
    $("band-name").textContent = bandLabel(index);
    $("band-gain").value = bandGains[index];
    syncSliderFill($("band-gain"));
    $("band-value").textContent = Math.round(bandGains[index] * 100) + "%";
  }

  function loadEqualizer(config) {
    selectBand(-1);
    bandGains = config.band_gains?.length === 16 ? config.band_gains.slice() : new Array(16).fill(1);
    $("sub-kick").checked = config.sub_kick !== false;
    drumChannels.forEach(channel => {
      const gain = config[channel + "_gain"] ?? 1;
      $(channel + "-gain").value = gain;
      $(channel + "-value").textContent = Math.round(gain * 100) + "%";
    });
  }

  $("band-gain").oninput = () => {
    if (selectedBand < 0) return;
    bandGains[selectedBand] = Number($("band-gain").value);
    $("band-value").textContent = Math.round(bandGains[selectedBand] * 100) + "%";
    pushAudioConfig();
  };
  $("band-close").onclick = () => selectBand(-1);
  $("band-solo").onclick = () => setSolo(soloBand < 0 ? selectedBand : -1);
  $("sub-kick").onchange = pushAudioConfig;
  $("drum-settings").onclick = () => {
    const hidden = $("drum-panel").classList.toggle("hidden");
    $("drum-settings").setAttribute("aria-expanded", String(!hidden));
  };
  drumChannels.forEach(channel => {
    $(channel + "-gain").oninput = e => {
      $(channel + "-value").textContent = Math.round(e.target.value * 100) + "%";
      pushAudioConfig();
    };
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && soloBand >= 0) setSolo(-1);
  });

  const specPeaks = [];
  function buildSpectrumBars() {
    const box = $("spectrum-bars");
    box.innerHTML = "";
    specFills.length = 0;
    specPeaks.length = 0;
    for (let i = 0; i < 16; i++) {
      const col = document.createElement("button");
      col.className = "spec-col";
      col.type = "button";
      col.setAttribute("aria-label", bandLabel(i));
      col.setAttribute("aria-pressed", "false");
      col.onmouseenter = col.onfocus = () => displayRange(i);
      col.onmouseleave = col.onblur = () => displayRange(selectedBand);
      col.onclick = () => selectBand(selectedBand === i ? -1 : i);
      const label = document.createElement("span");
      const center = Math.round(Math.sqrt(bandEdges[i] * bandEdges[i + 1]));
      label.textContent = center < 1000 ? center : (center / 1000).toFixed(1) + "k";
      $("spectrum-labels").appendChild(label);
      const fill = document.createElement("div");
      fill.className = "spec-bar-fill";
      const peak = document.createElement("div");
      peak.className = "spec-peak";
      col.appendChild(fill);
      col.appendChild(peak);
      box.appendChild(col);
      specFills.push(fill);
      specPeaks.push(peak);
    }
  }

  let activeAudioReaction = "bass_punch";
  const ymMode = $("ym-mode"), ymPin = $("ym-pin"), ymCover = $("ym-cover");
  const ymNames = {};
  for (const button of document.querySelectorAll("#audio-reaction-seg [data-react]")) {
    ymNames[button.dataset.react] = button.textContent;
    ymPin.add(new Option(button.textContent, button.dataset.react));
  }
  let ymKey = "", ymBusy = false, ymRunning = false, ymPending;
  async function refreshYandex(change = {}) {
    if (useWifiRemote || isBrowserRemote()) return;
    if (ymBusy) {
      if (change.mode || change.key) ymPending = change;
      return;
    }
    ymBusy = true;
    try {
      const state = await Bridge.call("yandex_music", { known: ymCover.hasAttribute("src") ? ymKey : "", ...change });
      if (!state || useWifiRemote) return;
      const { mode, title, artist, playing, colors, art, key, pin, style, bpm, error } = state;
      ymMode.value = mode;
      if (ymKey !== key) ymCover.removeAttribute("src");
      ymKey = key || "";
      if (art) ymCover.src = "data:image/jpeg;base64," + art;
      ymCover.classList.toggle("hidden", !ymCover.hasAttribute("src"));
      $("ym-title").textContent = title || "Smart Music";
      $("ym-artist").textContent = artist || "";
      $("ym-bpm").textContent = playing && bpm ? " · ≈ " + bpm + " BPM" : "";
      $("ym").style.setProperty("--ym-tint", colors ? colors[0] + "30" : "#ffcb3410");
      $("ym-colors").classList.toggle("hidden", !colors);
      if (colors) Array.from($("ym-colors").children).forEach((el, i) => el.style.background = colors[i]);
      $("ym-pin-row").classList.toggle("hidden", !key || mode !== "auto");
      ymPin.value = pin || "";
      $("ym-access").classList.toggle("hidden", error !== "permission");
      let info;
      if (mode === "off") info = "Цвета обложки или автоматический подбор стиля и плавности под музыку.";
      else if (!ymRunning) info = "Нажмите «Запустить» и включите трек в приложении Яндекс Музыки.";
      else if (error === "permission") info = "Для определения трека разрешите leeeed доступ к уведомлениям. Используются только данные плеера.";
      else if (error) info = "Медиасессия недоступна. Повторяем подключение.";
      else if (!key) info = "Ожидаем трек в приложении Яндекс Музыки. Пока действуют ручные настройки.";
      else if (!playing) info = "Пауза · действуют ручные настройки";
      else {
        const name = mode === "auto" ? ymNames[pin || style] : ymNames[activeAudioReaction];
        info = [pin && mode === "auto" ? "Закреплено" : "", name || "Анализируем звук",
          colors ? "Цвета обложки" : "Нет обложки, выбрана ваша палитра"].filter(Boolean).join(" · ");
      }
      $("ym-info").textContent = info;
    } catch {
      $("ym-info").textContent = "Не удалось получить данные Яндекс Музыки.";
    } finally {
      ymBusy = false;
      if (ymPending) {
        const pending = ymPending;
        ymPending = null;
        refreshYandex(pending);
      }
    }
  }
  ymMode.onchange = () => refreshYandex({ mode: ymMode.value });
  ymPin.onchange = () => refreshYandex({ pin: ymPin.value, key: ymKey });
  $("ym-access").onclick = () => Bridge.call("music_access");
  setInterval(() => {
    if (!document.hidden && pageMusicEl.classList.contains("active")) refreshYandex();
  }, 1000);
  let activeAndroidAudioSrc = "system";

  const AUDIO_MODE_DESCRIPTIONS = {
    kick_only: "Чёткая вспышка строго на кики (бочку 35–118 Гц), игнорируя вокал и хэты. Ставьте «Фон в тишине» 0% для полной темноты между ударами.",
    kick_snare: "Двухканальные ударные: кик (бочка) бьёт цветом Баса, а снейр / клэп вспыхивает цветом Верха.",
    bass_punch: "Клубный режим: атмосферный фон средних и верхов + сочный удар цвета Баса на каждый кик.",
    sub_808: "Тяжёлая волна глубокого саб-баса 808 (24–92 Гц) — идеально для фонка, трэпа, драм-н-бэйса и дабстепа.",
    kick_invert: "Клубный сайчейн (дакинг): насыщенное свечение проседает на каждый кик и мягко выплывает в такт.",
    drop_rush: "Отслеживает динамику трека: спокойное свечение на куплетах и взрыв ярких вспышек на припевах и дропах.",
    beat_cycle: "Меняет цвет палитры (или радуги) чётко на каждый удар ритма.",
    freq_flow: "Чистое разделение Баса, Средних и Верхов без грязного смешивания оттенков.",
    vocal_spark: "Вокал задаёт фон. Хэт даёт короткую искру, райд — более длинный цветовой акцент, а крэш — яркую вспышку с плавным затуханием.",
    party_strobe: "Энергичный рейв-стробоскоп: жёсткие вспышки на бочку и резкие высокие частоты.",
    spectrum_hue: "Оттенок плавно перетекает по тембру трека: тёплый глубокий на басах, яркий холодный на верхах.",
    energy_glow: "Мягкое, спокойное дыхание без резких вспышек — для чилла, Lo-Fi и фоновой работы.",
  };

  function updateAudioModeDesc(mode) {
    $("sub-kick-row").classList.toggle("hidden", mode !== "sub_808");
    const el = $("audio-mode-desc");
    if (el) el.textContent = AUDIO_MODE_DESCRIPTIONS[mode] || AUDIO_MODE_DESCRIPTIONS.bass_punch;
  }

  async function refreshAudioDevices() {
    if (isAndroid && !useWifiRemote) return;
    const list = (await Bridge.call("list_audio_devices")) || [];
    const sel = $("audio-device-select");
    if (!sel) return;
    sel.innerHTML = `<option value="-1">★ Авто: текущий выход Windows (колонка / BT / наушники)</option>`;
    const loopbacks = list.filter((d) => d.is_loopback);
    const mics = list.filter((d) => !d.is_loopback);
    if (loopbacks.length) {
      const grp = document.createElement("optgroup");
      grp.label = "🔊 Системный звук (колонки / Bluetooth / наушники — без микрофона)";
      loopbacks.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.index;
        opt.textContent = d.label || ("🔊 " + d.name.replace("[Loopback]", "").trim());
        grp.appendChild(opt);
      });
      sel.appendChild(grp);
    }
    if (mics.length) {
      const grp = document.createElement("optgroup");
      grp.label = "🎤 Микрофоны (резерв)";
      mics.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.index;
        opt.textContent = d.label || ("🎤 " + d.name);
        grp.appendChild(opt);
      });
      sel.appendChild(grp);
    }
    if (appState?.audio?.device_index !== null && appState?.audio?.device_index !== undefined) {
      sel.value = String(appState.audio.device_index);
    }
  }

  function pushAudioConfig() {
    const pal = $("audio-palette-select").value;
    $("custom-audio-colors").classList.toggle("hidden", pal !== "custom");
    const cfg = {
      palette_id: pal,
      reaction_mode: activeAudioReaction,
      source_mode: activeAndroidAudioSrc,
      band_gains: bandGains.slice(),
      kick_gain: Number($("kick-gain").value),
      snare_gain: Number($("snare-gain").value),
      hat_gain: Number($("hat-gain").value),
      ride_gain: Number($("ride-gain").value),
      crash_gain: Number($("crash-gain").value),
      adaptive_percussion: $("studio-adaptive").checked,
      neural_cymbals: $("studio-neural").checked,
      quiet_percussion: $("studio-quiet").checked,
      sub_kick: $("sub-kick").checked,
      sensitivity: parseFloat($("audio-sens").value),
      smoothing: parseFloat($("audio-smooth").value),
      min_floor: parseFloat($("audio-floor").value),
      delay_ms: parseInt($("audio-delay")?.value || "0", 10),
      silence_return: $("audio-silence-ret").checked,
      silence_color: $("audio-silence-color").value,
      use_palette_colors: $("audio-use-palette")?.checked ?? true,
      custom_bass: $("audio-c-bass").value,
      custom_mid: $("audio-c-mid").value,
      custom_high: $("audio-c-high").value,
    };
    if (!isAndroid || useWifiRemote) {
      const idx = parseInt($("audio-device-select")?.value || "-1", 10);
      cfg.device_index = idx < 0 ? null : idx;
    }
    if (appState?.audio) Object.assign(appState.audio, cfg);
    Bridge.call("configure_audio", cfg);
  }

  $("btn-toggle-audio").addEventListener("click", () => Bridge.call("toggle_audio"));
  $("btn-refresh-audio")?.addEventListener("click", async () => { await refreshAudioDevices(); showToast("Список колонок и микрофонов обновлён"); });
  $("audio-device-select")?.addEventListener("change", () => {
    setSolo(-1);
    pushAudioConfig();
  });
  $("audio-palette-select").addEventListener("change", pushAudioConfig);
  ["studio-adaptive", "studio-neural", "studio-quiet"].forEach(id => $(id).onchange = pushAudioConfig);
  $("audio-silence-ret").addEventListener("change", pushAudioConfig);
  $("audio-use-palette")?.addEventListener("change", pushAudioConfig);
  $("audio-silence-color").addEventListener("input", pushAudioConfig);
  ["audio-c-bass", "audio-c-mid", "audio-c-high"].forEach((id) => $(id).addEventListener("input", pushAudioConfig));
  document.querySelectorAll("#audio-reaction-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectBand(-1);
      activeAudioReaction = btn.dataset.react;
      document.querySelectorAll("#audio-reaction-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      updateAudioModeDesc(activeAudioReaction);
      pushAudioConfig();
    });
  });
  document.querySelectorAll("#android-audio-src-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSolo(-1);
      activeAndroidAudioSrc = btn.dataset.asrc;
      document.querySelectorAll("#android-audio-src-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      pushAudioConfig();
      showToast(activeAndroidAudioSrc === "system" ? "Захват: звук телефона / BT-колонки" : "Захват: микрофон телефона");
    });
  });
  $("audio-sens").addEventListener("input", (e) => { $("audio-sens-val").textContent = parseFloat(e.target.value).toFixed(2) + "×"; pushAudioConfig(); });
  $("audio-smooth").addEventListener("input", (e) => { $("audio-smooth-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%"; pushAudioConfig(); });
  $("audio-floor").addEventListener("input", (e) => { $("audio-floor-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%"; pushAudioConfig(); });
  $("audio-delay")?.addEventListener("input", (e) => { $("audio-delay-val").textContent = e.target.value + " мс"; pushAudioConfig(); });
  $("btn-audio-reset")?.addEventListener("click", () => {
    loadEqualizer({});
    $("audio-sens").value = "1.35"; $("audio-sens-val").textContent = "1.35×";
    $("audio-smooth").value = "0.42"; $("audio-smooth-val").textContent = "42%";
    $("audio-floor").value = "0.08"; $("audio-floor-val").textContent = "8%";
    if ($("audio-delay")) { $("audio-delay").value = "0"; $("audio-delay-val").textContent = "0 мс"; }
    if ($("audio-use-palette")) $("audio-use-palette").checked = true;
    $("audio-silence-ret").checked = true;
    $("audio-silence-color").value = "#1a1438";
    syncAllSliders();
    pushAudioConfig();
    showToast("Настройки цветомузыки сброшены");
  });

  // ==================== ZERO-FREEZE DXGI AMBILIGHT ====================
  const studioLabels = {
    sub: "Саб-бас", kick: "Бочка", snare: "Снейр", vocal: "Вокал и мелодия",
    closed_hat: "Закрытый хэт", open_hat: "Открытый хэт", ride: "Райд", crash: "Крэш",
  };
  const starterMixes = {
    "Глубокий бас": {
      sub: ["#e81550", 1.15, 360], kick: ["#ff752e", 0.9, 125],
      snare: ["#db4bff", 0.3, 110], vocal: ["#4c42d7", 0.3, 410],
      closed_hat: ["#a46cff", 0.08, 65], open_hat: ["#ff9b59", 0.14, 150],
      ride: ["#d39bff", 0.16, 200], crash: ["#ffbc78", 0.22, 240],
    },
    "Неоновые ударные": {
      sub: ["#334aff", 0.45, 205], kick: ["#ff327b", 0.9, 100],
      snare: ["#aa6aff", 1, 120], vocal: ["#5547da", 0.25, 300],
      closed_hat: ["#00d7ff", 0.55, 60], open_hat: ["#25ffcf", 0.7, 135],
      ride: ["#677eff", 0.65, 155], crash: ["#ffb478", 0.65, 235],
    },
    "Мягкий фон": {
      sub: ["#5144c9", 0.4, 540], kick: ["#ac63d4", 0.2, 440],
      snare: ["#d883c7", 0.12, 365], vocal: ["#5295dd", 0.85, 700],
      closed_hat: ["#b2a1ff", 0.07, 270], open_hat: ["#92b9ff", 0.1, 390],
      ride: ["#61d5e0", 0.16, 490], crash: ["#f5bbcf", 0.16, 520],
    },
  };
  let studioConfig = null;
  let studioPresets = null;
  let studioPresetBusy = false;
  let studioSession = 0;
  let studioSaving = Promise.resolve();
  let studioRevision = 0;
  let studioTake = [];
  let studioRecordTimer = 0;
  let studioPlayback = 0;
  let studioPresetA = null;

  function writeStudio() {
    const config = JSON.parse(JSON.stringify(studioConfig));
    delete config.presets;
    const revision = ++studioRevision;
    const target = useWifiRemote ? wifiRemoteUrl : null;
    studioSaving = studioSaving.then(async () => {
      if (revision !== studioRevision) return false;
      if (target !== (useWifiRemote ? wifiRemoteUrl : null)) return false;
      const saved = await Bridge.call("configure_music_studio", config);
      if (!saved?.channels) throw new Error("Не удалось сохранить настройки студии");
      if (revision === studioRevision) studioConfig = saved;
      return true;
    }).catch(() => {
      if (revision === studioRevision) showToast("Не удалось сохранить настройки студии");
      return false;
    });
    return studioSaving;
  }

  function updateStudioPresetButtons() {
    const value = $("studio-preset-select").value;
    const custom = value.startsWith("custom:");
    $("studio-preset-apply").disabled = !value || studioPresetBusy;
    $("studio-preset-compare").disabled = !value || studioPresetBusy;
    $("studio-preset-delete").classList.toggle("hidden", !custom);
    $("studio-preset-delete").disabled = studioPresetBusy;
    $("studio-preset-save").disabled = studioPresetBusy;
  }

  function renderStudioPresets(choice = "") {
    $("studio-presets").classList.toggle("hidden", !studioPresets);
    if (!studioPresets) return;
    const select = $("studio-preset-select");
    select.replaceChildren(new Option("Выберите пресет", ""));
    const ready = document.createElement("optgroup");
    ready.label = "Готовые";
    for (const name of Object.keys(starterMixes)) ready.append(new Option(name, "starter:" + name));
    select.append(ready);
    const names = Object.keys(studioPresets).sort((a, b) => a.localeCompare(b, "ru"));
    if (names.length) {
      const custom = document.createElement("optgroup");
      custom.label = "Мои пресеты";
      for (const name of names) custom.append(new Option(name, "custom:" + name));
      select.append(custom);
    }
    select.value = choice;
    if (select.selectedIndex < 0) select.selectedIndex = 0;
    updateStudioPresetButtons();
  }

  function selectedStudioPreset() {
    const value = $("studio-preset-select").value;
    const name = value.slice(value.indexOf(":") + 1);
    if (value.startsWith("custom:")) return { name, channels: studioPresets[name] };
    const channels = Object.fromEntries(Object.entries(starterMixes[name]).map(
      ([id, [color, gain, release_ms]]) => [id, { color, gain, release_ms }]
    ));
    return { name, channels };
  }

  async function editStudioPreset(name, channels) {
    if (studioPresetBusy) return false;
    const session = studioSession;
    studioPresetBusy = true;
    updateStudioPresetButtons();
    try {
      const result = await Bridge.call("edit_studio_preset", { name, channels });
      if (session !== studioSession) return false;
      if (!result?.presets) {
        showToast(result?.error || "Не удалось изменить список пресетов");
        return false;
      }
      studioPresets = result.presets;
      renderStudioPresets(channels ? "custom:" + name : "");
      showToast(channels ? "Пресет сохранён" : "Пресет удалён");
      return true;
    } catch {
      if (session === studioSession) showToast("Не удалось изменить список пресетов");
      return false;
    } finally {
      if (session === studioSession) {
        studioPresetBusy = false;
        updateStudioPresetButtons();
      }
    }
  }

  $("studio-preset-select").onchange = updateStudioPresetButtons;
  $("studio-preset-form").onsubmit = async event => {
    event.preventDefault();
    const input = $("studio-preset-name");
    const name = input.value.trim();
    if (!name) { input.focus(); showToast("Введите название пресета"); return; }
    if (await editStudioPreset(name, studioConfig.channels) && input.value.trim() === name) input.value = "";
  };
  $("studio-preset-delete").onclick = () => {
    const { name } = selectedStudioPreset();
    editStudioPreset(name, null);
  };
  $("studio-preset-compare").onclick = () => {
    const { name, channels } = selectedStudioPreset();
    setStudioPresetA(channels, name);
  };
  $("studio-preset-apply").onclick = async () => {
    const { name, channels } = selectedStudioPreset();
    const previous = studioConfig.channels;
    const mixer = studioConfig.mixer;
    studioConfig.channels = JSON.parse(JSON.stringify(channels));
    studioConfig.mixer = true;
    $("studio-mixer").checked = true;
    buildStudioChannels();
    const save = writeStudio();
    const revision = studioRevision;
    const saved = await save;
    if (revision !== studioRevision) return;
    if (saved) {
      showToast("Применён пресет «" + name + "»");
    } else {
      studioConfig.channels = previous;
      studioConfig.mixer = mixer;
      $("studio-mixer").checked = mixer;
      buildStudioChannels();
    }
  };

  function studioTime(minutes) {
    return [Math.floor(minutes / 60), minutes % 60].map(n => String(n).padStart(2, "0")).join(":");
  }

  function buildStudioChannels() {
    const box = $("studio-channels");
    box.replaceChildren();
    Object.entries(studioLabels).forEach(([id, title]) => {
      const channel = studioConfig.channels[id];
      const card = document.createElement("div");
      card.className = "studio-channel";
      card.innerHTML = '<div><strong></strong><input type="color"></div>' +
        '<meter min="0" max="1" value="0"></meter>' +
        '<label>Сила, % <input type="number" min="0" max="200"></label>' +
        '<label>Затухание, мс <input type="number" min="15" max="1200"></label>';
      card.querySelector("strong").textContent = title;
      const [color, gain, release] = card.querySelectorAll("input");
      color.value = channel.color;
      color.setAttribute("aria-label", "Цвет · " + title);
      const meter = card.querySelector("meter");
      meter.dataset.studioLevel = id;
      meter.setAttribute("aria-label", "Уровень · " + title);
      gain.value = Math.round(channel.gain * 100);
      release.value = channel.release_ms;
      const apply = () => {
        studioConfig.channels = {
          ...studioConfig.channels,
          [id]: { color: color.value, gain: gain.valueAsNumber / 100, release_ms: release.valueAsNumber },
        };
        writeStudio();
      };
      color.onchange = gain.onchange = release.onchange = apply;
      box.appendChild(card);
    });
  }

  function renderStudioStrips() {
    const list = $("studio-strips");
    list.replaceChildren();
    for (const strip of studioConfig.strips) {
      const row = document.createElement("div");
      row.className = "studio-strip";
      row.innerHTML = '<strong></strong><div class="sub"></div><div class="studio-strip-controls">' +
        '<label>Роль <select><option value="mirror">Общий свет</option><option value="bass">Бас</option>' +
        '<option value="drums">Ударные</option></select></label>' +
        '<label>Задержка, мс <input type="number" min="0" max="500" step="5"></label>' +
        '<button class="btn-secondary btn-xs">Подключить</button><button class="btn-ghost btn-xs">Убрать</button></div>';
      row.dataset.address = strip.address;
      row.querySelector("strong").textContent = strip.name || strip.address;
      row.querySelector(".sub").textContent = strip.address;
      const role = row.querySelector("select");
      role.add(new Option("Цвет экрана", "screen"));
      role.value = strip.role;
      const delay = row.querySelector("input");
      delay.value = strip.delay_ms;
      const apply = () => {
        const item = studioConfig.strips.find(s => s.address === strip.address);
        if (!item) return;
        Object.assign(item, { role: role.value, delay_ms: delay.valueAsNumber });
        writeStudio();
      };
      role.onchange = delay.onchange = apply;
      const [connect, remove] = row.querySelectorAll("button");
      connect.onclick = async () => {
        const state = await Bridge.call("connect_studio_strip", strip.address);
        if (state?.error) showToast(state.error);
        await refreshStudioLinks();
      };
      remove.onclick = async () => {
        studioConfig.strips = studioConfig.strips.filter(s => s.address !== strip.address);
        renderStudioStrips();
        await writeStudio();
      };
      list.appendChild(row);
    }
    refreshStudioLinks();
  }

  async function refreshStudioLinks() {
    if (!$("studio-strips").childElementCount) return;
    const links = await Bridge.call("get_studio_links");
    for (const row of $("studio-strips").children) {
      const state = links?.[row.dataset.address];
      const status = state?.connected ? "Подключена" : (state?.connecting || state?.watchdog_active)
        ? "Подключение…" : state?.last_error || "Отключена";
      row.querySelector(".sub").textContent = row.dataset.address + " · " + status;
      row.querySelector("button").disabled = Boolean(state?.connected || state?.connecting);
    }
  }

  function loadMusicStudio(config) {
    studioSession++;
    studioRevision++;
    studioPresetBusy = false;
    studioPresets = config?.presets || null;
    renderStudioPresets();
    $("music-studio").classList.toggle("hidden", !config);
    if (!config) return;
    studioConfig = config;
    $("studio-screen-access").classList.toggle("hidden", !isAndroid || useWifiRemote);
    $("studio-neural-hint").textContent = isAndroid && !useWifiRemote ? "(эксперимент, микрофон)" : "(эксперимент)";
    $("studio-mixer").checked = config.mixer;
    $("studio-screen").value = Math.round(100 * (config.screen_mix || 0));
    $("studio-screen-value").value = $("studio-screen").value + "%";
    $("studio-night").checked = config.night.enabled;
    $("studio-night-start").value = studioTime(config.night.start);
    $("studio-night-end").value = studioTime(config.night.end);
    $("studio-night-cap").value = Math.round(config.night.brightness * 100);
    $("studio-night-fade").value = config.night.fade_ms;
    buildStudioChannels();
    renderStudioStrips();
  }

  function saveStudioOptions() {
    if (!studioConfig) return;
    const minutes = id => $(id).value.split(":").reduce((total, part) => total * 60 + Number(part), 0);
    studioConfig.mixer = $("studio-mixer").checked;
    studioConfig.screen_mix = $("studio-screen").valueAsNumber / 100;
    studioConfig.night = {
      enabled: $("studio-night").checked,
      start: minutes("studio-night-start"), end: minutes("studio-night-end"),
      brightness: $("studio-night-cap").valueAsNumber / 100, fade_ms: $("studio-night-fade").valueAsNumber,
    };
    writeStudio();
  }

  ["studio-mixer", "studio-screen", "studio-night", "studio-night-start", "studio-night-end",
    "studio-night-cap", "studio-night-fade"].forEach(id => $(id).onchange = saveStudioOptions);
  $("studio-screen").addEventListener("input", () => { $("studio-screen-value").value = $("studio-screen").value + "%"; });
  $("studio-screen-access").onclick = async () => {
    await studioSaving;
    Bridge.call("toggle_studio_screen");
  };
  $("studio-find-strips").onclick = () => { switchTab("device"); $("btn-scan").click(); };
  setInterval(() => {
    if ($("page-music").classList.contains("active") && $("studio-strips").parentElement.open) refreshStudioLinks();
  }, 2500);

  async function addStudioStrip(device) {
    if (!studioConfig || studioConfig.strips.length >= 3) { showToast("Можно добавить до трёх лент"); return; }
    const address = device.address.toUpperCase();
    if (address === appState?.ble?.address?.toUpperCase() || studioConfig.strips.some(s => s.address === address)) {
      showToast("Эта лента уже настроена");
      return;
    }
    studioConfig.strips.push({ address, name: device.name, delay_ms: 0, role: "mirror" });
    if (!await writeStudio()) return;
    renderStudioStrips();
    const state = await Bridge.call("connect_studio_strip", address);
    if (state?.error) showToast(state.error);
    switchTab("music");
    $("studio-strips").parentElement.open = true;
    $("studio-strips").scrollIntoView({ block: "nearest" });
    refreshStudioLinks();
  }

  function studioRecordState(active) {
    $("studio-record").textContent = active ? "Остановить запись" : "Записать свет";
    $("studio-record").setAttribute("aria-pressed", String(active));
  }

  async function stopStudioRecording() {
    clearInterval(studioRecordTimer);
    studioRecordState(false);
    const result = await Bridge.call("music_capture", "stop");
    studioTake = result?.frames || [];
    $("studio-edit-recording").disabled = studioTake.length < 2;
    $("studio-capture-status").textContent = studioTake.length < 2 ? "Нет записанных кадров"
      : "Записано " + (studioTake.at(-1)[0] / 1000).toFixed(1) + " с";
  }

  $("studio-record").onclick = async () => {
    if ($("studio-record").getAttribute("aria-pressed") === "true") { await stopStudioRecording(); return; }
    const status = await Bridge.call("music_capture", "start");
    if (!status?.active) { showToast(status?.error || "Запись недоступна"); return; }
    studioRecordState(true);
    $("studio-edit-recording").disabled = true;
    $("studio-capture-status").textContent = "Идёт запись световых кадров";
    studioRecordTimer = setInterval(async () => {
      if (!(await Bridge.call("music_capture", "status"))?.active) stopStudioRecording();
    }, 1000);
  };

  function captureToSteps(frames) {
    const steps = [];
    const end = frames.at(-1)[0] + 20;
    let start = 0;
    for (let t = 0; t < end; t += 100) {
      while (start + 1 < frames.length && frames[start + 1][0] <= t) start++;
      let peak = frames[start];
      for (let j = start + 1; j < frames.length && frames[j][0] < t + 100; j++) {
        if (Math.max(...frames[j].slice(1, 4)) > Math.max(...peak.slice(1, 4))) peak = frames[j];
      }
      const color = rgbToHex(...peak.slice(1, 4));
      const previous = steps.at(-1);
      if (previous?.color === color && previous.duration < 29.9) previous.duration = +(previous.duration + 0.1).toFixed(1);
      else steps.push({ color, duration: 0.1, transition: "step" });
    }
    return steps;
  }

  $("studio-edit-recording").onclick = () => {
    if (studioTake.length < 2) return;
    openSceneInEditor({ id: null, name: "Световое шоу", type: "timeline", steps: captureToSteps(studioTake) });
  };

  function setStudioPresetA(channels, name) {
    studioPresetA = JSON.parse(JSON.stringify(channels));
    $("studio-caption-a").textContent = "A · " + name;
    showToast("Микс A сохранён для сравнения");
  }

  $("studio-preset-a").onclick = () => setStudioPresetA(studioConfig.channels, "сохранённый микшер");

  function replayStudioMix(frames, config) {
    const values = Array(Object.keys(studioLabels).length).fill(0);
    const channels = Object.keys(studioLabels).map(key => config[key]);
    const colors = channels.map(c => hexToRgb(c.color));
    return frames.map((frame, i) => {
      const dt = i ? Math.min(250, frame[0] - frames[i - 1][0]) : 20;
      const weights = channels.map((c, j) => {
        values[j] = Math.max(frame[j + 4] || 0, values[j] * Math.exp(-dt / c.release_ms));
        return c.gain * values[j];
      });
      const total = Math.max(1, weights.reduce((sum, w) => sum + w, 0));
      return rgbToHex(...[0, 1, 2].map(c => colors.reduce((sum, color, j) => sum + color[c] * weights[j], 0) / total));
    });
  }

  function stopStudioReplay() {
    cancelAnimationFrame(studioPlayback);
    studioPlayback = 0;
    $("studio-comparison").classList.add("hidden");
    $("studio-replay").textContent = "Повторить последние 10 секунд";
  }

  $("studio-replay").onclick = async () => {
    if (studioPlayback) { stopStudioReplay(); return; }
    const result = await Bridge.call("music_capture", "recent");
    const frames = result?.frames || [];
    if (frames.length < 2) { showToast("Сначала дайте цветомузыке собрать несколько кадров"); return; }
    let mixA = studioPresetA;
    let a = mixA ? replayStudioMix(frames, mixA) : frames.map(f => rgbToHex(...f.slice(1, 4)));
    let channels = studioConfig.channels;
    let b = replayStudioMix(frames, channels);
    const start = performance.now();
    const length = frames.at(-1)[0] + 20;
    let i = 0;
    $("studio-comparison").classList.remove("hidden");
    $("studio-replay").textContent = "Остановить повтор";
    const draw = now => {
      if (!$("page-music").classList.contains("active")) { stopStudioReplay(); return; }
      if (mixA !== studioPresetA) {
        mixA = studioPresetA;
        a = replayStudioMix(frames, mixA);
      }
      if (channels !== studioConfig.channels) {
        channels = studioConfig.channels;
        b = replayStudioMix(frames, channels);
      }
      const t = (now - start) % length;
      if (frames[i][0] > t) i = 0;
      while (i + 1 < frames.length && frames[i + 1][0] <= t) i++;
      $("studio-preview-a").style.backgroundColor = a[i];
      $("studio-preview-b").style.backgroundColor = b[i];
      studioPlayback = requestAnimationFrame(draw);
    };
    studioPlayback = requestAnimationFrame(draw);
  };

  async function studioImage(file) {
    if (!file || !/^image\/(png|jpeg|webp|gif|bmp)$/.test(file.type) || file.size > 15 * 1024 * 1024) {
      showToast("Выберите изображение PNG, JPEG, WebP, GIF или BMP до 15 МБ");
      return;
    }
    const url = URL.createObjectURL(file);
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      if (img.naturalWidth * img.naturalHeight > 50000000) throw new Error("Размер изображения");
      const scale = Math.min(1, 72 / Math.max(img.naturalWidth, img.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      const context = canvas.getContext("2d");
      context.imageSmoothingEnabled = false;
      context.drawImage(img, 0, 0, canvas.width, canvas.height);
      const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
      const buckets = new Map();
      for (let i = 0; i < pixels.length; i += 4) {
        if (pixels[i + 3] < 128) continue;
        const [r, g, b] = [pixels[i], pixels[i + 1], pixels[i + 2]];
        const key = ((r >> 5) << 6) + ((g >> 5) << 3) + (b >> 5);
        const bucket = buckets.get(key) || [0, 0, 0, 0];
        bucket[0]++; bucket[1] += r; bucket[2] += g; bucket[3] += b;
        buckets.set(key, bucket);
      }
      const palette = [];
      for (const [n, r, g, b] of [...buckets.values()].sort((a, b) => b[0] - a[0])) {
        const rgb = [r / n, g / n, b / n];
        if (palette.every(c => Math.hypot(...c.map((v, j) => v - rgb[j])) >= 45)) palette.push(rgb);
        if (palette.length === 6) break;
      }
      if (!palette.length) throw new Error("Прозрачное изображение");
      const studioPalette = palette.map(c => rgbToHex(...c));
      const box = $("studio-image-colors");
      box.replaceChildren();
      for (const color of studioPalette) {
        const item = document.createElement("div");
        item.className = "studio-swatch";
        const check = document.createElement("input");
        check.type = "checkbox"; check.checked = true; check.value = color;
        check.setAttribute("aria-label", "Выбрать " + color);
        const swatch = document.createElement("button");
        swatch.style.backgroundColor = color;
        swatch.setAttribute("aria-label", "Показать на ленте " + color);
        swatch.onclick = () => Bridge.call("set_solid_color", color);
        item.append(check, swatch);
        box.appendChild(item);
      }
      $("studio-image-actions").classList.remove("hidden");
    } catch { showToast("Не удалось получить цвета из изображения"); }
    finally { URL.revokeObjectURL(url); }
  }

  function selectedStudioColors() {
    const colors = [...$("studio-image-colors").querySelectorAll(":checked")].map(input => input.value);
    if (!colors.length) showToast("Выберите хотя бы один цвет");
    return colors;
  }

  $("studio-image").onchange = e => { studioImage(e.target.files[0]); e.target.value = ""; };
  $("studio-drop").ondragover = e => { e.preventDefault(); $("studio-drop").classList.add("drag-target"); };
  $("studio-drop").ondragleave = () => $("studio-drop").classList.remove("drag-target");
  $("studio-drop").ondrop = e => {
    e.preventDefault();
    $("studio-drop").classList.remove("drag-target");
    studioImage(e.dataTransfer.files[0]);
  };
  $("studio-image-favorites").onclick = async () => {
    const colors = selectedStudioColors();
    if (!colors.length) return;
    const next = [...new Set([...colors, ...(appState.favorite_colors || [])])];
    appState.favorite_colors = (await Bridge.call("set_favorite_colors", next)) || next;
    renderFavorites(appState.favorite_colors);
    showToast("Цвета добавлены в избранное");
  };
  $("studio-image-apply").onclick = () => {
    const colors = selectedStudioColors();
    if (!colors.length) return;
    $("audio-palette-select").value = "custom";
    ["bass", "mid", "high"].forEach((band, i) => { $("audio-c-" + band).value = colors[i % colors.length]; });
    Object.keys(studioLabels).forEach((key, i) => { studioConfig.channels[key].color = colors[i % colors.length]; });
    buildStudioChannels();
    writeStudio();
    pushAudioConfig();
    showToast("Палитра цветомузыки обновлена");
  };
  $("studio-image-scene").onclick = () => {
    const colors = selectedStudioColors();
    if (colors.length) openSceneInEditor({ id: null, name: "Палитра из изображения", type: "timeline",
      steps: colors.map(color => ({ color, duration: 1.5, transition: "smooth" })) });
  };

  const ambiCanvas = $("ambi-preview-canvas");
  const ambiCtx = ambiCanvas ? ambiCanvas.getContext("2d") : null;

  function drawAmbiPreviewGrid(grid) {
    if (!ambiCtx || !Array.isArray(grid) || grid.length < 12) return;
    const cols = 12, rows = Math.max(1, Math.floor(grid.length / cols));
    const cw = ambiCanvas.width / cols, ch = ambiCanvas.height / rows;
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        ambiCtx.fillStyle = grid[r * cols + c] || "#050608";
        ambiCtx.fillRect(Math.floor(c * cw), Math.floor(r * ch), Math.ceil(cw) + 1, Math.ceil(ch) + 1);
      }
    }
  }

  let activeAmbiZone = "full";
  function syncAmbiOverlays() {
    const isEdges = activeAmbiZone === "edges" || (activeAmbiZone === "full" && $("ambi-mode")?.value === "edges");
    $("ambi-edge-overlay")?.classList.toggle("hidden", !isEdges);
    const zBox = $("ambi-zone-box");
    if (zBox) {
      zBox.className = "ambi-zone-box";
      if (activeAmbiZone === "top" || activeAmbiZone === "bottom" || activeAmbiZone === "center") {
        zBox.classList.add("zone-" + activeAmbiZone);
      } else {
        zBox.classList.add("hidden");
      }
    }
    $("ambi-taskbar-mask")?.classList.toggle("hidden", !$("ambi-ignore-tb")?.checked);
  }

  async function refreshMonitors() {
    if (isAndroid && !useWifiRemote) return;
    const mons = (await Bridge.call("list_monitors")) || [];
    const sel = $("ambi-monitor");
    if (!sel) return;
    sel.innerHTML = "";
    if (!mons.length) {
      sel.innerHTML = `<option value="1">Основной монитор</option>`;
      return;
    }
    mons.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.index;
      opt.textContent = m.label || m.name || `Монитор ${m.index}`;
      sel.appendChild(opt);
    });
    if (appState?.ambilight) sel.value = String(appState.ambilight.monitor_index ?? 1);
  }

  function pushAmbiConfig() {
    syncAmbiOverlays();
    Bridge.call("configure_ambilight", {
      monitor_index: parseInt($("ambi-monitor").value || "1", 10),
      mode: $("ambi-mode").value,
      zone: activeAmbiZone,
      smoothing: parseFloat($("ambi-smooth").value),
      saturation_boost: parseFloat($("ambi-sat").value),
      black_threshold: parseFloat($("ambi-black").value),
      ignore_taskbar: $("ambi-ignore-tb").checked,
      fps: parseInt($("ambi-fps").value, 10),
    });
  }

  document.querySelectorAll("#ambi-zone-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeAmbiZone = btn.dataset.zone || "full";
      document.querySelectorAll("#ambi-zone-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      pushAmbiConfig();
    });
  });

  function loadAmbiConfigUi(a) {
    if (!a) return;
    if ($("ambi-mode")) $("ambi-mode").value = a.mode || "vibrant";
    activeAmbiZone = a.zone || "full";
    document.querySelectorAll("#ambi-zone-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.zone === activeAmbiZone));
    if ($("ambi-smooth")) { $("ambi-smooth").value = a.smoothing ?? 0.68; $("ambi-smooth-val").textContent = Math.round((a.smoothing ?? 0.68) * 100) + "%"; }
    if ($("ambi-sat")) { $("ambi-sat").value = a.saturation_boost ?? 1.35; $("ambi-sat-val").textContent = Number(a.saturation_boost ?? 1.35).toFixed(2) + "×"; }
    if ($("ambi-black")) { $("ambi-black").value = a.black_threshold ?? 0.04; $("ambi-black-val").textContent = Math.round((a.black_threshold ?? 0.04) * 100) + "%"; }
    if ($("ambi-fps")) { $("ambi-fps").value = a.fps ?? 15; $("ambi-fps-val").textContent = String(a.fps ?? 15); }
    if ($("ambi-ignore-tb")) $("ambi-ignore-tb").checked = a.ignore_taskbar !== false;
    if ($("ambi-backend-badge") && a.backend) $("ambi-backend-badge").textContent = a.backend;
    syncAmbiOverlays();
    syncAllSliders();
  }

  $("btn-toggle-ambilight")?.addEventListener("click", () => Bridge.call("toggle_ambilight"));
  $("btn-refresh-monitors")?.addEventListener("click", async () => { await refreshMonitors(); showToast("Список мониторов обновлён"); });
  $("ambi-monitor")?.addEventListener("change", pushAmbiConfig);
  $("ambi-mode")?.addEventListener("change", pushAmbiConfig);
  $("ambi-ignore-tb")?.addEventListener("change", pushAmbiConfig);
  $("ambi-smooth")?.addEventListener("input", (e) => { $("ambi-smooth-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%"; pushAmbiConfig(); });
  $("ambi-sat")?.addEventListener("input", (e) => { $("ambi-sat-val").textContent = parseFloat(e.target.value).toFixed(2) + "×"; pushAmbiConfig(); });
  $("ambi-black")?.addEventListener("input", (e) => { $("ambi-black-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%"; pushAmbiConfig(); });
  $("ambi-fps")?.addEventListener("input", (e) => { $("ambi-fps-val").textContent = e.target.value; pushAmbiConfig(); });
  $("btn-ambi-reset")?.addEventListener("click", () => {
    if ($("ambi-mode")) $("ambi-mode").value = "vibrant";
    activeAmbiZone = "full";
    document.querySelectorAll("#ambi-zone-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.zone === "full"));
    document.querySelectorAll("#ambi-preset-seg .seg-btn").forEach((b) => b.classList.remove("active"));
    if ($("ambi-smooth")) { $("ambi-smooth").value = "0.68"; $("ambi-smooth-val").textContent = "68%"; }
    if ($("ambi-sat")) { $("ambi-sat").value = "1.35"; $("ambi-sat-val").textContent = "1.35×"; }
    if ($("ambi-black")) { $("ambi-black").value = "0.04"; $("ambi-black-val").textContent = "4%"; }
    if ($("ambi-fps")) { $("ambi-fps").value = "15"; $("ambi-fps-val").textContent = "15"; }
    if ($("ambi-ignore-tb")) $("ambi-ignore-tb").checked = true;
    syncAllSliders();
    pushAmbiConfig();
    showToast("Настройки Ambilight сброшены");
  });

  document.querySelectorAll("#ambi-preset-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll("#ambi-preset-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      const cfg = await Bridge.call("apply_ambilight_preset", btn.dataset.preset);
      if (cfg) loadAmbiConfigUi(cfg);
      showToast(`Пресет Ambilight: ${btn.textContent}`);
    });
  });

  // ==================== 24H CIRCADIAN SVG CHART & TIMERS ====================
  function renderCircadianSvg(points) {
    const box = $("circadian-chart");
    if (!box) return;
    const pts = Array.isArray(points) && points.length >= 24 ? points : [
      { hour: 0, hex: "#ff8c2c", brightness: 18 }, { hour: 6, hex: "#ff9b42", brightness: 22 },
      { hour: 9, hex: "#ffdfc0", brightness: 85 }, { hour: 14, hex: "#eef5ff", brightness: 100 },
      { hour: 19, hex: "#ffbe7a", brightness: 72 }, { hour: 22, hex: "#ff8c38", brightness: 38 },
      { hour: 24, hex: "#ff8c2c", brightness: 18 },
    ];
    const W = 400, H = 104, padT = 14, padB = 22;
    const coords = pts.map((p) => {
      const x = (p.hour / 24) * W;
      const y = padT + (1 - p.brightness / 100) * (H - padT - padB);
      return { x, y, hex: p.hex, hour: p.hour };
    });
    const linePath = coords.map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
    const areaPath = `${linePath} L${W},${H - padB} L0,${H - padB} Z`;
    const stops = coords.map((c) => `<stop offset="${((c.hour / 24) * 100).toFixed(1)}%" stop-color="${c.hex}"/>`).join("");

    const now = new Date();
    const hNow = now.getHours() + now.getMinutes() / 60;
    const nowX = (hNow / 24) * W;
    // Interpolate current Y
    let nowY = H / 2;
    for (let i = 0; i < coords.length - 1; i++) {
      if (hNow >= coords[i].hour && hNow <= coords[i + 1].hour) {
        const f = (hNow - coords[i].hour) / Math.max(0.01, coords[i + 1].hour - coords[i].hour);
        nowY = coords[i].y + (coords[i + 1].y - coords[i].y) * f;
        break;
      }
    }

    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
        <defs>
          <linearGradient id="circGrad" x1="0" y1="0" x2="1" y2="0">${stops}</linearGradient>
          <linearGradient id="circFade" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="white" stop-opacity="0.34"/>
            <stop offset="100%" stop-color="white" stop-opacity="0.0"/>
          </linearGradient>
          <mask id="circMask"><rect width="${W}" height="${H}" fill="url(#circFade)"/></mask>
        </defs>
        <path d="${areaPath}" fill="url(#circGrad)" mask="url(#circMask)"/>
        <path d="${linePath}" fill="none" stroke="url(#circGrad)" stroke-width="2.5" stroke-linecap="round"/>
        <line x1="${nowX.toFixed(1)}" y1="6" x2="${nowX.toFixed(1)}" y2="${H - padB}" stroke="rgba(255,255,255,0.28)" stroke-dasharray="3,3"/>
        <circle cx="${nowX.toFixed(1)}" cy="${nowY.toFixed(1)}" r="5" fill="#fff" stroke="#050608" stroke-width="2"/>
        <g fill="#767f96" font-size="10" font-family="ui-monospace,Consolas,monospace">
          <text x="4" y="${H - 5}">00:00</text>
          <text x="${W * 0.25 - 12}" y="${H - 5}">06:00</text>
          <text x="${W * 0.50 - 12}" y="${H - 5}">12:00</text>
          <text x="${W * 0.75 - 12}" y="${H - 5}">18:00</text>
          <text x="${W - 32}" y="${H - 5}">24:00</text>
        </g>
      </svg>`;
  }

  function getDaysMask(containerId) {
    let mask = 0;
    document.querySelectorAll(`#${containerId} .day-btn.active`).forEach((b) => { mask |= parseInt(b.dataset.bit, 10); });
    return mask || 0x7f;
  }
  function setDaysMask(containerId, mask) {
    document.querySelectorAll(`#${containerId} .day-btn`).forEach((b) => {
      b.classList.toggle("active", (mask & parseInt(b.dataset.bit, 10)) !== 0);
    });
  }
  document.querySelectorAll("#hw-timer-days .day-btn").forEach((b) => b.addEventListener("click", () => b.classList.toggle("active")));
  document.querySelectorAll("#alarm-days .day-btn").forEach((b) => b.addEventListener("click", () => { b.classList.toggle("active"); pushAlarm(); }));

  $("btn-circadian").addEventListener("click", async () => { await Bridge.call("start_circadian"); showToast("Режим «Биоритм дня» включён"); });
  document.querySelectorAll("[data-sleep]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = parseInt(btn.dataset.sleep, 10);
      const state = await Bridge.call("start_sleep_timer", m).catch(() => null);
      showToast(state?.sleep_active ? "Плавное выключение через " + m + " мин" : "Не удалось запустить таймер сна");
    });
  });
  $("btn-cancel-sleep").addEventListener("click", async () => {
    const button = $("btn-cancel-sleep");
    button.disabled = true;
    try {
      const state = await Bridge.call("cancel_sleep_timer");
      showToast(state?.sleep_active === false ? "Таймер сна отменён" : "Не удалось отменить таймер сна");
    } catch {
      showToast("Не удалось отменить таймер сна");
    } finally {
      button.disabled = false;
    }
  });

  function renderSleepTimer(automation) {
    const active = Boolean(automation?.sleep_active);
    const banner = $("active-sleep-timer");
    if (active) {
      const seconds = automation.sleep_remaining_sec;
      const minutes = String(Math.floor(seconds / 60)).padStart(2, "0");
      const remainder = String(seconds % 60).padStart(2, "0");
      setTextCached("sleep-countdown", minutes + ":" + remainder);
    }
    banner.classList.toggle("hidden", !active);
  }

  function pushAlarm() {
    Bridge.call("configure_alarm", $("alarm-enabled").checked, $("alarm-time").value, parseInt($("alarm-duration").value, 10), getDaysMask("alarm-days"));
  }
  $("alarm-enabled").addEventListener("change", pushAlarm);
  $("alarm-time").addEventListener("change", pushAlarm);
  $("alarm-duration").addEventListener("change", pushAlarm);
  $("btn-preview-sunrise").addEventListener("click", () => { Bridge.call("preview_sunrise"); showToast("Тест рассвета (20с) запущен"); });
  $("btn-stop-sunrise").addEventListener("click", () => { Bridge.call("cancel_sunrise"); showToast("Рассвет остановлен"); });

  $("btn-hw-timer-save").addEventListener("click", async () => {
    const [hh, mm] = ($("hw-timer-time").value || "23:30").split(":").map((x) => parseInt(x, 10));
    await Bridge.call("send_hardware_timer", hh, mm, $("hw-timer-action").value === "on", getDaysMask("hw-timer-days"), true);
    showToast("Расписание записано в ленту");
  });
  $("btn-hw-timer-disable").addEventListener("click", async () => {
    await Bridge.call("send_hardware_timer", 0, 0, $("hw-timer-action").value === "on", 0, false);
    showToast("Расписание на ленте отключено");
  });
  $("btn-hw-mode-apply").addEventListener("click", async () => {
    await Bridge.call("start_hardware_mode", parseInt($("hw-mode-select").value, 10));
    showToast("Режим контроллера включён");
  });
  $("hw-speed-slider").addEventListener("input", (e) => {
    const v = parseInt(e.target.value, 10);
    $("hw-speed-val").textContent = v + "%";
    Bridge.call("set_hardware_speed", v);
  });

  // ==================== STUDIO 4.0: POMODORO · WEATHER · PC TELEMETRY · REACTIVE · SMART PC · ALICE ====================
  async function copyText(val, label = "Скопировано") {
    try { await navigator.clipboard.writeText(val); } catch {}
    showToast(label);
  }

  // --- Light Pomodoro ---
  function pushPomodoroCfg() {
    Bridge.call(
      "configure_pomodoro",
      parseInt($("pomo-work")?.value || "25", 10),
      parseInt($("pomo-break")?.value || "5", 10),
      parseInt($("pomo-cycles")?.value || "4", 10)
    );
  }
  ["pomo-work", "pomo-break", "pomo-cycles"].forEach((id) => $(id)?.addEventListener("change", pushPomodoroCfg));
  $("btn-pomo-start")?.addEventListener("click", async () => { pushPomodoroCfg(); await Bridge.call("start_pomodoro"); showToast("Световой Помодоро запущен"); });
  $("btn-pomo-pause")?.addEventListener("click", () => Bridge.call("pause_pomodoro"));
  $("btn-pomo-skip")?.addEventListener("click", () => Bridge.call("skip_pomodoro"));
  $("btn-pomo-stop")?.addEventListener("click", async () => { await Bridge.call("stop_pomodoro"); showToast("Помодоро остановлен"); });

  // --- Live Weather ---
  function renderWeatherState(ws) {
    if (!ws) return;
    if ($("weather-temp")) $("weather-temp").textContent = ws.temp_c !== null && ws.temp_c !== undefined ? `${ws.temp_c}°` : "—°";
    if ($("weather-desc")) {
      $("weather-desc").textContent = ws.error
        ? `Ошибка: ${ws.error}`
        : `${ws.city ? ws.city + " · " : ""}${ws.description || "—"}${ws.golden_hour ? " · Золотой час" : ""}`;
    }
    if ($("weather-sun")) $("weather-sun").textContent = `🌅 ${ws.sunrise || "—"} · 🌇 ${ws.sunset || "—"}`;
  }
  $("btn-refresh-weather")?.addEventListener("click", async () => {
    const city = $("weather-city")?.value?.trim() || "";
    showToast("Загружаю погоду...");
    await Bridge.call("configure_weather", city);
    const res = await Bridge.call("refresh_weather");
    if (res?.state) renderWeatherState(res.state);
    if (res?.city && $("weather-city")) $("weather-city").value = res.city;
  });
  $("btn-start-weather")?.addEventListener("click", async () => {
    const city = $("weather-city")?.value?.trim() || "";
    if (city) await Bridge.call("configure_weather", city);
    await Bridge.call("start_weather");
    showToast("Режим «Живая погода» включён");
  });

  // --- PC Telemetry Glow (CPU/GPU) ---
  function pushPcMonCfg() {
    Bridge.call("configure_pc_monitor", {
      metric: $("pcmon-metric")?.value || "gpu_temp",
      pulse_hot: $("pcmon-pulse-hot")?.checked ?? true,
    });
  }
  $("pcmon-metric")?.addEventListener("change", pushPcMonCfg);
  $("pcmon-pulse-hot")?.addEventListener("change", pushPcMonCfg);
  $("btn-start-pcmon")?.addEventListener("click", async () => {
    await Bridge.call("start_pc_monitor");
    showToast("Режим «Пульс ПК (CPU/GPU)» включён");
  });

  // --- Reactive Keyboard & Mouse ---
  let activeReactiveStyle = "neon_wave";
  function pushReactiveCfg() {
    Bridge.call("configure_reactive", {
      style: activeReactiveStyle,
      react_keyboard: $("reactive-kb")?.checked ?? true,
      react_mouse: $("reactive-mouse")?.checked ?? true,
      base_color: $("reactive-base")?.value || "#161038",
      accent_color: $("reactive-accent")?.value || "#00e5ff",
      sensitivity: parseFloat($("reactive-sens")?.value || "1.0"),
      decay: parseFloat($("reactive-decay")?.value || "0.88"),
    });
  }
  document.querySelectorAll("#reactive-style-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeReactiveStyle = btn.dataset.rstyle || "neon_wave";
      document.querySelectorAll("#reactive-style-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      pushReactiveCfg();
    });
  });
  ["reactive-kb", "reactive-mouse", "reactive-base", "reactive-accent"].forEach((id) => $(id)?.addEventListener("change", pushReactiveCfg));
  $("reactive-sens")?.addEventListener("input", (e) => { $("reactive-sens-val").textContent = parseFloat(e.target.value).toFixed(2) + "×"; pushReactiveCfg(); });
  $("reactive-decay")?.addEventListener("input", (e) => { $("reactive-decay-val").textContent = Math.round(parseFloat(e.target.value) * 100) + "%"; pushReactiveCfg(); });
  $("btn-reactive-reset")?.addEventListener("click", () => {
    activeReactiveStyle = "neon_wave";
    document.querySelectorAll("#reactive-style-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.rstyle === "neon_wave"));
    if ($("reactive-kb")) $("reactive-kb").checked = true;
    if ($("reactive-mouse")) $("reactive-mouse").checked = true;
    if ($("reactive-base")) $("reactive-base").value = "#161038";
    if ($("reactive-accent")) $("reactive-accent").value = "#00e5ff";
    if ($("reactive-sens")) { $("reactive-sens").value = "1.0"; $("reactive-sens-val").textContent = "1.00×"; }
    if ($("reactive-decay")) { $("reactive-decay").value = "0.88"; $("reactive-decay-val").textContent = "88%"; }
    syncAllSliders();
    pushReactiveCfg();
    showToast("Настройки реакции сброшены");
  });
  $("btn-start-reactive")?.addEventListener("click", async () => {
    await Bridge.call("start_reactive");
    showToast("Реакция на клавиатуру и мышь включена");
  });

  // --- Smart Light Alerts ---
  function pushAlertsCfg() {
    const apps = {};
    document.querySelectorAll("#alert-app-list .alert-app-row").forEach((row) => {
      const k = row.dataset.alertApp;
      apps[k] = {
        enabled: row.querySelector(".alert-chk")?.checked ?? false,
        color: row.querySelector(".alert-col")?.value || "#00aaff",
      };
    });
    Bridge.call("configure_alerts", { enabled: $("alerts-enabled")?.checked ?? false, apps });
  }
  $("alerts-enabled")?.addEventListener("change", pushAlertsCfg);
  document.querySelectorAll("#alert-app-list .alert-app-row").forEach((row) => {
    row.querySelector(".alert-chk")?.addEventListener("change", pushAlertsCfg);
    row.querySelector(".alert-col")?.addEventListener("change", pushAlertsCfg);
    row.querySelector(".alert-test-btn")?.addEventListener("click", () => {
      const col = row.querySelector(".alert-col")?.value || "#00aaff";
      Bridge.call("trigger_light_alert", col, 2);
      showToast("Тестовая вспышка отправлена на ленту!");
    });
  });

  // --- Idle Dim & Floating Overlay ---
  function pushIdleCfg() {
    Bridge.call("configure_idle", {
      enabled: $("idle-enabled")?.checked ?? false,
      minutes: parseInt($("idle-minutes")?.value || "10", 10),
      dim_level: parseInt($("idle-dim-level")?.value || "15", 10),
      skip_fullscreen: $("idle-skip-fs")?.checked ?? true,
    });
  }
  ["idle-enabled", "idle-minutes", "idle-dim-level", "idle-skip-fs"].forEach((id) => $(id)?.addEventListener("change", pushIdleCfg));
  $("btn-toggle-overlay")?.addEventListener("click", () => Bridge.call("toggle_overlay"));

  // --- Multi-App Profiles ---
  let appProfilesList = [];
  function renderProfiles(activeId = null) {
    const box = $("profiles-list");
    if (!box) return;
    box.innerHTML = "";
    const scenes = appState?.scenes || [];
    appProfilesList.forEach((rule, idx) => {
      const card = document.createElement("div");
      card.className = "profile-rule-card" + (rule.id === activeId ? " active-match" : "");
      const opts = [
        `<option value="ambilight|" ${rule.action === "ambilight" ? "selected" : ""}>🎬 DXGI Ambilight</option>`,
        `<option value="audio|" ${rule.action === "audio" ? "selected" : ""}>🎵 Цветомузыка ПК</option>`,
        `<option value="weather|" ${rule.action === "weather" ? "selected" : ""}>🌦 Живая погода</option>`,
        `<option value="pc_monitor|" ${rule.action === "pc_monitor" ? "selected" : ""}>🌡 Пульс ПК (GPU/CPU)</option>`,
        `<option value="reactive|" ${rule.action === "reactive" ? "selected" : ""}>⌨️ Реакция на клавиши</option>`,
        ...scenes.map((sc) => `<option value="scene|${sc.id}" ${rule.action === "scene" && rule.value === sc.id ? "selected" : ""}>✨ Сцена: ${sc.name}</option>`),
      ].join("");
      card.innerHTML = `
        <div class="profile-rule-top">
          <input type="text" class="pr-name" value="${(rule.name || "").replace(/"/g, "&quot;")}" style="max-width:260px;font-weight:600;" />
          <div class="row-gap">
            <label class="switch"><input type="checkbox" class="pr-en" ${rule.enabled ? "checked" : ""} /><span></span></label>
            <button class="btn-ghost btn-sm pr-del" title="Удалить правило">✕</button>
          </div>
        </div>
        <div class="profile-rule-grid">
          <input type="text" class="pr-apps" placeholder="vlc.exe, cs2.exe, spotify.exe" value="${(rule.apps || []).join(", ")}" />
          <select class="pr-act">${opts}</select>
          <span class="micro-badge ${rule.id === activeId ? "ok" : ""}">${rule.id === activeId ? "Активно" : "Ждёт"}</span>
        </div>
      `;
      const save = () => {
        const [act, val] = (card.querySelector(".pr-act").value || "ambilight|").split("|");
        appProfilesList[idx] = {
          id: rule.id,
          name: card.querySelector(".pr-name").value.trim() || `Профиль ${idx + 1}`,
          enabled: card.querySelector(".pr-en").checked,
          apps: card.querySelector(".pr-apps").value.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean),
          action: act,
          value: val || "",
        };
        Bridge.call("configure_app_profiles", { enabled: $("profiles-enabled")?.checked ?? false, rules: appProfilesList });
      };
      card.querySelector(".pr-name").addEventListener("change", save);
      card.querySelector(".pr-en").addEventListener("change", save);
      card.querySelector(".pr-apps").addEventListener("change", save);
      card.querySelector(".pr-act").addEventListener("change", save);
      card.querySelector(".pr-del").addEventListener("click", () => {
        appProfilesList.splice(idx, 1);
        Bridge.call("configure_app_profiles", { enabled: $("profiles-enabled")?.checked ?? false, rules: appProfilesList });
        renderProfiles(activeId);
      });
      box.appendChild(card);
    });
  }
  $("profiles-enabled")?.addEventListener("change", () => {
    Bridge.call("configure_app_profiles", { enabled: $("profiles-enabled").checked, rules: appProfilesList });
    showToast($("profiles-enabled").checked ? "Мульти-профили приложений включены" : "Мульти-профили отключены");
  });
  $("btn-add-profile")?.addEventListener("click", () => {
    appProfilesList.push({
      id: "rule_" + Date.now(),
      name: "Новое правило",
      enabled: true,
      apps: ["chrome.exe"],
      action: "scene",
      value: "deep_focus",
    });
    Bridge.call("configure_app_profiles", { enabled: $("profiles-enabled")?.checked ?? false, rules: appProfilesList });
    renderProfiles();
  });

  // --- Yandex Alice Hub (Private Smart Home Skill + Webhooks + MQTT WQTT) ---
  let lastAliceHistLen = -1;
  function renderCopyList(containerId, pairs) {
    const box = $(containerId);
    if (!box) return;
    box.innerHTML = "";
    pairs.forEach(([label, val]) => {
      const row = document.createElement("div");
      row.className = "alice-copy-row";
      row.innerHTML = `<span class="alice-copy-key">${label}</span><span class="alice-copy-val" title="${val}">${val}</span><button class="btn-ghost btn-sm" style="padding:3px 8px;font-size:11px;">Копир.</button>`;
      row.querySelector("button").addEventListener("click", () => copyText(val, `${label} скопирован`));
      box.appendChild(row);
    });
  }

  function renderAliceConfig(a) {
    if (!a) return;
    if ($("alice-dev-name")) $("alice-dev-name").value = a.device_name || "Подсветка";
    if ($("alice-room-name")) $("alice-room-name").value = a.room_name || "Комната";
    if ($("alice-public-url")) $("alice-public-url").value = a.public_url || "";
    if ($("alice-switches")) $("alice-switches").checked = a.expose_mode_switches !== false;
    if ($("alice-mqtt-enabled")) $("alice-mqtt-enabled").checked = Boolean(a.mqtt_enabled);
    if ($("mqtt-host")) $("mqtt-host").value = a.mqtt_host || "";
    if ($("mqtt-port")) $("mqtt-port").value = a.mqtt_port || 1883;
    if ($("mqtt-user")) $("mqtt-user").value = a.mqtt_user || "";
    if ($("mqtt-pass")) $("mqtt-pass").value = a.mqtt_password || "";
    if ($("mqtt-prefix")) $("mqtt-prefix").value = a.mqtt_prefix || "leeeed";
    if ($("mqtt-tls")) $("mqtt-tls").checked = Boolean(a.mqtt_tls);

    const badge = $("alice-mqtt-badge");
    if (badge) {
      badge.textContent = a.mqtt_connected ? "MQTT подключён" : a.mqtt_enabled ? "MQTT подключается..." : "MQTT откл.";
      badge.classList.toggle("ok", Boolean(a.mqtt_connected));
    }
    const mErr = $("mqtt-error-banner");
    if (mErr) {
      if (a.mqtt_error) { mErr.textContent = a.mqtt_error; mErr.classList.remove("hidden"); }
      else mErr.classList.add("hidden");
    }

    if (a.yandex_urls) {
      renderCopyList("alice-yandex-urls", [
        ["Endpoint URL", a.yandex_urls.endpoint],
        ["Auth URL", a.yandex_urls.auth],
        ["Token URL", a.yandex_urls.token],
        ["Client ID", a.yandex_urls.client_id],
        ["Secret", a.yandex_urls.client_secret],
      ]);
    }
    if (a.webhook_examples) {
      renderCopyList("alice-webhook-urls", [
        ["Включить", a.webhook_examples.on],
        ["Выключить", a.webhook_examples.off],
        ["Красная комн.", a.webhook_examples.rouge],
        ["Режим кино", a.webhook_examples.ambilight],
        ["Цветомузыка", a.webhook_examples.audio],
        ["Цвет HEX", a.webhook_examples.color],
      ]);
    }
    if (a.mqtt_topics) {
      renderCopyList("alice-mqtt-topics", [
        ["Питание (упр)", a.mqtt_topics.power_set],
        ["Питание (стат)", a.mqtt_topics.power_state],
        ["Яркость (упр)", a.mqtt_topics.brightness_set],
        ["Цвет (упр)", a.mqtt_topics.color_set],
        ["Сцена (упр)", a.mqtt_topics.scene_set],
        ["Режим (упр)", a.mqtt_topics.mode_set],
      ]);
    }

    const logBox = $("alice-log-list");
    if (logBox && Array.isArray(a.history)) {
      lastAliceHistLen = a.history.length;
      if (!a.history.length) {
        logBox.innerHTML = `<div class="ble-log-empty">Пока не было команд от Алисы — нажмите кнопку теста выше!</div>`;
      } else {
        logBox.innerHTML = "";
        a.history.forEach((h) => {
          const line = document.createElement("div");
          line.className = "ble-log-line";
          line.innerHTML = `<span class="ble-log-ts">${h.ts}</span><span class="ble-log-msg"><strong>[${h.source}]</strong> ${h.text}</span>`;
          logBox.appendChild(line);
        });
        logBox.scrollTop = logBox.scrollHeight;
      }
    }
  }

  $("btn-alice-save")?.addEventListener("click", async () => {
    const res = await Bridge.call("configure_alice", {
      device_name: $("alice-dev-name").value,
      room_name: $("alice-room-name").value,
      public_url: $("alice-public-url").value,
      expose_mode_switches: $("alice-switches").checked,
    });
    renderAliceConfig(res);
    showToast("Настройки Яндекс Алисы сохранены");
  });

  $("btn-alice-regen-token")?.addEventListener("click", async () => {
    const res = await Bridge.call("regenerate_alice_token");
    renderAliceConfig(res);
    showToast("Секретный токен обновлён");
  });

  async function saveMqttCfg() {
    const res = await Bridge.call("configure_alice", {
      mqtt_enabled: $("alice-mqtt-enabled").checked,
      mqtt_host: $("mqtt-host").value,
      mqtt_port: parseInt($("mqtt-port").value || "1883", 10),
      mqtt_user: $("mqtt-user").value,
      mqtt_password: $("mqtt-pass").value,
      mqtt_prefix: $("mqtt-prefix").value || "leeeed",
      mqtt_tls: $("mqtt-tls").checked,
    });
    renderAliceConfig(res);
    showToast($("alice-mqtt-enabled").checked ? "MQTT подключён / сохраняется..." : "MQTT отключён");
  }
  $("btn-mqtt-save")?.addEventListener("click", saveMqttCfg);
  $("alice-mqtt-enabled")?.addEventListener("change", saveMqttCfg);

  document.querySelectorAll("[data-alice-test]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await Bridge.call("test_alice_command", btn.dataset.aliceTest, btn.dataset.aliceVal || "");
      if (res?.alice) renderAliceConfig(res.alice);
      showToast("Команда Алисы выполнена!");
    });
  });

  // ==================== BUILT-IN ZERO-DEPENDENCY SVG QR CODE GENERATOR ====================
  // Compact standard QR Code (Versions 1..4, Byte Mode, ECC-L) for instant LAN phone pairing
  const QR = (() => {
    const GF_EXP = new Uint8Array(512), GF_LOG = new Uint8Array(256);
    let x = 1;
    for (let i = 0; i < 255; i++) { GF_EXP[i] = x; GF_LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
    const gfMul = (a, b) => (a && b ? GF_EXP[GF_LOG[a] + GF_LOG[b]] : 0);
    function rsGen(deg) {
      let p = [1];
      for (let i = 0; i < deg; i++) {
        const next = new Array(p.length + 1).fill(0);
        for (let j = 0; j < p.length; j++) { next[j] ^= p[j]; next[j + 1] ^= gfMul(p[j], GF_EXP[i]); }
        p = next;
      }
      return p;
    }
    function rsRem(data, ecLen) {
      const gen = rsGen(ecLen);
      const res = new Uint8Array(data.length + ecLen);
      res.set(data);
      for (let i = 0; i < data.length; i++) {
        const f = res[i];
        if (f) for (let j = 1; j < gen.length; j++) res[i + j] ^= gfMul(gen[j], f);
      }
      return res.slice(data.length);
    }
    // Version table (ECC-L): [ver, size, dataCodewords, ecCodewords, alignCoords]
    const VERS = [
      [1, 21, 19, 7, []],
      [2, 25, 34, 10, [6, 18]],
      [3, 29, 55, 15, [6, 22]],
      [4, 33, 80, 20, [6, 26]],
    ];
    function makeSvg(text) {
      const bytes = Array.from(new TextEncoder().encode(text));
      const spec = VERS.find((v) => bytes.length + 2 <= v[2]) || VERS[VERS.length - 1];
      const [, N, dataCw, ecCw, align] = spec;
      const bits = [];
      const pushBits = (val, len) => { for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1); };
      pushBits(0b0100, 4); // Byte mode
      pushBits(bytes.length, 8);
      bytes.forEach((b) => pushBits(b, 8));
      pushBits(0, Math.min(4, dataCw * 8 - bits.length));
      while (bits.length % 8) bits.push(0);
      const cw = new Uint8Array(dataCw);
      for (let i = 0; i < bits.length / 8 && i < dataCw; i++) {
        let b = 0;
        for (let j = 0; j < 8; j++) b = (b << 1) | bits[i * 8 + j];
        cw[i] = b;
      }
      const pads = [0xec, 0x11];
      for (let i = Math.ceil(bits.length / 8), p = 0; i < dataCw; i++, p++) cw[i] = pads[p & 1];
      const ec = rsRem(cw, ecCw);
      const allBits = [];
      for (const b of [...cw, ...ec]) for (let i = 7; i >= 0; i--) allBits.push((b >> i) & 1);

      const m = Array.from({ length: N }, () => new Int8Array(N).fill(-1)); // -1 free, 0/1 data, 2/3 func
      const setF = (r, c, v) => { if (r >= 0 && c >= 0 && r < N && c < N) m[r][c] = v ? 3 : 2; };
      const finder = (r0, c0) => {
        for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) {
          const on = (r >= 0 && r <= 6 && (c === 0 || c === 6)) || (c >= 0 && c <= 6 && (r === 0 || r === 6)) || (r >= 2 && r <= 4 && c >= 2 && c <= 4);
          setF(r0 + r, c0 + c, on);
        }
      };
      finder(0, 0); finder(0, N - 7); finder(N - 7, 0);
      if (align.length) {
        const ar = align[1], ac = align[1];
        for (let r = -2; r <= 2; r++) for (let c = -2; c <= 2; c++) {
          setF(ar + r, ac + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
        }
      }
      for (let i = 8; i < N - 8; i++) { setF(6, i, (i & 1) === 0); setF(i, 6, (i & 1) === 0); }
      setF(N - 8, 8, 1);
      // Reserve format info
      for (let i = 0; i < 9; i++) { if (m[8][i] === -1) m[8][i] = 2; if (m[i][8] === -1) m[i][8] = 2; }
      for (let i = 0; i < 8; i++) { m[8][N - 1 - i] = 2; m[N - 1 - i][8] = 2; }

      // Place data with Mask 0: (r + c) % 2 === 0
      let bi = 0;
      for (let col = N - 1; col > 0; col -= 2) {
        if (col === 6) col--;
        for (let step = 0; step < N; step++) {
          const row = ((col + 1) & 2) ? step : (N - 1 - step);
          for (let dx = 0; dx < 2; dx++) {
            const c = col - dx;
            if (m[row][c] === -1) {
              const bit = bi < allBits.length ? allBits[bi++] : 0;
              m[row][c] = bit ^ (((row + c) & 1) === 0 ? 1 : 0);
            }
          }
        }
      }
      // Format bits for ECC-L (01) + Mask 0 (000) -> 01000 -> BCH+XOR = 0x77c4 (111011111000100)
      const fmt = 0x77c4;
      const fb = (i) => (fmt >> i) & 1;
      for (let i = 0; i <= 5; i++) setF(8, i, fb(14 - i));
      setF(8, 7, fb(8)); setF(8, 8, fb(7)); setF(7, 8, fb(6));
      for (let i = 0; i <= 5; i++) setF(5 - i, 8, fb(5 - i));
      for (let i = 0; i < 8; i++) setF(8, N - 1 - i, fb(i));
      for (let i = 0; i < 7; i++) setF(N - 7 + i, 8, fb(14 - i));

      let rects = "";
      for (let r = 0; r < N; r++) for (let c = 0; c < N; c++) {
        if (m[r][c] === 1 || m[r][c] === 3) rects += `<rect x="${c}" y="${r}" width="1" height="1"/>`;
      }
      return `<svg viewBox="-1 -1 ${N + 2} ${N + 2}" xmlns="http://www.w3.org/2000/svg"><rect x="-1" y="-1" width="${N + 2}" height="${N + 2}" fill="#fff"/><g fill="#080a10">${rects}</g></svg>`;
    }
    return { makeSvg };
  })();

  let lastQrUrl = "";
  function renderWifiQr(url) {
    const box = $("wifi-qr-box");
    if (!box || !url || !url.startsWith("http") || url === lastQrUrl) return;
    lastQrUrl = url;
    try { box.innerHTML = QR.makeSvg(url); } catch {}
  }

  // ==================== BLE, CALIBRATION & SETTINGS ====================
  const PROTO_BADGES = { elk: "ELK", triones: "Triones", govee: "Govee", bjled: "BJ-LED" };

  function renderDeviceList(devices) {
    const box = $("device-list");
    box.innerHTML = "";
    if (!devices || !devices.length) {
      box.innerHTML = `<p class="sub" style="padding:8px 2px;">Ленты не найдены. Проверьте питание ленты, закройте приложение на телефоне (Lotus Lantern / HappyLighting) или поставьте галочку «Все BLE».</p>`;
      return;
    }
    devices.forEach((d) => {
      const isBeacon = d.connectable === false;
      const row = document.createElement("div");
      row.className = "device-row" + (d.supported ? " supported" : "") + (isBeacon ? " beacon" : "");
      const protoTag = d.supported ? `<span class="micro-badge ok" style="margin-left:4px;">${PROTO_BADGES[d.protocol] || "LED"}</span>` : "";
      const beaconTag = isBeacon ? `<span class="micro-badge warn" style="margin-left:4px;">Маяк</span>` : "";
      const metaParts = [d.address, `${d.rssi} dBm`];
      if (d.address_type) metaParts.push(d.address_type);
      if (isBeacon) metaParts.push("не подключается");
      else if (d.mfg_label && !d.supported) metaParts.push(d.mfg_label);
      row.innerHTML = `
        <div style="min-width:0;">
          <div style="font-weight:600;font-size:13px;"><span class="ble-device-name"></span> ${protoTag}${beaconTag}</div>
          <div class="sub"></div>
        </div>
        <button class="${isBeacon ? "btn-ghost" : "btn-primary"} btn-sm">${isBeacon ? "Проверить" : "Подключить"}</button>
      `;
      row.querySelector(".ble-device-name").textContent = d.name || d.address;
      row.querySelector(".sub").textContent = metaParts.join(" · ");
      row.querySelector("button").addEventListener("click", async () => {
        showToast(isBeacon ? `Проверяю ${d.name} (может быть маяком)...` : `Подключаюсь к ${d.name}...`);
        const res = await Bridge.call("connect_device", d.address, d.name);
        if (!isAndroid || useWifiRemote) {
          if (res && res.connected) showToast(`Подключено к ${res.name}!`);
          else if (res && res.last_error) showToast("Ошибка: " + res.last_error);
        }
      });
      if (studioConfig && !isBeacon && /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i.test(d.address)) {
        const group = document.createElement("div");
        group.className = "studio-actions";
        group.appendChild(row.querySelector("button"));
        const extra = document.createElement("button");
        extra.className = "btn-ghost btn-sm";
        extra.textContent = "Добавить в студию";
        extra.onclick = () => addStudioStrip(d);
        group.appendChild(extra);
        row.appendChild(group);
      }
      box.appendChild(row);
    });
  }

  $("btn-scan").addEventListener("click", async () => {
    const btn = $("btn-scan");
    btn.disabled = true; btn.textContent = "Поиск...";
    $("device-list").innerHTML = `<p class="sub" style="padding:8px 2px;">Сканирую Bluetooth LE...</p>`;
    try {
      const list = await Bridge.call("scan_devices", $("chk-show-all-ble").checked);
      if (list && list.async) return;
      renderDeviceList(list);
    } finally {
      btn.disabled = false; btn.textContent = "Поиск лент";
    }
  });

  $("btn-quick-connect").addEventListener("click", async () => {
    const addr = appState?.settings?.last_device_address || "";
    const name = appState?.settings?.last_device_name || "";
    if (!addr) {
      showToast("Сначала найдите свою ленту — запускаю поиск...");
      $("btn-scan")?.click();
      return;
    }
    showToast(`Подключаюсь к ${name || addr}...`);
    const res = await Bridge.call("connect_device", addr, name);
    if (!isAndroid || useWifiRemote) {
      if (res && res.connected) showToast("Подключено!");
      else if (res && res.last_error) showToast("Ошибка: " + res.last_error);
    }
  });

  $("btn-disconnect").addEventListener("click", async () => { await Bridge.call("disconnect_device"); showToast("Отключено"); });

  $("btn-reset-bt")?.addEventListener("click", async () => {
    const btn = $("btn-reset-bt");
    const isAndroidBle = isAndroid && !useWifiRemote;
    btn.disabled = true;
    btn.textContent = "Сброс...";
    showToast(isAndroidBle ? "Очищаю GATT-кэш Android и переподключаюсь..." : "Перезапускаю Bluetooth-адаптер (5–6 сек)...");
    try {
      const res = await Bridge.call("reset_bluetooth_radio");
      if (res && res.status && res.status.connected) {
        showToast("Bluetooth сброшен — лента подключена!");
      } else if (res && res.ok) {
        showToast(res.message || "Bluetooth перезапущен — пробую подключиться...");
      } else {
        showToast("Ошибка сброса BT: " + (res?.error || "нет доступа"));
      }
      refreshBleLog(true);
    } finally {
      btn.disabled = false;
      btn.textContent = isAndroidBle ? "Сброс кэша" : "Сбросить BT";
    }
  });

  $("btn-hard-reset-bt")?.addEventListener("click", async () => {
    const btn = $("btn-hard-reset-bt");
    btn.disabled = true;
    btn.textContent = "USB-сброс...";
    showToast("Перезапускаю USB-адаптер Bluetooth и bthserv (подтвердите окно UAC)...");
    try {
      const res = await Bridge.call("hard_reset_bluetooth");
      if (res && res.status && res.status.connected) {
        showToast("USB-адаптер перезагружен — лента подключена!");
      } else if (res && res.ok) {
        showToast(res.message || "USB-адаптер перезагружен — переподключаюсь...");
      } else {
        showToast("USB-сброс BT: " + (res?.error || res?.message || "отменено"));
      }
      refreshBleLog(true);
    } finally {
      btn.disabled = false;
      btn.textContent = "USB-сброс BT";
    }
  });

  $("btn-open-log-folder")?.addEventListener("click", async () => {
    await Bridge.call("open_log_folder");
  });

  $("btn-clear-ble-log")?.addEventListener("click", async () => {
    await Bridge.call("clear_ble_log");
    lastBleEventSeq = -1;
    refreshBleLog(true);
  });

  document.querySelectorAll("#ble-fps-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#ble-fps-seg .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      const fps = parseInt(btn.dataset.fps, 10);
      Bridge.call("set_ble_fps", fps);
      showToast(`Лимит потока BLE: ${fps} FPS`);
    });
  });

  // Android Wi-Fi Remote
  async function connectPcWifi(url) {
    const clean = url.trim().replace(/\/+$/, "");
    if (!clean) return;
    const full = clean.startsWith("http") ? clean : `http://${clean}`;
    showToast(`Подключаюсь к ПК (${full})...`);
    try {
      const st = await wifiHttpCall(full, "get_full_state", []);
      if (!st) throw new Error("ПК не отвечает");
      wifiRemoteUrl = full; useWifiRemote = true;
      localStorage.setItem("leeeed_wifi_pc_url", full);
      localStorage.setItem("leeeed_use_wifi", "1");
      if (window.LuminaNative?.save_wifi_remote_prefs) window.LuminaNative.save_wifi_remote_prefs(full, true);
      $("wifi-pc-url").value = full;
      syncPlatformClasses();
      await loadFullStateIntoUi(st);
      showToast("Подключено к ПК по Wi-Fi!");
    } catch (e) {
      showToast("Ошибка подключения к ПК: " + (e.message || "проверьте Wi-Fi"));
    }
  }
  $("btn-mode-ble")?.addEventListener("click", async () => {
    useWifiRemote = false;
    localStorage.setItem("leeeed_use_wifi", "0");
    if (window.LuminaNative?.save_wifi_remote_prefs) window.LuminaNative.save_wifi_remote_prefs(wifiRemoteUrl, false);
    syncPlatformClasses();
    const st = await Bridge.call("get_full_state");
    if (st) await loadFullStateIntoUi(st);
    showToast("Прямой Bluetooth телефона");
  });
  $("btn-connect-pc-wifi")?.addEventListener("click", () => connectPcWifi($("wifi-pc-url").value));
  $("btn-discover-pc")?.addEventListener("click", () => {
    if (!window.LuminaNative || !window.LuminaNative.discover_pc_servers) return;
    $("pc-servers-list").innerHTML = `<p class="sub" style="padding:6px;">Ищу ПК с leeeed в локальной Wi-Fi сети...</p>`;
    window.LuminaNative.discover_pc_servers();
  });
  window.__onAndroidPcDiscovered = (jsonStr) => {
    const box = $("pc-servers-list");
    box.innerHTML = "";
    let list = [];
    try { list = JSON.parse(jsonStr); } catch {}
    if (!list.length) {
      box.innerHTML = `<p class="sub" style="padding:6px;">ПК не найден. Отсканируйте QR или введите адрес вручную.</p>`;
      return;
    }
    list.forEach((srv) => {
      const url = `http://${srv.ip}:${srv.port}`;
      const row = document.createElement("div");
      row.className = "device-row supported";
      row.innerHTML = `<div style="min-width:0;"><div style="font-weight:600">${srv.host || "ПК"}</div><div class="sub">${url}</div></div><button class="btn-primary btn-sm">Выбрать</button>`;
      row.querySelector("button").addEventListener("click", () => connectPcWifi(url));
      box.appendChild(row);
    });
  };
  $("btn-android-exit")?.addEventListener("click", () => {
    if (window.LuminaNative && window.LuminaNative.exit_app) window.LuminaNative.exit_app();
  });

  // Calibration
  document.querySelectorAll("[data-caltest]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await Bridge.call("test_calibration_color", btn.dataset.caltest);
      showToast("Тестовый цвет отправлен");
    });
  });

  function pushCalibration() {
    const cal = {
      gamma: parseFloat($("cal-gamma").value),
      soft_toe: parseFloat($("cal-toe").value),
      r_gain: parseFloat($("cal-r").value),
      g_gain: parseFloat($("cal-g").value),
      b_gain: parseFloat($("cal-b").value),
      channel_order: $("cal-order").value,
    };
    $("cal-gamma-val").textContent = cal.gamma.toFixed(2);
    $("cal-toe-val").textContent = cal.soft_toe.toFixed(3);
    $("cal-r-val").textContent = cal.r_gain.toFixed(2);
    $("cal-g-val").textContent = cal.g_gain.toFixed(2);
    $("cal-b-val").textContent = cal.b_gain.toFixed(2);
    Bridge.call("update_calibration", cal);
  }
  ["cal-gamma", "cal-toe", "cal-r", "cal-g", "cal-b"].forEach((id) => $(id).addEventListener("input", pushCalibration));
  $("cal-order").addEventListener("change", pushCalibration);
  $("btn-cal-reset").addEventListener("click", () => {
    $("cal-gamma").value = 1.75; $("cal-toe").value = 0.055;
    $("cal-r").value = 1.0; $("cal-g").value = 1.0; $("cal-b").value = 1.0;
    $("cal-order").value = "RGB";
    syncAllSliders(); pushCalibration();
    showToast("Калибровка сброшена");
  });
  $("btn-send-pin").addEventListener("click", async () => {
    await Bridge.call("set_hardware_pin_sequence", $("hw-pin-seq").value);
    showToast(`Пины контроллера: ${$("hw-pin-seq").value}`);
  });

  function renderHotkeySlots() {
    const box = $("hotkey-slots");
    if (!box || !appState || isAndroid) return;
    box.innerHTML = "";
    const pinned = appState.settings?.hotkey_scene_ids || [];
    const scenes = appState.scenes || [];
    for (let i = 0; i < 5; i++) {
      const row = document.createElement("div");
      row.className = "hk-slot-row";
      const curId = pinned[i] || (scenes[i]?.id || "");
      const opts = scenes.map((s) => `<option value="${s.id}" ${s.id === curId ? "selected" : ""}>${s.name}</option>`).join("");
      row.innerHTML = `<kbd>Ctrl+Alt+${i + 1}</kbd><select data-slot="${i}">${opts}</select>`;
      row.querySelector("select").addEventListener("change", async () => {
        const next = [];
        box.querySelectorAll("select").forEach((s) => next.push(s.value));
        appState.settings.hotkey_scene_ids = (await Bridge.call("set_hotkey_scenes", next)) || next;
        showToast("Горячая клавиша обновлена");
      });
      box.appendChild(row);
    }
  }

  $("btn-copy-wifi-url")?.addEventListener("click", async () => {
    const txt = $("pc-wifi-url-text").textContent;
    try { await navigator.clipboard.writeText(txt); } catch {}
    showToast("Адрес скопирован");
  });

  async function pushSettings() {
    const res = await Bridge.call("update_settings", {
      auto_connect: $("set-autoconnect").checked,
      auto_reconnect: $("set-autoreconnect").checked,
      auto_bt_reset: $("set-autobtrst")?.checked ?? false,
      autostart_windows: $("set-autostart")?.checked ?? false,
      minimize_to_tray: $("set-tray")?.checked ?? true,
      auto_off_on_lock: $("set-autolock")?.checked ?? false,
      wifi_remote_enabled: $("set-wifi-remote")?.checked ?? true,
      hotkeys_enabled: $("set-hotkeys")?.checked ?? true,
    });
    if (res && res.wifi && $("pc-wifi-url-text")) {
      $("pc-wifi-url-text").textContent = res.wifi.enabled ? res.wifi.url : "Отключено";
      if (res.wifi.enabled) renderWifiQr(res.wifi.url);
    }
  }
  ["set-autoconnect", "set-autoreconnect", "set-autobtrst", "set-autostart", "set-tray", "set-autolock", "set-wifi-remote", "set-hotkeys"].forEach((id) => {
    $(id)?.addEventListener("change", pushSettings);
  });

  $("power-btn").addEventListener("click", () => Bridge.call("toggle_power"));

  // ==================== 60-120 FPS ZERO-WASTE VISUAL RENDER LOOP ====================
  const wmEsDesktop = Array.from(document.querySelectorAll(".sidebar .wm-e"));
  const wmEsMobile = Array.from(document.querySelectorAll(".topbar-brand-mobile .wm-e"));
  const wmDots = Array.from(document.querySelectorAll(".sidebar .wm-dot"));
  const stripBarEl = $("led-strip-bar");
  const stripBloomEl = $("strip-bloom");
  const powerBtnEl = $("power-btn");
  const pageMusicEl = $("page-music");
  const pageEditorEl = $("page-editor");

  let lastRootRgbKey = "";
  let lastRootUpdateTs = 0;
  let lastAppliedPower = null;
  let lastWmKey = "";
  let lastSpecActive = false;

  function visualFrame(now) {
    if (document.hidden) {
      requestAnimationFrame(visualFrame);
      return;
    }

    // 1. Silky glide toward latest backend tick (snaps to exact target so idle frames do 0 work!)
    const dr = targetRgb[0] - smoothRgb[0];
    const dg = targetRgb[1] - smoothRgb[1];
    const db = targetRgb[2] - smoothRgb[2];
    if (Math.abs(dr) + Math.abs(dg) + Math.abs(db) < 0.75) {
      smoothRgb[0] = targetRgb[0];
      smoothRgb[1] = targetRgb[1];
      smoothRgb[2] = targetRgb[2];
    } else {
      const alpha = 0.24;
      smoothRgb[0] += dr * alpha;
      smoothRgb[1] += dg * alpha;
      smoothRgb[2] += db * alpha;
    }

    const r = Math.round(smoothRgb[0]), g = Math.round(smoothRgb[1]), b = Math.round(smoothRgb[2]);
    const briNorm = livePower ? Math.max(0.12, liveBrightness / 100) : 0;
    const rgbKey = `${r},${g},${b}|${briNorm.toFixed(2)}`;

    // Dirty-checked root CSS var update: ZERO full-document style recalc when static!
    // On Android/mobile, throttle :root recalc to ~20fps during animated scenes while keeping strip bar instant.
    const isMobile = isAndroid || window.innerWidth <= 820;
    if (rgbKey !== lastRootRgbKey) {
      if (!isMobile || now - lastRootUpdateTs >= 48 || liveMode === "solid") {
        lastRootRgbKey = rgbKey;
        lastRootUpdateTs = now;
        document.documentElement.style.setProperty("--live-rgb", `${r}, ${g}, ${b}`);
        document.documentElement.style.setProperty("--live-bri", briNorm.toFixed(3));
      } else if (stripBarEl) {
        stripBarEl.style.backgroundColor = `rgb(${r},${g},${b})`;
      }
    }
    if (lastAppliedPower !== livePower) {
      lastAppliedPower = livePower;
      stripBarEl?.classList.toggle("off", !livePower);
      stripBloomEl?.classList.toggle("off", !livePower);
      powerBtnEl?.classList.toggle("on", Boolean(livePower));
    }

    // 2. Animate visible 4 'e' diodes ONLY when dynamic or color changed
    const isDynamicWave = livePower && (liveMode === "scene" || liveMode === "audio" || liveMode === "ambilight" || liveMode === "weather" || liveMode === "reactive");
    const wmKey = isDynamicWave ? `${r},${g},${b},${liveMode},${Math.floor(now / (isMobile ? 55 : 22))}` : `${r},${g},${b},${livePower}`;
    if (wmKey !== lastWmKey) {
      lastWmKey = wmKey;
      waveHead = (waveHead + 1) % waveHistory.length;
      waveHistory[waveHead] = [r, g, b];

      const activeEs = isMobile ? wmEsMobile : wmEsDesktop;
      const showDots = !isMobile;
      for (let i = 0; i < 4; i++) {
        let er = r, eg = g, eb = b, glow = 0.72 * briNorm, lift = 0;
        if (!livePower) {
          er = 74; eg = 80; eb = 96; glow = 0;
        } else if (liveMode === "audio") {
          const bandVal = (liveAudioBands[i * 4] + liveAudioBands[i * 4 + 1] + liveAudioBands[i * 4 + 2] + liveAudioBands[i * 4 + 3]) * 0.25;
          glow = Math.min(1, 0.25 + bandVal * 1.1);
          lift = -Math.min(3.5, bandVal * 4.5);
        } else if (isDynamicWave) {
          const idx = (waveHead - i * 9 + waveHistory.length) % waveHistory.length;
          [er, eg, eb] = waveHistory[idx];
        }
        const cStr = `rgb(${er},${eg},${eb})`;
        const el = activeEs[i];
        if (el) {
          el.style.color = cStr;
          if (!isMobile) {
            el.style.textShadow = glow > 0.02 ? `0 0 ${Math.round(14 * glow)}px rgba(${er},${eg},${eb},${glow.toFixed(2)})` : "none";
          }
          if (lift || el._hadLift) {
            el.style.transform = lift ? `translate3d(0,${lift.toFixed(1)}px,0)` : "";
            el._hadLift = Boolean(lift);
          }
        }
        if (showDots && wmDots[i]) {
          wmDots[i].style.background = cStr;
          wmDots[i].style.boxShadow = glow > 0.02 ? `0 0 8px rgba(${er},${eg},${eb},${glow.toFixed(2)})` : "none";
        }
      }
    }

    // 3. 16-Band Spectrum — 100% GPU-composited scaleY + translate3d (ZERO layout reflow!)
    const musicActive = Boolean(pageMusicEl && pageMusicEl.classList.contains("active"));
    if (musicActive && (liveMode === "audio" || lastSpecActive)) {
      let anyAboveFloor = false;
      for (let i = 0; i < 16; i++) {
        const raw = liveAudioBands[i] || 0;
        const pct = Math.max(4, Math.min(100, raw * 100));
        if (pct > peakHold[i]) peakHold[i] = pct;
        else peakHold[i] = Math.max(4, peakHold[i] - 0.9);
        if (peakHold[i] > 4.2) anyAboveFloor = true;
        specFills[i].style.transform = `scaleY(${(pct / 100).toFixed(3)})`;
        specPeaks[i].style.transform = `translate3d(0, ${(-Math.min(96, peakHold[i]) * 1.02).toFixed(1)}px, 0)`;
      }
      lastSpecActive = anyAboveFloor || liveMode === "audio";
    }

    // 4. Visual Timeline Editor 60 FPS Playhead & Preview
    if (editorPreviewRunning && pageEditorEl && pageEditorEl.classList.contains("active")) {
      const elapsed = (now - editorPreviewStart) / 1000;
      const { rgb, progress } = evaluateEditorPreview(elapsed);
      const hx = rgbToHex(rgb[0], rgb[1], rgb[2]);
      const dot = $("ed-live-dot");
      dot.style.background = hx;
      if (!isMobile) dot.style.boxShadow = `0 0 14px ${hx}`;
      $("ed-live-label").textContent = `Предпросмотр: ${hx.toUpperCase()}`;
      $("ed-playhead").style.left = `${(progress * 100).toFixed(2)}%`;
    }

    requestAnimationFrame(visualFrame);
  }

  // ==================== BACKEND LIVE TICK SYNC ====================
  const MODE_LABELS = {
    solid: "Статический цвет",
    scene: "Сцена",
    ambilight: "Ambilight · Экран",
    audio: "Цветомузыка",
    circadian: "Биоритм дня",
    hardware_mode: "Режим чипа",
    pc_monitor: "Пульс ПК · CPU/GPU",
    reactive: "Реакция на клавиши",
    weather: "Живая погода",
    pomodoro: "Световой Помодоро",
  };

  const _domCache = Object.create(null);
  function setTextCached(id, val) {
    if (_domCache[id] === val) return;
    const el = $(id);
    if (el) {
      el.textContent = val;
      _domCache[id] = val;
    }
  }
  function setClassCached(id, cls) {
    const k = "c:" + id;
    if (_domCache[k] === cls) return;
    const el = $(id);
    if (el) {
      el.className = cls;
      _domCache[k] = cls;
    }
  }

  let _lastRssiLit = -1;
  function updateRssiBars(rssi, connected) {
    let lit = 0;
    if (connected) {
      if (rssi === null || rssi === undefined) lit = 3;
      else if (rssi >= -62) lit = 4;
      else if (rssi >= -74) lit = 3;
      else if (rssi >= -85) lit = 2;
      else lit = 1;
    }
    if (lit === _lastRssiLit) return;
    _lastRssiLit = lit;
    document.querySelectorAll("#rssi-bars span").forEach((b, i) => b.classList.toggle("lit", i < lit));
  }

  function applyLiveTick(tick) {
    if (isAndroid && !useWifiRemote) $("studio-screen-access").textContent =
      tick?.studio_screen_active ? "Остановить захват экрана" : "Захватить экран Android";
    if ($("page-music").classList.contains("active") && $("studio-channels").parentElement.open) {
      const levels = tick?.audio_running ? tick.audio_telemetry || {} : {};
      for (const meter of $("studio-channels").querySelectorAll("meter")) {
        const key = meter.dataset.studioLevel;
        meter.value = levels["studio_" + key] ?? levels[key] ?? 0;
      }
    }
    if (!tick) return;
    lastTickObj = tick;
    if (!wheelDragging) targetRgb = tick.live_rgb || [255, 30, 66];
    livePower = Boolean(tick.power);
    liveBrightness = tick.brightness ?? 100;
    liveMode = tick.mode || "solid";

    let title = MODE_LABELS[liveMode] || "Подсветка";
    if (liveMode === "scene" && appState?.scenes) {
      if (tick.active_scene_id === "__preview__") title = "Живой тест редактора";
      else {
        const sc = appState.scenes.find((s) => s.id === (tick.active_scene_id || appState.active_scene_id));
        if (sc) title = sc.name;
      }
    }
    setTextCached("active-mode-title", livePower ? title : "Лента выключена");
    setTextCached("active-mode-sub", `${(tick.live_hex || "#000000").toUpperCase()} · ${liveBrightness}%`);
    $("dock-speed-wrap")?.classList.toggle("hidden", liveMode !== "scene");

    // BLE Status & Diagnostics (diff-cached; skip hidden device page widgets!)
    const ble = tick.ble || {};
    const isDeadlock = Boolean(ble.gatt_deadlock && !ble.connected && !ble.connecting && !ble.resetting_bt);
    const dotCls = useWifiRemote
      ? "status-dot wifi"
      : ble.connected
      ? "status-dot connected"
      : ble.connecting || ble.resetting_bt
      ? "status-dot connecting"
      : isDeadlock
      ? "status-dot deadlock"
      : ble.watchdog_active
      ? "status-dot watchdog"
      : "status-dot";
    setClassCached("ble-dot", dotCls);
    setClassCached("mobile-ble-dot", dotCls);
    setClassCached("conn-hero-dot", dotCls);
    $("sidebar-ble-pill")?.classList.toggle("is-deadlock", isDeadlock);
    $("sidebar-fps-chip")?.classList.toggle("is-deadlock", isDeadlock);

    const effFps = ble.effective_fps || ble.target_fps || 50;
    const tgtFps = ble.target_fps || 50;
    const sidebarTitle = ble.connected
      ? (ble.name || "ELK-BLEDOM")
      : ble.resetting_bt
      ? "Сброс Bluetooth"
      : ble.connecting
      ? "Подключение..."
      : isDeadlock
      ? "GATT-тупик BT"
      : ble.watchdog_active
      ? "Жду ленту..."
      : "Не подключено";
    const sidebarSub = ble.connected
      ? `${ble.write_ms || 0} мс · ${effFps < tgtFps ? `Авто ${effFps}fps` : (ble.no_response ? "Быстрый поток" : "BLE")}`
      : ble.resetting_bt
      ? "Подождите..."
      : isDeadlock
      ? "Нужен USB-сброс"
      : ble.watchdog_active
      ? (ble.name || "Автопоиск")
      : "Открыть связь";
    setTextCached("ble-label", sidebarTitle);
    setTextCached("ble-sub-label", sidebarSub);
    setTextCached("sidebar-fps-chip", ble.connected ? `${Math.round(ble.live_fps || 0)}fps` : isDeadlock ? "!" : ble.watchdog_active ? "авто" : "—");
    setTextCached("mobile-ble-label", useWifiRemote ? "ПК" : ble.connected ? "BLE" : ble.connecting ? "..." : isDeadlock ? "BT!" : ble.watchdog_active ? "AUTO" : "OFF");

    if ($("page-device")?.classList.contains("active")) {
      $("conn-box")?.classList.toggle("is-deadlock", isDeadlock);
      setTextCached("conn-name", ble.connected
        ? `${ble.name || "ELK-BLEDOM"} · Подключено`
        : isDeadlock
        ? "GATT-тупик Bluetooth"
        : (ble.state_text || (ble.connecting ? "Подключение..." : "Нет подключения")));
      const displayAddr = ble.address || appState?.settings?.last_device_address || "";
      setTextCached("conn-meta", displayAddr
        ? `${displayAddr}${ble.rssi ? ` · ${ble.rssi} dBm` : ""}${ble.connected && ble.protocol ? ` · ${String(ble.protocol).toUpperCase()}` : ""}${ble.reconnect_count ? ` · восст: ${ble.reconnect_count}` : ""}`
        : "Нажмите «Поиск лент» для выбора устройства");
      const adEl = $("conn-adapter");
      if (adEl) {
        if (ble.adapter_name) {
          setTextCached("conn-adapter", `Адаптер: ${ble.adapter_name}`);
          adEl.classList.remove("hidden");
        } else {
          adEl.classList.add("hidden");
        }
      }
      $("btn-disconnect")?.classList.toggle("hidden", !ble.connected);
      $("btn-quick-connect")?.classList.toggle("hidden", Boolean(ble.connected));
      $("btn-reset-bt")?.classList.toggle("btn-warn-pulse", Boolean(ble.gatt_stuck_hint && !ble.gatt_deadlock && !ble.connected));
      $("btn-hard-reset-bt")?.classList.toggle("btn-danger-pulse", Boolean(ble.gatt_deadlock && !ble.connected));
      setTextCached("diag-fps", effFps < tgtFps ? `${Math.round(ble.live_fps || 0)} / ${effFps} FPS` : `${Math.round(ble.live_fps || 0)} FPS`);
      setTextCached("diag-ms", ble.connected ? `${ble.write_ms || 0} мс` : "— мс");
      setTextCached("ble-stats", String(ble.packets_sent || 0));
      updateRssiBars(ble.rssi, ble.connected);

      const errBox = $("ble-error-banner");
      if (ble.last_error && !ble.connected) { setTextCached("ble-error-banner", ble.last_error); errBox.classList.remove("hidden"); }
      else errBox.classList.add("hidden");

      if (typeof ble.event_seq === "number" && ble.event_seq !== lastBleEventSeq) {
        lastBleEventSeq = ble.event_seq;
        refreshBleLog(false);
      }
    }

    // Audio Telemetry
    ymRunning = Boolean(tick.audio_running);
    const t = tick.audio_telemetry || {};
    if (Array.isArray(t.bands) && t.bands.length === 16) {
      liveAudioBands = t.bands;
    } else if (tick.audio_running) {
      const fb = [t.bass || 0, t.mid || 0, t.high || 0];
      for (let i = 0; i < 16; i++) liveAudioBands[i] = fb[Math.min(2, Math.floor((i / 16) * 3))];
    }
    if (pageMusicEl?.classList.contains("active")) {
      $("band-solo").disabled = !tick.audio_running;
      if (!tick.audio_running && soloBand >= 0) setSolo(-1);
      $("sub-pill").classList.toggle("hit", (t.sub || 0) > 0.32);
      $("hat-pill").classList.toggle("hit", (t.hat || 0) > 0.25);
      $("ride-pill").classList.toggle("hit", (t.ride || 0) > 0.30);
      $("crash-pill").classList.toggle("hit", (t.crash || 0) > 0.36);
      if (selectedBand >= 0) {
        const color = selectedBand < 5 ? "bass" : selectedBand < 11 ? "mid" : "high";
        const palette = appState?.audio?.palettes?.[$("audio-palette-select").value];
        const tint = palette?.[color] || $("audio-c-" + color).value;
        const swatch = $("band-swatch");
        swatch.style.backgroundColor = tint;
        swatch.style.color = tint;
        swatch.style.opacity = String(Math.max(0.1, liveAudioBands[selectedBand]));
      }
      const kickVal = t.kick ?? t.beat ?? 0;
      const snareVal = t.snare ?? 0;
      const dropVal = t.drop ?? 0;
      $("kick-pill")?.classList.toggle("hit", kickVal > 0.14);
      $("snare-pill")?.classList.toggle("hit", snareVal > 0.10);
      $("drop-pill")?.classList.toggle("hit", dropVal > 0.35);
      if (t.device) setTextCached("audio-active-dev", "Источник: " + t.device);
      setTextCached("btn-toggle-audio", tick.audio_running ? "Остановить" : "Запустить");
      const aErr = $("audio-error-banner");
      if (tick.audio_error) { setTextCached("audio-error-banner", tick.audio_error); aErr.classList.remove("hidden"); }
      else aErr.classList.add("hidden");
    }

    // DXGI Ambilight Live Telemetry & Screen Mini-Canvas
    if ($("btn-toggle-ambilight")) {
      $("btn-toggle-ambilight").textContent = tick.ambilight_running ? "Выключить" : "Включить";
    }
    const at = tick.ambilight_telemetry;
    if ($("ambi-idle-label")) {
      $("ambi-idle-label").classList.toggle("hidden", Boolean(tick.ambilight_running && at && at.preview_grid?.length));
    }
    if (at) {
      if (at.backend && $("ambi-backend-badge")) $("ambi-backend-badge").textContent = at.backend;
      if ($("ambi-cap-ms")) $("ambi-cap-ms").textContent = `${at.capture_ms ?? 0} мс`;
      if (at.raw_hex && $("ambi-raw-swatch")) {
        $("ambi-raw-swatch").style.background = at.raw_hex;
        $("ambi-raw-hex").textContent = at.raw_hex.toUpperCase();
      }
      if (at.smooth_hex && $("ambi-smooth-swatch")) {
        $("ambi-smooth-swatch").style.background = at.smooth_hex;
        $("ambi-smooth-hex").textContent = at.smooth_hex.toUpperCase();
      }
      if ($("page-ambilight")?.classList.contains("active") && at.preview_grid) {
        drawAmbiPreviewGrid(at.preview_grid);
      }
    }

    // Automation Status
    const auto = tick.automation || {};
    $("btn-stop-sunrise").classList.toggle("hidden", !auto.alarm_running);
    renderSleepTimer(auto);

    // Studio 4.0 Live Telemetry (Pomodoro, Weather, CPU/GPU, Reactive, Idle, Profiles, Alice MQTT)
    const pm = tick.pomodoro;
    if (pm && $("pomo-clock")) {
      const m = Math.floor((pm.remaining_sec || 0) / 60);
      const s = (pm.remaining_sec || 0) % 60;
      $("pomo-clock").textContent = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
      const phMap = { idle: "Готов к сессии фокуса", work: "Фокус — ровный дневной свет", warning: "Финиш — осталась минута!", break: "Отдых — бирюзовый океан", done: "Сессия завершена!" };
      $("pomo-phase-label").textContent = pm.paused ? "На паузе" : (phMap[pm.phase] || "Фокус");
      $("pomo-cycle-badge").textContent = `Цикл ${pm.cycle || 1}/${pm.total_cycles || 4}`;
      $("btn-pomo-start").classList.toggle("hidden", pm.running && !pm.paused);
      $("btn-pomo-pause").classList.toggle("hidden", !pm.running || pm.paused);
      $("btn-pomo-skip").classList.toggle("hidden", !pm.running);
      $("btn-pomo-stop").classList.toggle("hidden", !pm.running);
    }

    if ($("btn-start-weather")) $("btn-start-weather").textContent = tick.weather_running ? "Работает" : "Включить";
    if (tick.weather_state) renderWeatherState(tick.weather_state);

    if ($("btn-start-pcmon")) $("btn-start-pcmon").textContent = tick.pc_monitor_running ? "Работает" : "Включить";
    const pt = tick.pc_telemetry;
    if (pt && $("pcmon-cpu-pct")) {
      $("pcmon-cpu-pct").textContent = `${Math.round(pt.cpu_pct || 0)} %`;
      $("pcmon-gpu-temp").textContent = pt.gpu_temp !== null && pt.gpu_temp !== undefined ? `${pt.gpu_temp} °C` : "— °C";
      $("pcmon-gpu-pct").textContent = pt.gpu_pct !== null && pt.gpu_pct !== undefined ? `${pt.gpu_pct} %` : "— %";
      if (pt.gpu_name && $("pcmon-gpu-name")) $("pcmon-gpu-name").textContent = pt.gpu_name;
      if ($("pcmon-needle")) $("pcmon-needle").style.left = `${Math.max(4, Math.min(96, Math.round((pt.level || 0) * 100)))}%`;
    }

    if ($("btn-start-reactive")) $("btn-start-reactive").textContent = tick.reactive_running ? "Работает" : "Включить";
    if ($("idle-status-label")) {
      $("idle-status-label").textContent = tick.idle_active ? "Сейчас в режиме ожидания (приглушено)" : "Автоматическое приглушение в простое";
    }
    const mqb = $("alice-mqtt-badge");
    if (mqb && tick.mqtt_connected !== undefined) {
      if (tick.mqtt_connected) { mqb.textContent = "MQTT подключён"; mqb.classList.add("ok"); }
    }
    if (typeof tick.alice_history_len === "number" && tick.alice_history_len !== lastAliceHistLen && $("page-device").classList.contains("active") && $("sub-auto-alice").classList.contains("active")) {
      lastAliceHistLen = tick.alice_history_len;
      Bridge.call("get_alice_config").then((cfg) => { if (cfg) renderAliceConfig(cfg); });
    }
  }

  async function loadFullStateIntoUi(st) {
    lastTickObj = null;
    renderSleepTimer(st.automation);
    appState = st;
    const [r, g, b] = hexToRgb(st.solid_hex || "#ff1e42");
    targetRgb = [r, g, b];
    smoothRgb = [r, g, b];
    updateColorInputs(r, g, b);
    positionWheelCursorFromRgb(r, g, b);

    $("brightness-slider").value = st.brightness ?? 100;
    $("brightness-val").textContent = (st.brightness ?? 100) + "%";

    const tms = st.transition_ms ?? 360;
    document.querySelectorAll("#transition-seg .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", parseInt(btn.dataset.ms, 10) === tms);
    });

    const bfps = st.settings?.ble_fps ?? st.ble?.target_fps ?? 50;
    document.querySelectorAll("#ble-fps-seg .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", parseInt(btn.dataset.fps, 10) === bfps);
    });

    renderFavorites(st.favorite_colors);
    renderScenes();
    renderQuickScenes();
    renderHotkeySlots();
    renderCircadianSvg(st.circadian_curve);

    const hwSel = $("hw-mode-select");
    hwSel.innerHTML = "";
    (st.hardware_modes || []).forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.code; opt.textContent = m.name;
      hwSel.appendChild(opt);
    });
    hwSel.value = String(st.active_hw_mode || 0x8a);
    $("hw-speed-slider").value = st.hw_speed ?? 60;
    $("hw-speed-val").textContent = (st.hw_speed ?? 60) + "%";

    if (st.calibration) {
      $("cal-gamma").value = st.calibration.gamma;
      $("cal-gamma-val").textContent = Number(st.calibration.gamma).toFixed(2);
      if ($("cal-toe")) {
        $("cal-toe").value = st.calibration.soft_toe ?? 0.055;
        $("cal-toe-val").textContent = Number(st.calibration.soft_toe ?? 0.055).toFixed(3);
      }
      $("cal-r").value = st.calibration.r_gain; $("cal-r-val").textContent = Number(st.calibration.r_gain).toFixed(2);
      $("cal-g").value = st.calibration.g_gain; $("cal-g-val").textContent = Number(st.calibration.g_gain).toFixed(2);
      $("cal-b").value = st.calibration.b_gain; $("cal-b-val").textContent = Number(st.calibration.b_gain).toFixed(2);
      $("cal-order").value = st.calibration.channel_order || "RGB";
    }

    if (st.settings) {
      $("set-autoconnect").checked = Boolean(st.settings.auto_connect);
      $("set-autoreconnect").checked = Boolean(st.settings.auto_reconnect);
      if ($("set-autobtrst")) $("set-autobtrst").checked = Boolean(st.settings.auto_bt_reset);
      if ($("set-autostart")) $("set-autostart").checked = Boolean(st.settings.autostart_windows);
      if ($("set-tray")) $("set-tray").checked = Boolean(st.settings.minimize_to_tray);
      if ($("set-autolock")) $("set-autolock").checked = Boolean(st.settings.auto_off_on_lock);
      if ($("set-wifi-remote")) $("set-wifi-remote").checked = Boolean(st.settings.wifi_remote_enabled);
      if ($("set-hotkeys")) $("set-hotkeys").checked = Boolean(st.settings.hotkeys_enabled);
    }

    if (st.wifi && $("pc-wifi-url-text")) {
      $("pc-wifi-url-text").textContent = st.wifi.enabled ? st.wifi.url : "Отключено";
      if (st.wifi.enabled) renderWifiQr(st.wifi.url);
    }

    if (st.automation) {
      $("alarm-enabled").checked = Boolean(st.automation.alarm_enabled);
      $("alarm-time").value = st.automation.alarm_time || "07:30";
      $("alarm-duration").value = String(st.automation.alarm_duration_min || 15);
      setDaysMask("alarm-days", st.automation.alarm_days_mask ?? 127);
    }

    if (st.pomodoro) {
      if ($("pomo-work")) $("pomo-work").value = st.pomodoro.work_min ?? 25;
      if ($("pomo-break")) $("pomo-break").value = st.pomodoro.break_min ?? 5;
      if ($("pomo-cycles")) $("pomo-cycles").value = st.pomodoro.total_cycles ?? 4;
    }
    if (st.weather) {
      if ($("weather-city")) $("weather-city").value = st.weather.city || "";
      renderWeatherState(st.weather.state);
    }
    if (st.pc_monitor) {
      if ($("pcmon-metric")) $("pcmon-metric").value = st.pc_monitor.metric || "gpu_temp";
      if ($("pcmon-pulse-hot")) $("pcmon-pulse-hot").checked = st.pc_monitor.pulse_hot !== false;
      if (st.pc_monitor.telemetry?.gpu_name && $("pcmon-gpu-name")) $("pcmon-gpu-name").textContent = st.pc_monitor.telemetry.gpu_name;
    }
    if (st.reactive) {
      activeReactiveStyle = st.reactive.style || "neon_wave";
      document.querySelectorAll("#reactive-style-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.rstyle === activeReactiveStyle));
      if ($("reactive-kb")) $("reactive-kb").checked = st.reactive.react_keyboard !== false;
      if ($("reactive-mouse")) $("reactive-mouse").checked = st.reactive.react_mouse !== false;
      if ($("reactive-base")) $("reactive-base").value = st.reactive.base_color || "#161038";
      if ($("reactive-accent")) $("reactive-accent").value = st.reactive.accent_color || "#00e5ff";
      if ($("reactive-sens")) { $("reactive-sens").value = st.reactive.sensitivity ?? 1.0; $("reactive-sens-val").textContent = Number(st.reactive.sensitivity ?? 1.0).toFixed(2) + "×"; }
      if ($("reactive-decay")) { $("reactive-decay").value = st.reactive.decay ?? 0.88; $("reactive-decay-val").textContent = Math.round((st.reactive.decay ?? 0.88) * 100) + "%"; }
    }
    if (st.smart) {
      if (st.smart.alerts) {
        if ($("alerts-enabled")) $("alerts-enabled").checked = Boolean(st.smart.alerts.enabled);
        const apps = st.smart.alerts.apps || {};
        document.querySelectorAll("#alert-app-list .alert-app-row").forEach((row) => {
          const cfg = apps[row.dataset.alertApp];
          if (cfg) {
            if (row.querySelector(".alert-chk")) row.querySelector(".alert-chk").checked = Boolean(cfg.enabled);
            if (row.querySelector(".alert-col")) row.querySelector(".alert-col").value = cfg.color || "#00aaff";
          }
        });
      }
      if (st.smart.idle) {
        if ($("idle-enabled")) $("idle-enabled").checked = Boolean(st.smart.idle.enabled);
        if ($("idle-minutes")) $("idle-minutes").value = String(st.smart.idle.minutes ?? 10);
        if ($("idle-dim-level")) $("idle-dim-level").value = String(st.smart.idle.dim_level ?? 15);
        if ($("idle-skip-fs")) $("idle-skip-fs").checked = st.smart.idle.skip_fullscreen !== false;
      }
      if (st.smart.profiles) {
        if ($("profiles-enabled")) $("profiles-enabled").checked = Boolean(st.smart.profiles.enabled);
        appProfilesList = Array.isArray(st.smart.profiles.rules) ? st.smart.profiles.rules : [];
        renderProfiles(st.smart.profiles.active_rule_id);
      }
    }
    if (st.alice) renderAliceConfig(st.alice);

    if (st.audio) {
      loadEqualizer(st.audio);
      $("studio-adaptive").checked = Boolean(st.audio.adaptive_percussion);
      $("studio-neural").checked = Boolean(st.audio.neural_cymbals);
      $("studio-quiet").checked = Boolean(st.audio.quiet_percussion);
      $("audio-palette-select").value = st.audio.palette_id || "new_year";
      $("custom-audio-colors").classList.toggle("hidden", st.audio.palette_id !== "custom");
      activeAudioReaction = st.audio.reaction_mode || "bass_punch";
      document.querySelectorAll("#audio-reaction-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.react === activeAudioReaction));
      updateAudioModeDesc(activeAudioReaction);
      activeAndroidAudioSrc = st.audio.source_mode || "system";
      document.querySelectorAll("#android-audio-src-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.asrc === activeAndroidAudioSrc));
      $("audio-sens").value = st.audio.sensitivity ?? 1.35; $("audio-sens-val").textContent = Number(st.audio.sensitivity ?? 1.35).toFixed(2) + "×";
      $("audio-smooth").value = st.audio.smoothing ?? 0.42; $("audio-smooth-val").textContent = Math.round((st.audio.smoothing ?? 0.42) * 100) + "%";
      $("audio-floor").value = st.audio.min_floor ?? 0.08; $("audio-floor-val").textContent = Math.round((st.audio.min_floor ?? 0.08) * 100) + "%";
      if ($("audio-delay")) {
        $("audio-delay").value = st.audio.delay_ms ?? 0;
        $("audio-delay-val").textContent = `${st.audio.delay_ms ?? 0} мс`;
      }
      $("audio-silence-ret").checked = st.audio.silence_return !== false;
      if ($("audio-use-palette")) $("audio-use-palette").checked = st.audio.use_palette_colors !== false;
      $("audio-silence-color").value = st.audio.silence_color || "#1a1438";
      $("audio-c-bass").value = st.audio.custom_bass || "#ff0026";
      $("audio-c-mid").value = st.audio.custom_mid || "#8c00ff";
      $("audio-c-high").value = st.audio.custom_high || "#00b7ff";
    }

    loadMusicStudio(st.music_studio);
    loadAmbiConfigUi(st.ambilight);
    syncAllSliders();
    await refreshMonitors();
    await refreshAudioDevices();
  }

  // ==================== OBSIDIAN PULSE ANIMATED LAUNCH SPLASH ====================
  const bootStartTs = performance.now();
  const BOOT_MIN_MS = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ? 120 : 1220;
  let bootDismissed = false;

  function setBootStatus(text, pct) {
    const st = $("splash-status");
    const bar = $("splash-progress-bar");
    if (st && text) st.textContent = text;
    if (bar && typeof pct === "number") bar.style.width = `${Math.max(8, Math.min(100, pct))}%`;
  }

  function dismissBootSplash(immediate = false) {
    if (bootDismissed) return;
    const elapsed = performance.now() - bootStartTs;
    const waitMs = immediate ? 0 : Math.max(0, BOOT_MIN_MS - elapsed);
    bootDismissed = true;
    setTimeout(() => {
      setBootStatus("Студия готова", 100);
      document.body.classList.remove("app-booting");
      document.body.classList.add("app-ready");
      const sp = $("boot-splash");
      if (sp) {
        sp.classList.add("is-leaving");
        setTimeout(() => sp.classList.add("is-gone"), 520);
      }
    }, waitMs);
  }

  $("boot-splash")?.addEventListener("click", () => dismissBootSplash(true));
  window.addEventListener("keydown", () => { if (!bootDismissed) dismissBootSplash(true); }, { once: true });
  setTimeout(() => setBootStatus("Загрузка палитры и сцен...", 48), 260);
  // Hard failsafe so splash can never hang even in standalone static preview
  setTimeout(() => dismissBootSplash(false), 2600);

  // ==================== INSTANT ZERO-FOUC BOOT ====================
  drawColorWheel();
  positionWheelCursorFromRgb(255, 30, 66);
  renderHarmonies(255, 30, 66);
  buildSpectrumBars();
  renderEditorSteps();
  renderEditorPalette();
  renderCircadianSvg(null);
  syncPlatformClasses();
  initSliderResets();
  syncAllSliders();
  requestAnimationFrame(visualFrame);

  async function initWindowsUpdates() {
    const api = window.pywebview?.api;
    if (!api?.check_for_updates || isAndroid) return;
    const panel = $("windows-updates");
    const check = $("update-check");
    const install = $("update-install");
    const notice = $("update-notice");
    const status = $("update-status");
    const progress = $("update-progress");
    let release = null;
    panel.classList.remove("hidden");
    notice.onclick = () => {
      switchTab("device");
      document.querySelector('.subtab-btn[data-sub="sys"]').click();
      panel.scrollIntoView({ block: "nearest" });
      (install.classList.contains("hidden") ? check : install).focus();
    };

    function showStatus(message, error = false) {
      status.textContent = message;
      status.classList.toggle("error", error);
    }

    async function checkRelease() {
      check.disabled = true;
      notice.classList.add("hidden");
      $("update-details").classList.add("hidden");
      showStatus("Проверяем GitHub Releases…");
      try {
        const result = await api.check_for_updates();
        if (result.error) return showStatus(result.error, true);
        release = result.release;
        if (!release) return showStatus("Установлена последняя версия.");
        const size = (release.size / 1048576).toFixed(1);
        showStatus(`Доступна версия ${release.version} · ${size} МБ` +
          (result.portable ? "" : ". Для установки запустите leeeed.exe."));
        $("update-notes").textContent = release.notes;
        $("update-details").classList.remove("hidden");
        install.classList.toggle("hidden", !result.portable);
        notice.textContent = `Обновить до ${release.version}`;
        notice.classList.remove("hidden");
      } catch {
        showStatus("Не удалось проверить обновления. Повторите позже.", true);
      } finally {
        check.disabled = false;
      }
    }

    check.onclick = checkRelease;
    install.onclick = async () => {
      check.disabled = install.disabled = true;
      progress.value = 0;
      progress.classList.remove("hidden");
      showStatus("Загружаем обновление…");
      let active = true;
      async function refreshProgress() {
        try {
          const value = await api.update_progress();
          if (!active) return;
          progress.value = value;
          showStatus(value < 100 ? `Загрузка · ${value}%` : "Проверяем подпись и готовим перезапуск…");
          setTimeout(refreshProgress, 300);
        } catch { /* The bridge closes on restart. */ }
      }
      setTimeout(refreshProgress, 300);
      try {
        const result = await api.install_update(release.version);
        if (result.error) showStatus(result.error, true);
      } catch {
        showStatus("Установка прервалась. Попробуйте ещё раз.", true);
      } finally {
        active = false;
        progress.classList.add("hidden");
        check.disabled = install.disabled = false;
      }
    };
    const message = await api.confirm_startup();
    if (message) showToast(message);
    await checkRelease();
  }

  // Race-proof initialization: NEVER locks out pywebviewready if early tick saw bridge not yet injected!
  let initInFlight = false;
  let initLoaded = false;
  let pollStarted = false;

  async function initApp() {
    if (initLoaded || initInFlight) return;
    initInFlight = true;
    try {
      syncPlatformClasses();
      if ($("wifi-pc-url") && wifiRemoteUrl) $("wifi-pc-url").value = wifiRemoteUrl;

      let st = await Bridge.call("get_full_state");
      if (!st && isAndroid && useWifiRemote) {
        useWifiRemote = false;
        localStorage.setItem("leeeed_use_wifi", "0");
        syncPlatformClasses();
        st = await Bridge.call("get_full_state");
        showToast("ПК недоступен в Wi-Fi — переключено на Bluetooth");
      }
      if (!st) return; // Bridge not injected yet — allow pywebviewready / retry timer to run cleanly!

      if (st.version) {
        document.querySelector(".splash-ver").textContent = "v" + st.version;
        $("installed-version").textContent = "v" + st.version;
      }
      setBootStatus("Синхронизация контроллера...", 82);
      await loadFullStateIntoUi(st);
      initLoaded = true;
      setBootStatus("Студия готова", 100);
      dismissBootSplash(false);

      if (!pollStarted) {
        pollStarted = true;
        let pollTimer = null;
        let pollInFlight = false;
        let receivedFirstTick = false;
        const nextPollDelay = () => {
          const dynamic = liveMode === "audio" || liveMode === "scene" || liveMode === "ambilight" || liveMode === "weather" || liveMode === "reactive";
          if (liveMode === "audio" && pageMusicEl?.classList.contains("active")) {
            return isBrowserRemote() || useWifiRemote ? 70 : 33;
          }
          if (isAndroid) {
            if (useWifiRemote) return dynamic ? 150 : 320;
            return dynamic ? 105 : 240;
          }
          return dynamic ? 70 : 120;
        };
        const runPollStep = async () => {
          pollTimer = null;
          if (document.hidden) return;
          const wifiSource = useWifiRemote ? wifiRemoteUrl : "";
          pollInFlight = true;
          try {
            const tick = await Bridge.call("get_live_tick");
            if (tick && wifiSource === (useWifiRemote ? wifiRemoteUrl : "")) {
              applyLiveTick(tick);
              if (!receivedFirstTick) {
                receivedFirstTick = true;
                initWindowsUpdates().catch(err => console.warn("Windows update service:", err));
              }
            }
          } catch {
            // A transient bridge failure is retried on the next poll.
          } finally {
            pollInFlight = false;
            schedulePoll(nextPollDelay());
          }
        };
        const schedulePoll = (delay) => {
          if (!document.hidden && pollTimer === null && !pollInFlight) {
            pollTimer = setTimeout(runPollStep, delay);
          }
        };
        schedulePoll(0);
        document.addEventListener("visibilitychange", () => schedulePoll(40));
      }
    } catch (err) {
      console.warn("initApp retry:", err);
    } finally {
      initInFlight = false;
    }
  }

  window.__onAndroidScanResult = (jsonStr) => {
    try { renderDeviceList(typeof jsonStr === "string" ? JSON.parse(jsonStr) : jsonStr); } catch {}
    const btn = $("btn-scan");
    btn.disabled = false; btn.textContent = "Поиск лент";
  };
  window.__onAndroidConnectResult = (ok, msg) => showToast(msg || (ok ? "Подключено!" : "Ошибка подключения"));
  window.__onAndroidToast = (msg) => showToast(msg);

  if (window.LuminaNative) {
    window.addEventListener("DOMContentLoaded", initApp);
  } else {
    window.addEventListener("pywebviewready", initApp);
    // Keep retrying cleanly every 250ms until pywebviewready or HTTP bridge returns full state
    const bootRetry = setInterval(() => {
      if (initLoaded) { clearInterval(bootRetry); return; }
      initApp();
    }, 250);
  }

  // Optional URL hash deep-link (e.g. #tab=scenes or #tab=device&sub=sys)
  function applyHashNav() {
    if (!location.hash) return;
    const p = new URLSearchParams(location.hash.replace(/^#/, ""));
    const sub = p.get("sub");
    const btn = Array.from(document.querySelectorAll(".subtab-bar .subtab-btn"))
      .find((button) => button.dataset.sub === sub);
    if (selectSubtab(btn)) {
      switchTab(btn.closest(".page").id.slice("page-".length));
    } else {
      const tab = p.get("tab");
      if (tab && $("page-" + tab)) switchTab(tab);
    }
  }
  applyHashNav();
  window.addEventListener("hashchange", applyHashNav);
})();
