import { api } from "../api.js";
const { ref, onMounted } = Vue;
export const CompareView = {
  setup() {
    const flagId = ref(1); const envId = ref(3);
    const detail = ref(null); const matrix = ref(null); const err = ref("");
    const SOURCE_LABEL = {
      history: "历史对齐",
      unreferenced_hand_typed: "未引用历史（手填）",
      kill_snapshot: "熔断快照",
      fingerprint_mismatch: "指纹不符",
      missing_snapshot: "缺快照",
      no_official_rule: "无正式规则",
    };
    function sourceLabel(s) { return SOURCE_LABEL[s] || s; }
    async function reload() {
      err.value = "";
      try {
        detail.value = await api(`/api/compare/flag/${flagId.value}/env/${envId.value}`);
        matrix.value = await api("/api/compare/matrix");
      } catch (e) { err.value = e.message || String(e); }
    }
    onMounted(reload);
    return { flagId, envId, detail, matrix, err, reload, sourceLabel };
  },
  template: `
  <div class="grid">
    <div class="panel span-6">
      <h2>正式 vs 影子 / 历史对齐</h2>
      <div class="field"><label>开关ID</label><input type="number" v-model.number="flagId" /></div>
      <div class="field"><label>环境ID</label><input type="number" v-model.number="envId" /></div>
      <button class="btn secondary" @click="reload">对比</button>
      <div class="err" v-if="err">{{ err }}</div>
      <div v-if="detail">
        <div class="hint" style="margin-top:0.8rem">
          历史对齐口径：只有「正式规则由某历史版本回放且指纹吻合」才算对齐。
          手填比例、未升正影子草案、熔断快照一律不算。
        </div>
        <table>
          <tbody>
            <tr><th>对齐</th>
              <td><span class="pill" :class="{danger: !detail.history_alignment.aligned, warn: detail.history_alignment.aligned}">
                {{ detail.history_alignment.aligned ? '历史对齐' : '未对齐' }}</span></td></tr>
            <tr><th>来源</th><td>{{ sourceLabel(detail.history_alignment.source) }}</td></tr>
            <tr><th>引用历史版本</th>
              <td>{{ detail.history_alignment.history_version ? 'v' + detail.history_alignment.history_version : '—' }}</td></tr>
            <tr><th>规则指纹</th><td><code>{{ (detail.history_alignment.rule_fingerprint || '').slice(0,16) }}</code></td></tr>
            <tr><th>快照指纹</th><td><code>{{ (detail.history_alignment.snapshot_fingerprint || '').slice(0,16) || '—' }}</code></td></tr>
            <tr><th>未升正草案</th>
              <td><span class="pill" :class="{warn: detail.has_pending_shadow}">{{ detail.has_pending_shadow ? '有' : '无' }}</span></td></tr>
          </tbody>
        </table>
        <h2 style="margin-top:1rem">版本快照</h2>
        <table>
          <thead><tr><th>版本</th><th>类型</th><th>比例</th><th>来源</th><th>回放自</th><th>指纹</th></tr></thead>
          <tbody>
            <tr v-for="v in detail.version_snapshots" :key="v.version">
              <td>v{{ v.version }}</td><td>{{ v.kind }}</td><td>{{ v.percent }}%</td>
              <td>{{ v.source }}</td><td>{{ v.restored_from_version || '—' }}</td>
              <td><code>{{ (v.fingerprint || '').slice(0,12) }}</code></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="panel span-6">
      <h2>环境矩阵</h2>
      <div v-if="matrix">
        <table>
          <thead>
            <tr>
              <th>开关</th>
              <th v-for="e in matrix.envs" :key="e.id">{{ e.code }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in matrix.matrix" :key="row.flag_id">
              <td>{{ row.flag_key }}</td>
              <td v-for="c in row.cells" :key="c.env_id">
                <span v-if="c.has_rule">{{ c.percent }}% v{{ c.version }}</span>
                <span v-else class="muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
