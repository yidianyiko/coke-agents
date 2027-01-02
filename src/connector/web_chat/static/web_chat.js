(() => {
  const POLL_INTERVAL_MS = 1200;
  const TIME_GROUP_GAP_SEC = 300;
  const STORAGE_KEY_USER = "coke_web_chat_user_id";
  const STORAGE_KEY_CHAR = "coke_web_chat_character_id";

  const AVATAR_COLORS = [
    "#07c160",
    "#10aeff",
    "#fa9d3b",
    "#576b95",
    "#ed6b5b",
    "#7b68ee",
    "#20b2aa",
  ];

  const state = {
    meta: null,
    userId: "",
    characterId: "",
    messages: [],
    lastRenderKey: "",
    pollTimer: null,
    polling: false,
    sending: false,
    isComposing: false,
    autoScrollNext: true,
    includeFuture: true,
    readOnly: false,
  };

  const els = {
    railUserAvatar: document.getElementById("rail-user-avatar"),
    railInspectorBtn: document.getElementById("rail-inspector-btn"),
    railReminderBadge: document.getElementById("rail-reminder-badge"),
    railNewUserBtn: document.getElementById("rail-new-user-btn"),
    connDot: document.getElementById("conn-dot"),
    characterSearch: document.getElementById("character-search"),
    newUserBtn: document.getElementById("new-user-btn"),
    userSelect: document.getElementById("user-select"),
    characterList: document.getElementById("character-list"),
    dbBanner: document.getElementById("db-banner"),
    sidebarDbText: document.getElementById("sidebar-db-text"),
    chatTitle: document.getElementById("chat-title"),
    typingIndicator: document.getElementById("typing-indicator"),
    headerDbPill: document.getElementById("header-db-pill"),
    refreshBtn: document.getElementById("refresh-btn"),
    toggleInspectorBtn: document.getElementById("toggle-inspector-btn"),
    errorBar: document.getElementById("error-bar"),
    timeline: document.getElementById("timeline"),
    emptyState: document.getElementById("empty-state"),
    newMsgPill: document.getElementById("new-msg-pill"),
    messageInput: document.getElementById("message-input"),
    sendStatus: document.getElementById("send-status"),
    sendBtn: document.getElementById("send-btn"),
    inspectorPanel: document.getElementById("inspector-panel"),
    closeInspectorBtn: document.getElementById("close-inspector-btn"),
    inspDb: document.getElementById("insp-db"),
    inspHost: document.getElementById("insp-host"),
    inspQueue: document.getElementById("insp-queue"),
    inspFutureCount: document.getElementById("insp-future-count"),
    toggleFuture: document.getElementById("toggle-future"),
    toggleReadonly: document.getElementById("toggle-readonly"),
    remindersContainer: document.getElementById("reminders-container"),
    newUserModal: document.getElementById("new-user-modal"),
    newUserForm: document.getElementById("new-user-form"),
    newUserNickname: document.getElementById("new-user-nickname"),
    modalCloseBtn: document.getElementById("modal-close-btn"),
    modalCancelBtn: document.getElementById("modal-cancel-btn"),
    openSnapshotBtn: document.getElementById("open-snapshot-btn"),
    snapshotModal: document.getElementById("snapshot-modal"),
    snapshotCloseBtn: document.getElementById("snapshot-close-btn"),
    snapshotSearch: document.getElementById("snapshot-search"),
    snapshotSearchBtn: document.getElementById("snapshot-search-btn"),
    snapshotPauseOverdue: document.getElementById("snapshot-pause-overdue"),
    snapshotMetaNote: document.getElementById("snapshot-meta-note"),
    snapshotList: document.getElementById("snapshot-list"),
    snapshotFeedback: document.getElementById("snapshot-feedback"),
  };

  function hashColor(seed) {
    let h = 0;
    const text = String(seed || "");
    for (let i = 0; i < text.length; i += 1) {
      h = (h * 31 + text.charCodeAt(i)) >>> 0;
    }
    return AVATAR_COLORS[h % AVATAR_COLORS.length];
  }

  function avatarInitial(name) {
    const cleaned = String(name || "").trim();
    return cleaned ? cleaned.slice(0, 1).toUpperCase() : "?";
  }

  function findUser(userId) {
    return (state.meta?.users || []).find((u) => u.id === userId) || null;
  }

  function findCharacter(characterId) {
    return (state.meta?.characters || []).find((c) => c.id === characterId) || null;
  }

  function formatDividerTime(tsSec) {
    if (!tsSec) return "";
    const date = new Date(tsSec * 1000);
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const hm = `${pad(date.getHours())}:${pad(date.getMinutes())}`;

    const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
    if (dayKey(date) === dayKey(now)) {
      return hm;
    }
    const yesterday = new Date(now.getTime() - 86400 * 1000);
    if (dayKey(date) === dayKey(yesterday)) {
      return `昨天 ${hm}`;
    }
    if (date.getFullYear() === now.getFullYear()) {
      return `${date.getMonth() + 1}月${date.getDate()}日 ${hm}`;
    }
    return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日 ${hm}`;
  }

  function formatShortClock(tsSec) {
    if (!tsSec) return "";
    const d = new Date(tsSec * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function formatFullTime(tsSec) {
    if (!tsSec) return "无时间";
    const d = new Date(tsSec * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function setError(message) {
    if (!message) {
      els.errorBar.textContent = "";
      els.errorBar.classList.add("hidden");
      return;
    }
    els.errorBar.textContent = message;
    els.errorBar.classList.remove("hidden");
  }

  function setConnected(ok) {
    els.connDot.classList.toggle("ok", ok);
    els.connDot.classList.toggle("err", !ok);
    els.connDot.title = ok ? "已连接本地服务" : "连接失败";
  }

  function isNearBottom() {
    const t = els.timeline;
    return t.scrollHeight - t.scrollTop - t.clientHeight < 90;
  }

  function scrollToBottom() {
    els.timeline.scrollTop = els.timeline.scrollHeight;
    els.newMsgPill.classList.add("hidden");
  }

  function updateSendButton() {
    const hasText = els.messageInput.value.trim().length > 0;
    const hasPair = Boolean(state.userId && state.characterId);
    els.sendBtn.disabled = state.sending || !hasText || !hasPair;
  }

  function renderDbInfo() {
    const meta = state.meta;
    if (!meta) return;
    const aliasPart = meta.listening_character_alias
      ? ` · ${meta.listening_character_alias}`
      : "";
    const label = `${meta.db_name}${aliasPart} · ${meta.queue_mode}`;
    els.headerDbPill.textContent = meta.is_production_db ? `⚠ ${label}` : label;
    els.headerDbPill.classList.toggle("warn", Boolean(meta.is_production_db));
    els.sidebarDbText.textContent = meta.is_production_db
      ? `⚠ 注意：当前库 ${meta.db_name}`
      : `库: ${meta.db_name} (${meta.queue_mode})`;
    els.dbBanner.classList.toggle("warn", Boolean(meta.is_production_db));
    els.inspDb.textContent = meta.db_name || "--";
    els.inspHost.textContent = meta.mongo_host || "--";
    els.inspQueue.textContent = meta.queue_mode || "--";
    els.openSnapshotBtn.classList.toggle("hidden", !meta.snapshot_enabled);
    if (meta.snapshot_enabled) {
      els.snapshotMetaNote.textContent = `来源快照库：${meta.snapshot_db_name} → 目标隔离库：${meta.db_name}（不会修改快照源库）。`;
    }
  }

  function renderUserSelect() {
    const users = state.meta?.users || [];
    els.userSelect.textContent = "";
    if (!users.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "（暂无用户，请点 + 创建）";
      els.userSelect.appendChild(opt);
      els.railUserAvatar.textContent = "?";
      els.railUserAvatar.style.background = "#777";
      return;
    }
    for (const user of users) {
      const opt = document.createElement("option");
      opt.value = user.id;
      opt.textContent = user.nickname;
      if (user.id === state.userId) {
        opt.selected = true;
      }
      els.userSelect.appendChild(opt);
    }
    const activeUser = findUser(state.userId);
    els.railUserAvatar.textContent = avatarInitial(activeUser?.nickname || "我");
    els.railUserAvatar.style.background = hashColor(state.userId || "me");
    els.railUserAvatar.title = activeUser ? `当前扮演：${activeUser.nickname}` : "未选择用户";
  }

  function renderCharacterList(lastMessage) {
    const keyword = els.characterSearch.value.trim().toLowerCase();
    const chars = (state.meta?.characters || []).filter((c) => {
      if (!keyword) return true;
      return (
        c.nickname.toLowerCase().includes(keyword) ||
        c.name.toLowerCase().includes(keyword)
      );
    });
    els.characterList.textContent = "";
    if (!chars.length) {
      const empty = document.createElement("div");
      empty.className = "wx-empty-state";
      empty.style.padding = "24px 12px";
      empty.textContent = "未找到角色";
      els.characterList.appendChild(empty);
      return;
    }
    for (const ch of chars) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `wx-session-item${ch.id === state.characterId ? " active" : ""}`;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", ch.id === state.characterId ? "true" : "false");

      const avatar = document.createElement("div");
      avatar.className = "wx-avatar";
      avatar.style.background = hashColor(ch.id);
      avatar.textContent = avatarInitial(ch.nickname);

      const body = document.createElement("div");
      body.className = "wx-session-body";

      const top = document.createElement("div");
      top.className = "wx-session-top";
      const name = document.createElement("span");
      name.className = "wx-session-name";
      name.textContent = ch.nickname;
      const time = document.createElement("span");
      time.className = "wx-session-time";
      if (ch.id === state.characterId && lastMessage?.timestamp) {
        time.textContent = formatDividerTime(lastMessage.timestamp);
      }
      top.append(name, time);

      const preview = document.createElement("div");
      preview.className = "wx-session-preview";
      if (ch.id === state.characterId && lastMessage) {
        preview.textContent = formatPreviewText(lastMessage);
      } else {
        preview.textContent = ch.platform_id ? `ID: ${ch.platform_id.slice(-8)}` : "点击开始对话";
      }

      body.append(top, preview);
      btn.append(avatar, body);
      btn.addEventListener("click", () => {
        if (state.characterId === ch.id) return;
        state.characterId = ch.id;
        localStorage.setItem(STORAGE_KEY_CHAR, ch.id);
        state.lastRenderKey = "";
        state.autoScrollNext = true;
        updateChatHeader();
        renderCharacterList(null);
        updateSendButton();
        fetchMessages();
      });
      els.characterList.appendChild(btn);
    }
  }

  function formatPreviewText(msg) {
    if (msg.message_type === "voice") return `[语音] ${msg.text || ""}`;
    if (msg.message_type === "image") return "[图片]";
    return msg.text || "";
  }

  function updateChatHeader() {
    const ch = findCharacter(state.characterId);
    els.chatTitle.textContent = ch ? ch.nickname : "未选择角色";
  }

  function formatBubbleText(msg) {
    if (msg.message_type === "voice") {
      return `🎤 [语音] ${msg.text || ""}`;
    }
    if (msg.message_type === "image") {
      return `🖼️ [图片] ${msg.text || ""}`.trim();
    }
    return msg.text || "";
  }

  function renderTimeline(messages) {
    const activeUser = findUser(state.userId);
    const activeChar = findCharacter(state.characterId);
    const renderKey = JSON.stringify(
      messages.map((m) => [m.id, m.status, m.is_future, m.text, m.source])
    );
    if (renderKey === state.lastRenderKey) {
      return;
    }

    const wasNearBottom = isNearBottom() || state.autoScrollNext;
    const prevCount = state.messages.length;
    state.lastRenderKey = renderKey;
    state.messages = messages;

    els.timeline.textContent = "";
    if (!messages.length) {
      els.timeline.appendChild(els.emptyState);
      state.autoScrollNext = false;
      return;
    }

    let lastDividerTs = 0;
    for (const msg of messages) {
      if (msg.timestamp && (!lastDividerTs || msg.timestamp - lastDividerTs >= TIME_GROUP_GAP_SEC)) {
        const divider = document.createElement("div");
        divider.className = "wx-time-divider";
        divider.textContent = formatDividerTime(msg.timestamp);
        els.timeline.appendChild(divider);
        lastDividerTs = msg.timestamp;
      }

      const row = document.createElement("div");
      row.className = `wx-msg-row ${msg.side}${msg.is_future ? " future" : ""}`;

      const avatar = document.createElement("div");
      avatar.className = "wx-avatar sm";
      if (msg.side === "user") {
        avatar.style.background = hashColor(state.userId || "me");
        avatar.textContent = avatarInitial(activeUser?.nickname || "我");
      } else {
        avatar.style.background = hashColor(state.characterId || "bot");
        avatar.textContent = avatarInitial(activeChar?.nickname || "C");
      }

      const col = document.createElement("div");
      col.className = "wx-bubble-col";

      const line = document.createElement("div");
      line.className = "wx-bubble-line";

      const bubble = document.createElement("div");
      bubble.className = "wx-bubble";
      bubble.textContent = formatBubbleText(msg);
      line.appendChild(bubble);

      if (msg.side === "user" && msg.status && msg.status !== "handled") {
        const statusEl = document.createElement("span");
        statusEl.className = `wx-msg-status ${msg.status}`;
        if (msg.status === "pending") statusEl.textContent = "处理中";
        else if (msg.status === "hold") statusEl.textContent = "暂挂";
        else if (msg.status === "failed") {
          statusEl.textContent = "!";
          statusEl.title = msg.error || "发送或处理失败";
        } else {
          statusEl.textContent = msg.status;
        }
        line.appendChild(statusEl);
      }

      col.appendChild(line);

      const metaTags = [];
      if (msg.is_future) {
        metaTags.push({
          cls: "future",
          text: `待发送 ${formatShortClock(msg.timestamp)}`,
        });
      }
      if (msg.source === "reminder") {
        metaTags.push({ cls: "reminder", text: "⏰ 提醒消息" });
      } else if (msg.source === "proactive_message") {
        metaTags.push({ cls: "proactive", text: "📢 主动消息" });
      }
      if (metaTags.length) {
        const metaRow = document.createElement("div");
        metaRow.className = "wx-msg-meta";
        for (const tag of metaTags) {
          const span = document.createElement("span");
          span.className = `wx-source-tag ${tag.cls}`;
          span.textContent = tag.text;
          metaRow.appendChild(span);
        }
        col.appendChild(metaRow);
      }

      row.append(avatar, col);
      els.timeline.appendChild(row);
    }

    if (wasNearBottom) {
      scrollToBottom();
    } else if (messages.length > prevCount) {
      els.newMsgPill.classList.remove("hidden");
    }
    state.autoScrollNext = false;
  }

  function renderReminders(remindersState, reminders) {
    const activeCount = (reminders || []).filter(
      (r) => r.status === "active" || r.status === "pending"
    ).length;
    if (activeCount > 0) {
      els.railReminderBadge.textContent = activeCount > 99 ? "99+" : String(activeCount);
      els.railReminderBadge.classList.remove("hidden");
    } else {
      els.railReminderBadge.classList.add("hidden");
    }

    els.remindersContainer.textContent = "";
    if (remindersState === "unavailable") {
      const p = document.createElement("p");
      p.className = "wx-muted";
      p.textContent = "提醒数据暂时不可用（读取失败）";
      els.remindersContainer.appendChild(p);
      return;
    }
    if (remindersState === "empty" || !reminders || !reminders.length) {
      const p = document.createElement("p");
      p.className = "wx-muted";
      p.textContent = "当前用户暂无提醒";
      els.remindersContainer.appendChild(p);
      return;
    }
    for (const item of reminders) {
      const card = document.createElement("div");
      card.className = "wx-reminder-card";
      const title = document.createElement("div");
      title.className = "wx-reminder-title";
      title.textContent = item.title || "（无标题）";
      const meta = document.createElement("div");
      meta.className = "wx-reminder-meta";
      const status = document.createElement("span");
      status.className = `wx-reminder-status${item.status === "active" ? " active" : ""}`;
      status.textContent = item.status || "unknown";
      const when = document.createElement("span");
      when.textContent = item.next_trigger_time
        ? formatFullTime(item.next_trigger_time)
        : "无触发时间";
      meta.append(status, when);
      if (item.rrule) {
        const rr = document.createElement("span");
        rr.textContent = item.rrule;
        meta.appendChild(rr);
      }
      card.append(title, meta);
      els.remindersContainer.appendChild(card);
    }
  }

  async function fetchMeta() {
    try {
      const resp = await fetch("/api/meta", { headers: { Accept: "application/json" } });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.error || "加载元数据失败");
        setConnected(false);
        return;
      }
      setError("");
      setConnected(true);
      state.meta = data;

      const savedUser = localStorage.getItem(STORAGE_KEY_USER) || "";
      const savedChar = localStorage.getItem(STORAGE_KEY_CHAR) || "";
      const userIds = new Set((data.users || []).map((u) => u.id));
      const charIds = new Set((data.characters || []).map((c) => c.id));

      state.userId = userIds.has(savedUser) ? savedUser : data.default_user_id || "";
      state.characterId = charIds.has(savedChar)
        ? savedChar
        : data.default_character_id || "";

      renderDbInfo();
      renderUserSelect();
      updateChatHeader();
      renderCharacterList(null);
      updateSendButton();
      await fetchMessages();
    } catch (err) {
      setConnected(false);
      setError(`无法连接服务器：${err.message}`);
    }
  }

  async function fetchMessages() {
    if (state.polling || !state.userId || !state.characterId) return;
    state.polling = true;
    try {
      const params = new URLSearchParams({
        user_id: state.userId,
        character_id: state.characterId,
        platform: state.meta?.platform || "wechat",
        deliver: state.readOnly ? "0" : "1",
        include_future: state.includeFuture ? "1" : "0",
      });
      const resp = await fetch(`/api/messages?${params.toString()}`, {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json();
      if (!resp.ok) {
        setConnected(false);
        setError(data.error || "拉取消息失败");
        return;
      }
      setConnected(true);
      setError("");
      const messages = data.messages || [];
      renderTimeline(messages);
      renderCharacterList(messages[messages.length - 1] || null);
      els.typingIndicator.classList.toggle("hidden", !data.is_typing);
      els.inspFutureCount.textContent = String(data.future_outputs || 0);
      renderReminders(data.reminders_state, data.reminders);
    } catch (err) {
      setConnected(false);
      setError(`拉取消息失败：${err.message}`);
    } finally {
      state.polling = false;
    }
  }

  async function sendMessage(overrideText) {
    const text = (overrideText !== undefined ? overrideText : els.messageInput.value).trim();
    if (!text || !state.userId || !state.characterId || state.sending) return;

    state.sending = true;
    els.sendStatus.textContent = "发送中...";
    updateSendButton();

    try {
      const resp = await fetch("/api/messages", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: state.userId,
          character_id: state.characterId,
          platform: state.meta?.platform || "wechat",
          text,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        els.sendStatus.textContent = data.error || "发送失败";
        return;
      }
      if (overrideText === undefined) {
        els.messageInput.value = "";
      }
      els.sendStatus.textContent = "";
      state.autoScrollNext = true;
      await fetchMessages();
      els.messageInput.focus();
    } catch (err) {
      els.sendStatus.textContent = `发送失败：${err.message}`;
    } finally {
      state.sending = false;
      updateSendButton();
    }
  }

  function toggleInspector(forceOpen) {
    const shouldOpen =
      forceOpen !== undefined
        ? forceOpen
        : els.inspectorPanel.classList.contains("hidden");
    els.inspectorPanel.classList.toggle("hidden", !shouldOpen);
    els.railInspectorBtn.classList.toggle("active", shouldOpen);
  }

  function openNewUserModal() {
    els.newUserNickname.value = "";
    els.newUserModal.classList.remove("hidden");
    els.newUserNickname.focus();
  }

  function closeNewUserModal() {
    els.newUserModal.classList.add("hidden");
  }

  async function handleCreateUser(event) {
    event.preventDefault();
    const nickname = els.newUserNickname.value.trim();
    if (!nickname) return;
    try {
      const resp = await fetch("/api/users/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          nickname,
          platform: state.meta?.platform || "wechat",
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.error || "创建测试用户失败");
        return;
      }
      closeNewUserModal();
      state.meta.users.push(data);
      state.meta.users.sort((a, b) => a.nickname.localeCompare(b.nickname));
      state.userId = data.id;
      localStorage.setItem(STORAGE_KEY_USER, data.id);
      state.lastRenderKey = "";
      state.autoScrollNext = true;
      renderUserSelect();
      updateSendButton();
      await fetchMessages();
    } catch (err) {
      setError(`创建测试用户失败：${err.message}`);
    }
  }

  async function openSnapshotModal() {
    els.snapshotModal.classList.remove("hidden");
    els.snapshotFeedback.classList.add("hidden");
    await loadSnapshotUsers();
    els.snapshotSearch.focus();
  }

  function closeSnapshotModal() {
    els.snapshotModal.classList.add("hidden");
  }

  function setSnapshotFeedback(text, isError) {
    els.snapshotFeedback.textContent = text;
    els.snapshotFeedback.classList.toggle("error", Boolean(isError));
    els.snapshotFeedback.classList.remove("hidden");
  }

  async function loadSnapshotUsers() {
    els.snapshotList.textContent = "";
    const loading = document.createElement("p");
    loading.className = "wx-muted";
    loading.style.padding = "12px";
    loading.textContent = "加载快照用户中...";
    els.snapshotList.appendChild(loading);
    try {
      const q = els.snapshotSearch.value.trim();
      const params = new URLSearchParams({ limit: "40" });
      if (q) params.set("q", q);
      const resp = await fetch(`/api/snapshot/users?${params.toString()}`, {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json();
      if (!resp.ok) {
        setSnapshotFeedback(data.error || "读取快照用户失败", true);
        return;
      }
      const users = data.users || [];
      els.snapshotList.textContent = "";
      if (!users.length) {
        const empty = document.createElement("p");
        empty.className = "wx-muted";
        empty.style.padding = "12px";
        empty.textContent = "未找到匹配用户";
        els.snapshotList.appendChild(empty);
        return;
      }
      for (const user of users) {
        const row = document.createElement("div");
        row.className = "wx-snapshot-row";

        const info = document.createElement("div");
        info.className = "wx-snapshot-info";
        const nameLine = document.createElement("div");
        nameLine.className = "wx-snapshot-name";
        const nick = document.createElement("span");
        nick.textContent = user.nickname || "未命名";
        const idTag = document.createElement("span");
        idTag.className = "wx-snapshot-id";
        idTag.textContent = user.id;
        nameLine.append(nick, idTag);

        const stats = document.createElement("div");
        stats.className = "wx-snapshot-stats";
        const parts = [
          `入站 ${user.input_count}`,
          `出站 ${user.output_count}`,
          `提醒 ${user.active_reminders}/${user.total_reminders}`,
          `笔记 ${user.notes_count}`,
          `记忆 ${user.embeddings_count}`,
          `最近 ${user.last_activity_at ? formatFullTime(user.last_activity_at) : "无"}`,
        ];
        for (const text of parts) {
          const span = document.createElement("span");
          span.textContent = text;
          stats.appendChild(span);
        }
        info.append(nameLine, stats);

        const cloneBtn = document.createElement("button");
        cloneBtn.type = "button";
        cloneBtn.className = "wx-btn-primary";
        cloneBtn.textContent = "克隆并切换";
        cloneBtn.addEventListener("click", () => cloneSnapshotUser(user.id, cloneBtn));

        row.append(info, cloneBtn);
        els.snapshotList.appendChild(row);
      }
    } catch (err) {
      setSnapshotFeedback(`读取快照用户失败：${err.message}`, true);
    }
  }

  async function cloneSnapshotUser(userId, button) {
    const prevLabel = button.textContent;
    button.disabled = true;
    button.textContent = "克隆中...";
    els.snapshotFeedback.classList.add("hidden");
    try {
      const resp = await fetch("/api/snapshot/clone", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: userId,
          pause_overdue_reminders: els.snapshotPauseOverdue.checked,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setSnapshotFeedback(data.error || "克隆失败", true);
        return;
      }
      localStorage.setItem(STORAGE_KEY_USER, data.user.id);
      if (data.preferred_character_id) {
        localStorage.setItem(STORAGE_KEY_CHAR, data.preferred_character_id);
      }
      state.lastRenderKey = "";
      state.autoScrollNext = true;
      await fetchMeta();
      const c = data.counts || {};
      const summary =
        `已克隆 ${data.user.nickname}：入站 ${c.inputmessages || 0}、出站 ${c.outputmessages || 0}、` +
        `提醒 ${c.reminders || 0}（暂停过期 ${data.paused_overdue_reminders || 0}）、` +
        `笔记 ${c.notes || 0}、记忆 ${c.embeddings || 0}。`;
      els.sendStatus.textContent = summary;
      closeSnapshotModal();
    } catch (err) {
      setSnapshotFeedback(`克隆失败：${err.message}`, true);
    } finally {
      button.disabled = false;
      button.textContent = prevLabel;
    }
  }

  function bindEvents() {
    els.characterSearch.addEventListener("input", () => {
      renderCharacterList(state.messages[state.messages.length - 1] || null);
    });

    els.userSelect.addEventListener("change", () => {
      state.userId = els.userSelect.value;
      localStorage.setItem(STORAGE_KEY_USER, state.userId);
      state.lastRenderKey = "";
      state.autoScrollNext = true;
      renderUserSelect();
      updateSendButton();
      fetchMessages();
    });

    els.messageInput.addEventListener("input", updateSendButton);
    els.messageInput.addEventListener("compositionstart", () => {
      state.isComposing = true;
    });
    els.messageInput.addEventListener("compositionend", () => {
      state.isComposing = false;
    });
    els.messageInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        if (state.isComposing || event.isComposing || event.keyCode === 229) {
          return;
        }
        event.preventDefault();
        sendMessage();
      }
    });

    els.sendBtn.addEventListener("click", () => sendMessage());
    els.refreshBtn.addEventListener("click", () => fetchMessages());

    els.timeline.addEventListener("scroll", () => {
      if (isNearBottom()) {
        els.newMsgPill.classList.add("hidden");
      }
    });
    els.newMsgPill.addEventListener("click", scrollToBottom);

    document.querySelectorAll(".wx-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const text = chip.getAttribute("data-text") || "";
        els.messageInput.value = text;
        updateSendButton();
        els.messageInput.focus();
      });
    });

    els.toggleInspectorBtn.addEventListener("click", () => toggleInspector());
    els.railInspectorBtn.addEventListener("click", () => toggleInspector());
    els.closeInspectorBtn.addEventListener("click", () => toggleInspector(false));

    els.toggleFuture.addEventListener("change", () => {
      state.includeFuture = els.toggleFuture.checked;
      state.lastRenderKey = "";
      fetchMessages();
    });
    els.toggleReadonly.addEventListener("change", () => {
      state.readOnly = els.toggleReadonly.checked;
      fetchMessages();
    });

    els.newUserBtn.addEventListener("click", openNewUserModal);
    els.railNewUserBtn.addEventListener("click", openNewUserModal);
    els.modalCloseBtn.addEventListener("click", closeNewUserModal);
    els.modalCancelBtn.addEventListener("click", closeNewUserModal);
    els.newUserModal.addEventListener("click", (event) => {
      if (event.target === els.newUserModal) closeNewUserModal();
    });
    els.newUserForm.addEventListener("submit", handleCreateUser);

    els.openSnapshotBtn.addEventListener("click", openSnapshotModal);
    els.snapshotCloseBtn.addEventListener("click", closeSnapshotModal);
    els.snapshotModal.addEventListener("click", (event) => {
      if (event.target === els.snapshotModal) closeSnapshotModal();
    });
    els.snapshotSearchBtn.addEventListener("click", loadSnapshotUsers);
    els.snapshotSearch.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        loadSnapshotUsers();
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        fetchMessages();
      }
    });
  }

  function startPolling() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      if (!document.hidden) {
        fetchMessages();
      }
    }, POLL_INTERVAL_MS);
  }

  bindEvents();
  fetchMeta();
  startPolling();
})();
