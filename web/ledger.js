// 总账页（B 方案）。
//
// 三屏回答三个问题，从上到下：
//   1. 今天要动手的是什么      —— 待办三卡，全页唯一允许用红色的地方
//   2. 钱花在哪               —— 本月总额 + 近 6 个月柱 + 按账户构成
//   3. 每个额度还能撑多久      —— 一张表，核心列是后端按近 7 天速度算的跑道
//
// 数据全部复用 operate.js 里已有的口径函数（monthlyCostSummary / attentionEvents /
// todoItems / quotaDeadline），这里只换呈现。口径改了只改一处。
/* global state, show, esc, formatNum, monthlyCostSummary, monthlyCostBoard, attentionEvents, todoItems,
   quotaDeadline, shortPlan, unitText, collectButton, render */

const LG_RED_DAYS = 2;      // ≤2 天用完 / 到期：红
const LG_WARN_DAYS = 5;     // ≤5 天进待办预警（断供、到期、重置前浪费）：留足分配时间
const LG_WASTE_PCT = 30;    // 重置前预计还剩 ≥30% 才提醒「趁重置前优先用」
const LG_AMBER_DAYS = 14;   // 额度表里 14 天内用完：琥珀

function lgSpend() {
  const sp = state.spend || {};
  return new Map((sp.series || []).map((s) => [s.id, s]));
}

function lgDays(n) {
  if (n == null) return null;
  if (n <= 0) return "已用完";
  if (n < 1) return `约 ${Math.max(1, Math.round(n * 24))} 小时`;
  if (n < 2) return "约 1 天";
  return `约 ${Math.round(n)} 天`;
}

// 速度是用多长的样本推的：不写这一句，「约 3 天」就等于凭空长出来的。
function lgBasis(hours) {
  const h = Number(hours);
  if (!Number.isFinite(h) || h <= 0) return "";
  if (h < 24) return `${Math.max(1, Math.round(h))} 小时`;
  const d = h / 24;
  return `${d < 10 ? Math.round(d * 10) / 10 : Math.round(d)} 天`;
}

// 待办卡右上角时间标签用：只给时长（5 小时 / 3 天），前缀由标签自己写。
function lgSpan(days) {
  const d = Number(days);
  if (!Number.isFinite(d)) return "";
  if (d <= 0) return "已过期";
  if (d < 1 / 24) return `${Math.max(1, Math.round(d * 1440))} 分钟`;
  // 两天以内直接说到小时：这种距离说「1 天」等于没说，今天还是明天差很多。
  if (d < 2) return `${Math.max(1, Math.round(d * 24))} 小时`;
  return `${Math.round(d)} 天`;
}

// 分批积分：一笔一行。给量、给到期的北京时刻、给还剩多久。
// 同一天到期的多批先合并——WorkBuddy 在 01-01 有两批，拆开看只会以为日期不同。
function lgBatchRows(b) {
  const qs = (b.credit_batches || []).filter((q) => Number(q.value) > 0 && Number.isFinite(Date.parse(String(q.expires_at || ""))));
  if (!qs.length) return null;
  const groups = [];
  for (const q of qs.slice().sort((x, y) => Date.parse(x.expires_at) - Date.parse(y.expires_at))) {
    const at = Date.parse(q.expires_at);
    const hit = groups.find((g) => g.at === at);
    if (hit) hit.value += Number(q.value);
    else groups.push({ at, value: Number(q.value), reset: /重置/.test(String(q.reset_label || "")) });
  }
  if (groups.length < 2) return null;
  return { unit: unitText((b.balance || {}).unit) || "积分", groups };
}

// 分批明细块：三列对齐（量 / 时刻 / 还剩），不到 5 天的那行标红。
function lgBatchBlock(bl) {
  const rows = bl.groups.map((g) => {
    const days = (g.at - Date.now()) / 864e5;
    const cls = days < 0 ? " is-out" : days < 5 ? " is-red" : "";
    const span = days < 0 ? "已过期" : `${lgSpan(days)}后`;
    return `<span class="lg-bl-row${cls}">
      <b class="num">${formatNum(g.value)} ${show(bl.unit)}</b>
      <i class="num">${lgDayLabel(g.at)}</i>
      <em class="num">${show(span)}</em>
    </span>`;
  }).join("");
  return `<span class="lg-bl-cap">共 ${bl.groups.length} 批 · 北京时间</span>${rows}`;
}

// 一批积分占整笔多少：只写「12-06 到期」会让人以为整笔都没了。
// 给出「这一批多少 + 占几成」，比例不到 10% 的算小批次，只提醒不报警。
function lgShare(part, total, unit) {
  const p = Number(part), t = Number(total);
  if (!Number.isFinite(p) || !(t > 0)) return null;
  const pct = (p / t) * 100;
  const pctText = pct < 1 ? "不到 1%" : `${pct < 10 ? pct.toFixed(1) : Math.round(pct)}%`;
  return { pct, pctText, text: `${formatNum(p)} ${unit || "积分"}（${pctText}）` };
}

