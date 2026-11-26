import { api } from "../api.js";
const { ref, onMounted, computed } = Vue;
export const RestoreView = {
  setup() {
    const candidates = ref([]);
    const versions = ref([]);
    const alignment = ref(null);
    const form = ref({ flag_id: 4, env_id: 3, history_version: null, note: "熔断后按历史版本恢复" });
    const err = ref(""); const msg = ref("");
    const canSubmit = computed(() => !!form.value.history_version);

    async function reload() {
      try {
        candidates.value = (await api("/api/restore/candidates")).items || [];
        await loadVersions();
      } catch (e) { err.value = e.message || String(e); }
    }
    async function loadVersions() {
      err.value = "";
      try {
        const res = await api(`/api/restore/history/${form.value.flag_id}/env/${form.value.env_id}`);
        versions.value = res.versions || [];
        alignment.value = await api(`/api/restore/alignment/${form.value.flag_id}/env/${form.value.env_id}`);
        if (!versions.value.some((v) => v.version === form.value.history_version)) {
          form.value.history_version = null;
        }
      } catch (e) { err.value = e.message || String(e); }
    }
    function pick(c) { form.value.flag_id = c.flag_id; form.value.env_id = c.env_id; loadVersions(); }
    async function submit() {
      err.value = ""; msg.value = "";
      try {
        const r = await api("/api/restore", {
          method: "POST",
          body: JSON.stringify({
            flag_id: form.value.flag_id,
            env_id: form.value.env_id,
            history_version: form.value.history_version,
            note: form.value.note,
          }),
        });
        msg.value = `已按历史 v${r.restored_from_version} 恢复为正式 v${r.version}（${r.percent}%）`;
        await reload();
      } catch (e) { err.value = e.message || String(e); }
    }
    onMounted(reload);
    return { candidates, versions, alignment, form, err, msg, canSubmit, submit, reload, loadVersions, pick };
  },
  template: `
  <div class="grid">
    <div class="panel span-5">
      <h2>熔断恢复</h2>
      <div class="hint">
        甲路径：恢复必须引用历史版本号回放规则。缺号或引用熔断快照一律整笔拒写，
        正式区零改；手填比例不再被采纳。
      </div>
      <div class="field"><label>开关ID</label><input type="number" v-model.number="form.flag_id" /></div>
      <div class="field"><label>环境ID</label><input type="number" v-model.number="form.env_id" /></div>
      <div class="field">
        <label>回放历史版本</label>
        <select v-model.number="form.history_version">
          <option :value="null" disabled>— 选择历史版本（必选）—</option>
          <option v-for="v in versions" :key="v.version" :value="v.version">
            v{{ v.version }} · {{ v.kind }} · {{ v.percent }}% · {{ v.source }}
          </option>
        </select>
      </div>
      <div class="field"><label>说明</label><input v-model="form.note" /></div>
      <button class="btn" :disabled="!canSubmit" @click="submit">按历史版本恢复</button>
      <p class="muted" v-if="msg">{{ msg }}</p>
      <div class="err" v-if="err">{{ err }}</div>
      <div class="footer-note" v-if="alignment">
        当前正式规则对齐：<span class="pill" :class="{danger: !alignment.aligned, warn: alignment.aligned}">
        {{ alignment.aligned ? '历史对齐' : alignment.source }}</span>
        <span v-if="alignment.history_version"> · 引用 v{{ alignment.history_version }}</span>
      </div>
    </div>
    <div class="panel span-7">
      <h2>已熔断候选</h2>
      <table>
        <thead><tr><th>开关</th><th>环境</th><th>熔断版本</th><th>可回放历史</th></tr></thead>
        <tbody>
          <tr v-for="(c,i) in candidates" :key="i" style="cursor:pointer" @click="pick(c)">
            <td>{{ c.key }}</td><td>{{ c.env_code }}</td>
            <td>v{{ c.last_version }} / {{ c.last_percent }}%</td>
            <td>
              <span v-for="v in c.replayable_versions" :key="v.version" class="pill" style="margin-right:.25rem">
                v{{ v.version }} {{ v.percent }}%
              </span>
              <span v-if="!c.replayable_versions.length" class="muted">无可用历史（缺号不可恢复）</span>
            </td>
          </tr>
        </tbody>
      </table>
      <h2 style="margin-top:1rem">可选历史版本（只列熔断前）</h2>
      <table>
        <thead><tr><th>版本</th><th>类型</th><th>比例</th><th>来源</th><th>指纹</th></tr></thead>
        <tbody>
          <tr v-for="v in versions" :key="v.version">
            <td>v{{ v.version }}</td><td>{{ v.kind }}</td><td>{{ v.percent }}%</td>
            <td>{{ v.source }}</td><td><code>{{ (v.fingerprint || '').slice(0,12) }}</code></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};
