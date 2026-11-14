/* 上传记录（批次列表）和批次详情 */
(function () {
  const FIX = {
    perspective: ["已拉正", "ok"], flat: ["已增强", "primary"], none: ["原样", ""], failed: ["未矫正", "warn"],
  };
  const BSTATUS = {
    uploading: "warn", queued: "", processing: "primary", confirm: "warn", ready: "ok", partial: "warn", failed: "danger",
  };
  const thumb = (h, w) => `/api/files/${h}/thumb?w=${w || 480}`;
  const SUBJECTS = ["语文", "数学", "英语", "物理", "化学", "生物", "历史", "地理", "道德与法治", "科学", "其他"];
  const QTYPES = ["选择题", "填空题", "判断题", "计算题", "解答题", "应用题", "连线题", "阅读理解", "作文", "其他"];

  // ---------- 列表 ----------
  // 一条上传记录
  const BatchRow = {
    props: { b: Object, all: Boolean, picking: Boolean, picked: Boolean },
    emits: ["toggle"],
    computed: { fmt: () => WQ.fmt },
    methods: { thumb, bcls: (s) => BSTATUS[s] || "",
               click(e) { if (this.picking) { e.preventDefault(); this.$emit("toggle", this.b.id); } } },
    template: `
      <a class="list-row link-row" :class="{'row-picked': picked}" :href="'#/batches/' + b.id" @click="click">
        <span class="row-check" v-if="picking">{{ picked ? '✓' : '' }}</span>
        <div class="cover">
          <img v-if="b.cover" :src="thumb(b.cover, 240)" alt="" loading="lazy">
          <Icon v-else name="image"/>
        </div>
        <div class="grow">
          <div class="title">{{ b.homework_date || fmt.time(b.created_at) }} · {{ b.purpose_label }}
            <span class="muted" v-if="b.note"> · {{ b.note }}</span></div>
          <div class="small muted">
            <span v-if="all && b.child_name">{{ b.child_name }} · </span>
            <span v-if="b.grade_label">{{ b.grade_label }} · </span>{{ b.page_count }} 页<span v-if="b.questions"> · {{ b.questions }} 题</span></div>
        </div>
        <span class="badge" :class="b.progress_cls || bcls(b.status)">{{ b.progress || b.status_label }}</span>
        <Icon name="chevron" small v-if="!picking"/>
      </a>`,
  };

  // ---------- 列表：没处理完的在上面；处理完的折叠起来，展开后可翻页 ----------
  WQ.pages.Batches = {
    mixins: [WQ.pagedList],
    components: { BatchRow },
    data() { return { todo: [], counts: { todo: 0, done: 0, all: 0 }, all: false, showDone: false, ready: false,
                      picking: false, picked: [], todoBusy: false, range: "",
                      sortv: WQ.loadSort("batches", { sort: "created", dir: "desc" }) }; },
    computed: {
      store() { return WQ.store; },
      child() { return WQ.currentChild(); },
      base() {
        return "/api/batches?" + (!this.all && this.child ? `child_id=${this.child.id}&` : "") +
               `sort=${this.sortv.sort}&dir=${this.sortv.dir}&range=${encodeURIComponent(this.range)}&`;
      },
    },
    watch: { "store.childId"() { this.load(); }, "store.tick"() { this.items = []; this.load(); } },
    mounted() {
      try { this.showDone = localStorage.getItem("wq.batches.done") === "1"; } catch (e) { /* 忽略 */ }
      this.load();
    },
    methods: {
      async fetchPage(offset, limit) { return WQ.get(`${this.base}state=done&offset=${offset}&limit=${limit}`); },
      async load() {
        try {
          const r = await WQ.get(`${this.base}state=todo&limit=50`);
          this.todo = r.items; this.counts = r.counts;
        } catch (e) { WQ.toast(e.message, "error"); }
        this.ready = true;
        if (this.showDone) this.reload();
      },
      // 没处理完的也可能很多（不会自动删除）：先显示 50 条，点"再显示"接着加载
      async moreTodo() {
        if (this.todoBusy) return;
        this.todoBusy = true;
        try {
          const r = await WQ.get(`${this.base}state=todo&offset=${this.todo.length}&limit=50`);
          const have = new Set(this.todo.map((b) => b.id));
          this.todo.push(...r.items.filter((b) => !have.has(b.id)));
          this.counts = r.counts;
        } catch (e) { WQ.toast(e.message, "error"); }
        this.todoBusy = false;
      },
      toggleAll(v) { this.all = v; this.endPick(); this.load(); },
      // ---- 多选删除 ----
      toggle(id) { const i = this.picked.indexOf(id); if (i >= 0) this.picked.splice(i, 1); else this.picked.push(id); },
      shown() { return this.todo.concat(this.showDone ? this.items : []); },
      pickAll() { const ids = this.shown().map((b) => b.id); this.picked = this.picked.length >= ids.length ? [] : ids; },
      endPick() { this.picking = false; this.picked = []; },
      async removePicked() {
        const ids = this.picked.slice();
        if (!ids.length) return;
        const bs = this.shown().filter((b) => ids.includes(b.id));
        const nq = bs.reduce((n, b) => n + (b.questions || 0), 0);
        const r = await WQ.confirm({ title: `删除 ${ids.length} 次上传`, action: "删除", danger: true,
          message: "照片和选题过程放进回收站，需要时可以找回（题库 → 回收站）。" +
            (nq ? `\n这些上传里的 ${nq} 道题默认留在题库。` : ""),
          check: nq ? `同时删除这些上传里的 ${nq} 道题` : "", checkHint: nq ? "勾选后题也一起进回收站，找回上传记录时一起回来" : "" });
        if (!r) return;
        try {
          const x = await WQ.post("/api/batches/delete-many", { batch_ids: ids, with_questions: !!(r && r.checked) });
          WQ.toast(`已放进回收站 ${x.deleted} 次上传`, "", async () => {
            for (const id of ids) await WQ.post(`/api/batches/${id}/restore`, {}).catch(() => {});
            WQ.store.tick++;
          });
        } catch (e) { WQ.toast(e.message, "error"); }
        this.endPick(); this.items = []; this.load();
      },
      setSort(v) { this.sortv = v; this.items = []; this.load(); },
      setRange(v) { this.range = v; this.endPick(); this.items = []; this.load(); },
      toggleDone() {
        this.showDone = !this.showDone;
        try { localStorage.setItem("wq.batches.done", this.showDone ? "1" : "0"); } catch (e) { /* 忽略 */ }
        if (this.showDone && !this.items.length) this.reload();
      },
    },
    template: `
      <div>
        <div class="page-head">
          <h1>上传记录</h1>
          <TrashLink/>
          <a class="btn btn-primary" href="#/upload"><Icon name="upload"/>上传作业</a>
        </div>
        <div class="list-tools">
          <div class="chips" v-if="store.children.length > 1">
            <button class="chip" :class="{active: !all}" @click="toggleAll(false)">{{ child && child.name }}</button>
            <button class="chip" :class="{active: all}" @click="toggleAll(true)">全部孩子</button>
          </div>
          <button class="btn btn-sm" v-if="!picking && counts.all" @click="picking=true">多选</button>
          <template v-if="picking">
            <button class="btn btn-sm" @click="pickAll">{{ picked.length && picked.length >= shown().length ? '全不选' : '全选' }}</button>
            <span class="small muted">已选 {{ picked.length }} 次</span>
            <button class="btn btn-sm btn-ghost" @click="endPick">取消</button>
          </template>
          <DateFilter :value="range" what="作业日期" @change="setRange" style="margin-left:auto"/>
          <SortBar :options="[['created', '上传时间'], ['homework', '作业日期'], ['updated', '修改时间']]"
                   :value="sortv" store="batches" @change="setSort"/>
        </div>
        <div class="list-empty card" v-if="ready && !counts.all">{{ range ? '这段日子没有上传记录' : '还没有上传过作业' }}</div>
        <template v-if="counts.todo">
          <h3 class="section-title">还没处理完 <span class="faint small">{{ counts.todo }}</span></h3>
          <div class="list"><BatchRow v-for="b in todo" :key="b.id" :b="b" :all="all"
                  :picking="picking" :picked="picked.includes(b.id)" @toggle="toggle"/></div>
          <button class="btn btn-sm btn-ghost more-btn" v-if="todo.length < counts.todo" :disabled="todoBusy"
                  @click="moreTodo">再显示（还有 {{ counts.todo - todo.length }} 条）</button>
        </template>
        <template v-if="counts.done">
          <button class="section-toggle" type="button" @click="toggleDone">
            <span>{{ showDone ? '▾' : '▸' }} 已完成 <span class="faint small">{{ counts.done }}</span></span>
            <span class="small faint">{{ showDone ? '收起' : '展开' }}</span></button>
          <template v-if="showDone">
            <div class="list"><BatchRow v-for="b in items" :key="b.id" :b="b" :all="all"
                  :picking="picking" :picked="picked.includes(b.id)" @toggle="toggle"/></div>
            <Pager :total="total" :page="page" :size="size" :count="items.length" :loading="loading"
                   @more="more" @page="toPage"/>
          </template>
        </template>
        <div class="pick-actions" v-if="picking && picked.length">
          <button class="btn btn-danger" @click="removePicked">删除 {{ picked.length }} 次上传</button>
        </div>
      </div>`,
  };

  // ---------- 详情 ----------

  // ---------- 合并跨页题：在一个窗口里看全部切好的题，按顺序勾几段拼成一道 ----------
  // 合并、拆开先只在窗口里生效（可以撤销），点“保存”才写进去。合并不改动框和照片，拆开就变回原样
  const CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩";
  const MergeDialog = {
    props: { show: Boolean, bid: String },
    emits: ["close", "saved"],
    data() { return { pieces: [], joins: [], saved: "[]", history: [], ticks: [], loading: false, saving: false }; },
    watch: { show(v) { if (v) this.load(); } },
    computed: {
      byBox() { return Object.fromEntries(this.pieces.map((p) => [p.box_id, p])); },
      // 卡片：没合并的一段一张；合并好的几段合成一张（按拼的顺序），放在开头那段的位置
      cards() {
        const inJoin = {};
        this.joins.forEach((j, i) => j.forEach((b) => { inJoin[b] = i; }));
        const out = [];
        for (const p of this.pieces) {
          const i = inJoin[p.box_id];
          if (i === undefined) out.push({ key: p.box_id, boxes: [p.box_id], join: -1 });
          else if (this.joins[i][0] === p.box_id) out.push({ key: p.box_id, boxes: this.joins[i].slice(), join: i });
        }
        return out;
      },
      tickedCards() { return this.cards.filter((c) => this.ticks.includes(c.key)); },
      dirty() { return JSON.stringify(this.joins) !== this.saved; },
    },
    methods: {
      async load() {
        this.loading = true; this.ticks = []; this.history = [];
        try {
          const r = await WQ.get(`/api/batches/${this.bid}/pieces`);
          const have = new Set(r.pieces.map((p) => p.box_id));
          this.pieces = r.pieces;
          this.joins = r.joins.filter((j) => j.every((b) => have.has(b)));
          this.saved = JSON.stringify(this.joins);
        } catch (e) { WQ.toast(e.message, "error"); }
        this.loading = false;
      },
      label(b) { const p = this.byBox[b]; return p ? `第 ${p.page_no} 页 · 第 ${p.no} 题` : ""; },
      tickNo(c) { const i = this.ticks.indexOf(c.key); return i < 0 ? "" : (CIRCLED[i] || i + 1); },
      tick(c) {
        const i = this.ticks.indexOf(c.key);
        if (i >= 0) this.ticks.splice(i, 1); else this.ticks.push(c.key);
      },
      push() { this.history.push(JSON.stringify(this.joins)); },
      // 合并：按勾的先后拼，第一个勾的是开头；勾了已经合并好的，就把它那几段按原来的顺序一起放进来
      merge() {
        const cs = this.ticks.map((k) => this.cards.find((c) => c.key === k)).filter(Boolean);
        if (cs.length < 2) return;
        this.push();
        const drop = new Set(cs.filter((c) => c.join >= 0).map((c) => c.join));
        const j = cs.flatMap((c) => c.boxes);
        this.joins = this.joins.filter((_, i) => !drop.has(i)).concat([j]);
        this.ticks = [];
      },
      split(c) { this.push(); this.joins = this.joins.filter((_, i) => i !== c.join); this.ticks = this.ticks.filter((k) => k !== c.key); },
      undo() { if (this.history.length) { this.joins = JSON.parse(this.history.pop()); this.ticks = []; } },
      async close() {
        if (this.dirty) {
          const ok = await WQ.confirm({ title: "还没保存", message: "合并的改动还没保存，确定不要了吗？", action: "不保存" });
          if (!ok) return;
        }
        this.$emit("close");
      },
      async save() {
        this.saving = true;
        try {
          const body = { joins: this.joins };
          const im = await WQ.put(`/api/batches/${this.bid}/joins`, { ...body, dry_run: true });
          const warn = [];
          if (im.hidden) warn.push(`有 ${im.hidden} 段原来已经单独识别进题库${im.hidden_edited ? `（其中 ${im.hidden_edited} 道文字你改过）` : ""}${im.in_papers ? `，${im.in_papers} 道在卷子里` : ""}，合并后会进回收站，拆开能找回`);
          if (im.edited_heads) warn.push(`有 ${im.edited_heads} 道题的文字你改过，不会自动重新识别，会标成“要看一下”，请自己补全或重新识别`);
          if (warn.length) {
            const ok = await WQ.confirm({ title: "保存合并", action: "保存", message: warn.join("。\n") + "。" });
            if (!ok) { this.saving = false; return; }
          }
          const r = await WQ.put(`/api/batches/${this.bid}/joins`, body);
          this.saved = JSON.stringify(this.joins); this.history = [];
          WQ.toast(r.recognized || r.hidden ? "已保存。点“更新识别”让题库里的题跟着变" : "已保存");
          this.$emit("saved"); this.$emit("close");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.saving = false;
      },
    },
    template: `
      <Modal :show="show" title="合并跨页题" wide @close="close">
        <p class="small muted" style="margin:0 0 10px">一道题被拍在两张（或几张）照片上时，按顺序点那几段，再点“合并成一题”。
          <b>先点的是题的开头</b>，后面的依次往下拼。合并后，后面几段不再单独算题；随时可以拆开。</p>
        <div class="tool-panel merge-tools">
          <div class="act-group">
            <button class="btn btn-sm btn-primary" :disabled="tickedCards.length < 2" @click="merge">
              合并成一题{{ tickedCards.length > 1 ? '（' + tickedCards.length + ' 段）' : '' }}</button>
            <button class="btn btn-sm btn-ghost" :disabled="!ticks.length" @click="ticks=[]">清除勾选</button></div>
          <div class="act-group">
            <button class="btn btn-sm" :disabled="!history.length" @click="undo">撤销</button></div>
        </div>
        <div class="list-empty" v-if="loading">加载中…</div>
        <div class="list-empty" v-else-if="pieces.length < 2">切好、选中的题不到两道，没有可合并的</div>
        <div class="merge-grid" v-else>
          <div class="merge-card" v-for="c in cards" :key="c.key" :class="{ticked: tickNo(c), joined: c.join >= 0}" @click="tick(c)">
            <span class="merge-no" v-if="tickNo(c)">{{ tickNo(c) }}</span>
            <div class="merge-imgs">
              <div v-for="(b, k) in c.boxes" :key="b" class="merge-piece">
                <img :src="byBox[b] && byBox[b].img" alt="" loading="lazy">
                <span class="merge-label">{{ c.boxes.length > 1 ? '第 ' + (k + 1) + ' 段 · ' : '' }}{{ label(b) }}</span>
              </div>
            </div>
            <div class="merge-foot" v-if="c.join >= 0">
              <span class="badge primary">跨页 {{ c.boxes.length }} 段</span>
              <button class="btn btn-sm btn-ghost" @click.stop="split(c)">拆开</button>
            </div>
          </div>
        </div>
        <template #foot>
          <span class="small warn-text" v-if="dirty" style="margin-right:auto">有改动还没保存</span>
          <button class="btn" @click="close">取消</button>
          <button class="btn btn-primary" :disabled="!dirty || saving" @click="save">保存</button>
        </template>
      </Modal>`,
  };

  WQ.pages.BatchDetail = {
    components: { MergeDialog },
    data() {
      return { b: null, timer: null, viewer: -1, edit: null, busy: false, view: "work", qedit: null, qbusy: false,
               redo: null, showMerge: false };
    },
    computed: {
      // “重新识别”弹窗里会发给模型的题
      redoIds() {
        if (!this.redo || !this.b) return [];
        return this.b.questions.filter((q) => !q.detached && (this.redo.mode === "all" ? ["done", "failed"].includes(q.status) : q.status === "failed")
          && !(this.redo.skipEdited && q.edited)).map((q) => q.id);
      },
      redoInfo() {
        const qs = this.b ? this.b.questions.filter((q) => !q.detached) : [];
        return { failed: qs.filter((q) => q.status === "failed").length,
                 all: qs.filter((q) => ["done", "failed"].includes(q.status)).length,
                 edited: qs.filter((q) => q.edited && (this.redo && this.redo.mode === "all" ? ["done", "failed"].includes(q.status) : q.status === "failed")).length };
      },
      store() { return WQ.store; },
      fmt: () => WQ.fmt,
      bid() { return WQ.store.route.parts[1]; },
      running() {
        const b = this.b;
        return b && (["queued", "processing"].includes(b.status) ||
                     (b.task && ["queued", "running"].includes(b.task.status)));
      },
      splitting() { return this.b && this.b.pages.some((p) => p.split_status === "pending"); },
      unsplitIdx() { return this.b ? this.b.pages.findIndex((p) => ["none", "failed"].includes(p.split_status)) : -1; },
      splitDone() { return this.b ? this.b.pages.filter((p) => p.split_status === "done").length : 0; },
      // 大图里当前显示的是工作用图还是另一张（只看）
      viewHash() {
        const p = this.page;
        if (!p) return "";
        if (this.view !== "alt" || !p.fixed_hash) return p.hash;
        return p.use_fixed ? p.raw_hash : p.fixed_hash;
      },
      viewNames() { const p = this.page; return p && p.use_fixed ? ["矫正图", "原图"] : ["原图", "矫正图"]; },
      page() { return this.viewer >= 0 && this.b ? this.b.pages[this.viewer] : null; },
      failedPages() {
        if (!this.b) return [];
        return this.b.pages.map((p, i) => ({ id: p.id, n: i + 1, status: p.split_status, error: p.split_error }))
          .filter((p) => p.status === "failed");
      },
      failedSources() { return this.b ? this.b.sources.filter((s) => s.status === "failed") : []; },
      gradeOpts: () => WQ.gradeOptions(),
      subjects: () => SUBJECTS,
      qtypes: () => QTYPES,
      // 有等识别或失败的题、并且现在没在跑任务时，显示“识别”按钮
      // 有已识别、还没挂上知识点（也没人改过）的题
      canTag() {
        const b = this.b;
        return b && b.has_tax && !this.running &&
          b.questions.some((q) => q.status === "done" && !q.kp_edited && !q.kps.length);
      },
      canRecognize() {
        const c = this.b && this.b.qcounts;
        return c && !this.running && (c.pending || c.failed);
      },
    },
    watch: { bid() { this.load(); }, viewer() { this.view = "work"; } },
    mounted() { this.load(); window.addEventListener("keydown", this.onKey); },
    unmounted() { clearTimeout(this.timer); window.removeEventListener("keydown", this.onKey); },
    methods: {
      thumb, fix: (m) => FIX[m] || [m, ""], bcls: (s) => BSTATUS[s] || "",
      // 页面角标：有矫正图但选了原图时显示"用原图"；电子版 PDF 页显示"原样"
      badge(p) {
        if (!p.fix_method) return ["原图", ""];          // 还没生成矫正图（默认）
        if (p.fix_method === "none" || p.fix_method === "failed") return FIX[p.fix_method];
        return p.use_fixed ? FIX[p.fix_method] || [p.fix_method, ""] : ["用原图", ""];
      },
      async load() {
        clearTimeout(this.timer);
        try {
          this.b = await WQ.get(`/api/batches/${this.bid}`);
          if (this.qedit) this.qedit = this.b.questions.find((q) => q.id === this.qedit.id) || null;
          if (this.viewer >= this.b.pages.length) this.viewer = this.b.pages.length - 1;
        } catch (e) {
          WQ.toast(e.message, "error");
          if (e.status === 404) WQ.go("/batches", true);
          return;
        }
        if (this.running || this.splitting) this.timer = setTimeout(this.load, 1500);
      },
      async startConfirm() {
        try { await WQ.post(`/api/batches/${this.bid}/start`, { confirm: true }); this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async retry() {
        try { await WQ.post(`/api/batches/${this.bid}/retry`); this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async removeBatch() {
        const nq = this.b.qcounts.n;
        const r = await WQ.confirm({ title: "删除这次上传", action: "删除", danger: true,
          message: `${this.b.page_count} 页照片和选题过程会放进回收站，需要时可以找回（题库 → 回收站）。` +
            (nq ? `\n这次识别出的 ${nq} 道题默认留在题库；回收站清理后，这些题就看不了原页面，也不能重新识别、调框。` : ""),
          check: nq ? `同时删除这次的 ${nq} 道题` : "", checkHint: nq ? "勾选后题也一起进回收站，找回上传记录时一起回来" : "" });
        if (!r) return;
        try {
          await WQ.post(`/api/batches/${this.bid}/delete`, { with_questions: !!(r && r.checked) });
          const bid = this.bid;
          WQ.toast("已放进回收站", "", async () => { await WQ.post(`/api/batches/${bid}/restore`, {}); WQ.store.tick++; });
          WQ.leaveTo("/batches");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async restoreBatch() {
        try { await WQ.post(`/api/batches/${this.bid}/restore`, {}); WQ.toast("已找回"); await this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      openEdit() {
        const b = this.b;
        this.edit = {
          child_id: b.child_id || "", purpose: b.purpose, homework_date: b.homework_date || "", note: b.note,
          subject: b.subject || "",
          grade: b.grade_manual && b.grade ? `${b.grade}-${b.term || "上"}` : "auto",
        };
      },
      async saveEdit() {
        const e = this.edit;
        const body = { child_id: e.child_id || null, purpose: e.purpose, homework_date: e.homework_date || null, note: e.note,
                       subject: e.subject };
        if (e.grade === "auto") body.grade_auto = true;
        else { const [g, t] = e.grade.split("-"); body.grade = Number(g); body.term = t; }
        try {
          await WQ.put(`/api/batches/${this.bid}`, body);
          this.edit = null;
          await this.load();
          WQ.toast("已保存");
        } catch (err) { WQ.toast(err.message, "error"); }
      },
      // ---- 题目 ----
      qText(q) {
        if (q.status === "pending") return this.running ? "识别中…" : "等待识别";
        if (q.status === "failed") return "识别失败：" + q.problem;
        return q.stem || "（没有文字）";
      },
      // 按选题结果登记进题库并识别（和选题页的“完成并识别”一样）
      async syncRecognize() {
        try {
          const p = await WQ.post(`/api/batches/${this.bid}/recognize`, { dry_run: true });
          const parts = [];
          if (p.add) parts.push(`新识别 ${p.add} 题`);
          if (p.redo) parts.push(`重新识别 ${p.redo} 题（框改过或上次失败，原来的文字会被替换）`);
          if (p.restore) parts.push(`从回收站找回 ${p.restore} 题`);
          if (p.remove) parts.push(`${p.remove} 题没选上，移进回收站（可找回）`);
          if (p.changed_edited) parts.push(`${p.changed_edited} 题框改过但文字你改过，只做提醒、不重新识别`);
          // 选题没有变化：问要不要重新识别（只认失败的 / 全部再认一遍）
          if (!parts.length) { this.openRedo(); return; }
          const ok = await WQ.confirm({ title: "更新识别", action: "确定", message: parts.join("；") + "。" });
          if (!ok) return;
          const r = await WQ.post(`/api/batches/${this.bid}/recognize`, { force: true });
          if (r.started) WQ.toast(`开始识别 ${r.pending} 道题`);
          else if (r.pending && r.message) WQ.toast(`${r.message}，请到 设置 → 识别 里配置`, "error");
          else WQ.toast("题目都已识别，没有变化");
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      openRedo() {
        const failed = this.b.questions.some((q) => q.status === "failed" && !q.detached);
        this.redo = { mode: failed ? "failed" : "all", skipEdited: true };
      },
      async doRedo() {
        const ids = this.redoIds;
        if (!ids.length) return;
        try {
          const r = await WQ.post(`/api/batches/${this.bid}/recognize`, { question_ids: ids });
          this.redo = null;
          WQ.toast(`开始重新识别 ${r.questions} 道题`);
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async recognizeAll() {
        const c = this.b.qcounts;
        const n = c.pending + c.failed;
        const ok = await WQ.confirm({ title: c.pending ? "开始识别" : "重新识别失败的题", action: "识别",
          message: `${n} 道题会发给识图模型识别，每题调用一次。` });
        if (!ok) return;
        try {
          const r = await WQ.post(`/api/batches/${this.bid}/recognize`, { force: true });
          if (r.started) WQ.toast(`开始识别 ${r.pending} 道题`);
          else if (r.message) WQ.toast(r.message, "error");
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      openQ(q) { this.qedit = q; },
      joinOf(q) { const j = (this.b.joins || []).find((x) => x[0].page_id === q.page_id && x[0].grp === q.grp); return j ? j.length : 0; },
      async tagAll() {
        const n = this.b.questions.filter((q) => q.status === "done" && !q.kp_edited && !q.kps.length).length;
        const ok = await WQ.confirm({ title: "挂知识点", action: "开始",
          message: `给 ${n} 道还没有知识点的题自动挂上知识点（只发文字给模型）。手动改过知识点的题不动。` });
        if (!ok) return;
        try { await WQ.post(`/api/batches/${this.bid}/tag`, {}); WQ.toast("开始挂知识点"); await this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      // ---- 大图 ----
      // 看大图：手机后退键先关大图
      open(i) {
        this.viewer = i;
        if (!this._vb) this._vb = WQ.backPush(() => { this._vb = null; this.viewer = -1; });
      },
      close() {
        this.viewer = -1;
        if (this._vb) { const t = this._vb; this._vb = null; WQ.backPop(t); }
      },
      prev() { if (this.viewer > 0) this.viewer--; },
      next() { if (this.b && this.viewer < this.b.pages.length - 1) this.viewer++; },
      onKey(e) {
        if (this.viewer < 0 || this.edit) return;
        if (e.key === "ArrowLeft") this.prev();
        else if (e.key === "ArrowRight") this.next();
        else if (e.key === "Escape") this.close();
      },
      async pageCall(fn) {
        if (this.busy) return;
        this.busy = true;
        try { await fn(); await this.load(); } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      // 生成矫正图看看（默认只存原图，用到才生成）；生成后切到"矫正图"让人对比
      async makeFixed() {
        const p = this.page;
        await this.pageCall(() => WQ.post(`/api/pages/${p.id}/fix`, {}));
        if (this.page && this.page.fixed_hash) this.view = "alt";
      },
      // 改工作用图（很少用：矫正效果不好时改用原图）。框是按旧图切的，要重新切
      async switchWorking() {
        const p = this.page;
        const toRaw = p.use_fixed;
        const ok = await WQ.confirm({ title: toRaw ? "这一页改用原图" : "这一页改用矫正图", action: toRaw ? "用原图" : "用矫正图",
          message: `以后切题、裁切和打印都用${toRaw ? "原图" : "矫正图"}。这一页现有的框会清掉，按新图重新切题。` });
        if (!ok) return;
        this.pageCall(() => WQ.put(`/api/pages/${p.id}`, { use_fixed: !toRaw }));
      },
      pageStatus(p) {
        if (p.split_status === "pending") return ["切题中", "primary"];
        if (p.split_status === "failed") return ["切题失败", "danger"];
        if (p.split_status === "done") return [`${p.selected}/${p.questions} 题${p.split_engine === "local" ? " · 本地" : ""}`, p.selected ? "ok" : ""];
        return ["未切题", ""];
      },
      async splitAll(all) {
        if (all) {
          const ok = await WQ.confirm({ title: "整批重新切题", action: "重新切题",
            message: "每页都按自动切题结果重来，手动调整过的框会被覆盖。每页消耗一次切题额度。" });
          if (!ok) return;
        }
        try { await WQ.post(`/api/batches/${this.bid}/split`, all ? { all: true } : {}); this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      selectUrl(i) { return `#/batches/${this.bid}/select?p=${i || 0}`; },
      rotate(deg) { const p = this.page; this.pageCall(() => WQ.rotatePage(p, deg)); },
      async delPage() {
        const p = this.page;
        const nq = this.b.questions.filter((q) => q.page_id === p.id).length;
        const joined = (this.b.joins || []).some((j) => j.some((x) => x.page_id === p.id));
        const ok = await WQ.confirm({ title: "删除这一页", message: "这一页的照片会直接删除（不进回收站）。" +
          (joined ? "\n这一页上有跨页合并题的一段，删掉后这道合并会取消。" : "") +
          (nq ? `\n这一页上的 ${nq} 道题留在题库，但以后看不了原页面，也不能重新识别、调框。不想要这些题的话，到题库里删除。` : ""),
                                      action: "删除", danger: true });
        if (!ok) return;
        await this.pageCall(() => WQ.post(`/api/pages/${p.id}/delete`));
        if (!this.b.pages.length) this.close();
      },
    },
    template: `
      <div v-if="b">
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" href="#/batches" aria-label="返回"><Icon name="back"/></a>
          <h1>{{ b.homework_date || '未定日期' }} · {{ b.purpose_label }}</h1>
          <button class="btn btn-sm" v-if="!b.deleted" @click="openEdit"><Icon name="edit" small/>修改</button>
        </div>

        <div class="warn-box" v-if="b.deleted">这一批在回收站里，只能查看；找回后才能继续上传、切题、选题和识别。
          <button class="btn btn-sm" style="margin-left:8px" @click="restoreBatch">找回</button></div>
        <div class="card">
          <div class="meta-line">
            <span class="badge" :class="bcls(b.status)">{{ b.status_label }}</span>
            <span v-if="b.child_name">{{ b.child_name }}</span>
            <span v-if="b.grade_label">{{ b.grade_label }}<span class="faint" v-if="!b.grade_manual">（自动）</span></span>
            <span>{{ b.page_count }} 页</span>
            <span class="muted" v-if="b.note">{{ b.note }}</span>
          </div>
          <div v-if="running" style="margin-top:12px">
            <div class="progress"><div :style="{width: (b.task ? b.task.progress : 0) + '%'}"></div></div>
            <div class="small faint" style="margin-top:6px">{{ (b.task && b.task.status==='queued') ? '排队中' : ((b.task && b.task.message) || '处理中') }}</div>
            <div class="btn-row" style="margin-top:10px" v-if="splitDone && !b.deleted">
              <a class="btn btn-primary btn-sm" :href="selectUrl(0)"><Icon name="check" small/>先选已切好的 {{ splitDone }} 页</a></div>
          </div>
          <div v-if="b.status==='confirm' && !b.deleted" class="info-box" style="margin:12px 0 0">
            这一批里有页数较多的 PDF，确认后才开始处理。
            <div class="btn-row" style="margin-top:10px"><button class="btn btn-primary btn-sm" @click="startConfirm">确认处理</button></div>
          </div>
          <div v-if="b.status==='uploading' && !b.deleted" class="info-box" style="margin:12px 0 0">
            这一批还没开始处理（可能上传时中途关了网页）。可以接着上传、开始处理，不要了也可以删除。不会自动删除。
            <div class="btn-row" style="margin-top:10px">
              <a class="btn btn-primary btn-sm" :href="'#/upload?batch=' + b.id">接着上传 / 开始处理</a></div>
          </div>
          <template v-if="!running && !b.deleted && ['ready','partial'].includes(b.status) && b.pages.length">
            <div class="info-box" style="margin:12px 0 0" v-if="b.split && !b.split.ready && !b.counts.questions">
              切题服务还没配置好：{{ b.split.message }}。
              <a href="#/settings/services">去设置</a>
            </div>
            <div class="info-box" style="margin:12px 0 0" v-else-if="b.split && b.split.ready && !b.split.primary_ready && b.pages.some(p => p.split_status !== 'done')">
              {{ b.split.label }}现在用不了（{{ b.split.message }}），会改用{{ b.split.using }}。
              <a href="#/settings/services">去设置</a>
            </div>
            <div class="danger-box" style="margin:12px 0 0" v-if="failedPages.length">
              <div v-for="f in failedPages" :key="f.id">第 {{ f.n }} 页切题失败：{{ f.error }}</div>
            </div>
            <div class="paper-actions" style="margin-top:12px">
              <div class="act-group">
                <a class="btn" :class="b.counts.selected ? '' : 'btn-primary'" :href="selectUrl(0)" v-if="b.counts.questions || b.pages.some(p => p.split_status==='done')">
                  <Icon name="check" small/>选题（已选 {{ b.counts.selected }}/{{ b.counts.questions }} 题）</a>
                <a class="btn" v-if="unsplitIdx >= 0 && !splitting" :class="b.counts.questions ? '' : 'btn-primary'"
                   :href="selectUrl(unsplitIdx) + '&draw=1'" title="不用切题模型，自己在图上框题（题少的页更快）">自己框选</a>
                <button class="btn" v-if="b.counts.selected >= 2 || b.joins.length" @click="showMerge=true"
                        title="题目跨了两张照片：把几段拼成一道题">合并跨页题<span class="cnt" v-if="b.joins.length">{{ b.joins.length }}</span></button>
                <button class="btn" :class="b.questions.length ? '' : 'btn-primary'" v-if="b.counts.selected" @click="syncRecognize"
                        :title="b.questions.length ? '按选题结果更新题库；选题没变时可以选择重新识别' : ''">
                  {{ b.questions.length ? '更新识别' : '识别已选的 ' + b.counts.selected + ' 题' }}</button>
              </div>
              <div class="act-group" v-if="b.split && b.split.ready">
                <button class="btn" v-if="b.pages.some(p => p.split_status==='none' || p.split_status==='failed')"
                        @click="splitAll(false)">切题{{ b.pages.some(p => p.split_status==='failed') ? '（重试失败的页）' : '' }}</button>
                <button class="btn btn-ghost" v-if="b.counts.questions" @click="splitAll(true)">整批重新切题</button>
              </div>
            </div>
          </template>
          <div v-if="failedSources.length" style="margin-top:12px">
            <div class="danger-box" style="margin-bottom:8px">
              <div v-for="s in failedSources" :key="s.id">{{ s.name }}：{{ s.error }}</div>
            </div>
            <button class="btn btn-sm" v-if="!b.deleted" @click="retry"><Icon name="refresh" small/>重试失败的文件</button>
          </div>
        </div>

        <template v-if="b.questions.length">
          <div class="section-head">
            <h2>题目 <span class="faint">{{ b.qcounts.n }}</span></h2>
            <span class="badge danger" v-if="b.qcounts.failed">{{ b.qcounts.failed }} 题失败</span>
            <span class="badge warn" v-if="b.qcounts.review">{{ b.qcounts.review }} 题要看一下</span>
            <div class="spacer"></div>
            <button class="btn btn-sm" v-if="canTag && !b.deleted" @click="tagAll">挂知识点</button>
            <button class="btn btn-sm" v-if="canRecognize && !b.deleted" @click="recognizeAll">
              识别{{ b.qcounts.pending ? '' : '失败的题' }}</button>
          </div>
          <div class="info-box" style="margin:0 0 12px" v-if="b.qcounts.pending && !b.recog.ready && !running">
            识别模型还没配置好：{{ b.recog.message }}。<a href="#/settings/recog">去设置</a>
          </div>
          <div class="q-list">
            <button class="q-card" v-for="(q, i) in b.questions" :key="q.id" @click="openQ(q)">
              <div class="q-img"><img :src="q.image_hash ? thumb(q.image_hash, 480) : WQ.NOIMG" alt="" loading="lazy"></div>
              <div class="q-body">
                <div class="q-meta">
                  <b>{{ i + 1 }}</b>
                  <span v-if="q.subject">{{ q.subject }}</span><span v-if="q.qtype">{{ q.qtype }}</span>
                  <span class="badge warn" v-if="q.review">要看一下</span>
                  <span class="badge primary" v-if="joinOf(q)">跨页 {{ joinOf(q) }} 段</span>
                  <span class="badge danger" v-if="q.own_purpose==='wrong' && b.purpose!=='wrong'">记为错题</span>
                  <span class="badge purpose" v-if="q.own_purpose==='practice' && b.purpose!=='practice'">改为习题</span>
                  <span class="badge primary" v-if="q.status==='pending'">{{ running ? '识别中' : '等识别' }}</span>
                </div>
                <Stem v-if="q.status==='done'" class="q-stem" clamp :text="q.stem || '（没有文字）'"/>
                <div v-else class="q-stem" :class="{faint: q.status!=='done', danger: q.status==='failed'}">{{ qText(q) }}</div>
                <Stem class="q-opts" v-if="q.options.length" :text="q.options.join('　')"/>
                <div class="q-kps" v-if="q.kps.length">
                  <span class="kp-chip" :class="{tb: k.kind==='textbook'}" v-for="k in q.kps.slice(0,3)" :key="k.id"><span>{{ k.name }}</span></span>
                  <span class="small faint" v-if="q.kps.length > 3">+{{ q.kps.length - 3 }}</span>
                </div>
              </div>
            </button>
          </div>
          <div class="section-head" style="margin-top:20px"><h2>页面 <span class="faint">{{ b.pages.length }}</span></h2></div>
        </template>

        <div class="page-grid" v-if="b.pages.length">
          <button class="page-card" v-for="(p, i) in b.pages" :key="p.id" @click="open(i)">
            <div class="page-img">
              <img :src="thumb(p.hash, 480)" alt="" loading="lazy">
            </div>
            <div class="page-foot">
              <span class="small">第 {{ i + 1 }} 页</span>
              <span class="badge" :class="pageStatus(p)[1]">{{ pageStatus(p)[0] }}</span>
            </div>
          </button>
        </div>
        <div class="list" v-else-if="!running && b.status !== 'confirm' && b.status !== 'uploading'" style="margin-top:12px">
          <div class="list-empty">没有页面</div></div>

        <div class="q-group q-danger-zone" style="margin-top:24px" v-if="!b.deleted">
          <div class="q-group-head">其他操作<span class="faint">点了会先确认</span></div>
          <div class="q-zone-row">
            <button class="btn btn-danger btn-sm" @click="removeBatch"><Icon name="trash" small/>删除这次上传</button>
            <span class="small faint">放进回收站，可以找回；题默认留在题库</span></div>
        </div>

        <!-- 大图 -->
        <div class="viewer" v-if="page">
          <div class="viewer-top">
            <span>第 {{ viewer + 1 }} / {{ b.pages.length }} 页</span>
            <span class="badge" :class="badge(page)[1]" v-if="view==='work'">{{ badge(page)[0] }}</span>
            <span class="badge" v-else>只看</span>
            <div class="spacer"></div>
            <button class="btn btn-ghost btn-icon viewer-btn" @click="close" aria-label="关闭"><Icon name="close"/></button>
          </div>
          <div class="viewer-body">
            <button class="viewer-nav left" @click="prev" :disabled="viewer===0" aria-label="上一页"><Icon name="left"/></button>
            <img :src="thumb(viewHash, 1600)" :key="viewHash" alt="">
            <button class="viewer-nav right" @click="next" :disabled="viewer===b.pages.length-1" aria-label="下一页"><Icon name="chevron"/></button>
          </div>
          <div class="viewer-bar">
            <div class="vb-group">
            <div class="segmented dark" v-if="page.fixed_hash">
              <button :class="{active: view==='work'}" @click="view='work'">{{ viewNames[0] }}</button>
              <button :class="{active: view==='alt'}" @click="view='alt'">{{ viewNames[1] }}</button>
            </div>
            <a class="btn viewer-btn" v-if="!b.deleted" :href="selectUrl(viewer)" aria-label="选题" title="选题"><Icon name="check"/><span>选题</span></a>
            <button class="btn viewer-btn" v-if="!b.deleted && !page.fixed_hash && !page.fix_method" @click="makeFixed" :disabled="busy"
                    title="自动拉正、去阴影，生成后可以对比，觉得好再改用矫正图">
              <Icon name="image"/><span>{{ busy ? '生成中…' : '生成矫正图' }}</span></button>
            <button class="btn viewer-btn" v-if="!b.deleted && page.fixed_hash" @click="switchWorking" :disabled="busy"
                    :title="page.use_fixed ? '这一页改用原图切题、打印' : '这一页改用矫正图切题、打印'">
              <Icon name="image"/><span>{{ page.use_fixed ? '用原图' : '用矫正图' }}</span></button>
            </div>
            <div class="vb-group" v-if="!b.deleted">
            <button class="btn viewer-btn" @click="rotate(270)" :disabled="busy" aria-label="左转" title="左转"><Icon name="rotl"/><span class="lbl">左转</span></button>
            <button class="btn viewer-btn" @click="rotate(90)" :disabled="busy" aria-label="右转" title="右转"><Icon name="rotr"/><span class="lbl">右转</span></button>
            <button class="btn viewer-btn" @click="delPage" :disabled="busy" aria-label="删除这一页" title="删除这一页"><Icon name="trash"/><span class="lbl">删除</span></button>
            </div>
          </div>
        </div>

        <Modal :show="!!edit" title="修改这一批" @close="edit=null">
          <template v-if="edit">
            <div class="field" v-if="store.children.length"><label>孩子</label>
              <select class="select" v-model="edit.child_id">
                <option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option>
              </select></div>
            <div class="field"><label>用途</label>
              <div class="segmented">
                <button type="button" :class="{active: edit.purpose==='wrong'}" @click="edit.purpose='wrong'">错题</button>
                <button type="button" :class="{active: edit.purpose==='practice'}" @click="edit.purpose='practice'">习题</button>
              </div></div>
            <div class="field"><label>作业日期</label><input class="input" type="date" v-model="edit.homework_date"></div>
            <div class="field"><label>年级学期</label>
              <select class="select" v-model="edit.grade">
                <option value="auto">自动（按入学年份和作业日期）</option>
                <option v-for="g in gradeOpts" :key="g.value" :value="g.value">{{ g.label }}</option>
              </select></div>
            <div class="field"><label>学科</label>
              <select class="select" v-model="edit.subject">
                <option value="">自动（每道题由识别判断）</option>
                <option v-for="s in subjects" :key="s" :value="s">{{ s }}</option>
              </select></div>
            <div class="field"><label>备注</label><input class="input" v-model="edit.note" maxlength="200"></div>
          </template>
          <template #foot>
            <button class="btn" @click="edit=null">取消</button>
            <button class="btn btn-primary" @click="saveEdit">保存</button>
          </template>
        </Modal>

        <Modal :show="!!redo" title="重新识别" @close="redo=null">
          <template v-if="redo">
            <p class="muted" style="margin:0 0 12px">选题没有变化，题目都已识别过。要重新识别的话，选一下范围：</p>
            <div class="radio-list">
              <label class="check-row" :class="{disabled: !redoInfo.failed}"><input type="radio" value="failed" v-model="redo.mode" :disabled="!redoInfo.failed">
                <span>只识别失败的题<span class="small faint"><br>{{ redoInfo.failed ? redoInfo.failed + ' 道题上次没认出来' : '没有失败的题' }}</span></span></label>
              <label class="check-row"><input type="radio" value="all" v-model="redo.mode">
                <span>全部重新识别<span class="small faint"><br>这一批 {{ redoInfo.all }} 道题全部再认一遍，原来的文字会被替换</span></span></label>
            </div>
            <label class="check-row" style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line)">
              <input type="checkbox" v-model="redo.skipEdited">
              <span>跳过你改过文字的题<span class="small faint"><br>{{ redoInfo.edited ? '这次范围里有 ' + redoInfo.edited + ' 道题你改过' : '这次范围里没有你改过的题' }}；不勾的话你改的内容会被覆盖</span></span></label>
            <div class="info-box" style="margin:14px 0 0">会调用识图模型 <b>{{ redoIds.length }}</b> 次（每题一次）。自动挂的知识点也会重新挂，手动改过的不动。</div>
          </template>
          <template #foot>
            <button class="btn" @click="redo=null">取消</button>
            <button class="btn btn-primary" :disabled="!redoIds.length" @click="doRedo">重新识别 {{ redoIds.length }} 题</button>
          </template>
        </Modal>

        <MergeDialog :show="showMerge" :bid="bid" @close="showMerge=false" @saved="load"/>

        <QuestionModal :q="qedit" :has-tax="b.has_tax" :child-id="b.child_id || ''" :busy="running"
                       :page-url="qedit ? selectUrl(b.pages.findIndex((p) => p.id === qedit.page_id)) : ''"
                       @close="qedit=null" @changed="load"/>
      </div>`,
  };
})();