// 额度表用：这一波到期占整笔多少。48 小时内一起到期的算同一波——
// WorkBuddy 的四批全挤在 01-01 前后，按「首批 100 分」算成小批次是错的，
// 那一波其实是 99% 的余额。
function lgBatchShare(b, dl) {
  const bl = lgBatchRows(b);
  if (!bl) return null;
  const first = bl.groups[0].at;
  const wave = bl.groups.filter((g) => g.at - first <= 48 * 3600e3).reduce((a, g) => a + g.value, 0);
  return lgShare(wave, Number((b.balance || {}).value), unitText((b.balance || {}).unit));
}

// 距到期还有多久：看到「12-13 10:23」还要自己算，这里直接给天数。
// 不到一天说小时，不到一小时说分钟；已过就说「已过」，不装作还没到。
function lgEta(at) {
  if (!Number.isFinite(at)) return { text: "", tone: "" };
  const ms = at - Date.now();
  const abs = Math.abs(ms);
  let span;
  if (abs < 36e5) span = `${Math.max(1, Math.round(abs / 6e4))} 分钟`;
  else if (abs < 864e5) span = `${Math.max(1, Math.round(abs / 36e5))} 小时`;
  else span = `${Math.round(abs / 864e5)} 天`;
  const days = abs / 864e5;
  const tone = ms < 0 ? "past" : days <= LG_RED_DAYS ? "now" : days <= LG_WARN_DAYS ? "soon" : "";
  return { text: ms >= 0 ? `还有 ${span}` : `已过 ${span}`, tone };
}

// 时刻 + 相对量一起说：「12-06 16:23 北京 · 还有 5 小时」
// 北京日历口径的今天 / 明天 / 后天：日期写「12-06」但其实是今天下午时，
// 人对着自己的日历会算成明天，顺手把日子说成相对词，省得自己推。
function lgBjDate(ts) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(ts));
}
function lgDayWord(at) {
  if (!Number.isFinite(at)) return "";
  const a = lgBjDate(at), n = lgBjDate(Date.now());
  if (a === n) return "今天";
  const d = Math.round((Date.parse(`${a}T00:00:00Z`) - Date.parse(`${n}T00:00:00Z`)) / 864e5);
  return d === 1 ? "明天" : d === 2 ? "后天" : "";
}
// 分批行：给到期的日子。今天 / 明天 / 后天 只留时刻，远的照旧写月日。
function lgDayLabel(at) {
  const md = lgShortDate(new Date(at).toISOString());
  const w = lgDayWord(at);
  return w ? `${w} ${md.slice(6)}` : md;
}
// 到期标签：把「12-06 16:23 北京」换成「今天 16:23 北京」。只有带时刻的才换，纯日期不动。
function lgWhenLabel(dl) {
  const label = String((dl && dl.label) || "");
  if (!dl || !Number.isFinite(dl.at)) return label;
  const m = label.match(/^(\d{2}-\d{2})([\s\S]*)$/);
  const w = lgDayWord(dl.at);
  if (!w || !m || m[2].indexOf(":") < 0) return label;
  return `${w}${m[2]}`;
}
function lgDeadlineText(dl) {
  if (!dl) return "";
  const eta = lgEta(dl.at);
  const label = /首批/.test(dl.kind || "") ? `首批 ${lgWhenLabel(dl)}` : lgWhenLabel(dl);
  return eta.text ? `${label} · ${eta.text}` : label;
}

// 本机时钟。页面全按北京时间走，但看的人用的是自己的日历，
// 两边差着时区时，光写「今天 16:25 北京」他会以为是明天。
function lgLocalClock() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function lgShortDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(5, 10);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  }).formatToParts(d);
  const g = (t) => (parts.find((x) => x.type === t) || {}).value || "";
  return `${g("month")}-${g("day")} ${g("hour")}:${g("minute")}`;
}

// 余额显示成「剩多少」：百分比直接写，积分/货币写数字+单位
function lgRemain(b) {
  const bal = b.balance || {};
  const v = Number(bal.value);
  if (!Number.isFinite(v)) return { text: "未核验", pct: null };
  const unit = String(bal.unit || "");
  if (unit.indexOf("百分比") >= 0) return { text: `${formatNum(Math.round(v * 10) / 10)}%`, pct: Math.max(0, Math.min(100, v)) };
  const money = { 元: "¥", 美元: "$" }[unit];
  const text = money ? `${money}${formatNum(v)}` : `${formatNum(Math.round(v))} ${unitText(unit)}`;
  // 非百分比账户：用窗口内的最高点当分母，近似「还剩几成」
  return { text, pct: null };
}

