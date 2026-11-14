/* 选题：逐页查看切出的框，点框选中/取消；"调整"模式下可以移动、改大小、新建、合并、拆开、删除 */
(function () {
  const DRAG_START = 6;          // 拖动超过这么多像素才算拖，不然算点击
  const MIN = 0.012;             // 框的最小边长（相对）
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  WQ.pages.Select = {
    data() {
      return {
        b: null, finishing: false, idx: 0, mode: "pick", view: "work", zoom: false, busy: false,
        active: null, marked: [], drawing: false, drag: null, draft: null, timer: null, assigning: false, hideBoxes: false,
      };
    },
    computed: {
      bid() { return WQ.store.route.parts[1]; },
      page() { return this.b ? this.b.pages[this.idx] : null; },
      // 当前显示的图：工作用图，或"另一张"（原图/矫正图）只看
      showAlt() { return this.view === "alt" && this.page && this.page.fixed_hash; },
      imgHash() {
        const p = this.page;
        if (!p) return "";
        if (!this.showAlt) return p.hash;
        return p.use_fixed ? p.raw_hash : p.fixed_hash;
      },
      imgSize() {
        const p = this.page;
        if (!p) return [3, 4];
        const alt = this.showAlt ? !p.use_fixed : p.use_fixed;
        return (alt ? p.fixed_size : p.raw_size) || [p.width || 3, p.height || 4];
      },
      viewLabel() { const p = this.page; return p && p.use_fixed ? ["矫正图", "原图"] : ["原图", "矫正图"]; },
      boxes() {
        const p = this.page;
        if (!p) return [];
        const list = (this.draft ? p.boxes.map((x) => (x.id === this.draft.id ? { ...x, ...this.draft } : x)) : p.boxes)
          .filter((x) => x.role !== "answer");
        if (!this.showAlt) return list;
        return list.filter((x) => x.alt).map((x) => ({ ...x, x: x.alt[0], y: x.alt[1], w: x.alt[2], h: x.alt[3] }));
      },
      // 叠放次序：小框在上（大框套小框时小框也点得到），插图框在题目框上面
      zOf() {
        const list = this.boxes.slice().sort((a, b) => b.w * b.h - a.w * a.h);
        return Object.fromEntries(list.map((x, i) => [x.id, 1 + i + (x.role === "figure" ? 1000 : 0)]));
      },
      // 当前框（画在最上层的只有边框和四个角，框里面不挡住小框）
      activeShown() { return this.boxes.find((x) => x.id === this.active) || null; },
      // 跨页合并：哪一段属于哪道合并题（"页:题号" -> {head, k 第几段, n 共几段}）
      jmap() {
        const out = {};
        for (const j of (this.b && this.b.joins) || []) {
          j.forEach((x, k) => { out[x.page_id + ":" + x.grp] = { k, n: j.length, head: j[0] }; });
        }
        return out;
      },
      // 本页的题号（按 grp 顺序编 1、2、3…）
      numbers() {
        const g = [...new Set((this.page ? this.page.boxes : []).filter((x) => x.role === "question").map((x) => x.grp))];
        g.sort((a, b) => a - b);
        return Object.fromEntries(g.map((v, i) => [v, i + 1]));
      },
      firstOfGroup() {
        const seen = {}, out = {};
        for (const x of this.boxes) if (x.role === "question" && !seen[x.grp]) { seen[x.grp] = 1; out[x.id] = true; }
        return out;
      },
      selectedTotal() { return this.b ? this.b.pages.reduce((s, p) => s + (p.selected || 0), 0) : 0; },
      activeBox() { return this.page && this.page.boxes.find((x) => x.id === this.active); },
      markedGroups() {
        const p = this.page;
        if (!p) return [];
        return [...new Set(p.boxes.filter((x) => this.marked.includes(x.id)).map((x) => x.grp))];
      },
      canUngroup() {
        const a = this.activeBox;
        return a && this.page.boxes.filter((x) => x.grp === a.grp && x.role === "question").length > 1;
      },
      splitting() { return this.page && this.page.split_status === "pending"; },
      // 这一页还没切过题（上传时选了“先不切题”，或者切题失败）：可以切题，也可以自己框
      unsplit() {
        const p = this.page;
        return !!p && !this.b.deleted && !this.processing && !p.boxes.length && ["none", "failed"].includes(p.split_status);
      },
      // 这一批还在处理（存图、切题）：切好的页可以先选，全部切完才能“完成并识别”
      processing() {
        const b = this.b;
        return !!b && (["queued", "processing"].includes(b.status) || (b.task && b.task.type === "batch.process" &&
                       ["queued", "running"].includes(b.task.status)));
      },
    },
    watch: {
      idx() { this.reset(); },
      showAlt(v) { if (v && this.mode === "adjust") this.mode = "pick"; },
      bid() { this.idx = 0; this.b = null; this.load(); },      // 直接换到另一批的选题页：重新载入
    },
    mounted() {
      const q = new URLSearchParams(location.hash.split("?")[1] || "");
      this.idx = Number(q.get("p") || 0);
      // 从上传记录点“自己框选”进来：直接进入画框
      this.load().then(() => { if (q.get("draw") && this.page && !this.page.boxes.length) this.startDraw(); });
      window.addEventListener("keydown", this.onKey);
    },
    unmounted() { clearTimeout(this.timer); window.removeEventListener("keydown", this.onKey); },
    methods: {
      async finish() {
        // 选题页决定哪些题进题库：先看看会移出几道，再登记并开始识别
        this.finishing = true;
        try {
          const p = await WQ.post(`/api/batches/${this.bid}/recognize`, { dry_run: true });
          const parts = [];
          if (p.add) parts.push(`新识别 ${p.add} 题`);
          if (p.redo) parts.push(`重新识别 ${p.redo} 题（框改过或上次失败，原来的文字会被替换）`);
          if (p.restore) parts.push(`从回收站找回 ${p.restore} 题`);
          if (p.remove) parts.push(`${p.remove} 题没选上，移进回收站（可找回）`);
          if (p.changed_edited) parts.push(`${p.changed_edited} 题框改过但文字你改过，只做提醒、不重新识别`);
          // 只有新题时直接开始；要重新识别或移出时先确认
          if (p.redo || p.remove || p.changed_edited) {
            const ok = await WQ.confirm({ title: "完成并识别", action: "确定", message: parts.join("；") + "。" });
            if (!ok) { this.finishing = false; return; }
          }
          const r = await WQ.post(`/api/batches/${this.bid}/recognize`, {});
          if (r.started) WQ.toast(`开始识别 ${r.pending} 道题`);
          else if (r.pending && r.message) WQ.toast(`已登记 ${r.pending} 道题，${r.message}，配置好后在这一批里点“识别”`, "error");
          WQ.leaveTo(`/batches/${this.bid}`);        // 不留选题页的历史：后退不再回到选题编辑
        } catch (e) { WQ.toast(e.message, "error"); }
        this.finishing = false;
      },
      thumb: (h, w) => `/api/files/${h}/thumb?w=${w}`,
      reset() { this.active = null; this.marked = []; this.drawing = false; this.draft = null; this.view = "work"; this.assigning = false; },
      async load() {
        clearTimeout(this.timer);
        try {
          this.b = await WQ.get(`/api/batches/${this.bid}`);
          if (this.idx >= this.b.pages.length) this.idx = Math.max(0, this.b.pages.length - 1);
        } catch (e) { WQ.toast(e.message, "error"); return; }
        if (this.processing || this.b.pages.some((p) => p.split_status === "pending")) this.timer = setTimeout(this.refresh, 2000);
      },
      // 后台还在切题时定时刷新：只更新还没切好的页和新出来的页，正在选的页不动（免得打断操作）
      async refresh() {
        clearTimeout(this.timer);
        let nb;
        try { nb = await WQ.get(`/api/batches/${this.bid}`); } catch (e) { this.timer = setTimeout(this.refresh, 4000); return; }
        const old = Object.fromEntries(this.b.pages.map((p) => [p.id, p]));
        nb.pages = nb.pages.map((p) => (old[p.id] && old[p.id].split_status === "done" && p.split_status === "done" ? old[p.id] : p));
        this.b = nb;
        if (this.processing || nb.pages.some((p) => p.split_status === "pending")) this.timer = setTimeout(this.refresh, 2000);
      },
      setPage(p) { this.b.pages.splice(this.idx, 1, p); },
      async call(fn) {
        if (this.busy) return;
        this.busy = true;
        try { this.setPage(await fn()); } catch (e) { WQ.toast(e.message, "error"); await this.load(); }
        this.busy = false;
      },
      go(d) {
        const n = this.idx + d;
        if (this.b && n >= 0 && n < this.b.pages.length) this.idx = n;
      },
      onKey(e) {
        if (e.target.tagName === "INPUT" || document.querySelector(".modal-mask")) return;
        if (e.key === "ArrowLeft") this.go(-1);
        else if (e.key === "ArrowRight") this.go(1);
        else if ((e.key === "Delete" || e.key === "Backspace") && this.mode === "adjust" && this.active) this.del();
        else if (e.key === "Escape") this.assigning = false;
      },
      // 插图标出属于第几题："图·3"；还没归到任何题的只写"图"
      num(x) {
        if (x.role === "figure") return this.numbers[x.grp] ? "图·" + this.numbers[x.grp] : "图";
        const j = this.jmap[this.page.id + ":" + x.grp];
        // 跨页合并：开头那段写“3·跨页”，后面几段写“接上”
        if (j) return j.k === 0 ? this.numbers[x.grp] + "·跨页" : "接上·" + (j.k + 1);
        return this.numbers[x.grp];
      },
      joinOf(x) { return this.page ? this.jmap[this.page.id + ":" + x.grp] : null; },

      // ---------- 选题 ----------
      toggle(x) {
        if (this.b.deleted) return;
        const sel = !x.selected;
        const p = this.page;
        p.boxes.forEach((y) => { if (y.grp === x.grp && y.role !== "answer") y.selected = sel; });   // 先改界面
        // 跨页合并的题：几段一起选中或取消（别的页也要刷新）
        if (this.joinOf(x)) this.call(async () => { await WQ.post(`/api/pages/${p.id}/select`, { grp: x.grp, selected: sel }); await this.load(); return this.page; });
        else this.call(() => WQ.post(`/api/pages/${p.id}/select`, { grp: x.grp, selected: sel }));
      },
      selectAll(sel) { const p = this.page; this.call(() => WQ.post(`/api/pages/${p.id}/select`, { selected: sel })); },

      // ---------- 调整：指针操作 ----------
      pos(e) {
        const r = this.$refs.canvas.getBoundingClientRect();
        return { x: clamp((e.clientX - r.left) / r.width, 0, 1), y: clamp((e.clientY - r.top) / r.height, 0, 1) };
      },
      boxDown(e, x, handle) {
        if (this.showAlt) return;
        if (this.mode === "adjust" && this.drawing) return;   // 新建框时，按在已有框上也是画新框（交给画布处理）
        if (this.mode === "pick") {
          this.drag = { kind: "tap", box: x, sx: e.clientX, sy: e.clientY };
          return;
        }
        e.preventDefault();
        e.stopPropagation();
        e.target.setPointerCapture && e.target.setPointerCapture(e.pointerId);
        this.drag = { kind: handle ? "resize" : "move", handle, box: x, start: this.pos(e), orig: { x: x.x, y: x.y, w: x.w, h: x.h },
                      sx: e.clientX, sy: e.clientY, moved: false };
      },
      canvasDown(e) {
        if (this.mode !== "adjust" || !this.drawing || this.showAlt) return;
        e.preventDefault();
        e.target.setPointerCapture && e.target.setPointerCapture(e.pointerId);
        const p = this.pos(e);
        this.drag = { kind: "draw", start: p, moved: false, sx: e.clientX, sy: e.clientY };
        this.draft = { id: "__new__", x: p.x, y: p.y, w: 0, h: 0 };
      },
      onMove(e) {
        const d = this.drag;
        if (!d || d.kind === "tap") return;
        if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < DRAG_START) return;
        d.moved = true;
        e.preventDefault();
        const p = this.pos(e);
        if (d.kind === "draw") {
          this.draft = { id: "__new__", x: Math.min(p.x, d.start.x), y: Math.min(p.y, d.start.y),
                         w: Math.abs(p.x - d.start.x), h: Math.abs(p.y - d.start.y) };
          return;
        }
        const o = d.orig, dx = p.x - d.start.x, dy = p.y - d.start.y;
        let { x, y, w, h } = o;
        if (d.kind === "move") {
          x = clamp(o.x + dx, 0, 1 - o.w); y = clamp(o.y + dy, 0, 1 - o.h);
        } else {
          let x1 = o.x + o.w, y1 = o.y + o.h;
          if (d.handle.includes("l")) x = clamp(o.x + dx, 0, x1 - MIN);
          if (d.handle.includes("r")) x1 = clamp(x1 + dx, o.x + MIN, 1);
          if (d.handle.includes("t")) y = clamp(o.y + dy, 0, y1 - MIN);
          if (d.handle.includes("b")) y1 = clamp(y1 + dy, o.y + MIN, 1);
          w = x1 - x; h = y1 - y;
        }
        this.draft = { id: d.box.id, x, y, w, h };
      },
      onUp(e) {
        const d = this.drag;
        this.drag = null;
        if (!d) return;
        if (d.kind === "tap") {
          if (Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < DRAG_START) this.toggle(d.box);
          return;
        }
        const p = this.page;
        if (d.kind === "draw") {
          const r = this.draft;
          this.draft = null;
          if (!d.moved || r.w < MIN || r.h < MIN) return;
          this.drawing = false;
          this.call(() => WQ.post(`/api/pages/${p.id}/boxes`, { x: r.x, y: r.y, w: r.w, h: r.h }));
          return;
        }
        if (!d.moved && this.assigning) {     // 改归属：点的是题目框，就把当前插图归到这道题
          this.draft = null;
          const fig = this.activeBox;
          this.assigning = false;
          if (fig && d.box.role === "question" && d.box.grp !== fig.grp) {
            this.call(() => WQ.put(`/api/boxes/${fig.id}`, { grp: d.box.grp }));
            WQ.toast(`已归到第 ${this.numbers[d.box.grp]} 题`);
          } else if (fig && d.box.role !== "question") WQ.toast("要点题目框，不是插图框", "error");
          return;
        }
        if (!d.moved) {      // 调整模式下点一下：设为当前框，并加入/移出"待合并"
          this.draft = null;
          // 几个框叠在一起：点的位置在当前框里，就换成这个位置的下一层框（一层层往下，到底再回到最上面）
          const pt = this.pos(e);
          const under = this.boxes.filter((x) => pt.x >= x.x && pt.x <= x.x + x.w && pt.y >= x.y && pt.y <= x.y + x.h)
            .sort((a, b) => this.zOf[b.id] - this.zOf[a.id]);
          const k = under.findIndex((x) => x.id === this.active);
          if (under.length > 1 && k >= 0) {
            const next = under[(k + 1) % under.length];
            this.marked = this.marked.filter((i) => i !== this.active);
            this.active = next.id;
            if (!this.marked.includes(next.id)) this.marked.push(next.id);
            return;
          }
          this.active = d.box.id;
          const i = this.marked.indexOf(d.box.id);
          if (i >= 0) this.marked.splice(i, 1); else this.marked.push(d.box.id);
          return;
        }
        const r = this.draft;
        this.active = d.box.id;
        this.call(async () => {
          const res = await WQ.put(`/api/boxes/${d.box.id}`, { x: r.x, y: r.y, w: r.w, h: r.h });
          this.draft = null;
          return res;
        });
      },

      // ---------- 调整：工具栏 ----------
      // ---------- 旋转、清空 ----------
      async rotate(deg) {
        if (this.busy) return;
        this.busy = true;
        try {
          const r = await WQ.rotatePage(this.page, deg);
          if (r) { this.reset(); await this.load(); }
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      async clearPage() {
        const p = this.page;
        const nq = (this.b.questions || []).filter((q) => q.page_id === p.id).length;
        const ok = await WQ.confirm({ title: "清空这一页的框", action: "清空", danger: true,
          message: `这一页的 ${p.boxes.length} 个框会全部删掉，之后可以手动重画，或点“恢复自动结果”。` +
            (this.pageJoined() ? "\n这一页上有跨页合并题的一段，清空后这道合并会取消。" : "") +
            (nq ? `\n这一页已经识别进题库的 ${nq} 道题，点“完成并识别”时会移进回收站（可以找回）。` : "") });
        if (!ok) return;
        this.reset();
        this.call(() => WQ.post(`/api/pages/${p.id}/clear`, {}));
      },
      pageJoined() { return (this.b.joins || []).some((j) => j.some((x) => x.page_id === this.page.id)); },
      setMode(m) { this.mode = m; this.active = null; this.marked = []; this.drawing = false; this.assigning = false; },
      merge() {
        const p = this.page;
        this.call(() => WQ.post(`/api/pages/${p.id}/merge`, { box_ids: this.marked.slice() }));
        this.marked = [];
      },
      ungroup() { const p = this.page, g = this.activeBox.grp; this.call(() => WQ.post(`/api/pages/${p.id}/ungroup`, { grp: g })); },
      flipRole() {
        const a = this.activeBox;
        this.call(() => WQ.put(`/api/boxes/${a.id}`, { role: a.role === "figure" ? "question" : "figure" }));
      },
      async del() {
        const a = this.activeBox;
        if (!a) return;
        if (a.role === "question" && this.joinOf(a) && this.page.boxes.filter((y) => y.grp === a.grp && y.role === "question").length === 1) {
          const ok = await WQ.confirm({ title: "删除这个框", action: "删除", danger: true,
            message: "这一段属于一道跨页合并题，删掉后这道合并会取消（开头那段变回单独的题）。" });
          if (!ok) return;
        }
        this.active = null;
        this.marked = this.marked.filter((i) => i !== a.id);
        this.call(() => WQ.post(`/api/boxes/${a.id}/delete`));
      },
      startDraw() { this.view = "work"; this.setMode("adjust"); this.drawing = true; this.hideBoxes = false; },
      // 整页当一题：一页一道大题时，点一下整页框成一个题框
      wholePage() { this.call(() => WQ.post(`/api/pages/${this.page.id}/boxes`, { x: 0.01, y: 0.01, w: 0.98, h: 0.98 })); },
      async splitThis() {
        try {
          await WQ.post(`/api/batches/${this.bid}/split`, { page_ids: [this.page.id] });
          this.reset();
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async resplit() {
        const ok = await WQ.confirm({ title: "重新切这一页", action: "重新切题",
          message: "会按自动切题的结果重来，这一页手动调整过的框会被覆盖。每次消耗一次切题额度。" +
            (this.pageJoined() ? "\n这一页上有跨页合并题的一段，重新切题后这道合并会取消。" : "") });
        if (!ok) return;
        try {
          await WQ.post(`/api/batches/${this.bid}/split`, { page_ids: [this.page.id] });
          this.reset();
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div v-if="b" class="select-page" @pointermove="onMove" @pointerup="onUp" @pointercancel="onUp">
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" :href="'#/batches/' + bid" aria-label="返回"><Icon name="back"/></a>
          <h1>选题</h1>
          <button class="btn btn-primary btn-sm" v-if="!b.deleted" :disabled="finishing || processing" @click="finish">{{ processing ? '还在切题…' : '完成并识别' }}</button>
        </div>

        <div class="list-empty card" v-if="!b.pages.length">这一批没有页面</div>
        <template v-else>
          <div class="warn-box" v-if="b.deleted">这一批在回收站里，只能查看。到上传记录里找回后才能选题、调框。</div>
          <div class="select-tools" v-if="!b.deleted">
            <div class="segmented seg-sm">
              <button :class="{active: mode==='pick'}" @click="setMode('pick')">选题</button>
              <button :class="{active: mode==='adjust'}" @click="setMode('adjust')" :disabled="showAlt">调整</button>
            </div>
            <div class="grow"></div>
            <template v-if="mode==='pick'">
              <button class="btn btn-sm" @click="selectAll(true)" :disabled="busy">全选</button>
              <button class="btn btn-sm" @click="selectAll(false)" :disabled="busy">全不选</button>
            </template>
          </div>
          <div class="select-tools tool-panel" v-if="mode==='adjust'">
            <div class="act-group">
              <button class="btn btn-sm" :class="{'btn-active': drawing}" @click="drawing=!drawing; active=null">
                <Icon name="plus" small/>{{ drawing ? '在图上拖出框' : '新建框' }}</button></div>
            <div class="act-group">
              <button class="btn btn-sm" :disabled="busy || markedGroups.length < 2" @click="merge">合并{{ markedGroups.length > 1 ? ' ' + markedGroups.length + ' 题' : '' }}</button>
              <button class="btn btn-sm" :disabled="busy || !canUngroup" @click="ungroup">拆开</button></div>
            <div class="act-group">
              <button class="btn btn-sm" :disabled="busy || !activeBox" @click="flipRole">{{ activeBox && activeBox.role==='figure' ? '设为题目' : '设为插图' }}</button>
              <button class="btn btn-sm" v-if="activeBox && activeBox.role==='figure'" :class="{'btn-active': assigning}" :disabled="busy"
                      @click="assigning = !assigning">{{ assigning ? '点要归到的那道题…' : '改归属' }}</button></div>
            <div class="act-group">
              <button class="btn btn-sm" :disabled="busy || !activeBox" @click="del"><Icon name="trash" small/>删除</button>
              <button class="btn btn-sm" @click="clearPage" :disabled="busy || !page.boxes.length">清空本页</button>
              <button class="btn btn-sm btn-ghost" @click="resplit" :disabled="busy">恢复自动结果</button></div>
          </div>
          <p class="small faint hint-line" v-if="hideBoxes">框藏起来了，只看照片。点上面的“显示框”恢复。</p>
          <p class="small faint hint-line" v-else-if="mode==='adjust' && assigning">点一下这张插图要归到的那道题的题目框。</p>
          <p class="small faint hint-line" v-else-if="mode==='adjust'">点框设为当前框（再点可同时选几个用来合并），拖动移动，拖四个角改大小。
            几个框叠在一起时，在当前框上再点一下，换成下面那个框。
            题目框只框文字，图另外框出来“设为插图”，会自动归到同一栏上方最近的那道题，标成“图·题号”。</p>
          <p class="small faint hint-line" v-else-if="showAlt">正在看{{ viewLabel[1] }}（只看），框按换算后的位置显示。</p>

          <div class="canvas-box">
          <!-- 图片上方的一行：左边是没切过题的页能做的事，右边是看图用的按钮（不再盖在图上，免得挡住画框） -->
          <div class="canvas-bar">
            <template v-if="unsplit">
              <button class="btn btn-sm" v-if="b.split && b.split.ready" :disabled="busy" @click="splitThis">切这一页</button>
              <button class="btn btn-sm" :class="{'btn-active': mode==='adjust' && drawing}" :disabled="busy" @click="startDraw">自己框选</button>
              <button class="btn btn-sm" :disabled="busy" @click="wholePage" title="一页一道大题：整页框成一个题框">整页当一题</button>
            </template>
            <span class="grow"></span>
            <button class="bar-btn" v-if="!b.deleted" @click="rotate(270)" :disabled="busy || splitting" title="向左转" aria-label="向左转"><Icon name="rotl" small/></button>
            <button class="bar-btn" v-if="!b.deleted" @click="rotate(90)" :disabled="busy || splitting" title="向右转" aria-label="向右转"><Icon name="rotr" small/></button>
            <button class="bar-btn" v-if="page.fixed_hash" :class="{on: view==='alt'}" @click="view = view==='alt' ? 'work' : 'alt'"
                    :title="'查看' + viewLabel[1]">{{ view==='alt' ? '看' + viewLabel[0] : '看' + viewLabel[1] }}</button>
            <button class="bar-btn" :class="{on: hideBoxes}" @click="hideBoxes=!hideBoxes; drawing=false"
                    :title="hideBoxes ? '重新显示框' : '先把框藏起来，看清原来的作答痕迹'">{{ hideBoxes ? '显示框' : '隐藏框' }}</button>
            <button class="bar-btn" :class="{on: zoom}" @click="zoom=!zoom">{{ zoom ? '缩小' : '放大' }}</button>
          </div>
          <div class="canvas-wrap" :class="{zoomed: zoom}">
            <div class="canvas" ref="canvas" :class="{drawing: mode==='adjust' && drawing}"
                 :style="{aspectRatio: imgSize[0] + ' / ' + imgSize[1], '--ar': imgSize[0] / imgSize[1]}" @pointerdown="canvasDown">
              <img :src="thumb(imgHash, 1600)" :key="imgHash" alt="" draggable="false">
              <template v-if="!hideBoxes">
              <div v-for="x in boxes" :key="x.id" class="box"
                   :class="[x.role, {sel: x.selected, act: x.id===active, marked: marked.includes(x.id), adjust: mode==='adjust' && !showAlt}]"
                   :style="{left: x.x*100+'%', top: x.y*100+'%', width: x.w*100+'%', height: x.h*100+'%', zIndex: zOf[x.id]}"
                   @pointerdown="boxDown($event, x)">
                <span class="box-num">
                  <Icon name="check" small v-if="x.selected && x.role==='question' && firstOfGroup[x.id]"/>{{ num(x) }}</span>
              </div>
              <!-- 当前框的边框和四个角：放在最上层，但框里面点得透 -->
              <div v-if="mode==='adjust' && activeShown && !showAlt" class="box-act-ring"
                   :style="{left: activeShown.x*100+'%', top: activeShown.y*100+'%', width: activeShown.w*100+'%', height: activeShown.h*100+'%'}">
                <i v-for="hd in ['tl','tr','bl','br']" :key="hd" class="handle" :class="hd"
                   @pointerdown="boxDown($event, activeShown, hd)"></i>
              </div>
              </template>
              <div v-if="draft && draft.id==='__new__'" class="box question act"
                   :style="{left: draft.x*100+'%', top: draft.y*100+'%', width: draft.w*100+'%', height: draft.h*100+'%'}"></div>
              <template v-if="!hideBoxes">
              <div class="canvas-msg" v-if="splitting || (processing && page.split_status === 'none')">切题中…</div>
              <div class="canvas-msg" v-else-if="page.split_status==='failed'">切题失败：{{ page.split_error }}</div>
              <div class="canvas-msg" v-else-if="unsplit && !drawing">这一页还没切题：点上面的“自己框选”在图上拖出题框，或者“切这一页”</div>
              <div class="canvas-msg" v-else-if="!page.boxes.length && !showAlt && !b.deleted && !drawing">没有切出题目。可以点“调整”→“新建框”手动框选</div>
              </template>
            </div>
          </div>
          </div>

          <div class="select-foot">
            <button class="btn btn-icon" @click="go(-1)" :disabled="idx===0" aria-label="上一页"><Icon name="left"/></button>
            <div class="grow center">
              <div><b>第 {{ idx + 1 }} / {{ b.pages.length }} 页</b> · 本页已选 {{ page.selected || 0 }}/{{ page.questions || 0 }} 题</div>
              <div class="small muted">本批已选 {{ selectedTotal }} 题<span v-if="page.split_engine==='local' && page.split_status==='done'"> · 本地切题，框可能要调整</span></div>
            </div>
            <button class="btn btn-icon" @click="go(1)" :disabled="idx===b.pages.length-1" aria-label="下一页"><Icon name="chevron"/></button>
          </div>
        </template>
      </div>`,
  };
})();
