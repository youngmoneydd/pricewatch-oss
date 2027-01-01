/* Price Watch — мини-приложение в Telegram: мои брони, история цены, не следить / удалить.
   Без сборки: React (vendor/) и обычный JS. Данные — из /api (app/webapp.py), вход — подписью Telegram. */
(function () {
  "use strict";
  var h = React.createElement, useState = React.useState, useEffect = React.useEffect, useRef = React.useRef;
  var DEMO = /[?&]demo\b/.test(location.search);

  /* ---------- Telegram: официальный скрипт, а если он не загрузился — прямой протокол событий
     (https://core.telegram.org/api/web-events) */
  var TG = (function () {
    var hp = new URLSearchParams((location.hash || "").slice(1));
    var handlers = {}, mode = "none", wa = null, mainCb = null, backCb = null;
    function dispatch(type, data) { var f = handlers[type]; if (f) f(data || {}); }
    function post(type, data) {
      try {
        if (window.TelegramWebviewProxy) return window.TelegramWebviewProxy.postEvent(type, JSON.stringify(data || {}));
        if (window.external && "notify" in window.external) return window.external.notify(JSON.stringify({ eventType: type, eventData: data || {} }));
        if (window.parent !== window) window.parent.postMessage(JSON.stringify({ eventType: type, eventData: data || {} }), "*");
      } catch (e) { /* не в Telegram */ }
    }
    function start() {
      wa = window.Telegram && window.Telegram.WebApp;
      if (wa && wa.initData) { mode = "sdk"; return; }
      if (hp.get("tgWebAppData")) {
        mode = "bridge";
        window.Telegram = window.Telegram || {};
        window.Telegram.WebView = { receiveEvent: dispatch };
        window.addEventListener("message", function (e) {
          try { var d = JSON.parse(e.data); if (d && d.eventType) dispatch(d.eventType, d.eventData); } catch (x) { /* чужое сообщение */ }
        });
      }
    }
    function themeParams() {
      if (mode === "sdk") return wa.themeParams || {};
      try { return JSON.parse(hp.get("tgWebAppThemeParams") || "{}"); } catch (e) { return {}; }
    }
    function lum(hex) {
      var m = /^#?([0-9a-f]{6})$/i.exec(hex || ""); if (!m) return 1;
      var n = parseInt(m[1], 16); return (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
    }
    return {
      start: start,
      get mode() { return mode; },
      initData: function () { return mode === "sdk" ? wa.initData : (hp.get("tgWebAppData") || ""); },
      scheme: function () {
        if (mode === "sdk") return wa.colorScheme;
        if (mode === "bridge") return lum(themeParams().bg_color) < 0.5 ? "dark" : "light";
        return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
      },
      theme: themeParams,
      ready: function () {
        if (mode === "sdk") { wa.ready(); wa.expand(); try { wa.setHeaderColor("secondary_bg_color"); } catch (e) { /* старый клиент */ } }
        else if (mode === "bridge") { post("web_app_ready"); post("web_app_expand"); }
      },
      onTheme: function (fn) {
        if (mode === "sdk") wa.onEvent("themeChanged", fn);
        else handlers.theme_changed = function () { fn(); };
      },
      mainButton: function (cfg, cb) {
        if (mode === "sdk") {
          if (mainCb) wa.MainButton.offClick(mainCb);
          mainCb = cb || null;
          if (!cfg) return wa.MainButton.hide();
          wa.MainButton.setParams({ text: cfg.text, color: cfg.color, text_color: cfg.textColor, is_active: cfg.active !== false, is_visible: true });
          if (cb) wa.MainButton.onClick(cb);
        } else if (mode === "bridge") {
          handlers.main_button_pressed = cb || null;
          post("web_app_setup_main_button", cfg ? { is_visible: true, is_active: cfg.active !== false, text: cfg.text, color: cfg.color, text_color: cfg.textColor } : { is_visible: false });
        }
      },
      backButton: function (cb) {
        if (mode === "sdk") {
          if (backCb) wa.BackButton.offClick(backCb);
          backCb = cb || null;
          if (cb) { wa.BackButton.onClick(cb); wa.BackButton.show(); } else wa.BackButton.hide();
        } else if (mode === "bridge") {
          handlers.back_button_pressed = cb || null;
          post("web_app_setup_back_button", { is_visible: !!cb });
        }
      },
      haptic: function (type) {
        if (mode === "sdk" && wa.HapticFeedback) wa.HapticFeedback.notificationOccurred(type);
        else if (mode === "bridge") post("web_app_trigger_haptic_feedback", { type: "notification", notification_type: type });
      },
      openLink: function (url) {
        if (mode === "sdk") wa.openLink(url);
        else if (mode === "bridge") post("web_app_open_link", { url: url });
        else window.open(url, "_blank", "noopener");
      },
      openTelegramLink: function (url) {
        if (mode === "sdk" && wa.openTelegramLink) wa.openTelegramLink(url);
        else if (mode === "bridge") post("web_app_open_tg_link", { path_full: url.replace(/^https:\/\/t\.me/, "") });
        else window.open(url, "_blank", "noopener");
      },
      close: function () { if (mode === "sdk") wa.close(); else if (mode === "bridge") post("web_app_close"); }
    };
  })();

  /* Внутри Telegram фон и текст — из темы пользователя, фирменные цвета — свои */
  function applyTheme() {
    var root = document.documentElement, p = TG.theme(), hex = /^#[0-9a-f]{6}$/i;
    root.setAttribute("data-theme", TG.scheme() === "dark" ? "dark" : "light");
    var map = { "--surface": p.secondary_bg_color, "--surface-raised": p.section_bg_color || p.bg_color, "--ink": p.text_color, "--ink-muted": p.hint_color };
    Object.keys(map).forEach(function (k) { if (hex.test(map[k] || "")) root.style.setProperty(k, map[k]); else root.style.removeProperty(k); });
  }
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  /* ---------- формат */
  var SYM = { RUB: "₽", EUR: "€", USD: "$", GBP: "£", PLN: "zł", AZN: "₼", TRY: "₺", KZT: "₸", GEL: "₾", THB: "฿", CNY: "¥", AED: "AED" };
  var MON = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
  function money(v, cur) {
    var n = Math.round(Math.abs(v)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
    return (v < 0 ? "−" : "") + n + " " + (SYM[cur || "RUB"] || cur);
  }
  function plural(n, a, b, c) { var m = n % 10, k = n % 100; return m === 1 && k !== 11 ? a : (m >= 2 && m <= 4 && (k < 12 || k > 14) ? b : c); }
  function cx() { return Array.prototype.filter.call(arguments, Boolean).join(" "); }
  function dmy(iso) { return iso ? iso.slice(8, 10) + "." + iso.slice(5, 7) : "—"; }
  function dayMon(iso) { return iso ? +iso.slice(8, 10) + " " + MON[+iso.slice(5, 7) - 1] : ""; }
  function dates(b) { return dmy(b.checkin) + " – " + dmy(b.checkout) + (b.nights ? " · " + b.nights + " " + plural(b.nights, "ночь", "ночи", "ночей") : ""); }
  function when(iso) {
    if (!iso) return "не проверялась";
    var d = new Date(iso.replace(" ", "T")), t = new Date(), y = new Date(Date.now() - 864e5);
    var hm = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
    if (d.toDateString() === t.toDateString()) return "сегодня, " + hm;
    if (d.toDateString() === y.toDateString()) return "вчера, " + hm;
    return d.getDate() + " " + MON[d.getMonth()] + ", " + hm;
  }
  var isOff = function (b) { return b.status === "paused" || b.status === "expired"; };
  var STATUS = { tracking: "Слежу", dropped: "Подешевело", soon: "Отмена скоро", paused: "Не слежу", expired: "Отмена закончилась" };

  /* ---------- API */
  function api(path, body) {
    return fetch(path, {
      method: body ? "POST" : "GET",
      headers: Object.assign({ "X-Telegram-Init-Data": TG.initData() }, body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined, keepalive: !!body
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.error || "Сервер не ответил"); return j; });
    });
  }
  var SAMPLE = [
    { id: 1, hotel: "Демо-отель «Горы»", city: "Сочи", address: "Условная улица, 1", room: "Стандарт с видом на горы", meal: "без питания", guests: 2, platform: "Островок", site: "ostrovok.ru", link: "https://ostrovok.ru/",
      checkin: "2026-12-30", checkout: "2027-01-03", nights: 4, paid: 148300, now: 139900, currency: "RUB", status: "dropped", cancelUntil: "2026-12-25", daysLeft: 20, totalDays: 40,
      history: [148300, 148300, 147100, 149800, 146200, 144900, 145500, 141300, 139900], lastCheck: new Date().toISOString() },
    { id: 2, hotel: "Demo Hotel East", city: "Шэньчжэнь", address: "Example Street 2", room: "Двухместный, 2 кровати", meal: "завтрак", guests: 2, platform: "Booking", site: "booking.com",
      checkin: "2026-12-18", checkout: "2026-12-20", nights: 2, paid: 328, now: 328, currency: "EUR", status: "soon", cancelUntil: "2026-12-07", daysLeft: 2, totalDays: 30, history: [328, 331, 328], lastCheck: null },
    { id: 3, hotel: "Демо-отель «Север»", city: "Мурманск", address: "Условная улица, 3", room: "Стандарт", meal: "завтрак", guests: 1, platform: "Островок", site: "ostrovok.ru",
      checkin: "2026-12-02", checkout: "2026-12-04", nights: 2, paid: 7200, now: 6900, currency: "RUB", status: "expired", cancelUntil: "2026-11-28", daysLeft: -7, totalDays: 30, history: [7200, 6900], lastCheck: null }
  ];

  /* ---------- части интерфейса (дизайн-система Price Watch) */
  function Chip(p) { return h("span", { className: "chip chip-" + p.status }, STATUS[p.status]); }
  function Price(p) {
    var b = p.b;
    if (isOff(b) || b.now == null) return h("div", { className: "price" }, h("span", { className: "price-now" }, money(b.paid, b.currency)),
      h("span", { className: "price-note" }, !isOff(b) ? "ещё не проверял" : "оплачено"));
    var d = b.now - b.paid;
    if (d < 0) return h("div", { className: "price" }, h("span", { className: "price-now" }, money(b.now, b.currency)), h("s", { className: "price-was" }, money(b.paid, b.currency)), h("span", { className: "tag" }, money(d, b.currency)));
    return h("div", { className: "price" }, h("span", { className: "price-now" }, money(b.now, b.currency)),
      h("span", { className: "price-note" }, d === 0 ? "как при бронировании" : "+" + money(d, b.currency) + " к оплаченному"));
  }
  function Meter(p) {
    var b = p.b; if (isOff(b) || b.daysLeft == null) return null;
    var left = Math.max(0, b.daysLeft), soon = left <= 3, pct = Math.max(4, Math.round(left / b.totalDays * 100));
    var label = left === 0 ? "Бесплатная отмена — последний день" : "Бесплатная отмена до " + dayMon(b.cancelUntil) + " · " + left + " " + plural(left, "день", "дня", "дней");
    return h("div", { className: cx("meter", soon && "soon") }, h("div", { className: "meter-label" }, label),
      h("div", { className: "meter-track", role: "meter", "aria-valuemin": 0, "aria-valuemax": b.totalDays, "aria-valuenow": left, "aria-label": label },
        h("div", { className: "meter-fill", style: { width: pct + "%" } })));
  }
  function Card(p) {
    var b = p.b;
    var main = h("div", { className: "card-main" },
      h("div", { className: "card-head" }, h("span", { className: "card-hotel" }, b.hotel || "Отель"), h(Chip, { status: b.status })),
      h("div", { className: "card-meta" }, h("span", { className: "data" }, dates(b)), b.city ? h("span", null, b.city) : null),
      h(Price, { b: b }), h(Meter, { b: b }));
    if (p.selectable) return h("label", { className: cx("card", isOff(b) && "off", p.selected && "selected") },
      h("input", { type: "checkbox", className: "check", checked: !!p.selected, onChange: function () { p.onToggle(b.id); }, "aria-label": "Выбрать " + b.hotel }), main);
    return h("button", { type: "button", className: cx("card", isOff(b) && "off"), onClick: function () { p.onOpen(b.id); } }, main);
  }
  function Tabs(p) {
    return h("div", { className: "tabs", role: "tablist" }, p.tabs.map(function (t) {
      return h("button", { key: t.id, type: "button", role: "tab", className: "tab", "aria-selected": p.value === t.id, onClick: function () { p.onChange(t.id); } }, t.label, h("span", { className: "tab-count" }, t.count));
    }));
  }
  function Empty(p) {
    return h("div", { className: "empty" }, h("div", { className: "empty-mark", "aria-hidden": true }, h("span"), h("span"), h("span")),
      h("b", null, p.title), p.text ? h("p", { className: "caption", style: { margin: 0, maxWidth: "32ch" } }, p.text) : null, p.action || null);
  }
  function Chart(p) {
    var b = p.b, pts = b.history || [];
    if (pts.length < 2) return h("p", { className: "caption", style: { margin: 0 } }, pts.length ? "Пока одна проверка — график появится после следующей." : "Проверок ещё не было.");
    var W = 320, H = 120, L = 6, R = 6, T = 14, B = 22;
    var all = pts.concat([b.paid]), lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), pad = (hi - lo) * 0.15 || hi * 0.02;
    lo -= pad; hi += pad;
    var x = function (i) { return L + i * (W - L - R) / (pts.length - 1); };
    var y = function (v) { return T + (hi - v) / (hi - lo) * (H - T - B); };
    var line = pts.map(function (v, i) { return (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); }).join(" ");
    var area = line + " L" + x(pts.length - 1).toFixed(1) + " " + (H - B) + " L" + x(0) + " " + (H - B) + " Z";
    var last = pts[pts.length - 1];
    return h("div", { className: "chart" }, h("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Цена по проверкам: от " + money(pts[0], b.currency) + " до " + money(last, b.currency) },
      h("defs", null, h("linearGradient", { id: "g" + b.id, x1: 0, x2: 0, y1: 0, y2: 1 }, h("stop", { offset: "0%", stopColor: "var(--brand)", stopOpacity: 0.22 }), h("stop", { offset: "100%", stopColor: "var(--brand)", stopOpacity: 0 }))),
      h("line", { x1: L, x2: W - R, y1: H - B, y2: H - B, stroke: "var(--line)", strokeWidth: 1 }),
      h("line", { x1: L, x2: W - R, y1: y(b.paid), y2: y(b.paid), stroke: "var(--ink-muted)", strokeWidth: 1, strokeDasharray: "3 4" }),
      h("text", { x: W - R, y: y(b.paid) - 5, textAnchor: "end" }, "оплачено " + money(b.paid, b.currency)),
      h("path", { d: area, fill: "url(#g" + b.id + ")" }),
      h("path", { d: line, fill: "none", stroke: "var(--brand)", strokeWidth: 2, strokeLinejoin: "round", strokeLinecap: "round" }),
      h("circle", { cx: x(pts.length - 1), cy: y(last), r: 5, fill: last < b.paid ? "var(--tag)" : "var(--brand)", stroke: "var(--surface-raised)", strokeWidth: 2 }),
      h("text", { x: L, y: H - 6 }, pts.length + " " + plural(pts.length, "проверка", "проверки", "проверок")),
      h("text", { x: W - R, y: H - 6, textAnchor: "end" }, "последняя")));
  }
  function Facts(p) {
    var b = p.b, rows = [["Даты", dates(b), true], ["Номер", b.room], ["Питание", b.meal], ["Гостей", b.guests], ["Адрес", [b.city, b.address].filter(Boolean).join(", ")], ["Где", [b.platform, b.site].filter(Boolean).join(" · ")]];
    return h("dl", { className: "facts" }, rows.filter(function (r) { return r[1]; }).map(function (r) {
      return [h("dt", { key: r[0] + "t" }, r[0]), h("dd", { key: r[0] + "d", className: r[2] ? "data" : null }, r[1])];
    }));
  }
  function DeleteSheet(p) {
    var n = p.ids.length, live = p.live;
    return h("div", { className: "sheet-wrap" }, h("div", { className: "sheet-scrim", onClick: p.onCancel }),
      h("div", { className: "sheet", role: "dialog", "aria-modal": true, "aria-label": "Удаление" },
        h("div", { className: "sheet-grip" }),
        h("h2", { className: "title" }, n === 1 ? "Удалить бронь?" : "Удалить " + n + " " + plural(n, "бронь", "брони", "броней") + "?"),
        h("p", { className: "muted" }, n === 1 ? "Она пропадёт из списка, бот перестанет её проверять." : "Они пропадут из списка, бот перестанет их проверять."),
        live.length ? h("p", { className: "sheet-warning" }, "Бот ещё следит за " + live.map(function (b) { return b.hotel; }).join(", ") + ". Цена может упасть до конца бесплатной отмены.") : null,
        h("div", { className: "sheet-actions" },
          h("button", { type: "button", className: "btn btn-danger btn-block", onClick: p.onConfirm }, n === 1 ? "Удалить" : "Удалить " + n),
          h("button", { type: "button", className: "btn btn-ghost btn-block", onClick: p.onCancel }, "Отмена"))));
  }
  function Invite(p) {
    var a = p.account; if (!a || !a.quota) return null;
    var q = a.quota;
    return h("div", { className: "invite" },
      q.unlimited ? null : h("div", { className: "invite-quota" },
        h("b", null, q.left), h("span", null, " из " + q.total + " бесплатных отслеживаний осталось")),
      h("div", { className: "invite-row" },
        h("span", { className: "caption" }, "Друг поставит бронь на слежение — вам +" + a.bonus + "."),
        h("button", { type: "button", className: "btn btn-secondary btn-sm", onClick: function () { TG.openTelegramLink(a.share); } }, "Пригласить друга")));
  }
  function Toast(p) {
    var t = p.toast; if (!t) return null;
    return h("div", { className: "toast", role: "status", key: t.id }, h("span", { className: "toast-text" }, t.text),
      t.undo ? h("button", { type: "button", className: "toast-undo", onClick: t.undo }, "Вернуть") : null,
      t.undo ? h("span", { className: "toast-timer" }) : null);
  }

  /* ---------- приложение */
  function App() {
    var bs = useState(null), bookings = bs[0], setBookings = bs[1];
    var ac = useState(null), account = ac[0], setAccount = ac[1];
    var er = useState(null), error = er[0], setError = er[1];
    var st = useState([{ name: "list" }]), stack = st[0], setStack = st[1];
    var tb = useState("all"), tab = tb[0], setTab = tb[1];
    var sl = useState(false), selecting = sl[0], setSelecting = sl[1];
    var pk = useState([]), picked = pk[0], setPicked = pk[1];
    var sh = useState(null), sheet = sh[0], setSheet = sh[1];
    var ts = useState(null), toast = ts[0], setToast = ts[1];
    var pd = useState([]), pending = pd[0], setPending = pd[1];
    var timers = useRef({}), pendingRef = useRef([]);
    pendingRef.current = pending;

    function load() {
      setError(null);
      if (DEMO && TG.mode === "none") { setAccount({ quota: { total: 3, used: 1, left: 2, unlimited: false }, bonus: 3, share: "https://t.me/share/url?url=demo" }); return setBookings(SAMPLE); }
      api("/api/bookings").then(function (j) { setAccount(j); setBookings(j.bookings || []); }).catch(function (e) { setError(e.message); });
    }
    useEffect(load, []);
    // приложение закрыли, пока шёл отсчёт «Вернуть», — удаление всё равно отправляется
    useEffect(function () {
      function flush() { if (pendingRef.current.length && !DEMO) api("/api/delete", { ids: pendingRef.current }); }
      window.addEventListener("pagehide", flush);
      return function () { window.removeEventListener("pagehide", flush); };
    }, []);

    function show(text, undo) {
      clearTimeout(timers.current.toast);
      var id = Date.now();
      setToast({ id: id, text: text, undo: undo });
      timers.current.toast = setTimeout(function () { setToast(function (c) { return c && c.id === id ? null : c; }); }, undo ? 5000 : 2800);
    }
    function remove(ids) {
      setPending(function (p) { return p.concat(ids); });
      TG.haptic("success");
      var key = ids.join(",");
      var commit = function () {
        delete timers.current[key];
        var done = DEMO && TG.mode === "none" ? Promise.resolve() : api("/api/delete", { ids: ids });
        done.then(function () {
          setBookings(function (l) { return l.filter(function (b) { return ids.indexOf(b.id) < 0; }); });
          setPending(function (p) { return p.filter(function (i) { return ids.indexOf(i) < 0; }); });
        }).catch(function () {
          setPending(function (p) { return p.filter(function (i) { return ids.indexOf(i) < 0; }); });
          show("Не удалось удалить: нет связи. Попробуйте ещё раз");
        });
      };
      timers.current[key] = setTimeout(commit, 5000);
      show("Удалено " + ids.length + " " + plural(ids.length, "бронь", "брони", "броней"), function () {
        clearTimeout(timers.current[key]); delete timers.current[key];
        setPending(function (p) { return p.filter(function (i) { return ids.indexOf(i) < 0; }); });
        setToast(null);
      });
    }
    function ask(ids, after) {
      var live = (bookings || []).filter(function (b) { return ids.indexOf(b.id) >= 0 && !isOff(b); });
      if (ids.length === 1 && !live.length) { remove(ids); if (after) after(); return; }
      TG.haptic("warning");
      setSheet({ ids: ids, live: live, after: after });
    }
    function setTracking(b, tracking) {
      var upd = function (nb) { setBookings(function (l) { return l.map(function (x) { return x.id === b.id ? nb : x; }); }); };
      var done = DEMO && TG.mode === "none" ? Promise.resolve({ booking: Object.assign({}, b, { status: tracking ? "tracking" : "paused" }) }) : api("/api/status", { id: b.id, tracking: tracking });
      done.then(function (j) { upd(j.booking); show(tracking ? "Снова слежу за ценой" : "Больше не слежу за этой бронью"); })
        .catch(function (e) { show(e.message); });
    }

    var list = (bookings || []).filter(function (b) { return pending.indexOf(b.id) < 0; });
    var top = stack[stack.length - 1];
    var go = function (s) { setStack(stack.concat([s])); window.scrollTo(0, 0); };
    var back = function () { if (sheet) return setSheet(null); if (selecting) { setSelecting(false); setPicked([]); return; } setStack(stack.slice(0, -1)); };
    var current = top.name === "booking" ? list.filter(function (b) { return b.id === top.id; })[0] : null;
    useEffect(function () { if (top.name === "booking" && bookings && !current) setStack([{ name: "list" }]); });

    var main = null, body;
    if (error) {
      body = h("div", { className: "screen" }, h(Empty, { title: TG.mode === "none" ? "Откройте Price Watch в Telegram" : "Не получилось загрузить брони",
        text: TG.mode === "none" ? "Приложение работает внутри Telegram: откройте бота и нажмите «Мои брони»." : error,
        action: TG.mode === "none" ? h("span", {}, "Откройте мини-приложение из своего Telegram-бота") : h("button", { type: "button", className: "btn btn-primary", onClick: load }, "Повторить") }));
    } else if (!bookings) {
      body = h("div", { className: "screen", "aria-busy": true }, h("h1", { className: "title" }, "Мои брони"), h("div", { className: "skeleton" }), h("div", { className: "skeleton" }), h("div", { className: "skeleton" }));
    } else if (top.name === "list") {
      var inactive = list.filter(isOff), dropped = list.filter(function (b) { return b.status === "dropped"; });
      var shown = list.filter(function (b) { return tab === "all" || (tab === "off" ? isOff(b) : !isOff(b)); });
      body = h("div", { className: "screen", key: "list" },
        h("div", { className: "row-between" }, h("h1", { className: "title" }, "Мои брони"),
          list.length ? h("button", { type: "button", className: "btn btn-ghost btn-sm", onClick: function () { setSelecting(!selecting); setPicked([]); } }, selecting ? "Готово" : "Выбрать") : null),
        dropped.length && !selecting ? h("button", { type: "button", className: "drop-banner", onClick: function () { go({ name: "booking", id: dropped[0].id }); } },
          h("div", null, h("span", null, dropped.length > 1 ? "Подешевело броней: " + dropped.length + ". Больше всего — " + dropped[0].hotel : dropped[0].hotel + " подешевел"),
            h("b", null, money(dropped[0].now - dropped[0].paid, dropped[0].currency))), h("i", null, "Открыть")) : null,
        list.length ? h(Tabs, { value: tab, onChange: function (t) { setTab(t); setPicked([]); }, tabs: [{ id: "all", label: "Все", count: list.length }, { id: "on", label: "Слежу", count: list.length - inactive.length }, { id: "off", label: "Не слежу", count: inactive.length }] }) : null,
        tab === "off" && inactive.length && !selecting ? h("div", { className: "row-between" }, h("span", { className: "caption" }, "Бот за ними больше не следит"),
          h("button", { type: "button", className: "btn btn-secondary btn-sm", onClick: function () { ask(inactive.map(function (b) { return b.id; })); } }, "Удалить все " + inactive.length)) : null,
        shown.length ? shown.map(function (b) {
          return h(Card, { key: b.id, b: b, selectable: selecting, selected: picked.indexOf(b.id) >= 0,
            onToggle: function (id) { setPicked(picked.indexOf(id) >= 0 ? picked.filter(function (x) { return x !== id; }) : picked.concat([id])); },
            onOpen: function (id) { go({ name: "booking", id: id }); } });
        }) : h(Empty, tab === "off" && list.length ? { title: "Неактивных броней нет", text: "Здесь будут брони, за которыми бот больше не следит." }
          : { title: "Броней пока нет", text: "Перешлите боту подтверждение брони: письмо, PDF или скриншот." }),
        !selecting ? h(Invite, { account: account }) : null);
      main = selecting ? { text: picked.length ? "Удалить " + picked.length : "Выберите брони", color: css("--danger"), textColor: css("--on-danger"), active: !!picked.length,
        onClick: function () { if (picked.length) ask(picked, function () { setSelecting(false); setPicked([]); }); } }
        : { text: "Добавить бронь", color: css("--brand"), textColor: css("--on-brand"), onClick: function () { go({ name: "add" }); } };
    } else if (top.name === "booking" && current) {
      var b = current, off = isOff(b), saving = b.now != null && b.now < b.paid && !off;
      body = h("div", { className: "screen", key: "b" + b.id },
        h("div", { style: { display: "grid", gap: "6px" } }, h("div", null, h(Chip, { status: b.status })), h("h1", { className: "title" }, b.hotel),
          h("span", { className: "caption" }, [b.room, b.city].filter(Boolean).join(" · "))),
        h("div", { className: "panel" }, h(Price, { b: b }), h(Meter, { b: b }),
          saving ? h("p", { className: "caption", style: { margin: 0 } }, "Забронируйте заново по новой цене с бесплатной отменой, потом отмените старую бронь.") : null),
        h("div", { className: "panel" }, h("div", { className: "panel-head" }, h("h3", null, "Цена по проверкам"), b.site ? h("span", { className: "caption" }, b.site) : null),
          h(Chart, { b: b }), h("span", { className: "caption" }, "Последняя проверка: " + when(b.lastCheck))),
        h("div", { className: "panel" }, h(Facts, { b: b })),
        h("div", { className: "list-actions" },
          b.link ? h("button", { type: "button", onClick: function () { TG.openLink(b.link); } }, "Открыть страницу отеля", h("span", { className: "muted" }, "›")) : null,
          b.status !== "expired" ? h("button", { type: "button", onClick: function () { setTracking(b, off); } }, off ? "Следить снова" : "Не следить", h("span", { className: "muted" }, "›")) : null,
          h("button", { type: "button", className: "danger", onClick: function () { ask([b.id], function () { setStack([{ name: "list" }]); }); } }, "Удалить бронь")),
        h("p", { className: "caption", style: { margin: 0 } }, "Поправить данные брони можно в чате: /list → бронь → «Изменить»."));
      main = saving && b.link ? { text: "Перебронировать за " + money(b.now, b.currency), color: css("--brand"), textColor: css("--on-brand"), onClick: function () { TG.openLink(b.link); } } : null;
    } else if (top.name === "add") {
      body = h("div", { className: "screen", key: "add" },
        h("h1", { className: "title" }, "Добавить бронь"),
        h("p", { className: "muted", style: { margin: 0 } }, "Брони добавляются в чате с ботом — так быстрее всего."),
        h("ol", { className: "steps" },
          h("li", null, h("span", null, "Перешлите боту письмо с подтверждением, PDF или скриншот брони.")),
          h("li", null, h("span", null, "Проверьте карточку, которую пришлёт бот, и нажмите «Следить за ценой».")),
          h("li", null, h("span", null, "Бронь появится здесь. Бот проверяет цену раз в сутки, пока действует бесплатная отмена."))));
      main = { text: "Перейти в чат", color: css("--brand"), textColor: css("--on-brand"), onClick: function () { TG.close(); } };
    } else {
      body = h("div", { className: "screen" });
    }

    var nested = stack.length > 1 || selecting || !!sheet;
    // системные кнопки Telegram: главная внизу и «Назад» в шапке
    useEffect(function () {
      TG.mainButton(sheet ? null : main, main && !sheet ? function () { if (main.active !== false) main.onClick(); } : null);
      TG.backButton(nested ? back : null);
    });
    var fallback = TG.mode === "none" && main && !sheet && !error ? h("div", { className: "fallback-main" },
      h("button", { type: "button", className: "btn btn-block", disabled: main.active === false, style: { background: main.color, color: main.textColor }, onClick: main.onClick }, main.text)) : null;

    return h(React.Fragment, null, body, fallback,
      sheet ? h(DeleteSheet, { ids: sheet.ids, live: sheet.live, onCancel: function () { setSheet(null); },
        onConfirm: function () { var s = sheet; setSheet(null); remove(s.ids); if (s.after) s.after(); } }) : null,
      h(Toast, { toast: toast }));
  }

  function boot() {
    TG.start();
    applyTheme();
    TG.onTheme(applyTheme);
    TG.ready();
    ReactDOM.createRoot(document.getElementById("root")).render(h(App));
  }
  // ждём официальный скрипт Telegram не дольше 2,5 с: если он заблокирован, работаем через прямой протокол
  var s = document.getElementById("tg-script"), started = false;
  function once() { if (!started) { started = true; boot(); } }
  if (window.Telegram && window.Telegram.WebApp) once();
  else { s.addEventListener("load", once); s.addEventListener("error", once); setTimeout(once, 2500); }
})();