// 快重置但还剩大量额度：算一下按现在速度到重置时还会浪费多少。
// 只在「重置」类节点生效（积分过期另有专门提醒），提前 LG_WARN_DAYS 天给足分配时间。
function lgWasteInfo(b, s, dl) {
  if (!dl || !dl.at || !/重置/.test(dl.kind || "")) return null;
  const daysToReset = (dl.at - Date.now()) / 86400000;
  if (!(daysToReset > 0 && daysToReset <= LG_WARN_DAYS)) return null;
  const rem = lgRemain(b);
  const r = (s && s.runway) || {};
  // 速度是拿不到 6 小时的样本推的：不拿它算「重置前会剩多少」——一小时的斜率
  // 乘五天，结论必然是错的，而这种错会直接变成一条「赶紧去用」的琥珀色提醒。
  if (r.confidence === "low") return null;
  let pct = rem.pct;
  let dailyDropPct = 0;
  if (pct != null) {
    if (r.rate_per_day != null && r.rate_per_day < 0) dailyDropPct = Math.abs(r.rate_per_day);
  } else if (s && s.points && s.points.length) {
    const peak = Math.max(...s.points.map((p) => Number(p[1])).filter(Number.isFinite));
    const now = Number((b.balance || {}).value);
    if (peak > 0 && Number.isFinite(now)) {
      pct = Math.max(0, Math.min(100, (now / peak) * 100));
      if (r.rate_per_day != null && r.rate_per_day < 0) dailyDropPct = (Math.abs(r.rate_per_day) / peak) * 100;
    }
  }
  if (pct == null || pct < LG_WASTE_PCT) return null;
  const projectedLeft = Math.max(0, pct - dailyDropPct * daysToReset);
  if (projectedLeft < LG_WASTE_PCT) return null;
  return {
    daysToReset,
    pct,
    projectedLeft: Math.round(projectedLeft),
    needPerDay: Math.round(pct / Math.max(daysToReset, 0.5)),
  };
}

