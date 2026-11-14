/* 设置：孩子 / 系统 / 任务 / 安全 / 关于 */
(function () {
  const TABS = [
    { key: "children", label: "孩子" },
    { key: "services", label: "切题" },
    { key: "recog", label: "识别" },
    { key: "tax", label: "图谱" },
    { key: "system", label: "系统" },
    { key: "backup", label: "备份" },
    { key: "tasks", label: "任务" },
    { key: "security", label: "安全" },
    { key: "about", label: "关于" },
  ];

  // ---------- 孩子 ----------
  const ChildrenTab = {
    data() {
      const y = new Date().getFullYear();
      return { show: false, form: { id: "", name: "", enroll_year: "", note: "" }, busy: false,
               years: Array.from({ length: 27 }, (_, i) => y + 6 - i) };   // 和服务器的范围一致：今年 +6 到 -20
    },
    computed: { list() { return WQ.store.children; }, def() { return WQ.store.defaultChild; } },
    methods: {
      async setDefault(c) {
        try { await WQ.post(`/api/children/${c.id}/default`); await WQ.loadChildren(); WQ.toast(`「${c.name}」设为默认`); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      open(c) {
        this.form = c ? { id: c.id, name: c.name, enroll_year: c.enroll_year || "", note: c.note }
                      : { id: "", name: "", enroll_year: "", note: "" };
        this.show = true;
      },
      async save() {
        if (!this.form.name.trim() || this.busy) return;
        this.busy = true;
        const body = { name: this.form.name, enroll_year: this.form.enroll_year ? Number(this.form.enroll_year) : null,
                       note: this.form.note };
        try {
          if (this.form.id) await WQ.put(`/api/children/${this.form.id}`, body);
          else {
            const c = await WQ.post("/api/children", body);
            if (!WQ.store.childId) WQ.setChild(c.id);
          }
          await WQ.loadChildren();
          this.show = false;
          WQ.toast("已保存");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      async remove(c) {
        const pw = await WQ.askPassword({ title: `删除「${c.name}」`, action: "删除",
          message: "删除后不能恢复。以后这个孩子名下有题目时，需要先处理题目才能删除。" });
        if (!pw) return;
        try {
          await WQ.post(`/api/children/${c.id}/delete`, { password: pw });
          await WQ.loadChildren();
          WQ.toast("已删除");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div>
        <div class="list">
          <div class="list-head">
            <span class="grow muted small">共 {{ list.length }} 个孩子</span>
            <button class="btn btn-primary btn-sm" @click="open()"><Icon name="plus" small/>添加</button>
          </div>
          <div class="list-empty" v-if="!list.length">还没有添加孩子</div>
          <div class="list-row" v-for="c in list" :key="c.id">
            <Icon name="user"/>
            <div class="grow">
              <div class="title">{{ c.name }} <span class="badge ok" v-if="c.id===def">默认</span></div>
              <div class="small muted">{{ c.enroll_year ? c.enroll_year + ' 年入学' : '未填入学年份' }}
                <span v-if="c.note"> · {{ c.note }}</span></div>
            </div>
            <span class="badge primary" v-if="c.grade.label">{{ c.grade.label }}</span>
            <button class="btn btn-ghost btn-sm" v-if="c.id!==def && list.length > 1" @click="setDefault(c)">设为默认</button>
            <button class="btn btn-ghost btn-icon" @click="open(c)" aria-label="编辑"><Icon name="edit"/></button>
            <button class="btn btn-ghost btn-icon" @click="remove(c)" aria-label="删除"><Icon name="trash"/></button>
          </div>
        </div>
        <p class="faint small">年级和学期按入学年份自动算：9 月至次年 1 月为上学期，2 月至 8 月为下学期。<br>
          默认孩子：快速组卷、Hermes 不说给谁时，题记到默认孩子名下；没有默认孩子时记为“未指定”，以后在题库里改归属。</p>

        <Modal :show="show" :title="form.id ? '编辑孩子' : '添加孩子'" @close="show=false">
          <div class="field"><label>名字</label>
            <input class="input" v-model="form.name" maxlength="30" @keyup.enter="save"></div>
          <div class="field"><label>入学年份（上小学一年级那年）</label>
            <select class="select" v-model="form.enroll_year">
              <option value="">暂不填写</option>
              <option v-for="y in years" :key="y" :value="y">{{ y }} 年</option>
            </select></div>
          <div class="field"><label>备注</label>
            <input class="input" v-model="form.note" maxlength="200" placeholder="可不填"></div>
          <template #foot>
            <button class="btn" @click="show=false">取消</button>
            <button class="btn btn-primary" :disabled="!form.name.trim() || busy" @click="save">保存</button>
          </template>
        </Modal>
      </div>`,
  };

  // ---------- 设置项列表（系统、安全页共用） ----------
  const SettingList = {
    emits: ["changed"],
    props: { groups: Array },
    data() { return { items: [], edits: {} }; },
    async mounted() { await this.load(); },
    computed: { shown() { return this.items.filter((i) => this.groups.includes(i.group)); } },
    methods: {
      async load() {
        const r = await WQ.get("/api/settings");
        this.items = r.items;
        this.edits = Object.fromEntries(r.items.map((i) => [i.key, i.value]));
      },
      dirty(i) { return String(this.edits[i.key]) !== String(i.value); },
      async save(i) {
        let pw = null;
        if (i.danger) { pw = await WQ.askPassword({ title: `修改「${i.label}」`, action: "保存" }); if (!pw) return; }
        try {
          let v = this.edits[i.key];
          if (i.type === "int") v = Number(v);
          await WQ.put(`/api/settings/${i.key}`, { value: v, password: pw });
          await this.load();
          this.$emit("changed");
          WQ.toast("已保存");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async reset(i) {
        let pw = null;
        if (i.danger) { pw = await WQ.askPassword({ title: `恢复「${i.label}」默认值`, action: "恢复" }); if (!pw) return; }
        try {
          await WQ.post(`/api/settings/${i.key}/reset`, { password: pw });
          await this.load();
          this.$emit("changed");
          WQ.toast("已恢复默认");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div>
        <div class="setting-row" v-for="i in shown" :key="i.key">
          <div class="desc">
            <div class="label-line">{{ i.label }}<span class="badge warn" v-if="i.changed">已修改</span></div>
            <div class="small faint" v-if="i.help">{{ i.help }}</div>
            <div class="small faint" v-if="i.type==='int'">默认：{{ i.default }}{{ i.unit }}</div>
          </div>
          <div class="ctl">
            <select class="select" v-if="i.type==='choice'" v-model="edits[i.key]" @change="save(i)" style="min-width:200px">
              <option v-for="c in i.choices" :key="c.value" :value="c.value">{{ c.label }}</option>
            </select>
            <button v-else-if="i.type==='bool'" class="switch" :class="{on: edits[i.key]}" role="switch"
                    :aria-checked="!!edits[i.key]" :aria-label="i.label" @click="edits[i.key] = !edits[i.key]; save(i)"></button>
            <div class="input-group" v-if="i.type==='int'">
              <input class="input" type="number" :min="i.min" :max="i.max" v-model="edits[i.key]"
                     @keyup.enter="dirty(i) && save(i)">
              <span class="unit">{{ i.unit }}</span>
            </div>
            <input class="input" v-if="i.type==='str'" v-model="edits[i.key]" :placeholder="i.default || ''"
                   style="width:240px;max-width:100%" @keyup.enter="dirty(i) && save(i)">
            <button class="btn btn-primary btn-sm" v-if="(i.type==='int' || i.type==='str') && dirty(i)" @click="save(i)">保存</button>
            <button class="btn btn-sm" v-else-if="i.changed && (i.type==='int' || i.type==='str')" @click="reset(i)">恢复默认</button>
          </div>
        </div>
      </div>`,
  };

  const SystemTab = {
    components: { SettingList },
    template: `<div class="stack">
      <div class="card"><h3 class="card-title">导入</h3><SettingList :groups="['import']"/></div>
      <div class="card"><h3 class="card-title">图片预处理</h3>
        <p class="small faint" style="margin:-6px 0 12px">默认都关着。只影响以后上传的照片；原图一直保留，随时可以改回原图。</p>
        <SettingList :groups="['image']"/></div>
      <div class="card"><h3 class="card-title">后台任务和显示</h3><SettingList :groups="['system','ui']"/></div>
    </div>`,
  };


  // ---------- 服务（切题引擎、密钥、测试、调用记录） ----------
  // 密钥：只能填、不能看，改动要输密码
  const SecretRows = {
    props: { items: Array },
    emits: ["saved"],
    data() { return { editing: "", value: "" }; },
    methods: {
      edit(k) { this.editing = k; this.value = ""; },
      async save(k, clear) {
        const pw = await WQ.askPassword({ title: clear ? "清除密钥" : "保存密钥", action: clear ? "清除" : "保存" });
        if (!pw) return;
        try {
          await WQ.put(`/api/services/secrets/${k}`, { value: clear ? "" : this.value, password: pw });
          this.editing = ""; this.value = "";
          this.$emit("saved");
          WQ.toast(clear ? "已清除" : "已保存");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div>
        <div class="setting-row" v-for="s in items" :key="s.key">
          <div class="desc">
            <div class="label-line">{{ s.label }}</div>
            <div class="small" :class="s.configured ? 'muted' : 'faint'">
              <span class="mono" v-if="s.configured">已填写 {{ s.hint }}</span><span v-else>未填写</span></div>
          </div>
          <div class="ctl" v-if="editing===s.key">
            <input class="input" type="password" v-model="value" autocomplete="off" style="width:220px;max-width:100%"
                   :placeholder="'粘贴' + s.label">
            <button class="btn btn-primary btn-sm" :disabled="!value.trim()" @click="save(s.key)">保存</button>
            <button class="btn btn-sm" @click="editing=''">取消</button>
          </div>
          <div class="ctl" v-else>
            <button class="btn btn-sm" @click="edit(s.key)">{{ s.configured ? '修改' : '填写' }}</button>
            <button class="btn btn-sm btn-ghost" v-if="s.configured" @click="save(s.key, true)">清除</button>
          </div>
        </div>
      </div>`,
  };

  // ---------- 识别（大模型） ----------
  const RecogTab = {
    components: { SettingList, SecretRows },
    data() { return { info: null, secrets: [], testing: "", result: {} }; },
    async mounted() { await this.load(); },
    computed: {
      cards() {
        if (!this.info) return [];
        const used = this.info.status.chain.map((c) => c.name);
        const list = this.info.presets.map((p) => ({ ...p, inUse: used.includes(p.name),
          keys: this.secrets.filter((x) => x.key === p.key) }));
        return list.sort((a, b) => (b.inUse - a.inUse) || (used.indexOf(a.name) - used.indexOf(b.name)));
      },
    },
    methods: {
      async load() {
        try {
          this.info = await WQ.get("/api/recog");
          this.secrets = (await WQ.get("/api/services")).secrets;
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async test(name) {
        this.testing = name;
        try {
          const r = await WQ.post("/api/recog/test", { provider: name });
          this.result = { ...this.result, [name]: r };
          if (r.ok) WQ.toast(`测试成功，用时 ${(r.ms / 1000).toFixed(1)} 秒`);
          else WQ.toast("接口通了，但回复的格式不对，换个模型试试", "error");
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
        this.testing = "";
      },
    },
    template: `
      <div class="stack">
        <div class="card"><h3 class="card-title">识别</h3>
          <SettingList :groups="['recog']" @changed="load"/>
          <div class="chain" v-if="info">
            <span class="small muted">实际顺序：</span>
            <template v-for="(e, i) in info.status.chain" :key="e.name">
              <span class="small faint" v-if="i">→</span>
              <span class="badge" :class="e.ready ? 'ok' : ''" :title="e.message">{{ e.label }}{{ e.ready ? '' : '（不可用）' }}</span>
            </template>
            <span class="small muted" style="margin-left:auto">本月已识别 {{ info.status.used }}{{ info.status.cap ? ' / ' + info.status.cap : '' }} 次</span>
          </div>
          <p class="small faint" style="margin:6px 0 0">把每道题的截图发给模型，认出题目文字、题型和学科。孩子的手写和老师的批改不会抄进来。</p>
        </div>
        <div class="card" v-for="p in cards" :key="p.name">
          <div class="card-head" style="margin-bottom:6px">
            <h3 style="flex:1">{{ p.label }}<span class="badge primary" style="margin-left:8px" v-if="p.inUse">在用</span></h3>
            <span class="badge" :class="p.ready ? 'ok' : ''" :title="p.message">{{ p.ready ? '已配置' : '未配置' }}</span>
            <button class="btn btn-sm" :disabled="!p.ready || testing===p.name" @click="test(p.name)">{{ testing===p.name ? '测试中…' : '测试' }}</button>
          </div>
          <p class="small faint" style="margin:0 0 6px">{{ p.hint }}</p>
          <SettingList :groups="['recog.' + p.name]" @changed="load"/>
          <SecretRows v-if="p.keys.length" :items="p.keys" @saved="load"/>
          <div v-if="result[p.name]" class="test-result">
            <div class="small muted">测试结果（{{ result[p.name].model }}）：</div>
            <pre v-if="result[p.name].result">{{ result[p.name].result.qtype }} · {{ result[p.name].result.subject }}
{{ result[p.name].result.stem }}</pre>
            <pre v-else>{{ result[p.name].raw }}</pre>
          </div>
        </div>
      </div>`,
  };

  // ---------- 知识点图谱 ----------
  const TreeNode = {
    name: "TreeNode",
    props: { n: Object },
    template: `
      <details v-if="n.children.length" class="tree-node">
        <summary :title="n.code.startsWith('auto-') ? '' : '编码 ' + n.code">{{ n.name }} <span class="faint small">（{{ n.children.length }}）</span></summary>
        <div class="tree-kids"><TreeNode v-for="c in n.children" :key="c.id" :n="c"/></div>
      </details>
      <div v-else class="tree-leaf" :title="n.code.startsWith('auto-') ? '' : '编码 ' + n.code">{{ n.name }}</div>`,
  };

  // ---- 图谱编辑：一层层点进去；新建、改名改说明、停用/恢复、移动（电脑上）；旧版本 ----
  // 每个改动单独点“保存”才生效；保存过的点不删，只能停用
  const TaxEditor = {
    props: { tax: Object },
    emits: ["close", "changed"],
    data() { return { tree: [], pathIds: [], showOff: false, sel: null, form: null, adding: false, newForm: { name: "", note: "" },
                      moving: null, busy: false, vers: null }; },
    computed: {
      store: () => WQ.store,
      byId() { const m = {}; const walk = (l) => l.forEach((n) => { m[n.id] = n; walk(n.children); }); walk(this.tree); return m; },
      path() { return this.pathIds.map((id) => this.byId[id]).filter(Boolean); },
      level() {
        const l = this.path.length ? this.path[this.path.length - 1].children : this.tree;
        return this.showOff ? l : l.filter((n) => !n.disabled);
      },
      here() { return this.path.length ? this.path[this.path.length - 1] : null; },
      // 移动时：当前这一层能不能放（不能放到自己或自己的下级里、不能放到停用的点下、不能原地不动）
      canDrop() {
        if (!this.moving) return false;
        if (this.pathIds.includes(this.moving.id)) return false;
        if (this.here && this.here.disabled) return false;
        return (this.here ? this.here.id : null) !== (this.moving.parent_id || null);
      },
      formDirty() { return this.form && this.sel && (this.form.name !== this.sel.name || this.form.note !== (this.sel.note || "")); },
      activeKids() { return this.sel ? this.sel.children.filter((c) => !c.disabled).length : 0; },
    },
    async mounted() { await this.load(); },
    methods: {
      async load() {
        try {
          const t = (await WQ.get(`/api/taxonomies/${this.tax.id}/tree?all=1`)).tree;
          const fix = (l, pid) => l.forEach((n) => { n.parent_id = pid; fix(n.children, n.id); });
          fix(t, null);
          this.tree = t;
          this.pathIds = this.pathIds.filter((id) => this.byId[id]);
          if (this.sel) this.sel = this.byId[this.sel.id] || null;
          WQ.kpTreesClear();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      go(i) { this.pathIds = this.pathIds.slice(0, i); this.adding = false; },
      enter(n) { if (this.moving && n.id === this.moving.id) return; this.pathIds = this.pathIds.concat([n.id]); this.adding = false; },
      rowClick(n) { if (n.children.length && !(this.moving && n.id === this.moving.id)) this.enter(n); else if (!this.moving) this.edit(n); },
      edit(n) { this.sel = n; this.form = { name: n.name, note: n.note || "" }; this.adding = false; },
      cancelEdit() { this.sel = null; this.form = null; },
      async run(fn, msg) {
        this.busy = true;
        try { await fn(); if (msg) WQ.toast(msg); await this.load(); this.$emit("changed"); return true; }
        catch (e) { WQ.toast(e.message, "error"); return false; }
        finally { this.busy = false; }
      },
      async saveEdit() {
        const n = this.sel;
        if (await this.run(() => WQ.put(`/api/kp/nodes/${n.id}`, { name: this.form.name, note: this.form.note }), "已保存")) this.cancelEdit();
      },
      startAdd() { this.adding = true; this.newForm = { name: "", note: "" }; this.cancelEdit(); this.$nextTick(() => this.$refs.newName && this.$refs.newName.focus()); },
      addChild() { const n = this.sel; this.cancelEdit(); this.enter(n); this.startAdd(); },
      async saveNew() {
        const pid = this.here ? this.here.id : null;
        if (await this.run(() => WQ.post(`/api/taxonomies/${this.tax.id}/nodes`, { parent_id: pid, ...this.newForm }), "已新建")) this.adding = false;
      },
      async toggleOff() {
        const n = this.sel;
        if (!n.disabled) {
          const ok = await WQ.confirm({ title: "停用「" + n.name + "」", action: "停用",
            message: (n.questions ? `挂着它的 ${n.questions} 道题照旧显示（标“已停用”），统计照算。` : "") +
                     "以后自动挂知识点、搜索、点选都不再出现它。随时可以恢复。" });
          if (!ok) return;
        }
        if (await this.run(() => WQ.post(`/api/kp/nodes/${n.id}/${n.disabled ? "enable" : "disable"}`), n.disabled ? "已恢复" : "已停用")) this.cancelEdit();
      },
      startMove() { this.moving = this.sel; this.cancelEdit(); },
      async dropHere() {
        const m = this.moving, to = this.here;
        const from = (m.parent_id ? this.byId[m.parent_id].name : "最顶层");
        const ok = await WQ.confirm({ title: "移动「" + m.name + "」", action: "移到这里",
          message: `从「${from}」下面移到「${to ? to.name : "最顶层"}」下面` + (m.children.length ? `，下级跟着一起移` : "") +
                   `。\n挂着的题不受影响；想移回去，再移一次就行。` });
        if (!ok) return;
        if (await this.run(() => WQ.post(`/api/kp/nodes/${m.id}/move`, { parent_id: to ? to.id : null }), "已移动")) this.moving = null;
      },
      async openVersions() {
        try { this.vers = (await WQ.get(`/api/taxonomies/${this.tax.id}/versions`)).items; } catch (e) { WQ.toast(e.message, "error"); }
      },
      async restore(v) {
        const ok = await WQ.confirm({ title: "恢复到旧版本", action: "恢复",
          message: `恢复到 ${v.created_at.replace("T", " ").slice(0, 16)}（${v.reason}）的样子：名称、说明、位置、停用都改回去，那之后新建的点停用。\n恢复前会先把现在的存一份，恢复错了还能再恢复回来。` });
        if (!ok) return;
        if (await this.run(() => WQ.post(`/api/taxonomies/${this.tax.id}/versions/${v.id}/restore`), "已恢复")) { this.vers = null; this.pathIds = []; this.cancelEdit(); }
      },
    },
    template: `
      <div class="tax-edit">
        <div class="tax-edit-bar">
          <label class="check-row" style="margin:0"><input type="checkbox" v-model="showOff"><span>显示已停用</span></label>
          <span style="flex:1"></span>
          <button class="btn btn-sm btn-ghost" @click="openVersions" title="覆盖导入前、每天第一次编辑前自动存的">旧版本</button>
        </div>
        <div class="tax-move-bar" v-if="moving">
          <div>正在移动「<b>{{ moving.name }}</b>」：点进要放到的上级，再点“移到这里”。</div>
          <div class="btn-row"><button class="btn btn-sm btn-primary" :disabled="!canDrop || busy" @click="dropHere">移到这里</button>
            <button class="btn btn-sm" @click="moving=null">取消</button></div>
        </div>
        <div class="kp-path">
          <button type="button" @click="go(0)">全部</button>
          <template v-for="(p, i) in path" :key="p.id"><span>/</span><button type="button" @click="go(i + 1)">{{ p.name }}</button></template>
        </div>
        <div class="tax-form" v-if="sel && form">
          <div class="small faint">{{ sel.disabled ? '已停用 · ' : '' }}挂了 {{ sel.questions || 0 }} 道题{{ sel.children.length ? ' · 下级 ' + sel.children.length + ' 个' : '' }}</div>
          <div class="field"><label>名称</label><input class="input" v-model="form.name" maxlength="60"></div>
          <div class="field"><label>说明 <span class="faint small">会发给模型（前 60 字）。写典型题目和容易混淆的点，比写定义更有用</span></label>
            <textarea class="input" rows="2" v-model="form.note" maxlength="300"></textarea></div>
          <div class="btn-row">
            <button class="btn btn-sm btn-primary" :disabled="!formDirty || busy" @click="saveEdit">保存</button>
            <button class="btn btn-sm" @click="cancelEdit">取消</button>
            <span style="flex:1"></span>
            <button class="btn btn-sm" v-if="!sel.disabled" :disabled="busy" @click="addChild">加下级</button>
            <button class="btn btn-sm" v-if="!store.mobile" :disabled="busy" @click="startMove">移动到…</button>
            <button class="btn btn-sm" :class="sel.disabled ? '' : 'btn-ghost danger-text'" :disabled="busy || (!sel.disabled && activeKids > 0)"
                    :title="!sel.disabled && activeKids ? '下面还有启用中的知识点，先停用下级' : ''" @click="toggleOff">{{ sel.disabled ? '恢复启用' : '停用' }}</button>
          </div>
        </div>
        <div class="kp-results kp-level tax-level">
          <div class="kp-row" v-for="n in level" :key="n.id" :class="{off: n.disabled, on: sel && sel.id===n.id, mv: moving && moving.id===n.id}">
            <button type="button" class="kp-row-main" @click="rowClick(n)">
              <span class="kp-row-name">{{ n.name }}<span class="badge" v-if="n.disabled">已停用</span>
                <span class="small faint" v-if="n.questions">{{ n.questions }} 题</span></span>
              <span class="small faint" v-if="n.children.length">下级 {{ n.children.length }} 个 ›</span>
              <span class="small faint kp-row-note" v-else-if="n.note">{{ n.note }}</span>
            </button>
            <button type="button" class="kp-edit-btn" v-if="!moving" @click="edit(n)" title="改名、说明、停用、移动">编辑</button>
          </div>
          <div class="small faint" style="padding:8px 10px" v-if="!level.length">这一层还没有知识点</div>
        </div>
        <div class="tax-form" v-if="adding">
          <div class="small faint">在「{{ here ? here.name : '最顶层' }}」下面新建（保存前点取消就不会建）</div>
          <div class="field"><label>名称</label><input class="input" ref="newName" v-model="newForm.name" maxlength="60" @keyup.enter="newForm.name.trim() && saveNew()"></div>
          <div class="field"><label>说明 <span class="faint small">可选，会发给模型</span></label>
            <textarea class="input" rows="2" v-model="newForm.note" maxlength="300"></textarea></div>
          <div class="btn-row"><button class="btn btn-sm btn-primary" :disabled="!newForm.name.trim() || busy" @click="saveNew">保存</button>
            <button class="btn btn-sm" @click="adding=false">取消</button></div>
        </div>
        <button class="btn btn-sm" style="margin-top:8px" v-else-if="!moving && !(here && here.disabled)" @click="startAdd">＋ 在这一层新建</button>
        <p class="small faint" v-if="store.mobile" style="margin-top:8px">移动知识点请在电脑上操作。</p>
        <Modal :show="!!vers" title="旧版本" @close="vers=null">
          <div class="small faint" style="margin-bottom:8px">覆盖导入前、每天第一次编辑前自动存一份，留最近 3 份。</div>
          <div class="list" v-if="vers && vers.length">
            <div class="list-row" v-for="v in vers" :key="v.id">
              <div class="grow"><div class="title">{{ v.created_at.replace('T', ' ').slice(0, 16) }}</div>
                <div class="small muted">{{ v.reason }} · {{ v.nodes }} 个点</div></div>
              <button class="btn btn-sm" :disabled="busy" @click="restore(v)">恢复到这一版</button>
            </div>
          </div>
          <div class="list-empty" v-else>还没有旧版本（第一次编辑或覆盖导入时会自动存）</div>
        </Modal>
      </div>`,
  };

  const TaxTab = {
    components: { SettingList, TreeNode, TaxEditor },
    data() { return { items: [], subjects: [], kinds: {}, pv: null, form: null, busy: false, treeOf: null, tree: [], stages: [], editOf: null }; },
    async mounted() { await this.load(); },
    methods: {
      async load() {
        try {
          const r = await WQ.get("/api/taxonomies"); this.items = r.items; this.subjects = r.subjects; this.kinds = r.kinds;
          const st = (await WQ.get("/api/settings")).items.find((i) => i.key === "tax.stages");
          this.stages = st ? st.value.split(",").filter(Boolean) : [];
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async toggleStage(x) {
        const next = this.stages.includes(x) ? this.stages.filter((s) => s !== x) : [...this.stages, x];
        const order = ["小学", "初中", "高中"];
        try {
          await WQ.put("/api/settings/tax.stages", { value: order.filter((s) => next.includes(s)).join(",") });
          this.stages = next;
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      pick(replace) { this.replaceId = replace ? replace.id : null; this.$refs.file.value = ""; this.$refs.file.click(); },
      async chosen(e) {
        const f = e.target.files[0];
        if (!f) return;
        this.busy = true;
        try {
          this.pv = await WQ.upload("/api/taxonomies/preview" + (this.replaceId ? "?replace_id=" + this.replaceId : ""), f);
          const old = this.replaceId && this.items.find((t) => t.id === this.replaceId);
          this.form = { name: old ? old.name : this.pv.name, subject: this.pv.subject, stage: this.pv.stage,
                        kind: this.pv.kind, replace_id: this.replaceId };
        } catch (err) { WQ.toast(err.message, "error"); }
        this.busy = false;
      },
      async doImport() {
        this.busy = true;
        try {
          const r = await WQ.post("/api/taxonomies/import", { token: this.pv.token, ...this.form });
          this.items = r.items; this.pv = null; this.form = null;
          WQ.toast("已导入");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      async toggle(t) {
        try { this.items = (await WQ.put(`/api/taxonomies/${t.id}`, { enabled: !t.enabled })).items; }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async remove(t) {
        const pw = await WQ.askPassword({ title: "删除图谱", action: "删除",
          message: `删除「${t.name}」，${t.questions ? t.questions + " 道题上挂的这套知识点也会去掉。" : ""}不能恢复，删除前可以先导出备份。` });
        if (!pw) return;
        try { this.items = (await WQ.post(`/api/taxonomies/${t.id}/delete`, { password: pw })).items; WQ.toast("已删除"); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async showTree(t) {
        try { this.tree = (await WQ.get(`/api/taxonomies/${t.id}/tree`)).tree; this.treeOf = t; }
        catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div class="stack">
        <div class="card">
          <div class="card-head" style="margin-bottom:6px"><h3 style="flex:1">知识点图谱</h3>
            <button class="btn btn-primary btn-sm" :disabled="busy" @click="pick(null)"><Icon name="plus" small/>导入</button></div>
          <p class="small faint" style="margin:0">识别完的题会自动挂上同学科图谱里最贴切的知识点。支持 JSON 树和 TSV（表头：学科、学段、年级、一级、一级编码……五级、说明）。
            课本目录按年级挂，只看题目年级前后一个学期的章节。</p>
          <input type="file" ref="file" accept=".json,.tsv,.txt,.csv" style="display:none" @change="chosen">
          <div class="setting-row" style="margin-top:8px">
            <div class="desc"><div class="label-line">启用的学段</div>
              <div class="small faint">只给这些学段的题挂知识点。题目的学段由识别时的模型判断，判断不了就按这一批的年级算</div></div>
            <div class="ctl"><div class="segmented multi">
              <button type="button" v-for="x in ['小学','初中','高中']" :key="x" :class="{active: stages.includes(x)}" @click="toggleStage(x)">{{ x }}</button>
            </div></div>
          </div>
          <div class="list" style="margin-top:12px">
            <div class="list-empty" v-if="!items.length">还没有图谱。没有图谱也能用，只是不挂知识点。</div>
            <div class="list-row" v-for="t in items" :key="t.id" style="flex-wrap:wrap;gap:8px">
              <div class="grow" style="min-width:180px">
                <div class="title">{{ t.name }}</div>
                <div class="small muted">{{ t.stage }}{{ t.subject || '不限学科' }} · {{ t.kind_label }} · {{ t.leaves }} 个知识点{{ t.questions ? ' · ' + t.questions + ' 道题在用' : '' }}</div>
              </div>
              <span class="small muted">{{ t.enabled ? '启用' : '停用' }}</span>
              <button class="switch" :class="{on: t.enabled}" role="switch" :aria-checked="t.enabled" title="停用的图谱不参与自动挂知识点" @click="toggle(t)"></button>
              <button class="btn btn-sm" @click="editOf=t">查看 / 编辑</button>
              <a class="btn btn-sm" :href="'/api/taxonomies/' + t.id + '/export'">导出</a>
              <button class="btn btn-sm" @click="pick(t)">覆盖导入</button>
              <button class="btn btn-sm btn-ghost" @click="remove(t)"><Icon name="trash" small/></button>
            </div>
          </div>
        </div>
        <div class="card"><h3 class="card-title">自动挂知识点</h3>
          <p class="small faint" style="margin:0">开关和每月上限在 <a href="#/settings/recog">设置 → 识别</a> 里。</p></div>

        <Modal :show="!!pv" :title="form && form.replace_id ? '覆盖导入' : '导入图谱'" @close="pv=null">
          <template v-if="pv && form">
            <div class="info-box">共 {{ pv.nodes }} 个节点，其中 {{ pv.leaves }} 个最细一级，最深 {{ pv.depth }} 级。
              <span v-if="pv.grades.length">带年级：{{ pv.grades[0] }} ～ {{ pv.grades[pv.grades.length-1] }}。</span>
              <div class="small faint" style="margin-top:6px" v-for="x in pv.sample.slice(0,3)" :key="x">{{ x }}</div></div>
            <div class="warn-box" v-if="pv.warning_count">有 {{ pv.warning_count }} 处问题（不影响导入）：
              <div v-for="w in pv.warnings.slice(0,8)" :key="w">{{ w }}</div></div>
            <div class="info-box" v-if="form.replace_id">按编码对应（没写编码的按完整路径）：对上的知识点保留，题上挂的也保留，名称、说明、位置按文件改；
              新文件里没有的<b>停用，不删</b>，题上挂的照旧；程序里新建的点不动。导入前自动留一份旧版本，可以恢复。
              <div v-if="pv.replace" style="margin-top:6px">对上 {{ pv.replace.kept }} 个，新增 {{ pv.replace.added }} 个，停用 {{ pv.replace.disabled }} 个<template v-if="pv.replace.disabled_used">（其中 {{ pv.replace.disabled_used }} 个有题挂着）</template>。</div></div>
            <div class="field"><label>名称</label><input class="input" v-model="form.name" maxlength="60"></div>
            <div class="field-row">
              <div class="field"><label>学科</label>
                <select class="select" v-model="form.subject"><option value="">不限</option>
                  <option v-for="x in subjects" :key="x" :value="x">{{ x }}</option></select></div>
              <div class="field"><label>学段</label>
                <select class="select" v-model="form.stage"><option value="">不限</option>
                  <option v-for="x in ['小学','初中','高中']" :key="x" :value="x">{{ x }}</option></select></div>
            </div>
            <div class="field"><label>类型</label>
              <div class="segmented">
                <button type="button" v-for="(lb, k) in kinds" :key="k" :class="{active: form.kind===k}" @click="form.kind=k">{{ lb }}</button>
              </div></div>
          </template>
          <template #foot>
            <button class="btn" @click="pv=null">取消</button>
            <button class="btn btn-primary" :disabled="busy || !form || !form.name.trim()" @click="doImport">导入</button>
          </template>
        </Modal>
        <Modal :show="!!editOf" :title="editOf ? editOf.name : ''" wide @close="editOf=null">
          <TaxEditor v-if="editOf" :tax="editOf" @changed="load"/>
        </Modal>
        <Modal :show="!!treeOf" :title="treeOf ? treeOf.name : ''" wide @close="treeOf=null">
          <div class="tree" v-if="treeOf"><TreeNode v-for="n in tree" :key="n.id" :n="n"/></div>
        </Modal>
      </div>`,
  };

  const ServicesTab = {
    components: { SettingList, SecretRows },
    data() { return { info: null, testing: "", logs: [], showLogs: false, open: {} }; },
    async mounted() { await this.load(); },
    computed: {
      groups() {
        if (!this.info) return [];
        const by = (prefix) => this.info.secrets.filter((x) => x.key.startsWith(prefix));
        return [
          { name: "baidu", title: "百度", hint: "百度智能云控制台 → 文字识别 → 应用列表，复制 API Key 和 Secret Key", items: by("baidu.") },
          { name: "aliyun", title: "阿里云", hint: "先在阿里云开通「文字识别 OCR」；再到 RAM 访问控制里创建用户和 AccessKey，给它加上 AliyunOCRFullAccess 权限", items: by("aliyun.") },
        ];
      },
      engine() { return (name) => this.info && this.info.engines.find((e) => e.name === name); },
    },
    methods: {
      fmt: (s) => WQ.fmt.time(s),
      async load() {
        try { this.info = await WQ.get("/api/services"); } catch (e) { WQ.toast(e.message, "error"); }
      },
      async test(name) {
        this.testing = name;
        try {
          const r = await WQ.post("/api/services/test", { engine: name });
          await this.load();
          if (r.questions) WQ.toast(`测试成功：切出 ${r.questions} 道题，用时 ${(r.ms / 1000).toFixed(1)} 秒`);
          else WQ.toast(name === "local" ? "本地切题没在样图上切出题，请联系开发者" : "接口通了，但样图一道题也没切出来，请把调用记录发给开发者", "error");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.testing = "";
        if (this.showLogs) this.loadLogs();
      },
      async loadLogs() {
        this.showLogs = true;
        try { this.logs = (await WQ.get("/api/services/logs?limit=20")).items; } catch (e) { WQ.toast(e.message, "error"); }
      },
      pretty(t) { try { return JSON.stringify(JSON.parse(t), null, 2); } catch (e) { return t; } },
    },
    template: `
      <div class="stack">
        <div class="card"><h3 class="card-title">切题</h3>
          <SettingList :groups="['split']" @changed="load"/>
          <div class="chain" v-if="info && info.status">
            <span class="small muted">实际顺序：</span>
            <template v-for="(e, i) in info.status.chain" :key="e.name">
              <span class="small faint" v-if="i">→</span>
              <span class="badge" :class="e.ready ? 'ok' : ''" :title="e.message">{{ e.label }}{{ e.cloud && e.cap ? ' · 本月 ' + e.used + '/' + e.cap : (e.cloud ? ' · 本月 ' + e.used : '') }}{{ e.ready ? '' : '（不可用）' }}</span>
            </template>
            <button class="btn btn-sm" style="margin-left:auto" :disabled="testing==='local'" @click="test('local')">{{ testing==='local' ? '测试中…' : '测试本地切题' }}</button>
          </div>
          <p class="small faint" style="margin:6px 0 0" v-if="info && info.status && info.status.chain.some(e => !e.ready)">
            不可用的会被跳过。鼠标停在上面可看原因；额度用完的 6 小时后、密钥问题 10 分钟后会再试，改了密钥或测试成功会立刻恢复。</p>
          <p class="small faint" style="margin:6px 0 0" v-else>外部接口切得更准，但有额度；本地切题不花钱，框可能要手动调整。</p>
        </div>
        <div class="card" v-for="g in groups" :key="g.name">
          <div class="card-head" style="margin-bottom:6px">
            <h3 style="flex:1">{{ g.title }}密钥</h3>
            <span class="badge" :class="engine(g.name) && engine(g.name).ready ? 'ok' : ''">
              {{ engine(g.name) && engine(g.name).ready ? '已配置' : '未配置' }}</span>
            <button class="btn btn-sm" :disabled="!engine(g.name) || !engine(g.name).ready || testing===g.name"
                    @click="test(g.name)">{{ testing===g.name ? '测试中…' : '测试' }}</button>
          </div>
          <p class="small faint" style="margin:0 0 6px">{{ g.hint }}</p>
          <SecretRows :items="g.items" @saved="load"/>
        </div>
        <div class="card">
          <div class="card-head" style="margin-bottom:6px"><h3 style="flex:1">调用记录</h3>
            <button class="btn btn-sm" @click="loadLogs">{{ showLogs ? '刷新' : '查看最近 20 次' }}</button></div>
          <p class="small faint" style="margin:0">接口的原始返回，排查问题用。密钥已打码。</p>
          <div class="list" style="margin-top:10px" v-if="showLogs">
            <div class="list-empty" v-if="!logs.length">还没有调用记录</div>
            <div class="list-row log-row" v-for="l in logs" :key="l.id" style="flex-direction:column;align-items:stretch">
              <div style="display:flex;gap:8px;align-items:center;cursor:pointer" @click="open[l.id] = !open[l.id]">
                <span class="badge" :class="l.ok ? 'ok' : 'danger'">{{ l.ok ? '成功' : '失败' }}</span>
                <span class="grow title small">{{ l.service }} · {{ l.request }}</span>
                <span class="small faint nowrap">{{ fmt(l.at) }} · {{ l.ms }}ms</span>
              </div>
              <pre v-if="open[l.id]">{{ pretty(l.response) }}</pre>
            </div>
          </div>
        </div>
      </div>`,
  };

  // ---------- 任务 ----------
  const STATUS = {
    queued: ["排队中", ""], running: ["运行中", "primary"], done: ["完成", "ok"],
    failed: ["失败", "danger"], canceled: ["已终止", "warn"],
  };
  const TasksTab = {
    data() { return { items: [], counts: {}, filter: "", hasMore: false, timer: null, loading: false }; },
    async mounted() { await this.load(); this.timer = setInterval(this.refreshIfActive, 2000); },
    unmounted() { clearInterval(this.timer); },
    computed: { fmt: () => WQ.fmt },
    methods: {
      st(s) { return STATUS[s] || [s, ""]; },
      async load(more) {
        if (this.loading) return;
        this.loading = true;
        try {
          let url = `/api/tasks?limit=30` + (this.filter ? `&status=${this.filter}` : "");
          if (more && this.items.length) url += `&before=${this.items[this.items.length - 1].id}`;
          const r = await WQ.get(url);
          this.items = more ? this.items.concat(r.items) : r.items;
          this.hasMore = r.has_more;
          this.counts = r.counts;
        } catch (e) { WQ.toast(e.message, "error"); }
        this.loading = false;
      },
      refreshIfActive() {
        if (this.items.some((t) => t.status === "queued" || t.status === "running")) this.load();
      },
      setFilter(f) { this.filter = f; this.load(); },
      async test(fail) {
        try {
          await WQ.post("/api/tasks/selftest", { seconds: fail ? 3 : 10, fail });
          await this.load();
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async cancel(t) {
        try { await WQ.post(`/api/tasks/${t.id}/cancel`); await this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async retry(t) {
        try { await WQ.post(`/api/tasks/${t.id}/retry`); await this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div>
        <div class="list">
          <div class="list-head">
            <div class="chips grow">
              <button class="chip" :class="{active: filter===''}" @click="setFilter('')">全部</button>
              <button class="chip" :class="{active: filter==='queued,running'}" @click="setFilter('queued,running')">
                进行中 {{ (counts.queued||0) + (counts.running||0) }}</button>
              <button class="chip" :class="{active: filter==='failed'}" @click="setFilter('failed')">失败 {{ counts.failed||0 }}</button>
              <button class="chip" :class="{active: filter==='done'}" @click="setFilter('done')">完成 {{ counts.done||0 }}</button>
            </div>
            <button class="btn btn-sm btn-ghost btn-icon" @click="load()" aria-label="刷新" title="刷新"><Icon name="refresh" small/></button>
          </div>
          <div class="list-empty" v-if="!items.length">没有任务</div>
          <div class="list-row" v-for="t in items" :key="t.id" style="align-items:flex-start">
            <span class="dot" :class="{run: t.status==='running'}" style="margin-top:8px"></span>
            <div class="grow">
              <div style="display:flex;gap:8px;align-items:center">
                <span class="title">{{ t.title }}</span>
                <span class="badge" :class="st(t.status)[1]">{{ st(t.status)[0] }}</span>
              </div>
              <div class="small muted">{{ fmt.time(t.created_at) }}
                <span v-if="t.started_at"> · 用时 {{ fmt.duration(t.started_at, t.finished_at) }}</span>
                <span v-if="t.attempts > 1"> · 第 {{ t.attempts }} 次</span></div>
              <div v-if="t.status==='running'" style="margin-top:6px">
                <div class="progress"><div :style="{width: t.progress + '%'}"></div></div>
                <div class="small faint" style="margin-top:4px">{{ t.message }}</div>
              </div>
              <div class="small" style="color:var(--danger);margin-top:4px" v-if="t.error">{{ t.error }}</div>
            </div>
            <button class="btn btn-sm" v-if="t.status==='queued' || t.status==='running'"
                    :disabled="t.cancel_requested" @click="cancel(t)">{{ t.cancel_requested ? '终止中' : '终止' }}</button>
            <button class="btn btn-sm" v-if="t.status==='failed' || t.status==='canceled'" @click="retry(t)">重试</button>
          </div>
        </div>
        <div class="btn-row" style="margin-top:12px;justify-content:center" v-if="hasMore">
          <button class="btn" @click="load(true)" :disabled="loading">加载更多</button></div>

        <div class="card" style="margin-top:16px">
          <h3>部署检查</h3>
          <p class="small muted" style="margin:6px 0 12px">运行一个测试任务，确认后台任务能正常启动、显示进度、终止。</p>
          <div class="btn-row">
            <button class="btn" @click="test(false)">运行 10 秒测试</button>
            <button class="btn" @click="test(true)">测试失败处理</button>
          </div>
        </div>
      </div>`,
  };

  // ---------- 安全 ----------
  const SecurityTab = {
    components: { SettingList },
    data() { return { old: "", pw: "", pw2: "", busy: false, ak: null, newKey: "", uname: "" }; },
    mounted() { this.loadKey(); this.uname = WQ.store.auth.username || ""; },
    computed: {
      curName() { return WQ.store.auth.username || ""; },
      nameProblem() { return WQ.usernameProblem(this.uname); },
      problem() {
        const p = this.pw;
        if (!p) return "";
        if (p.length < 10) return "密码至少 10 位";
        const kinds = [/[A-Za-z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(p)).length;
        if (kinds < 2) return "至少包含字母、数字、符号中的两种";
        if (this.pw2 && this.pw2 !== p) return "两次输入的密码不一样";
        return "";
      },
    },
    methods: {
      async change() {
        if (this.problem || !this.old || this.pw !== this.pw2 || this.busy) return;
        this.busy = true;
        try {
          const r = await WQ.post("/api/auth/password", { old_password: this.old, new_password: this.pw });
          this.old = this.pw = this.pw2 = "";
          WQ.toast(r.other_sessions_removed ? `密码已修改，其他 ${r.other_sessions_removed} 个设备已退出` : "密码已修改");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      async changeName() {
        if (this.nameProblem || this.uname.trim() === this.curName) return;
        const pw = await WQ.askPassword({ title: "修改用户名", action: "修改", message: "" });
        if (!pw) return;
        try {
          await WQ.post("/api/auth/username", { username: this.uname.trim(), password: pw });
          await WQ.refreshAuth();
          WQ.toast("用户名已修改，下次登录用新的用户名");
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      async loadKey() { try { this.ak = await WQ.get("/api/agent-key"); } catch (e) { /* 忽略 */ } },
      async makeKey() {
        const pw = await WQ.askPassword({ title: this.ak && this.ak.exists ? "重新生成接口密钥" : "生成接口密钥",
          action: "生成", message: this.ak && this.ak.exists ? "旧密钥会立即失效，Hermes 里要换成新的。" : "" });
        if (!pw) return;
        try { this.newKey = (await WQ.post("/api/agent-key", { password: pw })).key; this.loadKey(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async delKey() {
        const pw = await WQ.askPassword({ title: "作废接口密钥", action: "作废", message: "Hermes 等程序会立即无法调用。" });
        if (!pw) return;
        try { await WQ.post("/api/agent-key/delete", { password: pw }); this.newKey = ""; this.loadKey(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async copyKey() {
        try { await navigator.clipboard.writeText(this.newKey); WQ.toast("已复制"); }
        catch (e) { WQ.toast("复制不了，请长按选中后手动复制", "error"); }
      },
      async logoutOthers() {
        const pw = await WQ.askPassword({ title: "退出其他设备", action: "退出",
          message: "其他手机、电脑上的登录都会失效，需要重新登录。" });
        if (!pw) return;
        try {
          const r = await WQ.post("/api/auth/logout-others", { password: pw });
          WQ.toast(`已退出 ${r.removed} 个设备`);
        } catch (e) { WQ.toast(e.message, "error"); }
      },
    },
    template: `
      <div class="stack">
        <div class="card">
          <h3 class="card-title">用户名</h3>
          <form @submit.prevent="changeName" style="max-width:360px">
            <div class="field"><label>登录用的用户名 <span class="faint small">（不分大小写）</span></label>
              <input class="input" v-model="uname" autocomplete="username" autocapitalize="off" maxlength="32">
              <span class="hint" style="color:var(--danger)" v-if="uname && nameProblem">{{ nameProblem }}</span></div>
            <button class="btn btn-primary" :disabled="!uname.trim() || !!nameProblem || uname.trim() === curName">修改用户名</button>
          </form>
        </div>
        <div class="card">
          <h3 class="card-title">修改密码</h3>
          <form @submit.prevent="change" style="max-width:360px">
            <div class="field"><label>当前密码</label>
              <input class="input" type="password" v-model="old" autocomplete="current-password"></div>
            <div class="field"><label>新密码</label>
              <input class="input" type="password" v-model="pw" autocomplete="new-password">
              <span class="hint">至少 10 位，包含字母、数字、符号中的两种</span></div>
            <div class="field"><label>再输入一次</label>
              <input class="input" type="password" v-model="pw2" autocomplete="new-password">
              <span class="hint" style="color:var(--danger)" v-if="problem">{{ problem }}</span></div>
            <button class="btn btn-primary" :disabled="!old || !pw || pw!==pw2 || !!problem || busy">修改密码</button>
          </form>
        </div>
        <div class="card"><h3 class="card-title">自动退出</h3><SettingList :groups="['security']"/></div>
        <div class="card" v-if="ak">
          <h3 class="card-title">接口密钥（给 Hermes 用）</h3>
          <p class="small muted" style="margin:6px 0 12px">Hermes 等程序用这个密钥调用“快速组卷”，不能删除数据、不能改设置。
            密钥只在生成时显示一次，请复制到 Hermes 的技能配置里。</p>
          <div class="warn-box" v-if="newKey" style="word-break:break-all">新密钥（只显示这一次）：<br><b>{{ newKey }}</b>
            <div style="margin-top:8px"><button class="btn btn-sm" @click="copyKey">复制</button></div></div>
          <div class="small muted" v-if="ak.exists" style="margin:10px 0">已有密钥：末尾 {{ ak.last4 }} · {{ (ak.created_at || '').replace('T', ' ').slice(0, 16) }} 生成
            <span v-if="ak.last_used"> · 最近使用 {{ ak.last_used.replace('T', ' ').slice(0, 16) }}</span></div>
          <div class="btn-row">
            <button class="btn" @click="makeKey">{{ ak.exists ? '重新生成' : '生成密钥' }}</button>
            <button class="btn btn-ghost danger-text" v-if="ak.exists" @click="delKey">作废</button>
          </div>
          <div class="small faint" style="margin-top:10px" v-if="ak.logs.length">最近调用：
            <span v-for="(l, i) in ak.logs.slice(0, 5)" :key="i">{{ l.at.replace('T', ' ').slice(5, 16) }} {{ l.ok ? '成功' : '失败' }}<span v-if="i < Math.min(4, ak.logs.length - 1)">；</span></span></div>
        </div>
        <div class="card">
          <h3 class="card-title">其他设备</h3>
          <p class="small muted" style="margin:6px 0 12px">手机丢了或在别人电脑上登录过，可以让其他设备全部退出。</p>
          <button class="btn btn-danger" @click="logoutOthers">退出其他所有设备</button>
        </div>
      </div>`,
  };

  // ---------- 关于 ----------
  const AboutTab = {
    data() { return { info: null }; },
    async mounted() { this.info = await WQ.get("/api/system/info"); },
    computed: { fmt: () => WQ.fmt },
    template: `
      <div>
        <div class="card" v-if="info">
          <dl class="kv">
            <dt>程序版本</dt><dd>{{ info.version }}</dd>
            <dt>Python</dt><dd>{{ info.python }}</dd>
            <dt>启动时间</dt><dd>{{ fmt.time(info.started_at) }}</dd>
            <dt>主资料库</dt><dd>{{ info.library.name }}<span class="faint small mono"> {{ info.library.id }}</span></dd>
            <dt>资料库格式</dt><dd>第 {{ info.library.schema_version }} 版</dd>
            <dt>资料文件</dt><dd>{{ fmt.num(info.library.files) }} 个，{{ fmt.bytes(info.library.files_bytes) }}</dd>
            <dt>磁盘</dt><dd>剩余 {{ fmt.bytes(info.disk.free) }} / 共 {{ fmt.bytes(info.disk.total) }}</dd>
          </dl>
        </div>
      </div>`,
  };

  // ---------- 备份、恢复、导入题目包 ----------
  const BackupTab = {
    data() {
      return { info: null, timer: null, upPct: null, token: "", restarting: false, imp: { child: "", pct: null, res: null },
               range: { mode: "all", from: "", to: "" }, mg: { list: [], busy: false } };
    },
    computed: {
      store() { return WQ.store; },
      fmt: () => WQ.fmt,
      running() { const t = this.info && this.info.task; return !!t && ["queued", "running"].includes(t.status); },
    },
    watch: {      // 孩子列表加载完后，默认选当前孩子
      "store.children": { immediate: true, handler() {
        if (!this.imp.child || !this.store.children.some((c) => c.id === this.imp.child)) {
          const c = WQ.currentChild(); this.imp.child = c ? c.id : "";
        }
      } },
    },
    mounted() { this.load(); },
    beforeUnmount() { clearTimeout(this.timer); },
    methods: {
      async load() {
        clearTimeout(this.timer);
        try { this.info = await WQ.get("/api/backup"); } catch (e) { WQ.toast(e.message, "error"); }
        if (this.running) this.timer = setTimeout(() => this.load(), 1000);
      },
      async create() {
        const r = this.range.mode === "range" ? { date_from: this.range.from, date_to: this.range.to } : {};
        if (this.range.mode === "range" && !r.date_from && !r.date_to) { WQ.toast("请至少填一个日期，或者选“全部”", "error"); return; }
        try { await WQ.post("/api/backup/create", r); this.load(); } catch (e) { WQ.toast(e.message, "error"); }
      },
      // 合并导入：一次选多个文件，一个一个上传、合并
      async pickMerge(ev) {
        const fs = [...ev.target.files];
        ev.target.value = "";
        if (!fs.length) return;
        const pw = await WQ.askPassword({ title: `合并导入 ${fs.length} 个备份`, action: "开始",
          message: "备份里的数据合并进现在的数据：同一条记录保留最后修改时间更新的那份。建议先下载一份全部备份。" });
        if (!pw) return;
        try { this.token = (await WQ.post("/api/backup/restore/auth", { password: pw })).token; }
        catch (e) { WQ.toast(e.message, "error"); return; }
        this.mg.list = fs.map((f) => ({ name: f.name, state: "等待", res: null }));
        this.mg.busy = true;
        for (let i = 0; i < fs.length; i++) {
          const it = this.mg.list[i];
          try {
            it.state = "上传 0%";
            const r = await WQ.uploadRaw(`/api/backup/merge/upload?token=${encodeURIComponent(this.token)}`, fs[i],
                                         (p) => { it.state = `上传 ${Math.round(p * 100)}%`; });
            for (;;) {
              const t = await WQ.get(`/api/backup/task/${r.task_id}`);
              if (t.status === "done") { it.state = "完成"; it.res = t.result; break; }
              if (["failed", "canceled"].includes(t.status)) { it.state = "失败：" + (t.error || ""); break; }
              it.state = `合并中 ${t.progress}% ${t.message || ""}`;
              await new Promise((ok) => setTimeout(ok, 1000));
            }
          } catch (e) { it.state = "失败：" + e.message; }
        }
        this.mg.busy = false;
      },
      async removeLatest() {
        try { await WQ.post("/api/backup/delete"); this.load(); } catch (e) { WQ.toast(e.message, "error"); }
      },
      async auth(title) {
        const pw = await WQ.askPassword({ title, action: "确定",
          message: "恢复会用备份里的数据替换现在的全部数据（现在的数据会先另存一份）。" });
        if (!pw) return false;
        try { this.token = (await WQ.post("/api/backup/restore/auth", { password: pw })).token; return true; }
        catch (e) { WQ.toast(e.message, "error"); return false; }
      },
      async pickRestore(ev) {
        const f = ev.target.files[0];
        ev.target.value = "";
        if (!f) return;
        if (!(await this.auth("上传备份文件"))) return;
        this.upPct = 0;
        try {
          await WQ.uploadRaw(`/api/backup/restore/upload?token=${encodeURIComponent(this.token)}`, f,
                             (p) => { this.upPct = Math.round(p * 100); });
          WQ.toast("备份文件检查通过");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.upPct = null;
        this.load();
      },
      async confirmRestore() {
        const s = this.info.staged;
        const ok = await WQ.confirm({ title: "恢复并重启", action: "恢复并重启", danger: true,
          message: `用 ${s.created_at.replace("T", " ").slice(0, 16)} 的备份替换现在的全部数据。` +
            "\n现在的数据会挪到“恢复前的数据”里，确认没问题后可以删掉。程序会自动重启，大约半分钟。" });
        if (!ok) return;
        if (!this.token && !(await this.auth("恢复备份"))) return;
        try {
          await WQ.post("/api/backup/restore/confirm", { token: this.token });
          this.restarting = true;
          this.waitBack();
        } catch (e) { WQ.toast(e.message, "error"); this.token = ""; }
      },
      waitBack() {      // 等程序重启完再刷新页面
        let down = false, n = 0;
        const tick = async () => {
          if (++n > 60) { location.reload(); return; }      // 最多等 90 秒
          try {
            const r = await fetch("/api/auth/state", { cache: "no-store" });
            if (r.ok && down) { location.reload(); return; }
            if (!r.ok) down = true;
          } catch (e) { down = true; }
          setTimeout(tick, 1500);
        };
        setTimeout(tick, 1500);
      },
      async cancelRestore() {
        try { await WQ.post("/api/backup/restore/cancel"); this.token = ""; this.load(); } catch (e) { WQ.toast(e.message, "error"); }
      },
      async delOld(o) {
        const pw = await WQ.askPassword({ title: "删除恢复前的数据", action: "删除",
          message: `${o.name} 的数据（${this.fmt.bytes(o.size)}）会被彻底删除，不能找回。` });
        if (!pw) return;
        try { await WQ.post("/api/backup/old/delete", { name: o.name, password: pw }); this.load(); }
        catch (e) { WQ.toast(e.message, "error"); }
      },
      async pickImport(ev) {
        const f = ev.target.files[0];
        ev.target.value = "";
        if (!f || !this.imp.child) return;
        this.imp.pct = 0; this.imp.res = null;
        try {
          this.imp.res = await WQ.uploadRaw(`/api/import/package?child_id=${this.imp.child}`, f,
                                            (p) => { this.imp.pct = Math.round(p * 100); });
        } catch (e) { WQ.toast(e.message, "error"); }
        this.imp.pct = null;
      },
      t: (s) => (s || "").replace("T", " ").slice(0, 16),
    },
    template: `<div class="stack" v-if="info">
      <div class="card">
        <h3 class="card-title">下载备份</h3>
        <p class="small muted" style="margin-top:0">把题库、照片、截图、卷子和设置打成一个 zip 下载下来，自己存到电脑或网盘。
          不包含登录密码和 API Key（恢复后要重新填 Key）。</p>
        <div class="warn-box" v-if="running">正在生成备份：{{ info.task.progress }}% {{ info.task.message }}</div>
        <div class="danger-box" v-else-if="info.task && info.task.status==='failed'">上次生成失败：{{ info.task.error }}</div>
        <div class="list" v-if="info.latest && !running" style="margin-bottom:12px">
          <div class="list-row">
            <div class="grow"><div class="title">{{ info.latest.name }}</div>
              <div class="small muted">{{ t(info.latest.created_at) }} 生成 · {{ fmt.bytes(info.latest.size) }}</div></div>
            <a class="btn btn-primary btn-sm" :href="'/api/backup/file/' + encodeURIComponent(info.latest.name)">下载</a>
            <button class="btn btn-ghost btn-sm" @click="removeLatest">删除</button>
          </div>
        </div>
        <div class="field" style="margin-bottom:10px"><label>备份范围</label>
          <div class="segmented" style="max-width:320px">
            <button type="button" :class="{active: range.mode==='all'}" @click="range.mode='all'">全部</button>
            <button type="button" :class="{active: range.mode==='range'}" @click="range.mode='range'">时间段</button>
          </div></div>
        <div class="range-row" v-if="range.mode==='range'">
          <input class="input" type="date" v-model="range.from" aria-label="开始日期"><span>至</span>
          <input class="input" type="date" v-model="range.to" aria-label="结束日期">
        </div>
        <p class="small faint" v-if="range.mode==='range'" style="margin-top:6px">按最后修改时间：这段时间里新增或改过的题、卷子、上传都进包（连同要用到的照片）。
          开始不填就是从最早开始，结束不填就是到现在。时间段备份只能“合并导入”。</p>
        <button class="btn" :disabled="running" @click="create">{{ info.latest ? '重新生成备份' : '生成备份' }}</button>
        <p class="small faint" style="margin-bottom:0">生成的备份包放在 NAS 上（只留最新一个），下载后可以点“删除”腾出空间。
          硬盘剩余 {{ fmt.bytes(info.free) }}。</p>
      </div>

      <div class="card">
        <h3 class="card-title">整体恢复</h3>
        <template v-if="restarting">
          <div class="warn-box">正在重启程序并恢复数据，完成后页面会自动刷新……</div>
        </template>
        <template v-else-if="info.staged">
          <div class="info-box">已上传、检查通过的备份：{{ t(info.staged.created_at) }} 生成（程序 {{ info.staged.app_version }}），
            {{ info.staged.counts.children }} 个孩子、{{ info.staged.counts.questions }} 道题、{{ info.staged.counts.papers }} 张卷子。</div>
          <div class="btn-row" style="margin-top:12px">
            <button class="btn btn-danger solid" @click="confirmRestore">恢复并重启</button>
            <button class="btn" @click="cancelRestore">不恢复了</button>
          </div>
        </template>
        <template v-else>
          <p class="small muted" style="margin-top:0">用一份“全部”备份替换现在的全部数据（换 NAS、数据坏了时用），要输入登录密码。
            上传后先检查，确认无误再恢复；现在的数据会先另存一份。</p>
          <div class="warn-box" v-if="upPct !== null">正在上传 {{ upPct }}%{{ upPct === 100 ? '，正在检查……' : '' }}</div>
          <label class="btn" v-else>选择备份文件<input type="file" accept=".zip" hidden @change="pickRestore"></label>
        </template>
      </div>

      <div class="card">
        <h3 class="card-title">合并导入</h3>
        <p class="small muted" style="margin-top:0">把一个或多个备份（全部或时间段）合并进现在的数据，不重启、不替换。
          同一条记录保留最后修改时间更新的那份，所以导入顺序无所谓。要输入登录密码。<br>
          注意：回收站里彻底删除过的东西，导入较早的备份会回来。</p>
        <label class="btn" :class="{disabled: mg.busy}">选择备份文件（可多选）<input type="file" accept=".zip" multiple hidden
          :disabled="mg.busy" @change="pickMerge"></label>
        <div class="row-list" style="margin-top:12px" v-if="mg.list.length">
          <div class="kp-weak" v-for="it in mg.list" :key="it.name">
            <div class="grow" style="min-width:0"><div class="kp-weak-name">{{ it.name }}</div>
              <div class="small muted" v-if="it.res">新增 {{ it.res.added }}，更新 {{ it.res.updated }}，
                已有或较旧跳过 {{ it.res.same_or_older }}<span v-if="it.res.conflicts">，冲突跳过 {{ it.res.conflicts }}</span>，
                新文件 {{ it.res.files }} 个</div></div>
            <span class="small" :class="it.state==='完成' ? 'ok-text' : it.state.startsWith('失败') ? 'danger-text' : 'muted'">{{ it.state }}</span>
          </div>
        </div>
      </div>

      <div class="card">
        <h3 class="card-title">导入题目包</h3>
        <p class="small muted" style="margin-top:0">别人用“题库 → 导出 → 题目包”导出的 zip，导入后题目放进下面选的孩子名下。
          已经有的题（同一道）会跳过；知识点要双方用同一套图谱才能挂上。</p>
        <div class="btn-row">
          <select class="select" style="width:auto" v-model="imp.child">
            <option v-for="c in store.children" :key="c.id" :value="c.id">导入给 {{ c.name }}</option></select>
          <span class="small muted" v-if="imp.pct !== null">正在上传 {{ imp.pct }}%</span>
          <label class="btn" v-else :class="{disabled: !imp.child}">选择题目包<input type="file" accept=".zip" hidden
            :disabled="!imp.child" @change="pickImport"></label>
        </div>
        <div class="info-box" style="margin-top:12px" v-if="imp.res">导入了 {{ imp.res.added }} 道题<span v-if="imp.res.skipped">，跳过 {{ imp.res.skipped }} 道已有的</span>。
          <span v-if="imp.res.kps_linked">挂上了 {{ imp.res.kps_linked }} 个知识点。</span>
          <span v-if="imp.res.kps_missing">{{ imp.res.kps_missing }} 个知识点在这里的图谱里找不到，没挂上。</span></div>
      </div>

      <div class="card" v-if="info.old.length">
        <h3 class="card-title">恢复前的数据</h3>
        <p class="small muted" style="margin-top:0">每次恢复前，原来的数据都挪到这里。确认恢复没问题后可以删掉，腾出空间。</p>
        <div class="list">
          <div class="list-row" v-for="o in info.old" :key="o.name">
            <div class="grow"><div class="title">{{ o.name }}</div><div class="small muted">{{ fmt.bytes(o.size) }}</div></div>
            <button class="btn btn-sm btn-ghost danger-text" @click="delOld(o)">删除</button>
          </div>
        </div>
      </div>
    </div>`,
  };

  WQ.pages.Settings = {
    components: { ChildrenTab, ServicesTab, RecogTab, TaxTab, SystemTab, BackupTab, TasksTab, SecurityTab, AboutTab },
    computed: {
      tabs: () => TABS,
      tab() {
        const t = WQ.store.route.parts[1];
        return TABS.find((x) => x.key === t) ? t : "children";
      },
      comp() { return this.tab.charAt(0).toUpperCase() + this.tab.slice(1) + "Tab"; },
    },
    template: `
      <div>
        <div class="page-head"><h1>设置</h1></div>
        <div class="tabs-layout">
          <nav class="tabs-side">
            <a v-for="t in tabs" :key="t.key" :href="'#/settings/' + t.key" :class="{active: tab===t.key}">{{ t.label }}</a>
          </nav>
          <section><component :is="comp" :key="tab"/></section>
        </div>
      </div>`,
  };
})();
