import { api } from "../api.js";
const { ref, onMounted } = Vue;
export const HistoryView = {
  setup() {
    const items = ref([]); const err = ref("");
    const ACTION_LABEL = {
      restore_replay: "按历史版本恢复",
      restore: "恢复",
      publish: "发布",
      release_shadow: "影子发布",
      release_promote: "发布升正",
      kill: "熔断",
      kill_promote: "熔断升正",
      rule_promote: "规则升正",
      schedule_step: "爬坡推进",
      override: "单点覆盖",
    };
    function label(a) { return ACTION_LABEL[a] || a; }
    async function reload() {
      try { items.value = (await api("/api/history")).items || []; }
      catch (e) { err.value = e.message || String(e); }
    }
    onMounted(reload);
    return { items, err, reload, label };
  },
  template: `
  <div class="panel">
    <h2>变更历史</h2>
    <div class="hint">
      恢复与历史回放同事务联写：恢复记录带「回放历史 vN -> 正式 vM」，
      与版本快照指纹同源，可逐条对照。
    </div>
    <div class="err" v-if="err">{{ err }}</div>
    <table>
      <thead><tr><th>动作</th><th>开关</th><th>环境</th><th>详情</th><th>操作者</th></tr></thead>
      <tbody>
        <tr v-for="it in items" :key="it.id">
          <td>
            <span class="pill" :class="{warn: it.action==='restore_replay'}">{{ label(it.action) }}</span>
          </td>
          <td>{{ it.flag_key || '-' }}</td><td>{{ it.env_code || '-' }}</td>
          <td>{{ it.detail }}</td><td>{{ it.actor }}</td>
        </tr>
      </tbody>
    </table>
    <button class="btn secondary" style="margin-top:0.7rem" @click="reload">刷新</button>
  </div>`
};