// ---------------------------------------------------------------- 1. 待办
// 把四类信号合成一张清单，按紧急度排：
//   · 额度跑道 ≤ 5 天（含已用完）：≤2 天红，3–5 天琥珀
//   · 快重置且预计浪费 ≥ 30%（≤ 5 天内重置）：琥珀，提醒优先消耗
//   · 会员到期 / 积分过期 ≤ 5 天（小额积分 < 余额 10% 降为琥珀）
//   · todoItems 里的系统问题（透支、采集超期、续费没扣上）
function lgTodos() {
  const items = (state.billing.items || []).filter((b) => !b.hidden);
  const spend = lgSpend();
  const out = [];
  const seen = new Set();

  for (const b of items) {
    if (lgRunwayMuted(b)) continue; // 手动屏蔽的账户不参与额度预警
    const s = spend.get(b.id);
    const r = s && s.runway;
    // 样本太短的速度只当参考，不进待办：一小时掉一半是事实，但据此叫人「提前安排
    // 切换或充值」就过头了——等采到几小时再说话。已经真用完（days_left = 0）不受此限。
    if (r && r.confidence === "low" && r.days_left != null && r.days_left > 0) continue;
    const dl = quotaDeadline(b);
    if (r && r.days_left != null && r.days_left <= LG_WARN_DAYS) {
      // 重置比用完早，就不算「会断」——但已经是 0 的仍然要报：重置前调不了
      const resetsFirst = r.days_left > 0 && dl && dl.at && r.empty_at && dl.at < Date.parse(r.empty_at);
      if (!resetsFirst) {
        const rem = lgRemain(b);
        const rate = r.rate_per_day != null ? `每天掉 ${formatNum(Math.abs(r.rate_per_day))}${unitText((b.balance || {}).unit)}` : "";
        const urgent = r.days_left <= LG_RED_DAYS;
        const cyc = dl && dl.cycle ? dl.cycle : "";
        out.push({
          tone: urgent ? "red" : "amber",
          rank: r.days_left,
          key: cyc || "额度",
          eta: r.days_left <= 0 ? { head: "", body: "已用完" } : { head: "剩", body: lgSpan(r.days_left) },
          title: `${b.name} 剩 ${rem.text}`,
          detail: [rate, dl ? `${dl.kind || "重置"} ${lgDeadlineText(dl)}` : "", r.days_left <= 0 ? "重置前调不了" : "提前安排切换或充值"].filter(Boolean).join("，") + "。",
          href: "#/overview?s=quota",
          act: "看额度",
        });
        seen.add(b.id);
        continue;
      }
    }
    const waste = lgWasteInfo(b, s, dl);
    if (waste) {
      const rem = lgRemain(b);
      const resetKind = (dl && dl.kind) || "重置";
      out.push({
        tone: "amber",
        rank: 8 + waste.daysToReset,
        key: (dl && dl.cycle) || "额度",
        eta: { head: "距重置", body: lgSpan(waste.daysToReset) },
        title: `${b.name} 剩 ${rem.text} · 趁重置前用`,
        detail: `${lgDeadlineText(dl)} ${resetKind}，按现在速度到时候还剩约 ${waste.projectedLeft}%，建议每天用约 ${waste.needPerDay}%。`,
        href: "#/overview?s=quota",
        act: "看额度",
      });
      seen.add(b.id);
    }
  }

  let attn = [];
  try { attn = attentionEvents(items) || []; } catch (e) { attn = []; }
  for (const e of attn) {
    const id = e.itemId || e.name;
    if (seen.has(id)) continue;
    const d = e.days;
    if (d == null || d > LG_WARN_DAYS) continue;
    const owner = items.find((x) => x.id === e.itemId || x.name === e.name) || {};
    if (owner.id && lgRunwayMuted(owner)) continue; // 手动屏蔽的账户也不报到期待办
    // 重置类已在上面按「浪费预警」处理；review 是停在上一期的提示，不进待办。
    if (e.kind !== "member" && e.kind !== "credit") continue;
    const kind = e.kind === "credit" ? "积分到期" : "到期";
    // 积分过期：取即将过期的这一批数量（e.batches[0].num），而不是整账户总余额 e.num。
    const bal = Number((owner.balance || {}).value);
    const expNum = Number((e.batches && e.batches[0] ? e.batches[0].num : e.num) || 0);
    const sh = e.kind === "credit" ? lgShare(expNum, bal, unitText((owner.balance || {}).unit)) : null;
    // 只占余额一小撮（如即梦 44 / 25,501 = 0.2%）不值得用红或琥珀：卡片降成中性，
    // 文案直说「其余 25,457 不受影响」。要么整笔都在到期，要么就别吓人。
    const small = !!sh && sh.pct < 10;
    const restNum = Number.isFinite(bal) && bal > expNum ? bal - expNum : null;
    const dayTxt = String(e.iso || "").slice(5);
    out.push({
      tone: small ? "quiet" : d <= 1 ? "red" : "amber",
      rank: (small ? 20 : 10) + d,
      key: small ? "小批次到期" : kind,
      eta: (() => {
        const ms = Number.isFinite(e.at) ? e.at - Date.now() : null;
        // 已经过期的批次不能说「剩 已过期」：剩是给未来的，过去的事件直接说已过期。
        if (ms != null) {
          return ms <= 0 ? { head: "", body: "已过期" } : { head: "剩", body: lgSpan(ms / 864e5) };
        }
        return d <= 0 ? { head: "", body: "今天" } : { head: "剩", body: lgSpan(d) };
      })(),
      title: `${e.name || owner.name} · ${dayTxt}`,
      scope: sh ? `${small ? "仅 " : "本批 "}${sh.text}` : "",
      detail: kind === "积分到期"
        ? (small && restNum != null
          ? `其余 ${formatNum(restNum)} 积分不受影响，${dayTxt} 当天用掉即可。`
          : `${dayTxt} 到期作废，先用掉。`)
        : `${shortPlan(owner) || "会员"}，不续就会在 ${dayTxt} 停掉。`,
      href: "#/overview?s=quota",
      act: kind === "积分到期" ? "看额度" : "去续费",
    });
    seen.add(id);
  }

  let extra = [];
  try { extra = todoItems({ skipExpiry: true }) || []; } catch (e) { extra = []; }
  // 系统级问题（采集超期、采集中断、透支、续费没扣上）：high 用红，mid 用琥珀。
  // low（没定时唤醒、断电不自启）是体检建议，不占待办位，留在明细里。
  for (const t of extra) {
    if (seen.has(t.id) || (t.tone !== "high" && t.tone !== "mid")) continue;
    const high = t.tone === "high";
    out.push({ tone: high ? "red" : "amber", rank: high ? 5 : 15, key: high ? "要处理" : "留意", title: t.title, detail: t.detail, href: t.href, act: t.link || "去处理" });
  }

  out.sort((a, b) => a.rank - b.rank);
  return out;
}

function lgTodoBoard(list) {
  if (!list.length) {
    return `<div class="lg-calm"><span class="lg-calm-dot"></span><b>今天没有要动手的</b><span>没有 ${LG_WARN_DAYS} 天内会用完、到期或将浪费的额度。</span></div>`;
  }
  const LIMIT = 6;
  const open = !!state.lgTodosOpen;
  const shown = open ? list : list.slice(0, LIMIT);
  // 2 项或 4 项排成 2 列，不留孤零零的空位；其余用 3 列。
  const cols = (shown.length === 2 || shown.length === 4) ? 2 : 3;
  const cards = shown.map((t) => `
    <a class="lg-todo is-${t.tone}" href="${esc(t.href)}">
      <span class="lg-todo-head">
        <span class="lg-todo-k">${show(t.key)}</span>
        ${t.eta ? `<span class="lg-todo-eta">${t.eta.head ? `<i>${show(t.eta.head)}</i>` : ""}<b>${show(t.eta.body)}</b></span>` : ""}
      </span>
      <b class="lg-todo-t">${show(t.title)}</b>
      ${t.scope ? `<span class="lg-todo-s">${show(t.scope)}</span>` : ""}
      <span class="lg-todo-d">${show(t.detail)}</span>
      <span class="lg-todo-act">${show(t.act)} →</span>
    </a>`).join("");
  const more = list.length > LIMIT
    ? `<button type="button" class="lg-more-btn" data-lg-more-todos="1">${open ? "收起" : `展开其余 ${list.length - LIMIT} 项`}</button>`
    : "";
  return `<div class="lg-todos" data-cols="${cols}">${cards}</div>${more}`;
}

