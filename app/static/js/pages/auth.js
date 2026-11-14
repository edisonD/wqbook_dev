/* 初始化（首次设置密码）和登录 */
(function () {
  WQ.pages.Setup = {
    data() { return { code: "", name: "", pw: "", pw2: "", busy: false }; },
    computed: {
      problem() {
        const p = this.pw;
        if (!p) return "";
        if (p.length < 10) return "密码至少 10 位";
        const kinds = [/[A-Za-z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(p)).length;
        if (kinds < 2) return "至少包含字母、数字、符号中的两种";
        if (this.pw2 && this.pw2 !== p) return "两次输入的密码不一样";
        return "";
      },
      nameProblem() { return WQ.usernameProblem(this.name); },
      canSubmit() { return this.code && this.name.trim() && !this.nameProblem && this.pw && this.pw2 === this.pw && !this.problem && !this.busy; },
    },
    methods: {
      async submit() {
        if (!this.canSubmit) return;
        this.busy = true;
        try {
          await WQ.post("/api/auth/setup", { code: this.code.trim(), username: this.name.trim(), password: this.pw });
          await WQ.refreshAuth();
          WQ.toast("用户名和密码已设置");
          WQ.go("/home");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
    },
    template: `
      <div class="auth-wrap"><div class="card auth-card">
        <div class="brand"><img src="/static/icon.svg" alt="">错题本</div>
        <h2 style="margin-bottom:6px">首次使用：设置用户名和密码</h2>
        <div class="info-box">初始化码在程序目录的 <span class="mono">data/SETUP_CODE.txt</span> 里，
          也会显示在容器日志中。</div>
        <form @submit.prevent="submit">
          <div class="field"><label>初始化码</label>
            <input class="input mono" v-model="code" placeholder="XXXX-XXXX" autocomplete="off" autocapitalize="characters"></div>
          <div class="field"><label>用户名</label>
            <input class="input" v-model="name" autocomplete="username" autocapitalize="off" maxlength="32">
            <span class="hint" :style="nameProblem && name ? 'color:var(--danger)' : ''">{{ name && nameProblem ? nameProblem : '2～32 个字，不能有空格；登录时不分大小写' }}</span></div>
          <div class="field"><label>新密码</label>
            <input class="input" type="password" v-model="pw" autocomplete="new-password">
            <span class="hint">至少 10 位，包含字母、数字、符号中的两种</span></div>
          <div class="field"><label>再输入一次</label>
            <input class="input" type="password" v-model="pw2" autocomplete="new-password">
            <span class="hint" style="color:var(--danger)" v-if="problem">{{ problem }}</span></div>
          <button class="btn btn-primary btn-block" :disabled="!canSubmit">设置并进入</button>
        </form>
      </div></div>`,
  };

  WQ.pages.Login = {
    data() { return { name: "", pw: "", busy: false }; },
    computed: { hasName() { return WQ.store.auth.has_username; } },
    mounted() { const el = this.hasName ? this.$refs.name : this.$refs.pw; if (el) el.focus(); },
    methods: {
      async submit() {
        if (!this.pw || (this.hasName && !this.name.trim()) || this.busy) return;
        this.busy = true;
        try {
          await WQ.post("/api/auth/login", { username: this.name.trim(), password: this.pw });
          await WQ.refreshAuth();
          await WQ.loadChildren().catch(() => {});
          WQ.go("/home");
        } catch (e) {
          WQ.toast(e.message, "error");
          this.pw = "";
        }
        this.busy = false;
      },
    },
    template: `
      <div class="auth-wrap"><div class="card auth-card">
        <div class="brand"><img src="/static/icon.svg" alt="">错题本</div>
        <form @submit.prevent="submit">
          <div class="field" v-if="hasName"><label>用户名</label>
            <input ref="name" class="input" v-model="name" autocomplete="username" autocapitalize="off"></div>
          <div class="field"><label>登录密码</label>
            <input ref="pw" class="input" type="password" v-model="pw" autocomplete="current-password"></div>
          <button class="btn btn-primary btn-block" :disabled="!pw || (hasName && !name.trim()) || busy">登录</button>
        </form>
        <p class="faint small" style="margin:14px 0 0">忘记用户名或密码：在程序目录的 data 文件夹里新建一个名为
          <span class="mono">RESET_PASSWORD</span> 的空文件，重启项目后重新设置（资料不受影响）。</p>
      </div></div>`,
  };

  // 旧版本升级上来还没有用户名：登录后先设一个才能继续用
  WQ.components.NeedUsername = {
    data() { return { name: "", pw: "", busy: false }; },
    computed: {
      show() { return WQ.store.auth.need_username; },
      problem() { return WQ.usernameProblem(this.name); },
    },
    methods: {
      async save() {
        if (this.problem || !this.pw || this.busy) return;
        this.busy = true;
        try {
          await WQ.post("/api/auth/username", { username: this.name.trim(), password: this.pw });
          await WQ.refreshAuth();
          WQ.toast("用户名已设置，下次登录要输入用户名和密码");
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
    },
    template: `
      <div v-if="show" class="modal-mask"><div class="modal" role="dialog" aria-modal="true">
        <div class="modal-head"><h2>请设置用户名</h2></div>
        <p class="muted" style="margin:0 0 12px">为了更安全，登录改成“用户名 + 密码”。设好后，下次登录两个都要输入。</p>
        <form @submit.prevent="save">
          <div class="field"><label>用户名</label>
            <input class="input" v-model="name" autocomplete="username" autocapitalize="off" maxlength="32">
            <span class="hint" :style="name && problem ? 'color:var(--danger)' : ''">{{ name && problem ? problem : '2～32 个字，不能有空格；登录时不分大小写' }}</span></div>
          <div class="field"><label>当前密码</label>
            <input class="input" type="password" v-model="pw" autocomplete="current-password"></div>
          <div class="modal-foot"><button class="btn btn-primary" :disabled="!name.trim() || !!problem || !pw || busy">设置</button></div>
        </form>
      </div></div>`,
  };
})();
