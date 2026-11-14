/* 练习卷：版面选项（组卷和修改共用）、卷子列表、卷子详情（预览、题目顺序、重新生成、下载） */
(function () {
  const C = WQ.components;
  const thumb = (h, w) => `/api/files/${h}/thumb?w=${w || 480}`;
  const MODES = [["text", "文字重排"], ["image", "原题截图"]];
  const COLS = [[1, "单栏"], [2, "双栏"]];
  const SPACES = [["none", "不留"], ["small", "少留"], ["auto", "自动"], ["large", "多留"]];
  const FONTS = [["small", "小"], ["medium", "中"], ["large", "大"]];
  const STATUS = { draft: "未生成", rendering: "生成中", ready: "已生成", failed: "生成失败" };

  // 表单数据 <-> 接口数据
  WQ.paperForm = function (p, layout) {
    return {
      title: p ? p.title : "", subject: p ? p.subject : "",
      grade: p && p.grade ? `${p.grade}-${p.term || "上"}` : "",
      layout: Object.assign({ mode: "text", columns: 1, space: "auto", font: "medium" }, layout || (p && p.layout) || {}),
    };
  };
  WQ.paperBody = function (f) {
    const [g, t] = f.grade ? f.grade.split("-") : [null, ""];
    return { title: f.title.trim(), subject: f.subject, grade: g ? Number(g) : null, term: t || "", layout: f.layout };
  };

  C.PaperOptions = {
    props: { f: Object, subjects: Array, auto: Boolean },
    computed: {
      grades: () => WQ.gradeOptions(), modes: () => MODES, cols: () => COLS, spaces: () => SPACES, fonts: () => FONTS,
    },
    template: `
      <div>
        <div class="field"><label>标题</label>
          <input class="input" v-model="f.title" maxlength="60" :placeholder="auto ? '不填就用“学科错题练习 + 日期”' : ''"></div>
        <div class="form-grid" style="margin-bottom:14px">
          <div class="field"><label>学科</label>
            <select class="select" v-model="f.subject">
              <option value="">{{ auto ? '按题目自动' : '不写' }}</option>
              <option v-for="s in subjects" :key="s" :value="s">{{ s }}</option></select></div>
          <div class="field"><label>年级</label>
            <select class="select" v-model="f.grade">
              <option value="">{{ auto ? '按题目自动' : '不写' }}</option>
              <option v-for="g in grades" :key="g.value" :value="g.value">{{ g.label }}</option></select></div>
        </div>
        <div class="field"><label>题目显示</label>
          <div class="segmented"><button type="button" v-for="m in modes" :key="m[0]" :class="{active: f.layout.mode===m[0]}"
            @click="f.layout.mode=m[0]">{{ m[1] }}</button></div>
          <span class="hint">{{ f.layout.mode==='text' ? '按识别的文字重新排版，整齐；没识别好、标了“要看一下”的题自动用截图' : '直接用原题截图，和作业上一模一样' }}</span></div>
        <div class="form-grid" style="margin-bottom:14px">
          <div class="field"><label>分栏</label>
            <div class="segmented"><button type="button" v-for="m in cols" :key="m[0]" :class="{active: f.layout.columns===m[0]}"
              @click="f.layout.columns=m[0]">{{ m[1] }}</button></div></div>
          <div class="field"><label>字号</label>
            <div class="segmented"><button type="button" v-for="m in fonts" :key="m[0]" :class="{active: f.layout.font===m[0]}"
              @click="f.layout.font=m[0]">{{ m[1] }}</button></div></div>
        </div>
        <div class="field" style="margin-bottom:0"><label>答题空白</label>
          <div class="segmented"><button type="button" v-for="m in spaces" :key="m[0]" :class="{active: f.layout.space===m[0]}"
            @click="f.layout.space=m[0]">{{ m[1] }}</button></div>
          <span class="hint">“自动”按题型留：计算题、解答题留得多，选择题、填空题不留</span></div>
        <div class="field" style="margin:12px 0 0"><label>表格线</label>
          <div class="segmented"><button type="button" v-for="m in [['on', '显示'], ['off', '不显示']]" :key="m[0]"
            :class="{active: (f.layout.lines || 'on')===m[0]}" @click="f.layout.lines=m[0]">{{ m[1] }}</button></div>
          <span class="hint">题目里的表格（比如排成几列的口算）打印时画不画线</span></div>
      </div>`,
  };

  // ---------- 列表 ----------
  WQ.pages.Papers = {
    mixins: [WQ.pagedList],
    data() { return { timer: null, ready: false, showQuick: false, range: "",
                      sortv: WQ.loadSort("papers", { sort: "created", dir: "desc" }) }; },
    computed: {
      child() { return WQ.currentChild(); },
      childId() { return this.child ? this.child.id : ""; },
      tick: () => WQ.store.tick,
    },
    watch: { childId() { this.reload(); }, tick() { this.reload(); } },
    async mounted() { await this.reload(); this.ready = true; this.poll(); },
    beforeUnmount() { clearTimeout(this.timer); },
    methods: {
      status: (s) => STATUS[s] || s,
      time: (s) => WQ.fmt.time(s),
      fetchPage(offset, limit) {
        return WQ.get(`/api/papers?child_id=${this.childId}&offset=${offset}&limit=${limit}` +
                      `&sort=${this.sortv.sort}&dir=${this.sortv.dir}&range=${encodeURIComponent(this.range)}`);
      },
      setSort(v) { this.sortv = v; this.reload(); },
      setRange(v) { this.range = v; this.reload(); },
      poll() {      // 有正在生成的卷子：过一会儿刷新一下它们的状态
        clearTimeout(this.timer);
        if (!this.items.some((p) => p.status === "rendering")) return;
        this.timer = setTimeout(async () => {
          for (const p of this.items.filter((x) => x.status === "rendering")) {
            try { Object.assign(p, await WQ.get(`/api/papers/${p.id}`)); } catch (e) { /* 忽略 */ }
          }
          this.poll();
        }, 1500);
      },
    },
    template: `
      <div>
        <div class="page-head"><h1>练习卷</h1>
          <button class="btn btn-primary btn-sm" @click="showQuick=true">快速组卷</button>
          <TrashLink/></div>
        <div class="list-tools"><DateFilter :value="range" what="生成日期" @change="setRange" style="margin-left:auto"/>
          <SortBar :options="[['created', '生成时间'], ['updated', '修改时间']]"
          :value="sortv" store="papers" @change="setSort"/></div>
        <div class="card list">
          <div class="list-empty" v-if="!items.length && ready && range">这段日子没有生成过练习卷</div>
          <div class="list-empty" v-else-if="!items.length && ready">还没有练习卷。<br>在<a href="#/bank">题库</a>里把题加入练习篮，再点“练习篮 → 生成练习卷”。</div>
          <a class="list-row" style="color:inherit;text-decoration:none" v-for="p in items" :key="p.id" :href="'#/papers/' + p.id">
            <div class="grow">
              <div class="title">{{ p.title }}</div>
              <div class="small muted">{{ time(p.created_at) }} · {{ p.questions }} 题<span v-if="p.pages"> · {{ p.pages }} 页</span>
                <span v-if="p.grade_label"> · {{ p.grade_label }}</span> · 练习码 {{ p.code }}</div>
            </div>
            <span class="badge" :class="{ok: p.status==='ready' && !p.dirty, warn: p.dirty || p.status==='rendering', danger: p.status==='failed'}">
              {{ p.status==='ready' && p.dirty ? '待重新生成' : status(p.status) }}</span>
            <Icon name="chevron" small/>
          </a>
        </div>
        <Pager :total="total" :page="page" :size="size" :count="items.length" :loading="loading" @more="more" @page="toPage"/>
        <QuickPaper :show="showQuick" @close="showQuick=false"/>
      </div>`,
  };

  // ---------- 详情 ----------
  WQ.pages.PaperDetail = {
    data() {
      return { p: null, tab: "preview", f: null, subjects: [], saving: false, timer: null, busy: false, saveTimer: null,
               saveErr: "", ov: null };
    },
    // 版面选项改了自动保存（停手半秒后），不用再点“保存”
    watch: { f: { deep: true, handler() { if (this.formChanged) this.queueSave(); } } },
    computed: {
      pid() { return WQ.store.route.parts[1]; },
      pages() { return this.p && this.p.pages ? Array.from({ length: this.p.pages }, (_, i) => i + 1) : []; },
      rendering() { return this.p && this.p.status === "rendering"; },
      formChanged() {
        if (!this.p || !this.f) return false;
        return JSON.stringify(WQ.paperForm(this.p)) !== JSON.stringify(this.f);
      },
    },
    async mounted() {
      try { this.subjects = (await WQ.get("/api/papers/defaults")).subjects; } catch (e) { /* 忽略 */ }
      this.load();
    },
    beforeUnmount() { clearTimeout(this.timer); if (this.saveTimer) { clearTimeout(this.saveTimer); this.saveForm(); } },
    methods: {
      thumb,
      status: (s) => STATUS[s] || s,
      time: (s) => WQ.fmt.time(s),
      pageSrc(n) { return `/api/papers/${this.p.id}/page/${n}.png?v=${this.p.version}`; },
      pdfUrl(dl) { return `/api/papers/${this.p.id}/pdf?v=${this.p.version}${dl ? "&download=1" : ""}`; },
      async load() {
        clearTimeout(this.timer);
        if (WQ.store.route.parts[0] !== "papers") return;      // 已经离开这一页（换页时还在等的请求）
        try {
          const p = await WQ.get(`/api/papers/${this.pid}`);
          const first = !this.p;
          this.p = p;
          if (first || !this.formChanged) this.f = WQ.paperForm(p);
        } catch (e) { WQ.toast(e.message, "error"); return; }
        if (this.rendering) this.timer = setTimeout(() => this.load(), 1000);
      },
      set(p) { this.p = p; this.f = WQ.paperForm(p); },
      async render() {
        // 版面还有没存的先存上，免得按旧版面生成
        if (this.saveTimer || this.formChanged) { clearTimeout(this.saveTimer); this.saveTimer = null; if (!(await this.saveForm())) return; }
        if (this.p.version && !this.p.dirty) {
          const ok = await WQ.confirm({ title: "重新生成", action: "仍然生成",
            message: "生成之后没改过题目和版面，重新生成出来和现在的 PDF 一样。\n要改版面，先到“版面”里改，会自动保存。" });
          if (!ok) return;
        }
        try {
          await WQ.post(`/api/papers/${this.p.id}/render`); this.p.status = "rendering"; this.tab = "preview"; this.load();
          WQ.toast("开始生成，好了会自动显示");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      queueSave() {
        clearTimeout(this.saveTimer);
        this.saveTimer = setTimeout(() => { this.saveTimer = null; this.saveForm(); }, 500);
      },
      // 保存版面选项（标题不能空：空着时先不存）
      async saveForm() {
        if (!this.f.title.trim()) { this.saveErr = "标题不能空，没有保存"; return false; }
        this.saving = true;
        try {
          const keep = JSON.stringify(this.f);
          const p = await WQ.put(`/api/papers/${this.p.id}`, WQ.paperBody(this.f));
          this.p = p;
          if (JSON.stringify(this.f) === keep) this.f = WQ.paperForm(p);   // 保存期间又改了的，留着等下次存
          this.saveErr = "";
        } catch (e) { this.saveErr = e.message; this.saving = false; return false; }
        this.saving = false;
        return true;
      },
      async saveItems(items) {
        if (this.busy) return;
        this.busy = true;
        try {
          this.set(await WQ.put(`/api/papers/${this.p.id}/items`,
            { items: items.map((q) => ({ question_id: q.id, mode: q.item_mode || "" })) }));
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      dragItem(e) {
        if (this.busy) return;
        WQ.dragSort(e, (from, to) => { this.p.items = WQ.moveItem(this.p.items, from, to); this.saveItems(this.p.items); });
      },
      setMode(q, m) { q.item_mode = m; this.saveItems(this.p.items); },
      // ---- 只改这张卷子：临时删减题目文字，不改题库 ----
      openOv(q) {
        const o = q.override || { stem: q.stem, options: q.options };
        this.ov = { q, stem: o.stem, options: (o.options || []).join("\n") };
      },
      async saveOv(clear) {
        const v = this.ov;
        try {
          this.set(await WQ.put(`/api/papers/${this.p.id}/items/${v.q.id}/override`, clear ? { stem: null } :
            { stem: v.stem, options: v.options.split("\n").map((x) => x.trim()).filter(Boolean) }));
          this.ov = null;
          WQ.toast(clear ? "已恢复用题库里的文字" : "已改好，点“重新生成”更新 PDF");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      // 做完卷子：标为已掌握（以后组卷默认不再出现）
      async markMastered(ids, m) {
        try {
          await WQ.post("/api/bank/mastered", { question_ids: ids, mastered: m });
          for (const q of this.p.items) if (ids.includes(q.id)) q.mastered = m;
          WQ.toast(m ? `${ids.length} 道题标为已掌握` : "已取消掌握");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async markAll() {
        const ids = this.p.items.filter((q) => !q.deleted && !q.mastered).map((q) => q.id);
        if (!ids.length) return;
        const ok = await WQ.confirm({ title: "全部标为已掌握", action: "标为已掌握",
          message: `这张卷子里还没掌握的 ${ids.length} 道题都标为已掌握。做错的题可以在“题目”里单独取消。` });
        if (ok) this.markMastered(ids, true);
      },
      async remove(q) {
        if (this.p.items.length <= 1) { WQ.toast("卷子里至少要留一道题", "error"); return; }
        this.saveItems(this.p.items.filter((x) => x.id !== q.id));
      },
      async del() {
        const ok = await WQ.confirm({ title: "删除练习卷", action: "删除", danger: true,
          message: "放进回收站，需要时可以找回。题库里的题不受影响。" });
        if (!ok) return;
        const pid = this.p.id;
        try {
          await WQ.post(`/api/papers/${pid}/delete`);
          WQ.toast("已放进回收站", "", async () => { await WQ.post(`/api/papers/${pid}/restore`, {}); WQ.store.tick++; });
          WQ.leaveTo("/papers");
        }
        catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div v-if="p" class="paper">
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" href="#/papers" aria-label="返回"><Icon name="back"/></a>
          <h1 class="grow" style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ p.title }}</h1>
        </div>
        <div class="small muted" style="margin:-6px 0 10px">练习码 {{ p.code }} · 第 {{ p.version }} 版 · {{ p.questions }} 题
          <span v-if="p.pages"> · {{ p.pages }} 页</span><span v-if="p.grade_label"> · {{ p.grade_label }}</span></div>

        <div class="paper-actions">
          <div class="act-group" v-if="p.version">
            <a class="btn" :class="{'btn-primary': !p.dirty}" :href="pdfUrl(false)" target="_blank" rel="noopener">打开 PDF 打印</a>
            <a class="btn" :href="pdfUrl(true)">下载</a>
          </div>
          <div class="act-group">
            <button class="btn" :class="{'btn-primary': !p.version || p.dirty}" :disabled="rendering" @click="render"
                    :title="p.dirty ? '改过题目或版面，点这里更新 PDF' : ''">
              {{ rendering ? '正在生成…' : (p.version ? '重新生成' : '生成') }}</button>
          </div>
          <div class="act-group" v-if="p.version && p.items.some(q => !q.deleted && !q.mastered)">
            <button class="btn" @click="markAll">做完了：全部掌握</button>
          </div>
          <button class="btn btn-ghost danger-text" style="margin-left:auto" @click="del">删除</button>
        </div>
        <div class="warn-box" style="margin-top:10px" v-if="p.dirty && p.version && !rendering">改过题目、插图或版面，现在的 PDF 还是旧的。点上面的“重新生成”更新。</div>
        <div class="danger-box" style="margin-top:10px" v-if="p.status==='failed'">生成失败：{{ p.error }}</div>
        <div class="warn-box" style="margin-top:10px" v-else-if="p.error">{{ p.error }}。可以改好这道题的文字后重新生成。</div>
        <div class="warn-box" style="margin-top:10px" v-if="p.deleted_questions">卷子里有 {{ p.deleted_questions }} 道题已经删除，重新生成时会跳过。</div>

        <div class="segmented" style="margin:12px 0;width:fit-content">
          <button :class="{active: tab==='preview'}" @click="tab='preview'">预览</button>
          <button :class="{active: tab==='items'}" @click="tab='items'">题目 {{ p.items.length }}</button>
          <button :class="{active: tab==='layout'}" @click="tab='layout'">版面</button>
        </div>

        <div v-if="tab==='preview'">
          <div class="list-empty card" v-if="rendering">{{ p.task && p.task.message ? p.task.message + '…' : '正在排版，一般几秒钟…' }}</div>
          <div class="list-empty card" v-else-if="!pages.length">还没有生成</div>
          <div class="paper-pages" v-else>
            <img class="paper-page" v-for="n in pages" :key="p.version + '-' + n" :src="pageSrc(n)" :alt="'第 ' + n + ' 页'" loading="lazy">
          </div>
        </div>

        <div v-if="tab==='items'" class="card">
          <div class="btn-row" style="margin-bottom:8px">
            <button class="btn btn-sm" @click="markAll" :disabled="!p.items.some(q => !q.deleted && !q.mastered)">全部标为已掌握</button>
            <span class="small faint">做完卷子后用：全对就点这个；做错的题再单独取消。</span>
          </div>
          <p class="small faint" style="margin-top:0">按住右边的 ≡ 拖动调顺序；也可以去掉题、单独指定某题用截图还是文字。改完点“重新生成”。
            要加题：去题库加入练习篮，再生成一张新卷子。</p>
          <div class="paper-item" v-for="(q, i) in p.items" :key="q.id" data-sort>
            <b class="paper-no">{{ i + 1 }}</b>
            <div class="grow" style="min-width:0">
              <div class="q-meta"><span v-if="q.subject">{{ q.subject }}</span><span v-if="q.qtype">{{ q.qtype }}</span>
                <span class="badge danger" v-if="q.deleted">已删除，不再打印</span>
                <span class="badge" v-else :class="q.shown_as==='image' ? 'warn' : ''">{{ q.shown_as==='image' ? '截图' : '文字' }}</span>
                <span class="faint" v-if="!q.item_mode && q.shown_as==='image' && p.layout.mode==='text'">（自动改用截图）</span>
                <span class="badge primary" v-if="q.override" title="只在这张卷子上改过文字，题库里的题没变">本卷改过</span></div>
              <Stem class="q-stem" clamp :text="(q.override ? q.override.stem : q.stem) || '（没有文字）'"/>
              <div class="paper-item-tools">
                <select class="select" :value="q.item_mode" @change="setMode(q, $event.target.value)" :disabled="busy" aria-label="显示方式">
                  <option value="">跟版面</option><option value="text">文字</option><option value="image">截图</option></select>
                <button class="btn btn-sm" :class="q.mastered ? 'btn-ghost ok-text' : 'btn-ghost'" v-if="!q.deleted"
                        @click="markMastered([q.id], !q.mastered)">{{ q.mastered ? '✓ 已掌握' : '标为已掌握' }}</button>
                <button class="btn btn-sm btn-ghost" v-if="!q.deleted" @click="openOv(q)"
                        title="临时删减这道题的文字，只影响这张卷子，题库里的题不变">只改这张卷子</button>
                <button class="btn btn-sm btn-ghost danger-text" :disabled="busy" @click="remove(q)">去掉</button>
              </div>
            </div>
            <div class="q-img paper-item-img"><img :src="q.image_hash ? thumb(q.image_hash, 320) : WQ.NOIMG" alt="" loading="lazy"></div>
            <button class="drag-handle" v-if="p.items.length > 1" :disabled="busy" @pointerdown="dragItem($event)"
                    aria-label="拖动调整顺序" title="按住拖动调整顺序">≡</button>
          </div>
        </div>

        <Modal :show="!!ov" title="只改这张卷子" wide @close="ov=null">
          <template v-if="ov">
            <div class="info-box" style="margin:0 0 12px">改的文字只用在这张卷子上（比如删掉一些提示），题库里的题不变。
              改完点“重新生成”才会更新 PDF。插图标记 [图1] 等照旧有效。</div>
            <div class="field"><label>题干 <span class="faint small">公式写在 $...$ 里</span></label>
              <textarea class="input" rows="6" v-model="ov.stem"></textarea></div>
            <div class="field"><label>选项 <span class="faint small">一行一个</span></label>
              <textarea class="input" rows="3" v-model="ov.options"></textarea></div>
            <div class="q-paper"><Stem class="q-paper-stem" :text="ov.stem || '（没有文字）'"/>
              <div class="q-paper-opts" v-if="ov.options.trim()"><Stem v-for="(o, i) in ov.options.split('\\n').filter(x => x.trim())" :key="i" :text="o"/></div></div>
          </template>
          <template #foot>
            <button class="btn btn-ghost" v-if="ov && ov.q.override" style="margin-right:auto" @click="saveOv(true)">恢复题库里的</button>
            <button class="btn" @click="ov=null">取消</button>
            <button class="btn btn-primary" @click="saveOv(false)">保存</button>
          </template>
        </Modal>

        <div v-if="tab==='layout' && f" class="card">
          <div class="save-state small" :class="saveErr ? 'danger-text' : 'faint'">
            {{ saveErr || (saving || saveTimer ? '正在保存…' : '改了自动保存。改完点上面的“重新生成”更新 PDF') }}</div>
          <PaperOptions :f="f" :subjects="subjects"/>
        </div>
      </div>
      <div v-else class="list-empty">加载中…</div>`,
  };

  // ---------- 快速组卷：几张单题图片直接组卷 ----------
  C.QuickPaper = {
    mixins: [WQ.fileDrop],
    props: { show: Boolean },
    emits: ["close"],
    data() { return { list: [], child: "", title: "", recognize: true, columns: 1, busy: false }; },
    computed: { store() { return WQ.store; } },
    watch: {
      show(v) {
        if (!v) return;
        this.child = WQ.store.defaultChild || (WQ.currentChild() || {}).id || "";
        this.clear(); this.title = ""; this.recognize = true;
        WQ.get("/api/papers/defaults").then((d) => { this.columns = d.layout.columns; }).catch(() => {});
      },
    },
    beforeUnmount() { this.clear(); },
    methods: {
      clear() { for (const it of this.list) URL.revokeObjectURL(it.url); this.list = []; },
      pick(ev) { this.addFiles([...ev.target.files]); ev.target.value = ""; },
      canDrop() { return this.show && !this.busy; },
      addFiles(fs) {
        for (const f of fs) {
          if (!/^image\//.test(f.type) && !/\.(heic|heif)$/i.test(f.name)) { WQ.toast(`「${f.name}」不是图片`, "error"); continue; }
          this.list.push({ file: f, url: URL.createObjectURL(f), key: Math.random() });
        }
      },
      dragQuick(e) { WQ.dragSort(e, (from, to) => { this.list = WQ.moveItem(this.list, from, to); }); },
      remove(i) { URL.revokeObjectURL(this.list[i].url); this.list.splice(i, 1); },
      async make() {
        if (!this.list.length) return;
        this.busy = true;
        const fd = new FormData();
        fd.append("child_id", this.child); fd.append("title", this.title.trim());
        fd.append("recognize", this.recognize ? "true" : "false"); fd.append("columns", String(this.columns));
        for (const it of this.list) fd.append("files", it.file, it.file.name);
        try {
          const resp = await fetch("/api/quick-paper", { method: "POST", body: fd, credentials: "same-origin",
                                                          headers: { "X-CSRF-Token": WQ.csrf() } });
          const r = await resp.json().catch(() => ({}));
          if (!resp.ok) throw new Error(r.detail || `生成失败（${resp.status}）`);
          if (r.note) WQ.toast(r.note);
          this.$emit("close");
          WQ.go(`/papers/${r.paper_id}`);
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
    },
    template: `
      <Modal :show="show" title="快速组卷" wide @close="$emit('close')">
        <p class="small muted" style="margin-top:0">每张图片就是一道题，按下面的顺序排成一张卷子。图片会自动去阴影、裁边。
          题目存进题库，算“习题”。</p>
        <div class="form-grid" style="margin-bottom:14px">
          <div class="field"><label>孩子</label>
            <select class="select" v-model="child"><option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option>
              <option value="">未指定（以后再分）</option></select></div>
          <div class="field"><label>标题</label>
            <input class="input" v-model="title" maxlength="60" placeholder="不填就用“学科练习 + 日期”"></div>
        </div>
        <div class="field"><label>题目显示</label>
          <div class="segmented">
            <button type="button" :class="{active: recognize}" @click="recognize=true">识别后重排</button>
            <button type="button" :class="{active: !recognize}" @click="recognize=false">直接用图片</button>
          </div>
          <span class="hint">{{ recognize ? '先识别文字再按文字排版，更整齐；每题要多等几秒' : '不识别，几秒出卷' }}</span></div>
        <div class="field"><label>分栏</label>
          <div class="segmented" style="max-width:240px">
            <button type="button" :class="{active: columns===1}" @click="columns=1">单栏</button>
            <button type="button" :class="{active: columns===2}" @click="columns=2">双栏</button>
          </div></div>
        <div class="quick-list" v-if="list.length">
          <div class="quick-item" v-for="(it, i) in list" :key="it.key" data-sort>
            <b>{{ i + 1 }}</b><img :src="it.url" alt="">
            <div class="quick-tools">
              <button class="btn btn-sm btn-ghost btn-icon" @click="remove(i)" aria-label="去掉"><Icon name="close" small/></button>
              <button class="drag-handle" v-if="list.length > 1" @pointerdown="dragQuick($event)" aria-label="拖动调整顺序" title="按住拖动调整顺序">≡</button>
            </div>
          </div>
        </div>
        <div class="drop-zone quick-drop" :class="{dragging}" @dragover="dragOver" @dragleave="dragLeave" @drop="drop">
          <label class="btn">{{ list.length ? '再加图片' : '选择题目图片（可多选）' }}
            <input type="file" accept="image/*" multiple hidden @change="pick"></label>
          <span class="small faint pc-only">也可以拖进来，或粘贴截图（Ctrl+V）</span>
        </div>
        <template #foot>
          <button class="btn" @click="$emit('close')">取消</button>
          <button class="btn btn-primary" :disabled="busy || !list.length" @click="make">
            {{ busy ? '正在上传…' : '生成 ' + list.length + ' 题的卷子' }}</button>
        </template>
      </Modal>`,
  };

  // ---------- 组卷弹窗（题库的练习篮里用） ----------
  C.MakePaper = {
    props: { show: Boolean, childId: String, count: Number },
    emits: ["close", "done"],
    data() { return { f: WQ.paperForm(null), subjects: [], busy: false }; },
    watch: {
      async show(v) {
        if (!v) return;
        try {
          const d = await WQ.get("/api/papers/defaults");
          this.subjects = d.subjects; this.f = WQ.paperForm(null, d.layout);
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    methods: {
      async make() {
        this.busy = true;
        try {
          const r = await WQ.post("/api/papers", Object.assign({ child_id: this.childId }, WQ.paperBody(this.f)));
          this.$emit("done");
          WQ.go(`/papers/${r.id}`);
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
    },
    template: `
      <Modal :show="show" :title="'生成练习卷（' + count + ' 题）'" wide @close="$emit('close')">
        <PaperOptions :f="f" :subjects="subjects" auto/>
        <p class="small faint">生成后练习篮会清空。题目和版面之后还能改。</p>
        <template #foot>
          <button class="btn" @click="$emit('close')">取消</button>
          <button class="btn btn-primary" :disabled="busy" @click="make">{{ busy ? '正在生成…' : '生成' }}</button>
        </template>
      </Modal>`,
  };
})();