// ---------------------------------------------------------------- 2. 钱
function lgMoney(items) {
  const s = monthlyCostSummary(items);
  const total = s.totalCny || 0;
  const hist = new Map(s.history || []);
  const months = [];
  const [y, m] = s.month.split("-").map(Number);
  for (let i = 5; i >= 0; i--) {
    const d = new Date(Date.UTC(y, m - 1 - i, 1));
    months.push(`${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`);
  }
  const vals = months.map((mk) => (mk === s.month ? total : Number(hist.get(mk)) || 0));
  const max = Math.max(...vals, 1);
  const prev = vals[vals.length - 2] || 0;
  const nonzero = (s.history || []).map(([, v]) => v).filter((v) => v > 0);
  const avg = nonzero.length ? nonzero.reduce((a, b) => a + b, 0) / nonzero.length : 0;
  const delta = prev > 0 ? ((total - prev) / prev) * 100 : null;
  const [yuan, cents] = (Math.round(total * 100) / 100).toFixed(2).split(".");

  const bars = months.map((mk, i) => `
    <div class="${mk === s.month ? "is-cur" : ""}" title="${mk}：¥${formatNum(Math.round(vals[i]))}">
      <i style="height:${Math.max(2, (vals[i] / max) * 100)}%"></i><span>${mk.slice(5)}</span>
    </div>`).join("");

  const rows = s.rows.filter((r) => r.monthlyCny > 0).sort((a, b) => b.monthlyCny - a.monthlyCny);
  const top = rows.slice(0, 5);
  const rest = rows.slice(5);
  const restSum = rest.reduce((a, r) => a + r.monthlyCny, 0);
  const mix = top.map((r) => `
    <div class="lg-mix-row"><span>${show(r.bill.name)}</span><div class="lg-bar"><i style="width:${(r.monthlyCny / (total || 1)) * 100}%"></i></div><b class="num">¥${formatNum(Math.round(r.monthlyCny))}</b></div>`).join("")
    + (rest.length ? `<div class="lg-mix-row is-rest"><span>其余 ${rest.length} 项</span><div class="lg-bar"><i style="width:${(restSum / (total || 1)) * 100}%"></i></div><b class="num">¥${formatNum(Math.round(restSum))}</b></div>` : "");
  const free = (items || []).filter((b) => !b.hidden && b.paying === false).length;

  return {
    total,
    html: `<div class="lg-money">
      <section class="lg-card">
        <div class="lg-card-h"><h2>${Number(s.month.slice(5))} 月花费</h2><span class="lg-meta">折算人民币 · 1 USD = ${s.rate}</span></div>
        <div class="lg-big num">¥${formatNum(Number(yuan))}<small>.${cents}</small></div>
        <div class="lg-delta">
          ${prev ? `<span>上月 <b class="num">¥${formatNum(Math.round(prev))}</b></span>` : ""}
          ${delta != null ? `<span>环比 <b class="num">${delta >= 0 ? "+" : ""}${delta.toFixed(1)}%</b></span>` : ""}
          ${avg ? `<span>有账单的月均 <b class="num">¥${formatNum(Math.round(avg))}</b></span>` : ""}
        </div>
        <div class="lg-bars" role="img" aria-label="近 6 个月花费">${bars}</div>
      </section>
      <section class="lg-card">
        <div class="lg-card-h"><h2>钱花在哪</h2><span class="lg-meta">按月摊销，年付拆成 12 份</span></div>
        <div class="lg-mix">${mix || `<p class="lg-empty">还没有录入任何订阅价格。</p>`}</div>
        <div class="lg-mix-foot"><span>${s.paid.length} 个付费账户 · ${free} 个免费</span><a href="#overview-spend" data-lg-jump="overview-spend">明细 / 改月费 →</a></div>
      </section>
    </div>`,
  };
}

