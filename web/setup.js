// 接入与导引：把「要采哪些产品、在哪儿登录」从手改 JSON 变成可点的页面。
//
// 两块界面，一套数据：
//   设置页（#/settings）里的「接入产品」——勾选即清单，写 accounts.json；
//   导引页（#/welcome）——五步：名字 → 账本 → 产品 → 逐个登录试读 → 跑一轮。
// 生成清单的逻辑在 tools/setup.py，读一次数在 collect.py；页面只负责问和展示，
// 不重写一份「怎么拼 accounts.json」——那种分叉最后都会变成「页面说通了、采集器不认」。
(function () {
  "use strict";

  var CH_LABEL = { web: "网页", cli: "命令行", desktop: "桌面 App", bills: "账单", subscriptions: "订阅" };
  var KIND_LABEL = { wallet: "余额", quota: "额度", expiry: "到期" };
  var DEP_LABEL = { browser: "浏览器" };
  // 缺依赖时给出的装法。只提示「本机没有可用的浏览器」，不解释采集怎么做。
  var DEP_HELP = {
    browser: {
      affect: "网页这一路采不到数",
      how: "装 Chrome 或 Edge 就能用；装在非默认位置时，用环境变量 TOKENBOOK_CHROME 指定可执行文件",
      cmd: "",
      url: "https://www.google.com/chrome/",
    },
  };
  var PRIMARY = ["web", "cli", "desktop"];

  var state = null;          // 最近一次 /api/setup
  var selected = null;       // Set<string>
  var dirty = false;
  var saving = false;
  var zeroArmed = false;     // 「清空清单」点两次才生效
  var probe = {};            // id -> {phase, text, title}
  var busy = false;          // 正在打开登录页/试读

  // ---------------------------------------------------------------- 小工具
  function h(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function svgCheck() {
    var wrap = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    wrap.setAttribute("viewBox", "0 0 12 12");
    wrap.setAttribute("fill", "none");
    wrap.setAttribute("stroke", "currentColor");
    wrap.setAttribute("stroke-width", "2.2");
    wrap.setAttribute("stroke-linecap", "round");
    wrap.setAttribute("stroke-linejoin", "round");
    var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M2 6.4 4.7 9 10 3.3");
    wrap.appendChild(path);
    return wrap;
  }

  function shortDep(name) {
    if (name === "ego-browser") return "EgoLite";
    return String(name).replace(/^.*\//, "");
  }

  function primaryChannel(product) {
    for (var i = 0; i < PRIMARY.length; i += 1) {
      if (product.channels.indexOf(PRIMARY[i]) !== -1) return PRIMARY[i];
    }
    return product.channels[0] || "web";
  }

  function channelText(channels) {
    return channels.map(function (c) { return CH_LABEL[c] || c; }).join("+");
  }

  function fmtNum(v) {
    if (v == null || v === "") return "";
    var n = Number(v);
    return isFinite(n) ? n.toLocaleString("zh-Hans") : String(v);
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) return navigator.clipboard.writeText(text);
    return new Promise(function (resolve, reject) {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); resolve(); } catch (e) { reject(e); }
      ta.remove();
    });
  }

  function copyButton(text, label) {
    var btn = h("button", "setup-copy", "复制");
    btn.type = "button";
    btn.setAttribute("aria-label", label || "复制命令");
    btn.addEventListener("click", function () {
      copyText(text).then(function () {
        btn.textContent = "已复制";
        btn.setAttribute("data-done", "1");
        setTimeout(function () { btn.textContent = "复制"; btn.removeAttribute("data-done"); }, 1400);
      });
    });
    return btn;
  }

  // ---------------------------------------------------------------- 数据
  function load(force) {
    if (state && !force) return Promise.resolve(state);
    return fetch("/api/setup", { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) throw new Error("读取接入状态失败（HTTP " + res.status + "）");
        return res.json();
      })
      .then(function (data) {
        state = data;
        syncSelected();
        return data;
      });
  }

  function syncSelected() {
    selected = new Set();
    (state.products || []).forEach(function (p) { if (p.configured) selected.add(p.id); });
  }

  function configuredProducts() {
    // 已停采的不进导引：读不到数不是「要登录」，列出来只会让人反复点试读。
    return (state.products || []).filter(function (p) { return p.configured && !p.retired; });
  }

  function post(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error((data && data.error) || "请求失败（HTTP " + res.status + "）");
        return data;
      });
    });
  }

  function setSidebarCount(n) {
    var el = document.getElementById("me-setup-count");
    if (!el) return;
    el.textContent = n ? "已接 " + n + " 个" : "未配置";
    if (n) el.classList.remove("is-empty");
    else el.classList.add("is-empty");
    var extra = (state && state.custom) ? state.custom.length : 0;
    el.title = n
      ? "清单里有 " + n + " 个内置产品" + (extra ? "，另有 " + extra + " 个手写条目" : "")
      : "还没有接入任何产品，页面读的是示例账本";
  }

  // ---------------------------------------------------------------- 产品选择器
  function rowStatus(product) {
    if (product.retired) return { tone: "off", text: "已停采", title: "本项目不再采集这条路径" };
    if (product.configured) {
      if (product.missing && product.missing.length) {
        return { tone: "warn", text: "缺 " + product.missing.map(shortDep).join("、"), title: "清单里有它，但本机读不到：缺 " + product.missing.join("、") };
      }
      return { tone: "ok", text: "已接", title: "已在 accounts.json 里" };
    }
    if (product.placeholder) return { tone: "warn", text: "要改 URL", title: "URL 里有占位符，接进来后要手动替换" };
    if (!product.ready) {
      var missing = String(product.why || "").replace(/^缺\s*/, "").split("、").map(shortDep).join("、");
      return { tone: "warn", text: "缺 " + (missing || "依赖"), title: product.why };
    }
    return null;
  }

  function buildRow(product, onChange) {
    var row = h("label", "setup-row");
    row.setAttribute("data-on", selected.has(product.id) ? "1" : "0");
    if (product.retired) row.setAttribute("data-off", "1");

    var input = h("input");
    input.type = "checkbox";
    input.value = product.id;
    input.checked = selected.has(product.id);
    if (product.retired) { input.disabled = true; input.checked = false; }
    input.addEventListener("change", function () {
      if (input.checked) selected.add(product.id); else selected.delete(product.id);
      if (selected.size > 0) zeroArmed = false;
      dirty = true;
      row.setAttribute("data-on", input.checked ? "1" : "0");
      onChange();
    });
    row.appendChild(input);
    row.appendChild(h("span", "setup-check")).appendChild(svgCheck());

    var main = h("span", "setup-main");
    var nameLine = h("span", "setup-name");
    nameLine.appendChild(document.createTextNode(product.name));
    if (product.rule) {
      var ruleChip = h("span", "setup-chip", "有规则");
      ruleChip.title = "内置解析规则，不调用模型也能读数";
      nameLine.appendChild(ruleChip);
    }
    if (product.channels.indexOf("bills") !== -1) {
      var billChip = h("span", "setup-chip", "+账单");
      billChip.title = "同时读它的付款记录，用于算每月消费";
      nameLine.appendChild(billChip);
    }
    main.appendChild(nameLine);

    var subParts = [];
    if (KIND_LABEL[product.kind]) subParts.push(KIND_LABEL[product.kind] + " · " + (product.unit || "—"));
    subParts.push(channelText(product.channels));
    if (product.login) subParts.push("在" + product.login + "登录");
    var subLine = h("span", "setup-sub", subParts.join(" · "));
    if (product.note) subLine.title = product.note;
    main.appendChild(subLine);
    row.appendChild(main);

    var status = rowStatus(product);
    if (status) {
      var tag = h("span", "setup-tag", status.text);
      tag.setAttribute("data-tone", status.tone);
      if (status.title) tag.title = status.title;
      row.appendChild(tag);
    } else {
      row.appendChild(h("span"));
    }
    return row;
  }

  function groupHead(title, note) {
    var head = h("div", "setup-group-h");
    head.appendChild(h("b", null, title));
    if (note) head.appendChild(h("span", null, note));
    return head;
  }

  function renderGroups(host, onChange) {
    var groups = { web: [], cli: [], desktop: [] };
    (state.products || []).forEach(function (p) {
      if (p.retired) return;
      var ch = primaryChannel(p);
      (groups[ch] = groups[ch] || []).push(p);
    });
    PRIMARY.forEach(function (ch) {
      var list = groups[ch] || [];
      if (!list.length) return;
      var group = h("div", "setup-group");
      group.appendChild(groupHead(CH_LABEL[ch], list.length + " 个"));
      list.forEach(function (p) { group.appendChild(buildRow(p, onChange)); });
      host.appendChild(group);
    });

    var retired = (state.products || []).filter(function (p) { return p.retired; });
    if (retired.length) {
      var rg = h("div", "setup-group");
      rg.appendChild(groupHead("已停采", "留着作记录，勾不上也不采"));
      retired.forEach(function (p) { rg.appendChild(buildRow(p, onChange)); });
      host.appendChild(rg);
    }

    if (state.custom && state.custom.length) {
      var cg = h("div", "setup-group");
      cg.appendChild(groupHead("手写条目", "不在目录里，保存时原样保留"));
      var wrap = h("div", "setup-custom");
      state.custom.forEach(function (c) {
        var line = h("div", "setup-custom-row");
        line.appendChild(h("code", null, c.id));
        line.appendChild(h("span", null, c.name + " · " + channelText(c.channels)));
        wrap.appendChild(line);
      });
      cg.appendChild(wrap);
      host.appendChild(cg);
    }
  }

  function renderDeps(host) {
    var deps = state.deps || [];
    var missing = deps.filter(function (d) { return !d.path; });
    var meta = h("div", "setup-meta");
    // 只有一个依赖时不画灯，一条说明就够；多了才并排看灯。
    if (deps.length > 1) {
      deps.forEach(function (dep) {
        var item = h("span", "setup-dep");
        item.setAttribute("data-ok", dep.path ? "1" : "0");
        item.appendChild(h("i"));
        item.appendChild(document.createTextNode(DEP_LABEL[dep.key] || dep.key));
        item.title = dep.path || "未找到";
        meta.appendChild(item);
      });
    }
    meta.appendChild(h("span", "setup-meta-note", missing.length
      ? "没找到浏览器，网页这一路采不到数"
      : "浏览器已就绪"));
    host.appendChild(meta);

    if (!missing.length) return;

    // 缺哪个就把装法写出来。三个依赖都是公开项目，但没人愿意为了找一条
    // 安装命令去翻文档，所以直接放在缺项下面，装上就自动识别，不用重启。
    var box = h("div", "setup-deps-help");
    missing.forEach(function (dep) {
      var info = DEP_HELP[dep.key] || {};
      var row = h("div", "setup-deps-row");
      var head = h("div", "setup-deps-name");
      head.appendChild(h("b", null, DEP_LABEL[dep.key] || dep.key));
      head.appendChild(h("span", null, info.affect || "对应通道采不到数"));
      row.appendChild(head);
      if (info.how) row.appendChild(h("div", "setup-deps-how", info.how));
      if (info.cmd) {
        var code = h("code", "setup-deps-cmd", info.cmd);
        code.title = "点一下复制";
        code.addEventListener("click", function () {
          try {
            navigator.clipboard.writeText(info.cmd);
            if (window.mmToast) window.mmToast("已复制安装命令");
          } catch (err) { /* 剪贴板不可用就手动选中 */ }
        });
        row.appendChild(code);
      }
      if (info.url) {
        var a = h("a", "setup-deps-link", info.url);
        a.href = info.url;
        a.target = "_blank";
        a.rel = "noopener";
        row.appendChild(a);
      }
      box.appendChild(row);
    });
    host.appendChild(box);
  }

  // 设置页：勾选 + 保存。取消勾选即从清单移除，和命令行向导的「只加不减」不同。
  function mountPicker(host) {
    host.textContent = "";
    renderDeps(host);

    var list = h("div", "setup-list");
    host.appendChild(list);

    var foot = h("div", "setup-foot");
    host.appendChild(foot);

    function renderFoot() {
      foot.textContent = "";
      var count = h("div", "setup-count");
      count.appendChild(document.createTextNode("已选 "));
      count.appendChild(h("b", null, String(selected.size)));
      count.appendChild(document.createTextNode(" 个"));
      var note = h("span", null, dirty ? "有改动，未保存" : "保存只写清单，不触发采集");
      if (dirty) note.style.color = "var(--amber)";
      count.appendChild(note);
      foot.appendChild(count);

      var actions = h("div", "setup-actions");
      var save = h("button", "btn setup-save");
      save.type = "button";
      var nothing = selected.size === 0 && configuredProducts().length === 0;
      if (saving) {
        save.disabled = true;
        var wrap = h("span", "setup-saving");
        wrap.appendChild(h("span", "setup-spin"));
        wrap.appendChild(document.createTextNode("保存中"));
        save.appendChild(wrap);
      } else if (nothing) {
        save.disabled = true;
        save.textContent = "保存接入";
      } else if (selected.size === 0) {
        save.textContent = zeroArmed ? "再点一次：清空清单" : "清空清单";
      } else {
        save.textContent = dirty ? "保存接入" : "已是最新";
        save.disabled = !dirty;
      }
      save.addEventListener("click", onSave);
      actions.appendChild(save);
      foot.appendChild(actions);
    }

    function rerender() {
      list.textContent = "";
      renderGroups(list, rerender);
      renderFoot();
    }

    function onSave() {
      if (saving) return;
      if (selected.size === 0 && configuredProducts().length === 0) return;
      if (selected.size === 0 && !zeroArmed) { zeroArmed = true; renderFoot(); return; }
      saving = true;
      renderFoot();
      post("/api/setup", { products: Array.from(selected), mode: "replace" })
        .then(function (data) {
          state = data;
          syncSelected();
          dirty = false;
          zeroArmed = false;
          saving = false;
          setSidebarCount(data.configured_count);
          rerender();
          var note = foot.querySelector(".setup-count span");
          if (note) {
            note.textContent = (data.saved && data.saved.selected.length)
              ? "已写入 accounts.json" + (data.backup ? "（备份 " + data.backup + "）" : "")
              : "清单已清空";
            note.style.color = "var(--green)";
          }
        })
        .catch(function (err) {
          saving = false;
          renderFoot();
          var note = foot.querySelector(".setup-count span");
          if (note) { note.textContent = err.message || "保存失败"; note.style.color = "var(--red)"; }
        });
    }

    rerender();
  }

  function mountSettingsPage() {
    var host = document.getElementById("setup-page");
    if (!host) return;
    load(true)
      .then(function () {
        mountPicker(host);
        // 账本缺文件/缺条目时，设置页也要能补——导引只有第一次会走，
        // 换机器、加了新产品之后，人更可能回到设置页。
        var ledgerHost = document.getElementById("ledger-state");
        if (ledgerHost) {
          ledgerHost.textContent = "";
          renderLedgerFix(ledgerHost);
        }
        setSidebarCount(state.configured_count);
      })
      .catch(function (err) {
        host.textContent = "";
        var box = h("div", "setup-banner");
        box.textContent = err.message || "读取产品目录失败";
        host.appendChild(box);
      });
  }

  // ---------------------------------------------------------------- 导引
  // 五步：名字 → 账本 → 产品 → 登录试读 → 跑一轮。步骤状态不存盘，
  // 每次进页面按当前事实重算——「上次做到第几步」会在换了机器后变成谎话。
  //
  // 「名字」必须排第一：账本要记「这是谁的库」，界面要显示「谁在看」，
  // 两处都靠它。留空就用占位的「用户」，但那样归属那一行等于没写。
  var STEPS = [
    { key: "who", title: "先写下你的名字", lead: "只存在本机配置里，不上传、不联网。账本靠它认主人。" },
    { key: "ledger", title: "建你自己的账本", lead: "一个目录就是你的数据库：跟代码分开，余额只从这个目录来。" },
    { key: "products", title: "挑要采的产品", lead: "先接 2–3 个能读到数的，比一次全接更容易排错。" },
    { key: "login", title: "逐个登录并试读", lead: "登录状态归浏览器/CLI 管，我们只负责打开页面并如实报告读到什么。" },
    { key: "run", title: "跑一轮，然后交给定时任务", lead: "清单只是「要采什么」，账本要跑一次才会更新。" },
  ];

  var guide = { step: 0 };

  function stepIndex(key) {
    for (var i = 0; i < STEPS.length; i += 1) if (STEPS[i].key === key) return i;
    return 0;
  }

  function stepDone(i) {
    if (!state) return false;
    var key = STEPS[i] && STEPS[i].key;
    if (key === "who") return !!(state.identity && state.identity.named);
    if (key === "ledger") return !!(state.data_source && state.data_source.ok && state.data_source.source !== "repo");
    if (key === "products") return configuredProducts().length > 0;
    if (key === "login") return configuredProducts().some(function (p) {
      var r = probe[p.id];
      return r && r.phase === "ok";
    });
    return false;
  }

  function currentStep() {
    // 首次进来直接落在第一个没做完的步骤；已经配好的人打开导引，落在试读那一步最有用。
    var i = 0;
    while (i < STEPS.length && stepDone(i)) i += 1;
    return Math.min(i, STEPS.length - 1);
  }

  function guideShell(root) {
    root.textContent = "";
    var rail = h("div", "guide-rail");
    root.appendChild(rail);
    // 手机上胶囊要横向拖才看得全，用一行进度字替掉（rail 在窄屏是 display:none）。
    var prog = h("div", "guide-progress");
    root.appendChild(prog);
    var body = h("div", "guide-body");
    root.appendChild(body);

    function paint() {
      rail.textContent = "";
      prog.textContent = "";
      prog.appendChild(h("b", null, "第 " + (guide.step + 1) + " 步 / " + STEPS.length));
      prog.appendChild(h("span", null, STEPS[guide.step].title));
      STEPS.forEach(function (s, i) {
        var item = h("button", "guide-pill");
        item.type = "button";
        var done = stepDone(i);
        item.setAttribute("data-state", i === guide.step ? "active" : (done ? "done" : "todo"));
        var num = h("span", "gp-num", done && i !== guide.step ? "✓" : String(i + 1));
        item.appendChild(num);
        item.appendChild(h("span", "gp-title", s.title));
        item.addEventListener("click", function () { guide.step = i; paint(); });
        rail.appendChild(item);
      });
      body.textContent = "";
      var head = h("div", "guide-head");
      head.appendChild(h("h2", null, STEPS[guide.step].title));
      head.appendChild(h("p", null, STEPS[guide.step].lead));
      body.appendChild(head);
      ({ who: stepWho, ledger: stepLedger, products: stepProducts, login: stepLogin, run: stepRun })[STEPS[guide.step].key](body, paint);
    }
    paint();
  }

  // ------------------------------------------------------- 账本补全（导引/设置共用）
  // 新人拿到的是一台空机器：目录里什么都没有，页面只会说「读不到账本」。
  // 这里能一键把结构补上——但只补结构，不搬示例数据：示例账本里是别人的余额，
  // 拷过来等于让人对着假数字做决定，对一个账本项目来说是最坏的开局。
  function ledgerPlan() {
    var files = state.ledger_files || [];
    var missing = files.filter(function (f) { return !f.present; });
    var have = typeof state.ledger_items === "number" ? state.ledger_items : 0;
    var want = state.ledger_expected || 0;
    return { files: files, missing: missing, have: have, want: want, short: Math.max(0, want - have) };
  }

  function renderLedgerFix(host) {
    var plan = ledgerPlan();
    if (!plan.missing.length && !plan.short) return false;

    var box = h("div", "guide-block guide-files");
    var title = plan.missing.length
      ? "这个目录里还缺 " + plan.missing.length + " 个文件"
      : "账本里还缺 " + plan.short + " 个账户";
    box.appendChild(h("b", null, title));
    var chips = h("div", "gf-row");
    plan.files.forEach(function (f) {
      var line = h("span", "gf");
      line.setAttribute("data-ok", f.present ? "1" : "0");
      line.appendChild(h("i"));
      line.appendChild(h("code", null, f.name));
      chips.appendChild(line);
    });
    box.appendChild(chips);

    var row = h("div", "guide-fix-row");
    var btn = h("button", "btn", plan.missing.length ? "生成账本骨架" : "补齐账户条目");
    btn.type = "button";
    btn.addEventListener("click", function () {
      btn.disabled = true;
      var label = btn.textContent;
      btn.textContent = "生成中";
      post("/api/setup/ledger", {})
        .then(function (res) {
          var led = (res && res.ledger) || {};
          var made = (led.created || []).length;
          var added = led.items_added || 0;
          var msg = made
            ? "写了 " + made + " 个文件" + (added ? "，登记 " + added + " 个账户" : "")
            : "账本已经是完整的，没有改动";
          if (typeof window.mmToast === "function") window.mmToast(msg);
          // 整个壳子都跟着「账本有没有」变，手工重画容易留一半旧状态，直接重载。
          window.setTimeout(function () { window.location.reload(); }, 700);
        })
        .catch(function (err) {
          btn.disabled = false;
          btn.textContent = label;
          var note = h("p", "tiny");
          note.style.color = "var(--red)";
          note.textContent = err.message || "生成失败";
          row.appendChild(note);
        });
    });
    row.appendChild(btn);
    row.appendChild(h("span", "tiny", plan.missing.length
      ? "只写空结构，不写任何余额：数字要等第一轮采集。"
      : "清单里 " + plan.want + " 个产品、账本里 " + plan.have + " 个；补上的先记「未核验」。"));
    box.appendChild(row);
    host.appendChild(box);
    return true;
  }

  function ownerText(src) {
    var o = (src && src.owner) || {};
    if (!o.user) return "";
    var who = (o.name && o.name !== o.user) ? o.name + "（" + o.user + "）" : o.user;
    return o.host ? who + " · " + o.host : who;
  }

  // 第一步：你是谁。不预填任何人的名字——预填等于把作者的身份发给每个下载的人。
  function stepWho(body, paint) {
    var who = state.identity || {};
    var named = !!who.named;
    var box = h("div", "guide-block guide-who");

    var card = h("div", "who-card");
    var av = h("span", "who-avatar", named ? (who.avatar_initial || "用") : "你");
    card.appendChild(av);

    var field = h("div", "who-field");
    var label = h("label", "who-label", "别人怎么称呼你");
    label.setAttribute("for", "guide-name");
    field.appendChild(label);
    var input = h("input");
    input.type = "text";
    input.id = "guide-name";
    input.maxLength = 40;
    input.autocomplete = "nickname";
    input.spellcheck = false;
    input.placeholder = "比如 阿岚、老王、Lily";
    input.value = named ? (who.display_name || "") : "";
    field.appendChild(input);
    field.appendChild(h("p", "tiny", "用在侧栏头像、账本的归属那一行。想改随时能在设置页改。"));
    card.appendChild(field);
    box.appendChild(card);

    function initialOf(text) {
      var t = String(text || "").trim();
      if (!t) return "你";
      var ch = t.slice(0, 1);
      return /^[A-Za-z]$/.test(ch) ? ch.toUpperCase() : ch;
    }
    function sync() {
      av.textContent = initialOf(input.value);
      var same = named && input.value.trim() === (who.display_name || "");
      save.disabled = !input.value.trim() || same;
      save.textContent = same ? "已保存，下一步" : (named ? "保存新名字" : "保存，下一步");
    }

    var row = h("div", "guide-next");
    var save = h("button", "btn", named ? "保存新名字" : "保存，下一步");
    save.type = "button";
    save.addEventListener("click", function () {
      var name = input.value.trim();
      if (!name) { input.focus(); return; }
      // 名字没变就是「下一步」：别为了走一步写一次配置。
      if (named && name === (who.display_name || "")) { guide.step = stepIndex("ledger"); paint(); return; }
      save.disabled = true;
      save.textContent = "保存中";
      post("/api/settings", { display_name: name, avatar_initial: "" })
        .then(function (data) {
          if (typeof window.mmApplyIdentity === "function") window.mmApplyIdentity(data);
          if (typeof window.mmToast === "function") window.mmToast("记住了：" + name);
          return load(true).then(function () {
            guide.step = stepIndex("ledger");
            paint();
          });
        })
        .catch(function (err) {
          save.disabled = false;
          sync();
          var note = h("p", "tiny");
          note.style.color = "var(--red)";
          note.textContent = err.message || "保存失败";
          box.appendChild(note);
        });
    });
    row.appendChild(save);
    box.appendChild(row);
    box.appendChild(h("p", "tiny", "只写进本机 ~/.config/tokenbook/config.json（权限 600）。没有账号体系，也不会上传到任何服务器。"));

    input.addEventListener("input", sync);
    sync();
    body.appendChild(box);
    setTimeout(function () { try { input.focus(); } catch (e) {} }, 30);
  }

  function stepLedger(body, paint) {
    var src = state.data_source || {};
    var mine = !!(src.ok && src.source !== "repo");
    var typed = (src.dir && src.source !== "repo") ? (src.display_dir || src.dir) : "";
    var suggested = state.suggested_dir || "~/Documents/tokenbook-ledger";
    var files = state.ledger_files || [];
    var have = files.filter(function (f) { return f.present; }).length;
    var accounts = typeof state.ledger_items === "number" ? state.ledger_items : 0;

    var box = h("div", "guide-block guide-ledger");
    var flag = h("p", "guide-flag");
    flag.setAttribute("data-tone", mine ? "ok" : "warn");
    flag.textContent = mine
      ? "你的账本：" + typed
      : (src.source === "repo"
        ? "现在读的是仓库里的示例账本——数字都是演示，不是你的。"
        : (src.reason || "账本位置未知"));
    box.appendChild(flag);

    if (mine) {
      var facts = [];
      facts.push(ownerText(src) ? "归属 " + ownerText(src) : "归属未登记");
      facts.push("文件 " + have + "/" + files.length);
      facts.push("账户 " + accounts + " 条");
      box.appendChild(h("p", "guide-owner", facts.join(" · ")));
    }

    var row = h("div", "set-input-row");
    var input = h("input");
    input.type = "text";
    input.id = "guide-dir";
    input.spellcheck = false;
    input.value = mine ? typed : suggested;
    input.placeholder = suggested;
    row.appendChild(input);

    var save = h("button", "btn", mine ? "换到别的目录" : "在这里建我的账本");
    save.type = "button";
    var label = save.textContent;
    // 输入框里还是当前目录时，这个按钮点了也只会重跑一次同样的初始化。
    function syncBtn() {
      if (save.dataset.busy === "1") return;
      var same = mine && input.value.trim() === typed;
      save.disabled = same;
      save.textContent = same ? "就是这个目录" : label;
    }
    input.addEventListener("input", syncBtn);
    syncBtn();
    save.addEventListener("click", function () {
      var dir = input.value.trim();
      if (!dir) { input.focus(); return; }
      save.dataset.busy = "1";
      save.disabled = true;
      save.textContent = "正在建…";
      post("/api/setup/ledger", { data_dir: dir })
        .then(function (res) {
          var led = (res && res.ledger) || {};
          var made = (led.created || []).length;
          if (typeof window.mmToast === "function") {
            window.mmToast(made
              ? "账本已建好：" + ((res.data_source && res.data_source.display_dir) || res.data_dir || dir) + "（" + made + " 个文件）"
              : "已连到这份账本：" + ((res.data_source && res.data_source.display_dir) || res.data_dir || dir));
          }
          load(true).then(function () {
            guide.step = stepIndex("products");
            paint();
          });
        })
        .catch(function (err) {
          save.dataset.busy = "0";
          save.disabled = false;
          save.textContent = label;
          flag.setAttribute("data-tone", "bad");
          flag.textContent = err.message || "建库失败";
        });
    });
    row.appendChild(save);
    box.appendChild(row);

    box.appendChild(h("p", "tiny", mine
      ? "换目录只改指向：旧账本原样留在原处，不搬、不删。"
      : "会在这个目录写下 6 个空文件和一句归属标记；余额一律「未核验」，等第一轮采集才填数字。"));
    body.appendChild(box);

    // 目录指对了、文件不全时，页面只会说「读不到账本」——不说缺哪个。
    // 逐项列出来，比让新人对着一片空白猜要好。
    renderLedgerFix(body);

    var next = h("div", "guide-next");
    var skip = h("button", "btn btn-ghost", "已经配好了，下一步");
    skip.type = "button";
    skip.addEventListener("click", function () { guide.step = stepIndex("products"); paint(); });
    next.appendChild(skip);
    body.appendChild(next);
  }

  function stepProducts(body, paint) {
    var box = h("div", "guide-block");
    var quick = h("div", "guide-quick");
    var all = h("button", "btn btn-ghost", "全选有依赖的");
    all.type = "button";
    all.addEventListener("click", function () {
      (state.products || []).forEach(function (p) {
        if (!p.retired && p.ready && !p.placeholder) selected.add(p.id);
      });
      dirty = true;
      rerenderAll();
    });
    var none = h("button", "btn btn-ghost", "清空");
    none.type = "button";
    none.addEventListener("click", function () { selected.clear(); dirty = true; rerenderAll(); });
    quick.appendChild(all);
    quick.appendChild(none);
    box.appendChild(quick);
    body.appendChild(box);

    var list = h("div", "setup-list");
    body.appendChild(list);
    var foot = h("div", "setup-foot guide-foot");
    body.appendChild(foot);

    function rerenderAll() {
      list.textContent = "";
      renderGroups(list, rerenderAll);
      paintFoot();
    }

    function paintFoot() {
      foot.textContent = "";
      var count = h("div", "setup-count");
      count.appendChild(document.createTextNode("已选 "));
      count.appendChild(h("b", null, String(selected.size)));
      count.appendChild(document.createTextNode(" 个"));
      if (dirty) {
        var n = h("span", null, "有改动");
        n.style.color = "var(--amber)";
        count.appendChild(n);
      }
      foot.appendChild(count);

      var actions = h("div", "setup-actions");
      var btn = h("button", "btn", selected.size ? "保存并继续" : "先选一个");
      btn.type = "button";
      btn.disabled = !selected.size || !dirty;
      if (!selected.size) btn.disabled = true;
      else if (!dirty) { btn.textContent = "已保存，下一步"; btn.disabled = false; }
      btn.addEventListener("click", function () {
        if (!dirty) { guide.step = stepIndex("login"); paint(); return; }
        btn.disabled = true;
        btn.textContent = "保存中";
        post("/api/setup", { products: Array.from(selected), mode: "replace" })
          .then(function (data) {
            state = data;
            syncSelected();
            dirty = false;
            setSidebarCount(data.configured_count);
            guide.step = stepIndex("login");
            paint();
          })
          .catch(function (err) {
            btn.disabled = false;
            btn.textContent = "重试";
            var note = foot.querySelector(".setup-count span");
            if (note) { note.textContent = err.message || "保存失败"; note.style.color = "var(--red)"; }
          });
      });
      actions.appendChild(btn);
      foot.appendChild(actions);
    }

    rerenderAll();
  }

  function probeLabel(r) {
    if (!r) return { tone: "todo", text: "未试读" };
    if (r.phase === "running") return { tone: "busy", text: "正在读…" };
    if (r.phase === "ok") return { tone: "ok", text: r.text };
    if (r.phase === "login") return { tone: "warn", text: "需要登录" };
    if (r.phase === "fail") return { tone: "warn", text: r.text || "没读到" };
    return { tone: "todo", text: "未试读" };
  }

  function applyProbe(id, r) {
    r = r || {};
    if (r.needs_login) {
      probe[id] = { phase: "login", title: r.note || "" };
    } else if (r.status === "已核验" && r.value != null) {
      probe[id] = { phase: "ok", text: "读到 " + fmtNum(r.value) + (r.unit ? " " + r.unit : ""), title: r.note || "" };
    } else {
      probe[id] = { phase: "fail", text: r.note ? String(r.note).slice(0, 18) : "未核验", title: r.note || "" };
    }
  }

  function runProbe(id, done) {
    probe[id] = { phase: "running" };
    if (typeof done === "function") done();
    post("/api/setup/probe", { products: [id] })
      .then(function (data) { applyProbe(id, (data.results || [])[0]); })
      .catch(function (err) { probe[id] = { phase: "fail", text: "试读失败", title: err.message || "" }; })
      .then(function () { if (typeof done === "function") done(); });
  }

  // 一次请求里塞 22 个产品，服务端要连开 22 个页面、跑好几分钟，中途什么都看不到；
  // 一个产品一个请求又会让采集器排队抢锁。四只一拨：看得见进度，也不会把机器跑满。
  var PROBE_BATCH = 4;

  function runBatch(ids, onProgress) {
    var queue = ids.slice();
    return new Promise(function (resolve) {
      (function next() {
        if (!queue.length) { resolve(); return; }
        var chunk = queue.splice(0, PROBE_BATCH);
        chunk.forEach(function (id) { probe[id] = { phase: "running" }; });
        onProgress();
        post("/api/setup/probe", { products: chunk })
          .then(function (data) {
            var byId = {};
            (data.results || []).forEach(function (r) { byId[r.id] = r; });
            chunk.forEach(function (id) { applyProbe(id, byId[id]); });
          })
          .catch(function (err) {
            chunk.forEach(function (id) {
              probe[id] = { phase: "fail", text: "试读失败", title: err.message || "" };
            });
          })
          .then(function () { onProgress(); next(); });
      })();
    });
  }

  // 需要处理的排前面：要登录 → 没读到 → 正在读 → 没试过 → 已读到。
  // 已读到的通常占多数，压在下面不挡路。
  var PROBE_ORDER = { login: 0, fail: 1, busy: 2, todo: 3, ok: 4 };

  function probeRank(id) {
    var r = probe[id];
    var phase = !r ? "todo" : (r.phase === "running" ? "busy" : r.phase);
    return PROBE_ORDER[phase] == null ? 3 : PROBE_ORDER[phase];
  }

  function stepLogin(body, paint) {
    var all = configuredProducts();
    var list = all.slice().sort(function (a, b) {
      var d = probeRank(a.id) - probeRank(b.id);
      return d !== 0 ? d : all.indexOf(a) - all.indexOf(b);
    });
    var tally = { ok: 0, login: 0, fail: 0, todo: 0, busy: 0 };
    all.forEach(function (p) {
      var r = probe[p.id];
      var phase = !r ? "todo" : (r.phase === "running" ? "busy" : r.phase);
      tally[phase] = (tally[phase] || 0) + 1;
    });

    var box = h("div", "guide-block");
    var head = h("div", "guide-quick");
    var loginAll = h("button", "btn btn-ghost", "打开全部登录页");
    loginAll.type = "button";
    loginAll.disabled = !list.length;
    loginAll.addEventListener("click", function () { openLogins(all.map(function (p) { return p.id; }), paint); });
    var pending = all.length - tally.ok;
    var probeAll = h("button", "btn", busy ? "正在试读…" : (pending ? "试读全部 " + pending + " 个" : "再全部试读一遍"));
    probeAll.type = "button";
    probeAll.disabled = busy || !list.length;
    probeAll.addEventListener("click", function () {
      if (busy) return;
      busy = true;
      paint();
      runBatch(all.map(function (p) { return p.id; }), function () {
        if (busy) paint();
      }).then(function () {
        busy = false;
        if (typeof window.mmToast === "function") {
          var need = all.filter(function (p) { var r = probe[p.id]; return r && r.phase === "login"; });
          window.mmToast(need.length
            ? "试读完了。" + need.length + " 个需要登录，先去登，再点试读。"
            : "试读完了，结果在下面。");
        }
        paint();
      });
    });
    head.appendChild(loginAll);
    head.appendChild(probeAll);
    box.appendChild(head);

    // 一行摘要：不用逐行数就知道还剩几个要动。
    var sum = h("div", "guide-tally");
    [["ok", "读到数", tally.ok], ["login", "需要登录", tally.login],
     ["fail", "没读到", tally.fail], ["todo", "未试读", tally.todo]].forEach(function (it) {
      if (!it[2]) return;
      var chip = h("span", "gt-chip", it[1] + " " + it[2]);
      chip.setAttribute("data-tone", it[0]);
      sum.appendChild(chip);
    });
    if (tally.busy) {
      var spinChip = h("span", "gt-chip", "正在读 " + tally.busy);
      spinChip.setAttribute("data-tone", "busy");
      sum.appendChild(spinChip);
    }
    box.appendChild(sum);
    body.appendChild(box);

    if (!list.length) {
      var empty = h("p", "tiny", "还没有保存任何产品。回上一步先勾几个。");
      body.appendChild(empty);
      return;
    }

    var table = h("div", "guide-rows");
    list.forEach(function (p) {
      var row = h("div", "guide-row");
      var main = h("div", "guide-row-main");
      var name = h("b", null, p.name);
      main.appendChild(name);
      var meta = [];
      if (KIND_LABEL[p.kind]) meta.push(KIND_LABEL[p.kind] + " · " + (p.unit || "—"));
      meta.push(channelText(p.channels));
      if (p.binary) meta.push("命令 " + p.binary);
      main.appendChild(h("span", "guide-row-sub", meta.join(" · ")));
      row.appendChild(main);

      var r = probeLabel(probe[p.id]);
      var tag = h("span", "setup-tag", r.text);
      tag.setAttribute("data-tone", r.tone);
      if (probe[p.id] && probe[p.id].title) tag.title = probe[p.id].title;
      row.appendChild(tag);

      var acts = h("div", "guide-row-acts");
      // 「打开登录页」只给真的有网页登录页的产品。账单页 / 订阅页不是登录页，
      // 给 Antigravity 挂个 Google One 订阅页说「去这儿登录」，等于指错地方。
      var hasWebLogin = p.channels.indexOf("web") !== -1;
      var hasApp = p.channels.indexOf("desktop") !== -1;
      if (hasWebLogin || hasApp) {
        var open = h("button", "btn btn-ghost btn-sm", hasWebLogin ? "打开登录页" : "打开 App");
        open.type = "button";
        open.addEventListener("click", function () { openLogins([p.id], paint); });
        acts.appendChild(open);
      } else if (p.binary) {
        var cmd = h("code", "guide-cmd", p.binary + " login");
        cmd.title = "在这个 CLI 里登录一次，之后采集会静默读取";
        acts.appendChild(cmd);
        acts.appendChild(copyButton(p.binary + " login", "复制登录命令"));
      }
      var test = h("button", "btn btn-ghost btn-sm", "试读");
      test.type = "button";
      test.disabled = probe[p.id] && probe[p.id].phase === "running";
      test.addEventListener("click", function () { runProbe(p.id, function () { paint(); }); });
      acts.appendChild(test);
      row.appendChild(acts);
      table.appendChild(row);
    });
    body.appendChild(table);

    var tip = h("p", "tiny");
    tip.textContent = "试读只跑规则、不调模型；读到的是账本里这一次的结果。「需要登录」就去点打开登录页，登完再点试读。";
    body.appendChild(tip);

    var next = h("div", "guide-next");
    var go = h("button", "btn btn-ghost", "跳过，直接跑一轮");
    go.type = "button";
    go.addEventListener("click", function () { guide.step = stepIndex("run"); paint(); });
    next.appendChild(go);
    body.appendChild(next);
  }

  function openLogins(ids, paint) {
    if (!ids.length) return;
    post("/api/setup/login", { products: ids })
      .then(function (data) {
        var msg = "已把 " + (data.opened || []).length + " 个页面打开并交给 EgoLite";
        if (data.cli && data.cli.length) msg += "；命令行要先跑一次 " + data.cli.join("、") + " login";
        if (typeof window.mmToast === "function") window.mmToast(msg);
        if (paint) paint();
      })
      .catch(function (err) {
        if (typeof window.mmToast === "function") window.mmToast(err.message || "打开登录页失败");
      });
  }

  function stepRun(body, paint) {
    var ids = configuredProducts().map(function (p) { return p.id; });
    var box = h("div", "guide-block");
    // 拆成两行：一行十三四个产品名，挤在一行里后半截就被按钮吃掉，复制出来却是对的——
    // 看着断的地方和实际不一样，最容易让人以为自己抄错了。
    var cmdText = "python3 tools/collector/collect.py --no-shot \\\n  --only " + (ids.join(",") || "<id>");
    var bar = h("div", "setup-cmd");
    var code = h("code", null, cmdText);
    code.title = cmdText;
    bar.appendChild(code);
    bar.appendChild(copyButton(cmdText, "复制采集命令"));
    box.appendChild(bar);
    box.appendChild(h("p", "tiny", "第一轮留着模型兜底（去掉 --rules-only），读不到时日志会写原因；确认稳定后再加 --rules-only 省钱。"));
    body.appendChild(box);

    var box2 = h("div", "guide-block");
    box2.appendChild(h("b", null, "之后交给定时任务"));
    var bar2 = h("div", "setup-cmd");
    var cmd2 = "bash tools/collector/install_schedule.sh";
    var code2 = h("code", null, cmd2);
    bar2.appendChild(code2);
    bar2.appendChild(copyButton(cmd2, "复制安装命令"));
    box2.appendChild(bar2);
    box2.appendChild(h("p", "tiny", "装完每小时读网页与 CLI、每 6 小时读账单与订阅、每天 13:00 跑全量并清临时文件。"));
    body.appendChild(box2);

    var next = h("div", "guide-next");
    var done = h("button", "btn", "回到总账");
    done.type = "button";
    done.addEventListener("click", function () {
      try { localStorage.setItem("mm-guide-done", "1"); } catch (e) { /* 隐私模式：不记也不影响用 */ }
      location.hash = "#/overview";
    });
    var toSettings = h("button", "btn btn-ghost", "去设置页");
    toSettings.type = "button";
    toSettings.addEventListener("click", function () { location.hash = "#/settings"; });
    next.appendChild(done);
    next.appendChild(toSettings);
    body.appendChild(next);
  }

  function mountGuide() {
    var root = document.getElementById("guide-root");
    if (!root) return;
    load(true)
      .then(function () {
        // ?step=N 可以直接落到第 N 步：排查「他卡在哪一步」时，让对方把这个链接发过来就行。
        var _q = new URLSearchParams(location.search).get('step');
        guide.step = _q != null ? Math.min(STEPS.length - 1, Math.max(0, Number(_q) || 0)) : currentStep();
        guideShell(root);
        setSidebarCount(state.configured_count);
      })
      .catch(function (err) {
        root.textContent = "";
        var box = h("div", "setup-banner");
        box.textContent = err.message || "读取本机状态失败";
        root.appendChild(box);
      });
  }

  // ---------------------------------------------------------------- 启动
  function mount(skipPicker, skipGuide) {
    if (state) setSidebarCount(state.configured_count);
    if (!skipPicker && document.getElementById("setup-page")) mountSettingsPage();
    if (!skipGuide && document.getElementById("guide-root")) mountGuide();
  }

  document.addEventListener("mm:page", function (e) {
    var page = e.detail && e.detail.page;
    if (page === "settings") mount(false, true);
    else if (page === "welcome") mount(true, false);
  });

  function firstRun() {
    // 没配过任何产品、也没走过导引：直接把人放到导引里，不要让他对着示例账本猜。
    var pristine = !location.hash || location.hash === "#/overview" || location.hash === "#/";
    if (!pristine) return;
    load(false).then(function () {
      // 读的是仓库自带示例账本时不要拦：示例本身就是要给人看的东西。
      // 之前 clone 下来先撞一堵导引墙，README 里那张图和实际打开看到的不一样。
      var src = (state && state.data_source) || {};
      if (src.source === "repo") { setSidebarCount(0); return; }
      if ((state.configured_count || 0) > 0) { setSidebarCount(state.configured_count); return; }
      var done = false;
      try { done = localStorage.getItem("mm-guide-done") === "1"; } catch (e) { done = false; }
      if (done) { setSidebarCount(0); return; }
      location.hash = "#/welcome";
    }).catch(function () { /* 读不到就不拦人，页面照常显示 */ });
  }

  function boot() {
    load(false).then(function () { setSidebarCount(state.configured_count); }).catch(function () {});
    // ?setup=1 是旧链接的入口，转到设置页，别让老书签落到 404。
    if (new URLSearchParams(location.search).get("setup") === "1") {
      setTimeout(function () { location.hash = "#/settings"; }, 0);
      return;
    }
    setTimeout(firstRun, 300);
  }

  window.mmSetup = { open: function () { location.hash = "#/settings"; }, state: function () { return state; } };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
