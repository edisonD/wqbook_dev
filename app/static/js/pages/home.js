/* 首页 */
(function () {
  WQ.pages.Home = {
    data() { return { info: null, sm: null, todo: 0 }; },
    computed: {
      store() { return WQ.store; },
      child() { return WQ.currentChild(); },
      fmt: () => WQ.fmt,
    },
    watch: { "store.childId"() { this.loadSummary(); } },
    async mounted() {
      this.loadSummary();
      try { this.info = await WQ.get("/api/system/info"); } catch (e) { WQ.toast(e.message, "error"); }
    },
    methods: {
      async loadSummary() {
        if (!this.child) return;
        try { this.sm = await WQ.get(`/api/stats/summary?child_id=${this.child.id}`); } catch (e) { /* 忽略 */ }
        try { this.todo = (await WQ.get(`/api/batches?child_id=${this.child.id}&state=todo&limit=1`)).counts.todo; }
        catch (e) { /* 忽略 */ }
      },
      n(k) { return this.sm ? WQ.fmt.count(this.sm[k]) : "—"; },      // 数字太长就缩写（1.2万）
      raw(k) { return this.sm ? String(this.sm[k]) : ""; },
    },
    template: `
      <div>
        <div class="page-head"><h1>首页</h1></div>

        <div class="card" v-if="!store.children.length">
          <div class="card-head"><h2>先添加孩子</h2></div>
          <p class="muted" style="margin:0 0 12px">填写名字和入学年份，年级、学期以后会按日期自动算。</p>
          <a class="btn btn-primary" href="#/settings/children"><Icon name="plus"/>添加孩子</a>
        </div>

        <div class="card" v-else>
          <div class="card-head">
            <h2>{{ child.name }}</h2>
            <span class="badge primary" v-if="child.grade.label">{{ child.grade.label }}</span>
            <span class="badge" v-else>未填入学年份</span>
          </div>
          <div class="stats stats-4">
            <a class="stat stat-link" href="#/bank?purpose=wrong" title="去题库看错题"><span class="num" :title="raw('wrong')">{{ n('wrong') }}</span><span class="label">错题</span></a>
            <a class="stat stat-link" href="#/bank?purpose=wrong" title="去题库看错题（最近的在前）"><span class="num" :title="raw('month_new')">{{ n('month_new') }}</span><span class="label">本月新增</span></a>
            <a class="stat stat-link" href="#/bank?purpose=wrong&mastery=done" title="去题库看已掌握的错题"><span class="num" :title="raw('mastered')">{{ n('mastered') }}</span><span class="label">已掌握</span></a>
            <a class="stat stat-link" href="#/papers" title="去练习卷"><span class="num" :title="raw('papers')">{{ n('papers') }}</span><span class="label">练习卷</span></a>
          </div>
          <div class="small faint" style="margin-top:6px" v-if="sm && sm.practice">另有习题 {{ sm.practice }} 道</div>
          <div class="btn-row" style="margin-top:14px">
            <a class="btn btn-primary" href="#/upload"><Icon name="upload"/>上传作业</a>
            <a class="btn" href="#/batches">上传记录</a>
            <a class="btn" href="#/stats">统计</a>
          </div>
        </div>

        <div class="card" v-if="sm && (todo || sm.failed || sm.review || sm.unassigned)">
          <div class="card-head"><h2>待处理</h2></div>
          <div class="list">
            <a class="list-row link-row" href="#/batches" v-if="todo"><div class="grow">{{ todo }} 次上传还没处理完</div>
              <span class="small muted">选题、识别</span><Icon name="chevron" small/></a>
            <a class="list-row link-row" href="#/bank?flag=review" v-if="sm.review"><div class="grow">{{ sm.review }} 道题要看一下</div>
              <span class="small muted">题库 → 要看一下</span><Icon name="chevron" small/></a>
            <a class="list-row link-row" href="#/batches" v-if="sm.failed"><div class="grow">{{ sm.failed }} 道题识别失败</div>
              <span class="small muted">到上传记录里重新识别</span><Icon name="chevron" small/></a>
            <a class="list-row link-row" href="#/bank" v-if="sm.unassigned"><div class="grow">{{ sm.unassigned }} 道题没指定孩子</div>
              <span class="small muted">题库里改归属</span><Icon name="chevron" small/></a>
          </div>
        </div>

        <div class="card" v-if="info">
          <div class="card-head"><h2>系统</h2>
            <a class="btn btn-sm" href="#/settings/tasks">任务</a></div>
          <div class="stats">
            <div class="stat"><span class="num">{{ info.tasks_active }}</span><span class="label">进行中的任务</span></div>
            <div class="stat"><span class="num">{{ fmt.bytes(info.library.files_bytes) }}</span><span class="label">资料占用</span></div>
            <div class="stat"><span class="num">{{ fmt.bytes(info.disk.free) }}</span><span class="label">磁盘剩余</span></div>
          </div>
        </div>
      </div>`,
  };
})();
