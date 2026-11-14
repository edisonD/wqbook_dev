/* 统计：手机上一次看一类（标签切换），电脑上一屏铺开 */
(function () {
  const RANGES = [["", "全部时间"], ["this_term", "本学期"], ["last_term", "上学期"]];
  const TABS = [["trend", "趋势"], ["kp", "薄弱知识点"], ["qtype", "题型"], ["practice", "练习"]];

  // 横条：名称、数量、已掌握的部分浅一点
  const Bars = {
    props: { rows: Array },
    computed: { max() { return Math.max(1, ...this.rows.map((r) => r.n)); } },
    template: `
      <div class="hbars">
        <div class="hbar" v-for="r in rows" :key="r.name" :title="r.name + '：' + r.n + ' 题，已掌握 ' + r.mastered">
          <span class="hbar-name">{{ r.name }}</span>
          <span class="hbar-track">
            <span class="hbar-fill" :style="{width: (r.n - r.mastered) / max * 100 + '%'}"></span><span
              class="hbar-fill done" :style="{width: r.mastered / max * 100 + '%'}"></span></span>
          <span class="hbar-num">{{ r.n }}<span class="faint" v-if="r.mastered"> / {{ r.mastered }}</span></span>
        </div>
      </div>`,
  };

  // 每周新增：竖条，数值写在条上方
  const Weeks = {
    props: { weeks: Array },
    computed: { max() { return Math.max(1, ...this.weeks.map((w) => w.n)); } },
    methods: { label(w) { const [, m, d] = w.start.split("-"); return `${+m}/${+d}`; } },
    template: `
      <div class="wbars">
        <div class="wbar" v-for="(w, i) in weeks" :key="w.start" :title="label(w) + ' 这一周：' + w.n + ' 题'">
          <span class="wbar-num">{{ w.n || '' }}</span>
          <span class="wbar-col"><span class="wbar-fill" :style="{height: w.n / max * 100 + '%'}"></span></span>
          <span class="wbar-x">{{ i % 2 === weeks.length % 2 ? '' : label(w) }}</span>
        </div>
      </div>`,
  };

  WQ.pages.Stats = {
    components: { Bars, Weeks },
    data() {
      return { st: null, f: { subject: "", range: "this_term", tax_id: "", purpose: "wrong", kp_depth: 0, kp_count: "todo" }, tab: "trend", subjects: [], busy: false };
    },
    computed: {
      store() { return WQ.store; },
      child() { return WQ.currentChild(); },
      ranges: () => RANGES, tabs: () => TABS,
      mobile() { return WQ.store.mobile; },
      pct() { return this.st && this.st.total ? Math.round(this.st.mastered / this.st.total * 100) : 0; },
      weekSum() { return this.st ? this.st.weeks.reduce((a, w) => a + w.n, 0) : 0; },
      // 薄弱知识点：显示到第几级（0 展开到最细，就是挂在哪个点算哪个点）
      depths() {
        const n = this.st ? this.st.kp_max_depth : 0, out = [[0, "展开到最细"]];
        for (let i = 1; i < n; i++) out.push([i, i === 1 ? "只看第 1 级" : `到第 ${i} 级`]);
        return out;
      },
      allLabel() { return { wrong: "全部错题", practice: "全部习题" }[this.f.purpose] || "全部题"; },
      recent() {      // 最近 4 周和再往前 4 周比
        if (!this.st) return null;
        const w = this.st.weeks.map((x) => x.n), n = w.length;
        const a = w.slice(n - 4).reduce((x, y) => x + y, 0), b = w.slice(n - 8, n - 4).reduce((x, y) => x + y, 0);
        return { a, b };
      },
    },
    watch: { "store.childId"() { this.load(); } },
    mounted() {
      try { const t = localStorage.getItem("wq.stats.tab"); if (TABS.some((x) => x[0] === t)) this.tab = t; } catch (e) { /* 忽略 */ }
      this.load();
    },
    methods: {
      show(t) { return !this.mobile || this.tab === t; },
      setTab(t) { this.tab = t; try { localStorage.setItem("wq.stats.tab", t); } catch (e) { /* 忽略 */ } },
      async load() {
        if (!this.child) return;
        const p = new URLSearchParams({ child_id: this.child.id, ...this.f });
        try {
          this.st = await WQ.get(`/api/stats?${p}`);
          if (!this.f.subject) this.subjects = this.st.subjects.map((s) => s.name).filter((s) => s !== "未定");
          if (!this.f.tax_id) this.f.tax_id = this.st.tax_id;
        } catch (e) { WQ.toast(e.message, "error"); }
      },
      setF(k, v) { this.f[k] = v; this.load(); },
      kpUrl(k) {
        const p = new URLSearchParams({ kp: k.id, tax: this.f.tax_id, name: k.name });
        if (this.f.subject) p.set("subject", this.f.subject);
        if (this.f.range) p.set("range", this.f.range);
        if (this.f.purpose) p.set("purpose", this.f.purpose);
        if (this.f.kp_count !== "all") p.set("mastery", "todo");
        return "#/bank?" + p;
      },
      async practice(k) {
        this.busy = true;
        try {
          const r = await WQ.post("/api/basket/add", { child_id: this.child.id, question_ids: k.question_ids });
          WQ.toast(`加入了 ${r.n} 题，练习篮里共 ${r.count} 题`);
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
    },
    template: `
      <div class="stats-page">
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" href="#/bank" aria-label="返回"><Icon name="back"/></a>
          <h1>统计</h1>
        </div>
        <div class="bank-filters filter-panel">
          <select class="select" :value="f.subject" @change="setF('subject', $event.target.value)">
            <option value="">全部学科</option><option v-for="s in subjects" :key="s" :value="s">{{ s }}</option></select>
          <DateFilter :value="f.range" what="作业日期" @change="setF('range', $event)"/>
          <select class="select" :value="f.purpose" @change="setF('purpose', $event.target.value)">
            <option value="wrong">只看错题</option><option value="practice">只看习题</option><option value="">错题和习题</option></select>
        </div>
        <template v-if="st">
          <div class="card stats-sum">
            <div class="stats stats-4">
              <div class="stat"><span class="num">{{ st.total }}</span><span class="label">题</span></div>
              <div class="stat"><span class="num">{{ st.mastered }}</span><span class="label">已掌握</span></div>
              <div class="stat"><span class="num">{{ st.total - st.mastered }}</span><span class="label">待巩固</span></div>
              <div class="stat"><span class="num">{{ st.papers.count }}</span><span class="label">练习卷</span></div>
            </div>
            <div class="progress" :title="'已掌握 ' + pct + '%'"><span :style="{width: pct + '%'}"></span></div>
            <div class="small faint">已掌握 {{ pct }}%</div>
          </div>

          <div class="segmented stats-tabs" v-if="mobile">
            <button v-for="t in tabs" :key="t[0]" :class="{active: tab===t[0]}" @click="setTab(t[0])">{{ t[1] }}</button>
          </div>

          <div class="stats-grid">
            <div class="card" v-if="show('trend')">
              <h3 class="card-title">每周新增 <span class="faint small">最近 12 周，共 {{ weekSum }} 题</span></h3>
              <Weeks :weeks="st.weeks"/>
              <p class="small muted card-note" v-if="recent && (recent.a || recent.b)">
                最近 4 周 {{ recent.a }} 题，之前 4 周 {{ recent.b }} 题<span v-if="recent.b">，
                {{ recent.a < recent.b ? '在变少' : recent.a > recent.b ? '在变多' : '差不多' }}</span>。</p>
            </div>

            <div class="card" v-if="show('kp')">
              <div class="card-head" style="margin-bottom:8px"><h3 style="flex:1">薄弱知识点</h3></div>
              <div class="kp-tools" v-if="st.taxonomies.length">
                <select class="select" v-if="st.taxonomies.length > 1" :value="f.tax_id" aria-label="图谱"
                        @change="f.kp_depth = 0; setF('tax_id', $event.target.value)">
                  <option v-for="t in st.taxonomies" :key="t.id" :value="t.id">{{ t.name }}</option></select>
                <select class="select" v-if="depths.length > 1" :value="f.kp_depth" aria-label="显示到第几级"
                        @change="setF('kp_depth', Number($event.target.value))">
                  <option v-for="d in depths" :key="d[0]" :value="d[0]">{{ d[1] }}</option></select>
                <div class="segmented seg-sm">
                  <button type="button" :class="{active: f.kp_count==='todo'}" @click="setF('kp_count', 'todo')">还没掌握的</button>
                  <button type="button" :class="{active: f.kp_count==='all'}" @click="setF('kp_count', 'all')">{{ allLabel }}</button>
                </div>
              </div>
              <div class="list-empty" v-if="!st.taxonomies.length">还没导入图谱（设置 → 图谱）</div>
              <div class="list-empty" v-else-if="!st.weak.length">{{ f.kp_count==='all' ? '还没有挂上知识点的题' : '还没有挂上知识点的待巩固题' }}</div>
              <div class="row-list" v-else>
              <div class="kp-weak" v-for="(k, i) in st.weak" :key="k.id">
                <b class="kp-weak-no">{{ i + 1 }}</b>
                <div class="grow" style="min-width:0">
                  <a class="kp-weak-name" :href="kpUrl(k)">{{ k.name }}</a>
                  <div class="small faint kp-weak-path">{{ k.path }}</div>
                </div>
                <span class="kp-weak-n">{{ k.n }} 题<span class="faint" v-if="f.kp_count==='all'"><br>未掌握 {{ k.todo }}</span></span>
                <a class="btn btn-sm btn-ghost" :href="kpUrl(k)">看题</a>
                <button class="btn btn-sm" :disabled="busy || !k.question_ids.length" @click="practice(k)"
                        :title="f.kp_count==='all' ? '只加还没掌握的题' : ''">加入练习篮</button>
              </div>
              </div>
              <p class="small faint card-note">
                {{ f.kp_count==='all' ? '算全部的题（含已掌握），加入练习篮时只加还没掌握的。' : '只算还没掌握的题。' }}
                {{ f.kp_depth ? '更细的知识点算到它第 ' + f.kp_depth + ' 级的上级里；分支没有这么多级的，就到它自己最细的一级。同一道题在同一个点下只算一次。' : '' }}
                <span v-if="st.nokp"> 另有 {{ st.nokp }} 道{{ f.kp_count==='all' ? '' : '待巩固的' }}题没挂上这套图谱的知识点。</span></p>
            </div>

            <div class="card" v-if="show('qtype')">
              <h3 class="card-title">题型 <span class="faint small">浅色是已掌握</span></h3>
              <Bars :rows="st.qtypes"/>
              <template v-if="!f.subject && st.subjects.length > 1">
                <div class="card-sub"><h3 class="card-title">学科</h3>
                <Bars :rows="st.subjects"/></div>
              </template>
            </div>

            <div class="card" v-if="show('practice')">
              <h3 class="card-title">练习</h3>
              <div class="stat-boxes">
                <div class="stat"><span class="num">{{ st.papers.count }}</span><span class="label">练习卷</span></div>
                <div class="stat"><span class="num">{{ st.papers.renders }}</span><span class="label">生成次数</span></div>
                <div class="stat"><span class="num">{{ st.papers.practiced }}</span><span class="label">练过的题</span></div>
              </div>
              <div class="card-sub">
                <h3 class="card-title">反复练的题 <span class="faint small">出现在 2 张以上卷子里</span></h3>
                <div class="list-empty" v-if="!st.papers.repeat.length">还没有</div>
                <div class="row-list" v-else>
                  <div class="kp-weak" v-for="q in st.papers.repeat" :key="q.id">
                    <Stem class="q-stem grow" clamp :text="q.stem || '（没有文字）'"/>
                    <span class="badge ok" v-if="q.mastered">已掌握</span>
                    <span class="kp-weak-n">练了 {{ q.times }} 次</span>
                  </div>
                </div>
              </div>
              <p class="small faint card-note">做对做错要等以后拍照交回卷子才能统计。</p>
            </div>
          </div>
        </template>
        <div class="list-empty" v-else>加载中…</div>
      </div>`,
  };
})();
