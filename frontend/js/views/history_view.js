window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["history-view"] = {
  template: `
  <div class="panel">
    <h2>变更历史</h2>
    <p class="lead">发布留痕带版本快照；同屏版本按时间连续性对账，未升版/断序一律显红，禁止假绿。</p>
    <table>
      <thead><tr><th>ID</th><th>实体</th><th>屏幕</th><th>版本</th><th>动作</th><th>详情</th><th>操作者</th><th>对账</th></tr></thead>
      <tbody>
        <tr v-for="h in items" :key="h.id">
          <td>{{ h.id }}</td><td>{{ h.entity_kind }}#{{ h.entity_id }}</td>
          <td>{{ h.screen_id ? ('#' + h.screen_id) : '—' }}</td>
          <td>{{ h.version ? ('v' + h.version) : '—' }}</td>
          <td>{{ h.action }}</td><td>{{ h.detail }}</td><td>{{ h.actor }}</td>
          <td>
            <span v-if="isPublish(h) && h.version" class="badge" :class="h.aligned ? '' : 'bad'">
              {{ h.aligned ? '已对齐' : '未对齐' }}
            </span>
            <span v-else-if="isPublish(h)" class="badge warn">无快照</span>
            <span v-else class="badge">—</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>`,
  data() { return { items: [] }; },
  async mounted() { this.items = (await SB.api("/api/history")).items; },
  methods: {
    isPublish(h) {
      return h.entity_kind === "publication" &&
        (h.action === "publish_official" || h.action === "promote_shadow");
    }
  }
};
