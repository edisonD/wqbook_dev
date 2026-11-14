/* 通用组件：图标、弹窗、密码确认、提示条 */
(function () {
  const { reactive, nextTick } = Vue;
  const C = WQ.components;

  C.Icon = {
    props: { name: String, small: Boolean },
    computed: { html() { return WQ.icon(this.name, this.small ? "icon icon-sm" : "icon"); } },
    template: `<span style="display:inline-flex" v-html="html"></span>`,
  };

  C.Modal = {
    props: { title: String, show: Boolean, wide: Boolean },
    emits: ["close"],
    // 手机上按后退键：先关这个弹窗。关不掉（比如还没保存要先确认）就再记一条，下次后退再试
    watch: { show: { immediate: true, handler(v) { v ? this.hold() : this.release(); } } },
    unmounted() { this.release(); },
    methods: {
      hold() {
        if (this._back) return;
        this._back = WQ.backPush(() => {
          this._back = null;
          this.$emit("close");
          nextTick(() => { if (this.show) this.hold(); });
        });
      },
      release() { if (this._back) { const t = this._back; this._back = null; WQ.backPop(t); } },
    },
    template: `
      <div v-if="show" class="modal-mask" @click.self="$emit('close')">
        <div class="modal" :style="wide ? 'width:min(640px,100%)' : ''" role="dialog" aria-modal="true">
          <div class="modal-head">
            <h2>{{ title }}</h2>
            <button class="btn btn-ghost btn-icon" @click="$emit('close')" aria-label="关闭"><Icon name="close"/></button>
          </div>
          <slot></slot>
          <div class="modal-foot" v-if="$slots.foot"><slot name="foot"></slot></div>
        </div>
      </div>`,
  };

  // 危险操作的密码确认：const pw = await WQ.askPassword({title, message, action})
  const pwState = reactive({ show: false, title: "", message: "", action: "", password: "", resolve: null });
  WQ.askPassword = function (opt) {
    return new Promise((resolve) => {
      Object.assign(pwState, {
        show: true, title: opt.title || "请输入密码", message: opt.message || "",
        action: opt.action || "确定", password: "", resolve,
      });
      nextTick(() => {
        const el = document.getElementById("wq-pw-input");
        if (el) el.focus();
      });
    });
  };
  C.PasswordDialog = {
    setup() { return { st: pwState }; },
    methods: {
      done(ok) {
        const r = this.st.resolve;
        const pw = this.st.password;
        this.st.show = false;
        this.st.password = "";
        if (r) r(ok ? pw : null);
      },
    },
    template: `
      <Modal :show="st.show" :title="st.title" @close="done(false)">
        <div class="danger-box" v-if="st.message">{{ st.message }}</div>
        <div class="field">
          <label>登录密码</label>
          <input id="wq-pw-input" class="input" type="password" v-model="st.password"
                 autocomplete="current-password" @keyup.enter="st.password && done(true)">
        </div>
        <template #foot>
          <button class="btn" @click="done(false)">取消</button>
          <button class="btn btn-danger solid" :disabled="!st.password" @click="done(true)">{{ st.action }}</button>
        </template>
      </Modal>`,
  };

  // 普通确认：const ok = await WQ.confirm({title, message, action, danger})
  // 给了 check（复选框文字）时，确定后返回 { checked }，取消返回 false；没给时返回 true / false
  const cfState = reactive({ show: false, title: "", message: "", action: "", danger: false, check: "",
                             checkHint: "", checked: false, resolve: null });
  WQ.confirm = function (opt) {
    return new Promise((resolve) => {
      Object.assign(cfState, { show: true, title: opt.title || "确认", message: opt.message || "",
                               action: opt.action || "确定", danger: !!opt.danger, check: opt.check || "",
                               checkHint: opt.checkHint || "", checked: false, resolve });
    });
  };
  // 换页时还开着的确认框、密码框当作“取消”
  WQ.routeHooks.push(() => {
    if (cfState.show) { const r = cfState.resolve; cfState.show = false; if (r) r(false); }
    if (pwState.show) { const r = pwState.resolve; pwState.show = false; pwState.password = ""; if (r) r(null); }
  });
  C.ConfirmDialog = {
    setup() { return { st: cfState }; },
    methods: {
      done(ok) {
        const r = this.st.resolve; this.st.show = false;
        if (r) r(ok && this.st.check ? { checked: this.st.checked } : ok);
      },
    },
    template: `
      <Modal :show="st.show" :title="st.title" @close="done(false)">
        <p style="margin:0;white-space:pre-line" class="muted" v-if="st.message">{{ st.message }}</p>
        <label class="check-row" v-if="st.check"><input type="checkbox" v-model="st.checked">
          <span>{{ st.check }}<span class="small faint" v-if="st.checkHint"><br>{{ st.checkHint }}</span></span></label>
        <template #foot>
          <button class="btn" @click="done(false)">取消</button>
          <button class="btn" :class="st.danger ? 'btn-danger solid' : 'btn-primary'" @click="done(true)">{{ st.action }}</button>
        </template>
      </Modal>`,
  };

  C.Toasts = {
    setup() { return { store: WQ.store }; },
    methods: {
      async undo(t) {
        WQ.closeToast(t.id);
        try { await t.undo(); WQ.toast("已撤销"); } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div class="toasts">
        <div v-for="t in store.toasts" :key="t.id" class="toast" :class="t.type">{{ t.text }}
          <button v-if="t.undo" type="button" class="toast-undo" @click="undo(t)">撤销</button></div>
      </div>`,
  };

  // ---------- 翻页 ----------
  // 手机：列表底部放一个"哨兵"，滑到它就 emit("more")；电脑：显示页码，emit("page", 第几页 从 0 开始)
  C.Pager = {
    props: { total: Number, page: Number, size: Number, count: Number, loading: Boolean },
    emits: ["more", "page"],
    data() { return { io: null }; },
    computed: {
      mobile() { return WQ.store.mobile; },
      pages() { return Math.max(1, Math.ceil((this.total || 0) / (this.size || 30))); },
      more() { return (this.count || 0) < (this.total || 0); },
      nums() {      // 页码：首页、末页、当前页前后各 2 页，中间用 … 隔开
        const n = this.pages, c = this.page, out = [];
        for (let i = 0; i < n; i++) {
          if (i === 0 || i === n - 1 || Math.abs(i - c) <= 2) out.push(i);
          else if (out[out.length - 1] !== "…") out.push("…");
        }
        return out;
      },
    },
    mounted() { this.watchSentinel(); },
    updated() { this.watchSentinel(); },
    beforeUnmount() { if (this.io) this.io.disconnect(); },
    methods: {
      watchSentinel() {
        if (this.io) { this.io.disconnect(); this.io = null; }
        const el = this.$refs.sentinel;
        if (!el || !window.IntersectionObserver) return;
        this.io = new IntersectionObserver((es) => {
          if (es.some((e) => e.isIntersecting) && this.more && !this.loading) this.$emit("more");
        }, { rootMargin: "300px" });
        this.io.observe(el);
      },
      go(i) { if (i !== this.page && i >= 0 && i < this.pages) this.$emit("page", i); },
    },
    template: `
      <div class="pager">
        <template v-if="mobile">
          <div ref="sentinel" v-if="more" class="pager-more">
            <button class="btn btn-ghost btn-sm" :disabled="loading" @click="$emit('more')">{{ loading ? '加载中…' : '加载更多' }}</button></div>
          <div class="small faint pager-end" v-else-if="total > size">共 {{ total }} 条，已经到底了</div>
        </template>
        <template v-else-if="pages > 1">
          <button class="btn btn-sm btn-ghost" :disabled="page===0 || loading" @click="go(page-1)">上一页</button>
          <template v-for="(i, k) in nums" :key="k">
            <span class="faint" v-if="i==='…'">…</span>
            <button v-else class="btn btn-sm" :class="i===page ? 'btn-primary' : 'btn-ghost'" :disabled="loading" @click="go(i)">{{ i + 1 }}</button>
          </template>
          <button class="btn btn-sm btn-ghost" :disabled="page>=pages-1 || loading" @click="go(page+1)">下一页</button>
          <span class="small faint">共 {{ total }} 条</span>
        </template>
      </div>`,
  };

  // ---------- 排序：按什么排 + 正序/倒序，记住上次的选择 ----------
  WQ.loadSort = function (key, def) {
    try { const v = JSON.parse(localStorage.getItem("wq.sort." + key)); if (v && v.sort !== undefined) return v; } catch (e) { /* 忽略 */ }
    return { ...def };
  };
  C.SortBar = {
    props: { options: Array, value: Object, store: String },
    emits: ["change"],
    methods: {
      set(sort, dir) {
        const v = { sort, dir };
        try { localStorage.setItem("wq.sort." + this.store, JSON.stringify(v)); } catch (e) { /* 忽略 */ }
        this.$emit("change", v);
      },
    },
    template: `
      <div class="sortbar">
        <select class="select" :value="value.sort" @change="set($event.target.value, value.dir)" aria-label="排序">
          <option v-for="o in options" :key="o[0]" :value="o[0]">{{ o[1] }}</option></select>
        <button class="btn btn-sm btn-ghost" type="button" @click="set(value.sort, value.dir==='asc' ? 'desc' : 'asc')"
                :title="value.dir==='asc' ? '现在是从早到少，点一下反过来' : '现在是从新到旧，点一下反过来'">
          {{ value.dir==='asc' ? '↑ 正序' : '↓ 倒序' }}</button>
      </div>`,
  };

  // ---------- 日期筛选：全部 / 本学期 / 上学期 / 最近 7 天 / 本月 / 某一天 / 一段日子 ----------
  // value 和接口的 range 参数一样：""、this_term、last_term、2026-10-18、2026-10-01~2026-10-18（一头可空）
  const isoDay = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  WQ.today = () => isoDay(new Date());
  C.DateFilter = {
    props: { value: { type: String, default: "" }, what: { type: String, default: "" } },
    emits: ["change"],
    computed: {
      mode() {
        const v = this.value || "";
        if (["", "this_term", "last_term"].includes(v)) return v;
        return v.includes("~") ? "span" : "day";
      },
      a() { return (this.value || "").split("~")[0] || ""; },
      b() { const p = (this.value || "").split("~"); return p.length > 1 ? p[1] : ""; },
    },
    methods: {
      pick(m) {
        const t = new Date(), today = isoDay(t);
        if (m === "week") return this.$emit("change", isoDay(new Date(t.getTime() - 6 * 86400000)) + "~" + today);
        if (m === "month") return this.$emit("change", today.slice(0, 8) + "01~" + today);
        if (m === "day") return this.$emit("change", today);
        if (m === "span") return this.$emit("change", isoDay(new Date(t.getTime() - 29 * 86400000)) + "~" + today);
        this.$emit("change", m);
      },
      setDay(v) { this.$emit("change", v || ""); },
      setSpan(a, b) { this.$emit("change", a || b ? `${a || ""}~${b || ""}` : ""); },
    },
    template: `
      <div class="date-filter" :class="{custom: mode==='day' || mode==='span'}">
        <select class="select" :value="mode" @change="pick($event.target.value)" :aria-label="(what || '日期') + '筛选'"
                :title="what ? '按' + what + '筛选' : ''">
          <option value="">{{ what ? '全部' + what : '全部时间' }}</option>
          <option value="this_term">本学期</option><option value="last_term">上学期</option>
          <option value="week">最近 7 天</option><option value="month">本月</option>
          <option value="day">某一天…</option><option value="span">一段日子…</option>
        </select>
        <input v-if="mode==='day'" class="input" type="date" :value="a" @change="setDay($event.target.value)" aria-label="哪一天">
        <template v-if="mode==='span'">
          <input class="input" type="date" :value="a" :max="b || undefined" @change="setSpan($event.target.value, b)" aria-label="从">
          <span class="faint small">至</span>
          <input class="input" type="date" :value="b" :min="a || undefined" @change="setSpan(a, $event.target.value)" aria-label="到">
        </template>
      </div>`,
  };

  // ---------- 拖进来、粘贴（Ctrl+V）加文件 ----------
  // 用法：mixins: [WQ.fileDrop]，组件里实现 addFiles(files)；canDrop() 返回 false 时不接收
  WQ.fileDrop = {
    data() { return { dragging: false }; },
    mounted() {
      this._onPaste = (e) => {
        if (this.canDrop && !this.canDrop()) return;
        const fs = [...(e.clipboardData ? e.clipboardData.files : [])];
        if (!fs.length) return;
        e.preventDefault();
        const t = new Date(), p = (x) => String(x).padStart(2, "0");
        // 截图粘贴进来的文件名都叫 image.png，改个带时间的名字
        this.addFiles(fs.map((f, i) => (f.name && f.name !== "image.png" ? f
          : new File([f], `粘贴-${p(t.getHours())}${p(t.getMinutes())}${p(t.getSeconds())}-${i + 1}.png`, { type: f.type }))));
      };
      window.addEventListener("paste", this._onPaste);
    },
    beforeUnmount() { window.removeEventListener("paste", this._onPaste); },
    methods: {
      dragOver(e) { if (this.canDrop && !this.canDrop()) return; e.preventDefault(); this.dragging = true; },
      dragLeave() { this.dragging = false; },
      drop(e) {
        e.preventDefault(); this.dragging = false;
        if (this.canDrop && !this.canDrop()) return;
        const fs = [...e.dataTransfer.files];
        if (fs.length) this.addFiles(fs);
      },
    },
  };

  // 列表翻页的公共逻辑：组件里定义 fetchPage(offset, limit) 返回 { items, total }
  WQ.pagedList = {
    data() { return { items: [], total: 0, page: 0, size: 30, loading: false }; },
    methods: {
      async reload() { this.page = 0; await this.loadPage(false); },
      async loadPage(append) {
        if (this.loading) return;
        this.loading = true;
        const offset = append ? this.items.length : this.page * this.size;
        try {
          const r = await this.fetchPage(offset, this.size);
          this.items = append ? this.items.concat(r.items) : r.items;
          this.total = r.total;
        } catch (e) { WQ.toast(e.message, "error"); }
        this.loading = false;
      },
      more() { this.loadPage(true); },
      toPage(i) { this.page = i; this.loadPage(false); window.scrollTo({ top: 0, behavior: "smooth" }); },
    },
  };

  // 题干显示（公式排版）
  // 回收站入口（上传记录、题库、练习页顶部都有，进的是同一个回收站）；有东西时显示数量
  C.TrashLink = {
    data() { return { n: 0 }; },
    async mounted() {
      try { const c = await WQ.get("/api/trash/counts"); this.n = (c.batches || 0) + (c.questions || 0) + (c.papers || 0); }
      catch (e) { /* 拿不到就不显示数量 */ }
    },
    computed: { fmt: () => WQ.fmt },
    template: `<a class="btn btn-sm btn-ghost" href="#/trash">回收站<span class="cnt" v-if="n" :title="n">{{ fmt.count(n) }}</span></a>`,
  };

  C.Stem = {
    props: { text: String, clamp: Boolean, figs: Array, hl: String },
    computed: { html() { return WQ.renderStem(this.text, this.figs, this.hl); } },
    template: `<div class="stem" :class="{clamp}" v-html="html"></div>`,
  };

  // ---------- 题目弹窗：看截图、改文字和知识点、已掌握、加入练习、删除 ----------
  const SUBJECTS = ["语文", "数学", "英语", "物理", "化学", "生物", "历史", "地理", "道德与法治", "科学", "其他"];
  const QTYPES = ["选择题", "填空题", "判断题", "计算题", "解答题", "应用题", "连线题", "阅读理解", "作文", "其他"];
  WQ.SUBJECTS = SUBJECTS;
  WQ.QTYPES = QTYPES;

  // ---- 挂知识点：搜索（所有图谱一起搜）+ 按图谱一层层点选 ----
  // kps：已挂的知识点；点选、搜索的结果通过 toggle 事件交给外面加上或去掉
  const kpTrees = {};          // 图谱 id -> 整棵树（打开过就记住，这次打开页面内有效）
  WQ.kpTreesClear = () => { for (const k of Object.keys(kpTrees)) delete kpTrees[k]; };
  C.KpPicker = {
    props: { kps: Array, subject: String },
    emits: ["toggle"],
    data() { return { q: "", results: [], timer: null, open: false, taxes: [], tid: "", tree: null, path: [] }; },
    computed: {
      chosen() { return new Set((this.kps || []).map((k) => k.id)); },
      tax() { return this.taxes.find((t) => t.id === this.tid) || null; },
      level() { return this.path.length ? this.path[this.path.length - 1].children : (this.tree || []); },
      // 分支里有已挂的点：名称旁加个小点，方便找到
      marked() {
        const out = new Set();
        const walk = (n) => { let hit = this.chosen.has(n.id); for (const c of n.children) hit = walk(c) || hit; if (hit && n.children.length) out.add(n.id); return hit; };
        for (const n of this.tree || []) walk(n);
        return out;
      },
    },
    methods: {
      search() {
        clearTimeout(this.timer);
        this.timer = setTimeout(async () => {
          if (!this.q.trim()) { this.results = []; return; }
          try { this.results = (await WQ.get(`/api/kp/search?q=${encodeURIComponent(this.q.trim())}&subject=${encodeURIComponent(this.subject || "")}`)).items; }
          catch (err) { WQ.toast(err.message, "error"); }
        }, 250);
      },
      pickResult(k) { this.$emit("toggle", k, true); this.q = ""; this.results = []; },
      async toggleOpen() {
        this.open = !this.open;
        if (!this.open || this.taxes.length) return;
        try {
          const items = (await WQ.get("/api/taxonomies")).items.filter((t) => t.enabled);
          // 和这道题同学科的排前面；默认选已挂知识点的那套，没有就选同学科的第一套
          const s = this.subject || "";
          this.taxes = items.filter((t) => !t.subject || t.subject === s).concat(items.filter((t) => t.subject && t.subject !== s));
          const mine = (this.kps || []).map((k) => k.tax_id).find((id) => this.taxes.some((t) => t.id === id));
          if (this.taxes.length) await this.useTax(mine || this.taxes[0].id, true);
        } catch (err) { WQ.toast(err.message, "error"); }
      },
      async useTax(tid, jump) {
        this.tid = tid; this.path = []; this.tree = null;
        try {
          if (!kpTrees[tid]) kpTrees[tid] = (await WQ.get(`/api/taxonomies/${tid}/tree`)).tree;
          if (this.tid !== tid) return;
          this.tree = kpTrees[tid];
        } catch (err) { WQ.toast(err.message, "error"); return; }
        // 已经挂了这套里的知识点：直接打开它所在的那一层
        if (jump) {
          const want = (this.kps || []).find((k) => k.tax_id === tid);
          if (want) this.path = this.findPath(this.tree, want.id) || [];
        }
      },
      findPath(list, id, trail = []) {
        for (const n of list) {
          if (n.id === id) return trail;
          const r = this.findPath(n.children, id, trail.concat([n]));
          if (r) return r;
        }
        return null;
      },
      go(i) { this.path = this.path.slice(0, i); },
      enter(n) { this.path = this.path.concat([n]); },
      toggleNode(n) {
        const names = this.path.map((p) => p.name).concat([n.name]);
        this.$emit("toggle", { id: n.id, code: n.code, name: n.name, path: names.join(" / "), tax_id: this.tid,
                               tax_name: this.tax ? this.tax.name : "", kind: this.tax ? this.tax.kind : "" }, !this.chosen.has(n.id));
      },
    },
    template: `
      <div class="kp-picker">
        <div class="kp-pick-bar">
          <input class="input" v-model="q" @input="search" placeholder="搜索知识点，点一下加上">
          <button type="button" class="btn btn-sm" :class="{'btn-active': open}" @click="toggleOpen">按图谱选 {{ open ? '▴' : '▾' }}</button>
        </div>
        <div class="kp-results" v-if="results.length">
          <button type="button" v-for="k in results" :key="k.id" @click="pickResult(k)">
            {{ k.name }}<div class="small faint">{{ k.tax_name }} · {{ k.path }}</div></button>
        </div>
        <div class="kp-browse" v-else-if="open">
          <select class="select" v-if="taxes.length" :value="tid" @change="useTax($event.target.value)" aria-label="选图谱">
            <option v-for="t in taxes" :key="t.id" :value="t.id">{{ t.name }}</option></select>
          <div class="small faint" v-else>没有启用的图谱</div>
          <div class="kp-path" v-if="tree">
            <button type="button" @click="go(0)">全部</button>
            <template v-for="(p, i) in path" :key="p.id"><span>/</span><button type="button" @click="go(i + 1)">{{ p.name }}</button></template>
          </div>
          <div class="kp-results kp-level" v-if="tree">
            <div class="kp-row" v-for="n in level" :key="n.id" :class="{on: chosen.has(n.id)}">
              <button type="button" class="kp-row-main" @click="n.children.length ? enter(n) : toggleNode(n)">
                <span class="kp-row-name">{{ n.name }}<i class="kp-dot" v-if="marked.has(n.id)"></i></span>
                <span class="small faint" v-if="n.children.length">下级 {{ n.children.length }} 个 ›</span>
                <span class="small faint kp-row-note" v-else-if="n.note">{{ n.note }}</span>
              </button>
              <button type="button" class="kp-check" @click="toggleNode(n)" :title="chosen.has(n.id) ? '去掉' : (n.children.length ? '挂这个上级（拿不准具体哪个时）' : '挂上')">{{ chosen.has(n.id) ? '✓' : '' }}</button>
            </div>
            <div class="small faint" style="padding:8px 10px" v-if="!level.length">这一层没有知识点</div>
          </div>
        </div>
      </div>`,
  };

  C.QuestionModal = {
    props: { q: Object, hasTax: Boolean, childId: String, pageUrl: String, busy: Boolean },
    emits: ["close", "changed"],
    // 打开着时粘贴截图（Ctrl+V）：加成插图；粘贴文字不受影响
    mounted() {
      this._paste = (ev) => {
        if (!this.q || !this.e || this.q.deleted) return;
        const fs = WQ.imageFiles(ev.clipboardData);
        if (!fs.length) return;
        ev.preventDefault();
        this.addFigFiles(fs);
      };
      window.addEventListener("paste", this._paste);
    },
    beforeUnmount() { window.removeEventListener("paste", this._paste); },
    data() { return { e: null, saving: false, tagging: false, figBusy: false, dragOn: false, kpq: "", kpResults: [], timer: null, pv: null, lastBox: "stem", view: "paper",
                      pg: null, pgErr: "", pgMark: true }; },
    // 同一道题刷新了数据（比如加入练习后）不清掉正在改的内容；换了题才重置
    watch: { q: { immediate: true, handler(q, old) {
      if (!q || !old || q.id !== old.id || !this.e) { this.reset(q); this.view = "paper"; this.pg = null; this.pgErr = ""; }
      if (q && (!old || q.id !== old.id || q.updated_at !== old.updated_at)) this.loadPreview(q);
    } } },
    computed: {
      subjects: () => SUBJECTS, qtypes: () => QTYPES, thumb: () => (h, w) => `/api/files/${h}/thumb?w=${w}`,
      // 框出的插图（按阅读顺序编号 图1、图2……，以人框的为准）
      figs() {
        if (!this.pv || !this.q) return [];
        // 预览里的大小跟着人调的倍数走（打印时也是在自动算好的大小上放大缩小，最宽一栏）
        return this.pv.figures.map((f, i) => ({ src: `/api/questions/${this.q.id}/figure/${i + 1}.jpg?t=${this.pv.t}`,
                                                width_pct: Math.min(100, f.width_pct * this.scaleOf(i + 1)),
                                                scale: this.scaleOf(i + 1), align: this.alignOf(i + 1), no: i + 1 }));
      },
      optList() { return this.e ? this.e.options.split("\n").map((x) => x.trim()).filter(Boolean) : []; },
      optHasFig() { return this.optList.some((o) => /\[(图|表)/.test(o)); },
      // 文字里每个图标记对应哪张插图（和打印时的规则一样），边改边算
      figMap() {
        const texts = [this.e ? this.e.stem : ""].concat(this.optList);
        const per = texts.map((t) => WQ.figMarkers(t).length);
        const idx = WQ.resolveFigs(texts.flatMap((t) => WQ.figMarkers(t)), this.figs.length);
        const parts = [];
        let k = 0;
        for (const n of per) { parts.push(idx.slice(k, k + n)); k += n; }
        return { parts, all: idx };
      },
      stemFigs() { return (this.figMap.parts[0] || []).map((i) => (i === null ? null : this.figs[i])); },
      optFigs() { return this.optList.map((o, j) => (this.figMap.parts[j + 1] || []).map((i) => (i === null ? null : { ...this.figs[i], align: "", px: Math.round(76 * this.figs[i].scale) }))); },
      // 错题还是习题（预览接口给的；还没拿到时按列表里的）
      purpose() { return (this.pv && this.pv.purpose) || (this.q && this.q.purpose) || ""; },
      // 每张图用在哪：题干 / 选项B / 没用到
      figUse() {
        const where = this.figs.map(() => []);
        this.figMap.parts.forEach((p, j) => p.forEach((i) => {
          if (i === null) return;
          if (j === 0) where[i].push("题干");
          else { const m = /^\s*([A-HＡ-Ｈ])/.exec(this.optList[j - 1]); where[i].push("选项" + (m ? m[1] : j)); }
        }));
        return where;
      },
      figCheck() {
        const marks = this.figMap.all.length, n = this.figs.length;
        const missing = this.figMap.all.filter((i) => i === null).length;
        const unused = this.figUse.map((w, i) => (w.length ? 0 : i + 1)).filter(Boolean);
        // 编号写错的：超出范围、用了两次（打印时会自动换成还没用的图，但多半不是你想要的）
        const nums = [this.e ? this.e.stem : ""].concat(this.optList).flatMap((t) => WQ.figMarkers(t));
        const bad = [], seen = new Set();
        for (const v of nums) {
          if (v === null) continue;
          if (n && v > n) bad.push(`[图${v}] 超出了，只框了 ${n} 张图`);
          else if (seen.has(v)) bad.push(`[图${v}] 用了两次`);
          seen.add(v);
        }
        return { marks, n, missing, unused, bad: [...new Set(bad)], ok: !missing && !unused.length && !bad.length };
      },
      // 识别时认为有图（或文字里有“如图”），但一张图也没有、也没有图标记：给一个空的图位，可以上传或删掉
      claimSlot() { return !!(this.pv && this.pv.claims_fig && !this.e.noFig && !this.figs.length && !this.figMap.all.length); },
      // 预览按现在改的文字算：标记比框出的图多时，打印会改用截图
      liveImage() {
        if (!this.pv) return false;
        return this.pv.base === "image" || this.figCheck.missing > 0;
      },
    },
    methods: {
      // 原页面：整页原照片（看作答痕迹），点开时才加载
      async showPage() {
        this.view = "page";
        if (this.pg || !this.q) return;
        const id = this.q.id;
        try { const r = await WQ.get(`/api/questions/${id}/page`); if (this.q && this.q.id === id) this.pg = r; }
        catch (err) { this.pgErr = err.message; }
      },
      boxStyle(b) { return { left: b.x * 100 + "%", top: b.y * 100 + "%", width: b.w * 100 + "%", height: b.h * 100 + "%" }; },
      async loadPreview(q, keep) {
        if (!keep) this.pv = null;
        try { const r = await WQ.get(`/api/questions/${q.id}/preview`); r.t = Date.now(); if (this.q && this.q.id === q.id) this.pv = r; }
        catch (err) { /* 预览拿不到就只显示文字 */ }
      },
      // 点缩略图：在光标处插入 [图n]（光标在选项框里就插到选项里）
      insertFig(no) {
        const which = this.lastBox === "options" && this.$refs.options ? "options" : "stem";
        const el = this.$refs[which];
        const mark = `[图${no}]`;
        const v = this.e[which] || "";
        const at = el && typeof el.selectionStart === "number" && this.lastBox === which ? el.selectionStart : v.length;
        const before = v.slice(0, at), after = v.slice(at);
        const ins = which === "stem" ? (before && !before.endsWith("\n") ? "\n" : "") + mark + (after && !after.startsWith("\n") ? "\n" : "")
          : (before && !/\s$/.test(before) ? " " : "") + mark;
        this.e[which] = before + ins + after;
        this.$nextTick(() => { if (el) { el.focus(); el.selectionStart = el.selectionEnd = at + ins.length; } });
      },
      reset(q) {
        this.e = q ? { stem: q.stem, options: q.options.join("\n"), subject: q.subject, qtype: q.qtype,
                       kps: (q.kps || []).slice(), figScale: { ...(q.fig_scale || {}) }, noFig: false } : null;
        this.kpq = ""; this.kpResults = [];
      },
      changed() {
        const e = this.e, q = this.q;
        return e.stem !== q.stem || e.options !== q.options.join("\n") || e.subject !== q.subject ||
          e.qtype !== q.qtype || e.kps.map((k) => k.id).join() !== (q.kps || []).map((k) => k.id).join() || this.scaleChanged() || e.noFig;
      },
      // ---- 插图大小：在自动算好的大小上放大缩小，每次 10%，50%～300% ----
      scaleOf(n) { const v = this.e && this.e.figScale ? Number(this.e.figScale[String(n)]) : 0; return v > 0 ? v : 1; },
      bump(n, d) {
        const v = Math.round((this.scaleOf(n) + d) * 10) / 10;
        const fs = { ...this.e.figScale };
        if (Math.abs(v - 1) < 0.001) delete fs[String(n)]; else fs[String(n)] = Math.min(3, Math.max(0.5, v));
        this.e.figScale = fs;
      },
      normScale(o) { return JSON.stringify(Object.keys(o || {}).sort().map((k) => [k, o[k]])); },
      // ---- 插图对齐：左、中（默认）、右，只管题干里单独一行的图 ----
      alignOf(n) { const v = this.e && this.e.figScale ? this.e.figScale["a" + n] : ""; return v === "left" || v === "right" ? v : "center"; },
      setAlign(n, v) { const fs = { ...this.e.figScale }; if (v === "center") delete fs["a" + n]; else fs["a" + n] = v; this.e.figScale = fs; },
      // ---- 加图、删图：马上生效（删图时连同正在改的文字一起保存，对应的图标记要一起去掉） ----
      pickFigFile() { if (this.$refs.figFile) { this.$refs.figFile.value = ""; this.$refs.figFile.click(); } },
      uploadFig(ev) { const fs = [...(ev.target.files || [])]; ev.target.value = ""; this.addFigFiles(fs); },
      onDropFig(ev) { this.dragOn = false; this.addFigFiles(WQ.imageFiles(ev.dataTransfer)); },
      // 一张张传上去，接在最后（文字里缺图的标记会自动对上）
      async addFigFiles(files) {
        if (!files.length || this.figBusy || !this.q) return;
        this.figBusy = true;
        const added = [];
        try {
          for (const file of files) {
            const fd = new FormData();
            fd.append("file", file, file.name || "图.png");
            const resp = await fetch(`/api/questions/${this.q.id}/figures`, { method: "POST", body: fd, credentials: "same-origin",
              headers: { "X-CSRF-Token": WQ.csrf() } });
            const data = await resp.json().catch(() => null);
            if (!resp.ok) throw new Error((data && data.detail) || `上传失败（${resp.status}）`);
            added.push(data.n);
            this.e.noFig = false;
            if (added.length === files.length) this.syncQ(data.question, false);
          }
        } catch (err) { WQ.toast(err.message, "error"); if (added.length) this.loadPreview(this.q, true); }
        if (added.length) {
          const names = added.map((n) => "图" + n).join("、");
          WQ.toast(this.figCheck.missing ? `加上了${names}` : `加上了${names}，点图在文字里插入标记`);
        }
        this.figBusy = false;
      },
      async delFig(n) {
        const ok = await WQ.confirm({ title: `删掉图${n}`, action: "删掉",
          message: `文字里的 [图${n}] 会一起去掉，后面的图往前排。正在改的文字会一起保存。` });
        if (!ok) return;
        this.figBusy = true;
        try {
          const r = await WQ.post(`/api/questions/${this.q.id}/figures/${n}/delete`,
            { stem: this.e.stem, options: this.optList, fig_scale: this.e.figScale });
          this.syncQ(r.question, true);
          WQ.toast(`删掉了图${n}`);
        } catch (err) { WQ.toast(err.message, "error"); }
        this.figBusy = false;
      },
      // 服务器上改好的题：文字、插图设置换成新的（删图时）；其他没保存的修改留着
      syncQ(nq, text) {
        const q = this.q;
        for (const k of ["stem", "options", "fig_scale", "has_figure", "edited", "updated_at", "review", "problem"]) q[k] = nq[k];
        if (text) { this.e.stem = nq.stem; this.e.options = nq.options.join("\n"); this.e.figScale = { ...(nq.fig_scale || {}) }; }
        this.loadPreview(q, true);
        this.$emit("changed");
      },
      // 文字里有标记、却没有图（缺图）：删掉第 k 个缺图的标记（只改文字，保存时生效）
      dropMissing(k) {
        const texts = [this.e.stem].concat(this.optList);
        let seen = -1, miss = -1;
        const out = texts.map((t) => t.split("\n").map((ln) => {
          const nl = ln.replace(/\[(图|表)\s*\d*\]/g, (m) => {
            seen++;
            if (this.figMap.all[seen] !== null) return m;
            miss++;
            return miss === k ? "" : m;
          });
          return nl.trim() || nl === ln ? nl : null;           // 只是因为去掉标记才空了的行不要
        }).filter((ln) => ln !== null).join("\n"));
        this.e.stem = out[0].trim();
        this.e.options = out.slice(1).map((o) => o.trim()).join("\n");
      },
      scaleChanged() { return this.normScale(this.e.figScale) !== this.normScale(this.q.fig_scale || {}); },
      async close() {
        if (this.e && this.changed()) {
          const ok = await WQ.confirm({ title: "还没保存", message: "改的内容还没保存，确定不要了吗？", action: "不保存" });
          if (!ok) return;
        }
        this.$emit("close");
      },
      async save() {
        const e = this.e, q = this.q;
        const body = {};
        if (e.stem !== q.stem) body.stem = e.stem;
        if (e.options !== q.options.join("\n")) body.options = e.options.split("\n").map((x) => x.trim()).filter(Boolean);
        if (e.subject !== q.subject) body.subject = e.subject;
        if (e.qtype !== q.qtype) body.qtype = e.qtype;
        if (this.scaleChanged()) body.fig_scale = e.figScale;
        if (e.noFig) body.no_fig = true;
        const kpChanged = e.kps.map((k) => k.id).join() !== (q.kps || []).map((k) => k.id).join();
        this.saving = true;
        try {
          if (Object.keys(body).length) await WQ.put(`/api/questions/${q.id}`, body);
          if (kpChanged) await WQ.put(`/api/questions/${q.id}/kps`, { node_ids: e.kps.map((k) => k.id) });
          if (Object.keys(body).length || kpChanged) WQ.toast("已保存");
          this.$emit("changed"); this.$emit("close");
        } catch (err) { WQ.toast(err.message, "error"); }
        this.saving = false;
      },
      kpSearch() {
        clearTimeout(this.timer);
        this.timer = setTimeout(async () => {
          if (!this.kpq.trim()) { this.kpResults = []; return; }
          try {
            const r = await WQ.get(`/api/kp/search?q=${encodeURIComponent(this.kpq.trim())}&subject=${encodeURIComponent(this.e.subject || "")}`);
            this.kpResults = r.items;
          } catch (err) { WQ.toast(err.message, "error"); }
        }, 250);
      },
      kpAdd(k) { if (!this.e.kps.some((x) => x.id === k.id)) this.e.kps.push({ ...k, kind: "" }); this.kpq = ""; this.kpResults = []; },
      kpDel(k) { this.e.kps = this.e.kps.filter((x) => x.id !== k.id); },
      kpToggle(k, on) { if (on) { if (!this.e.kps.some((x) => x.id === k.id)) this.e.kps.push(k); } else this.kpDel(k); },
      // undo：操作后题可能从当前列表消失（标为已掌握、删除），提示条上给"撤销"
      async act(fn, msg, undo) {
        this.saving = true;
        try {
          await fn();
          if (msg) WQ.toast(msg, "", undo ? async () => { await undo(); this.$emit("changed"); } : null);
          this.$emit("changed");
        } catch (err) { WQ.toast(err.message, "error"); }
        this.saving = false;
      },
      toggleMastered() {
        const m = !this.q.mastered, ids = [this.q.id];
        this.act(() => WQ.post("/api/bank/mastered", { question_ids: ids, mastered: m }), m ? "已标为掌握" : "已取消掌握",
                 () => WQ.post("/api/bank/mastered", { question_ids: ids, mastered: !m }));
      },
      // 要看一下：人看过觉得没问题，清掉提醒（改了文字点保存也会清掉）
      reviewed() {
        const id = this.q.id;
        this.act(() => WQ.post(`/api/questions/${id}/reviewed`, {}), "已清除提醒");
      },
      toggleBasket() {
        const inb = this.q.in_basket;
        this.act(() => WQ.post(inb ? "/api/basket/remove" : "/api/basket/add", { child_id: this.childId || "", question_ids: [this.q.id] }),
                 inb ? "已从练习篮拿出来" : "已加入练习篮");
      },
      async remove() {
        const ok = await WQ.confirm({ title: "删除这道题", action: "删除", danger: true,
          message: "放进回收站（题库 → 回收站 里可以找回），选题页上也会取消选中。" });
        if (!ok) return;
        const ids = [this.q.id];
        await this.act(() => WQ.post("/api/bank/delete", { question_ids: ids }), "已放进回收站",
                       () => WQ.post("/api/trash/restore", { question_ids: ids }));
        this.$emit("close");
      },
      // ---- 错题 / 习题 ----
      // 习题做错了：一下就记成错题（常用，给“撤销”）
      markWrong() {
        const ids = [this.q.id];
        this.act(() => WQ.post("/api/bank/purpose", { question_ids: ids, purpose: "wrong" }), "已记为错题",
                 () => WQ.post("/api/bank/purpose", { question_ids: ids, purpose: "practice" }));
      },
      // 错题改回习题：少用，先说清楚和“已掌握”的区别
      async markPractice() {
        const ok = await WQ.confirm({ title: "改为习题", action: "改为习题",
          message: "只在这道题本来就不是错题（上传时选错了）时用。\n已经会做了的错题，请点“标为已掌握”，这样统计里还能看到它曾经错过。" });
        if (!ok) return;
        const ids = [this.q.id];
        this.act(() => WQ.post("/api/bank/purpose", { question_ids: ids, purpose: "practice" }), "已改为习题",
                 () => WQ.post("/api/bank/purpose", { question_ids: ids, purpose: "wrong" }));
      },
      // ---- 单独重新挂知识点 ----
      async retag() {
        let replace = false;
        if (this.q.kp_edited) {
          const ok = await WQ.confirm({ title: "重新挂知识点", action: "替换", danger: true,
            message: "这道题的知识点你手动改过。重新挂会用自动挂的替换掉你改的（挂不上时保留原来的）。" });
          if (!ok) return;
          replace = true;
        } else if (this.e.kps.map((k) => k.id).join() !== (this.q.kps || []).map((k) => k.id).join()) {
          const ok = await WQ.confirm({ title: "重新挂知识点", action: "不要了，重新挂",
            message: "下面知识点的改动还没保存，重新挂会丢掉这些改动。" });
          if (!ok) return;
        }
        this.tagging = true;
        try {
          const r = await WQ.post(`/api/questions/${this.q.id}/tag`, { replace_manual: replace });
          this.e.kps = r.kps.slice();
          if (r.subject && !this.e.subject && !this.q.subject) { this.e.subject = r.subject; this.q.subject = r.subject; }   // 学科空着时自动填上的
          if (r.result === "done") WQ.toast(`挂上了 ${r.kps.length} 个知识点` + (r.kp_note ? `（${r.kp_note}）` : ""));
          else WQ.toast(r.kp_note || "没有挂上知识点", r.result === "failed" ? "error" : "");
          this.$emit("changed");
        } catch (err) { WQ.toast(err.message, "error"); }
        this.tagging = false;
      },
      async redo() {
        const ok = await WQ.confirm({ title: "重新识别这道题", action: "重新识别", danger: this.q.edited,
          message: (this.q.edited ? "这道题的文字你改过，重新识别会覆盖掉你改的内容。" : "题干、题型、学科会按新的识别结果替换。") +
            "会再调用一次识图模型；自动挂的知识点也会重新挂（手动改过的知识点不动）。" });
        if (!ok) return;
        await this.act(() => WQ.post(`/api/batches/${this.q.batch_id}/recognize`, { question_ids: [this.q.id] }), "开始重新识别");
        this.$emit("close");
      },
    },
    template: `
      <Modal :show="!!q" title="题目" wide @close="close">
        <template v-if="q && e">
          <div class="q-paper">
            <div class="q-paper-head">
              <div class="segmented seg-sm">
                <button type="button" :class="{active: view==='paper'}" @click="view='paper'">卷子上的样子</button>
                <button type="button" :class="{active: view==='crop'}" @click="view='crop'" :disabled="!q.image_hash">原题截图</button>
                <button type="button" :class="{active: view==='page'}" @click="showPage" :disabled="q.detached"
                        :title="q.detached ? '原照片已经删除' : '这道题所在的整页原照片，看作答痕迹'">原页面</button>
              </div>
            </div>
            <template v-if="view==='page'">
              <div class="small danger-text" v-if="pgErr">{{ pgErr }}</div>
              <div class="small faint" v-else-if="!pg">加载中…</div>
              <template v-else>
                <div class="pg-tools">
                  <span class="small faint">第 {{ pg.page_no }} / {{ pg.pages }} 页 · 原照片</span>
                  <label class="small pg-mark"><input type="checkbox" v-model="pgMark">标出这道题</label>
                  <a class="btn btn-sm" :href="'/api/files/' + pg.hash + '?download=' + encodeURIComponent(pg.file_name)">下载原图</a>
                </div>
                <a class="pg-wrap" :href="'/api/files/' + pg.hash" target="_blank" rel="noopener" title="点开看大图"
                   :style="{aspectRatio: pg.width + ' / ' + pg.height, width: 'min(100%, calc(72vh * ' + (pg.width / pg.height).toFixed(4) + '))'}">
                  <img :src="thumb(pg.hash, 1600)" alt="原页面">
                  <template v-if="pgMark"><i v-for="(b, i) in pg.boxes" :key="i" class="pg-box" :class="b.role" :style="boxStyle(b)"></i></template>
                </a>
              </template>
            </template>
            <template v-else-if="view==='crop'">
              <div class="small faint">这道题框出来的部分（原照片里裁下来的），用来对照文字有没有抄错</div>
              <div class="q-big" v-if="q.image_hash"><img :src="thumb(q.image_hash, 1600)" alt=""></div>
            </template>
            <template v-else-if="pv && pv.base==='image'">
              <div class="small warn-text">文字重排时这道题会改用原题截图：{{ pv.base_why }}</div>
              <div class="q-big" v-if="q.image_hash"><img :src="thumb(q.image_hash, 1600)" alt=""></div>
            </template>
            <template v-else>
              <div class="small warn-text" v-if="liveImage">文字里的图标记比插图多，现在打印会改用原题截图。在下面上传缺的图，或删掉多的标记。</div>
              <Stem class="q-paper-stem" :text="e.stem || '（没有文字）'" :figs="stemFigs"/>
              <div class="q-paper-opts" :class="{'has-fig': optHasFig}" v-if="optList.length">
                <Stem v-for="(o, i) in optList" :key="i" :text="o" :figs="optFigs[i]"/></div>
            </template>
          </div>
          <div class="small faint" v-if="q.note" style="margin:-4px 0 8px">备注：{{ q.note }}</div>
          <!-- 第一块：这道题的状态，点了马上生效 -->
          <div class="q-group">
            <div class="q-group-head">这道题<span class="faint">点了马上生效</span>
              <span class="badge" :class="purpose==='practice' ? 'purpose' : 'danger'" style="margin-left:auto" v-if="purpose">
                {{ purpose==='practice' ? '习题' : '错题' }}<template v-if="pv && pv.purpose !== pv.batch_purpose">（单独改过）</template></span></div>
            <div class="q-actions">
              <button class="btn btn-sm" :class="{'btn-primary': q.in_basket}" :disabled="saving" @click="toggleBasket"
                      :title="q.in_basket ? '再点一下从练习篮拿出来' : ''">
                {{ q.in_basket ? '在练习篮里 ✓' : '加入练习篮' }}</button>
              <button class="btn btn-sm" :class="{'ok-text': q.mastered}" :disabled="saving" @click="toggleMastered">
                {{ q.mastered ? '已掌握 ✓（点了取消）' : '标为已掌握' }}</button>
              <button class="btn btn-sm" v-if="purpose==='practice'" :disabled="saving" @click="markWrong"
                      title="这道习题孩子做错了：记进错题本">做错了，记为错题</button>
              <span class="q-sep"></span>
              <a class="btn btn-sm btn-ghost" v-if="pageUrl && !q.detached" :href="pageUrl"
                 title="回到选题页，在原照片上调整这道题的框、补框插图">去调整框</a>
              <span class="small faint" v-if="q.detached">原照片已删除</span>
            </div>
          </div>
          <div class="warn-box q-problem" v-if="q.problem">
            <span>{{ q.review ? '要看一下：' : '' }}{{ q.problem }}</span>
            <button class="btn btn-sm" v-if="q.review" :disabled="saving" @click="reviewed">看过了，没问题</button></div>
          <!-- 第二块：编辑，改完点最下面的“保存” -->
          <div class="q-group q-edit">
            <div class="q-group-head">修改<span class="faint">改完点最下面的“保存”</span></div>
            <div class="field-row">
              <div class="field"><label>学科</label>
                <select class="select" v-model="e.subject"><option value="">未定</option>
                  <option v-for="s in subjects" :key="s" :value="s">{{ s }}</option></select></div>
              <div class="field"><label>题型</label>
                <select class="select" v-model="e.qtype"><option value="">未定</option>
                  <option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option></select></div>
            </div>
            <div class="fig-strip" :class="{'drop-on': dragOn}" @dragover.prevent="dragOn=true" @dragleave.self="dragOn=false" @drop.prevent="onDropFig">
              <div class="small" :class="figCheck.ok && !claimSlot ? 'ok-text' : 'warn-text'" v-if="figs.length || figCheck.marks || claimSlot">
                <template v-if="claimSlot">识别时认为这题有图，但没有图：上传图，或者删掉它（这题不用图）</template>
                <template v-else-if="figCheck.ok">✓ {{ figCheck.n }} 张插图，文字里 {{ figCheck.marks }} 处标记，都对上了</template>
                <template v-else>
                  {{ figCheck.n }} 张插图，文字里 {{ figCheck.marks }} 处标记：
                  <span v-if="figCheck.bad.length">{{ figCheck.bad.join('；') }}；</span>
                  <span v-if="figCheck.missing">{{ figCheck.missing }} 处缺图（打印会改用截图，上传图或删掉标记）；</span>
                  <span v-if="figCheck.unused.length">{{ figCheck.unused.map((i) => '图' + i).join('、') }} 没用到（不会印出来，点图插入标记）</span>
                </template>
              </div>
              <div class="fig-thumbs">
                <div class="fig-thumb" v-for="(f, i) in figs" :key="'f' + i" :class="{unused: !figUse[i].length}">
                  <button type="button" class="fig-pick" @click="insertFig(i + 1)" :title="'点一下在光标处插入 [图' + (i + 1) + ']'">
                    <img :src="f.src" alt=""><b>图{{ i + 1 }}</b>
                    <span class="small">{{ figUse[i].length ? figUse[i].join('、') : '没用到' }}</span></button>
                  <div class="fig-size" title="打印时这张图放大或缩小">
                    <button type="button" :disabled="f.scale <= 0.5" @click="bump(i + 1, -0.1)" aria-label="缩小">−</button>
                    <span :class="{changed: f.scale !== 1}">{{ Math.round(f.scale * 100) }}%</span>
                    <button type="button" :disabled="f.scale >= 3" @click="bump(i + 1, 0.1)" aria-label="放大">+</button>
                  </div>
                  <div class="fig-align" title="题干里这张图靠左、居中还是靠右">
                    <button type="button" v-for="a in [['left','左'],['center','中'],['right','右']]" :key="a[0]"
                            :class="{on: f.align === a[0]}" @click="setAlign(i + 1, a[0])">{{ a[1] }}</button>
                  </div>
                  <button type="button" class="fig-del" :disabled="figBusy" @click="delFig(i + 1)">删除</button>
                </div>
                <div class="fig-thumb missing" v-for="k in figCheck.missing" :key="'m' + k">
                  <div class="fig-hole">缺图<br><span class="small">[图{{ figs.length + k }}]</span></div>
                  <button type="button" class="fig-add-btn" :disabled="figBusy" @click="pickFigFile">上传</button>
                  <button type="button" class="fig-del" @click="dropMissing(k - 1)">删除</button>
                </div>
                <div class="fig-thumb missing" v-if="claimSlot">
                  <div class="fig-hole">图1<br><span class="small">没有图</span></div>
                  <button type="button" class="fig-add-btn" :disabled="figBusy" @click="pickFigFile">上传</button>
                  <button type="button" class="fig-del" @click="e.noFig = true">删除</button>
                </div>
                <button type="button" class="fig-thumb fig-new" v-if="!figCheck.missing && !claimSlot" :disabled="figBusy"
                        @click="pickFigFile">＋<span class="small">添加图片</span></button>
              </div>
              <input type="file" accept="image/*" multiple ref="figFile" hidden @change="uploadFig">
              <div class="small faint">可以把图片拖到这里，或直接粘贴截图（Ctrl+V）。</div>
              <div class="small faint" v-if="figs.length">文字里 [图2] 就放第 2 张图；点图在光标处插入它的标记。−/+ 调打印大小，左中右是题干里这张图的位置（只在“文字重排”时有用）。</div>
              <div class="small faint" v-if="pv && !pv.figs_own && !q.detached && (figs.length || figCheck.missing || claimSlot)">
                在这里加图、删图后，这道题的插图就以这里为准，原照片上的插图框不再用。</div>
            </div>
            <div class="field"><label>题干 <span class="faint small">公式写在 $...$ 里，填空写 ____，插图写 [图1]；表格用 Markdown 表格（| a | b | 下一行 |---|---|）</span></label>
              <textarea class="input" rows="6" v-model="e.stem" ref="stem" @focus="lastBox='stem'"></textarea>
            </div>
            <div class="field" v-if="e.options || e.qtype==='选择题'"><label>选项 <span class="faint small">一行一个；选项是图的写成 A. [图2]</span></label>
              <textarea class="input" rows="4" v-model="e.options" ref="options" @focus="lastBox='options'"></textarea></div>
            <div class="field" style="margin-bottom:0">
              <div class="kp-label"><label>知识点 <span class="faint small" v-if="q.kp_edited">已手动修改</span></label>
                <button class="btn btn-sm btn-ghost" v-if="hasTax && q.status==='done'"
                        :disabled="tagging || saving || busy" @click="retag"
                        title="只发文字给模型，单独重新挂这道题的知识点">{{ tagging ? '正在挂…' : '重新挂知识点' }}</button></div>
              <div class="kp-chips" v-if="e.kps.length">
                <span class="kp-chip" :class="{tb: k.kind==='textbook', off: k.disabled}" v-for="k in e.kps" :key="k.id" :title="k.path">
                  <span>{{ k.name }}{{ k.disabled ? '（已停用）' : '' }}</span><button class="x" type="button" @click="kpDel(k)" aria-label="去掉">×</button></span>
              </div>
              <div class="small faint" v-else>{{ hasTax ? '还没有知识点' : '还没导入图谱（设置 → 图谱）' }}</div>
              <div class="small faint" style="margin-top:4px" v-if="q.kp_note">{{ q.kp_note }}</div>
              <KpPicker v-if="hasTax" style="margin-top:8px" :kps="e.kps" :subject="e.subject" @toggle="kpToggle"/>
            </div>
            <div class="small faint" style="margin-top:10px" v-if="q.model">识别模型：{{ q.model }}{{ q.edited ? ' · 文字已手动修改' : '' }}</div>
          </div>
          <!-- 第三块：不常用、有风险的操作，和保存分开 -->
          <div class="q-group q-danger-zone">
            <div class="q-group-head">其他操作<span class="faint">不常用，点了会先确认</span></div>
            <div class="q-zone-row" v-if="!q.detached">
              <button class="btn btn-sm" :disabled="saving || busy" @click="redo">重新识别</button>
              <span class="small faint">按截图重新认一遍，会替换现在的文字</span></div>
            <div class="q-zone-row" v-if="purpose==='wrong'">
              <button class="btn btn-sm" :disabled="saving" @click="markPractice">改为习题</button>
              <span class="small faint">只在上传时选错了用；会做了请点“标为已掌握”</span></div>
            <div class="q-zone-row">
              <button class="btn btn-sm btn-ghost danger-text" :disabled="saving" @click="remove">删除这道题</button>
              <span class="small faint">放进回收站，可以找回</span></div>
          </div>
        </template>
        <template #foot>
          <span class="small warn-text" v-if="e && q && changed()" style="margin-right:auto">有改动还没保存</span>
          <button class="btn" @click="close">取消</button>
          <button class="btn btn-primary" :disabled="saving || !(e && q && changed())" @click="save">保存</button>
        </template>
      </Modal>`,
  };
})();
