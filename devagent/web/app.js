/* devagent local Web UI — no dependencies, no build step. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const nf = new Intl.NumberFormat("fa-IR");
  const faNum = (n) => nf.format(Number(n) || 0);
  const faDigits = (s) => String(s ?? "").replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
  const reduceMotion = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  const voice = {
    status: "idle", // idle|awaitingConsent|preparing|recording|transcribing|error
    worker: null,
    mic: null,
    timers: [],
    sessionSeq: 0,
    session: 0,
    baseText: "",
    committed: [],
    open: [],
    tail: [],
    modelReady: false,
    progress: 0,
    downloading: false,
    elapsed: 0,
    errorMessage: "",
    abortController: null,
  };

  const els = {
    sidebar: $("sidebar"),
    sidebarScrim: $("sidebarScrim"),
    toggleRightSidebarBtn: $("toggleRightSidebarBtn"),
    filesSidebar: $("filesSidebar"),
    leftTabFiles: $("leftTabFiles"),
    leftTabBackground: $("leftTabBackground"),
    filesTabBadge: $("filesTabBadge"),
    backgroundTabBadge: $("backgroundTabBadge"),
    leftPanelFiles: $("leftPanelFiles"),
    leftPanelBackground: $("leftPanelBackground"),
    versionText: $("versionText"),
    ctxTotal: $("ctxTotal"),
    ctxMax: $("ctxMax"),
    ctxPercent: $("ctxPercent"),
    ctxStatus: $("ctxStatus"),
    contextMeter: $("contextMeter"),
    meterFill: $("meterFill"),
    
    meterMarker: $("meterMarker"),
    ctxPrompt: $("ctxPrompt"),
    ctxCompletion: $("ctxCompletion"),
    ctxConversationTotal: $("ctxConversationTotal"),
    ctxConversationPrompt: $("ctxConversationPrompt"),
    ctxConversationCompletion: $("ctxConversationCompletion"),
    ctxMessages: $("ctxMessages"),
    ctxThreshold: $("ctxThreshold"),
    ctxBarFill: $("ctxBarFill"),
    ctxBarPercent: $("ctxBarPercent"),
    refreshContextBtn: $("refreshContextBtn"),
    compactBtn: $("compactBtn"),
    compactBtnLabel: $("compactBtnLabel"),
    newChatBtn: $("newChatBtn"),
    chatList: $("chatList"),
    topProjectName: $("topProjectName"),
    topModelName: $("topModelName"),
    connBadge: $("connBadge"),
    connText: $("connText"),
    settingsGearBtn: $("settingsGearBtn"),
    helpBtn: $("helpBtn"),
    themeBtn: $("themeBtn"),
    chat: $("chat"),
    chatInner: $("chatInner"),
    composer: $("composer"),
    promptInput: $("promptInput"),
    sendBtn: $("sendBtn"),
    stopBtn: $("stopBtn"),
    allowlistBar: $("allowlistBar"),
    composerStatus: $("composerStatus"),
    composerStatusText: $("composerStatusText"),
    attachBtn: $("attachBtn"),
    micBtn: $("micBtn"),
    voiceStatus: $("voiceStatus"),
    voiceConsentDialog: $("voiceConsentDialog"),
    closeVoiceConsentBtn: $("closeVoiceConsentBtn"),
    cancelVoiceConsentBtn: $("cancelVoiceConsentBtn"),
    confirmVoiceDownloadBtn: $("confirmVoiceDownloadBtn"),
    voiceDownloadProgressWrap: $("voiceDownloadProgressWrap"),
    voiceDownloadProgress: $("voiceDownloadProgress"),
    voiceDownloadPercent: $("voiceDownloadPercent"),
    voiceConsentError: $("voiceConsentError"),
    voiceModelStatus: $("voiceModelStatus"),
    deleteVoiceModelBtn: $("deleteVoiceModelBtn"),
    fileInput: $("fileInput"),
    attachmentList: $("attachmentList"),
    modeBtn: $("modeBtn"),
    modeLabel: $("modeLabel"),
    modeMenu: $("modeMenu"),
    modeCombo: $("modeCombo"),
    slashMenu: $("slashMenu"),
    footerProjectName: $("footerProjectName"),
    footerBranch: $("footerBranch"),
    footerCwd: $("footerCwd"),
    cwdBtn: $("cwdBtn"),
    cwdDialog: $("cwdDialog"),
    cwdForm: $("cwdForm"),
    cwdInput: $("cwdInput"),
    cwdCurrent: $("cwdCurrent"),
    cwdError: $("cwdError"),
    cwdBrowseBtn: $("cwdBrowseBtn"),
    dirBrowser: $("dirBrowser"),
    dirBrowserPath: $("dirBrowserPath"),
    dirList: $("dirList"),
    dirUpBtn: $("dirUpBtn"),
    dirSelectBtn: $("dirSelectBtn"),
    closeCwdBtn: $("closeCwdBtn"),
    cancelCwdBtn: $("cancelCwdBtn"),
    saveCwdBtn: $("saveCwdBtn"),
    toastRegion: $("toastRegion"),
    helpDialog: $("helpDialog"),
    closeHelpBtn: $("closeHelpBtn"),
    settingsDialog: $("settingsDialog"),
    closeSettingsBtn: $("closeSettingsBtn"),
    cancelSettingsBtn: $("cancelSettingsBtn"),
    providerList: $("providerList"),
    addProviderBtn: $("addProviderBtn"),
    providerEditor: $("providerEditor"),
    providerEditorTitle: $("providerEditorTitle"),
    providerName: $("providerName"),
    providerBaseUrl: $("providerBaseUrl"),
    providerModel: $("providerModel"),
    providerApiKey: $("providerApiKey"),
    providerKeyStatus: $("providerKeyStatus"),
    clearProviderKeyWrap: $("clearProviderKeyWrap"),
    providerClearKey: $("providerClearKey"),
    providerMakeActive: $("providerMakeActive"),
    providerError: $("providerError"),
    cancelProviderEditBtn: $("cancelProviderEditBtn"),
    saveProviderBtn: $("saveProviderBtn"),
    generalSettingsForm: $("generalSettingsForm"),
    maxParallelSubagents: $("maxParallelSubagents"),
    generalSettingsError: $("generalSettingsError"),
    saveGeneralSettingsBtn: $("saveGeneralSettingsBtn"),
    checkpointList: $("checkpointList"),
    backgroundList: $("backgroundList"),
    refreshBackgroundBtn: $("refreshBackgroundBtn"),
    bgRunningCount: $("bgRunningCount"),
    refreshCheckpointsBtn: $("refreshCheckpointsBtn"),
    rollbackDialog: $("rollbackDialog"),
    rollbackLabel: $("rollbackLabel"),
    rollbackFiles: $("rollbackFiles"),
    closeRollbackBtn: $("closeRollbackBtn"),
    cancelRollbackBtn: $("cancelRollbackBtn"),
    confirmRollbackBtn: $("confirmRollbackBtn"),
    changesDialog: $("changesDialog"),
    changesLabel: $("changesLabel"),
    changesList: $("changesList"),
    closeChangesBtn: $("closeChangesBtn"),

    ruleList: $("ruleList"),
    addRuleBtn: $("addRuleBtn"),
    preHookList: $("preHookList"),
    addPreHookBtn: $("addPreHookBtn"),
    postHookList: $("postHookList"),
    addPostHookBtn: $("addPostHookBtn"),
    mcpList: $("mcpList"),
    addMcpBtn: $("addMcpBtn"),
    memorySources: $("memorySources"),
    memoryNoteList: $("memoryNoteList"),
    addMemoryNoteBtn: $("addMemoryNoteBtn"),
    saveMemoryBtn: $("saveMemoryBtn"),
    memoryError: $("memoryError"),
    promptTemplatesBtn: $("promptTemplatesBtn"),
    promptPickerDialog: $("promptPickerDialog"),
    closePromptPickerBtn: $("closePromptPickerBtn"),
    promptPickerList: $("promptPickerList"),
    promptFillForm: $("promptFillForm"),
    promptFillTitle: $("promptFillTitle"),
    promptFillFields: $("promptFillFields"),
    promptFillError: $("promptFillError"),
    backPromptPickerBtn: $("backPromptPickerBtn"),
    customPromptList: $("customPromptList"),
    addPromptTemplateBtn: $("addPromptTemplateBtn"),
    savePromptTemplatesBtn: $("savePromptTemplatesBtn"),
    promptTemplatesError: $("promptTemplatesError"),
    skillList: $("skillList"),
    addSkillBtn: $("addSkillBtn"),
    skillsError: $("skillsError"),

  };

  const state = {
    connected: false,
    booted: false,
    busy: false,
    submitting: false,
    compacting: false,
    chatActionBusy: false,
    settingsSaving: false,
    projectSettingsSaving: false,
    checkpointBusy: false,
    checkpoints: [],
    backgroundProcesses: [],
    bgOpenOutputs: {},
    backgroundLoaded: false,
    knownRunningBackgroundIds: new Set(),
    seenCheckpointIds: null,
    freshCheckpointIds: new Set(),
    unseenCheckpointCount: 0,
    modeBusy: false,
    cwdSaving: false,
    noKeyToastShown: false,
    version: "",
    project: { name: "devagent", cwd: "", branch: "", memory_loaded: false, prefetch: true, prefetch_files: 40 },
    mode: "build",
    model: { name: "", base_url: "" },
    settings: { base_url: "", model: "", has_api_key: false, api_key_hint: "", providers: [], active_provider_id: null, max_parallel_subagents: 4 },
    editingProviderId: null,
    chats: [],
    activeChatId: null,
    allowlist: [],
    attachments: [],
    timeline: [],
    pendingPermission: null,
    context: { total: null, prompt_tokens: null, completion_tokens: null, messages: 0, window: 128000, compact_at: 100000 },
  };

  const AGENT_MODES = [
    { id: "build", label: "سازنده", desc: "کار روی پروژه با اجازهٔ شما برای تغییرات" },
    { id: "plan", label: "برنامه‌ریز", desc: "بررسی پروژه و ارائهٔ نقشهٔ کار بدون ویرایش فایل" },
    { id: "review", label: "بازبینی", desc: "مرور کد و گزارش ریسک‌ها و پیشنهاد اصلاح" },
  ];

  const SLASH_COMMANDS = [
    { name: "/context", desc: "به‌روزرسانی نوار بودجهٔ توکن" },
    { name: "/compact", desc: "خلاصه‌کردن پیام‌های قدیمی و آزادکردن زمینه" },
    { name: "/new", desc: "شروع یک گفتگوی تازه" },
    { name: "/clear", desc: "پاک‌کردن گفتگوی فعال" },
    { name: "/settings", desc: "ارائه‌دهنده‌ها، قوانین مجوز، قلاب‌ها و سرورهای MCP" },
    { name: "/checkpoints", desc: "نمایش فایل‌های تغییرکردهٔ این گفتگو" },
    { name: "/bg", desc: "نمایش فرایندهای پس‌زمینه" },
    { name: "/prompts", desc: "قالب‌های آمادهٔ پرامپت" },
    { name: "/help", desc: "بازکردن راهنمای دستورها" },
    { name: "/exit", desc: "راهنمای بستن Web UI" },
  ];

  const MAX_ATTACHMENT_FILES = 5;
  const MAX_ATTACHMENT_CHARS = 200000;
  const MAX_ATTACHMENT_TOTAL = 400000;
  const MAX_IMAGES = 4;
  const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
  const MAX_IMAGE_TOTAL_BYTES = 10 * 1024 * 1024;
  const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];

  let typingEl = null;
  let slashItems = [];
  let slashIndex = 0;

  // ------------------------------------------------------------------
  // Small DOM helpers
  // ------------------------------------------------------------------

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const div = (className, text) => el("div", className, text);
  const span = (className, text) => el("span", className, text);

  function toast(message, tone = "info", duration = 3800, action = null) {
    const last = els.toastRegion.lastElementChild;
    if (last && !last.classList.contains("is-leaving")
        && last.dataset.message === message && last.dataset.tone === tone) {
      return;
    }
    const node = div("toast");
    node.dataset.message = message;
    node.dataset.tone = tone;
    node.appendChild(span("toast-message", message));
    if (action && action.label && typeof action.onClick === "function") {
      const actionBtn = el("button", "toast-action", action.label);
      actionBtn.type = "button";
      actionBtn.addEventListener("click", () => {
        action.onClick();
        node.remove();
      });
      node.appendChild(actionBtn);
    }
    node.setAttribute("role", tone === "error" ? "alert" : "status");
    els.toastRegion.appendChild(node);
    while (els.toastRegion.children.length > 3) {
      els.toastRegion.firstElementChild.remove();
    }
    window.setTimeout(() => {
      node.classList.add("is-leaving");
      window.setTimeout(() => node.remove(), 220);
    }, duration);
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) throw new Error("copy failed");
  }

  // ------------------------------------------------------------------
  // Theme
  // ------------------------------------------------------------------

  function initTheme() {
    let saved = null;
    try { saved = localStorage.getItem("devagent-theme"); } catch (_) { /* ignore */ }
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = saved || (prefersDark ? "dark" : "light");
  }

  function toggleTheme() {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("devagent-theme", next); } catch (_) { /* ignore */ }
  }

  // ------------------------------------------------------------------
  // Connection + SSE
  // ------------------------------------------------------------------

  function setConnection(status) {
    state.connected = status === "online";
    els.connBadge.dataset.state = status;
    els.connText.textContent = status === "online" ? "متصل" : status === "connecting" ? "در حال اتصال" : "قطع — تلاش مجدد";
    updateComposer();
  }

  function connect() {
    setConnection("connecting");
    const es = new EventSource("/api/events");
    es.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      if (!state.connected) setConnection("online");
      handleEvent(data);
    };
    es.onerror = () => {
      if (state.connected || els.connBadge.dataset.state !== "offline") {
        setConnection("offline");
      }
    };
  }

  function handleEvent(ev) {
    switch (ev.type) {
      case "snapshot":
        applySnapshot(ev);
        break;
      case "item":
        addTimelineItem(ev.item);
        break;
      case "item_update":
        patchItem(ev.id, ev.patch || {});
        renderTyping();
        break;
      case "permission_request":
        onPermissionRequest(ev.permission);
        break;
      case "permission_resolved":
        onPermissionResolved(ev);
        break;
      case "turn_start":
        state.busy = true;
        if (ev.title) touchActiveChat({ title: ev.title });
        updateComposer();
        renderTyping();
        break;
      case "text_delta":
        onTextDelta(ev.text || "");
        break;
      case "step":
        if (ev.step > 1) onStep(ev.step);
        break;
      case "turn_done":
        clearStreamEl();
        state.busy = false;
        if (ev.context) updateContext(ev.context);
        if (ev.allowlist) applyAllowlist(ev.allowlist);
        touchActiveChat();
        updateComposer();
        if (ev.checkpoints) setCheckpoints(ev.checkpoints, true);
        refreshBackground();
        renderTyping();
        break;
      case "turn_error":
        clearStreamEl();
        state.busy = false;
        if (ev.context) updateContext(ev.context);
        if (ev.checkpoints) setCheckpoints(ev.checkpoints, true);
        refreshBackground();
        touchActiveChat();
        updateComposer();
        renderTyping();
        if (ev.message) toast(ev.message, "error", 5000);
        break;
      case "context":
        if (ev.context) updateContext(ev.context);
        break;
      case "allowlist":
        applyAllowlist(ev.allowlist);
        break;
      case "chats":
        state.chats = Array.isArray(ev.chats) ? ev.chats : [];
        renderChatList();
        break;
      case "settings":
        applySettingsEvent(ev);
        break;
      case "project_settings":
        renderProjectSettings(ev);
        break;
      case "checkpoints":
        setCheckpoints(ev.checkpoints, true);
        break;
      case "mode":
        state.mode = ev.mode || "build";
        updateSidebar();
        renderModeMenu();
        updateComposer();
        break;
      default:
        break;
    }
  }

  function applySnapshot(snap) {
    state.booted = true;
    state.version = snap.version || state.version;
    const prevCwd = state.project && state.project.cwd;
    const nextProject = snap.project || state.project;
    if (prevCwd && nextProject.cwd && prevCwd !== nextProject.cwd) {
      state.attachments = [];
      renderAttachments();
    }
    state.project = nextProject;
    if (snap.mode) state.mode = snap.mode;
    state.model = snap.model || state.model;
    state.settings = snap.settings || state.settings;
    state.chats = Array.isArray(snap.chats) ? snap.chats : state.chats;
    state.activeChatId = snap.active_chat_id || state.activeChatId;
    state.allowlist = Array.isArray(snap.allowlist) ? snap.allowlist : [];
    setCheckpoints(snap.checkpoints, false);
    state.busy = !!snap.busy;
    state.timeline = Array.isArray(snap.timeline) ? snap.timeline : [];
    state.pendingPermission = snap.pending_permission || null;
    state.context = snap.context || state.context;
    state.submitting = false;
    state.compacting = false;
    state.connected = true;
    els.connBadge.dataset.state = "online";
    els.connText.textContent = "متصل";
    if (state.settings.has_api_key) state.noKeyToastShown = true;
    renderAll();
    requestAnimationFrame(() => scrollToBottom(false));
    if (!state.settings.has_api_key && !state.noKeyToastShown) {
      state.noKeyToastShown = true;
      toast("کلید API ثبت نشده است؛ از دکمهٔ تنظیمات بالای صفحه آن را وارد کنید.", "warn", 6000);
    }
  }

  // ------------------------------------------------------------------
  // Sidebar
  // ------------------------------------------------------------------

  function updateSidebar() {
    const p = state.project || {};
    const m = state.model || {};
    if (state.version) els.versionText.textContent = faDigits(state.version);
    els.topProjectName.textContent = p.name || "devagent";
    els.topModelName.textContent = m.name || "—";

    if (els.footerProjectName) els.footerProjectName.textContent = p.name || "devagent";
    if (els.footerBranch) {
      const branch = p.branch || "";
      els.footerBranch.hidden = !branch;
      els.footerBranch.textContent = branch;
      els.footerBranch.title = branch ? `شاخهٔ گیت: ${branch}` : "";
    }
    if (els.footerCwd) {
      els.footerCwd.textContent = p.cwd || "—";
      els.footerCwd.title = p.cwd || "";
    }

    updateContext(state.context);
    updateAllowlist();
  }

  function updateContext(ctx) {
    if (!ctx) return;
    state.context = ctx;
    const windowSize = Number(ctx.window) || 128000;
    const known = ctx.total !== null && ctx.total !== undefined;
    const total = known ? Number(ctx.total) : null;
    const compactAt = Number(ctx.compact_at) || 0;
    const clamp = (v) => Math.max(0, Math.min(100, v));
    const pct = known ? (100 * total) / windowSize : null;

    // Exact provider numbers only: before the first call (or when the
    // provider reported no usage) show a dash, never an estimate.
    els.ctxTotal.textContent = known ? faNum(total) : "—";
    els.ctxMax.textContent = faNum(windowSize);
    els.ctxPercent.textContent = known ? `${faNum(Math.round(pct))}٪` : "—";
    if (els.meterFill) els.meterFill.style.width = `${known ? clamp(pct) : 0}%`;
    if (els.ctxBarFill) els.ctxBarFill.style.width = `${known ? clamp(pct) : 0}%`;
    if (els.ctxBarPercent) els.ctxBarPercent.textContent = known ? `${faNum(Math.round(pct))}٪` : "—";
    els.meterMarker.style.setProperty("inset-inline-start", `${clamp((100 * compactAt) / windowSize)}%`);
    if (els.ctxPrompt) els.ctxPrompt.textContent = ctx.prompt_tokens == null ? "—" : faNum(ctx.prompt_tokens);
    if (els.ctxCompletion) els.ctxCompletion.textContent = ctx.completion_tokens == null ? "—" : faNum(ctx.completion_tokens);
    if (els.ctxConversationTotal) els.ctxConversationTotal.textContent = faNum(ctx.conversation_total_tokens || 0);
    if (els.ctxConversationPrompt) els.ctxConversationPrompt.textContent = faNum(ctx.conversation_prompt_tokens || 0);
    if (els.ctxConversationCompletion) els.ctxConversationCompletion.textContent = faNum(ctx.conversation_completion_tokens || 0);
    els.ctxMessages.textContent = `${faNum(ctx.messages || 0)} پیام`;
    els.ctxThreshold.textContent = `فشرده‌سازی خودکار در ${faNum(compactAt)}`;

    const near = known && compactAt > 0 && total >= compactAt;
    els.ctxStatus.dataset.state = near ? "warn" : "ok";
    els.ctxStatus.textContent = !known ? "نامشخص" : near ? "نیاز به فشرده‌سازی" : "پایدار";
    els.contextMeter.setAttribute(
      "aria-label",
      known
        ? `مصرف دقیق ${faNum(total)} از ${faNum(windowSize)} توکن، ${faNum(Math.round(pct))} درصد`
        : "اندازهٔ دقیق زمینه هنوز معلوم نیست"
    );
  }

  function applyAllowlist(list) {
    state.allowlist = Array.isArray(list) ? list : [];
    updateAllowlist();
  }

  function updateAllowlist() {
    const bar = els.allowlistBar;
    if (!bar) return;
    bar.textContent = "";
    if (!state.allowlist.length) { bar.hidden = true; return; }
    bar.hidden = false;
    bar.appendChild(span("allowlist-title", "مجوزهای همیشگی این گفتگو:"));
    state.allowlist.forEach((entry) => {
      const chip = span("allowlist-chip", "");
      chip.appendChild(span("", entry));
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = "لغو";
      btn.setAttribute("aria-label", `لغو مجوز ${entry}`);
      btn.addEventListener("click", async () => {
        try {
          const res = await fetch("/api/allowlist/revoke", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ entry }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.message || "لغو مجوز ناموفق بود.");
          applyAllowlist(data.allowlist || []);
          toast("مجوز همیشگی لغو شد.", "good");
        } catch (err) { toast(err.message || "خطا در لغو مجوز.", "error"); }
      });
      chip.appendChild(btn);
      bar.appendChild(chip);
    });
  }

  // ------------------------------------------------------------------
  // Conversations (chat list)
  // ------------------------------------------------------------------

  function chatControlsBlocked() {
    return !state.connected || !state.booted || state.busy || state.compacting || state.chatActionBusy;
  }

  function sortChats() {
    state.chats.sort((a, b) => (Number(b.updated_at) || 0) - (Number(a.updated_at) || 0));
  }

  function renderChatList() {
    if (!els.chatList) return;
    els.chatList.textContent = "";
    sortChats();
    const chats = state.chats || [];
    if (!chats.length) {
      els.chatList.appendChild(div("chat-list-empty", "هنوز گفتگویی ثبت نشده است."));
      return;
    }
    const blocked = chatControlsBlocked();
    chats.forEach((chat) => {
      const item = div("chat-item");
      item.dataset.chatId = chat.id;
      item.setAttribute("role", "listitem");
      if (chat.id === state.activeChatId) item.dataset.active = "true";

      const open = document.createElement("button");
      open.type = "button";
      open.className = "chat-open";
      open.disabled = blocked;
      if (chat.id === state.activeChatId) open.setAttribute("aria-current", "true");
      const title = chat.title || "گفتگوی جدید";
      const count = Number(chat.message_count) || 0;
      open.append(
        span("chat-title", title),
        span("chat-meta", count > 0 ? `${faNum(count)} پیام` : "خالی")
      );
      open.addEventListener("click", () => selectChat(chat.id));

      const del = document.createElement("button");
      del.type = "button";
      del.className = "chat-delete";
      del.disabled = blocked;
      del.textContent = "×";
      del.title = "حذف گفتگو";
      del.setAttribute("aria-label", `حذف گفتگو: ${title}`);
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteChat(chat);
      });

      item.append(open, del);
      els.chatList.appendChild(item);
    });
  }

  function setChatControlsDisabled(blocked) {
    if (!els.chatList) return;
    els.chatList.querySelectorAll("button").forEach((btn) => { btn.disabled = blocked; });
  }

  function touchActiveChat(patch) {
    const chat = state.chats.find((c) => c.id === state.activeChatId);
    if (!chat) return;
    if (patch) Object.assign(chat, patch);
    chat.updated_at = Date.now() / 1000;
    renderChatList();
  }

  function syncActiveChatFromTimeline() {
    const chat = state.chats.find((c) => c.id === state.activeChatId);
    if (!chat) return;
    chat.message_count = state.timeline.filter(
      (it) => it.kind === "user" || it.kind === "assistant"
    ).length;
    chat.updated_at = Date.now() / 1000;
    renderChatList();
  }

  async function selectChat(chatId) {
    if (chatId === state.activeChatId) {
      closeSidebar();
      return;
    }
    if (chatControlsBlocked()) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    state.chatActionBusy = true;
    updateComposer();
    try {
      const res = await fetch("/api/chats/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: chatId }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "تغییر گفتگو ناموفق بود.");
      closeSidebar();
      if (canSend()) els.promptInput.focus();
    } catch (err) {
      toast(err.message || "تغییر گفتگو ناموفق بود.", "error");
    } finally {
      state.chatActionBusy = false;
      updateComposer();
    }
  }

  async function createNewChat() {
    if (chatControlsBlocked()) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    const active = state.chats.find((c) => c.id === state.activeChatId);
    const activeEmpty = state.timeline.length === 0
      && (!active || (Number(active.message_count) || 0) === 0);
    if (activeEmpty) {
      closeSidebar();
      els.promptInput.focus();
      return;
    }
    state.chatActionBusy = true;
    updateComposer();
    try {
      const res = await fetch("/api/chats/new", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "شروع گفتگوی جدید ناموفق بود.");
      closeSidebar();
      els.promptInput.focus();
    } catch (err) {
      toast(err.message || "شروع گفتگوی جدید ناموفق بود.", "error");
    } finally {
      state.chatActionBusy = false;
      updateComposer();
    }
  }

  async function deleteChat(chat) {
    if (chatControlsBlocked()) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    const title = chat.title || "گفتگوی جدید";
    if (!window.confirm(`گفتگوی «${title}» حذف شود؟`)) return;
    state.chatActionBusy = true;
    updateComposer();
    try {
      const res = await fetch("/api/chats/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: chat.id }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "حذف گفتگو ناموفق بود.");
      toast("گفتگو حذف شد.", "info");
    } catch (err) {
      toast(err.message || "حذف گفتگو ناموفق بود.", "error");
    } finally {
      state.chatActionBusy = false;
      updateComposer();
    }
  }

  // ------------------------------------------------------------------
  // Settings modal: providers (connection) + project sections
  // ------------------------------------------------------------------

  function showProviderError(message) {
    if (!els.providerError) return;
    els.providerError.hidden = !message;
    els.providerError.textContent = message || "";
  }

  function providersOf() {
    return Array.isArray(state.settings.providers)
      ? state.settings.providers : [];
  }

  function renderProviders() {
    if (!els.providerList) return;
    els.providerList.textContent = "";
    const providers = providersOf();
    if (!providers.length) {
      els.providerList.appendChild(div("provider-empty",
        "هنوز ارائه‌دهنده‌ای ذخیره نشده است؛ با دکمهٔ زیر یکی اضافه کنید."));
      return;
    }
    const blocked = state.settingsSaving || !state.connected
      || state.busy || state.compacting;
    providers.forEach((provider) => {
      const active = provider.id === state.settings.active_provider_id;
      const row = div("provider-row" + (active ? " is-active" : ""));
      const main = div("provider-main");
      const title = div("provider-title");
      title.appendChild(span("provider-name", provider.name));
      if (active) title.appendChild(span("provider-active-badge", "فعال"));
      const meta = div("provider-meta",
        `${provider.model} — ${provider.base_url}`
        + (provider.has_api_key
          ? ` — کلید ${provider.api_key_hint || "…"}`
          : " — بدون کلید"));
      meta.dir = "ltr";
      main.append(title, meta);
      const actions = div("provider-actions");
      const activateBtn = el("button", "btn btn-ghost btn-sm",
        active ? "فعال است" : "فعال کن");
      activateBtn.type = "button";
      activateBtn.disabled = blocked || active;
      activateBtn.addEventListener("click", () => activateProvider(provider));
      const editBtn = el("button", "btn btn-ghost btn-sm", "ویرایش");
      editBtn.type = "button";
      editBtn.disabled = blocked;
      editBtn.addEventListener("click", () => openProviderEditor(provider));
      const deleteBtn = el("button", "row-remove-btn", "حذف");
      deleteBtn.type = "button";
      deleteBtn.disabled = blocked || active;
      deleteBtn.title = active
        ? "ارائه‌دهندهٔ فعال را نمی‌شود حذف کرد؛ اول دیگری را فعال کنید."
        : "حذف ارائه‌دهنده";
      deleteBtn.addEventListener("click", () => deleteProvider(provider));
      actions.append(activateBtn, editBtn, deleteBtn);
      row.append(main, actions);
      els.providerList.appendChild(row);
    });
  }

  function openProviderEditor(provider) {
    state.editingProviderId = provider ? provider.id : null;
    if (els.providerEditorTitle) {
      els.providerEditorTitle.textContent = provider
        ? `ویرایش ${provider.name}` : "ارائه‌دهندهٔ جدید";
    }
    if (els.providerName) els.providerName.value = provider ? provider.name : "";
    if (els.providerBaseUrl) {
      els.providerBaseUrl.value = provider ? provider.base_url : "";
    }
    if (els.providerModel) els.providerModel.value = provider ? provider.model : "";
    if (els.providerApiKey) els.providerApiKey.value = "";
    if (els.providerClearKey) els.providerClearKey.checked = false;
    if (els.clearProviderKeyWrap) {
      els.clearProviderKeyWrap.hidden = !(provider && provider.has_api_key);
    }
    if (els.providerKeyStatus) {
      els.providerKeyStatus.textContent = provider && provider.has_api_key
        ? `کلید ذخیره شده است (${provider.api_key_hint || "…"}) — برای تغییر، کلید جدید وارد کنید.`
        : "هنوز کلیدی برای این ارائه‌دهنده ثبت نشده است.";
    }
    if (els.providerMakeActive) {
      els.providerMakeActive.checked = !provider
        || provider.id === state.settings.active_provider_id;
    }
    showProviderError("");
    if (els.providerEditor) els.providerEditor.hidden = false;
    if (els.providerName) els.providerName.focus();
  }

  function closeProviderEditor() {
    state.editingProviderId = null;
    if (els.providerEditor) els.providerEditor.hidden = true;
    if (els.providerApiKey) els.providerApiKey.value = "";
    showProviderError("");
  }

  async function providerRequest(path, payload, successMessage) {
    if (state.settingsSaving) return false;
    if (!state.connected) {
      showProviderError("ارتباط با سرور برقرار نیست.");
      return false;
    }
    state.settingsSaving = true;
    showProviderError("");
    showGeneralSettingsError("");
    updateSettingsButtons();
    renderProviders();
    try {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "ذخیرهٔ ارائه‌دهنده ناموفق بود.");
      applySettingsEvent(data);
      toast(successMessage, "good");
      return true;
    } catch (err) {
      showProviderError(err.message || "ذخیرهٔ ارائه‌دهنده ناموفق بود.");
      showGeneralSettingsError(err.message || "ذخیرهٔ تنظیمات ناموفق بود.");
      toast(err.message || "ذخیرهٔ ارائه‌دهنده ناموفق بود.", "error");
      return false;
    } finally {
      state.settingsSaving = false;
      updateSettingsButtons();
      renderProviders();
      updateComposer();
    }
  }

  async function saveProvider(ev) {
    if (ev) ev.preventDefault();
    const name = String(els.providerName ? els.providerName.value : "").trim();
    const baseUrl = String(els.providerBaseUrl ? els.providerBaseUrl.value : "").trim();
    const model = String(els.providerModel ? els.providerModel.value : "").trim();
    const apiKey = String(els.providerApiKey ? els.providerApiKey.value : "").trim();
    if (!name) {
      showProviderError("نام ارائه‌دهنده را وارد کنید.");
      if (els.providerName) els.providerName.focus();
      return;
    }
    if (!/^https?:\/\/\S+$/i.test(baseUrl)) {
      showProviderError("آدرس سرویس باید یک آدرس معتبر با http:// یا https:// باشد.");
      if (els.providerBaseUrl) els.providerBaseUrl.focus();
      return;
    }
    if (!model) {
      showProviderError("نام مدل را وارد کنید.");
      if (els.providerModel) els.providerModel.focus();
      return;
    }
    const payload = {
      name, base_url: baseUrl, model,
      make_active: !!(els.providerMakeActive && els.providerMakeActive.checked),
    };
    if (state.editingProviderId) payload.id = state.editingProviderId;
    if (apiKey) payload.api_key = apiKey;
    if (els.providerClearKey && els.providerClearKey.checked) {
      payload.clear_api_key = true;
    }
    if (await providerRequest("/api/providers", payload, "ارائه‌دهنده ذخیره شد.")) {
      closeProviderEditor();
    }
  }

  async function activateProvider(provider) {
    await providerRequest("/api/providers/active", { id: provider.id },
      `ارائه‌دهندهٔ فعال: ${provider.name}`);
  }

  async function deleteProvider(provider) {
    if (!window.confirm(`ارائه‌دهندهٔ «${provider.name}» حذف شود؟`)) return;
    if (state.editingProviderId === provider.id) closeProviderEditor();
    await providerRequest("/api/providers/delete", { id: provider.id },
      "ارائه‌دهنده حذف شد.");
  }

  function showGeneralSettingsError(message) {
    if (!els.generalSettingsError) return;
    els.generalSettingsError.hidden = !message;
    els.generalSettingsError.textContent = message || "";
  }

  function renderGeneralSettings() {
    if (els.maxParallelSubagents) {
      const value = Number(state.settings.max_parallel_subagents);
      els.maxParallelSubagents.value = Number.isInteger(value) ? value : 4;
    }
    showGeneralSettingsError("");
    refreshVoiceModelStatus();
  }

  async function saveGeneralSettings(ev) {
    if (ev) ev.preventDefault();
    const raw = els.maxParallelSubagents ? els.maxParallelSubagents.value : "";
    const value = Number(raw);
    if (!Number.isInteger(value) || value < 1 || value > 10) {
      showGeneralSettingsError("حداکثر زیرایجنت موازی باید عددی صحیح بین ۱ تا ۱۰ باشد.");
      if (els.maxParallelSubagents) els.maxParallelSubagents.focus();
      return;
    }
    if (await providerRequest("/api/settings/general",
        { max_parallel_subagents: value },
        "تنظیمات عمومی ذخیره شد.")) {
      renderGeneralSettings();
    }
  }

  function showSettingsSection(name) {
    document.querySelectorAll("[data-settings-menu]").forEach((btn) => {
      const active = btn.dataset.settingsMenu === name;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-current", active ? "true" : "false");
    });
    document.querySelectorAll("[data-settings-section]").forEach((section) => {
      section.hidden = section.dataset.settingsSection !== name;
    });
  }

  function updateSettingsButtons() {
    if (els.saveProviderBtn) {
      const blocked = state.settingsSaving || !state.connected
        || state.busy || state.compacting;
      els.saveProviderBtn.disabled = blocked;
      els.saveProviderBtn.textContent = state.settingsSaving
        ? "در حال ذخیره…" : "ذخیرهٔ ارائه‌دهنده";
    }
    if (els.saveGeneralSettingsBtn) {
      const blocked = state.settingsSaving || !state.connected
        || state.busy || state.compacting;
      els.saveGeneralSettingsBtn.disabled = blocked;
      els.saveGeneralSettingsBtn.textContent = state.settingsSaving
        ? "در حال ذخیره…" : "ذخیرهٔ تنظیمات عمومی";
    }
    if (els.maxParallelSubagents) {
      els.maxParallelSubagents.disabled = state.settingsSaving
        || !state.connected || state.busy || state.compacting;
    }
    if (els.settingsGearBtn) {
      els.settingsGearBtn.disabled = !state.connected || !state.booted;
    }
    document.querySelectorAll(".save-project-settings-btn").forEach((btn) => {
      btn.disabled = state.projectSettingsSaving
        || !state.connected || state.busy || state.compacting;
      btn.textContent = state.projectSettingsSaving
        ? "در حال ذخیره…" : "ذخیرهٔ تنظیمات پروژه";
    });
  }

  function applySettingsEvent(ev) {
    if (ev.settings) state.settings = ev.settings;
    if (state.settings.has_api_key) state.noKeyToastShown = true;
    if (ev.model) state.model = ev.model;
    if (ev.context) updateContext(ev.context);
    updateSidebar();
    renderProviders();
    renderGeneralSettings();
    updateSettingsButtons();
    updateComposer();
  }

  function openSettings(section) {
    if (!els.settingsDialog) return;
    showSettingsSection(section || "connection");
    closeProviderEditor();
    renderProviders();
    renderGeneralSettings();
    updateSettingsButtons();
    loadProjectSettings();
    loadMemory();
    loadPromptTemplates();
    loadSkills();
    if (typeof els.settingsDialog.showModal === "function") {
      if (!els.settingsDialog.open) els.settingsDialog.showModal();
    } else {
      els.settingsDialog.setAttribute("open", "");
    }
  }

  function closeSettings() {
    if (!els.settingsDialog) return;
    closeProviderEditor();
    if (typeof els.settingsDialog.close === "function") {
      if (els.settingsDialog.open) els.settingsDialog.close();
    } else {
      els.settingsDialog.removeAttribute("open");
    }
  }

  // ------------------------------------------------------------------
  // Project settings sections (rules + hooks + MCP in .devagent/settings.json)
  // ------------------------------------------------------------------

  function showProjectSettingsError(message) {
    document.querySelectorAll(".project-settings-error").forEach((box) => {
      box.hidden = !message;
      box.textContent = message || "";
    });
  }

  function removeRowButton(row, label) {
    const btn = el("button", "row-remove-btn", "حذف");
    btn.type = "button";
    btn.setAttribute("aria-label", label);
    btn.addEventListener("click", () => row.remove());
    return btn;
  }

  function addRuleRow(rule) {
    if (!els.ruleList) return;
    const row = div("rule-row");
    const effect = document.createElement("select");
    effect.className = "rule-effect";
    effect.setAttribute("aria-label", "اثر قانون");
    [["allow", "اجازه"], ["ask", "بپرس"], ["deny", "رد کن"]].forEach(([value, label]) => {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = label;
      effect.appendChild(opt);
    });
    effect.value = ["allow", "ask", "deny"].includes(rule && rule.effect) ? rule.effect : "ask";
    const pattern = document.createElement("input");
    pattern.className = "rule-pattern";
    pattern.type = "text";
    pattern.dir = "ltr";
    pattern.spellcheck = false;
    pattern.autocomplete = "off";
    pattern.placeholder = "Bash(npm test:*)";
    pattern.setAttribute("aria-label", "الگوی قانون");
    pattern.value = (rule && rule.pattern) || "";
    row.append(effect, pattern, removeRowButton(row, "حذف قانون"));
    els.ruleList.appendChild(row);
  }

  function addHookRow(list, hook) {
    if (!list) return;
    const row = div("hook-row");
    const matcher = document.createElement("input");
    matcher.className = "hook-matcher";
    matcher.type = "text";
    matcher.dir = "ltr";
    matcher.spellcheck = false;
    matcher.autocomplete = "off";
    matcher.placeholder = "run_bash";
    matcher.setAttribute("aria-label", "تطبیق‌دهندهٔ ابزار");
    matcher.value = (hook && hook.matcher) || "";
    const command = document.createElement("input");
    command.className = "hook-command";
    command.type = "text";
    command.dir = "ltr";
    command.spellcheck = false;
    command.autocomplete = "off";
    command.placeholder = "python check.py";
    command.setAttribute("aria-label", "دستور قلاب");
    command.value = (hook && hook.command) || "";
    const timeout = document.createElement("input");
    timeout.className = "hook-timeout";
    timeout.type = "number";
    timeout.min = "1";
    timeout.max = "120";
    timeout.dir = "ltr";
    timeout.setAttribute("aria-label", "مهلت قلاب (ثانیه)");
    timeout.title = "مهلت (ثانیه)";
    timeout.value = (hook && hook.timeout_s) || 10;
    row.append(matcher, command, timeout, removeRowButton(row, "حذف قلاب"));
    list.appendChild(row);
  }

  function mcpTextInput(className, label, placeholder, value) {
    const input = document.createElement("input");
    input.className = className;
    input.type = "text";
    input.dir = "ltr";
    input.spellcheck = false;
    input.autocomplete = "off";
    input.placeholder = placeholder;
    input.setAttribute("aria-label", label);
    input.value = value || "";
    return input;
  }

  function addMcpRow(name, cfg, status) {
    if (!els.mcpList) return;
    cfg = cfg || {};
    const isHttp = Boolean(cfg.url);
    const row = div("mcp-row");
    const head = div("mcp-row-head");
    const nameInput = mcpTextInput("mcp-name", "نام سرور MCP", "files", name);
    const transport = document.createElement("select");
    transport.className = "mcp-transport";
    transport.setAttribute("aria-label", "نوع اتصال سرور MCP");
    [["stdio", "دستور محلی (stdio)"], ["http", "HTTP"]].forEach(([value, label]) => {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = label;
      transport.appendChild(opt);
    });
    transport.value = isHttp ? "http" : "stdio";
    const disabledWrap = document.createElement("label");
    disabledWrap.className = "mcp-disabled-wrap";
    const disabled = document.createElement("input");
    disabled.className = "mcp-disabled";
    disabled.type = "checkbox";
    disabled.checked = Boolean(cfg.disabled);
    disabledWrap.append(disabled, document.createTextNode("غیرفعال"));
    head.append(nameInput, transport, disabledWrap,
      removeRowButton(row, "حذف سرور MCP"));
    const target = mcpTextInput("mcp-target", "دستور یا آدرس سرور MCP",
      isHttp ? "https://example.com/mcp" : "npx",
      isHttp ? cfg.url : cfg.command);
    const args = document.createElement("textarea");
    args.className = "mcp-args";
    args.dir = "ltr";
    args.spellcheck = false;
    args.rows = 2;
    args.placeholder = "-y\n@modelcontextprotocol/server-filesystem\n.";
    args.setAttribute("aria-label", "آرگومان‌های سرور MCP، هر کدام در یک خط");
    args.value = (cfg.args || []).join("\n");
    const envMap = isHttp ? (cfg.headers || {}) : (cfg.env || {});
    const env = document.createElement("textarea");
    env.className = "mcp-env";
    env.dir = "ltr";
    env.spellcheck = false;
    env.rows = 2;
    env.placeholder = isHttp ? "Authorization=Bearer ${TOKEN}" : "KEY=${VALUE}";
    env.setAttribute("aria-label",
      isHttp ? "هدرها، هر کدام KEY=value در یک خط"
             : "متغیرهای محیطی، هر کدام KEY=value در یک خط");
    env.value = Object.entries(envMap).map(([k, v]) => `${k}=${v}`).join("\n");
    const timeouts = div("mcp-timeouts");
    const callTimeout = mcpTextInput("mcp-timeout", "مهلت هر فراخوانی (ثانیه)",
      "60", cfg.timeout_s || 60);
    callTimeout.type = "number";
    callTimeout.min = "1";
    callTimeout.max = "600";
    callTimeout.title = "مهلت هر فراخوانی (ثانیه)";
    const startupTimeout = mcpTextInput("mcp-startup-timeout",
      "مهلت اتصال (ثانیه)", "10", cfg.startup_timeout_s || 10);
    startupTimeout.type = "number";
    startupTimeout.min = "1";
    startupTimeout.max = "60";
    startupTimeout.title = "مهلت اتصال (ثانیه)";
    timeouts.append(callTimeout, startupTimeout);
    const syncTransport = () => {
      const http = transport.value === "http";
      args.hidden = http;
      target.placeholder = http ? "https://example.com/mcp" : "npx";
      env.placeholder = http ? "Authorization=Bearer ${TOKEN}" : "KEY=${VALUE}";
    };
    transport.addEventListener("change", syncTransport);
    syncTransport();
    row.append(head, target, args, env, timeouts);
    if (status) {
      const statusLine = div("mcp-status",
        status.status === "connected"
          ? `متصل — ${faNum(status.tool_count || 0)} ابزار: ${(status.tools || []).join("، ")}`
          : status.status === "disabled"
            ? "غیرفعال است."
            : `خطا: ${status.error || status.status}`);
      if (status.status === "connected") statusLine.dir = "ltr";
      row.appendChild(statusLine);
    }
    els.mcpList.appendChild(row);
  }

  function collectMcpServers() {
    const servers = {};
    if (!els.mcpList) return servers;
    els.mcpList.querySelectorAll(".mcp-row").forEach((row) => {
      const name = row.querySelector(".mcp-name").value.trim();
      if (!name) return;
      const http = row.querySelector(".mcp-transport").value === "http";
      const map = {};
      row.querySelector(".mcp-env").value.split("\n").forEach((line) => {
        const eq = line.indexOf("=");
        if (eq > 0) map[line.slice(0, eq).trim()] = line.slice(eq + 1).trim();
      });
      const cfg = {
        timeout_s: Number(row.querySelector(".mcp-timeout").value) || 60,
        startup_timeout_s:
          Number(row.querySelector(".mcp-startup-timeout").value) || 10,
        disabled: row.querySelector(".mcp-disabled").checked,
      };
      if (http) {
        cfg.url = row.querySelector(".mcp-target").value.trim();
        cfg.headers = map;
      } else {
        cfg.command = row.querySelector(".mcp-target").value.trim();
        cfg.args = row.querySelector(".mcp-args").value
          .split("\n").map((a) => a.trim()).filter(Boolean);
        cfg.env = map;
      }
      servers[name] = cfg;
    });
    return servers;
  }

  function renderProjectSettings(data) {
    const settings = (data && data.settings) || {};
    const rules = (settings.permissions && settings.permissions.rules) || [];
    const hooks = settings.hooks || {};
    if (els.ruleList) els.ruleList.textContent = "";
    rules.forEach(addRuleRow);
    if (els.preHookList) els.preHookList.textContent = "";
    (hooks.pre_tool || []).forEach((hook) => addHookRow(els.preHookList, hook));
    if (els.postHookList) els.postHookList.textContent = "";
    (hooks.post_tool || []).forEach((hook) => addHookRow(els.postHookList, hook));
    if (els.mcpList) {
      els.mcpList.textContent = "";
      const statuses = {};
      ((data && data.mcp) || []).forEach((s) => { statuses[s.name] = s; });
      Object.entries(settings.mcpServers || {})
        .forEach(([name, cfg]) => addMcpRow(name, cfg, statuses[name]));
    }
    document.querySelectorAll(".project-settings-status").forEach((node) => {
      node.textContent = data && data.exists
        ? "فایل موجود است و مقادیر زیر از همان خوانده شده‌اند."
        : "هنوز فایلی ساخته نشده است؛ با ذخیرهٔ این بخش ساخته می‌شود.";
    });
    showProjectSettingsError(data && data.error
      ? `فایل فعلی معتبر نیست: ${data.error} — با ذخیرهٔ این بخش، فایل معتبر جای آن را می‌گیرد.`
      : "");
  }

  async function loadProjectSettings() {
    try {
      const res = await fetch("/api/project-settings", { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن تنظیمات پروژه ناموفق بود.");
      renderProjectSettings(data);
    } catch (err) {
      showProjectSettingsError(err.message || "خواندن تنظیمات پروژه ناموفق بود.");
    }
  }

  function collectHooks(list) {
    if (!list) return [];
    return Array.from(list.querySelectorAll(".hook-row")).map((row) => ({
      matcher: row.querySelector(".hook-matcher").value.trim(),
      command: row.querySelector(".hook-command").value.trim(),
      timeout_s: Number(row.querySelector(".hook-timeout").value) || 10,
    }));
  }

  async function saveProjectSettings() {
    if (state.projectSettingsSaving) return;
    if (!state.connected) {
      showProjectSettingsError("ارتباط با سرور برقرار نیست.");
      return;
    }
    const rules = els.ruleList
      ? Array.from(els.ruleList.querySelectorAll(".rule-row")).map((row) => ({
          effect: row.querySelector(".rule-effect").value,
          pattern: row.querySelector(".rule-pattern").value.trim(),
        }))
      : [];
    const payload = {
      settings: {
        permissions: { rules },
        hooks: {
          pre_tool: collectHooks(els.preHookList),
          post_tool: collectHooks(els.postHookList),
        },
        mcpServers: collectMcpServers(),
      },
    };
    state.projectSettingsSaving = true;
    showProjectSettingsError("");
    updateSettingsButtons();
    try {
      const res = await fetch("/api/project-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "ذخیرهٔ تنظیمات پروژه ناموفق بود.");
      renderProjectSettings(data);
      toast("تنظیمات پروژه ذخیره شد.", "good");
    } catch (err) {
      showProjectSettingsError(err.message || "ذخیرهٔ تنظیمات پروژه ناموفق بود.");
    } finally {
      state.projectSettingsSaving = false;
      updateSettingsButtons();
    }
  }

  // ------------------------------------------------------------------
  // Memory section (instruction files + .devagent/memory.md notes)

  function showMemoryError(message) {
    if (!els.memoryError) return;
    els.memoryError.hidden = !message;
    els.memoryError.textContent = message || "";
  }

  function addMemoryNoteRow(note) {
    if (!els.memoryNoteList) return;
    const row = div("memory-note-row");
    const input = document.createElement("input");
    input.type = "text";
    input.className = "memory-note-input";
    input.maxLength = 500;
    input.value = note || "";
    input.placeholder = "یک واقعیت ماندگار دربارهٔ پروژه";
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn btn-ghost btn-sm";
    del.textContent = "حذف";
    del.addEventListener("click", () => row.remove());
    row.append(input, del);
    els.memoryNoteList.append(row);
  }

  function renderMemory(data) {
    if (els.memorySources) {
      els.memorySources.textContent = "";
      ((data && data.instructions) || []).forEach((s) => {
        const row = div("memory-source");
        const label = document.createElement("code");
        label.textContent = s.label;
        const status = document.createElement("span");
        status.textContent = s.exists
          ? `بارگذاری می‌شود (${faNum(s.chars)} بایت)` : "یافت نشد";
        row.append(label, status);
        els.memorySources.append(row);
      });
    }
    if (els.memoryNoteList) {
      els.memoryNoteList.textContent = "";
      ((data && data.notes) || []).forEach(addMemoryNoteRow);
    }
    showMemoryError("");
  }

  async function loadMemory() {
    try {
      const res = await fetch("/api/memory", { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن حافظه ناموفق بود.");
      renderMemory(data);
    } catch (err) {
      showMemoryError(err.message || "خواندن حافظه ناموفق بود.");
    }
  }

  async function saveMemory() {
    if (!state.connected) { showMemoryError("ارتباط با سرور برقرار نیست."); return; }
    const notes = els.memoryNoteList
      ? Array.from(els.memoryNoteList.querySelectorAll(".memory-note-input"))
          .map((input) => input.value.trim()).filter(Boolean)
      : [];
    showMemoryError("");
    try {
      const res = await fetch("/api/memory", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ notes }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "ذخیرهٔ حافظه ناموفق بود.");
      renderMemory(data);
      toast("حافظه ذخیره شد.", "good");
    } catch (err) {
      showMemoryError(err.message || "ذخیرهٔ حافظه ناموفق بود.");
    }
  }


  // ------------------------------------------------------------------
  // Skills section (.devagent/skills + ~/.devagent/skills)

  function showSkillsError(message) {
    if (!els.skillsError) return;
    els.skillsError.hidden = !message;
    els.skillsError.textContent = message || "";
  }

  async function skillRequest(payload) {
    const res = await fetch("/api/skills", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || "ذخیرهٔ مهارت ناموفق بود.");
    renderSkills(data);
  }

  function addSkillRow(skill) {
    if (!els.skillList) return;
    const row = div("prompt-template-row skill-row");
    row.dataset.originalName = (skill && skill.name) || "";
    row.dataset.originalScope = (skill && skill.scope) || "";
    const head = div("skill-row-head");
    const name = document.createElement("input");
    name.type = "text";
    name.className = "skill-name";
    name.dir = "ltr";
    name.maxLength = 64;
    name.placeholder = "skill-name";
    name.value = (skill && skill.name) || "";
    const scope = document.createElement("select");
    scope.className = "skill-scope";
    [["project", "پروژه"], ["user", "شخصی"]].forEach(([value, label]) => {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = label;
      scope.appendChild(opt);
    });
    scope.value = (skill && skill.scope) || "project";
    head.append(name, scope);
    if (skill && skill.effective === false) {
      head.append(span("skill-shadowed", "مهارت پروژه هم‌نام مقدم است"));
    }
    const desc = document.createElement("input");
    desc.type = "text";
    desc.className = "skill-description";
    desc.maxLength = 500;
    desc.placeholder = "توضیح: این مهارت کی به کار می‌آید؟";
    desc.value = (skill && skill.description) || "";
    const body = document.createElement("textarea");
    body.className = "skill-body";
    body.rows = 6;
    body.placeholder = "دستورالعمل کامل مهارت";
    body.value = (skill && skill.body) || "";
    const actions = div("skill-row-actions");
    const save = document.createElement("button");
    save.type = "button";
    save.className = "btn btn-settings-save btn-sm";
    save.textContent = "ذخیرهٔ مهارت";
    save.addEventListener("click", async () => {
      showSkillsError("");
      try {
        await skillRequest({
          action: "save", scope: scope.value, name: name.value.trim(),
          description: desc.value.trim(), body: body.value,
          original_name: row.dataset.originalName || null,
          original_scope: row.dataset.originalScope || null,
        });
        toast("مهارت ذخیره شد.", "good");
      } catch (err) {
        showSkillsError(err.message || "ذخیرهٔ مهارت ناموفق بود.");
      }
    });
    actions.append(save);
    if (skill) {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-ghost btn-sm";
      del.textContent = "حذف";
      del.addEventListener("click", async () => {
        showSkillsError("");
        try {
          await skillRequest({ action: "delete", scope: skill.scope,
                               name: skill.name });
          toast("مهارت حذف شد.", "good");
        } catch (err) {
          showSkillsError(err.message || "حذف مهارت ناموفق بود.");
        }
      });
      actions.append(del);
    }
    row.append(head, desc, body, actions);
    els.skillList.append(row);
  }

  function renderSkills(data) {
    if (els.skillList) {
      els.skillList.textContent = "";
      ((data && data.skills) || []).forEach(addSkillRow);
    }
    const errors = (data && data.errors) || [];
    showSkillsError(errors.length
      ? errors.map((e) => `${e.scope}/${e.folder}: ${e.error}`).join("؛ ")
      : "");
  }

  async function loadSkills() {
    try {
      const res = await fetch("/api/skills",
        { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن مهارت‌ها ناموفق بود.");
      renderSkills(data);
    } catch (err) {
      showSkillsError(err.message || "خواندن مهارت‌ها ناموفق بود.");
    }
  }

  // ------------------------------------------------------------------
  // Prompt templates (built-in + user templates in shared settings)

  let promptTemplatesCache = { builtin: [], custom: [] };
  let selectedPromptTemplate = null;

  function showPromptTemplatesError(message) {
    if (!els.promptTemplatesError) return;
    els.promptTemplatesError.hidden = !message;
    els.promptTemplatesError.textContent = message || "";
  }

  function addCustomPromptRow(template) {
    if (!els.customPromptList) return;
    const row = div("prompt-template-row");
    row.dataset.templateId = (template && template.id) || "";
    const title = document.createElement("input");
    title.type = "text";
    title.className = "prompt-template-title";
    title.maxLength = 80;
    title.placeholder = "عنوان قالب";
    title.value = (template && template.title) || "";
    const desc = document.createElement("input");
    desc.type = "text";
    desc.className = "prompt-template-desc";
    desc.maxLength = 200;
    desc.placeholder = "توضیح کوتاه";
    desc.value = (template && template.description) || "";
    const body = document.createElement("textarea");
    body.className = "prompt-template-body";
    body.rows = 4;
    body.placeholder = "متن قالب؛ جای خالی با {{name}}";
    body.value = (template && template.body) || "";
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn btn-ghost btn-sm";
    del.textContent = "حذف";
    del.addEventListener("click", () => row.remove());
    row.append(title, desc, body, del);
    els.customPromptList.append(row);
  }

  function renderCustomPromptTemplates() {
    if (!els.customPromptList) return;
    els.customPromptList.textContent = "";
    (promptTemplatesCache.custom || []).forEach(addCustomPromptRow);
    showPromptTemplatesError("");
  }

  async function loadPromptTemplates() {
    try {
      const res = await fetch("/api/prompt-templates",
        { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن قالب‌ها ناموفق بود.");
      promptTemplatesCache = {
        builtin: data.builtin || [], custom: data.custom || [] };
      renderCustomPromptTemplates();
      return promptTemplatesCache;
    } catch (err) {
      showPromptTemplatesError(err.message || "خواندن قالب‌ها ناموفق بود.");
      return promptTemplatesCache;
    }
  }

  async function savePromptTemplates() {
    if (!state.connected) {
      showPromptTemplatesError("ارتباط با سرور برقرار نیست.");
      return;
    }
    const templates = els.customPromptList
      ? Array.from(els.customPromptList.querySelectorAll(".prompt-template-row"))
          .map((row) => ({
            id: row.dataset.templateId || "",
            title: row.querySelector(".prompt-template-title").value.trim(),
            description: row.querySelector(".prompt-template-desc").value.trim(),
            body: row.querySelector(".prompt-template-body").value,
          }))
          .filter((t) => t.title || t.body.trim())
      : [];
    showPromptTemplatesError("");
    try {
      const res = await fetch("/api/prompt-templates", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ templates }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "ذخیرهٔ قالب‌ها ناموفق بود.");
      promptTemplatesCache = {
        builtin: data.builtin || [], custom: data.custom || [] };
      renderCustomPromptTemplates();
      toast("قالب‌های پرامپت ذخیره شد.", "good");
    } catch (err) {
      showPromptTemplatesError(err.message || "ذخیرهٔ قالب‌ها ناموفق بود.");
    }
  }

  function renderPromptPicker() {
    if (!els.promptPickerList) return;
    els.promptPickerList.textContent = "";
    const all = [...(promptTemplatesCache.builtin || []),
                 ...(promptTemplatesCache.custom || [])];
    all.forEach((template) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "prompt-picker-item";
      const title = span("prompt-picker-title",
        template.title + (template.builtin ? "" : " (شخصی)"));
      const desc = span("prompt-picker-desc", template.description || "");
      btn.append(title, desc);
      btn.addEventListener("click", () => openPromptFill(template));
      els.promptPickerList.append(btn);
    });
    if (els.promptFillForm) els.promptFillForm.hidden = true;
    els.promptPickerList.hidden = false;
  }

  function openPromptFill(template) {
    selectedPromptTemplate = template;
    if (!els.promptFillForm || !els.promptFillFields) return;
    els.promptFillTitle.textContent = template.title;
    els.promptFillFields.textContent = "";
    (template.fields || []).forEach((field) => {
      const label = document.createElement("label");
      label.className = "prompt-fill-label";
      label.textContent = field.label
        + (field.required === false ? " (اختیاری)" : "");
      const input = document.createElement(
        field.multiline ? "textarea" : "input");
      if (!field.multiline) input.type = "text";
      else input.rows = 3;
      input.className = "prompt-fill-input";
      input.dataset.fieldKey = field.key;
      input.dataset.required = field.required === false ? "" : "1";
      input.placeholder = field.placeholder || "";
      label.append(input);
      els.promptFillFields.append(label);
    });
    if (els.promptFillError) els.promptFillError.hidden = true;
    if (els.promptPickerList) els.promptPickerList.hidden = true;
    els.promptFillForm.hidden = false;
    const first = els.promptFillFields.querySelector(".prompt-fill-input");
    if (first) first.focus();
  }

  function submitPromptFill(event) {
    event.preventDefault();
    const template = selectedPromptTemplate;
    if (!template || !els.promptFillFields) return;
    const values = {};
    let missing = "";
    els.promptFillFields.querySelectorAll(".prompt-fill-input")
      .forEach((input) => {
        values[input.dataset.fieldKey] = input.value.trim();
        if (input.dataset.required && !input.value.trim()) {
          missing = input.dataset.fieldKey;
        }
      });
    if (missing) {
      if (els.promptFillError) {
        els.promptFillError.hidden = false;
        els.promptFillError.textContent = "جای خالی‌های الزامی را پر کنید.";
      }
      return;
    }
    const filled = template.body.replace(
      /\{\{\s*([A-Za-z0-9_]+)\s*\}\}/g,
      (match, key) => (key in values ? values[key] : match));
    const existing = els.promptInput.value.trim();
    els.promptInput.value = existing ? `${existing}\n\n${filled}` : filled;
    closeDialog(els.promptPickerDialog);
    autoResize();
    updateComposer();
    els.promptInput.focus();
    const len = els.promptInput.value.length;
    els.promptInput.setSelectionRange(len, len);
  }

  async function openPromptPicker() {
    await loadPromptTemplates();
    renderPromptPicker();
    openDialog(els.promptPickerDialog);
  }

  // ------------------------------------------------------------------
  // Checkpoints (per-chat file snapshots + rollback)
  // ------------------------------------------------------------------


  function leftSidebarVisible() {
    const narrow = window.matchMedia
      && window.matchMedia("(max-width: 980px)").matches;
    if (narrow) return !!(els.filesSidebar
      && els.filesSidebar.classList.contains("open"));
    return sidebarState.left;
  }

  function filesTabVisible() {
    return leftSidebarVisible() && sidebarState.leftTab === "files";
  }

  function updateFilesBadge() {
    const count = state.unseenCheckpointCount || 0;
    if (els.filesTabBadge) {
      els.filesTabBadge.hidden = count <= 0;
      els.filesTabBadge.textContent = faNum(count);
    }
    if (els.leftTabFiles) {
      els.leftTabFiles.classList.toggle("has-badge", count > 0);
    }
  }

  function clearUnseenCheckpoints() {
    state.unseenCheckpointCount = 0;
    updateFilesBadge();
    if (state.freshCheckpointIds.size) {
      const fresh = state.freshCheckpointIds;
      setTimeout(() => {
        fresh.clear();
        document.querySelectorAll(".checkpoint-item.is-new")
          .forEach((node) => node.classList.remove("is-new"));
      }, 1800);
    }
  }

  // Single entry point for checkpoint lists: newest first, entry
  // animation for records that just arrived, and an unseen-count badge
  // on the collapsed left strip. `announce` is false for the initial
  // load / chat switch / rollback, true for live turn updates.
  function setCheckpoints(list, announce) {
    const next = (Array.isArray(list) ? list.slice() : [])
      .sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
    const ids = next.map((cp) => cp.id);
    if (announce && state.seenCheckpointIds) {
      const fresh = ids.filter((id) => !state.seenCheckpointIds.has(id));
      if (fresh.length) {
        fresh.forEach((id) => state.freshCheckpointIds.add(id));
        if (!filesTabVisible()) {
          state.unseenCheckpointCount += fresh.length;
        } else {
          clearUnseenCheckpoints();
        }
      }
    }
    if (!announce) {
      state.freshCheckpointIds.clear();
      state.unseenCheckpointCount = 0;
    }
    state.seenCheckpointIds = new Set(ids);
    state.checkpoints = next;
    updateFilesBadge();
    renderCheckpoints();
  }

  function renderCheckpoints() {
    if (!els.checkpointList) return;
    els.checkpointList.textContent = "";
    const checkpoints = Array.isArray(state.checkpoints) ? state.checkpoints : [];
    if (!checkpoints.length) {
      els.checkpointList.appendChild(
        div("chat-list-empty", "هنوز فایلی در این گفتگو تغییر نکرده است."));
      return;
    }
    checkpoints.forEach((cp) => {
      const item = div("checkpoint-item"
        + (state.freshCheckpointIds.has(cp.id) ? " is-new" : "")
        + (cp.rolled_back_at ? " is-rolled-back" : ""));
      item.setAttribute("role", "listitem");
      const when = cp.created_at
        ? new Date(cp.created_at * 1000).toLocaleString("fa-IR")
        : "";
      const files = (cp.files || []).map((f) =>
        f.path + (f.skipped ? " (رد شد)" : f.existed ? "" : " (جدید)")).join("، ");
      const head = div("checkpoint-head");
      head.appendChild(span("checkpoint-id", cp.id));
      const rollbackBtn = el("button", "checkpoint-rollback-btn", "بازگردانی");
      rollbackBtn.type = "button";
      rollbackBtn.disabled = state.busy || state.checkpointBusy || !state.connected;
      rollbackBtn.title = "بازگردانی فایل‌ها به حالت پیش از این نوبت";
      rollbackBtn.addEventListener("click", () => rollbackCheckpoint(cp));
      head.appendChild(rollbackBtn);
      item.appendChild(head);
      if (cp.rolled_back_at) {
        const rolledWhen = new Date(cp.rolled_back_at * 1000)
          .toLocaleString("fa-IR");
        const times = cp.rollback_count > 1
          ? ` · ${faNum(cp.rollback_count)} بار` : "";
        item.appendChild(div("checkpoint-rolled-back",
          `✓ بازگردانی شد · ${rolledWhen}${times}`));
      }
      if (cp.label) {
        const label = div("checkpoint-label", cp.label);
        item.appendChild(label);
        if (cp.label.length > 60) {
          label.classList.add("is-clamped");
          const toggle = el("button", "checkpoint-toggle-btn", "نمایش کامل پیام");
          toggle.type = "button";
          toggle.addEventListener("click", () => {
            const clamped = label.classList.toggle("is-clamped");
            toggle.textContent = clamped ? "نمایش کامل پیام" : "بستن پیام";
          });
          item.appendChild(toggle);
        }
      }
      item.appendChild(div("checkpoint-meta",
        `${when} · ${faNum(cp.file_count || 0)} فایل`));
      if (files) {
        const fileLine = div("checkpoint-files", files);
        fileLine.dir = "ltr";
        item.appendChild(fileLine);
      }
      const changesBtn = el("button", "checkpoint-toggle-btn", "مشاهده تغییرات");
      changesBtn.type = "button";
      changesBtn.addEventListener("click", () => showCheckpointChanges(cp));
      item.appendChild(changesBtn);
      els.checkpointList.appendChild(item);
    });
  }


  // ------------------------------------------------------------------
  // Background processes (dev servers / watchers)
  // ------------------------------------------------------------------

  let bgBadgePulseTimer = null;

  function updateBackgroundBadge(pulse = false) {
    const running = (Array.isArray(state.backgroundProcesses)
      ? state.backgroundProcesses : []).filter((x) => x.running).length;
    const visible = leftSidebarVisible();
    if (els.backgroundTabBadge) {
      els.backgroundTabBadge.hidden = running <= 0;
      els.backgroundTabBadge.textContent = faNum(running);
      els.backgroundTabBadge.title = running
        ? `${faNum(running)} فرایند پس‌زمینه در حال اجرا` : "";
    }
    if (els.leftTabBackground) {
      els.leftTabBackground.classList.toggle(
        "has-running-bg", running > 0);
      els.leftTabBackground.title = running > 0
        ? `فرایندهای پس‌زمینه · ${faNum(running)} در حال اجرا`
        : "فرایندهای پس‌زمینه";
      if (pulse && running > 0 && !visible) {
        els.leftTabBackground.classList.remove("bg-badge-pulse");
        // Restart the animation even if a previous pulse just ran.
        void els.leftTabBackground.offsetWidth;
        els.leftTabBackground.classList.add("bg-badge-pulse");
        if (bgBadgePulseTimer) window.clearTimeout(bgBadgePulseTimer);
        bgBadgePulseTimer = window.setTimeout(() => {
          els.leftTabBackground.classList.remove("bg-badge-pulse");
        }, 2600);
      }
    }
    return running;
  }

  function openBackgroundPanel() {
    selectLeftTab("background");
    showFilesSidebar();
    refreshBackground();
  }

  // Single entry point for process lists (polling, stop, manual
  // refresh): keeps the collapsed-strip badge in sync and announces
  // processes that started while the left sidebar was hidden. The
  // first load only seeds known ids, so an already-running process
  // shows its badge without a toast.
  function setBackgroundProcesses(list) {
    const next = Array.isArray(list) ? list : [];
    const runningIds = next.filter((x) => x.running).map((x) => x.id);
    const fresh = state.backgroundLoaded
      ? runningIds.filter((id) => !state.knownRunningBackgroundIds.has(id))
      : [];
    state.backgroundProcesses = next;
    state.knownRunningBackgroundIds = new Set(runningIds);
    state.backgroundLoaded = true;
    renderBackground();
    if (fresh.length && !(leftSidebarVisible()
        && sidebarState.leftTab === "background")) {
      updateBackgroundBadge(true);
      toast(
        `فرایند پس‌زمینه ${fresh.join("، ")} شروع شد و در حال اجراست.`,
        "good", 7000,
        { label: "مشاهده پنل", onClick: openBackgroundPanel });
    }
  }

  function renderBackground() {
    if (!els.backgroundList) return;
    const procs = Array.isArray(state.backgroundProcesses)
      ? state.backgroundProcesses : [];
    const running = procs.filter((x) => x.running).length;
    if (els.bgRunningCount) {
      els.bgRunningCount.hidden = !running;
      els.bgRunningCount.textContent = running
        ? `${faNum(running)} در حال اجرا` : "";
    }
    updateBackgroundBadge();
    els.backgroundList.textContent = "";
    if (!procs.length) {
      els.backgroundList.appendChild(div("chat-list-empty",
        "فرایند پس‌زمینه‌ای نیست؛ سرور یا واچر را ایجنت با run_bash پس‌زمینه شروع می‌کند."));
      return;
    }
    procs.forEach((proc) => {
      const item = div("checkpoint-item bg-item"
        + (proc.running ? " is-running" : " is-exited"));
      item.setAttribute("role", "listitem");
      const head = div("checkpoint-head");
      head.appendChild(span("checkpoint-id", proc.id));
      if (proc.running) {
        const stopBtn = el("button", "checkpoint-rollback-btn bg-stop-btn", "توقف");
        stopBtn.type = "button";
        stopBtn.title = "توقف این فرایند و فرزندانش";
        stopBtn.addEventListener("click", () => stopBackground(proc.id));
        head.appendChild(stopBtn);
      }
      item.appendChild(head);
      const cmd = div("checkpoint-files", proc.command || "");
      cmd.dir = "ltr";
      item.appendChild(cmd);
      item.appendChild(div("checkpoint-meta", proc.running
        ? `● در حال اجرا · ${faNum(Math.round(proc.runtime_s || 0))} ثانیه`
        : `پایان‌یافته با کد ${faNum(proc.exit_code ?? 0)} · ${faNum(Math.round(proc.runtime_s || 0))} ثانیه`));
      const outBtn = el("button", "checkpoint-toggle-btn",
        state.bgOpenOutputs[proc.id] != null ? "بستن خروجی" : "مشاهده خروجی");
      outBtn.type = "button";
      outBtn.addEventListener("click", () => toggleBackgroundOutput(proc.id));
      item.appendChild(outBtn);
      if (state.bgOpenOutputs[proc.id] != null) {
        const pre = el("pre", "bg-output", state.bgOpenOutputs[proc.id] || "(هنوز خروجی ندارد)");
        pre.dir = "ltr";
        item.appendChild(pre);
      }
      els.backgroundList.appendChild(item);
    });
  }

  async function refreshBackground() {
    try {
      const res = await fetch("/api/background",
        { headers: { Accept: "application/json" } });
      if (!res.ok) return;
      const data = await res.json().catch(() => ({}));
      setBackgroundProcesses(data.processes || []);
      // Keep open output views fresh while their process runs.
      for (const id of Object.keys(state.bgOpenOutputs)) {
        const proc = state.backgroundProcesses.find((x) => x.id === id);
        if (proc && proc.running) await loadBackgroundOutput(id, true);
      }
      renderBackground();
    } catch (err) { /* polling: stay quiet */ }
  }

  async function loadBackgroundOutput(id, quiet) {
    try {
      const res = await fetch(
        `/api/background/output?id=${encodeURIComponent(id)}`,
        { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن خروجی ناموفق بود.");
      state.bgOpenOutputs[id] = data.output || "";
    } catch (err) {
      if (!quiet) toast(err.message || "خواندن خروجی ناموفق بود.", "error");
    }
  }

  async function toggleBackgroundOutput(id) {
    if (state.bgOpenOutputs[id] != null) {
      delete state.bgOpenOutputs[id];
      renderBackground();
      return;
    }
    await loadBackgroundOutput(id, false);
    renderBackground();
  }

  async function stopBackground(id) {
    try {
      const res = await fetch("/api/background/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "توقف فرایند ناموفق بود.");
      setBackgroundProcesses(data.processes || []);
      toast(`فرایند ${id} متوقف شد.`, "info");
    } catch (err) {
      toast(err.message || "توقف فرایند ناموفق بود.", "error");
    }
  }

  async function refreshCheckpoints(showToast) {
    try {
      const res = await fetch("/api/checkpoints", { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن فایل‌های تغییرکرده ناموفق بود.");
      setCheckpoints(data.checkpoints, true);
      if (showToast) {
        toast(state.checkpoints.length
          ? `${faNum(state.checkpoints.length)} نوبت تغییر فایل در این گفتگو هست.`
          : "هنوز فایلی در این گفتگو تغییر نکرده است.", "info");
      }
    } catch (err) {
      if (showToast) toast(err.message || "خواندن فایل‌های تغییرکرده ناموفق بود.", "error");
    }
  }

  let pendingRollback = null;

  function openDialog(dialog) {
    if (dialog && typeof dialog.showModal === "function" && !dialog.open) {
      dialog.showModal();
    }
  }

  function closeDialog(dialog) {
    if (dialog && dialog.open) dialog.close();
  }

  function rollbackCheckpoint(cp) {
    if (state.busy || state.checkpointBusy) return;
    pendingRollback = cp;
    els.rollbackLabel.textContent = cp.label || "";
    els.rollbackLabel.hidden = !cp.label;
    els.rollbackFiles.textContent = "";
    (cp.files || []).forEach((f) => {
      const li = el("li", "", f.path +
        (f.skipped ? " (رد شد)" : f.existed ? "" : " (ساخته‌شده در این نوبت، حذف می‌شود)"));
      li.dir = "ltr";
      els.rollbackFiles.appendChild(li);
    });
    openDialog(els.rollbackDialog);
  }

  async function confirmRollback() {
    const cp = pendingRollback;
    pendingRollback = null;
    closeDialog(els.rollbackDialog);
    if (!cp || state.busy || state.checkpointBusy) return;
    state.checkpointBusy = true;
    renderCheckpoints();
    try {
      const res = await fetch("/api/checkpoints/rollback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: cp.id }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "بازگردانی ناموفق بود.");
      if (data.checkpoints) setCheckpoints(data.checkpoints, false);
      const report = data.report || {};
      const changed = (report.restored || []).length + (report.deleted || []).length;
      toast(changed
        ? `بازگردانی انجام شد: ${faNum(changed)} فایل تغییر کرد.`
        : "بازگردانی انجام شد؛ فایلی نیاز به تغییر نداشت.",
        (report.errors || []).length ? "warn" : "good");
    } catch (err) {
      toast(err.message || "بازگردانی ناموفق بود.", "error");
    } finally {
      state.checkpointBusy = false;
      renderCheckpoints();
    }
  }

  const CHANGE_STATUS = {
    created: "ساخته‌شده در این نوبت",
    modified: "تغییرکرده",
    unchanged: "بدون تغییر نسبت به پیش از نوبت",
    deleted_now: "اکنون روی دیسک نیست",
    deleted: "در این نوبت حذف شد",
    skipped: "رد شد",
  };

  async function showCheckpointChanges(cp) {
    els.changesLabel.textContent = cp.label || "";
    els.changesLabel.hidden = !cp.label;
    els.changesList.textContent = "در حال خواندن تغییرات…";
    openDialog(els.changesDialog);
    try {
      const res = await fetch(
        `/api/checkpoints/changes?id=${encodeURIComponent(cp.id)}`,
        { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن تغییرات ناموفق بود.");
      const changes = data.changes || {};
      if (changes.label) {
        els.changesLabel.textContent = changes.label;
        els.changesLabel.hidden = false;
      }
      els.changesList.textContent = "";
      if (changes.legacy) {
        els.changesList.appendChild(div("change-file-note",
          "این نوبت پیش از ثبت محتوای پایان نوبت انجام شده است؛ " +
          "diff نسبت به محتوای فعلی فایل است و ممکن است تغییرات " +
          "نوبت‌های بعدی را هم نشان دهد."));
      }
      (changes.files || []).forEach((f) => {
        const block = div("change-file");
        const head = div("change-file-head");
        const name = span("change-file-path", f.path);
        name.dir = "ltr";
        head.appendChild(name);
        head.appendChild(span("change-file-status",
          CHANGE_STATUS[f.status] || f.status || ""));
        block.appendChild(head);
        if (f.skipped) {
          block.appendChild(div("change-file-note", f.skipped));
        } else if (f.diff_note) {
          block.appendChild(div("change-file-note", f.diff_note));
        } else if (f.binary) {
          block.appendChild(div("change-file-note",
            "فایل باینری است؛ پیش‌نمایش متنی ندارد و بازگردانی بایت‌به‌بایت انجام می‌شود."));
        } else if (f.diff) {
          const pre = el("pre", "change-diff");
          pre.dir = "ltr";
          f.diff.split("\n").forEach((line) => {
            const row = div("diff-line" +
              (line.startsWith("+") && !line.startsWith("+++") ? " diff-add"
                : line.startsWith("-") && !line.startsWith("---") ? " diff-del"
                : line.startsWith("@@") ? " diff-hunk" : ""), line || " ");
            pre.appendChild(row);
          });
          block.appendChild(pre);
          if (f.diff_truncated) {
            block.appendChild(div("change-file-note",
              "پیش‌نمایش بریده شد؛ فایل بزرگ است."));
          }
        }
        els.changesList.appendChild(block);
      });
      if (!(changes.files || []).length) {
        els.changesList.textContent = "فایلی در این نوبت ثبت نشده است.";
      }
    } catch (err) {
      els.changesList.textContent = err.message || "خواندن تغییرات ناموفق بود.";
    }
  }

  function flashMeter() {
    if (typeof els.contextMeter.animate !== "function" || reduceMotion) return;
    els.contextMeter.animate(
      [{ filter: "brightness(1.7)" }, { filter: "brightness(1)" }],
      { duration: 480, easing: "ease-out" }
    );
  }

  async function refreshContext(showToast) {
    try {
      const res = await fetch("/api/context", { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "به‌روزرسانی بودجه ناموفق بود.");
      updateContext(data.context);
      flashMeter();
      if (showToast) {
        const c = data.context;
        if (c.total == null) {
          toast("اندازهٔ دقیق زمینه بعد از اولین فراخوانی مدل معلوم می‌شود.", "info");
        } else {
          const pct = c.window ? Math.round((100 * c.total) / c.window) : 0;
          toast(`زمینه: ${faNum(c.total)} از ${faNum(c.window)} توکن (${faNum(pct)}٪)`, "info");
        }
      }
    } catch (err) {
      if (showToast) toast(err.message || "به‌روزرسانی بودجه ناموفق بود.", "error");
    }
  }

  async function compactNow() {
    if (state.busy || state.compacting) {
      toast("ایجنت هنوز در حال کار است؛ چند لحظه صبر کنید.", "info");
      return;
    }
    if (!state.connected) {
      toast("ارتباط با سرور برقرار نیست.", "error");
      return;
    }
    state.compacting = true;
    updateComposer();
    try {
      const res = await fetch("/api/compact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "فشرده‌سازی ناموفق بود.");
      if (data.context) updateContext(data.context);
      toast(
        data.compacted ? "تاریخچه فشرده شد." : "تاریخچه برای فشرده‌سازی کوتاه است.",
        data.compacted ? "good" : "info"
      );
    } catch (err) {
      toast(err.message || "فشرده‌سازی ناموفق بود.", "error");
    } finally {
      state.compacting = false;
      updateComposer();
      renderTyping();
    }
  }

  async function resetSession() {
    if (state.busy || state.compacting) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    if (!state.connected) {
      toast("ارتباط با سرور برقرار نیست.", "error");
      return;
    }
    try {
      const res = await fetch("/api/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "شروع گفتگوی جدید ناموفق بود.");
      closeSidebar();
      els.promptInput.focus();
    } catch (err) {
      toast(err.message || "خطا در شروع گفتگوی جدید.", "error");
    }
  }

  // ------------------------------------------------------------------
  // Agent mode, attachments, working directory
  // ------------------------------------------------------------------

  function closeMenus() {
    [els.modeMenu].forEach((menu) => { if (menu) menu.hidden = true; });
    [els.modeBtn].forEach((btn) => {
      if (btn) btn.setAttribute("aria-expanded", "false");
    });
  }

  function modeLabelFor(id) {
    const found = AGENT_MODES.find((m) => m.id === id);
    return found ? found.label : (AGENT_MODES[0].label);
  }

  function renderModeMenu() {
    if (!els.modeMenu) return;
    els.modeMenu.textContent = "";
    const blocked = !state.connected || !state.booted || state.busy
      || state.compacting || state.chatActionBusy || state.modeBusy;
    AGENT_MODES.forEach((mode) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "combo-option mode-option";
      btn.dataset.mode = mode.id;
      btn.setAttribute("role", "option");
      const active = state.mode === mode.id;
      btn.setAttribute("aria-selected", active ? "true" : "false");
      if (active) btn.dataset.active = "true";
      btn.disabled = blocked;
      const copy = span("mode-option-text");
      copy.append(
        span("combo-option-name", mode.label),
        span("mode-option-desc", mode.desc)
      );
      btn.append(copy, span("combo-check", active ? "✓" : ""));
      btn.addEventListener("click", () => changeMode(mode.id));
      els.modeMenu.appendChild(btn);
    });
  }

  async function changeMode(mode) {
    if (mode === state.mode) {
      closeMenus();
      return;
    }
    if (state.busy || state.compacting || state.chatActionBusy || state.modeBusy) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    if (!state.connected || !state.booted) {
      toast("ارتباط با سرور برقرار نیست.", "error");
      return;
    }
    state.modeBusy = true;
    closeMenus();
    updateComposer();
    try {
      const res = await fetch("/api/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "تغییر حالت ناموفق بود.");
      state.mode = data.mode || mode;
      renderModeMenu();
      updateComposer();
      toast(`حالت ایجنت: ${modeLabelFor(state.mode)}`, "good");
    } catch (err) {
      toast(err.message || "تغییر حالت ناموفق بود.", "error");
    } finally {
      state.modeBusy = false;
      updateComposer();
    }
  }

  function renderAttachments() {
    if (!els.attachmentList) return;
    els.attachmentList.textContent = "";
    const list = state.attachments || [];
    els.attachmentList.hidden = list.length === 0;
    list.forEach((att) => {
      const chip = div("attachment-chip");
      const name = span("attachment-name", att.name || "file");
      name.dir = "ltr";
      name.title = att.name || "";
      const size = span("attachment-size", att.kind === "image"
        ? `${faNum(Math.max(1, Math.round((att.size || 0) / 1024)))} کیلوبایت`
        : `${faNum(att.size || 0)} کاراکتر`);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "attachment-remove";
      remove.textContent = "×";
      remove.setAttribute("aria-label", `حذف ضمیمهٔ ${att.name || "فایل"}`);
      remove.addEventListener("click", () => {
        state.attachments = state.attachments.filter((a) => a.id !== att.id);
        renderAttachments();
        updateComposer();
        if (canSend()) els.promptInput.focus();
      });
      if (att.kind === "image" && att.data_url) {
        const thumb = document.createElement("img");
        thumb.className = "attachment-thumb";
        thumb.src = att.data_url;
        thumb.alt = att.name || "تصویر";
        chip.appendChild(thumb);
      }
      chip.append(name, size, remove);
      els.attachmentList.appendChild(chip);
    });
  }

  function readFileText(file) {
    if (typeof file.text === "function") return file.text();
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(reader.error || new Error("read failed"));
      reader.readAsText(file);
    });
  }

  function readFileDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(reader.error || new Error("read failed"));
      reader.readAsDataURL(file);
    });
  }

  // Shrink big screenshots before sending: max 1568px on the long side.
  // Small images and GIFs (animation) go as-is.
  async function prepareImage(file) {
    const dataUrl = await readFileDataUrl(file);
    if (file.type === "image/gif" || file.size <= 1500000) {
      return { data_url: dataUrl, size: file.size };
    }
    const img = await new Promise((resolve, reject) => {
      const node = new Image();
      node.onload = () => resolve(node);
      node.onerror = reject;
      node.src = dataUrl;
    });
    const scale = Math.min(1, 1568 / Math.max(img.naturalWidth, img.naturalHeight));
    if (scale >= 1) return { data_url: dataUrl, size: file.size };
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.naturalWidth * scale);
    canvas.height = Math.round(img.naturalHeight * scale);
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    const outType = file.type === "image/png" ? "image/png" : "image/jpeg";
    const out = canvas.toDataURL(outType, 0.87);
    if (out.length >= dataUrl.length) return { data_url: dataUrl, size: file.size };
    return { data_url: out, size: Math.round(out.length * 3 / 4) };
  }

  async function addFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (!state.connected || !state.booted) {
      toast("ارتباط با سرور برقرار نیست.", "error");
      return;
    }
    let total = state.attachments.reduce(
      (sum, att) => sum + (att.kind === "image" ? 0 : att.content.length), 0);
    let imageTotal = state.attachments.reduce(
      (sum, att) => sum + (att.kind === "image" ? att.size : 0), 0);
    for (const file of files) {
      if (IMAGE_TYPES.includes(file.type)) {
        const imageCount = state.attachments.filter((a) => a.kind === "image").length;
        if (imageCount >= MAX_IMAGES) {
          toast(`حداکثر ${faNum(MAX_IMAGES)} تصویر می‌توانید ضمیمه کنید.`, "warn", 4500);
          continue;
        }
        if (file.size > MAX_IMAGE_BYTES) {
          toast(`تصویر «${file.name}» بیش از ${faNum(5)} مگابایت است و ضمیمه نشد.`, "error", 4500);
          continue;
        }
        try {
          const prepared = await prepareImage(file);
          if (imageTotal + prepared.size > MAX_IMAGE_TOTAL_BYTES) {
            toast("حجم مجموع تصویرها بیش از حد مجاز است.", "warn", 4500);
            continue;
          }
          imageTotal += prepared.size;
          state.attachments.push({
            id: `a${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
            kind: "image",
            name: file.name || "image.png",
            data_url: prepared.data_url,
            size: prepared.size,
          });
        } catch (_) {
          toast(`خواندن تصویر «${file.name}» ممکن نشد.`, "error", 4500);
        }
        continue;
      }
      if (state.attachments.filter((a) => a.kind !== "image").length >= MAX_ATTACHMENT_FILES) {
        toast(`حداکثر ${faNum(MAX_ATTACHMENT_FILES)} فایل می‌توانید ضمیمه کنید.`, "warn", 4500);
        break;
      }
      if (file.size > 1000000) {
        toast(`فایل «${file.name}» برای ضمیمه‌کردن خیلی بزرگ است.`, "error", 4500);
        continue;
      }
      try {
        const content = await readFileText(file);
        if (content.includes("\0")) {
          toast(`فایل «${file.name}» متنی نیست و ضمیمه نشد.`, "error", 4500);
          continue;
        }
        if (content.length > MAX_ATTACHMENT_CHARS) {
          toast(`فایل «${file.name}» بیش از ${faNum(MAX_ATTACHMENT_CHARS)} کاراکتر دارد.`, "error", 4500);
          continue;
        }
        if (total + content.length > MAX_ATTACHMENT_TOTAL) {
          toast("حجم مجموع فایل‌های ضمیمه بیش از حد مجاز است.", "warn", 4500);
          break;
        }
        total += content.length;
        state.attachments.push({
          id: `a${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
          name: file.name || "file.txt",
          content,
          size: content.length,
        });
      } catch (_) {
        toast(`خواندن فایل «${file.name}» ممکن نشد.`, "error", 4500);
      }
    }
    renderAttachments();
    updateComposer();
    if (canSend()) els.promptInput.focus();
  }

  function showCwdError(message) {
    if (!els.cwdError) return;
    if (!message) {
      els.cwdError.hidden = true;
      els.cwdError.textContent = "";
      return;
    }
    els.cwdError.hidden = false;
    els.cwdError.textContent = message;
  }

  function openCwdDialog() {
    if (!els.cwdDialog) return;
    if (!state.connected || !state.booted) {
      toast("ارتباط با سرور برقرار نیست.", "error");
      return;
    }
    if (state.busy || state.compacting || state.cwdSaving) {
      toast("تا پایان کار فعلی صبر کنید.", "info");
      return;
    }
    if (els.cwdCurrent) els.cwdCurrent.textContent = (state.project && state.project.cwd) || "—";
    if (els.cwdInput) els.cwdInput.value = (state.project && state.project.cwd) || "";
    showCwdError("");
    if (typeof els.cwdDialog.showModal === "function") {
      if (!els.cwdDialog.open) els.cwdDialog.showModal();
    } else {
      els.cwdDialog.setAttribute("open", "");
    }
    if (els.cwdInput) {
      els.cwdInput.focus();
      els.cwdInput.select();
    }
  }

  function closeCwdDialog() {
    if (!els.cwdDialog) return;
    if (typeof els.cwdDialog.close === "function") {
      if (els.cwdDialog.open) els.cwdDialog.close();
    } else {
      els.cwdDialog.removeAttribute("open");
    }
  }

  let dirBrowserPath = "";
  let dirBrowserParent = "";

  async function loadDirectories(path) {
    if (!els.dirList) return;
    els.dirList.textContent = "";
    const loading = document.createElement("div");
    loading.className = "dir-empty";
    loading.textContent = "در حال خواندن پوشه‌ها…";
    els.dirList.appendChild(loading);
    try {
      const q = path ? `?path=${encodeURIComponent(path)}` : "";
      const res = await fetch(`/api/directories${q}`, { headers: { Accept: "application/json" } });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "خواندن پوشه‌ها ممکن نشد.");
      dirBrowserPath = data.path || "";
      dirBrowserParent = data.parent || "";
      if (els.dirBrowserPath) {
        els.dirBrowserPath.textContent = dirBrowserPath;
        els.dirBrowserPath.title = dirBrowserPath;
      }
      if (els.dirUpBtn) els.dirUpBtn.disabled = !dirBrowserParent;
      els.dirList.textContent = "";
      const dirs = Array.isArray(data.directories) ? data.directories : [];
      if (!dirs.length) {
        const empty = document.createElement("div");
        empty.className = "dir-empty";
        empty.textContent = "زیرپوشه‌ای اینجا نیست.";
        els.dirList.appendChild(empty);
      }
      for (const d of dirs) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "dir-item";
        btn.setAttribute("role", "option");
        btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/></svg>';
        const label = document.createElement("span");
        label.textContent = d.name;
        label.dir = "auto";
        btn.appendChild(label);
        btn.addEventListener("click", () => loadDirectories(d.path));
        els.dirList.appendChild(btn);
      }
    } catch (err) {
      els.dirList.textContent = "";
      const empty = document.createElement("div");
      empty.className = "dir-empty";
      empty.textContent = err.message || "خواندن پوشه‌ها ممکن نشد.";
      els.dirList.appendChild(empty);
    }
  }

  function toggleDirBrowser() {
    if (!els.dirBrowser) return;
    const opening = els.dirBrowser.hidden;
    els.dirBrowser.hidden = !opening;
    if (opening) {
      const typed = String(els.cwdInput ? els.cwdInput.value : "").trim();
      loadDirectories(typed || (state.project && state.project.cwd) || "");
    }
  }

  async function changeCwd(ev) {
    if (ev) ev.preventDefault();
    if (state.cwdSaving) return;
    const cwd = String(els.cwdInput ? els.cwdInput.value : "").trim();
    if (!cwd) {
      showCwdError("مسیر پوشه را وارد کنید.");
      if (els.cwdInput) els.cwdInput.focus();
      return;
    }
    if (!state.connected || !state.booted) {
      showCwdError("ارتباط با سرور برقرار نیست.");
      return;
    }
    state.cwdSaving = true;
    showCwdError("");
    updateComposer();
    try {
      const res = await fetch("/api/project", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cwd }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "تغییر پوشه ناموفق بود.");
      if (data.project) {
        state.project = data.project;
        updateSidebar();
      }
      closeCwdDialog();
      toast("پوشهٔ کاری تغییر کرد.", "good");
    } catch (err) {
      showCwdError(err.message || "تغییر پوشه ناموفق بود.");
    } finally {
      state.cwdSaving = false;
      updateComposer();
    }
  }

  // ------------------------------------------------------------------
  // Slash command menu
  // ------------------------------------------------------------------

  function hideSlashMenu() {
    if (!els.slashMenu) return;
    els.slashMenu.hidden = true;
    els.slashMenu.textContent = "";
    slashItems = [];
    slashIndex = 0;
    if (els.promptInput) els.promptInput.setAttribute("aria-expanded", "false");
  }

  function slashMatches() {
    const value = els.promptInput.value || "";
    const match = /^\/([^\s]*)$/.exec(value);
    if (!match) return null;
    const query = match[1].toLowerCase();
    return SLASH_COMMANDS.filter((cmd) => cmd.name.slice(1).toLowerCase().startsWith(query));
  }

  function highlightSlash() {
    if (!els.slashMenu) return;
    els.slashMenu.querySelectorAll(".slash-item").forEach((node, idx) => {
      const active = idx === slashIndex;
      node.dataset.active = active ? "true" : "false";
      node.setAttribute("aria-selected", active ? "true" : "false");
      if (active && typeof node.scrollIntoView === "function") {
        node.scrollIntoView({ block: "nearest" });
      }
    });
  }

  function renderSlashMenu() {
    if (!els.slashMenu) return;
    const canShow = state.connected && state.booted && !state.busy && !state.compacting;
    const matches = canShow ? slashMatches() : null;
    if (!matches || matches.length === 0) {
      hideSlashMenu();
      return;
    }
    slashItems = matches;
    if (slashIndex >= slashItems.length) slashIndex = 0;
    els.slashMenu.textContent = "";
    matches.forEach((cmd, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "slash-item";
      btn.dataset.command = cmd.name;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", idx === slashIndex ? "true" : "false");
      if (idx === slashIndex) btn.dataset.active = "true";
      const name = span("slash-name", cmd.name);
      name.dir = "ltr";
      const desc = span("slash-desc", cmd.desc);
      btn.append(name, desc);
      btn.addEventListener("pointerdown", (e) => e.preventDefault());
      btn.addEventListener("click", () => selectSlash(idx, true));
      btn.addEventListener("mouseenter", () => {
        slashIndex = idx;
        highlightSlash();
      });
      els.slashMenu.appendChild(btn);
    });
    els.slashMenu.hidden = false;
    els.promptInput.setAttribute("aria-expanded", "true");
  }

  async function selectSlash(index, execute) {
    const cmd = slashItems[index];
    if (!cmd) return;
    if (execute) {
      hideSlashMenu();
      discardVoiceSession();
      els.promptInput.value = "";
      autoResize();
      await handleSlashCommand(cmd.name);
      updateComposer();
      if (canSend()) els.promptInput.focus();
      return;
    }
    els.promptInput.value = `${cmd.name} `;
    hideSlashMenu();
    autoResize();
    updateComposer();
    els.promptInput.focus();
    const len = els.promptInput.value.length;
    els.promptInput.setSelectionRange(len, len);
  }

  // ------------------------------------------------------------------
  // Composer + commands
  // ------------------------------------------------------------------

  function canSend() {
    return state.connected && state.booted && !state.busy && !state.submitting && !state.compacting;
  }

  function autoResize() {
    const ta = els.promptInput;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 180)}px`;
  }

  function updateStatusLine() {
    const status = els.composerStatus;
    const text = els.composerStatusText;
    if (!state.connected) {
      status.dataset.state = "offline";
      text.textContent = "ارتباط با سرور قطع شد؛ در حال تلاش مجدد…";
    } else if (!state.booted) {
      status.dataset.state = "busy";
      text.textContent = "در حال اتصال…";
    } else if (state.compacting) {
      status.dataset.state = "busy";
      text.textContent = "در حال فشرده‌سازی تاریخچه…";
    } else if (state.busy) {
      status.dataset.state = "busy";
      text.textContent = state.pendingPermission ? "در انتظار اجازهٔ شما…" : "ایجنت در حال کار است…";
    } else if (!state.settings.has_api_key) {
      status.dataset.state = "warn";
      text.textContent = "کلید API تنظیم نشده — از تنظیمات وارد کنید";
    } else {
      status.dataset.state = "ready";
      text.textContent = "آماده — خواندن خودکار، تغییرات با اجازهٔ شما";
    }
  }

  function updateComposer() {
    const editable = state.connected && state.booted;
    els.promptInput.disabled = !editable;
    els.promptInput.placeholder = !editable
      ? "ارتباط با سرور برقرار نیست…"
      : state.busy
        ? "ایجنت در حال کار است… می‌توانید پیام بعدی را بنویسید"
        : "هر کاری هست بپرس، برای دیدن دستورها / را تایپ کنید…";

    const hasDraft = els.promptInput.value.trim().length > 0 || state.attachments.length > 0;
    els.sendBtn.disabled = !(canSend() && hasDraft);
    if (els.stopBtn) els.stopBtn.hidden = !(state.busy || state.compacting);
    const blockTools = !editable || state.busy || state.compacting;
    const blockChats = blockTools || state.chatActionBusy;
    els.compactBtn.disabled = blockTools;
    els.compactBtnLabel.textContent = state.compacting ? "در حال فشرده‌سازی…" : "فشرده‌سازی";
    els.refreshContextBtn.disabled = !editable;
    els.newChatBtn.disabled = blockChats;
    setChatControlsDisabled(blockChats);

    if (els.modeLabel) els.modeLabel.textContent = modeLabelFor(state.mode);
    if (els.modeBtn) els.modeBtn.disabled = !editable;
    if (els.attachBtn) els.attachBtn.disabled = blockTools;
    if (els.micBtn) els.micBtn.disabled = blockTools && voice.status !== "recording";
    if (els.cwdBtn) els.cwdBtn.disabled = blockTools || state.chatActionBusy || state.cwdSaving;

    if (blockTools) closeMenus();
    if (blockTools) hideSlashMenu();

    document.querySelectorAll(".suggestion").forEach((btn) => {
      btn.disabled = !canSend();
    });
    updateSettingsButtons();
    updateStatusLine();
  }

  async function handleSlashCommand(text) {
    const name = text.split(/\s+/)[0].toLowerCase();
    if (name === "/help") {
      openHelp();
      return;
    }
    if (name === "/prompts") {
      await openPromptPicker();
      return;
    }
    if (name === "/context") {
      await refreshContext(true);
      return;
    }
    if (name === "/compact") {
      await compactNow();
      return;
    }
    if (name === "/new") {
      await createNewChat();
      return;
    }
    if (name === "/clear") {
      await resetSession();
      return;
    }
    if (name === "/settings") {
      openSettings();
      return;
    }
    if (name === "/checkpoints") {
      await refreshCheckpoints(true);
      showFilesSidebar();
      return;
    }
    if (name === "/bg") {
      await refreshBackground();
      showFilesSidebar();
      return;
    }
    if (name === "/exit" || name === "/quit") {
      toast("برای بستن Web UI، در ترمینال Ctrl+C بزنید.", "info");
      return;
    }
    toast(`دستور ناشناخته: ${name} — /help را امتحان کنید.`, "error");
  }

  async function submitPrompt() {
    const text = els.promptInput.value.trim();
    const attachments = state.attachments.map((att) => att.kind === "image"
      ? { kind: "image", name: att.name, data_url: att.data_url }
      : { name: att.name, content: att.content });
    if ((!text && !attachments.length) || !canSend()) return;

    if (text.startsWith("/") && !attachments.length) {
      hideSlashMenu();
      discardVoiceSession();
      els.promptInput.value = "";
      autoResize();
      await handleSlashCommand(text);
      updateComposer();
      if (canSend()) els.promptInput.focus();
      return;
    }

    state.submitting = true;
    hideSlashMenu();
    updateComposer();
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, attachments }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "ارسال پیام ناموفق بود.");
      discardVoiceSession();
      els.promptInput.value = "";
      state.attachments = [];
      renderAttachments();
      autoResize();
      scrollToBottom(true);
    } catch (err) {
      toast(err.message || "ارتباط با سرور برقرار نشد.", "error");
    } finally {
      state.submitting = false;
      updateComposer();
      renderTyping();
      if (canSend()) els.promptInput.focus();
    }
  }

  // ------------------------------------------------------------------
  // Chat scaffolding
  // ------------------------------------------------------------------

  function isNearBottom() {
    const c = els.chat;
    return c.scrollHeight - c.scrollTop - c.clientHeight < 140;
  }

  function scrollToBottom(smooth) {
    requestAnimationFrame(() => {
      const top = els.chat.scrollHeight;
      if (smooth && !reduceMotion) {
        els.chat.scrollTo({ top, behavior: "smooth" });
      } else {
        els.chat.scrollTop = top;
      }
    });
  }

  function renderChat() {
    els.chatInner.textContent = "";
    typingEl = null;

    if (!state.booted) {
      els.chatInner.appendChild(div("boot-note", "در حال اتصال به کارگاه…"));
      return;
    }

    if (state.timeline.length === 0 && !state.pendingPermission && !state.busy) {
      els.chatInner.appendChild(renderEmptyState());
      renderTyping();
      return;
    }

    state.timeline.forEach((item) => els.chatInner.appendChild(itemElement(item)));

    if (state.pendingPermission) {
      const hasTool = state.timeline.some((it) => it.id === state.pendingPermission.item_id);
      if (!hasTool) els.chatInner.appendChild(standalonePermissionElement(state.pendingPermission));
    }
    renderTyping();
  }

  let streamEl = null;
  let streamText = "";
  function clearStreamEl() {
    if (streamEl) { streamEl.remove(); streamEl = null; }
    streamText = "";
  }
  function onTextDelta(text) {
    if (!text) return;
    streamText += text;
    if (!streamEl) {
      streamEl = div("msg msg-assistant msg-streaming");
      const body = div("assistant-body");
      const card = div("assistant-card md stream-card");
      body.appendChild(card);
      streamEl.appendChild(body);
      els.chatInner.appendChild(streamEl);
    }
    const card = streamEl.querySelector(".stream-card");
    card.textContent = streamText;
    if (isNearBottom()) scrollToBottom(false);
  }
  function onStep(step) {
    // A new model step after tool calls: streamed text so far belongs
    // to the previous step; the final item replaces it.
    clearStreamEl();
    renderTyping();
  }

  function renderTyping() {
    if (typingEl) {
      typingEl.remove();
      typingEl = null;
    }
    const last = state.timeline[state.timeline.length - 1];
    const lastToolBusy = last && last.kind === "tool" && (last.status === "running" || last.status === "waiting");
    const lastAssistant = last && last.kind === "assistant";
    const show = state.connected && state.busy && state.booted
      && !state.pendingPermission && !lastToolBusy && !lastAssistant;
    if (!show) return;

    typingEl = div("typing");
    const dots = span("typing-dots");
    dots.setAttribute("aria-hidden", "true");
    dots.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
    typingEl.append(dots, span("", "در حال فکر کردن…"));
    els.chatInner.appendChild(typingEl);
    if (isNearBottom()) scrollToBottom(false);
  }

  function appendItemElement(item, scroll) {
    const empty = els.chatInner.querySelector(".empty-state");
    if (empty) empty.remove();
    const node = itemElement(item);
    if (typingEl && typingEl.parentNode === els.chatInner) {
      els.chatInner.insertBefore(node, typingEl);
    } else {
      els.chatInner.appendChild(node);
    }
    if (scroll) scrollToBottom(false);
  }

  function addTimelineItem(item) {
    if (!item || state.timeline.some((it) => it.id === item.id)) return;
    const stick = item.kind === "user" || isNearBottom();
    state.timeline.push(item);
    appendItemElement(item, stick);
    if (item.kind === "user" || item.kind === "assistant") syncActiveChatFromTimeline();
    renderTyping();
  }

  function patchItem(itemId, patch) {
    const item = state.timeline.find((it) => it.id === itemId);
    if (!item) return;
    Object.assign(item, patch);
    refreshItem(itemId);
  }

  function refreshItem(itemId) {
    const item = state.timeline.find((it) => it.id === itemId);
    const old = els.chatInner.querySelector(`[data-item-id="${itemId}"]`);
    if (!item || !old) {
      renderChat();
      return;
    }
    old.replaceWith(itemElement(item));
  }

  function onPermissionRequest(permission) {
    if (!permission) return;
    state.pendingPermission = permission;
    const hasTool = state.timeline.some((it) => it.id === permission.item_id);
    if (hasTool) {
      refreshItem(permission.item_id);
    } else {
      renderChat();
    }
    updateComposer();
    renderTyping();
    requestAnimationFrame(() => {
      const card = els.chatInner.querySelector(".perm-card");
      if (card) card.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
    });
  }

  function onPermissionResolved(ev) {
    const wasPending = state.pendingPermission;
    state.pendingPermission = null;
    if (ev.item_id) {
      const item = state.timeline.find((it) => it.id === ev.item_id);
      if (item) {
        Object.assign(item, ev.patch || {});
        refreshItem(ev.item_id);
      } else {
        renderChat();
      }
    } else {
      renderChat();
    }
    if (wasPending && wasPending.id === ev.id) {
      if (ev.decision === "always") toast("برای این گفتگو ذخیره شد؛ از نوار زیر پیام قابل لغو است.", "good");
      else if (ev.decision === "yes") toast("اجازه داده شد؛ ابزار در حال اجراست.", "info");
      else toast("درخواست رد شد؛ ایجنت نتیجه را می‌بیند.", "info");
    }
    updateComposer();
    renderTyping();
  }

  // ------------------------------------------------------------------
  // Empty state (hero)
  // ------------------------------------------------------------------

  const HERO_HTML = `
    <div class="hero">
      <div class="hero-copy">
        <span class="hero-kicker">کارگاه کدنویسی محلی</span>
        <h1>بساز، بخوان، <em>بیازمای.</em></h1>
        <p>devagent با ابزارهای واقعی در پروژهٔ شما کار می‌کند: فایل را می‌خواند، با اجازهٔ شما ویرایش می‌کند و خروجی تست را می‌بیند. زمینه را هم خودش مدیریت می‌کند تا گفتگوهای طولانی جا شوند.</p>
      </div>
      <div class="hero-terminal" aria-hidden="true">
        <div class="term-bar"><span></span><span></span><span></span><b>devagent — project</b></div>
        <div class="term-body">
          <div><span class="t-prompt">›</span> باگ parse_duration را پیدا و رفع کن</div>
          <div class="t-dim">grep_search  def parse_duration</div>
          <div class="t-dim">read_file    utils.py</div>
          <div class="t-warn">edit_file    utils.py  ·  در انتظار اجازه</div>
          <div class="t-ok">run_bash     python verify.py  ·  5400 ✓</div>
          <div class="t-caret">› <i></i></div>
        </div>
      </div>
    </div>
    <div class="suggestions">
      <button class="suggestion" type="button" data-prompt="باگ parse_duration را در utils.py پیدا کن، کوتاه توضیح بده و با یک ویرایش کوچک رفعش کن؛ بعد تست‌ها را اجرا کن.">
        <span class="suggestion-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18v3h3l6.3-6.3a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.3-2.3 2.3-2.3Z"/></svg></span>
        <span><b>رفع باگ نمونه</b><small>parse_duration(&quot;1h30m&quot;) باید ۵۴۰۰ برگرداند</small></span>
      </button>
      <button class="suggestion" type="button" data-prompt="ساختار پروژه را بررسی کن و یک نقشهٔ کوتاه از فایل‌های مهم و نحوهٔ اجرای تست‌ها بده.">
        <span class="suggestion-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/></svg></span>
        <span><b>شناخت پروژه</b><small>گشتن در فایل‌ها، خواندن AGENTS.md و تست‌ها</small></span>
      </button>
      <button class="suggestion" type="button" data-prompt="تست‌های پروژه را اجرا کن، خروجی را خلاصه کن و اگر خطایی هست ریشه‌اش را پیدا کن.">
        <span class="suggestion-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M8 4h8M10 4v5l-4.5 8a2 2 0 0 0 1.7 3h9.6a2 2 0 0 0 1.7-3L14 9V4M7.5 15h9"/></svg></span>
        <span><b>اجرای تست‌ها</b><small>اجرای pytest و تحلیل خروجی</small></span>
      </button>
    </div>`;

  function renderEmptyState() {
    const wrap = div("empty-state");
    wrap.innerHTML = HERO_HTML;
    wrap.querySelectorAll(".suggestion").forEach((btn) => {
      btn.disabled = !canSend();
      btn.addEventListener("click", () => {
        const prompt = btn.dataset.prompt || "";
        els.promptInput.value = prompt;
        autoResize();
        updateComposer();
        els.promptInput.focus();
        els.promptInput.setSelectionRange(prompt.length, prompt.length);
      });
    });
    return wrap;
  }

  // ------------------------------------------------------------------
  // Timeline item renderers
  // ------------------------------------------------------------------

  function itemElement(item) {
    if (!item || !item.kind) return div("note", "رویداد ناشناخته");
    switch (item.kind) {
      case "user": return userElement(item);
      case "assistant": return assistantElement(item);
      case "tool": return toolElement(item);
      case "note": return noteElement(item);
      default: return noteElement({ content: String(item.content || ""), tone: "info" });
    }
  }

  function userElement(item) {
    const wrap = div("msg msg-user");
    wrap.dataset.itemId = item.id;
    const bubble = div("bubble-user");
    if (item.content) bubble.appendChild(div("user-text", item.content));
    if (Array.isArray(item.attachments) && item.attachments.length) {
      const list = div("user-attachments");
      item.attachments.forEach((att) => {
        const chip = div("user-attachment");
        if (att.kind === "image" && att.thumbnail) {
          const thumb = document.createElement("img");
          thumb.className = "user-attachment-thumb";
          thumb.src = att.thumbnail;
          thumb.alt = att.name || "تصویر";
          chip.appendChild(thumb);
        }
        const name = span("user-attachment-name", att.name || "file");
        name.dir = "ltr";
        chip.append(name, span("user-attachment-size", att.kind === "image"
          ? `${faNum(Math.max(1, Math.round((att.size || 0) / 1024)))} کیلوبایت`
          : `${faNum(att.size || 0)} کاراکتر`));
        list.appendChild(chip);
      });
      bubble.appendChild(list);
    }
    if (item.prefetched) bubble.appendChild(div("user-meta", "درخت پروژه به این پیام ضمیمه شد"));
    wrap.appendChild(bubble);
    return wrap;
  }

  function assistantElement(item) {
    const tone = item.tone || "normal";
    const wrap = div("msg msg-assistant");
    wrap.dataset.itemId = item.id;
    wrap.dataset.tone = tone;

    const avatar = div("assistant-avatar", "›_");
    avatar.setAttribute("aria-hidden", "true");

    const body = div("assistant-body");
    const head = div("assistant-head");
    head.appendChild(span("assistant-name", "devagent"));
    if (tone === "warn") head.appendChild(span("assistant-tone", "متوقف شد"));
    if (tone === "error") head.appendChild(span("assistant-tone", "خطا"));

    const card = div("assistant-card md");
    renderMarkdown(card, item.content || "");
    body.append(head, card);
    if (item.usage && item.usage.total_tokens) {
      const u = item.usage;
      let label = `مصرف این نوبت: ${Number(u.total_tokens).toLocaleString("fa-IR")} توکن (ورودی ${Number(u.prompt_tokens || 0).toLocaleString("fa-IR")} / خروجی ${Number(u.completion_tokens || 0).toLocaleString("fa-IR")})`;
      if (typeof u.cost === "number") label += ` · هزینه ≈ ${u.cost.toFixed(4)}`;
      body.appendChild(div("usage-line", label));
    }
    wrap.append(avatar, body);
    return wrap;
  }

  // Each line is its own RTL block, and every latin run (filenames,
  // ids, run_bash, numbers) is wrapped in <bdi dir="ltr"> so a line
  // starting or ending with English never flips the Persian order.
  function bidiText(text) {
    const wrap = div("note-text");
    wrap.dir = "rtl";
    String(text || "").split("\n").forEach((line) => {
      const row = div("note-line");
      row.dir = "rtl";
      const parts = line.split(
        /([A-Za-z0-9][A-Za-z0-9_./\\:@+~-]*)/g);
      parts.forEach((part) => {
        if (!part) return;
        if (/^[A-Za-z0-9]/.test(part)) {
          const bdi = document.createElement("bdi");
          bdi.className = "bidi-isolate";
          bdi.dir = "ltr";
          bdi.textContent = part;
          row.appendChild(bdi);
        } else {
          row.appendChild(document.createTextNode(part));
        }
      });
      if (!row.childNodes.length) row.appendChild(document.createTextNode("\u00a0"));
      wrap.appendChild(row);
    });
    return wrap;
  }

  function noteElement(item) {
    const node = div("note");
    node.dir = "rtl";
    node.dataset.itemId = item.id;
    node.dataset.tone = item.tone || "info";
    const mark = item.tone === "good" ? "✓" : item.tone === "warn" ? "!" : "•";
    const icon = span("", mark);
    icon.setAttribute("aria-hidden", "true");
    node.append(icon, bidiText(item.content || ""));
    return node;
  }

  const TOOL_ICONS = {
    read_file: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h8l4 4v14H6V3Z"/><path d="M14 3v4h4M9 12h6M9 16h6"/></svg>',
    write_file: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4l10-10-4-4L4 16v4Z"/><path d="M13 7l4 4"/></svg>',
    edit_file: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5Z"/></svg>',
    run_bash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7l5 5-5 5M13 17h6"/></svg>',
    glob_files: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/></svg>',
    grep_search: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>',
    web_fetch: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18"/></svg>',
    task: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5v4m0 0-5.5 5m5.5-5 5.5 5"/></svg>',
    web_search: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6"/><path d="m20 20-5.5-5.5M7 10h6M10 7a9 9 0 0 1 0 6M10 7a9 9 0 0 0 0 6"/></svg>',
  };

  const TOOL_ACTIONS = {
    read_file: "خواندن فایل",
    write_file: "نوشتن فایل",
    edit_file: "ویرایش فایل",
    run_bash: "اجرای دستور شل",
    glob_files: "پیدا کردن فایل‌ها",
    grep_search: "جست‌وجو در فایل‌ها",
    background_list: "فهرست فرایندهای پس‌زمینه",
    background_output: "خروجی فرایند پس‌زمینه",
    background_stop: "توقف فرایند پس‌زمینه",
    web_fetch: "خواندن صفحهٔ وب",
    web_search: "جست‌وجو در وب",
    task: "زیرایجنت",
    remember: "به خاطر بسپار",
    skill: "خواندن مهارت",
  };

  const STATUS_LABELS = {
    running: "در حال اجرا",
    waiting: "در انتظار اجازه",
    done: "انجام شد",
    error: "خطا",
    denied: "رد شد",
  };

  function toolSummary(item) {
    const a = item.args;
    if (!a || typeof a !== "object") return "";
    switch (item.name) {
      case "read_file":
      case "write_file":
      case "edit_file":
        return String(a.path ?? "");
      case "run_bash":
        return String(a.command ?? "") + (a.background ? "  (پس‌زمینه)" : "");
      case "background_output":
      case "background_stop":
        return String(a.process_id ?? "");
      case "web_fetch":
        return String(a.url ?? "");
      case "web_search":
        return String(a.query ?? "");
      case "task":
        return String(a.task ?? "").slice(0, 120);
      case "remember":
        return String(a.note ?? "");
      case "skill":
        return String(a.name ?? "");
      case "glob_files":
        return String(a.pattern ?? "");
      case "grep_search":
        return String(a.pattern ?? "") + (a.path ? `  ·  ${a.path}` : "");
      default:
        try { return JSON.stringify(a).slice(0, 90); } catch (_) { return ""; }
    }
  }

  function toolModeLabel(item) {
    if (item.decision === "ask") return "با اجازهٔ شما";
    if (item.decision === "deny") return "دستور خطرناک";
    if (item.decision === "allow") return "خودکار";
    if (item.decision === "error") return "فراخوانی نامعتبر";
    return "";
  }

  const MAX_TOOL_OUTPUT = 16000;

  function displayOutput(output) {
    const text = String(output);
    if (text.length <= MAX_TOOL_OUTPUT) return text;
    const headLen = Math.floor(MAX_TOOL_OUTPUT * 0.6);
    const tailLen = Math.floor(MAX_TOOL_OUTPUT * 0.35);
    const omitted = text.length - headLen - tailLen;
    const marker = `\n… [${faNum(omitted)} کاراکتر برای نمایش حذف شد] …\n`;
    return text.slice(0, headLen) + marker + text.slice(-tailLen);
  }

  function toolElement(item) {
    const wrap = div("tool-item");
    wrap.dataset.itemId = item.id;

    const card = div("tool-card");
    card.dataset.status = item.status || "running";
    card.dataset.tool = item.name || "";

    const main = div("tool-main");
    const icon = div("tool-icon");
    icon.dataset.tool = item.name || "";
    icon.innerHTML = TOOL_ICONS[item.name] || TOOL_ICONS.run_bash;

    const info = div("tool-info");
    const title = div("tool-title");
    title.append(span("tool-name", item.name || "tool"), span("tool-summary", toolSummary(item)));
    const subBits = [TOOL_ACTIONS[item.name] || "ابزار"];
    if (item.name === "task") {
      const type = item.subagent_type || (item.args && item.args.subagent_type);
      if (type) subBits.push(type === "explore" ? "کاوش (فقط‌خواندنی)" : "عمومی");
      if (item.subagent_status === "running" && item.subagent_detail) {
        subBits.push(item.subagent_detail);
      }
    } else if (item.parent_call_id) {
      subBits.push("زیرایجنت");
    }
    const mode = toolModeLabel(item);
    if (mode) subBits.push(mode);
    const sub = div("tool-sub", subBits.join(" · "));
    if (item.reason) sub.title = item.reason;
    info.append(title, sub);

    const status = span("tool-status", STATUS_LABELS[item.status] || item.status || "");
    main.append(icon, info, status);
    card.appendChild(main);

    const pending = state.pendingPermission;
    if (pending && (item.id === pending.item_id || item.permission_id === pending.id)) {
      card.appendChild(permissionCard(pending));
    }

    if (item.output !== null && item.output !== undefined) {
      const details = document.createElement("details");
      details.className = "tool-output-wrap";
      if (item.status === "error" || item.status === "denied") details.open = true;
      const outputText = displayOutput(item.output);
      const lines = outputText.split("\n").length;
      const summary = document.createElement("summary");
      summary.textContent = item.name === "task"
        ? `مشاهدهٔ گزارش زیرایجنت (${faNum(lines)} خط)`
        : `مشاهدهٔ نتیجه (${faNum(lines)} خط)`;
      const pre = document.createElement("pre");
      pre.className = "tool-output";
      pre.textContent = outputText;
      details.append(summary, pre);
      card.appendChild(details);
    }

    wrap.appendChild(card);
    return wrap;
  }

  function standalonePermissionElement(permission) {
    const wrap = div("tool-item");
    wrap.dataset.permissionWrap = permission.id;
    const card = div("tool-card");
    card.dataset.status = "waiting";
    card.appendChild(permissionCard(permission));
    wrap.appendChild(card);
    return wrap;
  }

  // ------------------------------------------------------------------
  // Permission card
  // ------------------------------------------------------------------

  function appendDiffLines(container, text, marker, className) {
    String(text ?? "").replace(/\r?\n$/, "").split("\n").forEach((line) => {
      container.appendChild(span(`diff-line ${className}`, `${marker} ${line}`));
    });
  }

  function permissionCard(permission) {
    const tool = permission.tool || "";
    const args = permission.args && typeof permission.args === "object" ? permission.args : {};

    const card = div("perm-card");
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", `درخواست مجوز برای ${tool}`);

    const head = div("perm-head");
    const icon = span("perm-icon", "!");
    icon.setAttribute("aria-hidden", "true");
    const htext = document.createElement("div");
    const action = TOOL_ACTIONS[tool] || tool;
    const path = args.path ? ` ${args.path}` : "";
    htext.append(div("perm-title", "نیاز به اجازهٔ شما"), div("perm-reason", `${action}${path}`));
    head.append(icon, htext);
    card.appendChild(head);

    const body = div("perm-body");
    if (tool === "edit_file") {
      const file = span("perm-file", `${tool}  ·  ${args.path || ""}`);
      const diff = div("diff-view");
      appendDiffLines(diff, args.old_string, "-", "diff-del");
      appendDiffLines(diff, args.new_string, "+", "diff-add");
      body.append(file, diff);
    } else if (tool === "write_file") {
      const content = String(args.content ?? "");
      body.append(
        span("perm-file", `${tool}  ·  ${args.path || ""}`),
        div("perm-label", `پیش‌نمایش محتوا (${faNum(content.length)} کاراکتر)`)
      );
      const preview = document.createElement("pre");
      preview.className = "perm-code";
      const shown = content.length > 4000 ? `${content.slice(0, 4000)}\n… (متن کامل ${faNum(content.length)} کاراکتر است)` : content;
      preview.textContent = shown || "(فایل خالی)";
      body.appendChild(preview);
    } else if (tool === "run_bash") {
      const pre = document.createElement("pre");
      pre.className = "perm-code";
      const prompt = span("prompt", "$ ");
      prompt.setAttribute("aria-hidden", "true");
      pre.append(prompt, document.createTextNode(String(args.command ?? "")));
      body.appendChild(pre);
    } else {
      const pre = document.createElement("pre");
      pre.className = "perm-code";
      try { pre.textContent = JSON.stringify(args, null, 2); } catch (_) { pre.textContent = String(args); }
      body.appendChild(pre);
    }
    if (permission.sensitive) {
      body.appendChild(div("perm-warning",
        "⚠ فایل حساس است؛ محتوایش برای مدل فرستاده می‌شود و «همیشه» برایش وجود ندارد."));
    }
    if (permission.outside_project) {
      body.appendChild(div("perm-warning", "⚠ این مسیر بیرون پوشهٔ پروژه است."));
    }
    card.appendChild(body);

    const actions = div("perm-actions");
    const makeButton = (label, cls, decision, shortcut) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `btn ${cls}`;
      btn.textContent = label;
      btn.dataset.decision = decision;
      btn.setAttribute("aria-keyshortcuts", shortcut);
      btn.addEventListener("click", () => answerPermission(permission, decision, actions));
      return btn;
    };
    actions.append(makeButton("اجازه بده", "btn-allow", "yes", "y"));
    if (permission.always_allowed !== false) {
      actions.append(makeButton("همیشه اجازه بده", "btn-always", "always", "a"));
    }
    actions.append(makeButton("رد کن", "btn-deny", "no", "n"));
    card.appendChild(actions);
    card.appendChild(div("perm-note", permission.always_allowed === false
      ? "برای این مورد «همیشه» وجود ندارد · کلیدهای سریع: y / n"
      : "«همیشه» برای این گفتگو ذخیره می‌شود و از نوار زیر پیام قابل لغو است · کلیدهای سریع: y / a / n"));
    return card;
  }

  async function answerPermission(permission, decision, actionsEl) {
    if (actionsEl.dataset.sending === "1") return;
    actionsEl.dataset.sending = "1";
    actionsEl.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      const res = await fetch("/api/permission", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: permission.id, decision }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || "پاسخ مجوز پذیرفته نشد.");
    } catch (err) {
      actionsEl.dataset.sending = "";
      actionsEl.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      toast(err.message || "خطا در ارسال پاسخ مجوز.", "error");
    }
  }

  // ------------------------------------------------------------------
  // Tiny safe Markdown renderer (DOM-based, no innerHTML for model text)
  // ------------------------------------------------------------------

  const INLINE_PATTERN = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/.source;

  function appendInline(parent, text) {
    const source = String(text ?? "");
    // A fresh regex per call keeps recursive calls for **bold** from
    // resetting lastIndex on the outer loop (which froze the page forever).
    const re = new RegExp(INLINE_PATTERN, "g");
    let last = 0;
    let match;
    while ((match = re.exec(source)) !== null) {
      if (match.index > last) parent.appendChild(document.createTextNode(source.slice(last, match.index)));
      const token = match[0];
      if (token.startsWith("`")) {
        parent.appendChild(el("code", "", token.slice(1, -1)));
      } else if (token.startsWith("**")) {
        const strong = document.createElement("strong");
        appendInline(strong, token.slice(2, -2));
        parent.appendChild(strong);
      } else {
        const m = token.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
        if (m) {
          const a = document.createElement("a");
          a.textContent = m[1];
          a.href = m[2];
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(token));
        }
      }
      last = re.lastIndex;
    }
    if (last < source.length) parent.appendChild(document.createTextNode(source.slice(last)));
  }

  function appendCodeBlock(root, code, lang) {
    const wrap = div("code-block");
    const head = div("code-head");
    const label = span("", lang || "code");
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "copy-btn";
    copy.textContent = "کپی";
    copy.addEventListener("click", async () => {
      try {
        await copyText(code);
        copy.textContent = "کپی شد";
        setTimeout(() => { copy.textContent = "کپی"; }, 1400);
      } catch (_) {
        toast("کپی‌کردن ممکن نشد.", "error");
      }
    });
    head.append(label, copy);
    const pre = document.createElement("pre");
    const codeEl = document.createElement("code");
    codeEl.textContent = code;
    pre.appendChild(codeEl);
    wrap.append(head, pre);
    root.appendChild(wrap);
  }

  const BLOCK_RE = /^(#{1,3})\s+.+|^\s*[-*]\s+|^\s*\d+[.)]\s+|^>\s?/;

  function appendMarkdownText(root, raw) {
    const lines = String(raw).replace(/^\n+|\n+$/g, "").split("\n");
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }

      const heading = line.match(/^(#{1,3})\s+(.+)$/);
      if (heading) {
        const node = document.createElement(`h${heading[1].length}`);
        appendInline(node, heading[2]);
        root.appendChild(node);
        i++;
        continue;
      }

      if (/^\s*[-*]\s+/.test(line)) {
        const ul = document.createElement("ul");
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          const li = document.createElement("li");
          appendInline(li, lines[i].replace(/^\s*[-*]\s+/, ""));
          ul.appendChild(li);
          i++;
        }
        root.appendChild(ul);
        continue;
      }

      if (/^\s*\d+[.)]\s+/.test(line)) {
        const ol = document.createElement("ol");
        while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
          const li = document.createElement("li");
          appendInline(li, lines[i].replace(/^\s*\d+[.)]\s+/, ""));
          ol.appendChild(li);
          i++;
        }
        root.appendChild(ol);
        continue;
      }

      if (/^>\s?/.test(line)) {
        const quote = document.createElement("blockquote");
        const buf = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) {
          buf.push(lines[i].replace(/^>\s?/, ""));
          i++;
        }
        buf.forEach((text, idx) => {
          if (idx > 0) quote.appendChild(document.createElement("br"));
          appendInline(quote, text);
        });
        root.appendChild(quote);
        continue;
      }

      const buf = [];
      while (i < lines.length && lines[i].trim() && !BLOCK_RE.test(lines[i])) {
        buf.push(lines[i]);
        i++;
      }
      if (buf.length === 0) {
        // Defensive progress guarantee: never loop on an unconsumed line.
        buf.push(line);
        i++;
      }
      const p = document.createElement("p");
      buf.forEach((text, idx) => {
        if (idx > 0) p.appendChild(document.createElement("br"));
        appendInline(p, text);
      });
      root.appendChild(p);
    }
  }

  function renderMarkdown(root, text) {
    root.textContent = "";
    const source = String(text ?? "").replace(/\r\n?/g, "\n");
    const fence = /```([^\n`]*)\n?([\s\S]*?)```/g;
    let last = 0;
    let match;
    while ((match = fence.exec(source)) !== null) {
      if (match.index > last) appendMarkdownText(root, source.slice(last, match.index));
      appendCodeBlock(root, match[2].replace(/\n$/, ""), (match[1] || "").trim());
      last = fence.lastIndex;
    }
    if (last < source.length) appendMarkdownText(root, source.slice(last));
    if (!root.childNodes.length) appendMarkdownText(root, source);
  }

  // ------------------------------------------------------------------
  // Sidebar drawer + help dialog
  // ------------------------------------------------------------------

  // Both sidebars collapse/expand; the choice persists across reloads.
  // On narrow screens they become drawers instead of collapsing.
  const SIDEBAR_STATE_KEY = "devagent-sidebars";
  const sidebarState = { right: true, left: true, leftTab: "files" };
  try {
    const saved = JSON.parse(localStorage.getItem(SIDEBAR_STATE_KEY) || "{}");
    if (typeof saved.right === "boolean") sidebarState.right = saved.right;
    if (typeof saved.left === "boolean") sidebarState.left = saved.left;
    if (saved.leftTab === "files" || saved.leftTab === "background") {
      sidebarState.leftTab = saved.leftTab;
    }
  } catch (_) { /* ignore */ }

  function saveSidebarState() {
    try {
      localStorage.setItem(SIDEBAR_STATE_KEY, JSON.stringify(sidebarState));
    } catch (_) { /* ignore */ }
  }

  // Left edge tabs (outside the sidebar, stacked vertically on the
  // edge): changed files and background processes; selected persists.
  function selectLeftTab(tab) {
    sidebarState.leftTab = tab === "background" ? "background" : "files";
    const files = sidebarState.leftTab === "files";
    if (els.leftTabFiles) {
      els.leftTabFiles.classList.toggle("is-active", files);
      els.leftTabFiles.setAttribute("aria-selected", files ? "true" : "false");
    }
    if (els.leftTabBackground) {
      els.leftTabBackground.classList.toggle("is-active", !files);
      els.leftTabBackground.setAttribute(
        "aria-selected", files ? "false" : "true");
    }
    if (els.leftPanelFiles) els.leftPanelFiles.hidden = !files;
    if (els.leftPanelBackground) els.leftPanelBackground.hidden = files;
    if (files && leftSidebarVisible()) clearUnseenCheckpoints();
    saveSidebarState();
    updateFilesBadge();
    updateBackgroundBadge();
  }

  function applySidebarState() {
    document.body.classList.toggle("sidebar-right-collapsed", !sidebarState.right);
    document.body.classList.toggle("sidebar-left-collapsed", !sidebarState.left);
    selectLeftTab(sidebarState.leftTab);
    updateBackgroundBadge();
    if (els.toggleRightSidebarBtn) {
      els.toggleRightSidebarBtn.setAttribute("aria-expanded",
        sidebarState.right ? "true" : "false");
      els.toggleRightSidebarBtn.setAttribute("aria-label",
        sidebarState.right ? "جمع‌کردن پنل تاریخچهٔ گفتگوها" : "بازکردن پنل تاریخچهٔ گفتگوها");
    }
    for (const [btn, label] of [
      [els.leftTabFiles, "فایل‌های تغییرکرده"],
      [els.leftTabBackground, "فرایندهای پس‌زمینه"],
    ]) {
      if (!btn) continue;
      const open = sidebarState.left
        && btn.dataset.leftTab === sidebarState.leftTab;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.setAttribute("aria-label",
        (open ? "جمع‌کردن پنل " : "بازکردن پنل ") + label);
    }
  }

  function toggleSidebar(side) {
    const narrow = window.matchMedia
      && window.matchMedia("(max-width: 980px)").matches;
    if (narrow) {
      const panel = side === "left" ? els.filesSidebar : els.sidebar;
      const opening = panel && !panel.classList.contains("open");
      closeSidebar();
      if (opening && panel) {
        panel.classList.add("open");
        els.sidebarScrim.hidden = false;
        if (side === "left" && sidebarState.leftTab === "files") {
          clearUnseenCheckpoints();
        }
      }
      updateFilesBadge();
      updateBackgroundBadge();
      return;
    }
    sidebarState[side] = !sidebarState[side];
    if (side === "left" && sidebarState.left
        && sidebarState.leftTab === "files") clearUnseenCheckpoints();
    saveSidebarState();
    applySidebarState();
  }

  // Clicking either left edge tab opens the sidebar on that panel;
  // clicking the already-open tab collapses it. (Regression: only the
  // background tab had the toggle listener, so the files tab selected
  // its panel but never opened the sidebar.)
  function handleLeftTabClick(tab) {
    const narrow = window.matchMedia
      && window.matchMedia("(max-width: 980px)").matches;
    const wasActive = sidebarState.leftTab === tab;
    if (narrow) {
      const drawerOpen = els.filesSidebar
        && els.filesSidebar.classList.contains("open");
      if (drawerOpen && wasActive) { closeSidebar(); return; }
      selectLeftTab(tab);
      closeSidebar();
      if (els.filesSidebar) els.filesSidebar.classList.add("open");
      els.sidebarScrim.hidden = false;
      if (tab === "files") clearUnseenCheckpoints();
      updateFilesBadge();
      updateBackgroundBadge();
      return;
    }
    if (sidebarState.left && wasActive) {
      toggleSidebar("left");
      return;
    }
    selectLeftTab(tab);
    if (!sidebarState.left) toggleSidebar("left");
    else applySidebarState();
  }

  function showFilesSidebar() {
    const narrow = window.matchMedia
      && window.matchMedia("(max-width: 980px)").matches;
    if (narrow) {
      closeSidebar();
      if (els.filesSidebar) els.filesSidebar.classList.add("open");
      els.sidebarScrim.hidden = false;
      if (sidebarState.leftTab === "files") clearUnseenCheckpoints();
    } else if (!sidebarState.left) {
      toggleSidebar("left");
    } else if (sidebarState.leftTab === "files") {
      clearUnseenCheckpoints();
    }
    updateFilesBadge();
    updateBackgroundBadge();
  }

  function openSidebar() {
    els.sidebar.classList.add("open");
    els.sidebarScrim.hidden = false;
  }

  function closeSidebar() {
    els.sidebar.classList.remove("open");
    if (els.filesSidebar) els.filesSidebar.classList.remove("open");
    els.sidebarScrim.hidden = true;
    updateFilesBadge();
    updateBackgroundBadge();
  }

  function openHelp() {
    if (typeof els.helpDialog.showModal === "function") {
      if (!els.helpDialog.open) els.helpDialog.showModal();
    } else {
      els.helpDialog.setAttribute("open", "");
    }
  }

  function closeHelp() {
    if (typeof els.helpDialog.close === "function") {
      if (els.helpDialog.open) els.helpDialog.close();
    } else {
      els.helpDialog.removeAttribute("open");
    }
  }

  // ------------------------------------------------------------------
  // Render all + wiring
  // ------------------------------------------------------------------

  function renderAll() {
    updateSidebar();
    renderChatList();
    renderCheckpoints();
    renderBackground();
    updateSettingsButtons();
    renderAttachments();
    renderChat();
    updateComposer();
  }

  function handlePermissionShortcut(e) {
    if (!state.pendingPermission || e.ctrlKey || e.metaKey || e.altKey) return;
    if (els.helpDialog.open) return;
    const target = e.target;
    const tag = target && target.tagName ? target.tagName.toLowerCase() : "";
    if (target && (target.isContentEditable || tag === "textarea" || tag === "input" || tag === "select")) return;
    const decision = { y: "yes", a: "always", n: "no" }[String(e.key || "").toLowerCase()];
    if (!decision) return;
    const btn = els.chatInner.querySelector(`.perm-card [data-decision="${decision}"]`);
    if (btn && !btn.disabled) {
      e.preventDefault();
      btn.click();
    }
  }

  // ------------------------------------------------------------------
  // Persian voice input (TinyASR, fully on-device)
  //
  // Recognition runs in a Web Worker with the bundled TinyASR
  // WebAssembly engine (Apache-2.0, see LICENSE-tinyasr.txt served
  // next to it); audio never leaves the device and is never sent to
  // the devagent server. Only the model files are fetched, once and
  // after explicit consent, directly from Hugging Face by the
  // browser; they are gunzipped, verified by unpacked size and
  // SHA-256, and kept unpacked in Cache Storage so later visits skip
  // the ~37.8 MB download. Click the mic to start, click again to
  // stop (60 s cap); the live transcript is appended to the existing
  // draft in the composer for editing and is never auto-sent.
  // ------------------------------------------------------------------

  const SPEECH_MODELS = [
    {
      key: "fa",
      file: "fa.tzf.gz",
      url: "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/fa.tzf.gz",
      gzSize: 35815690,
      size: 40114515,
      sha256: "a80a02ad9ebf8d07b44ab748f7117a76406dab060b4db24d919095e4aab18d8e",
    },
    {
      key: "vad",
      file: "silero_vad.onnx.gz",
      url: "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/silero_vad.onnx.gz",
      gzSize: 1936861,
      size: 2204103,
      sha256: "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
    },
  ];
  const SPEECH_TOTAL_GZ = SPEECH_MODELS.reduce((sum, m) => sum + m.gzSize, 0);
  const SPEECH_CACHE_NAME = "devagent-speech-models-v1";
  const VOICE_MAX_SECONDS = 60;

  class VoiceError extends Error {
    constructor(kind, message) {
      super(message);
      this.kind = kind;
    }
  }

  const VOICE_ERROR_MESSAGES = {
    unsupported: "این مرورگر ورودی صوتی روی دستگاه را پشتیبانی نمی‌کند؛ مرورگر تازه‌تری امتحان کنید.",
    permissionDenied: "دسترسی به میکروفون داده نشد؛ اجازهٔ میکروفون را در مرورگر فعال کنید.",
    recordingFailed: "شروع ضبط صدا ممکن نشد؛ میکروفون را بررسی کنید.",
    downloadFailed: "دانلود مدل صوتی از Hugging Face ناموفق بود؛ اتصال اینترنت را بررسی و دوباره تلاش کنید.",
    verifyFailed: "فایل مدل دانلودشده سالم نبود (حجم یا هش آن درست نیست)؛ دوباره تلاش کنید.",
    transcriptionFailed: "تبدیل صدا به متن ناموفق بود؛ دوباره تلاش کنید.",
  };

  function voiceSupported() {
    return window.isSecureContext
      && !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)
      && typeof WebAssembly === "object"
      && typeof Worker === "function"
      && typeof DecompressionStream === "function"
      && !!(window.crypto && crypto.subtle);
  }

  const speechCacheKey = (m) => `/speech-models/${m.file}.unpacked`;

  async function readCachedSpeechModel(m) {
    if (!("caches" in window)) return null;
    try {
      const cache = await caches.open(SPEECH_CACHE_NAME);
      const hit = await cache.match(speechCacheKey(m));
      if (!hit) return null;
      const buf = await hit.arrayBuffer();
      return buf.byteLength === m.size ? buf : null;
    } catch (_) {
      return null;
    }
  }

  async function storeCachedSpeechModel(m, buf) {
    if (!("caches" in window)) return;
    try {
      const cache = await caches.open(SPEECH_CACHE_NAME);
      await cache.put(speechCacheKey(m), new Response(buf, {
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Devagent-Unpacked-Size": String(m.size),
        },
      }));
      if (navigator.storage && navigator.storage.persist) {
        navigator.storage.persist().catch(() => {});
      }
    } catch (_) {
      /* Cache is an optimization; a full or blocked store must not
         fail voice input for this session. */
    }
  }

  /* True when both unpacked models are already in Cache Storage.
     Checks the stored size header only, without reading ~42 MB. */
  async function speechModelsCached() {
    if (!("caches" in window)) return false;
    try {
      const cache = await caches.open(SPEECH_CACHE_NAME);
      for (const m of SPEECH_MODELS) {
        const hit = await cache.match(speechCacheKey(m));
        if (!hit) return false;
        if (hit.headers.get("X-Devagent-Unpacked-Size") !== String(m.size)) {
          return false;
        }
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  async function sha256Hex(buf) {
    const digest = await crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function gunzipSpeechModel(buf) {
    if (typeof DecompressionStream !== "function") {
      throw new VoiceError("unsupported", "DecompressionStream unavailable");
    }
    try {
      const stream = new Blob([buf]).stream()
        .pipeThrough(new DecompressionStream("gzip"));
      return await new Response(stream).arrayBuffer();
    } catch (err) {
      throw new VoiceError("verifyFailed", String((err && err.message) || err));
    }
  }

  /* Download (or read from cache) both models from Hugging Face.
     onProgress(fraction 0..1) reports gzipped bytes across both
     files. Returns { fa, vad } unpacked, hash-verified buffers. */
  async function ensureSpeechModels(onProgress, signal) {
    const out = {};
    let downloaded = 0;
    for (const m of SPEECH_MODELS) {
      const cached = await readCachedSpeechModel(m);
      if (cached) {
        out[m.key] = cached;
        downloaded += m.gzSize;
        onProgress(Math.min(1, downloaded / SPEECH_TOTAL_GZ));
        continue;
      }
      let res;
      try {
        res = await fetch(m.url, { signal });
      } catch (err) {
        throw new VoiceError("downloadFailed",
          String((err && err.message) || err));
      }
      if (!res.ok || !res.body) {
        throw new VoiceError("downloadFailed", `${m.file}: ${res.status}`);
      }
      const reader = res.body.getReader();
      const parts = [];
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          parts.push(value);
          downloaded += value.length;
          onProgress(Math.min(1, downloaded / SPEECH_TOTAL_GZ));
        }
      } catch (err) {
        throw new VoiceError("downloadFailed",
          String((err && err.message) || err));
      }
      const gz = await new Blob(parts).arrayBuffer();
      /* A transparently decompressed body arrives already unpacked;
         the size + hash check below still decides. */
      const buf = gz.byteLength === m.size ? gz : await gunzipSpeechModel(gz);
      if (buf.byteLength !== m.size || (await sha256Hex(buf)) !== m.sha256) {
        throw new VoiceError("verifyFailed", `${m.file}: size/hash mismatch`);
      }
      await storeCachedSpeechModel(m, buf);
      out[m.key] = buf;
    }
    return out;
  }

  async function fetchSpeechWasm() {
    // Relaxed-SIMD build where the browser validates it, else SIMD128.
    let fetched = false;
    for (const name of ["tinyasr-relaxed.wasm", "tinyasr.wasm"]) {
      try {
        const res = await fetch(`/static/${name}`);
        if (!res.ok) continue;
        fetched = true;
        const buf = await res.arrayBuffer();
        if (WebAssembly.validate(buf)) return buf;
      } catch (_) { /* try the next build */ }
    }
    throw new VoiceError(fetched ? "unsupported" : "transcriptionFailed",
      "WebAssembly speech engine unavailable");
  }

  /* Microphone at the device rate, resampled to 16 kHz mono float32
     in an AudioWorklet (a 16 kHz AudioContext on a 48 kHz input gives
     silence on some setups). ScriptProcessor fallback for browsers
     without worklets. Raw audio: no echo cancellation, noise
     suppression or gain control; the model expects raw audio. */
  async function openVoiceMic(onChunk) {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });
    const ctx = new AudioContext();
    try {
      const src = ctx.createMediaStreamSource(stream);
      let node;
      if (ctx.audioWorklet) {
        const proc = `class P extends AudioWorkletProcessor{constructor(){super();this.r=sampleRate/16000;this.t=0;this.p=0;this.q=0;this.o=[]}
process(i){const c=i[0][0];if(!c)return true;const r=this.r,n=c.length,x=new Float32Array(n);
for(let j=0;j<n;j++){const a=j>0?c[j-1]:this.p,b=c[j],d=j+1<n?c[j+1]:c[j];x[j]=r>=2?(a+b+d)/3:b}
let t=this.t;while(t<n-1){const k=Math.floor(t),f=t-k,a=k<0?this.q:x[k];this.o.push(a+(x[k+1]-a)*f);t+=r}
this.t=t-n;this.p=c[n-1];this.q=x[n-1];
if(this.o.length>=640){const o=Float32Array.from(this.o);this.o=[];this.port.postMessage(o,[o.buffer])}return true}}
registerProcessor("devagent-pcm",P)`;
        await ctx.audioWorklet.addModule(
          URL.createObjectURL(new Blob([proc], { type: "text/javascript" })));
        node = new AudioWorkletNode(ctx, "devagent-pcm");
        node.port.onmessage = (ev) => onChunk(ev.data);
        src.connect(node);
      } else {
        node = ctx.createScriptProcessor(4096, 1, 1);
        const ratio = ctx.sampleRate / 16000;
        node.onaudioprocess = (ev) => {
          const c = ev.inputBuffer.getChannelData(0);
          const out = new Float32Array(Math.floor(c.length / ratio));
          for (let i = 0; i < out.length; i++) {
            out[i] = c[Math.floor(i * ratio)];
          }
          onChunk(out);
        };
        src.connect(node);
        node.connect(ctx.destination);
      }
      if (ctx.state === "suspended") await ctx.resume();
      return { stream, ctx, node };
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      ctx.close().catch(() => {});
      throw err;
    }
  }

  const voiceWordsText = (words) => (words || [])
    .map((w, i) => (w.text === "\n" || w.text === "\n\n"
      ? " " : (i && !w.join ? " " : "") + w.text))
    .join("")
    .replace(/\s+/g, " ")
    .trim();

  function currentVoiceText() {
    return voiceWordsText(
      [...voice.committed, ...voice.open, ...voice.tail]);
  }

  /* Put the transcript after the draft that was there when recording
     started. Editable in place; never sent automatically. */
  function applyVoiceText(final) {
    const spoken = currentVoiceText();
    if (!spoken) {
      if (final) els.promptInput.value = voice.baseText;
      return;
    }
    const base = voice.baseText.trim();
    els.promptInput.value = base ? `${base} ${spoken}` : spoken;
    autoResize();
    updateComposer();
  }

  function setVoiceStatus(message) {
    if (!els.voiceStatus) return;
    els.voiceStatus.hidden = !message;
    els.voiceStatus.textContent = message || "";
  }

  function formatVoiceElapsed(seconds) {
    const m = Math.floor(seconds / 60);
    const sec = String(seconds % 60).padStart(2, "0");
    return faDigits(`${m}:${sec}`);
  }

  function renderVoiceUi() {
    const recording = voice.status === "recording";
    if (els.micBtn) {
      els.micBtn.classList.toggle("is-recording", recording);
      els.micBtn.classList.toggle("is-preparing",
        voice.status === "preparing" || voice.status === "transcribing");
      els.micBtn.setAttribute("aria-pressed", recording ? "true" : "false");
      els.micBtn.title = recording
        ? "توقف ضبط صدا"
        : (voice.worker || voice.modelReady)
          ? "ورودی صوتی فارسی (روی دستگاه)"
          : "ورودی صوتی فارسی (دانلود مدل در بار اول)";
    }
    if (voice.status === "preparing") {
      setVoiceStatus(voice.downloading
        ? `در حال دانلود مدل صوتی… ${faDigits(Math.round(voice.progress * 100))}٪`
        : "در حال آماده‌سازی مدل صوتی…");
    } else if (recording) {
      setVoiceStatus(
        `در حال شنیدن… ${formatVoiceElapsed(voice.elapsed)} — برای توقف دوباره بزنید.`);
    } else if (voice.status === "transcribing") {
      setVoiceStatus("در حال تبدیل صدا به متن…");
    } else if (voice.status === "error") {
      setVoiceStatus(voice.errorMessage);
    } else {
      setVoiceStatus("");
    }
    if (els.confirmVoiceDownloadBtn) {
      els.confirmVoiceDownloadBtn.disabled = voice.status === "preparing";
    }
    if (els.deleteVoiceModelBtn && !els.deleteVoiceModelBtn.hidden) {
      els.deleteVoiceModelBtn.disabled = ["preparing", "recording",
        "transcribing"].includes(voice.status);
    }
  }

  function setVoiceProgress(fraction) {
    voice.progress = fraction;
    voice.downloading = true;
    const percent = Math.round(fraction * 100);
    if (els.voiceDownloadProgress) els.voiceDownloadProgress.value = percent;
    if (els.voiceDownloadPercent) {
      els.voiceDownloadPercent.textContent = `${faDigits(percent)}٪`;
    }
    if (voice.status === "preparing") renderVoiceUi();
  }

  function cleanupVoiceMic() {
    voice.timers.forEach((t) => {
      clearInterval(t);
      clearTimeout(t);
    });
    voice.timers = [];
    const mic = voice.mic;
    voice.mic = null;
    if (mic) {
      mic.stream.getTracks().forEach((t) => t.stop());
      if (mic.node && mic.node.disconnect) {
        try { mic.node.disconnect(); } catch (_) { /* already gone */ }
      }
      mic.ctx.close().catch(() => {});
    }
  }

  function failVoice(kind) {
    cleanupVoiceMic();
    const session = voice.session;
    if (session) {
      voice.sessionSeq += 1;
      voice.session = 0;
      if (voice.worker) {
        voice.worker.postMessage({ type: "stop", session });
      }
    }
    voice.status = "error";
    voice.errorMessage = VOICE_ERROR_MESSAGES[kind]
      || VOICE_ERROR_MESSAGES.transcriptionFailed;
    if (els.voiceConsentDialog && els.voiceConsentDialog.open
        && els.voiceConsentError) {
      els.voiceConsentError.hidden = false;
      els.voiceConsentError.textContent = voice.errorMessage;
      if (els.confirmVoiceDownloadBtn) {
        els.confirmVoiceDownloadBtn.textContent = "تلاش دوباره";
      }
    }
    renderVoiceUi();
    updateComposer();
  }

  /* Drop the current session without delivering its transcript: the
     composer was sent while recording or preparing, so late events
     must not put the sent text back. */
  function discardVoiceSession() {
    const session = voice.session;
    voice.sessionSeq += 1;
    voice.session = 0;
    voice.committed = [];
    voice.open = [];
    voice.tail = [];
    cleanupVoiceMic();
    if (voice.abortController) voice.abortController.abort();
    if (session && voice.worker) {
      voice.worker.postMessage({ type: "stop", session });
    }
    if (["recording", "transcribing", "preparing", "awaitingConsent"]
        .includes(voice.status)) {
      voice.status = "idle";
      voice.errorMessage = "";
    }
    renderVoiceUi();
    updateComposer();
  }

  function handleVoiceWorkerMessage(ev) {
    const m = ev.data || {};
    /* Late events from a discarded session are dropped. */
    if (m.session !== undefined && m.session !== voice.session) return;
    if (m.type === "events") {
      for (const e of m.ev || []) {
        if (e.type === "commit") {
          voice.committed.push(...(e.words || []));
          voice.open = [];
          voice.tail = [];
        } else if (e.type === "replace") {
          voice.committed = [...(e.words || [])];
          voice.open = [];
          voice.tail = [];
        } else if (e.type === "partial") {
          voice.open = e.open || [];
          voice.tail = e.tail || [];
        }
      }
      if (voice.status === "recording") applyVoiceText(false);
    } else if (m.type === "stopped") {
      voice.session = 0;
      voice.status = "idle";
      voice.errorMessage = "";
      /* No speech heard is not an error: the draft stays as it was. */
      applyVoiceText(true);
      renderVoiceUi();
      updateComposer();
      if (canSend()) els.promptInput.focus();
    } else if (m.type === "error") {
      failVoice("transcriptionFailed");
    }
  }

  async function initVoiceWorker(models, wasm) {
    let worker;
    try {
      worker = new Worker("/static/tinyasr.worker.js");
    } catch (err) {
      throw new VoiceError("transcriptionFailed",
        String((err && err.message) || err));
    }
    voice.worker = worker;
    try {
      await new Promise((resolve, reject) => {
        const onMsg = (ev) => {
          if (ev.data.type === "ready") {
            worker.postMessage({ type: "model", buf: models.fa },
              [models.fa]);
          } else if (ev.data.type === "loaded") {
            worker.removeEventListener("message", onMsg);
            resolve();
          } else if (ev.data.type === "error") {
            worker.removeEventListener("message", onMsg);
            reject(new VoiceError("transcriptionFailed",
              String(ev.data.text || "speech model failed to load")));
          }
        };
        worker.addEventListener("message", onMsg);
        worker.onerror = () => {
          worker.removeEventListener("message", onMsg);
          reject(new VoiceError("transcriptionFailed",
            "speech worker failed to start"));
        };
        worker.postMessage({ type: "init", wasm, vad: models.vad },
          [wasm, models.vad]);
      });
    } catch (err) {
      worker.terminate();
      if (voice.worker === worker) voice.worker = null;
      throw err;
    }
    worker.onmessage = handleVoiceWorkerMessage;
    worker.onerror = () => {
      if (["recording", "transcribing", "preparing"].includes(voice.status)) {
        failVoice("transcriptionFailed");
      }
    };
  }

  function stopVoiceRecording() {
    if (voice.status !== "recording") return;
    voice.status = "transcribing";
    cleanupVoiceMic();
    renderVoiceUi();
    updateComposer();
    if (voice.worker) {
      voice.worker.postMessage({ type: "stop", session: voice.session });
    } else {
      voice.session = 0;
      voice.status = "idle";
      renderVoiceUi();
    }
  }

  async function startVoiceRecording() {
    const worker = voice.worker;
    const session = voice.sessionSeq + 1;
    voice.sessionSeq = session;
    voice.session = session;
    voice.committed = [];
    voice.open = [];
    voice.tail = [];
    let mic;
    try {
      mic = await openVoiceMic((x) => {
        if (voice.session !== session) return;
        worker.postMessage({ type: "audio", x, session }, [x.buffer]);
      });
    } catch (err) {
      if (voice.session === session) {
        failVoice(err && (err.name === "NotAllowedError"
          || err.name === "SecurityError")
          ? "permissionDenied" : "recordingFailed");
      }
      return;
    }
    /* Discarded while the mic was opening: do not start. */
    if (voice.session !== session) {
      mic.stream.getTracks().forEach((t) => t.stop());
      mic.ctx.close().catch(() => {});
      return;
    }
    voice.mic = mic;
    voice.baseText = els.promptInput.value;
    worker.postMessage({ type: "start", session });
    voice.status = "recording";
    voice.elapsed = 0;
    voice.errorMessage = "";
    renderVoiceUi();
    updateComposer();
    const started = Date.now();
    voice.timers = [
      setInterval(() => {
        voice.elapsed = Math.floor((Date.now() - started) / 1000);
        renderVoiceUi();
      }, 500),
      setTimeout(stopVoiceRecording, VOICE_MAX_SECONDS * 1000),
    ];
    els.promptInput.focus();
  }

  async function prepareVoice() {
    const generation = voice.sessionSeq;
    voice.status = "preparing";
    voice.progress = 0;
    voice.downloading = false;
    voice.errorMessage = "";
    renderVoiceUi();
    updateComposer();
    const controller = new AbortController();
    voice.abortController = controller;
    try {
      if (!voice.worker) {
        const [models, wasm] = await Promise.all([
          ensureSpeechModels(setVoiceProgress, controller.signal),
          fetchSpeechWasm(),
        ]);
        voice.modelReady = true;
        /* Discarded (composer sent / download cancelled) while
           preparing: do not start recording. The downloaded model
           stays cached for the next attempt. */
        if (generation !== voice.sessionSeq) return;
        await initVoiceWorker(models, wasm);
        if (generation !== voice.sessionSeq) return;
      }
      closeVoiceConsentDialog();
      refreshVoiceModelStatus();
      await startVoiceRecording();
    } catch (err) {
      if (generation !== voice.sessionSeq) return;
      failVoice(err instanceof VoiceError ? err.kind : "downloadFailed");
    } finally {
      if (voice.abortController === controller) {
        voice.abortController = null;
      }
      renderVoiceUi();
    }
  }

  function openVoiceConsentDialog() {
    if (els.voiceDownloadProgressWrap) {
      els.voiceDownloadProgressWrap.hidden = true;
    }
    if (els.voiceDownloadProgress) els.voiceDownloadProgress.value = 0;
    if (els.voiceDownloadPercent) {
      els.voiceDownloadPercent.textContent = "۰٪";
    }
    if (els.voiceConsentError) els.voiceConsentError.hidden = true;
    if (els.confirmVoiceDownloadBtn) {
      els.confirmVoiceDownloadBtn.disabled = false;
      els.confirmVoiceDownloadBtn.textContent = "دانلود مدل و شروع ضبط";
    }
    openDialog(els.voiceConsentDialog);
    if (els.confirmVoiceDownloadBtn) els.confirmVoiceDownloadBtn.focus();
  }

  function closeVoiceConsentDialog() {
    closeDialog(els.voiceConsentDialog);
  }

  function dismissVoiceConsent() {
    if (voice.status === "preparing") discardVoiceSession();
    closeVoiceConsentDialog();
    if (voice.status === "awaitingConsent") {
      voice.status = "idle";
      renderVoiceUi();
    }
  }

  function confirmVoiceDownload() {
    if (voice.status === "preparing" || voice.status === "recording"
        || voice.status === "transcribing") return;
    if (els.voiceDownloadProgressWrap) {
      els.voiceDownloadProgressWrap.hidden = false;
    }
    if (els.voiceConsentError) els.voiceConsentError.hidden = true;
    setVoiceProgress(0);
    prepareVoice();
  }

  /* Mic button: idle/error -> consent (first download) or straight
     to recording; recording -> stop and transcribe. */
  async function toggleVoiceInput() {
    if (!voiceSupported()) {
      failVoice("unsupported");
      return;
    }
    if (voice.status === "recording") {
      stopVoiceRecording();
      return;
    }
    if (["preparing", "transcribing", "awaitingConsent"]
        .includes(voice.status)) return;
    voice.errorMessage = "";
    if (voice.worker || voice.modelReady) {
      prepareVoice();
      return;
    }
    voice.status = "preparing";
    renderVoiceUi();
    const ready = await speechModelsCached().catch(() => false);
    if (voice.status !== "preparing") return; // discarded meanwhile
    voice.modelReady = ready;
    if (ready) {
      prepareVoice();
    } else {
      voice.status = "awaitingConsent";
      renderVoiceUi();
      openVoiceConsentDialog();
    }
  }

  let voiceStatusSeq = 0;
  async function refreshVoiceModelStatus() {
    const seq = voiceStatusSeq + 1;
    voiceStatusSeq = seq;
    if (!("caches" in window)) {
      if (els.voiceModelStatus) {
        els.voiceModelStatus.textContent =
          "وضعیت مدل صوتی: کش مرورگر در دسترس نیست؛ مدل در هر بازدید دوباره دانلود می‌شود.";
      }
      if (els.deleteVoiceModelBtn) els.deleteVoiceModelBtn.hidden = true;
      return;
    }
    const ready = await speechModelsCached().catch(() => false);
    if (seq !== voiceStatusSeq) return;
    voice.modelReady = ready;
    if (els.voiceModelStatus) {
      els.voiceModelStatus.textContent = ready
        ? "وضعیت مدل صوتی: دانلود شده و در کش مرورگر است؛ ضبط بدون دانلود شروع می‌شود."
        : "وضعیت مدل صوتی: هنوز دانلود نشده؛ بار اول با تأیید شما حدود ۳۷٫۸ مگابایت از Hugging Face دانلود می‌شود.";
    }
    if (els.deleteVoiceModelBtn) els.deleteVoiceModelBtn.hidden = !ready;
    renderVoiceUi();
  }

  async function deleteVoiceModel() {
    if (["preparing", "recording", "transcribing"].includes(voice.status)) {
      return;
    }
    try {
      if ("caches" in window) await caches.delete(SPEECH_CACHE_NAME);
    } catch (_) { /* status refresh below reports what remains */ }
    voice.modelReady = false;
    await refreshVoiceModelStatus();
    toast("مدل صوتی از کش مرورگر حذف شد؛ در بازدید بعدی دوباره دانلود می‌شود.",
      "info");
  }

  function bindEvents() {
    els.themeBtn.addEventListener("click", toggleTheme);
    els.helpBtn.addEventListener("click", openHelp);
    els.closeHelpBtn.addEventListener("click", closeHelp);
    els.helpDialog.addEventListener("click", (e) => {
      if (e.target === els.helpDialog) closeHelp();
    });

    if (els.settingsGearBtn) {
      els.settingsGearBtn.addEventListener("click", () => openSettings());
    }
    if (els.closeSettingsBtn) els.closeSettingsBtn.addEventListener("click", closeSettings);
    if (els.cancelSettingsBtn) els.cancelSettingsBtn.addEventListener("click", closeSettings);
    document.querySelectorAll("[data-settings-menu]").forEach((btn) => {
      btn.addEventListener("click", () => showSettingsSection(btn.dataset.settingsMenu));
    });
    if (els.addProviderBtn) {
      els.addProviderBtn.addEventListener("click", () => openProviderEditor(null));
    }
    if (els.cancelProviderEditBtn) {
      els.cancelProviderEditBtn.addEventListener("click", closeProviderEditor);
    }
    if (els.providerEditor) {
      els.providerEditor.addEventListener("submit", saveProvider);
    }
    if (els.generalSettingsForm) {
      els.generalSettingsForm.addEventListener("submit", saveGeneralSettings);
    }
    if (els.settingsDialog) {
      els.settingsDialog.addEventListener("click", (e) => {
        if (e.target === els.settingsDialog) closeSettings();
      });
    }
    if (els.addRuleBtn) els.addRuleBtn.addEventListener("click", () => addRuleRow({ effect: "ask", pattern: "Bash()" }));
    if (els.addPreHookBtn) els.addPreHookBtn.addEventListener("click", () => addHookRow(els.preHookList, {}));
    if (els.addPostHookBtn) els.addPostHookBtn.addEventListener("click", () => addHookRow(els.postHookList, {}));
    if (els.addMcpBtn) els.addMcpBtn.addEventListener("click", () => addMcpRow("", {}, null));
    if (els.addMemoryNoteBtn) els.addMemoryNoteBtn.addEventListener("click", () => addMemoryNoteRow(""));
    if (els.saveMemoryBtn) els.saveMemoryBtn.addEventListener("click", saveMemory);
    if (els.promptTemplatesBtn) els.promptTemplatesBtn.addEventListener("click", openPromptPicker);
    if (els.closePromptPickerBtn) els.closePromptPickerBtn.addEventListener("click", () => closeDialog(els.promptPickerDialog));
    if (els.backPromptPickerBtn) els.backPromptPickerBtn.addEventListener("click", renderPromptPicker);
    if (els.promptFillForm) els.promptFillForm.addEventListener("submit", submitPromptFill);
    if (els.addPromptTemplateBtn) els.addPromptTemplateBtn.addEventListener("click", () => addCustomPromptRow(null));
    if (els.savePromptTemplatesBtn) els.savePromptTemplatesBtn.addEventListener("click", savePromptTemplates);
    if (els.addSkillBtn) els.addSkillBtn.addEventListener("click", () => addSkillRow(null));
    document.querySelectorAll(".save-project-settings-btn").forEach((btn) => {
      btn.addEventListener("click", saveProjectSettings);
    });
    if (els.refreshCheckpointsBtn) els.refreshCheckpointsBtn.addEventListener("click", () => refreshCheckpoints(true));
    if (els.refreshBackgroundBtn) els.refreshBackgroundBtn.addEventListener("click", () => refreshBackground());
    if (els.confirmRollbackBtn) els.confirmRollbackBtn.addEventListener("click", confirmRollback);
    if (els.cancelRollbackBtn) els.cancelRollbackBtn.addEventListener("click", () => { pendingRollback = null; closeDialog(els.rollbackDialog); });
    if (els.closeRollbackBtn) els.closeRollbackBtn.addEventListener("click", () => { pendingRollback = null; closeDialog(els.rollbackDialog); });
    if (els.closeChangesBtn) els.closeChangesBtn.addEventListener("click", () => closeDialog(els.changesDialog));
    if (els.providerClearKey) {
      els.providerClearKey.addEventListener("change", () => {
        if (els.providerClearKey.checked && els.providerApiKey) els.providerApiKey.value = "";
      });
    }

    if (els.cwdBtn) els.cwdBtn.addEventListener("click", openCwdDialog);
    if (els.closeCwdBtn) els.closeCwdBtn.addEventListener("click", closeCwdDialog);
    if (els.cancelCwdBtn) els.cancelCwdBtn.addEventListener("click", closeCwdDialog);
    if (els.cwdForm) els.cwdForm.addEventListener("submit", changeCwd);
    if (els.cwdBrowseBtn) els.cwdBrowseBtn.addEventListener("click", toggleDirBrowser);
    if (els.dirUpBtn) els.dirUpBtn.addEventListener("click", () => {
      if (dirBrowserParent) loadDirectories(dirBrowserParent);
    });
    if (els.dirSelectBtn) els.dirSelectBtn.addEventListener("click", () => {
      if (dirBrowserPath && els.cwdInput) els.cwdInput.value = dirBrowserPath;
      if (els.dirBrowser) els.dirBrowser.hidden = true;
      if (els.cwdInput) els.cwdInput.focus();
    });
    if (els.cwdDialog) {
      els.cwdDialog.addEventListener("click", (e) => {
        if (e.target === els.cwdDialog) closeCwdDialog();
      });
    }

    if (els.micBtn) {
      els.micBtn.addEventListener("click", toggleVoiceInput);
    }
    if (els.confirmVoiceDownloadBtn) {
      els.confirmVoiceDownloadBtn.addEventListener("click",
        confirmVoiceDownload);
    }
    if (els.cancelVoiceConsentBtn) {
      els.cancelVoiceConsentBtn.addEventListener("click",
        dismissVoiceConsent);
    }
    if (els.closeVoiceConsentBtn) {
      els.closeVoiceConsentBtn.addEventListener("click",
        dismissVoiceConsent);
    }
    if (els.voiceConsentDialog) {
      els.voiceConsentDialog.addEventListener("cancel", () => {
        if (voice.status === "preparing") discardVoiceSession();
        if (voice.status === "awaitingConsent") {
          voice.status = "idle";
          renderVoiceUi();
        }
      });
      els.voiceConsentDialog.addEventListener("click", (e) => {
        if (e.target === els.voiceConsentDialog) dismissVoiceConsent();
      });
    }
    if (els.deleteVoiceModelBtn) {
      els.deleteVoiceModelBtn.addEventListener("click", deleteVoiceModel);
    }
    if (els.attachBtn && els.fileInput) {
      els.attachBtn.addEventListener("click", () => els.fileInput.click());
      els.fileInput.addEventListener("change", () => {
        const files = Array.from(els.fileInput.files || []);
        els.fileInput.value = "";
        addFiles(files);
      });
    }
    if (els.composer) {
      ["dragenter", "dragover"].forEach((evt) => {
        els.composer.addEventListener(evt, (e) => {
          if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes("Files")) return;
          e.preventDefault();
          els.composer.classList.add("is-dragover");
        });
      });
      els.composer.addEventListener("dragleave", (e) => {
        if (!els.composer.contains(e.relatedTarget)) els.composer.classList.remove("is-dragover");
      });
      els.composer.addEventListener("drop", (e) => {
        if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
        e.preventDefault();
        els.composer.classList.remove("is-dragover");
        addFiles(e.dataTransfer.files);
      });
      els.composer.addEventListener("paste", (e) => {
        const files = Array.from((e.clipboardData && e.clipboardData.files) || []);
        if (!files.length) return;
        e.preventDefault();
        addFiles(files);
      });
    }

    const toggleModeMenu = () => {
      if (!els.modeMenu || !els.modeBtn) return;
      const opening = els.modeMenu.hidden;
      if (opening) renderModeMenu();
      els.modeMenu.hidden = !opening;
      els.modeBtn.setAttribute("aria-expanded", opening ? "true" : "false");
      if (opening) {
        const first = els.modeMenu.querySelector("button:not(:disabled)");
        if (first) first.focus();
      }
    };
    if (els.modeBtn) els.modeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleModeMenu();
    });
    if (els.modeMenu) els.modeMenu.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", (e) => {
      if (!e.target.closest || !e.target.closest(".combo")) closeMenus();
    });

    if (els.toggleRightSidebarBtn) {
      els.toggleRightSidebarBtn.addEventListener("click",
        () => toggleSidebar("right"));
    }
    document.querySelectorAll("[data-left-tab]").forEach((btn) => {
      btn.addEventListener("click",
        () => handleLeftTabClick(btn.dataset.leftTab));
    });
    els.sidebarScrim.addEventListener("click", closeSidebar);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeMenus();
        if (els.sidebar.classList.contains("open")
            || (els.filesSidebar
                && els.filesSidebar.classList.contains("open"))) {
          closeSidebar();
        }
      }
      handlePermissionShortcut(e);
    });

    els.refreshContextBtn.addEventListener("click", () => refreshContext(true));
    els.compactBtn.addEventListener("click", compactNow);
    if (els.stopBtn) els.stopBtn.addEventListener("click", async () => {
      els.stopBtn.disabled = true;
      try {
        await fetch("/api/stop", { method: "POST",
          headers: { "Content-Type": "application/json" }, body: "{}" });
        toast("درخواست توقف فرستاده شد.", "good");
      } catch (_) { toast("توقف ناموفق بود.", "error"); }
      els.stopBtn.disabled = false;
    });
    els.newChatBtn.addEventListener("click", createNewChat);

    els.composer.addEventListener("submit", (e) => {
      e.preventDefault();
      submitPrompt();
    });
    els.promptInput.addEventListener("input", () => {
      autoResize();
      updateComposer();
      renderSlashMenu();
    });
    els.promptInput.addEventListener("keydown", (e) => {
      const slashOpen = els.slashMenu && !els.slashMenu.hidden && slashItems.length > 0;
      if (slashOpen) {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          slashIndex = (slashIndex + 1) % slashItems.length;
          highlightSlash();
          return;
        }
        if (e.key === "ArrowUp") {
          e.preventDefault();
          slashIndex = (slashIndex - 1 + slashItems.length) % slashItems.length;
          highlightSlash();
          return;
        }
        if (e.key === "Tab") {
          e.preventDefault();
          selectSlash(slashIndex, false);
          return;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          hideSlashMenu();
          return;
        }
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          selectSlash(slashIndex, true);
          return;
        }
      }
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        els.composer.requestSubmit();
      }
    });
    els.promptInput.addEventListener("blur", () => {
      window.setTimeout(() => {
        if (document.activeElement !== els.promptInput) hideSlashMenu();
      }, 120);
    });
    els.sendBtn.disabled = true;
  }

  initTheme();
  applySidebarState();
  // Enable the open/close animation only after the persisted state
  // is applied, so a collapsed sidebar does not animate on load.
  requestAnimationFrame(() => {
    document.body.classList.add("sidebars-ready");
  });
  bindEvents();
  refreshBackground();
  window.setInterval(refreshBackground, 3000);
  updateSettingsButtons();
  updateComposer();
  refreshVoiceModelStatus();
  connect();
})();
