/* 题库：按时间 / 按知识点浏览，筛选、搜索，多选后加入练习、标为已掌握、删除；回收站；练习篮 */
(function () {
  const thumb = (h, w) => `/api/files/${h}/thumb?w=${w || 480}`;
  const RANGES = [["", "全部时间"], ["this_term", "本学期"], ["last_term", "上学期"]];
  // 掌握（mastery）和要处理（flag）是两个互不相关的筛选
  const MASTERY = [["", "全部", "all"], ["todo", "待巩固", "todo"], ["done", "已掌握", "done"]];
  const ISSUES = [["review", "要看一下"], ["nokp", "没挂知识点"]];

  const KpNode = {
    name: "KpNode",
    props: { n: Object, sel: String },
    emits: ["pick"],
    data() { return { open: false }; },
    template: `
      <div class="kp-node">
        <div class="kp-line" :class="{active: sel===n.id}">
          <button class="kp-tog" v-if="n.children.length" type="button" @click="open=!open">{{ open ? '▾' : '▸' }}</button>
          <span class="kp-tog" v-else></span>
          <button class="kp-name" type="button" @click="$emit('pick', n)">{{ n.name }}</button>
          <span class="kp-count">{{ n.count }}</span>
        </div>
        <div class="kp-kids" v-if="open"><KpNode v-for="c in n.children" :key="c.id" :n="c" :sel="sel" @pick="$emit('pick', $event)"/></div>
      </div>`,
  };


  // ---------- 新建题目：已经有文字（可带公式）和图片的题，不用拍照识别，直接存进题库 ----------
  const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const lastSubject = () => { try { const v = localStorage.getItem("wq.lastSubject") || ""; return WQ.SUBJECTS.includes(v) ? v : ""; } catch (e) { return ""; } };
  const NewQuestion = {
    props: { show: Boolean, childId: String, hasTax: Boolean },
    emits: ["close", "saved"],
    data() { return { dragOn: false, f: null, figs: [], crop: null, kpq: "", kpResults: [], timer: null, saving: false, autoTag: true, lastBox: "stem" }; },
    watch: { show: { immediate: true, handler(v) { if (v) this.reset(true); } } },
    computed: {
      subjects: () => WQ.SUBJECTS, qtypes: () => WQ.QTYPES, store: () => WQ.store, maxDay: () => today(),
      optList() { return this.f ? this.f.options.split("\n").map((x) => x.trim()).filter(Boolean) : []; },
      preFigs() { return this.figs.map((x, i) => ({ src: x.url, width_pct: 45, no: i + 1 })); },
      stemFigs() {
        const nums = WQ.figMarkers(this.f ? this.f.stem : "");
        const all = WQ.figMarkers([this.f ? this.f.stem : ""].concat(this.optList).join("\n"));
        const idx = WQ.resolveFigs(all, this.figs.length);
        return idx.slice(0, nums.length).map((i) => (i === null ? null : this.preFigs[i]));
      },
      optFigs() {
        const all = WQ.figMarkers([this.f ? this.f.stem : ""].concat(this.optList).join("\n"));
        const idx = WQ.resolveFigs(all, this.figs.length);
        let k = WQ.figMarkers(this.f ? this.f.stem : "").length;
        return this.optList.map((o) => WQ.figMarkers(o).map(() => { const i = idx[k++]; return i === null || i === undefined ? null : { ...this.preFigs[i], px: 76 }; }));
      },
      dirty() { return this.f && (this.f.stem.trim() || this.f.options.trim() || this.figs.length || this.crop); },
    },
    mounted() {
      this._paste = (e) => {
        if (!this.show) return;
        const fs = WQ.imageFiles(e.clipboardData);
        if (!fs.length) return;
        e.preventDefault();
        this.addFigs(fs);
      };
      window.addEventListener("paste", this._paste);
    },
    beforeUnmount() { window.removeEventListener("paste", this._paste); this.clearFiles(); },
    methods: {
      // keep：保存后接着录下一道，孩子、错题/习题、日期、学科、题型留着
      reset(first) {
        const o = this.f;
        this.clearFiles();
        this.f = { child_id: first || !o ? (this.childId || "") : o.child_id, purpose: first || !o ? "wrong" : o.purpose,
                   date: first || !o ? today() : o.date, subject: first || !o ? lastSubject() : o.subject, qtype: first || !o ? "" : o.qtype,
                   stem: "", options: "", kps: [] };
        this.kpq = ""; this.kpResults = [];
      },
      clearFiles() { for (const x of this.figs) URL.revokeObjectURL(x.url); if (this.crop) URL.revokeObjectURL(this.crop.url); this.figs = []; this.crop = null; },
      addFigs(list) {
        for (const file of list) {
          if (this.figs.length >= 12) { WQ.toast("插图最多 12 张", "error"); break; }
          this.figs.push({ file, url: URL.createObjectURL(file) });
        }
      },
      onFigs(e) { this.addFigs([...e.target.files]); e.target.value = ""; },
      onDropFigs(e) { this.dragOn = false; const fs = WQ.imageFiles(e.dataTransfer); if (fs.length) this.addFigs(fs); },
      onCrop(e) { const f = e.target.files[0]; e.target.value = ""; if (!f) return; if (this.crop) URL.revokeObjectURL(this.crop.url); this.crop = { file: f, url: URL.createObjectURL(f) }; },
      dropCrop() { URL.revokeObjectURL(this.crop.url); this.crop = null; },
      delFig(i) {
        URL.revokeObjectURL(this.figs[i].url);
        this.figs.splice(i, 1);
      },
      // 点缩略图：在光标处插入 [图n]（光标在选项框里就插到选项里）
      insertFig(no) {
        const which = this.lastBox === "options" ? "options" : "stem";
        const el = this.$refs[which];
        const mark = `[图${no}]`;
        const v = this.f[which] || "";
        const at = el && typeof el.selectionStart === "number" ? el.selectionStart : v.length;
        const before = v.slice(0, at), after = v.slice(at);
        const ins = which === "stem" ? (before && !before.endsWith("\n") ? "\n" : "") + mark + (after && !after.startsWith("\n") ? "\n" : "")
          : (before && !/\s$/.test(before) ? " " : "") + mark;
        this.f[which] = before + ins + after;
      },
      kpSearch() {
        clearTimeout(this.timer);
        this.timer = setTimeout(async () => {
          if (!this.kpq.trim()) { this.kpResults = []; return; }
          try { this.kpResults = (await WQ.get(`/api/kp/search?q=${encodeURIComponent(this.kpq.trim())}&subject=${encodeURIComponent(this.f.subject || "")}`)).items; }
          catch (err) { WQ.toast(err.message, "error"); }
        }, 250);
      },
      kpAdd(k) { if (!this.f.kps.some((x) => x.id === k.id)) this.f.kps.push(k); this.kpq = ""; this.kpResults = []; },
      kpToggle(k, on) { if (on) this.kpAdd(k); else this.f.kps = this.f.kps.filter((x) => x.id !== k.id); },
      async close() {
        if (this.dirty) {
          const ok = await WQ.confirm({ title: "还没保存", message: "录入的内容还没保存，确定不要了吗？", action: "不保存" });
          if (!ok) return;
        }
        this.$emit("close");
      },
      async save(again) {
        const f = this.f;
        if (!f.stem.trim() && !this.crop) { WQ.toast("题干和整题截图至少要有一个", "error"); return; }
        this.saving = true;
        try {
          const fd = new FormData();
          fd.append("data", JSON.stringify({ child_id: f.child_id, purpose: f.purpose, date: f.date, subject: f.subject,
            qtype: f.qtype, stem: f.stem, options: this.optList, node_ids: f.kps.map((k) => k.id) }));
          for (const x of this.figs) fd.append("figures", x.file, x.file.name || "图.png");
          if (this.crop) fd.append("crop", this.crop.file, this.crop.file.name || "截图.png");
          const resp = await fetch("/api/questions/manual", { method: "POST", body: fd, credentials: "same-origin",
            headers: { "X-CSRF-Token": WQ.csrf() } });
          const data = await resp.json().catch(() => null);
          if (!resp.ok) throw new Error((data && data.detail) || `保存失败（${resp.status}）`);
          // 没手动选知识点的，按设置自动挂（只发文字）
          let tagged = "";
          if (this.autoTag && this.hasTax && !f.kps.length && f.stem.trim()) {
            try { const r = await WQ.post(`/api/questions/${data.id}/tag`, {}); tagged = (r.result === "done" ? `，挂上了 ${r.kps.length} 个知识点` : "") + (r.kp_note ? `（${r.kp_note}）` : ""); }
            catch (e) { tagged = "（知识点没挂上：" + e.message + "）"; }
          }
          if (f.subject) { try { localStorage.setItem("wq.lastSubject", f.subject); } catch (e) { /* 存不了就算了 */ } }
          WQ.toast("已存进题库" + tagged);
          this.$emit("saved");
          if (again) this.reset(false); else { this.clearFiles(); this.f.stem = ""; this.f.options = ""; this.$emit("close"); }
        } catch (e) { WQ.toast(e.message, "error"); }
        this.saving = false;
      },
    },
    template: `
      <Modal :show="show" title="新建题目" wide @close="close">
        <template v-if="f">
          <p class="small muted" style="margin:0 0 10px">已经有文字的题（可以带 $...$ 公式）和图片，直接存进题库，不用拍照识别。</p>
          <div class="q-group">
            <div class="q-group-head">这道题</div>
            <div class="field-row">
              <div class="field"><label>孩子</label>
                <select class="select" v-model="f.child_id"><option value="">未指定</option>
                  <option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option></select></div>
              <div class="field"><label>日期 <span class="faint small">年级按它自动算</span></label>
                <input class="input" type="date" v-model="f.date" :max="maxDay"></div>
            </div>
            <div class="field"><label>用途</label>
              <div class="segmented purpose">
                <button type="button" class="wrong" :class="{active: f.purpose==='wrong'}" @click="f.purpose='wrong'">错题</button>
                <button type="button" class="practice" :class="{active: f.purpose==='practice'}" @click="f.purpose='practice'">习题</button>
              </div></div>
            <div class="field-row" style="margin-bottom:-14px">
              <div class="field"><label>学科</label>
                <select class="select" v-model="f.subject"><option value="">未定</option>
                  <option v-for="s in subjects" :key="s" :value="s">{{ s }}</option></select></div>
              <div class="field"><label>题型</label>
                <select class="select" v-model="f.qtype"><option value="">未定</option>
                  <option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option></select></div>
            </div>
          </div>
          <div class="q-group q-edit">
            <div class="q-group-head">内容</div>
            <div class="field"><label>题干 <span class="faint small">公式写在 $...$ 里，填空写 ____，插图写 [图1]；表格用 Markdown 表格（| a | b | 下一行 |---|---|）</span></label>
              <textarea class="input" rows="6" v-model="f.stem" ref="stem" @focus="lastBox='stem'"></textarea></div>
            <div class="field"><label>选项 <span class="faint small">一行一个，没有就空着；选项是图的写成 A. [图2]</span></label>
              <textarea class="input" rows="3" v-model="f.options" ref="options" @focus="lastBox='options'"></textarea></div>
            <div class="field"><label>插图 <span class="faint small">按顺序是图1、图2……；可以直接粘贴截图（Ctrl+V），或把图片拖到这里</span></label>
              <div class="fig-thumbs" :class="{'drop-on': dragOn}" @dragover.prevent="dragOn=true" @dragleave="dragOn=false" @drop.prevent="onDropFigs">
                <div class="fig-thumb" v-for="(x, i) in figs" :key="x.url">
                  <button type="button" class="fig-pick" @click="insertFig(i + 1)" :title="'点一下在光标处插入 [图' + (i + 1) + ']'">
                    <img :src="x.url" alt=""><b>图{{ i + 1 }}</b></button>
                  <button type="button" class="btn btn-sm btn-ghost danger-text" @click="delFig(i)">去掉</button>
                </div>
                <label class="btn btn-sm" style="align-self:center">＋ 加插图
                  <input class="file-hidden" type="file" accept="image/*" multiple @change="onFigs"></label>
              </div></div>
            <div class="field" style="margin-bottom:0"><label>整题截图 <span class="faint small">可选：有的话打印时可以选“原题截图”；只有截图没有文字的题也能存</span></label>
              <div class="btn-row">
                <img v-if="crop" :src="crop.url" alt="" style="max-height:80px;max-width:60%;border:1px solid var(--line)">
                <label class="btn btn-sm">{{ crop ? '换一张' : '选截图' }}<input class="file-hidden" type="file" accept="image/*" @change="onCrop"></label>
                <button class="btn btn-sm btn-ghost danger-text" v-if="crop" @click="dropCrop">去掉</button>
              </div></div>
          </div>
          <div class="q-paper" v-if="f.stem.trim() || optList.length">
            <div class="small faint" style="font-family:var(--font);margin-bottom:6px">卷子上的样子</div>
            <Stem class="q-paper-stem" :text="f.stem" :figs="stemFigs"/>
            <div class="q-paper-opts" :class="{'has-fig': optList.some(o => /\\[(图|表)/.test(o))}" v-if="optList.length">
              <Stem v-for="(o, i) in optList" :key="i" :text="o" :figs="optFigs[i]"/></div>
          </div>
          <div class="q-group">
            <div class="q-group-head">知识点</div>
            <div class="kp-chips" v-if="f.kps.length">
              <span class="kp-chip" v-for="k in f.kps" :key="k.id" :title="k.path"><span>{{ k.name }}</span>
                <button class="x" type="button" @click="f.kps = f.kps.filter(x => x.id !== k.id)" aria-label="去掉">×</button></span></div>
            <div class="small faint" v-else-if="!hasTax">还没导入图谱（设置 → 图谱）</div>
            <KpPicker v-if="hasTax" style="margin-top:8px" :kps="f.kps" :subject="f.subject" @toggle="kpToggle"/>
            <label class="check-row" v-if="hasTax && !f.kps.length"><input type="checkbox" v-model="autoTag">
              <span>保存后自动挂知识点<span class="small faint"><br>只发文字给识别模型；手动选了知识点就不自动挂</span></span></label>
          </div>
        </template>
        <template #foot>
          <button class="btn" @click="close">取消</button>
          <button class="btn" :disabled="saving" @click="save(true)">保存并再录一道</button>
          <button class="btn btn-primary" :disabled="saving" @click="save(false)">{{ saving ? '正在保存…' : '保存' }}</button>
        </template>
      </Modal>`,
  };

  WQ.pages.Bank = {
    components: { KpNode, NewQuestion },
    data() {
      return {
        mode: "time", f: { subject: "", qtype: "", grade: "", range: "", flag: "", mastery: "", q: "", kp: "", purpose: "" }, kpName: "",
        sortv: WQ.loadSort("bank", { sort: "day", dir: "desc" }), unassigned: 0, viewNone: false,
        showOwner: false, ownerTo: "", showNew: false,
        items: [], total: 0, hasMore: false, loading: false, facets: { subjects: [], qtypes: [], grades: [] },
        trash: { batches: 0, questions: 0 }, basketCount: 0,
        taxes: [], taxId: "", tree: [], treeOpen: false,
        picking: false, picked: [], moreOpen: false, headMore: false, qedit: null, showBasket: false, basket: [], timer: null, showMake: false,
        page: 0, size: 30, showExport: false, exp: { scope: "filter", format: "excel", pagesAs: "pdf", mark: false }, exporting: false, expDone: null,
      };
    },
    computed: {
      child() { return WQ.currentChild(); },
      childId() { return this.child ? this.child.id : ""; },
      ranges: () => RANGES, masteryOpts: () => MASTERY, issueOpts: () => ISSUES, fmt: () => WQ.fmt,
      cnt() { return (this.facets && this.facets.counts) || {}; },
      trashN() { const t = this.trash || {}; return (t.batches || 0) + (t.questions || 0) + (t.papers || 0); },
      store() { return WQ.store; },
      sortOptions: () => [["day", "作业日期"], ["created", "录入时间"], ["updated", "修改时间"], ["papers", "组卷次数"]],
      byDay() { return this.mode === "time" && this.sortv.sort === "day"; },
      groups() {      // 按日期分组
        const out = [];
        for (const q of this.items) {
          const last = out[out.length - 1];
          if (last && last.day === q.day) last.items.push(q);
          else out.push({ day: q.day, items: [q] });
        }
        return out;
      },
      qs() {
        const p = new URLSearchParams({ child_id: this.viewNone ? "none" : this.childId });
        for (const [k, v] of Object.entries(this.f)) if (v) p.set(k, v);
        p.set("sort", this.sortv.sort); p.set("dir", this.sortv.dir);
        return p.toString();
      },
    },
    watch: {
      childId() { this.reload(); if (this.mode === "kp") this.loadTree(); },   // 换了孩子：知识点下的题数也要跟着换
      "store.tick"() { this.refresh(); },
      mode(m) { try { localStorage.setItem("wq.bank.mode", m); } catch (e) { /* 忽略 */ } if (m === "kp") this.loadTree(); else this.setKp(null); },
    },
    async mounted() {
      try { const m = localStorage.getItem("wq.bank.mode"); if (m === "kp") this.mode = "kp"; } catch (e) { /* 忽略 */ }
      try { this.taxes = (await WQ.get("/api/taxonomies")).items.filter((t) => t.enabled); } catch (e) { /* 忽略 */ }
      if (this.taxes.length) this.taxId = this.taxes[0].id;
      const qy = WQ.store.route.query || {};     // 从统计页点知识点过来：#/bank?kp=…&tax=…&name=…
      if (qy.new) this.showNew = true;           // 从上传页“直接录入”过来
      if (qy.flag) this.f.flag = qy.flag;        // 从首页"要看一下"过来
      if (qy.flag === "mastered") { this.f.flag = ""; this.f.mastery = "done"; }      // 旧链接
      if (["todo", "done"].includes(qy.mastery)) this.f.mastery = qy.mastery;         // 从首页"已掌握"等过来
      if (["wrong", "practice"].includes(qy.purpose) && !qy.kp) this.f.purpose = qy.purpose;
      if (qy.kp) {
        if (qy.tax) this.taxId = qy.tax;
        this.mode = "kp"; this.f.kp = qy.kp; this.kpName = qy.name || "";
        if (qy.subject) this.f.subject = qy.subject;
        if (qy.range) this.f.range = qy.range;
        if (qy.purpose) this.f.purpose = qy.purpose;
        await this.$nextTick();
      }
      await this.reload();
      if (this.mode === "kp") this.loadTree();
    },
    methods: {
      thumb,
      // more：手机上滑到底接着加载；page：电脑上翻到第几页；都不给就从头加载
      async load(more, page, keep) {
        if (this.loading) return;
        this.loading = true;
        if (!more) this.page = page || 0;
        const offset = more ? this.items.length : this.page * this.size;
        // keep：改完题刷新时，手机上保留已经加载的条数，不跳回开头
        const limit = keep && WQ.store.mobile ? Math.min(100, Math.max(this.size, this.items.length)) : this.size;
        try {
          const r = await WQ.get(`/api/bank?${this.qs}&offset=${offset}&limit=${limit}`);
          this.items = more ? this.items.concat(r.items) : r.items;
          this.total = r.total; this.hasMore = r.has_more;
          if (offset === 0) {
            this.facets = r.facets; this.trash = r.trash; this.basketCount = r.basket; this.unassigned = r.unassigned;
          }
        } catch (e) { WQ.toast(e.message, "error"); }
        this.loading = false;
      },
      refresh() { return this.load(false, this.page, true); },
      setSort(v) { this.sortv = v; this.reload(); },
      setNone(v) { this.viewNone = v; this.endPick(); this.reload(); if (this.mode === "kp") this.loadTree(); },
      // ---- 改归属 ----
      openOwner() { this.ownerTo = WQ.store.defaultChild || this.childId; this.showOwner = true; },
      async doOwner() {
        try {
          const r = await WQ.post("/api/bank/owner", { question_ids: this.picked.slice(), child_id: this.ownerTo });
          const c = WQ.store.children.find((x) => x.id === this.ownerTo);
          WQ.toast(`已把 ${r.n} 道题改到「${c ? c.name : "未指定"}」名下`);
          this.showOwner = false; this.endPick(); this.refresh();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      // ---- 导出 ----
      // 搜索时：搜到的词在题干后面（卡片上看不到）、在选项或备注里，多一行摘录，把词标出来（纯文字，公式不排版）
      hit(q) {
        const k = (this.f.q || "").trim();
        if (!k) return "";
        const esc = (x) => x.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
        const mk = (x) => esc(x).replace(WQ.hlRe(k), (m) => `<mark>${m}</mark>`);
        const s = q.stem || "", i = s.indexOf(k);
        // 卡片上大约能看到前 60 个字（公式按两个字算）
        if (i >= 0 && s.slice(0, i).replace(/\$[^$]*\$/g, "xx").length < 60) return "";
        if (i >= 0) return mk("…" + s.slice(Math.max(0, i - 15), i + k.length + 15).replace(/\n/g, " ") + "…");
        const o = (q.options || []).find((x) => x.includes(k));
        if (o) return "选项 " + mk(o);
        if ((q.note || "").includes(k)) return "备注：" + mk(q.note);
        return "";
      },
      openExport() { this.exp.scope = this.picking && this.picked.length ? "picked" : "filter"; this.expDone = null; this.showExport = true; },
      async doExport() {
        this.exporting = true;
        try {
          const body = { format: this.exp.format, pages_as: this.exp.pagesAs, mark: this.exp.mark };
          if (this.exp.scope === "picked") body.question_ids = this.picked.slice();
          else body.filters = Object.fromEntries(new URLSearchParams(this.qs));
          const r = await WQ.post("/api/export", body);
          // 生成好后给一个下载按钮让人点：等几秒后自动开始的下载，Chrome 有时会悄悄拦掉
          this.expDone = { url: "/api/export/file/" + encodeURIComponent(r.name), name: r.name,
            msg: r.pages ? `${r.pages} 页原照片（${r.count} 道题）` + (r.skipped ? `；${r.skipped} 道题原照片已删除，跳过了` : "")
                         : `${r.count} 道题` };
        } catch (e) { WQ.toast(e.message, "error"); }
        this.exporting = false;
      },
      toPage(i) { this.picked = []; this.load(false, i); window.scrollTo({ top: 0, behavior: "smooth" }); },
      reload() { this.picked = []; return this.load(false); },
      setF(k, v) { this.f[k] = v; this.reload(); if (this.mode === "kp" && k !== "kp") this.loadTree(); },
      search() { clearTimeout(this.timer); this.timer = setTimeout(() => this.setF("q", this.f.q.trim()), 300); },
      async loadTree() {
        if (!this.taxId) { this.tree = []; return; }
        const p = new URLSearchParams(this.qs); p.delete("kp"); p.set("tax_id", this.taxId);
        try { this.tree = (await WQ.get(`/api/bank/kp_tree?${p}`)).tree; } catch (e) { WQ.toast(e.message, "error"); }
      },
      setKp(n) { this.kpName = n ? n.name : ""; this.treeOpen = false; this.setF("kp", n ? n.id : ""); },
      changeTax() { this.setKp(null); this.loadTree(); },
      open(q) {
        if (this.picking) { this.toggle(q); return; }
        this.qedit = q;
      },
      pageUrl(q) { return q ? `#/batches/${q.batch_id}/select?p=${q.page_idx || 0}` : ""; },
      async changed() {
        const id = this.qedit && this.qedit.id;
        await this.refresh();
        if (id) this.qedit = this.items.find((q) => q.id === id) || null;
        if (this.mode === "kp") this.loadTree();
      },
      // ---- 多选 ----
      toggle(q) { const i = this.picked.indexOf(q.id); if (i >= 0) this.picked.splice(i, 1); else this.picked.push(q.id); },
      pickAll() { this.picked = this.picked.length === this.items.length ? [] : this.items.map((q) => q.id); },
      endPick() { this.picking = false; this.picked = []; },
      async bulk(kind) {
        const ids = this.picked.slice();
        if (!ids.length) return;
        try {
          if (kind === "basket") {
            const r = await WQ.post("/api/basket/add", { child_id: this.childId, question_ids: ids });
            WQ.toast(`已加入练习篮，篮里共 ${r.count} 题`);
          } else if (kind === "mastered" || kind === "unmastered") {
            const m = kind === "mastered";
            await WQ.post("/api/bank/mastered", { question_ids: ids, mastered: m });
            WQ.toast(m ? `已标为掌握 ${ids.length} 题` : `已取消掌握 ${ids.length} 题`, "", async () => {
              await WQ.post("/api/bank/mastered", { question_ids: ids, mastered: !m }); await this.refresh();
            });
          } else if (kind === "delete") {
            const ok = await WQ.confirm({ title: `删除 ${ids.length} 道题`, action: "删除", danger: true,
              message: "放进回收站，需要时可以找回；选题页上也会取消选中。" });
            if (!ok) return;
            await WQ.post("/api/bank/delete", { question_ids: ids });
            WQ.toast(`已放进回收站 ${ids.length} 题`, "", async () => {
              await WQ.post("/api/trash/restore", { question_ids: ids }); await this.refresh();
            });
          }
          this.endPick();
          await this.refresh();
          if (this.mode === "kp") this.loadTree();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      // ---- 练习篮 ----
      async openBasket() {
        try { this.basket = (await WQ.get(`/api/basket?child_id=${this.childId}`)).items; this.showBasket = true; }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      dragBasket(e) {
        WQ.dragSort(e, async (from, to) => {
          const old = this.basket;
          this.basket = WQ.moveItem(old, from, to);
          try { await WQ.put("/api/basket/order", { child_id: this.childId, question_ids: this.basket.map((q) => q.id) }); }
          catch (err) { this.basket = old; WQ.toast(err.message, "error"); }
        });
      },
      async basketRemove(q) {
        try {
          const r = await WQ.post("/api/basket/remove", { child_id: this.childId, question_ids: [q.id] });
          this.basket = this.basket.filter((x) => x.id !== q.id); this.basketCount = r.count;
          const it = this.items.find((x) => x.id === q.id); if (it) it.in_basket = false;
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async basketClear() {
        const ok = await WQ.confirm({ title: "清空练习篮", action: "清空", message: "只是从练习篮里拿出来，题目还在题库里。" });
        if (!ok) return;
        try { await WQ.post("/api/basket/clear", { child_id: this.childId }); this.basket = []; this.basketCount = 0; this.load(false); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div class="bank">
        <div class="page-head">
          <h1>题库 <span class="faint small">{{ total }}</span></h1>
          <!-- 手机：只放练习篮、新建、⋯；电脑：全部露出来 -->
          <div class="head-actions" v-if="store.mobile">
            <button class="btn btn-sm" @click="openBasket">练习篮 {{ basketCount }}</button>
            <button class="btn btn-sm btn-primary" @click="showNew=true" aria-label="新建题目" title="新建题目">＋</button>
            <button class="btn btn-sm btn-ghost more-btn" @click="headMore=true" aria-label="更多">⋯<i class="dot" v-if="trashN"></i></button>
          </div>
          <div class="head-actions" v-else>
            <div class="act-group">
              <button class="btn btn-sm btn-primary" @click="showNew=true" title="已经有文字和图片的题，直接存进题库">＋ 新建题目</button></div>
            <div class="act-group">
              <a class="btn btn-sm btn-ghost" href="#/stats">统计</a>
              <button class="btn btn-sm btn-ghost" @click="openExport">导出</button></div>
            <div class="act-group">
              <button class="btn btn-sm" @click="openBasket">练习篮 {{ basketCount }}</button>
              <a class="btn btn-sm btn-ghost" href="#/trash">回收站<span class="cnt" v-if="trashN">{{ fmt.count(trashN) }}</span></a></div>
          </div>
        </div>
        <Modal :show="headMore" title="更多" @close="headMore=false">
          <div class="sheet-list">
            <a class="sheet-item" href="#/stats" @click="headMore=false">统计</a>
            <button class="sheet-item" @click="headMore=false; openExport()">导出</button>
            <a class="sheet-item" href="#/trash" @click="headMore=false">回收站<span class="cnt" v-if="trashN">{{ fmt.count(trashN) }}</span></a>
          </div>
        </Modal>
        <div class="filter-panel">
        <div class="bank-bar">
          <div class="segmented">
            <button :class="{active: mode==='time'}" @click="mode='time'">按时间</button>
            <button :class="{active: mode==='kp'}" @click="mode='kp'">按知识点</button>
          </div>
          <input class="input bank-search" v-model="f.q" @input="search" placeholder="搜题目文字或备注">
        </div>
        <div class="bank-filters">
          <select class="select" :value="f.subject" @change="setF('subject', $event.target.value)">
            <option value="">全部学科</option><option v-for="s in facets.subjects" :key="s" :value="s">{{ s }}</option></select>
          <select class="select" :value="f.grade" @change="setF('grade', $event.target.value)">
            <option value="">全部年级</option><option v-for="g in facets.grades" :key="g.value" :value="g.value">{{ g.label }}</option></select>
          <DateFilter :value="f.range" what="作业日期" @change="setF('range', $event)"/>
          <select class="select" :value="f.qtype" @change="setF('qtype', $event.target.value)">
            <option value="">全部题型</option><option v-for="t in facets.qtypes" :key="t" :value="t">{{ t }}</option></select>
          <select class="select" :value="f.purpose" @change="setF('purpose', $event.target.value)">
            <option value="">错题和习题</option><option value="wrong">只看错题</option><option value="practice">只看习题</option></select>
        </div>
        <div class="bank-status">
          <div class="bs-group"><span class="bs-label">掌握</span>
            <button v-for="x in masteryOpts" :key="x[0]" class="chip" :class="{active: f.mastery === x[0]}"
                    @click="setF('mastery', x[0])">{{ x[1] }}<span class="cnt" :title="cnt[x[2]]">{{ fmt.count(cnt[x[2]]) }}</span></button></div>
          <div class="bs-group"><span class="bs-label">要处理</span>
            <button v-for="x in issueOpts" :key="x[0]" class="chip" :class="{active: f.flag === x[0]}"
                    @click="setF('flag', f.flag === x[0] ? '' : x[0])">{{ x[1] }}<span class="cnt" :title="cnt[x[0]]">{{ fmt.count(cnt[x[0]]) }}</span></button></div>
        </div>
        </div>
        <div class="info-box bank-note" v-if="viewNone">正在看「未指定孩子」的 {{ total }} 道题。多选后点“改归属”分给孩子。
          <button class="btn btn-sm" @click="setNone(false)">返回</button></div>
        <div class="info-box bank-note" v-else-if="unassigned">有 {{ unassigned }} 道题还没指定是哪个孩子的。
          <button class="btn btn-sm" @click="setNone(true)">去看看</button></div>

        <div :class="{'bank-split': mode==='kp'}">
          <aside class="card kp-panel" v-if="mode==='kp'">
            <div class="list-empty" v-if="!taxes.length">还没有启用的图谱。<a href="#/settings/tax">去导入</a></div>
            <template v-else>
              <select class="select" v-model="taxId" @change="changeTax" v-if="taxes.length > 1">
                <option v-for="t in taxes" :key="t.id" :value="t.id">{{ t.name }}</option></select>
              <button class="btn btn-sm kp-current" type="button" @click="treeOpen=!treeOpen">
                {{ kpName || '全部知识点' }} {{ treeOpen ? '▴' : '▾' }}</button>
              <div class="kp-tree" :class="{open: treeOpen}">
                <div class="kp-line" :class="{active: !f.kp}"><span class="kp-tog"></span>
                  <button class="kp-name" type="button" @click="setKp(null)">全部</button></div>
                <KpNode v-for="n in tree" :key="n.id" :n="n" :sel="f.kp" @pick="setKp"/>
                <div class="small faint" style="padding:8px" v-if="!tree.length">这些题还没有挂上这套图谱的知识点</div>
              </div>
            </template>
          </aside>

          <section>
            <div class="pick-bar">
              <button class="btn btn-sm" v-if="!picking && items.length" @click="picking=true">多选</button>
              <template v-if="picking">
                <button class="btn btn-sm" @click="pickAll">{{ picked.length === items.length ? '全不选' : '全选' }}</button>
                <span class="small muted">已选 {{ picked.length }} 题</span>
                <button class="btn btn-sm btn-ghost" @click="endPick">取消</button>
              </template>
              <span class="small faint" v-if="f.kp">知识点：{{ kpName }}</span>
              <SortBar style="margin-left:auto" :options="sortOptions" :value="sortv" store="bank" @change="setSort"/>
            </div>
            <div class="list" v-if="!items.length && !loading"><div class="list-empty">
              {{ total === 0 && !f.q && !f.subject && !f.flag && !f.mastery && !f.kp ? '题库还是空的：上传作业、选题、识别后，题目会出现在这里' : '没有符合条件的题' }}</div></div>
            <template v-for="g in (byDay ? groups : [{day: '', items}])" :key="g.day || 'all'">
              <div class="day-head" v-if="g.day">{{ g.day }}</div>
              <div class="q-list">
                <div class="q-card" v-for="q in g.items" :key="q.id" :class="{picked: picked.includes(q.id)}" @click="open(q)">
                  <span class="q-check" v-if="picking">{{ picked.includes(q.id) ? '✓' : '' }}</span>
                  <div class="q-img"><img :src="q.image_hash ? thumb(q.image_hash, 480) : WQ.NOIMG" alt="" loading="lazy"></div>
                  <div class="q-body">
                    <div class="q-meta">
                      <span v-if="q.subject">{{ q.subject }}</span><span v-if="q.qtype">{{ q.qtype }}</span>
                      <span class="faint" v-if="!byDay">{{ q.day }}</span>
                      <span class="badge" :class="q.purpose==='practice' ? 'purpose' : 'wrong'" v-if="!f.purpose || q.own_purpose"
                            :title="q.own_purpose ? '这道题单独改过（上传时选的是' + (q.purpose==='practice' ? '错题' : '习题') + '）' : ''">
                        {{ q.purpose==='practice' ? '习题' : '错题' }}<template v-if="q.own_purpose">·改</template></span>
                      <span class="badge" v-if="q.papers">组卷 {{ q.papers }} 次</span>
                      <span class="badge primary" v-if="q.in_basket">在练习篮</span>
                      <span class="badge ok" v-if="q.mastered">已掌握</span>
                      <span class="badge warn" v-if="q.review">要看一下</span>
                    </div>
                    <Stem class="q-stem" :class="{clamp4: hit(q)}" clamp :hl="f.q" :text="q.stem || (q.status==='failed' ? '识别失败' : '（没有文字）')"/>
                    <div class="q-hit small" v-if="hit(q)" v-html="hit(q)"></div>
                    <div class="q-kps" v-if="q.kps.length">
                      <span class="kp-chip" :class="{tb: k.kind==='textbook'}" v-for="k in q.kps.slice(0,3)" :key="k.id"><span>{{ k.name }}</span></span>
                    </div>
                  </div>
                </div>
              </div>
            </template>
            <Pager :total="total" :page="page" :size="size" :count="page * size + items.length" :loading="loading"
                   @more="load(true)" @page="toPage"/>
          </section>
        </div>

        <div class="pick-actions" v-if="picking && picked.length">
          <!-- 手机：只放最常用的“加入练习篮”，其他收进“更多”；电脑：一排都放 -->
          <template v-if="store.mobile">
            <button class="btn btn-primary" style="flex:1" @click="bulk('basket')">加入练习篮（{{ picked.length }} 题）</button>
            <button class="btn" @click="moreOpen=true">更多…</button>
          </template>
          <template v-else>
            <button class="btn btn-primary" @click="bulk('basket')">加入练习篮</button>
            <button class="btn" v-if="f.mastery !== 'done'" @click="bulk('mastered')">已掌握</button>
            <button class="btn" v-if="f.mastery !== 'todo'" @click="bulk('unmastered')">取消已掌握</button>
            <button class="btn" @click="openOwner">改归属</button>
            <button class="btn btn-danger" @click="bulk('delete')">删除</button>
          </template>
        </div>
        <Modal :show="moreOpen" :title="'已选 ' + picked.length + ' 题'" @close="moreOpen=false">
          <div class="sheet-list">
            <button class="sheet-item" v-if="f.mastery !== 'done'" @click="moreOpen=false; bulk('mastered')">标为已掌握</button>
            <button class="sheet-item" v-if="f.mastery !== 'todo'" @click="moreOpen=false; bulk('unmastered')">取消已掌握</button>
            <button class="sheet-item" @click="moreOpen=false; openOwner()">改归属（分给哪个孩子）</button>
            <button class="sheet-item danger" @click="moreOpen=false; bulk('delete')">删除（放进回收站）</button>
          </div>
        </Modal>

        <Modal :show="showOwner" :title="'改归属（' + picked.length + ' 题）'" @close="showOwner=false">
          <div class="field" style="margin-bottom:0"><label>改到哪个孩子名下</label>
            <select class="select" v-model="ownerTo">
              <option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option>
              <option value="">未指定</option></select>
            <span class="hint">年级会按这个孩子和作业日期重新算。</span></div>
          <template #foot>
            <button class="btn" @click="showOwner=false">取消</button>
            <button class="btn btn-primary" @click="doOwner">确定</button>
          </template>
        </Modal>

        <QuestionModal :q="qedit" :has-tax="taxes.length > 0" :child-id="childId" :page-url="pageUrl(qedit)"
                       @close="qedit=null" @changed="changed"/>

        <Modal :show="showBasket" :title="'练习篮（' + basket.length + ' 题）'" wide @close="showBasket=false">
          <div class="list-empty" v-if="!basket.length">练习篮是空的。在题库里点开题目“加入练习篮”，或者多选后加入。</div>
          <div class="small faint" v-if="basket.length > 1" style="margin-bottom:4px">按住右边的 ≡ 上下拖动调整顺序，生成的卷子按这个顺序出题。</div>
          <div class="basket-row" v-for="(q, i) in basket" :key="q.id" data-sort>
            <b>{{ i + 1 }}</b>
            <div class="q-img" style="flex-basis:30%"><img :src="q.image_hash ? thumb(q.image_hash, 480) : WQ.NOIMG" alt=""></div>
            <Stem class="q-stem grow" clamp :text="q.stem"/>
            <button class="btn btn-ghost btn-icon" @click="basketRemove(q)" aria-label="拿出来"><Icon name="close" small/></button>
            <button class="drag-handle" v-if="basket.length > 1" @pointerdown="dragBasket($event)" aria-label="拖动调整顺序" title="按住拖动调整顺序">≡</button>
          </div>
          <template #foot>
            <button class="btn btn-ghost" v-if="basket.length" @click="basketClear" style="margin-right:auto">清空</button>
            <button class="btn" @click="showBasket=false">关闭</button>
            <button class="btn btn-primary" v-if="basket.length" @click="showBasket=false; showMake=true">生成练习卷</button>
          </template>
        </Modal>
        <Modal :show="showExport" title="导出" @close="showExport=false">
          <template v-if="expDone">
            <div class="info-box" style="margin:0">已经生成好了：{{ expDone.msg }}。点下面的按钮下载。</div>
            <div class="btn-row" style="margin-top:14px;justify-content:center">
              <a class="btn btn-primary btn-lg" :href="expDone.url" :download="expDone.name">下载 {{ expDone.name }}</a></div>
            <p class="small faint" style="margin:12px 0 0">文件在 NAS 上留一天，过后要重新导出。</p>
          </template>
          <template v-else>
          <div class="field"><label>导出哪些题</label>
            <div class="segmented">
              <button type="button" :class="{active: exp.scope==='filter'}" @click="exp.scope='filter'">当前筛选的题</button>
              <button type="button" :class="{active: exp.scope==='picked'}" :disabled="!picked.length" @click="exp.scope='picked'">选中的 {{ picked.length }} 题</button>
            </div>
            <span class="hint">按当前的筛选条件导出（学科、时间、知识点、掌握情况等）。要挑着导，先点“多选”。</span></div>
          <div class="field" style="margin-bottom:0"><label>格式</label>
            <div class="segmented">
              <button type="button" :class="{active: exp.format==='excel'}" @click="exp.format='excel'">Excel 清单</button>
              <button type="button" :class="{active: exp.format==='package'}" @click="exp.format='package'">题目包</button>
              <button type="button" :class="{active: exp.format==='pages'}" @click="exp.format='pages'">原页面</button>
            </div>
            <span class="hint">{{ {excel: '题干、题型、知识点、日期、掌握情况，用 Excel 打开筛选、统计',
                                  package: '带截图和插图的 zip，可以在另一台错题本上导入（设置 → 备份 → 导入题目包）',
                                  pages: '这些题所在的整页原照片（带作答痕迹）。几道题在同一页的只出一次；原照片已删除的题跳过。一次最多 200 页'}[exp.format] }}</span></div>
          <div class="q-group" style="margin-bottom:0" v-if="exp.format==='pages'">
            <div class="q-group-head">原页面</div>
            <div class="field"><label>文件</label>
              <div class="segmented">
                <button type="button" :class="{active: exp.pagesAs==='pdf'}" @click="exp.pagesAs='pdf'">PDF</button>
                <button type="button" :class="{active: exp.pagesAs==='zip'}" @click="exp.pagesAs='zip'">图片包</button>
              </div>
              <span class="hint">{{ exp.pagesAs==='pdf' ? '一页照片占一张 A4，方便打印' : 'zip 里是原图，文件名“日期_孩子_第几页”，方便存档' }}</span></div>
            <label class="check-row" style="margin-top:0"><input type="checkbox" v-model="exp.mark">
              <span>用红框标出导出的题<span class="small faint"><br>不勾就是原样的照片</span></span></label>
          </div>
          </template>
          <template #foot>
            <template v-if="expDone">
              <button class="btn" @click="expDone=null">再导出别的</button>
              <button class="btn" @click="showExport=false">关闭</button>
            </template>
            <template v-else>
            <button class="btn" @click="showExport=false">取消</button>
            <button class="btn btn-primary" :disabled="exporting" @click="doExport">{{ exporting ? '正在导出…' : '导出' }}</button>
            </template>
          </template>
        </Modal>
        <NewQuestion :show="showNew" :child-id="childId" :has-tax="taxes.length > 0" @close="showNew=false" @saved="refresh"/>
        <MakePaper :show="showMake" :child-id="childId" :count="basketCount" @close="showMake=false" @done="showMake=false"/>
      </div>`,
  };

  // ---------- 回收站 ----------
  WQ.pages.Trash = {
    data() { return { t: { batches: [], questions: [], papers: [], counts: { batches: 0, questions: 0, papers: 0 } },
                      picked: [], loading: false, more: "" }; },
    computed: {
      store() { return WQ.store; },
      n() { return this.t.counts; },
      total() { return this.n.batches + this.n.questions + this.n.papers; },
    },
    mounted() { this.load(); },
    methods: {
      thumb,
      childName(id) { const c = WQ.store.children.find((x) => x.id === id); return c ? c.name : ""; },
      async load() {
        this.loading = true;
        try { this.t = await WQ.get("/api/trash"); this.picked = []; } catch (e) { WQ.toast(e.message, "error"); }
        this.loading = false;
      },
      toggle(q) { const i = this.picked.indexOf(q.id); if (i >= 0) this.picked.splice(i, 1); else this.picked.push(q.id); },
      // 只清空某一类：上传记录 / 题目 / 练习卷
      async purgeSection(sec) {
        const name = { batches: "上传记录", questions: "题目", papers: "练习卷" }[sec];
        const unit = { batches: "条", questions: "道", papers: "张" }[sec];
        const pw = await WQ.askPassword({ title: `清空回收站里的${name}`, action: "彻底删除",
          message: `回收站里的 ${this.n[sec]} ${unit}${name}会被彻底删除，不能再找回；另外两类不动。` +
            (sec === "batches" ? "上传记录只删照片和选题过程，留在题库里的题不受影响。" : "") });
        if (!pw) return;
        try {
          const r = await WQ.post("/api/trash/purge", { section: sec, password: pw });
          WQ.toast(`已删除 ${r.batches} 批、${r.questions} 道题、${r.papers} 张卷子`); this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      // 每类先显示 30 条，点"再显示"接着加载
      async loadMore(sec) {
        if (this.more) return;
        this.more = sec;
        try {
          const r = await WQ.get(`/api/trash?section=${sec}&offset=${this.t[sec].length}&limit=60`);
          const have = new Set(this.t[sec].map((x) => x.id));
          this.t[sec].push(...r.items.filter((x) => !have.has(x.id)));
          this.t.counts[sec] = r.total;
        } catch (e) { WQ.toast(e.message, "error"); }
        this.more = "";
      },
      async restore(batchIds, qids, pids) {
        try { await WQ.post("/api/trash/restore", { batch_ids: batchIds, question_ids: qids, paper_ids: pids || [] }); WQ.toast("已找回"); this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async purgeOld() {
        const d = this.t.keep_days;
        const pw = await WQ.askPassword({ title: `清理 ${d} 天前删除的`, action: "彻底删除",
          message: `删除超过 ${d} 天的 ${this.t.old_count} 项会被彻底删除，不能再找回。天数可以在 设置 → 系统 里改。` });
        if (!pw) return;
        try {
          const r = await WQ.post("/api/trash/purge", { older_than_days: d, password: pw });
          WQ.toast(`已删除 ${r.batches} 批、${r.questions} 道题、${r.papers} 张卷子`); this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async purge(batchIds, qids, all, pids) {
        pids = pids || [];
        const n = all ? this.total : batchIds.length + qids.length + pids.length;
        const msg = `${all ? "回收站里全部" : "选中的"} ${n} 项会被彻底删除，不能再找回。` +
          (all || batchIds.length ? "上传记录只删照片和选题过程，留在题库里的题不受影响。" : "");
        let pw = "";
        if (all) {                 // 全部清理要输入密码；单条、勾选的几条确认一下就行
          pw = await WQ.askPassword({ title: "清空回收站", action: "彻底删除", message: msg });
          if (!pw) return;
        } else if (!(await WQ.confirm({ title: "彻底删除", action: "彻底删除", danger: true, message: msg }))) return;
        try {
          const r = await WQ.post("/api/trash/purge", { batch_ids: batchIds, question_ids: qids, paper_ids: pids, all: !!all,
                                                        password: pw });
          WQ.toast(`已删除 ${r.batches} 批、${r.questions} 道题、${r.papers} 张卷子`); this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div>
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" href="#/bank" aria-label="返回"><Icon name="back"/></a>
          <h1>回收站</h1>
          <button class="btn btn-sm" v-if="t.old_count" @click="purgeOld">清理 {{ t.keep_days }} 天前的 {{ t.old_count }} 项</button>
          <button class="btn btn-sm btn-danger" v-if="total" @click="purge([], [], true)">全部清理</button>
        </div>
        <p class="small faint" style="margin-top:0">删除的上传记录、题目和练习卷先放在这里，可以找回；点“彻底删除”后才真正删掉，空出硬盘（“清空”“清理 N 天前的”“全部清理”要输入登录密码）；不会自动删除。</p>
        <div class="card">
          <div class="card-head" style="margin-bottom:6px"><h3 style="flex:1">上传记录 <span class="faint small">{{ n.batches }}</span></h3>
            <button class="btn btn-sm btn-ghost danger-text" v-if="n.batches" @click="purgeSection('batches')">清空</button></div>
          <div class="list">
            <div class="list-empty" v-if="!t.batches.length">没有</div>
            <div class="list-row" v-for="b in t.batches" :key="b.id">
              <div class="grow"><div class="title">{{ b.day }} · {{ b.purpose === 'practice' ? '习题' : '错题' }}</div>
                <div class="small muted">{{ childName(b.child_id) }} · {{ b.page_count }} 页
                  <span v-if="b.with_questions"> · 连同 {{ b.with_questions }} 道题一起删的</span>
                  <span v-if="b.questions"> · {{ b.questions }} 道题留在题库</span></div></div>
              <a class="btn btn-sm btn-ghost" :href="'#/batches/' + b.id">看看</a>
              <button class="btn btn-sm" @click="restore([b.id], [])">找回</button>
              <button class="btn btn-sm btn-ghost danger-text" @click="purge([b.id], [])">彻底删除</button>
            </div>
          </div>
          <button class="btn btn-sm btn-ghost more-btn" v-if="t.batches.length < n.batches" :disabled="!!more"
                  @click="loadMore('batches')">再显示（还有 {{ n.batches - t.batches.length }} 条）</button>
        </div>
        <div class="card" style="margin-top:12px">
          <div class="card-head" style="margin-bottom:6px"><h3 style="flex:1">练习卷 <span class="faint small">{{ n.papers }}</span></h3>
            <button class="btn btn-sm btn-ghost danger-text" v-if="n.papers" @click="purgeSection('papers')">清空</button></div>
          <div class="list">
            <div class="list-empty" v-if="!t.papers.length">没有</div>
            <div class="list-row" v-for="p in t.papers" :key="p.id">
              <div class="grow"><div class="title">{{ p.title }}</div>
                <div class="small muted">{{ childName(p.child_id) }} · {{ p.questions }} 题 · 练习码 {{ p.code }}</div></div>
              <button class="btn btn-sm" @click="restore([], [], [p.id])">找回</button>
              <button class="btn btn-sm btn-ghost danger-text" @click="purge([], [], false, [p.id])">彻底删除</button>
            </div>
          </div>
          <button class="btn btn-sm btn-ghost more-btn" v-if="t.papers.length < n.papers" :disabled="!!more"
                  @click="loadMore('papers')">再显示（还有 {{ n.papers - t.papers.length }} 张）</button>
        </div>
        <div class="card" style="margin-top:12px">
          <div class="card-head" style="margin-bottom:6px"><h3 style="flex:1">题目 <span class="faint small">{{ n.questions }}</span>
            <span class="small faint" style="font-weight:normal" v-if="n.questions > 1">（点题目可以多选）</span></h3>
            <template v-if="picked.length">
              <button class="btn btn-sm" @click="restore([], picked)">找回 {{ picked.length }} 题</button>
              <button class="btn btn-sm btn-ghost danger-text" @click="purge([], picked)">彻底删除</button>
            </template>
            <button class="btn btn-sm btn-ghost danger-text" v-else-if="n.questions" @click="purgeSection('questions')">清空</button></div>
          <div class="list-empty" v-if="!t.questions.length">没有</div>
          <div class="q-list">
            <div class="q-card" v-for="q in t.questions" :key="q.id" :class="{picked: picked.includes(q.id)}" @click="toggle(q)">
              <span class="q-check">{{ picked.includes(q.id) ? '✓' : '' }}</span>
              <div class="q-img"><img :src="q.image_hash ? thumb(q.image_hash, 480) : WQ.NOIMG" alt="" loading="lazy"></div>
              <div class="q-body"><div class="q-meta"><span>{{ q.day }}</span><span>{{ q.subject }}</span>
                <span class="badge primary" v-if="q.merged" title="跨页合并时并进了别的题；在上传记录里拆开合并，会自动找回">已并进跨页题</span></div>
                <Stem class="q-stem" clamp :text="q.stem || '（没有文字）'"/>
                <div class="q-card-btns">
                  <button class="btn btn-sm" @click.stop="restore([], [q.id])">找回</button>
                  <button class="btn btn-sm btn-ghost danger-text" @click.stop="purge([], [q.id])">彻底删除</button></div></div>
            </div>
          </div>
          <button class="btn btn-sm btn-ghost more-btn" v-if="t.questions.length < n.questions" :disabled="!!more"
                  @click="loadMore('questions')">再显示（还有 {{ n.questions - t.questions.length }} 题）</button>
        </div>
      </div>`,
  };
})();
