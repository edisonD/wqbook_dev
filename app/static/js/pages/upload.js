/* 上传作业：选孩子、用途、日期，拍照或选文件，逐个上传后开始处理。
   #/upload?batch=编号：接着传没上传完的那一批（中途关了网页的） */
(function () {
  const ACCEPT = "image/*,.heic,.heif,.pdf,application/pdf";
  const PREVIEWABLE = /^image\/(jpeg|png|webp|gif)$/;

  function kindOf(f) {
    const n = f.name.toLowerCase();
    if (f.type === "application/pdf" || n.endsWith(".pdf")) return "pdf";
    return "image";
  }

  WQ.pages.Upload = {
    mixins: [WQ.fileDrop],
    data() {
      let purpose = "wrong";
      try { purpose = localStorage.getItem("wq.purpose") || "wrong"; } catch (e) { /* 无痕模式 */ }
      return {
        childId: (WQ.currentChild() || {}).id || "",
        purpose, date: new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10), note: "",
        items: [], busy: false, batchId: null, limits: { max_file_mb: 30, max_pages: 50 },
        confirm: null, seq: 0, inputKey: 0,
      };
    },
    computed: {
      store() { return WQ.store; },
      fmt: () => WQ.fmt,
      today() { return new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10); },
      waiting() { return this.items.filter((i) => i.status === "wait" || i.status === "neterr"); },
      uploaded() { return this.items.filter((i) => i.status === "done"); },
      failedNet() { return this.items.filter((i) => i.status === "neterr"); },
      started() { return this.batchId !== null; },
      resumed() { return this.items.some((i) => i.old); },
    },
    async mounted() {
      try {
        const r = await WQ.get("/api/settings");
        for (const s of r.items) {
          if (s.key === "import.max_file_mb") this.limits.max_file_mb = s.value;
          if (s.key === "import.max_pages") this.limits.max_pages = s.value;
        }
      } catch (e) { /* 用默认值 */ }
      const bid = (WQ.store.route.query || {}).batch;
      if (bid) await this.resume(bid);
    },
    beforeUnmount() {
      this.gone = true;           // 离开上传页后后台还在传：传完只提示，不跳转
      window.removeEventListener("beforeunload", this.onUnload);
      this.items.forEach((i) => i.preview && URL.revokeObjectURL(i.preview));
    },
    created() {
      // 正在上传时关网页（关标签、刷新）先提醒
      this.onUnload = (e) => { if (this.busy) { e.preventDefault(); e.returnValue = ""; } };
      window.addEventListener("beforeunload", this.onUnload);
    },
    watch: {
      // 同一个页面只换了参数（#/upload → #/upload?batch=…）：按新参数重新加载
      "store.route.query.batch"(v) { if (v && v !== this.batchId && !this.busy) { this.items = []; this.resume(v); } },
    },
    methods: {
      async resume(bid) {
        try {
          const b = await WQ.get(`/api/batches/${encodeURIComponent(bid)}`);
          if (b.status !== "uploading" || b.deleted) { WQ.go(`/batches/${b.id}`, true); return; }
          Object.assign(this, { batchId: b.id, childId: b.child_id || "", purpose: b.purpose,
                                date: b.homework_date || "", note: b.note || "" });
          for (const x of b.sources) {
            this.items.push({ key: ++this.seq, name: x.name, size: x.size, kind: x.kind, status: "done",
                              progress: 1, msg: "", preview: null, pages: x.page_count, old: true });
          }
        } catch (e) { WQ.toast(e.message, "error"); }
      },

      // 选完文件换一个新的选择框：个别手机浏览器上同一个选择框用过一次后再点没反应
      onFiles(e) { const fs = [...e.target.files]; this.inputKey++; if (fs.length) this.addFiles(fs); },
      canDrop() { return !this.busy; },
      addFiles(list) {
        const max = this.limits.max_file_mb * 1024 * 1024;
        for (const f of list) {
          const it = {
            key: ++this.seq, file: f, name: f.name, size: f.size, kind: kindOf(f), status: "wait",
            progress: 0, msg: "", preview: PREVIEWABLE.test(f.type) ? URL.createObjectURL(f) : null,
          };
          if (f.size > max) { it.status = "error"; it.msg = `超过 ${this.limits.max_file_mb}MB`; }
          this.items.push(it);
        }
      },
      remove(it) {
        if (it.preview) URL.revokeObjectURL(it.preview);
        this.items.splice(this.items.indexOf(it), 1);
      },
      async uploadAll() {
        if (this.busy || !this.waiting.length) return;
        this.busy = true;
        try {
          try { localStorage.setItem("wq.purpose", this.purpose); } catch (e) { /* 忽略 */ }
          if (!this.batchId) {
            const b = await WQ.post("/api/batches", {
              child_id: this.childId || null, purpose: this.purpose,
              homework_date: this.date || null, note: this.note,
            });
            this.batchId = b.id;
          }
          for (const it of this.waiting.slice()) {
            it.status = "uploading"; it.progress = 0; it.msg = "";
            try {
              const r = await WQ.upload(`/api/batches/${this.batchId}/files`, it.file,
                                        (p) => { it.progress = p; });
              if (r.skipped) {
                it.status = "skipped";
                it.dupBatch = r.skipped === "same_batch" ? "" : r.batch_id;
                it.dupUnfinished = !!r.batch_unfinished;
                it.msg = r.skipped === "same_batch" ? "和本批里的文件重复"
                  : r.batch_unfinished ? `已在 ${r.batch_date} 没上传完的那一批里` : `已在 ${r.batch_date} 的批次里导入过`;
              } else {
                it.status = "done"; it.pages = r.source.page_count;
              }
            } catch (e) {
              it.status = e.network ? "neterr" : "error";
              it.msg = e.message;
            }
          }
          if (!this.uploaded.length && !this.failedNet.length) {
            // 一个都没传进去（都重复或都失败）：这个空批次不留，免得列表里多一条空记录
            await WQ.post(`/api/batches/${this.batchId}/delete`, {}).catch(() => {});
            this.batchId = null;
          } else if (!this.failedNet.length) await this.start(false);
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      async start(confirm) {
        if (!this.uploaded.length) {
          WQ.toast("没有可处理的文件", "error");
          return;
        }
        this.busy = true;
        try {
          const r = await WQ.post(`/api/batches/${this.batchId}/start`, { confirm });
          if (r.status === "confirm") {
            if (this.gone) WQ.toast("上传完了，有页数较多的 PDF 要确认，请到上传记录里点开这一批确认");
            else this.confirm = r;
            this.busy = false; return;
          }
          // 中途离开了上传页：文件在后台传完，只提示，不把人拉回来
          if (this.gone) WQ.toast("上传完成，已开始处理");
          else { WQ.toast("已开始处理"); WQ.leaveTo(`/batches/${this.batchId}`); }
        } catch (e) { WQ.toast(e.message, "error"); }
        this.busy = false;
      },
      statusText(it) {
        return { wait: "待上传", uploading: Math.round(it.progress * 100) + "%", done: "已上传",
                 skipped: "已跳过", error: "失败", neterr: "网络中断" }[it.status];
      },
      statusCls(it) {
        return { done: "ok", skipped: "warn", error: "danger", neterr: "danger", uploading: "primary" }[it.status] || "";
      },
    },
    template: `
      <div>
        <div class="page-head">
          <a class="btn btn-ghost btn-icon" href="#/batches" aria-label="返回"><Icon name="back"/></a>
          <h1>{{ resumed ? '接着上传' : '上传作业' }}</h1>
        </div>

        <div class="card">
          <div class="form-grid">
            <div class="field" v-if="store.children.length">
              <label>孩子</label>
              <select class="select" v-model="childId" :disabled="started">
                <option v-for="c in store.children" :key="c.id" :value="c.id">{{ c.name }}</option>
              </select>
            </div>
            <div class="field">
              <label>用途</label>
              <div class="segmented purpose">
                <button type="button" class="wrong" :class="{active: purpose==='wrong'}" :disabled="started" @click="purpose='wrong'">错题</button>
                <button type="button" class="practice" :class="{active: purpose==='practice'}" :disabled="started" @click="purpose='practice'">习题</button>
              </div>
              <span class="hint">{{ purpose==='wrong' ? '错题：孩子做错的题，进错题本' : '习题：要练的新题（还没做或要再做的）' }}</span>
            </div>
            <div class="field">
              <label>作业日期</label>
              <input class="input" type="date" v-model="date" :max="today" :disabled="started">
              <span class="hint">默认今天；清空就用照片的拍摄时间</span>
            </div>
            <div class="field">
              <label>备注</label>
              <input class="input" v-model="note" maxlength="200" placeholder="可不填，比如：期中试卷" :disabled="started">
            </div>
          </div>
        </div>

        <div class="card drop-zone" :class="{dragging}" @dragover="dragOver" @dragleave="dragLeave" @drop="drop">
          <!-- 用 label 包着选择框，比用代码去点更稳（个别手机浏览器上代码点击会没反应） -->
          <div class="btn-row pick-row" :key="inputKey">
            <label class="btn btn-lg" :class="{disabled: busy}"><Icon name="camera"/>拍照
              <input class="file-hidden" type="file" accept="image/*" capture="environment" :disabled="busy" @change="onFiles"></label>
            <label class="btn btn-lg" :class="{disabled: busy}"><Icon name="image"/>选图片
              <input class="file-hidden" type="file" accept="image/*" multiple :disabled="busy" @change="onFiles"></label>
            <label class="btn btn-lg" :class="{disabled: busy}"><Icon name="file"/>选文件
              <input class="file-hidden" type="file" :accept="'${ACCEPT}'" multiple :disabled="busy" @change="onFiles"></label>
          </div>
          <p class="small faint" style="margin:10px 0 0">“选图片”从相册里选，可以一次选多张；“选文件”选 PDF，或文件管理里的图片
            （有的手机在“选文件”里只能一张一张选，要多选就用“选图片”）。支持 JPG、PNG、HEIC 照片和 PDF，单个文件不超过 {{ limits.max_file_mb }}MB，
            每批合计不超过 {{ limits.max_pages }} 页。<span class="pc-only">电脑上也可以把文件拖到这里，或者直接粘贴截图（Ctrl+V）。</span></p>
          <p class="small" style="margin:6px 0 0">已经有文字的题（不用拍照识别）？<a href="#/bank?new=1">直接录入</a></p>

          <div class="file-grid" v-if="items.length">
            <div class="file-card" v-for="it in items" :key="it.key">
              <div class="file-thumb">
                <img v-if="it.preview" :src="it.preview" alt="">
                <Icon v-else :name="it.kind==='pdf' ? 'file' : 'image'"/>
                <span class="file-kind" v-if="it.kind==='pdf'">PDF</span>
              </div>
              <div class="file-meta">
                <div class="file-name" :title="it.name">{{ it.name }}</div>
                <div class="small faint">{{ fmt.bytes(it.size) }}<span v-if="it.pages > 1"> · {{ it.pages }} 页</span></div>
                <div class="progress" v-if="it.status==='uploading'"><div :style="{width: it.progress*100 + '%'}"></div></div>
                <div class="small" v-else-if="it.msg" style="color:var(--danger)">{{ it.msg }}</div>
                <div class="small" v-if="it.status==='skipped' && it.dupBatch">
                  <a v-if="it.dupUnfinished" :href="'#/upload?batch=' + it.dupBatch" target="_blank" rel="noopener">去那一批接着传</a>
                  <a v-else :href="'#/batches/' + it.dupBatch" target="_blank" rel="noopener">去看看</a></div>
              </div>
              <span class="badge" :class="statusCls(it)">{{ statusText(it) }}</span>
              <button class="file-remove" v-if="it.status==='wait' || it.status==='error'" @click="remove(it)" aria-label="移除">
                <Icon name="close" small/></button>
            </div>
          </div>
        </div>

        <div class="sticky-actions" v-if="items.length">
          <template v-if="failedNet.length && !busy">
            <button class="btn" @click="start(false)" :disabled="!uploaded.length">跳过失败的，开始处理</button>
            <button class="btn btn-primary" @click="uploadAll">重试 {{ failedNet.length }} 个文件</button>
          </template>
          <button v-else-if="waiting.length || !uploaded.length" class="btn btn-primary btn-lg" style="flex:1"
                  :disabled="busy || !waiting.length" @click="uploadAll">
            {{ busy ? '上传中…' : '上传 ' + waiting.length + ' 个文件并处理' }}</button>
          <button v-else class="btn btn-primary btn-lg" style="flex:1" :disabled="busy" @click="start(false)">
            开始处理（{{ uploaded.length }} 个文件）</button>
        </div>

        <Modal :show="!!confirm" title="PDF 页数较多" @close="confirm=null; go()">
          <div class="info-box">以下 PDF 超过 {{ confirm && confirm.limit }} 页，确认要全部处理吗？</div>
          <div class="list" v-if="confirm">
            <div class="list-row" v-for="p in confirm.big_pdfs" :key="p.name">
              <Icon name="file"/><div class="grow title">{{ p.name }}</div><span class="badge">{{ p.pages }} 页</span>
            </div>
          </div>
          <template #foot>
            <button class="btn" @click="confirm=null; go()">先不处理</button>
            <button class="btn btn-primary" @click="confirm=null; start(true)">确认处理</button>
          </template>
        </Modal>
      </div>`,
  };
  WQ.pages.Upload.methods.go = function () { if (this.batchId && !this.gone) WQ.go(`/batches/${this.batchId}`, true); };
})();