// ---------------------------------------------------------------- 3. 额度跑道
function lgSpark(points) {
  const v = (points || []).map((p) => Number(p[1])).filter(Number.isFinite);
  if (v.length < 2) return "";
  const step = Math.max(1, Math.floor(v.length / 24));
  const pts = v.filter((_, i) => i % step === 0 || i === v.length - 1);
  const w = 96, h = 28, mn = Math.min(...pts), mx = Math.max(...pts), r = mx - mn || 1;
  const d = pts.map((y, i) => `${((i / (pts.length - 1)) * w).toFixed(1)},${(h - 3 - ((y - mn) / r) * (h - 6)).toFixed(1)}`).join(" ");
  return `<svg class="lg-spark" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline points="${d}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

function lgRunwayRows(items, sort) {
  const spend = lgSpend();
  const rows = items.map((b) => {
    const s = spend.get(b.id) || {};
    const r = s.runway || {};
    const dl = quotaDeadline(b);
    const rem = lgRemain(b);
    // 非百分比账户的进度条：以窗口最高点为满
    let pct = rem.pct;
    if (pct == null && s.points && s.points.length) {
      const peak = Math.max(...s.points.map((p) => Number(p[1])).filter(Number.isFinite));
      const now = Number((b.balance || {}).value);
      if (peak > 0 && Number.isFinite(now)) pct = Math.max(0, Math.min(100, (now / peak) * 100));
    }
    const days = r.days_left;
    // 样本不到 6 小时推出来的速度只当参考：不标红、不进待办、不插到真警报前面。
    // 刚开的账户如果一小时掉一半，照实写出来是对的；但它还不够格叫「马上断供」。
    const lowConf = r.confidence === "low" && days != null;
    // 在重置之前会不会用完：会才算真的会断供
    const resetsFirst = days != null && days > 0 && dl && dl.at && r.empty_at && dl.at < Date.parse(r.empty_at);
    const waste = lgWasteInfo(b, s, dl);
    const tone = waste
      ? "amber"
      : days == null || resetsFirst || lowConf
        ? ""
        : days <= LG_RED_DAYS ? "red" : days < LG_AMBER_DAYS ? "amber" : "";
    return { b, s, r, dl, rem, pct, days, resetsFirst, waste, tone, lowConf };
  });
  const cost = new Map((monthlyCostSummary(items).rows || []).map((x) => [x.bill.id, x.monthlyCny]));
  if (sort === "cost") rows.sort((a, b) => (cost.get(b.b.id) || 0) - (cost.get(a.b.id) || 0));
  else rows.sort((a, b) => {
    // 1. 会用完的（含已用完）按天数升序  2. 快重置要浪费的按距重置天数升序
    // 3. 重置前用不完且充裕的按天数升序  4. 没在用的放最后
    const k = (x) => {
      if (x.days != null && !x.resetsFirst && !x.lowConf) return x.days;
      if (x.waste) return 1e4 + x.waste.daysToReset;
      // 参考值排在真警报之后：一条「按 2 小时样本推的 1 天」不该压在「已经确认真会断」上面
      if (x.lowConf) return 1e5 + x.days;
      if (x.days != null) return 1e6 + x.days;
      return 1e9;
    };
    return k(a) - k(b);
  });
  return rows;
}

function lgCycleBadge(b, dl) {
  if (dl) {
    const c = dl.cycle || "";
    const k = dl.kind || "";
    if (c === "5h 额度") return { label: "5h 重置", tone: "short" };
    if (c === "日额度") return { label: "日重置", tone: "short" };
    if (c === "周额度") return { label: "周重置", tone: "week" };
    if (c === "月额度") return { label: "月重置", tone: "month" };
    if (c === "套餐流量") return { label: "流量重置", tone: "month" };
    if (c === "套餐积分") return { label: "套餐重置", tone: "month" };
    if (c === "批次积分" || /首批/.test(k)) {
      const sh = lgBatchShare(b, dl);
      return { label: sh && sh.pct < 10 ? "小批次" : "分批到期", tone: "batch" };
    }
    if (/重置/.test(k)) return { label: "周期重置", tone: "month" };
    return { label: "按期到期", tone: "batch" };
  }
  const text = `${b.plan || ""} ${b.renewal_label || ""}`;
  if (/按量|Pay-as-you-go|钱包|充值余额/i.test(text)) return { label: "不重置", tone: "none" };
  return { label: "—", tone: "none" };
}

// 「每个额度还能撑多久」里屏蔽掉的账户：仍计入总账与支出，只是不占跑道表。
//
// 名单来自本机配置 ~/.config/tokenbook/config.json 的 runway_muted（id 列表），
// 服务经 public_settings() 透传到 state.settings。以前这里写死过 ListenHub 与
// OpenAI——那是一个人「不常用这两个」的个人偏好，进了公开仓库就变成所有人的
// 默认行为，别人 clone 下来会看到两个账户凭空消失、代码里还找不到理由。
// 没配置就不屏蔽任何一个。
function lgRunwayMuted(b) {
  const list = (state.settings && state.settings.runway_muted) || [];
  if (!list.length) return false;
  const id = String(b.id || "").toLowerCase();
  const name = String(b.name || "").toLowerCase();
  return list.some((raw) => {
    const key = String(raw || "").trim().toLowerCase();
    if (!key) return false;
    return id === key || id.startsWith(`${key}-`) || name.includes(key);
  });
}

function lgIsRunwayExcluded(b, dl) {
  const unit = String((b.balance || {}).unit || "").trim();
  // 手动屏蔽：不常用的免费版 / 试用账户，不参与额度预警
  if (lgRunwayMuted(b)) return true;
  // 现金按量充值账户（元 / 美元）：充多少花多少，不按积分或周期额度算
  if (/^(元|美元|CNY|USD|RMB)$/i.test(unit)) return true;
  // 非模型且无周期重置的会员账户（如视频网站大会员）
  if (b.category === "非模型" && (!dl || unit === "大积分")) return true;
  return false;
}

function lgRunwayTable(items) {
  // 只保留「最紧的在前」「按花费」两种排序；充值 / 非模型会员 / 手动屏蔽的账户不再进这张表
  const sort = state.lgSort === "cost" ? "cost" : "tight";
  const all = items.filter((b) => b.balance && Number.isFinite(Number(b.balance.value)));
  const rows = lgRunwayRows(all, sort).filter((x) => !lgIsRunwayExcluded(x.b, x.dl));
  const body = rows.map(({ b, s, r, dl, rem, pct, days, resetsFirst, waste, tone, lowConf }) => {
    const unit = unitText((b.balance || {}).unit);
    const basis = lgBasis(r.basis_hours);
    const rate = r.rate_per_day != null && r.rate_per_day < 0
      ? `−${formatNum(Math.abs(r.rate_per_day))}${unit === "%" ? "%" : ` ${unit}`}/天`
      : r.rate_per_day != null
        ? (r.confidence === "low" ? "短期没动" : "近 7 天没用")
        : days === 0 ? "已见底" : r.empty ? "—" : "样本不足";
    let runway;
    if (r.empty) runway = `<b class="is-muted">—</b><span>一直是 0</span>`;
    else if (waste) runway = `<b>${days != null ? lgDays(days) : "基本没用"}</b><span>重置前预计剩 ${waste.projectedLeft}% · 优先用</span>`;
    // 「还没采到足够样本」和「照现在的用法用不完」是两件事。以前都写成「不会用完」，
    // 于是刚开的账户明明在掉，页面却告诉你用不完——那是错的，不是保守。
    else if (days == null) runway = (r.reason === "short" || r.confidence === "low")
      ? `<b class="is-muted">还估不出</b><span>只采了 ${basis || "不到 1 小时"}</span>`
      : `<b class="is-muted">不会用完</b><span>按现在的用法</span>`;
    else if (days <= 0) runway = `<b>已用完</b><span>${dl ? "等重置" : "要充值"}</span>`;
    else if (resetsFirst) runway = lowConf
      ? `<b class="is-muted">${lgDays(days)}</b><span>按 ${basis}样本推 · 重置前用不完</span>`
      : `<b>${lgDays(days)}</b><span>重置前用不完</span>`;
    else runway = lowConf
      ? `<b class="is-muted">${lgDays(days)}</b><span>按 ${basis}样本推${dl ? " · 早于重置" : ""}</span>`
      : `<b>${lgDays(days)}</b><span>${r.empty_at ? `${lgShortDate(r.empty_at).slice(0, 5)} 用完` : "用完"} · ${dl ? "早于重置" : "无重置"}</span>`;
    const meterCls = days != null && days <= 0 ? "is-out" : tone === "red" ? "is-low" : tone === "amber" ? "is-mid" : "";
    const cyc = lgCycleBadge(b, dl);
    const eta = dl ? lgEta(dl.at) : null;
    const sh = lgBatchShare(b, dl);
    const smallBatch = !!sh && sh.pct < 10;
    const shLine = sh ? `<span class="lg-share">${show(`${smallBatch ? "仅 " : "本批 "}${sh.text}`)}</span>` : "";
    // 分批账户：每一批单独一行，量 / 到期时刻 / 还剩多久，全在这一格里排。
    // 之前是跨列的整宽子行，落点正好在「剩余」下面，看着像把到期时间塞进了余额。
    const bl = lgBatchRows(b);
    const when = bl
      ? lgBatchBlock(bl)
      : !dl
      ? `<span class="is-muted">无到期</span>`
      : `${/首批/.test(dl.kind || "") ? `首批 ${show(lgWhenLabel(dl))}` : show(lgWhenLabel(dl))}${eta && eta.text ? `<em class="lg-eta${eta.tone && !smallBatch ? ` is-${eta.tone}` : ""}">${show(eta.text)}</em>` : ""}${shLine}`;
    return `<tr>
      <td class="lg-pname"><b>${show(b.name)}</b><span>${show(shortPlan(b) || "")}</span></td>
      <td><div class="lg-meter ${meterCls}"><div class="lg-track"><i style="width:${pct != null ? pct : 0}%"></i></div><em class="num">${show(rem.text)}</em></div></td>
      <td class="lg-trend">${lgSpark(s.points)}<span class="num">${show(rate)}</span></td>
      <td class="lg-runway ${days != null && days <= 0 ? "is-red" : tone ? `is-${tone}` : ""}">${runway}</td>
      <td class="lg-cyc-cell"><span class="lg-cyc is-${cyc.tone}">${show(cyc.label)}</span></td>
      <td class="lg-r">${when}</td>
    </tr>`;
  }).join("");
  const tbody = rows.length
    ? body
    : `<tr><td colspan="6"><span class="is-muted">没有需要跟踪的额度账户</span></td></tr>`;
  const seg = [["tight", "最紧的在前"], ["cost", "按花费"]]
    .map(([k, l]) => `<button type="button" data-lg-sort="${k}" aria-pressed="${sort === k}">${l}</button>`).join("");
  const sp = state.spend || {};
  const win = sp.window || {};
  return `<section class="lg-card" id="overview-quota">
    <div class="lg-card-h">
      <div><h2>每个额度还能撑多久</h2><span class="lg-meta">先排会用完的，再排快重置要浪费的 · 近 7 天速度 · ${sp.runs || 0} 轮采集${win.hours ? ` · 近 ${Math.round(win.hours / 24)} 天` : ""}</span></div>
      <div class="lg-tools"><div class="lg-seg">${seg}</div>${typeof collectButton === "function" ? collectButton() : ""}</div>
    </div>
    <div class="lg-table-wrap"><table class="lg-table">
      <thead><tr><th>产品</th><th>剩余</th><th>近 7 天</th><th>按现在速度</th><th>周期</th><th class="lg-r">重置 / 到期</th></tr></thead>
      <tbody>${tbody}</tbody>
    </table></div>
  </section>`;
}

// ---------------------------------------------------------------- 入口
function renderLedgerPage() {
  const items = (state.billing.items || []).filter((b) => !b.hidden);
  const todos = lgTodos();
  const money = lgMoney(items);
  // 小批次到期不该混进「要处理」的件数里：44 分（0.2%）和额度见底不是同一件事。
  // 分开计数，标题先报真正要紧的几件，再把小批次挂个尾巴。
  const moneyTxt = `本月 ¥${formatNum(Math.round(money.total))}`;
  const heavy = todos.filter((t) => t.tone !== "quiet").length;
  const light = todos.length - heavy;
  const headline = todos.length
    ? heavy ? `${moneyTxt}，${heavy} 件事要处理${light ? `，另 ${light} 件小批次到期` : ""}`
            : `${moneyTxt}，只剩 ${light} 件小批次到期`
    : `${moneyTxt}，额度都够用`;
  const stamp = state.billing.verified_at ? lgShortDate(state.billing.verified_at) : "—";
  const tzOff = new Date().getTimezoneOffset();
  const clock = tzOff === -480 ? `${stamp} 北京` : `${stamp} 北京 · 本地 ${lgLocalClock()}`;
  return `<div class="lg-page">
    <header class="lg-head">
      <div>
        <div class="lg-eyebrow">总账</div>
        <h1>${show(headline)}</h1>
        <p class="lg-lead">先看要动手的，再看钱花在哪，最后看每个额度还能撑多久。</p>
      </div>
      <div class="lg-stamp" title="账本是核验时刻；括号里是本机时钟"><span class="lg-live"></span>账本 ${show(clock)}</div>
    </header>
    ${lgTodoBoard(todos)}
    ${money.html}
    ${lgRunwayTable(items)}
    <details class="lg-detail" id="overview-detail"${state.lgDetailOpen ? " open" : ""}>
      <summary><span>账单明细与编辑</span><em>改月费、录账单、看每月构成</em></summary>
      <div class="lg-detail-body">${typeof monthlyCostBoard === "function" ? monthlyCostBoard(items) : ""}</div>
    </details>
  </div>`;
}

document.addEventListener("toggle", (ev) => {
  if (ev.target && ev.target.id === "overview-detail") state.lgDetailOpen = ev.target.open;
}, true);

document.addEventListener("click", (ev) => {
  const jump = ev.target.closest && ev.target.closest("[data-lg-jump]");
  if (jump) {
    ev.preventDefault();
    const box = document.getElementById("overview-detail");
    if (box) { box.open = true; state.lgDetailOpen = true; }
    const el = document.getElementById(jump.getAttribute("data-lg-jump"));
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  const moreBtn = ev.target.closest && ev.target.closest("[data-lg-more-todos]");
  if (moreBtn) {
    state.lgTodosOpen = !state.lgTodosOpen;
    if (typeof render === "function") render();
    return;
  }
  const btn = ev.target.closest && ev.target.closest("[data-lg-sort]");
  if (!btn) return;
  state.lgSort = btn.getAttribute("data-lg-sort");
  if (typeof render === "function") render();
});
