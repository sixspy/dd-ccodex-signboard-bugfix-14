window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["dashboard-view"] = {
  template: `
  <div class="panel">
    <h2>总览</h2>
    <p class="lead">{{ meta.skeleton || "加载中…" }}</p>
    <div class="stats">
      <div class="stat" v-for="s in cards" :key="s.k" :class="{ 'stat-bad': s.bad }">
        <b>{{ s.v }}</b><span>{{ s.l }}</span>
      </div>
    </div>
  </div>`,
  data() { return { meta: {}, cards: [] }; },
  async mounted() {
    const d = await SB.api("/api/dashboard");
    this.meta = d;
    const misaligned = d.misaligned_history || 0;
    this.cards = [
      { k: "screens", l: "屏幕总数", v: d.screens, bad: false },
      { k: "online", l: "在线屏幕", v: d.online_screens, bad: false },
      { k: "assets", l: "可播素材", v: d.ready_assets, bad: false },
      { k: "pubs", l: "正式发布", v: d.official_publications, bad: false },
      { k: "shadows", l: "待升正影子", v: d.open_shadows, bad: false },
      { k: "ov", l: "生效覆盖", v: d.active_overrides, bad: false },
      { k: "mis", l: "未对齐历史", v: misaligned, bad: misaligned > 0 },
    ];
  }
};
