/* 公共：接口请求、全局状态、格式化、图标 */
(function () {
  const { reactive } = Vue;
  const WQ = (window.WQ = { pages: {}, components: {} });

  // ---------- 全局状态 ----------
  WQ.store = reactive({
    auth: { checked: false, setup_required: false, logged_in: false },
    children: [],
    childId: localStorage.getItem("wq.child") || "",
    toasts: [],
    tick: 0,              // 撤销等操作改了数据：列表页看到它变了就重新加载
    route: { path: "/", parts: [], query: {} },
    mobile: false,          // 手机（窄屏）：翻页用"滑到底自动加载"，统计用标签切换
    defaultChild: "",
  });
  (function () {
    const mq = window.matchMedia("(max-width: 899px)");
    const set = () => { WQ.store.mobile = mq.matches; };
    set();
    if (mq.addEventListener) mq.addEventListener("change", set); else mq.addListener(set);
  })();

  WQ.currentChild = function () {
    const s = WQ.store;
    return s.children.find((c) => c.id === s.childId) || s.children[0] || null;
  };
  WQ.setChild = function (id) {
    WQ.store.childId = id;
    try { localStorage.setItem("wq.child", id); } catch (e) { /* 无痕模式 */ }
  };

  // ---------- 提示 ----------
  let toastSeq = 0;
  // undo：给了就在提示条上放一个"撤销"按钮（操作后东西会从当前列表消失时用），提示多停一会儿
  WQ.toast = function (text, type, undo) {
    const id = ++toastSeq;
    WQ.store.toasts.push({ id, text, type: type || "", undo: undo || null });
    setTimeout(() => WQ.closeToast(id), undo ? 6500 : (type === "error" ? 4500 : 2500));
  };
  WQ.closeToast = function (id) {
    const i = WQ.store.toasts.findIndex((t) => t.id === id);
    if (i >= 0) WQ.store.toasts.splice(i, 1);
  };

  // ---------- 接口 ----------
  WQ.csrf = () => csrfToken();
  function csrfToken() {
    const m = document.cookie.match(/(?:^|;\s*)wq_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  WQ.api = async function (method, url, body) {
    const opt = { method, headers: {}, credentials: "same-origin" };
    if (method !== "GET") opt.headers["X-CSRF-Token"] = csrfToken();
    if (body !== undefined) {
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    let resp;
    try {
      resp = await fetch(url, opt);
    } catch (e) {
      throw new Error("连不上服务器，请检查网络");
    }
    let data = null;
    try { data = await resp.json(); } catch (e) { /* 非 JSON */ }
    if (resp.status === 401 && !url.startsWith("/api/auth/")) {
      WQ.store.auth.logged_in = false;
      WQ.go("/login");
    }
    if (!resp.ok) {
      let msg = (data && data.detail) || `请求失败（${resp.status}）`;
      if (Array.isArray(msg)) msg = "填写的内容格式不对";
      const err = new Error(msg);
      err.status = resp.status;
      throw err;
    }
    return data;
  };
  // 上传单个文件，带进度回调（fetch 拿不到上传进度，所以用 XHR）
  // 旋转一页（顺时针 deg 度）。框都是自动切的：转完直接按转正的图重新切（横着时切的框基本没用）；
  // 有手动画过或调过的框：先问要不要重新切，不重新切就让框跟着转。取消返回 null
  WQ.rotatePage = async function (page, deg) {
    const manual = (page.boxes || []).some((x) => x.origin !== "auto");
    let resplit = true;
    if (manual) {
      const r = await WQ.confirm({ title: deg === 270 ? "向左转" : "向右转", action: "旋转",
        message: "这一页有手动画过或调整过的框。", check: "转完按转正的图重新切题（手动调整的框会丢掉）",
        checkHint: "不勾选：框跟着图一起转" });
      if (!r) return null;
      resplit = !!r.checked;
    }
    return WQ.post(`/api/pages/${page.id}/rotate`, { deg, resplit });
  };

  WQ.upload = function (url, file, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader("X-CSRF-Token", csrfToken());
      xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (e) { /* 非 JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(data);
        else {
          const err = new Error((data && data.detail) || `上传失败（${xhr.status}）`);
          err.status = xhr.status;
          reject(err);
        }
      };
      xhr.onerror = () => { const e = new Error("网络中断"); e.network = true; reject(e); };
      xhr.ontimeout = () => { const e = new Error("上传超时"); e.network = true; reject(e); };
      xhr.timeout = 10 * 60 * 1000;
      const fd = new FormData();
      fd.append("file", file, file.name);
      xhr.send(fd);
    });
  };

  // 上传大文件（备份、题目包）：直接把文件当请求体发出去（PUT），服务器边收边写盘，不限时
  WQ.uploadRaw = function (url, file, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", url);
      xhr.setRequestHeader("X-CSRF-Token", csrfToken());
      xhr.setRequestHeader("Content-Type", "application/zip");
      xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (e) { /* 非 JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(data);
        else reject(new Error((data && data.detail) || `上传失败（${xhr.status}）`));
      };
      xhr.onerror = () => reject(new Error("网络中断，上传没完成"));
      xhr.send(file);
    });
  };

  // 年级选项：值为 "年级-学期"
  WQ.GRADES = ["一年级", "二年级", "三年级", "四年级", "五年级", "六年级", "七年级", "八年级", "九年级", "高一", "高二", "高三"];
  WQ.gradeOptions = function () {
    const out = [];
    WQ.GRADES.forEach((g, i) => { for (const t of ["上", "下"]) out.push({ value: `${i + 1}-${t}`, label: g + t }); });
    return out;
  };

  // 题干显示：$...$ 里的公式用 KaTeX 排版（文件在本站，不联网），[图1] 显示成小标签，换行保留
  // figs：可选，[{src, width_pct}]，给了就把 [图n] 换成插图
  // 图、表标记：[图n]、[表n] 对应框出的第 n 张插图（插图按阅读顺序编号，以人框的为准）。
  // 没写编号、编号重复或超出的，依次取下一张还没用过的；图不够了是 null。和后台排版的规则一样
  WQ.figMarkers = (text) => [...(text || "").matchAll(/\[(图|表)\s*(\d*)\]/g)].map((m) => (m[2] ? Number(m[2]) : null));
  WQ.resolveFigs = function (nums, n) {
    const used = new Set();
    // 先给编号写对的对上它的图，再给剩下的依次分还没用过的图
    const out = nums.map((num) => {
      if (num && num >= 1 && num <= n && !used.has(num - 1)) { used.add(num - 1); return num - 1; }
      return null;
    });
    return out.map((idx) => {
      if (idx !== null) return idx;
      for (let i = 0; i < n; i++) if (!used.has(i)) { used.add(i); return i; }
      return null;
    });
  };

  WQ.NOIMG = "/static/noimg.svg";       // 没有截图的题统一用这张占位图
  // 搜索时把搜的词标出来（只标普通文字，公式里的不标）
  WQ.hlRe = (q) => (q && q.trim() ? new RegExp(q.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/&/g, "&amp;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;"), "g") : null);
  // 粘贴（Ctrl+V）、拖进来的东西里的图片文件
  WQ.imageFiles = (dt) => [...((dt && dt.files) || [])].filter((x) => x.type.startsWith("image/"));

  // 题目文字里的表格（标准 Markdown 表格）：拆成文字段和表格段。规则和后台 app/core/mdtable.py 一样，改一边要改另一边。
  WQ.mdBlocks = (function () {
    const SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
    const MATH = /\$\$[\s\S]+?\$\$|\$[^$\n]+?\$|\\\([\s\S]+?\\\)/y;
    const split = (line) => {
      const cells = []; let cur = "", i = 0, cut = false;
      while (i < line.length) {
        if (line.startsWith("\\|", i)) { cur += "|"; i += 2; continue; }
        if (line[i] === "$" || line[i] === "\\") { MATH.lastIndex = i; const m = MATH.exec(line); if (m) { cur += m[0]; i = MATH.lastIndex; continue; } }
        if (line[i] === "|") { cells.push(cur); cur = ""; cut = true; i++; continue; }
        cur += line[i]; i++;
      }
      if (!cut) return null;
      cells.push(cur);
      const t = line.trim();
      let out = cells;
      if (t.startsWith("|")) out = out.slice(1);
      if (t.endsWith("|") && !t.endsWith("\\|")) out = out.slice(0, -1);
      return out.map((c) => c.trim());
    };
    const isSep = (l) => l.includes("|") && l.includes("-") && SEP.test(l);
    const bounded = (l) => { const t = l.trim(); return t.length > 1 && t.startsWith("|") && t.endsWith("|") && split(l) !== null; };
    const aligns = (sep) => sep.trim().replace(/^\||\|$/g, "").split("|").map((c) => {
      c = c.trim(); return c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : "left"; });
    const table = (rows, al, header) => {
      const n = header ? rows[0].length : Math.max(...rows.map((r) => r.length));
      let fixed = rows.map((r) => { if (r.length > n) r = r.slice(0, n - 1).concat([r.slice(n - 1).join(" | ")]); return r.concat(Array(n - r.length).fill("")); });
      if (header && !fixed[0].some((c) => c)) fixed = fixed.slice(1);
      return { rows: fixed, aligns: al.concat(Array(n).fill("left")).slice(0, n), cols: n };
    };
    return function (text) {
      const lines = (text || "").split("\n"), out = [], buf = [];
      const flush = () => { if (buf.length) { out.push(["text", buf.join("\n")]); buf.length = 0; } };
      let i = 0;
      while (i < lines.length) {
        const ln = lines[i];
        if (i + 1 < lines.length && split(ln) !== null && !isSep(ln) && isSep(lines[i + 1])) {
          const rows = [split(ln)], al = aligns(lines[i + 1]);
          let j = i + 2;
          while (j < lines.length && lines[j].trim() && !isSep(lines[j]) && split(lines[j]) !== null) { rows.push(split(lines[j])); j++; }
          const t = table(rows, al, true);
          flush(); if (t.rows.length) out.push(["table", t]);
          i = j; continue;
        }
        if (bounded(ln) && i + 1 < lines.length && bounded(lines[i + 1])) {
          const rows = []; let j = i;
          while (j < lines.length && bounded(lines[j])) { if (!isSep(lines[j])) rows.push(split(lines[j])); j++; }
          flush(); out.push(["table", table(rows, [], false)]);
          i = j; continue;
        }
        buf.push(ln); i++;
      }
      flush();
      return out;
    };
  })();

  WQ.renderStem = function (text, figs, hl) {
    const esc = (x) => x.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    let seq = 0;              // 图和表按出现的先后依次对应框出的插图
    const mark = (all, k, n) => {
      const f = figs && figs[seq++];
      if (!f) return `<span class="fig-mark${figs ? " miss" : ""}">${k}${n}</span>`;
      // 宽度：px 固定像素（选项里的小图），否则按一栏宽度的百分比
      const w = f.px ? `${Number(f.px)}px` : `${Number(f.width_pct) || 50}%`;
      const al = f.align === "left" || f.align === "right" ? " al-" + f.align : "";      // 靠左、靠右（默认居中）
      const img = `<img class="fig-img${al}" src="${esc(f.src)}" style="width:${w}" alt="${k}${n}">`;
      // 编辑页预览：图上角标出是第几张，方便对照
      return f.no ? `<span class="fig-wrap${al}" style="width:${w}">${img.replace(/style="[^"]*"/, "").replace(al, "")}<b class="fig-no">图${f.no}</b></span>` : img;
    };
    const hre = WQ.hlRe(hl);
    // 连续空格原样保留（只是不吞掉，不当作对齐用）
    const plain = (x) => { let v = esc(x); if (hre) v = v.replace(hre, (m) => `<mark>${m}</mark>`);
      return v.replace(/ {2,}/g, (m) => " " + "&nbsp;".repeat(m.length - 1)).replace(/\[(图|表)(\d*)\]/g, mark).replace(/\n/g, "<br>"); };
    const inline = (t) => {
      const re = /\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$|\\\(([\s\S]+?)\\\)/g;
      let o = "", last = 0, m;
      while ((m = re.exec(t))) {
        o += plain(t.slice(last, m.index));
        const tex = m[1] || m[2] || m[3];
        try {
          o += window.katex ? window.katex.renderToString(tex, { throwOnError: false, displayMode: !!m[1] }) : esc(m[0]);
        } catch (e) { o += esc(m[0]); }
        last = re.lastIndex;
      }
      return o + plain(t.slice(last));
    };
    let out = "";
    for (const [kind, v] of WQ.mdBlocks(text || "")) {
      if (kind === "text") { out += (out && !out.endsWith("</table>") ? "<br>" : "") + inline(v); continue; }
      // 表格：格子里照常有公式、填空；格子里的 <br> 是换行
      out += '<table class="md-table">' + v.rows.map((r) => "<tr>" + r.map((c, k) =>
        `<td style="text-align:${v.aligns[k]}">${inline(c).replace(/&lt;br\s*\/?&gt;/g, "<br>")}</td>`).join("") + "</tr>").join("") + "</table>";
    }
    return figs ? out.replace(/(<br>)?(<img class="fig-img"[^>]*>|<span class="fig-wrap"[^>]*>.*?<\/span>)(<br>)?/g, "$2") : out;
  };

  WQ.usernameProblem = function (n) {
    n = (n || "").trim();
    if (n.length < 2) return "用户名至少 2 个字";
    if (n.length > 32) return "用户名最多 32 个字";
    if (/\s/.test(n)) return "用户名不能有空格";
    return "";
  };
  WQ.refreshAuth = async function () {
    const s = await WQ.get("/api/auth/state");
    Object.assign(WQ.store.auth, s, { checked: true });
    return s;
  };
  WQ.get = (u) => WQ.api("GET", u);
  WQ.post = (u, b) => WQ.api("POST", u, b === undefined ? {} : b);
  WQ.put = (u, b) => WQ.api("PUT", u, b);

  WQ.loadChildren = async function () {
    const r = await WQ.get("/api/children");
    WQ.store.children = r.items;
    WQ.store.defaultChild = r.default || "";
    // 没选过孩子（或选的被删了）：用默认孩子
    if (!r.items.find((c) => c.id === WQ.store.childId) && r.items.length) WQ.setChild(r.default || r.items[0].id);
  };

  // ---------- 路由（#/path） ----------
  function parseHash() {
    const h = location.hash.replace(/^#/, "") || "/";
    const parts = h.split("?")[0].split("/").filter(Boolean);
    const query = Object.fromEntries(new URLSearchParams(h.split("?")[1] || ""));
    const path = "/" + parts.join("/");
    if (WQ.store.route && WQ.store.route.path !== path) WQ.prevPath = WQ.store.route.path;
    WQ.store.route = { path, parts, query };
  }
  WQ.routeHooks = [];          // 换页时要做的事（比如关掉还开着的确认框，免得在新页面上点了删到旧页面的东西）
  window.addEventListener("hashchange", () => { WQ.routeHooks.forEach((f) => f()); parseHash(); });
  parseHash();
  // replace：不留这一步的历史，后退时不再回到它（比如上传完、选完题之后的跳转）
  WQ.go = function (path, replace) {
    if (location.hash === "#" + path) { parseHash(); return; }
    if (replace) location.replace(location.pathname + location.search + "#" + path);
    else location.hash = path;
  };

  // 做完一步要去 path：上一页正好就是它（比如从批次详情进的选题页）就直接后退回去，
  // 否则替换掉当前这一步。这样历史里不会留下做完的那一步，也不会出现两个一样的页面
  WQ.leaveTo = function (path) {
    if (WQ.prevPath === path && history.length > 1 && !(history.state && history.state.wqBack)) history.back();
    else WQ.go(path, true);
  };

  // ---------- 手机后退键先关弹窗 ----------
  // 打开弹窗、大图时记一条历史；按后退时只关掉最上面那个，不离开页面。用按钮关掉时把这条历史退掉。
  const backStack = [];
  let skipPop = 0;
  WQ.backPush = function (close) {
    const t = { close };
    backStack.push(t);
    history.pushState({ wqBack: Date.now() }, "");
    return t;
  };
  WQ.backPop = function (t) {
    const i = backStack.indexOf(t);
    if (i < 0) return;
    backStack.splice(i, 1);
    if (history.state && history.state.wqBack) { skipPop++; history.back(); }
  };
  window.addEventListener("popstate", () => {
    if (skipPop) { skipPop--; return; }
    const t = backStack.pop();
    if (t) t.close();
  });
  WQ.routeHooks.push(() => { backStack.length = 0; skipPop = 0; });

  // ---------- 拖动排序 ----------
  // 在把手（≡）上按下时调用：WQ.dragSort(event, (从, 到) => {...})
  // 列表里每一项要有 data-sort 属性（把手放在项里面，拖的就是把手所在的那一项）。手机和电脑一样用（按手指/鼠标的通用事件写，不用浏览器自带的拖放）。
  // 拖动时这一项浮起来跟着走，其他项实时让位；拖到可视区域上下边缘会自动滚动，长列表也能一次拖到位。
  function scrollerOf(el) {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const o = getComputedStyle(p).overflowY;
      if ((o === "auto" || o === "scroll") && p.scrollHeight > p.clientHeight) return p;
    }
    return window;
  }
  WQ.dragSort = function (e, onDrop) {
    if (e.button > 0) return;
    const row = e.currentTarget.closest("[data-sort]");
    if (!row) return;
    e.preventDefault();
    const listEl = row.parentElement;
    const rows = [...listEl.children].filter((r) => r.hasAttribute("data-sort"));
    const index = rows.indexOf(row);
    if (rows.length < 2) return;
    const sc = scrollerOf(listEl);
    const top = () => (sc === window ? window.scrollY : sc.scrollTop);
    const view = () => (sc === window ? { top: 0, bottom: window.innerHeight } : sc.getBoundingClientRect());
    const s0 = top();
    const rects = rows.map((r) => r.getBoundingClientRect());
    const step = index + 1 < rects.length ? rects[index + 1].top - rects[index].top
      : rects[index].top - rects[index - 1].top;       // 一项的高度加间距
    const y0 = e.clientY;
    let y = y0, target = index, timer = null;
    row.classList.add("sort-dragging");
    document.body.classList.add("sorting");
    const update = () => {
      const dy = y - y0 + (top() - s0);
      row.style.transform = `translateY(${dy}px)`;
      const mid = rects[index].top + rects[index].height / 2 + dy;
      target = rects.filter((r, i) => i !== index && r.top + r.height / 2 < mid).length;
      rows.forEach((r, i) => {
        if (i === index) return;
        let shift = 0;
        if (index < target && i > index && i <= target) shift = -step;
        if (index > target && i < index && i >= target) shift = step;
        r.style.transform = shift ? `translateY(${shift}px)` : "";
      });
    };
    // 拖到边上自动滚动
    const tick = () => {
      const v = view(), edge = 60;
      let d = 0;
      if (y < v.top + edge) d = -Math.ceil((v.top + edge - y) / 4);
      else if (y > v.bottom - edge) d = Math.ceil((y - (v.bottom - edge)) / 4);
      if (d) { if (sc === window) window.scrollBy(0, d); else sc.scrollTop += d; update(); }
      timer = requestAnimationFrame(tick);
    };
    const move = (ev) => { y = ev.clientY; update(); };
    const up = () => {
      cancelAnimationFrame(timer);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      rows.forEach((r) => { r.style.transform = ""; });
      row.classList.remove("sort-dragging");
      document.body.classList.remove("sorting");
      if (target !== index) onDrop(index, target);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
    timer = requestAnimationFrame(tick);
  };
  // 数组里把第 from 项挪到第 to 项，返回新数组
  WQ.moveItem = (arr, from, to) => { const a = arr.slice(); const [x] = a.splice(from, 1); a.splice(to, 0, x); return a; };

  // ---------- 格式化 ----------
  WQ.fmt = {
    // 题数这类数字：太长就缩写（12345 → 1.2万），放在小标签里不会撑乱布局
    count(n) {
      n = Number(n) || 0;
      if (n < 10000) return String(n);
      if (n < 100000000) return (n / 10000).toFixed(n < 100000 ? 1 : 0).replace(/\.0$/, "") + "万";
      return (n / 100000000).toFixed(1).replace(/\.0$/, "") + "亿";
    },
    bytes(n) {
      if (n == null) return "";
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0;
      while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
      return (i === 0 ? n : n.toFixed(n < 10 ? 1 : 0)) + " " + u[i];
    },
    num(n) {
      if (n == null) return "";
      if (n >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, "") + "亿";
      if (n >= 1e4) return (n / 1e4).toFixed(1).replace(/\.0$/, "") + "万";
      return String(n);
    },
    time(s) {
      if (!s) return "";
      const d = s.replace("T", " ").slice(0, 16);
      const today = new Date();
      const p = (x) => String(x).padStart(2, "0");
      const ymd = `${today.getFullYear()}-${p(today.getMonth() + 1)}-${p(today.getDate())}`;
      return d.startsWith(ymd) ? "今天 " + d.slice(11) : d;
    },
    duration(a, b) {
      if (!a) return "";
      const t = ((b ? new Date(b) : new Date()) - new Date(a)) / 1000;
      if (t < 60) return Math.max(0, Math.round(t)) + " 秒";
      if (t < 3600) return Math.round(t / 60) + " 分钟";
      return (t / 3600).toFixed(1) + " 小时";
    },
  };

  // ---------- 图标（线条风格） ----------
  const P = {
    home: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20h14V9.5"/><path d="M10 20v-5h4v5"/>',
    upload: '<path d="M12 15V4"/><path d="m7 9 5-5 5 5"/><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
    book: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2z"/><path d="M4 21V5"/><path d="M9 7h6"/>',
    sheet: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h4"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    close: '<path d="M18 6 6 18M6 6l12 12"/>',
    chevron: '<path d="m9 6 6 6-6 6"/>',
    left: '<path d="m15 6-6 6 6 6"/>',
    back: '<path d="M19 12H5"/><path d="m12 19-7-7 7-7"/>',
    camera: '<path d="M4 8h3l2-3h6l2 3h3a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1z"/><circle cx="12" cy="13.5" r="3.5"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
    file: '<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5"/>',
    rotl: '<path d="M3 4v6h6"/><path d="M3.5 15a9 9 0 1 0 2.1-9.4L3 10"/>',
    rotr: '<path d="M21 4v6h-6"/><path d="M20.5 15a9 9 0 1 1-2.1-9.4L21 10"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    alert: '<path d="M12 3 2 21h20z"/><path d="M12 10v5"/><path d="M12 18h.01"/>',
  };
  WQ.icon = function (name, cls) {
    return `<svg class="${cls || "icon"}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[name] || ""}</svg>`;
  };
})();
