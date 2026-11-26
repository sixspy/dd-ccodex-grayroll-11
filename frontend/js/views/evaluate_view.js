import { api } from "../api.js";
const { ref, onMounted } = Vue;
export const EvaluateView = {
  setup() {
    const form = ref({ flag_key: "checkout.new_pay", env_code: "prod", subject_key: "u-1001" });
    const result = ref(null); const board = ref(null); const err = ref("");
    async function reloadBoard() { board.value = await api("/api/evaluate/board"); }
    async function run() {
      err.value = "";
      try { result.value = await api("/api/evaluate", { method: "POST", body: JSON.stringify(form.value) }); }
      catch (e) { err.value = e.message || String(e); }
    }
    function snapshotOk(r) {
      return r && r.restored_from_version !== undefined && r.restored_from_version !== null
        ? r.snapshot_match : null;
    }
    function hasVersion(r) {
      return !!r && r.version !== undefined && r.version !== null;
    }
    onMounted(reloadBoard);
    return { form, result, board, err, run, reloadBoard, snapshotOk, hasVersion };
  },
  template: `
  <div class="grid">
    <div class="panel span-5">
      <h2>在线求值</h2>
      <div class="field"><label>开关键</label><input v-model="form.flag_key" /></div>
      <div class="field"><label>环境</label>
        <select v-model="form.env_code"><option>dev</option><option>staging</option><option>prod</option></select>
      </div>
      <div class="field"><label>主体键</label><input v-model="form.subject_key" /></div>
      <button class="btn" @click="run">求值</button>
      <div class="err" v-if="err">{{ err }}</div>
      <div v-if="result" style="margin-top:0.8rem">
        <div class="hint">
          命中：<strong>{{ result.enabled ? '开' : '关' }}</strong>
          · 原因 {{ result.reason }}
          <span v-if="hasVersion(result)"> · 正式 v{{ result.version }}</span>
        </div>
        <table v-if="result.reason==='rule'">
          <tbody>
            <tr><th>比例</th><td>{{ result.percent }}%</td></tr>
            <tr><th>回放来源</th><td>{{ result.restored_from_version ? 'v' + result.restored_from_version : '—' }}</td></tr>
            <tr><th>规则指纹</th><td><code>{{ (result.rule_fingerprint || '').slice(0,16) }}</code></td></tr>
            <tr><th>快照指纹</th><td><code>{{ (result.snapshot_fingerprint || '').slice(0,16) }}</code></td></tr>
            <tr>
              <th>与快照同源</th>
              <td>
                <span v-if="snapshotOk(result) === null" class="muted">未按历史恢复</span>
                <span v-else class="pill" :class="{danger: !result.snapshot_match, warn: result.snapshot_match}">
                  {{ result.snapshot_match ? '同源' : '不一致' }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
        <pre>{{ result }}</pre>
      </div>
    </div>
    <div class="panel span-7">
      <h2>正式规则板</h2>
      <table v-if="board">
        <thead><tr><th>开关</th><th>环境</th><th>类型</th><th>%</th><th>版本</th></tr></thead>
        <tbody>
          <tr v-for="(r,i) in board.rules" :key="i">
            <td>{{ r.flag_key }}</td><td>{{ r.env_code }}</td><td>{{ r.kind }}</td><td>{{ r.percent }}</td><td>v{{ r.version }}</td>
          </tr>
        </tbody>
      </table>
      <button class="btn secondary" style="margin-top:0.7rem" @click="reloadBoard">刷新</button>
    </div>
  </div>`
};
