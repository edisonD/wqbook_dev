/* 页面框架：顶栏、导航（手机底部 / 电脑左侧）、路由 */
(function () {
  const NAV = [
    { path: "/home", label: "首页", icon: "home" },
    { path: "/batches", label: "上传", icon: "upload", also: ["/upload"] },
    { path: "/bank", label: "题库", icon: "book", also: ["/trash", "/stats"] },
    { path: "/papers", label: "练习", icon: "sheet" },
    { path: "/settings", label: "设置", icon: "settings" },
  ];

  const Shell = {
    computed: {
      store() { return WQ.store; },
      nav: () => NAV,
      page() {
        const parts = this.store.route.parts;
        const p = "/" + (parts[0] || "home");
        if (p === "/settings") return "Settings";
        if (p === "/bank") return "Bank";
        if (p === "/trash") return "Trash";
        if (p === "/stats") return "Stats";
        if (p === "/papers") return parts[1] ? "PaperDetail" : "Papers";
        if (p === "/upload") return "Upload";
        if (p === "/batches") return parts[2] === "select" ? "Select" : (parts[1] ? "BatchDetail" : "Batches");
        return "Home";
      },
      childId: {
        get() { const c = WQ.currentChild(); return c ? c.id : ""; },
        set(v) { WQ.setChild(v); },
      },
    },
    methods: {
      active(n) {
        const p = this.store.route.path;
        return [n.path].concat(n.also || []).some((x) => p === x || p.startsWith(x + "/"));
      },
      navClick(e, n) {
        if (n.soon) { e.preventDefault(); WQ.toast(`「${n.label}」在后续步骤开放`); }
      },
      async logout() {
        try { await WQ.post("/api/auth/logout"); } catch (e) { /* 忽略 */ }
        WQ.store.auth.logged_in = false;
        WQ.go("/login");
      },
      icon: WQ.icon,
    },
    components: { Home: WQ.pages.Home, Settings: WQ.pages.Settings, Upload: WQ.pages.Upload,
                  Batches: WQ.pages.Batches, BatchDetail: WQ.pages.BatchDetail, Select: WQ.pages.Select,
                  Bank: WQ.pages.Bank, Trash: WQ.pages.Trash,
                  Papers: WQ.pages.Papers, PaperDetail: WQ.pages.PaperDetail, Stats: WQ.pages.Stats },
    template: `
      <div class="layout">
        <aside class="sidenav">
          <a class="brand" href="#/home" title="回首页"><img src="/static/icon.svg" alt="">错题本</a>
          <a v-for="n in nav" :key="n.path" :href="'#' + n.path" :class="{active: active(n), disabled: n.soon}"
             @click="navClick($event, n)"><span v-html="icon(n.icon)" style="display:inline-flex"></span>{{ n.label }}
             <span class="soon" v-if="n.soon">待开放</span></a>
        </aside>
        <div>
          <header class="topbar">
            <a class="brand" href="#/home" title="回首页"><img src="/static/icon.svg" alt="">错题本</a>
            <div class="spacer"></div>
            <select class="select" v-if="store.children.length > 1" v-model="childId"
                    style="width:auto;min-width:96px;height:36px" aria-label="切换孩子">
              <option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option>
            </select>
            <span class="badge" v-else-if="store.children.length === 1">{{ store.children[0].name }}</span>
            <button class="btn btn-ghost btn-icon" @click="logout" title="退出登录" aria-label="退出登录">
              <Icon name="logout"/></button>
          </header>
          <main class="main"><component :is="page" :key="page"/></main>
        </div>
        <nav class="bottomnav">
          <a v-for="n in nav" :key="n.path" :href="'#' + n.path" :class="{active: active(n), disabled: n.soon}"
             @click="navClick($event, n)"><span v-html="icon(n.icon)" style="display:inline-flex"></span>{{ n.label }}</a>
        </nav>
      </div>`,
  };

  const Root = {
    components: { Shell, Setup: WQ.pages.Setup, Login: WQ.pages.Login },
    computed: {
      store() { return WQ.store; },
      view() {
        const a = this.store.auth;
        if (!a.checked) return null;
        if (a.setup_required) return "Setup";
        if (!a.logged_in) return "Login";
        return "Shell";
      },
    },
    watch: {
      view(v) {
        if (v === "Shell" && ["/login", "/setup", "/"].includes(this.store.route.path)) WQ.go("/home");
      },
    },
    async mounted() {
      try {
        const s = await WQ.get("/api/auth/state");
        Object.assign(this.store.auth, s, { checked: true });
        if (s.logged_in) await WQ.loadChildren();
      } catch (e) {
        this.store.auth.checked = true;
        WQ.toast(e.message, "error");
      }
    },
    template: `
      <div>
        <component v-if="view" :is="view"/>
        <NeedUsername v-if="view === 'Shell'"/>
        <PasswordDialog/>
        <ConfirmDialog/>
        <Toasts/>
      </div>`,
  };

  const app = Vue.createApp(Root);
  for (const [name, comp] of Object.entries(WQ.components)) app.component(name, comp);
  app.config.globalProperties.WQ = { NOIMG: WQ.NOIMG };     // 模板里用的少量全局常量
  app.mount("#app");
})();
