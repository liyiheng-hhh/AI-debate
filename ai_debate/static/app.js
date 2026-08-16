const state = {
  rooms: [],
  profiles: [],
  agents: [],
  currentRoom: null,
  selectedStyle: "natural",
  replyTo: null,
  generating: false,
  abortController: null,
  mentionMatches: [],
  mentionIndex: 0,
  mentionStart: -1,
  directorRunning: false,
  directorTimer: null,
  directorRoomId: null,
};

const $ = (selector) => document.querySelector(selector);

function profileHost(profile) {
  try {
    return new URL(profile?.base_url || "").host.replace(/^www\./, "");
  } catch (_) {
    return "";
  }
}

function profileLabel(profile, { keyNote = false } = {}) {
  const host = profileHost(profile);
  const note = keyNote && profile && !profile.api_key_configured ? " · 未配置密钥" : "";
  const via = host ? ` · ${host}` : "";
  return `${profile.display_name} · ${profile.model_name}${via}${note}`;
}

async function fetchJSON(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let detail = `请求失败（${response.status}）`;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
      if (Array.isArray(detail)) detail = detail.map((item) => item.msg).join("；");
    } catch (_) {}
    throw new Error(detail);
  }
  return response.json();
}

function toast(message, type = "info") {
  const node = document.createElement("div");
  node.className = `toast ${type === "error" ? "error" : ""}`;
  node.textContent = message;
  $("#toast-stack").appendChild(node);
  window.setTimeout(() => node.remove(), 4200);
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function truncate(text, length = 34) {
  if (!text) return "还没有发言";
  const clean = text.replace(/\s+/g, " ").trim();
  return clean.length > length ? `${clean.slice(0, length)}…` : clean;
}

function isLiveScene(room = state.currentRoom) {
  return room?.room_type === "social" || room?.room_type === "test";
}

function participantById(id) {
  return state.currentRoom?.participants.find((participant) => participant.id === id);
}

function messageById(id) {
  return state.currentRoom?.messages.find((message) => message.id === id);
}

async function loadProfiles() {
  state.profiles = await fetchJSON("/api/profiles");
  renderNewRoomProfiles();
}

async function loadAgents() {
  state.agents = await fetchJSON("/api/agents");
  renderAgentLibrary();
  renderSocialRoomAgents();
}

async function loadRooms(preferredId = null) {
  state.rooms = await fetchJSON("/api/rooms");
  renderRooms();
  const target = preferredId || state.currentRoom?.id || state.rooms[0]?.id;
  if (target) await selectRoom(target);
}

function renderRooms() {
  const list = $("#room-list");
  list.replaceChildren();
  for (const room of state.rooms) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `room-item ${state.currentRoom?.id === room.id ? "active" : ""}`;
    const name = document.createElement("strong");
    name.textContent = room.name;
    const preview = document.createElement("span");
    preview.textContent = truncate(room.last_message || room.topic);
    button.append(name, preview);
    button.addEventListener("click", () => selectRoom(room.id));
    list.appendChild(button);
  }
}

async function selectRoom(roomId) {
  if (state.generating) {
    toast("请先停止当前发言，再切换群聊。", "error");
    return;
  }
  try {
    stopDirector(false);
    state.currentRoom = await fetchJSON(`/api/rooms/${roomId}`);
    clearReply();
    renderRooms();
    renderCurrentRoom();
    closeMobileSidebar();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderCurrentRoom() {
  const room = state.currentRoom;
  if (!room) return;
  room.messages = Array.isArray(room.messages) ? room.messages : [];
  room.participants = Array.isArray(room.participants) ? room.participants : [];
  $("#room-title").textContent = room.name;
  const topicText = room.topic || (isLiveScene(room) ? "尚未描述现实场景" : "尚未设置固定议题");
  $("#room-topic").textContent = topicText;
  $("#room-topic").title = topicText;
  document.querySelector(".mode-badge").textContent =
    room.room_type === "test" ? "测试模式" : isLiveScene(room) ? "社会模拟 · MVP" : "单步模式";
  $("#message-input").placeholder = isLiveScene(room)
    ? (room.user_mode === "participant" ? "以普通参与者身份发言，或使用 @ 点名角色…" : "调节环境或参与讨论，使用 @ 点名角色…")
    : "输入消息，或使用 @ 点名一个 AI…";
  $("#export-button").href = `/api/rooms/${room.id}/export.md`;
  $("#welcome-card").classList.toggle(
    "hidden",
    isLiveScene(room) || room.messages.length > 0,
  );
  const composerPanel = document.querySelector(".composer-panel");
  composerPanel.scrollTop = 0;
  composerPanel.scrollLeft = 0;
  renderWelcomeCard();
  renderMessages();
  renderSpeakerButtons();
  renderDirectorControls();
  if (typeof window.renderTestChrome === "function") window.renderTestChrome(room);
  requestAnimationFrame(() => {
    resetHorizontalLayout();
    if (room.messages.length > 0) scrollToBottom();
  });
}

function renderWelcomeCard() {
  const room = state.currentRoom;
  if (!room || isLiveScene(room) || room.messages.length > 0) return;
  const card = $("#welcome-card");
  card.classList.remove("social-empty");
  $("#welcome-title").textContent = "开始一场多 AI 讨论";
  $("#welcome-description").textContent =
    "普通消息只进入群聊。输入 @ 选择一个 AI，或者在下方直接指定下一位发言人。";
  const people = $("#welcome-participants");
  people.replaceChildren();
  people.classList.add("hidden");
  const start = $("#welcome-start-button");
  start.classList.add("hidden");
}

const activityLabels = { 1: "很低", 2: "较低", 3: "适中", 4: "活跃", 5: "很活跃" };
const activityDelays = { 1: 10000, 2: 7500, 3: 5000, 4: 2500, 5: 0 };

function renderDirectorControls() {
  const social = isLiveScene(state.currentRoom);
  $("#director-row").classList.toggle("hidden", !social);
  if (!social) return;
  const level = Number(state.currentRoom.activity_level || 3);
  $("#room-activity").value = String(level);
  $("#room-activity-output").textContent = activityLabels[level];
  $("#director-dot").classList.toggle("active", state.directorRunning);
  $("#director-status-text").textContent = state.directorRunning ? "混合 Director 运行中" : "混合 Director 已暂停";
  $("#director-toggle").textContent = state.directorRunning ? "Ⅱ 暂停讨论" : "▶ 启动讨论";
}

function stopDirector(showToast = true) {
  state.directorRunning = false;
  state.directorRoomId = null;
  if (state.directorTimer) window.clearTimeout(state.directorTimer);
  state.directorTimer = null;
  if ($("#director-row")) renderDirectorControls();
  if (showToast) toast("混合 Director 已暂停。当前生成会完成，但不会继续安排下一位。");
}

function scheduleDirectorTurn(delay = null) {
  if (!state.directorRunning || !state.currentRoom) return;
  if (state.directorTimer) window.clearTimeout(state.directorTimer);
  const level = Number(state.currentRoom.activity_level || 3);
  const wait = delay ?? activityDelays[level];
  if (wait <= 0) {
    $("#director-next-hint").textContent = "即将分配下一次发言机会";
  } else {
    const seconds = wait / 1000;
    $("#director-next-hint").textContent = `预计 ${seconds} 秒后分配下一次发言机会`;
  }
  state.directorTimer = window.setTimeout(runDirectorTurn, wait);
}

async function runDirectorTurn() {
  if (!state.directorRunning || !state.currentRoom || state.currentRoom.id !== state.directorRoomId) return;
  if (state.generating) {
    scheduleDirectorTurn(1200);
    return;
  }
  try {
    $("#director-next-hint").textContent = "正在理解当前社会情景并分配发言机会";
    const decision = await fetchJSON(`/api/social-rooms/${state.currentRoom.id}/director/next`, { method: "POST" });
    const situation = decision.situation ? ` · ${decision.situation}` : "";
    $("#director-next-hint").textContent = `${decision.participant.display_name} 获得发言机会 · ${decision.reason}${situation}`;
    await generateTurn(decision.participant.id, null, "natural", { fromDirector: true });
  } catch (error) {
    stopDirector(false);
    toast(`混合 Director 已暂停：${error.message}`, "error");
  }
}

function toggleDirector() {
  if (state.directorRunning) {
    stopDirector();
    return;
  }
  if (!isLiveScene(state.currentRoom)) return;
  state.directorRunning = true;
  state.directorRoomId = state.currentRoom.id;
  renderDirectorControls();
  $("#director-next-hint").textContent = "正在分配第一次发言机会";
  scheduleDirectorTurn(400);
}

function renderSpeakerButtons() {
  const container = $("#speaker-buttons");
  container.replaceChildren();
  for (const participant of state.currentRoom?.participants || []) {
    if (!participant.enabled) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "speaker-button";
    button.disabled = state.generating;

    const avatar = document.createElement("span");
    avatar.className = "mini-avatar";
    avatar.style.background = participant.color;
    avatar.textContent = participant.avatar;
    const text = document.createElement("span");
    text.textContent = `让 ${participant.display_name} 发言`;
    button.append(avatar, text);
    button.addEventListener("click", () => {
      generateTurn(participant.id, state.replyTo?.id || null);
    });
    container.appendChild(button);
  }
}

function makeAction(label, handler, title = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  if (title) button.title = title;
  button.addEventListener("click", handler);
  return button;
}

function messageElement(message, { temporary = false } = {}) {
  const participant = message.sender_type === "ai" ? participantById(message.sender_id) : null;
  const wrapper = document.createElement("article");
  wrapper.className = `message ${message.sender_type === "moderator" ? "moderator" : "ai"}`;
  wrapper.dataset.messageId = message.id;

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = participant?.avatar || (message.sender_type === "moderator" ? "我" : "AI");
  if (participant?.color) avatar.style.background = participant.color;

  const body = document.createElement("div");
  body.className = "message-body";
  const meta = document.createElement("div");
  meta.className = "message-meta";
  const name = document.createElement("strong");
  name.textContent = message.sender_name;
  const time = document.createElement("span");
  time.textContent = temporary ? "正在发言" : formatTime(message.created_at);
  meta.append(name, time);
  const telemetry = message.metadata || {};
  const called = telemetry.actual_model || telemetry.model_name;
  if (!temporary && message.sender_type === "ai" && called) {
    const modelTag = document.createElement("span");
    modelTag.className = "message-model";
    modelTag.textContent = called;
    modelTag.title = `实际调用：${called}`;
    meta.appendChild(modelTag);
  }
  if (!temporary && message.sender_type === "ai" && (telemetry.latency_ms || telemetry.usage?.total_tokens)) {
    const stats = document.createElement("span");
    const parts = [];
    if (telemetry.usage?.total_tokens) parts.push(`${telemetry.usage.total_tokens} tokens`);
    if (telemetry.latency_ms) parts.push(`${(telemetry.latency_ms / 1000).toFixed(1)}s`);
    stats.textContent = `· ${parts.join(" · ")}`;
    stats.title = called ? `实际调用：${called}` : "本次调用统计";
    meta.appendChild(stats);
  }

  const bubble = document.createElement("div");
  bubble.className = "message-bubble";
  const quoted = message.reply_to_id ? messageById(message.reply_to_id) : null;
  if (quoted && !temporary) {
    const quote = document.createElement("div");
    quote.className = "quoted-message";
    quote.textContent = `${quoted.sender_name}：${truncate(quoted.content, 90)}`;
    bubble.appendChild(quote);
  }

  const content = document.createElement("div");
  content.className = "message-content";
  if (temporary) {
    content.classList.add("typing-bubble");
    const dots = document.createElement("span");
    dots.className = "typing-dots";
    dots.innerHTML = "<i></i><i></i><i></i>";
    const typingText = document.createElement("span");
    typingText.textContent = `${message.sender_name} 正在斟酌…`;
    content.append(dots, typingText);
  } else {
    content.textContent = message.content;
  }
  bubble.appendChild(content);

  const actions = document.createElement("div");
  actions.className = "message-actions";
  if (!temporary) {
    actions.appendChild(makeAction("引用", () => setReply(message)));
    if (message.sender_type === "ai") {
      actions.appendChild(makeAction("让另一位回应", () => askOtherParticipant(message)));
      actions.appendChild(makeAction("继续展开", () => generateTurn(message.sender_id, message.id, "expand")));
      actions.appendChild(makeAction("重试", () => retryMessage(message)));
    }
    actions.appendChild(makeAction("复制", () => copyMessage(message)));
  }

  body.append(meta, bubble, actions);
  wrapper.append(avatar, body);
  return wrapper;
}

function renderMessages() {
  const list = $("#message-list");
  list.replaceChildren();
  for (const message of state.currentRoom?.messages || []) {
    list.appendChild(messageElement(message));
  }
}

function scrollToBottom() {
  const scroll = $("#chat-scroll");
  scroll.scrollLeft = 0;
  scroll.scrollTop = scroll.scrollHeight;
}

function resetHorizontalLayout() {
  for (const selector of [".main-panel", "#chat-scroll", ".composer-panel"]) {
    const element = $(selector);
    if (element) element.scrollLeft = 0;
  }
}

function setReply(message) {
  state.replyTo = message;
  $("#reply-name").textContent = message.sender_name;
  $("#reply-text").textContent = truncate(message.content, 110);
  $("#reply-banner").classList.remove("hidden");
  $("#message-input").focus();
}

function clearReply() {
  state.replyTo = null;
  $("#reply-banner").classList.add("hidden");
}

async function copyMessage(message) {
  try {
    await navigator.clipboard.writeText(message.content);
    toast("消息已复制。")
  } catch (_) {
    toast("浏览器未允许复制，请手动选择文本。", "error");
  }
}

function askOtherParticipant(message) {
  const candidates = state.currentRoom.participants.filter(
    (participant) => participant.enabled && participant.id !== message.sender_id
  );
  if (!candidates.length) {
    toast("当前没有其他可发言的 AI。", "error");
    return;
  }
  if (candidates.length > 1) {
    toast(`已选择 ${candidates[0].display_name}。更多参与者加入后将提供选择菜单。`);
  }
  generateTurn(candidates[0].id, message.id);
}

function retryMessage(message) {
  const source = message.reply_to_id || message.id;
  generateTurn(
    message.sender_id,
    source,
    "重新生成一条不同且更自然的回应，避免复述上一版本。"
  );
}

function setGenerating(active) {
  state.generating = active;
  $("#stop-button").classList.toggle("hidden", !active);
  $("#send-button").disabled = active;
  renderSpeakerButtons();
}

function appendDelta(tempNode, text, fullText) {
  const content = tempNode.querySelector(".message-content");
  if (!fullText) return;
  content.classList.remove("typing-bubble");
  content.textContent = fullText;
  scrollToBottom();
}

async function generateTurn(participantId, focusMessageId = null, styleOverride = null, options = {}) {
  if (state.generating || !state.currentRoom) {
    if (state.generating) toast("当前有人正在发言。可先点击停止生成。", "error");
    return;
  }
  const participant = participantById(participantId);
  if (!participant) {
    toast("找不到这位参与者。", "error");
    return;
  }

  setGenerating(true);
  clearReply();
  state.abortController = new AbortController();
  const tempMessage = {
    id: `temp-${Date.now()}`,
    sender_type: "ai",
    sender_id: participant.id,
    sender_name: participant.display_name,
    content: "",
  };
  const tempNode = messageElement(tempMessage, { temporary: true });
  $("#message-list").appendChild(tempNode);
  scrollToBottom();

  let fullText = "";
  let completedMessage = null;
  let failedMessage = null;
  let succeeded = false;
  try {
    const response = await fetch(`/api/rooms/${state.currentRoom.id}/turns/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        participant_id: participantId,
        focus_message_id: focusMessageId,
        temporary_style: styleOverride || state.selectedStyle,
      }),
      signal: state.abortController.signal,
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `请求失败（${response.status}）`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "delta") {
          fullText += event.text;
          appendDelta(tempNode, event.text, fullText);
        } else if (event.type === "done") {
          completedMessage = event.message;
        } else if (event.type === "error") {
          failedMessage = event.message;
        }
      }
      if (done) break;
    }
    if (buffer.trim()) {
      const event = JSON.parse(buffer);
      if (event.type === "done") completedMessage = event.message;
      if (event.type === "error") failedMessage = event.message;
    }

    tempNode.remove();
    if (failedMessage) throw new Error(failedMessage);
    if (completedMessage) {
      succeeded = true;
      state.currentRoom.messages.push(completedMessage);
      $("#message-list").appendChild(messageElement(completedMessage));
      $("#welcome-card").classList.add("hidden");
      scrollToBottom();
      await refreshRoomListOnly();
    } else {
      throw new Error("生成连接结束，但没有收到完整消息。")
    }
  } catch (error) {
    tempNode.remove();
    if (error.name === "AbortError") {
      toast("已停止生成，未完成内容没有写入群聊。")
    } else {
      toast(error.message, "error");
    }
  } finally {
    state.abortController = null;
    setGenerating(false);
    if (options.fromDirector && state.directorRunning) {
      if (succeeded) {
        scheduleDirectorTurn();
      } else {
        stopDirector(false);
        toast("角色发言生成失败，混合 Director 已自动暂停。", "error");
      }
    }
  }
  return succeeded;
}

async function refreshRoomListOnly() {
  try {
    state.rooms = await fetchJSON("/api/rooms");
    renderRooms();
  } catch (_) {}
}

async function submitModeratorMessage() {
  const input = $("#message-input");
  const content = input.value.trim();
  if (!content) return;
  if (state.generating) {
    toast("请先停止当前发言，再插入新观点。", "error");
    return;
  }

  try {
    const explicitReplyId = state.replyTo?.id || null;
    $("#send-button").disabled = true;
    const result = await fetchJSON(`/api/rooms/${state.currentRoom.id}/messages`, {
      method: "POST",
      body: JSON.stringify({ content, reply_to_id: explicitReplyId }),
    });
    state.currentRoom.messages.push(result.message);
    $("#message-list").appendChild(messageElement(result.message));
    $("#welcome-card").classList.add("hidden");
    input.value = "";
    autoResizeInput();
    clearReply();
    closeMentionMenu();
    scrollToBottom();
    await refreshRoomListOnly();

    if (result.mentions.length === 1) {
      await generateTurn(result.mentions[0].id, explicitReplyId);
    } else if (result.mentions.length > 1) {
      toast("单步模式一次只触发一位 AI。消息已发出，请在下方指定下一位发言人。")
    }
  } catch (error) {
    toast(error.message, "error");
  } finally {
    if (!state.generating) $("#send-button").disabled = false;
  }
}

function autoResizeInput() {
  const input = $("#message-input");
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 150)}px`;
}

function updateMentionMenu() {
  const input = $("#message-input");
  const beforeCaret = input.value.slice(0, input.selectionStart);
  const match = beforeCaret.match(/@([^\s@]*)$/);
  if (!match || !state.currentRoom) {
    closeMentionMenu();
    return;
  }
  const query = match[1].toLocaleLowerCase();
  state.mentionStart = input.selectionStart - match[0].length;
  state.mentionMatches = state.currentRoom.participants.filter(
    (participant) => participant.enabled && participant.display_name.toLocaleLowerCase().includes(query)
  );
  state.mentionIndex = 0;
  renderMentionMenu();
}

function renderMentionMenu() {
  const menu = $("#mention-menu");
  menu.replaceChildren();
  if (!state.mentionMatches.length) {
    closeMentionMenu();
    return;
  }
  state.mentionMatches.forEach((participant, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `mention-option ${index === state.mentionIndex ? "active" : ""}`;
    button.setAttribute("role", "option");
    const avatar = document.createElement("span");
    avatar.className = "mini-avatar";
    avatar.style.background = participant.color;
    avatar.textContent = participant.avatar;
    const text = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = participant.display_name;
    const detail = document.createElement("small");
    detail.textContent = ` · ${participant.model_name || participant.model_alias || "AI"}`;
    text.append(name, detail);
    button.append(avatar, text);
    button.addEventListener("mousedown", (event) => {
      event.preventDefault();
      insertMention(participant);
    });
    menu.appendChild(button);
  });
  menu.classList.remove("hidden");
  positionMentionMenu();
}

function positionMentionMenu() {
  const menu = $("#mention-menu");
  const input = $("#message-input");
  if (menu.classList.contains("hidden")) return;

  menu.style.maxHeight = "";
  const inputRect = input.getBoundingClientRect();
  const margin = 8;
  const gap = 7;
  const desiredHeight = menu.offsetHeight;
  const availableAbove = inputRect.top - margin;
  const availableBelow = window.innerHeight - inputRect.bottom - margin;
  const openAbove = availableAbove >= desiredHeight || availableAbove >= availableBelow;
  const availableHeight = Math.max(56, openAbove ? availableAbove : availableBelow);
  const left = Math.min(
    Math.max(margin, inputRect.left),
    Math.max(margin, window.innerWidth - menu.offsetWidth - margin)
  );

  menu.style.left = `${left}px`;
  menu.style.bottom = "auto";
  menu.style.maxHeight = `${Math.min(240, availableHeight)}px`;
  menu.style.top = `${openAbove
    ? Math.max(margin, inputRect.top - gap - Math.min(desiredHeight, availableHeight))
    : inputRect.bottom + gap}px`;
}

function insertMention(participant) {
  const input = $("#message-input");
  const caret = input.selectionStart;
  const before = input.value.slice(0, state.mentionStart);
  const after = input.value.slice(caret);
  input.value = `${before}@${participant.display_name} ${after}`;
  const nextCaret = before.length + participant.display_name.length + 2;
  input.setSelectionRange(nextCaret, nextCaret);
  closeMentionMenu();
  input.focus();
  autoResizeInput();
}

function closeMentionMenu() {
  state.mentionMatches = [];
  state.mentionStart = -1;
  $("#mention-menu").classList.add("hidden");
}

function openModal(id) { $(`#${id}`).classList.remove("hidden"); }
function closeModal(id) {
  const node = $(`#${id}`);
  if (!node || node.classList.contains("locked")) return;
  node.classList.add("hidden");
}

const sceneInit = {
  controller: null,
  cancelled: false,
  roomId: null,
};

function isSceneInitOpen() {
  return Boolean($("#scene-init-modal") && !$("#scene-init-modal").classList.contains("hidden"));
}

function showSceneInit(title = "正在初始化场景") {
  sceneInit.cancelled = false;
  sceneInit.roomId = null;
  sceneInit.controller = new AbortController();
  $("#scene-init-title").textContent = title;
  $("#scene-init-cancel").disabled = false;
  updateSceneInit({ percent: 0, label: "正在创建场景…", current: 0, total: 0 });
  $("#scene-init-modal").classList.remove("hidden");
}

function hideSceneInit() {
  $("#scene-init-modal").classList.add("hidden");
  sceneInit.controller = null;
}

function cancelSceneInit() {
  if (!isSceneInitOpen() || sceneInit.cancelled) return;
  sceneInit.cancelled = true;
  $("#scene-init-cancel").disabled = true;
  $("#scene-init-status").textContent = "正在取消并退出…";
  sceneInit.controller?.abort();
}

async function discardStartedRoom(roomId) {
  if (!roomId) return;
  try {
    await fetchJSON(`/api/rooms/${roomId}`, { method: "DELETE" });
  } catch (_) {}
}

function updateSceneInit(event = {}) {
  const percent = Math.max(0, Math.min(100, Number(event.percent) || 0));
  const label = event.label || "正在初始化场景…";
  const current = Number(event.current) || 0;
  const total = Number(event.total) || 0;
  $("#scene-init-status").textContent = label;
  $("#scene-init-percent").textContent = `${percent}%`;
  $("#scene-init-step").textContent = total > 0 ? `${Math.min(current, total)} / ${total}` : "";
  $("#scene-init-bar").style.width = `${percent}%`;
  const bar = $("#scene-init-progress");
  bar.setAttribute("aria-valuenow", String(percent));
  bar.setAttribute("aria-valuetext", label);
}

async function consumeNDJSON(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) {
      if (!line.trim()) continue;
      onEvent(JSON.parse(line));
    }
    if (done) break;
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer));
}

async function runSceneInitStream(url, options = {}) {
  const title = options.title || "正在初始化场景";
  const cancelMessage = options.cancelMessage || "已取消场景初始化。";
  showSceneInit(title);
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: sceneInit.controller.signal,
    });
    if (!response.ok) {
      let detail = `请求失败（${response.status}）`;
      try {
        const payload = await response.json();
        detail = payload.detail || detail;
        if (Array.isArray(detail)) detail = detail.map((item) => item.msg).join("；");
      } catch (_) {}
      throw new Error(detail);
    }
    let room = null;
    let failed = null;
    await consumeNDJSON(response, (event) => {
      if (event.room_id) sceneInit.roomId = event.room_id;
      if (event.type === "error") {
        failed = event.message || "创建场景失败。";
        return;
      }
      updateSceneInit(event);
      if (event.type === "done") {
        room = event.room;
        if (room?.id) sceneInit.roomId = room.id;
      }
    });
    if (sceneInit.cancelled) {
      await discardStartedRoom(sceneInit.roomId);
      hideSceneInit();
      toast(cancelMessage);
      return null;
    }
    if (failed) throw new Error(failed);
    if (!room?.id) throw new Error("场景已创建，但没有返回完整结果。");
    await new Promise((resolve) => window.setTimeout(resolve, 280));
    if (sceneInit.cancelled) {
      await discardStartedRoom(room.id);
      hideSceneInit();
      toast(cancelMessage);
      return null;
    }
    hideSceneInit();
    return room;
  } catch (error) {
    const roomId = sceneInit.roomId;
    hideSceneInit();
    if (error?.name === "AbortError" || sceneInit.cancelled) {
      await discardStartedRoom(roomId);
      toast(cancelMessage);
      return null;
    }
    throw error;
  }
}

window.runSceneInitStream = runSceneInitStream;
window.isSceneInitOpen = isSceneInitOpen;

function renderNewRoomProfiles() {
  const container = $("#new-room-profiles");
  if (!container) return;
  container.replaceChildren();
  for (const profile of state.profiles) {
    const label = document.createElement("label");
    label.className = "profile-picker-item";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = profile.id;
    checkbox.checked = true;
    const avatar = document.createElement("span");
    avatar.className = "mini-avatar";
    avatar.style.background = profile.color;
    avatar.textContent = profile.avatar;
    const text = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = profile.display_name;
    const detail = document.createElement("small");
    detail.textContent = profile.model_name;
    text.append(name, detail);
    label.append(checkbox, avatar, text);
    container.appendChild(label);
  }
}

function isTestAgent(agent) {
  return Boolean(agent?.source_case_id);
}

function inviteableAgents() {
  return (state.agents || []).filter((agent) => !isTestAgent(agent));
}

function renderAgentLibrary() {
  const container = $("#agent-library-list");
  if (!container) return;
  container.replaceChildren();
  $("#agent-library-empty").classList.toggle("hidden", state.agents.length > 0);
  for (const agent of state.agents) {
    const card = document.createElement("div");
    card.className = "agent-library-card";
    const avatar = document.createElement("span");
    avatar.className = "agent-library-avatar";
    avatar.style.background = agent.color;
    avatar.textContent = agent.avatar;
    const info = document.createElement("div");
    info.className = "agent-library-info";
    const name = document.createElement("strong");
    name.textContent = agent.name;
    const identity = document.createElement("span");
    identity.textContent = agent.identity || "尚未填写身份";
    const model = document.createElement("small");
    const origin = isTestAgent(agent)
      ? `测试场景 · ${agent.source_case_title || agent.source_case_id}`
      : `默认模型：${agent.model_profile_name} · ${agent.model_name}`;
    model.textContent = isTestAgent(agent)
      ? `${origin} · ${agent.model_profile_name}`
      : origin;
    info.append(name, identity, model);
    const edit = makeAction("编辑", () => openAgentForm(agent));
    edit.className = "secondary-button small";
    card.append(avatar, info, edit);
    container.appendChild(card);
  }
}

function renderSocialRoomAgents() {
  const container = $("#social-room-agents");
  if (!container) return;
  const agents = inviteableAgents();
  container.replaceChildren();
  $("#social-agent-empty").classList.toggle("hidden", agents.length > 0);
  for (const agent of agents) {
    const label = document.createElement("label");
    label.className = "agent-picker-item";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = agent.id;
    const avatar = document.createElement("span");
    avatar.className = "mini-avatar";
    avatar.style.background = agent.color;
    avatar.textContent = agent.avatar;
    const copy = document.createElement("span");
    copy.className = "agent-picker-copy";
    const name = document.createElement("strong");
    name.textContent = agent.name;
    const detail = document.createElement("small");
    detail.textContent = `${agent.identity || "未填写身份"} · ${agent.model_profile_name}`;
    copy.append(name, detail);
    label.append(checkbox, avatar, copy);
    container.appendChild(label);
  }
}

function setTraitValue(id, value) {
  $(`#agent-${id}`).value = String(value ?? 50);
  $(`#agent-${id}-output`).textContent = String(value ?? 50);
}

function openAgentForm(agent = null) {
  if (!state.profiles.length) {
    toast("请先在群聊设置中创建一个 AI 模型连接。", "error");
    return;
  }
  $("#agent-id").value = agent?.id || "";
  $("#agent-generator-idea").value = "";
  $("#agent-generator-control").value = "";
  $("#agent-modal-title").textContent = agent
    ? (isTestAgent(agent) ? `编辑角色 · 测试场景「${agent.source_case_title || agent.source_case_id}」` : "编辑角色")
    : "创建角色";
  $("#agent-submit-button").textContent = agent ? "保存角色" : "创建角色";
  const select = $("#agent-profile");
  select.replaceChildren();
  for (const profile of state.profiles) {
    const option = document.createElement("option");
    option.value = profile.id;
    option.textContent = profileLabel(profile);
    select.appendChild(option);
  }
  $("#agent-name").value = agent?.name || "";
  select.value = agent?.default_profile_id || state.profiles[0].id;
  $("#agent-avatar").value = agent?.avatar || "角";
  $("#agent-color").value = agent?.color || "#2b7fff";
  $("#agent-identity").value = agent?.identity || "";
  $("#agent-background").value = agent?.background || "";
  $("#agent-expertise").value = agent?.expertise || "";
  $("#agent-goals").value = agent?.goals || "";
  $("#agent-values").value = agent?.values_text || "";
  $("#agent-limitations").value = agent?.limitations || "";
  $("#agent-communication-style").value = agent?.communication_style || "";
  const traits = agent?.traits || {};
  setTraitValue("openness", traits.openness);
  setTraitValue("initiative", traits.initiative);
  setTraitValue("cooperation", traits.cooperation);
  setTraitValue("conflict", traits.conflict_sensitivity);
  openModal("agent-modal");
  window.setTimeout(() => $("#agent-name").focus(), 50);
}

async function generateAgentDraft() {
  const idea = $("#agent-generator-idea").value.trim();
  if (!idea) {
    toast("请先写一句角色设想。", "error");
    return;
  }
  const section = document.querySelector(".agent-generator");
  const button = $("#generate-agent-button");
  section.classList.add("loading");
  button.textContent = "Qwen 正在构思…";
  try {
    const draft = await fetchJSON("/api/agents/generate", {
      method: "POST",
      body: JSON.stringify({
        idea,
        generation_control: $("#agent-generator-control").value.trim(),
      }),
    });
    $("#agent-name").value = draft.name;
    $("#agent-avatar").value = draft.avatar;
    $("#agent-color").value = draft.color;
    $("#agent-identity").value = draft.identity;
    $("#agent-background").value = draft.background;
    $("#agent-expertise").value = draft.expertise;
    $("#agent-goals").value = draft.goals;
    $("#agent-values").value = draft.values_text;
    $("#agent-limitations").value = draft.limitations;
    $("#agent-communication-style").value = draft.communication_style;
    setTraitValue("openness", draft.traits.openness);
    setTraitValue("initiative", draft.traits.initiative);
    setTraitValue("cooperation", draft.traits.cooperation);
    setTraitValue("conflict", draft.traits.conflict_sensitivity);
    toast("角色草稿已填入表单。检查和修改后再保存。")
  } catch (error) {
    toast(error.message, "error");
  } finally {
    section.classList.remove("loading");
    button.textContent = "✦ 生成角色草稿";
  }
}

async function saveAgent() {
  const agentId = $("#agent-id").value;
  const payload = {
    name: $("#agent-name").value.trim(),
    default_profile_id: $("#agent-profile").value,
    identity: $("#agent-identity").value.trim(),
    background: $("#agent-background").value.trim(),
    expertise: $("#agent-expertise").value.trim(),
    goals: $("#agent-goals").value.trim(),
    values_text: $("#agent-values").value.trim(),
    limitations: $("#agent-limitations").value.trim(),
    communication_style: $("#agent-communication-style").value.trim(),
    traits: {
      openness: Number($("#agent-openness").value),
      initiative: Number($("#agent-initiative").value),
      cooperation: Number($("#agent-cooperation").value),
      conflict_sensitivity: Number($("#agent-conflict").value),
    },
    avatar: $("#agent-avatar").value.trim() || "角",
    color: $("#agent-color").value,
  };
  try {
    await fetchJSON(agentId ? `/api/agents/${agentId}` : "/api/agents", {
      method: agentId ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    closeModal("agent-modal");
    await loadAgents();
    openModal("agent-library-modal");
    toast(agentId ? "角色已保存；既有场景中的角色快照不受影响。" : "角色已创建。邀请进入场景后会生成独立快照。");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function createSocialRoom() {
  const agentIds = [...document.querySelectorAll("#social-room-agents input:checked")].map((input) => input.value);
  if (!agentIds.length) {
    toast("请至少邀请一位角色。", "error");
    return;
  }
  if (isSceneInitOpen()) {
    toast("正在初始化场景，请先取消或等待完成。");
    return;
  }
  const submit = $("#social-room-submit");
  submit.disabled = true;
  try {
    const room = await runSceneInitStream("/api/social-rooms/stream", {
      title: "正在初始化场景",
      cancelMessage: "已取消，未进入该场景。",
      body: {
        name: $("#social-room-name").value.trim(),
        topic: $("#social-room-topic").value.trim(),
        style: $("#social-room-style").value.trim(),
        user_mode: $("#social-user-mode").value,
        activity_level: Number($("#social-activity-level").value),
        agent_template_ids: agentIds,
      },
    });
    if (!room) return;
    closeModal("social-room-modal");
    $("#social-room-topic").value = "";
    await loadRooms(room.id);
    toast("社会模拟场景已创建。可手动指定角色，也可启动混合 Director。");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function expandSocialScene() {
  const idea = $("#social-room-topic").value.trim();
  if (!idea) {
    toast("请先写一句大致的场景设想。", "error");
    $("#social-room-topic").focus();
    return;
  }
  const agentIds = [...document.querySelectorAll("#social-room-agents input:checked")].map((input) => input.value);
  const panel = document.querySelector(".scene-generator");
  const button = $("#expand-scene-button");
  panel.classList.add("loading");
  button.disabled = true;
  button.textContent = "千问正在扩写…";
  try {
    const result = await fetchJSON("/api/social-scenes/expand", {
      method: "POST",
      body: JSON.stringify({
        idea,
        generation_control: $("#scene-generation-control").value.trim(),
        agent_template_ids: agentIds,
      }),
    });
    $("#social-room-topic").value = result.scene;
    toast("场景草稿已扩写。你可以继续修改后再创建。")
  } catch (error) {
    toast(error.message, "error");
  } finally {
    panel.classList.remove("loading");
    button.disabled = false;
    button.textContent = "✦ AI 扩写场景";
  }
}

function renderProfileList() {
  const container = $("#profile-list");
  container.replaceChildren();
  const social = isLiveScene();
  const attachedIds = new Set(
    (state.currentRoom?.participants || []).map((participant) => participant.profile_id)
  );
  for (const profile of state.profiles) {
    const card = document.createElement("div");
    card.className = "profile-row";
    const avatar = document.createElement("span");
    avatar.className = "profile-avatar";
    avatar.style.background = profile.color;
    avatar.textContent = profile.avatar;
    const info = document.createElement("div");
    info.className = "profile-info";
    const title = document.createElement("strong");
    title.textContent = profile.display_name;
    const detail = document.createElement("span");
    const host = profileHost(profile);
    detail.textContent = `${profile.model_name}${host ? ` · ${host}` : ""} · ${profile.api_key_configured ? "密钥已配置" : "未配置密钥"}`;
    info.append(title, detail);
    const actions = document.createElement("div");
    actions.className = "profile-actions";
    const edit = makeAction("编辑", () => openAIForm(profile));
    edit.className = "secondary-button small";
    actions.appendChild(edit);
    if (!social && !attachedIds.has(profile.id)) {
      const attach = makeAction("加入群聊", () => attachProfile(profile.id));
      attach.className = "secondary-button small";
      actions.appendChild(attach);
    } else if (!social) {
      const badge = document.createElement("span");
      badge.className = "attached-badge";
      badge.textContent = "已加入";
      actions.appendChild(badge);
    }
    card.append(avatar, info, actions);
    container.appendChild(card);
  }
}

const providerPresets = {
  custom: { base_url: "", provider: "openai-compatible" },
  openai: { base_url: "https://api.openai.com/v1", provider: "openai" },
  xai: { base_url: "https://api.x.ai/v1", provider: "xai" },
  deepseek: { base_url: "https://api.deepseek.com", provider: "deepseek" },
  qwen: { base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", provider: "qwen" },
  openrouter: { base_url: "https://openrouter.ai/api/v1", provider: "openrouter" },
  ollama: { base_url: "http://127.0.0.1:11434/v1", provider: "ollama" },
};

function openAIForm(profile = null) {
  $("#ai-profile-id").value = profile?.id || "";
  $("#ai-modal-title").textContent = profile ? "编辑 AI" : "创建 AI";
  $("#ai-submit-button").textContent = profile ? "保存 AI" : "创建 AI";
  $("#ai-name").value = profile?.display_name || "";
  $("#ai-provider").value = profile?.provider in providerPresets ? profile.provider : "custom";
  $("#ai-base-url").value = profile?.base_url || "";
  $("#ai-model-name").value = profile?.model_name || "";
  $("#ai-api-key").value = "";
  $("#ai-avatar").value = profile?.avatar || "AI";
  $("#ai-color").value = profile?.color || "#2b7fff";
  $("#ai-temperature").value = profile?.temperature ?? 0.7;
  $("#ai-max-tokens").value = profile?.max_output_tokens || 700;
  $("#ai-persona").value = profile?.persona || "保持独立判断，清楚表达观点。";
  $("#ai-key-status").textContent = profile?.api_key_configured
    ? "密钥已配置。留空表示保留现有密钥，填写则替换。"
    : "尚未配置密钥；本地 API 可以留空。";
  $("#attach-ai-row").classList.toggle("hidden", Boolean(profile));
  $("#ai-attach-current").checked = true;
  openModal("ai-modal");
  window.setTimeout(() => $("#ai-name").focus(), 50);
}

async function saveAIProfile() {
  const profileId = $("#ai-profile-id").value;
  const presetKey = $("#ai-provider").value;
  const preset = providerPresets[presetKey] || providerPresets.custom;
  const rawKey = $("#ai-api-key").value.trim();
  const payload = {
    display_name: $("#ai-name").value.trim(),
    provider: preset.provider,
    model_name: $("#ai-model-name").value.trim(),
    base_url: $("#ai-base-url").value.trim(),
    api_key: profileId && !rawKey ? null : rawKey,
    avatar: $("#ai-avatar").value.trim() || "AI",
    color: $("#ai-color").value,
    persona: $("#ai-persona").value.trim(),
    temperature: Number($("#ai-temperature").value),
    max_output_tokens: Number($("#ai-max-tokens").value),
  };
  try {
    const profile = await fetchJSON(profileId ? `/api/profiles/${profileId}` : "/api/profiles", {
      method: profileId ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    if (!profileId && $("#ai-attach-current").checked && state.currentRoom) {
      await fetchJSON(`/api/rooms/${state.currentRoom.id}/participants`, {
        method: "POST",
        body: JSON.stringify({ profile_id: profile.id }),
      });
    }
    closeModal("ai-modal");
    await loadProfiles();
    if (state.currentRoom) {
      state.currentRoom = await fetchJSON(`/api/rooms/${state.currentRoom.id}`);
      renderCurrentRoom();
      openSettings();
    }
    toast(profileId ? "AI 配置已保存。" : "AI 已创建。")
  } catch (error) {
    toast(error.message, "error");
  }
}

async function attachProfile(profileId) {
  try {
    await fetchJSON(`/api/rooms/${state.currentRoom.id}/participants`, {
      method: "POST",
      body: JSON.stringify({ profile_id: profileId }),
    });
    state.currentRoom = await fetchJSON(`/api/rooms/${state.currentRoom.id}`);
    renderCurrentRoom();
    openSettings();
    toast("AI 已加入当前群聊。")
  } catch (error) {
    toast(error.message, "error");
  }
}

async function openSettings() {
  if (!state.currentRoom) return;
  try {
    state.profiles = await fetchJSON("/api/profiles");
  } catch (_) {}
  const room = state.currentRoom;
  const social = isLiveScene(room);
  $("#settings-modal-title").textContent = social ? "场景设置" : "群聊设置";
  $("#settings-name-label").textContent = social ? "场景名称" : "群聊名称";
  $("#settings-topic-label").textContent = social ? "现实场景" : "当前议题";
  $("#settings-style-label").textContent = social ? "现场气氛" : "讨论气氛";
  $("#settings-participants-title").textContent = social ? "在场角色" : "当前群聊参与者";
  $("#settings-participants-hint").textContent = social
    ? "角色卡快照不变，可更换这个角色发言时使用的模型"
    : "名称、人格和模型可按群聊单独调整";
  $("#settings-mode-row").classList.toggle("hidden", social);
  $("#settings-disagreement-row").classList.toggle("hidden", social);
  $("#settings-name").value = room.name;
  $("#settings-topic").value = room.topic;
  $("#settings-style").value = room.style;
  $("#settings-mode").value = room.conversation_mode || "centered";
  $("#settings-disagreement").value = String(room.disagreement_level);
  const container = $("#participant-settings");
  container.replaceChildren();
  for (const participant of room.participants) {
    const card = document.createElement("div");
    card.className = "participant-card";
    card.dataset.participantId = participant.id;

    const header = document.createElement("div");
    header.className = "participant-card-header";
    const avatar = document.createElement("span");
    avatar.className = "mini-avatar";
    avatar.style.background = participant.color;
    avatar.textContent = participant.avatar;
    const title = document.createElement("strong");
    title.textContent = participant.display_name;
    header.append(avatar, title);
    const snapshotIdentity = participant.role_snapshot?.identity;
    if (social && snapshotIdentity) {
      const identity = document.createElement("small");
      identity.className = "participant-identity";
      identity.textContent = snapshotIdentity;
      header.appendChild(identity);
    }
    if (!state.profiles.length) {
      const model = document.createElement("small");
      model.textContent = `模型：${participant.model_name || participant.model_alias || "未配置"}`;
      header.appendChild(model);
    }

    const fields = document.createElement("div");
    fields.className = "participant-fields";
    if (state.profiles.length) {
      const modelLabel = document.createElement("label");
      modelLabel.className = "participant-model-row";
      modelLabel.textContent = "发言模型";
      const select = document.createElement("select");
      select.className = "participant-profile";
      const known = new Set(state.profiles.map((profile) => profile.id));
      if (participant.profile_id && !known.has(participant.profile_id)) {
        const missing = document.createElement("option");
        missing.value = participant.profile_id;
        missing.textContent = `${participant.model_name || participant.model_alias || "当前模型"}（已不可用）`;
        select.appendChild(missing);
      }
      for (const profile of state.profiles) {
        const option = document.createElement("option");
        option.value = profile.id;
        option.textContent = profileLabel(profile, { keyNote: true });
        select.appendChild(option);
      }
      if (participant.profile_id) select.value = participant.profile_id;
      modelLabel.appendChild(select);
      fields.appendChild(modelLabel);
    }
    const nameLabel = document.createElement("label");
    nameLabel.textContent = social ? "场景内称呼" : "群内名称";
    const nameInput = document.createElement("input");
    nameInput.className = "participant-name";
    nameInput.maxLength = 40;
    nameInput.value = participant.display_name;
    nameLabel.appendChild(nameInput);
    const personaLabel = document.createElement("label");
    personaLabel.textContent = "思考倾向与人格";
    const personaInput = document.createElement("textarea");
    personaInput.className = "participant-persona";
    personaInput.maxLength = 4000;
    personaInput.value = participant.persona;
    personaLabel.appendChild(personaInput);
    fields.append(nameLabel, personaLabel);
    card.append(header, fields);
    container.appendChild(card);
  }
  renderProfileList();
  openModal("settings-modal");
}

async function saveSettings() {
  const participants = [...document.querySelectorAll(".participant-card")].map((card) => {
    const payload = {
      id: card.dataset.participantId,
      display_name: card.querySelector(".participant-name").value.trim(),
      persona: card.querySelector(".participant-persona").value.trim(),
      enabled: true,
    };
    const profileSelect = card.querySelector(".participant-profile");
    if (profileSelect?.value) payload.profile_id = profileSelect.value;
    return payload;
  });
  try {
    const room = await fetchJSON(`/api/rooms/${state.currentRoom.id}`, {
      method: "PUT",
      body: JSON.stringify({
        name: $("#settings-name").value.trim(),
        topic: $("#settings-topic").value.trim(),
        style: $("#settings-style").value.trim(),
        conversation_mode: $("#settings-mode").value,
        disagreement_level: Number($("#settings-disagreement").value),
        participants,
      }),
    });
    room.messages = state.currentRoom.messages;
    state.currentRoom = room;
    closeModal("settings-modal");
    renderCurrentRoom();
    await refreshRoomListOnly();
    toast(isLiveScene(state.currentRoom) ? "场景设置已保存。" : "群聊设置已保存。")
  } catch (error) {
    toast(error.message, "error");
  }
}

async function createRoom() {
  const profileIds = [...document.querySelectorAll("#new-room-profiles input:checked")]
    .map((input) => input.value);
  if (!profileIds.length) {
    toast("请至少选择一个 AI 加入群聊。", "error");
    return;
  }
  try {
    const room = await fetchJSON("/api/rooms", {
      method: "POST",
      body: JSON.stringify({
        name: $("#new-room-name").value.trim(),
        topic: $("#new-room-topic").value.trim(),
        style: $("#new-room-style").value.trim(),
        conversation_mode: $("#new-room-mode").value,
        disagreement_level: Number($("#new-room-disagreement").value),
        profile_ids: profileIds,
      }),
    });
    closeModal("room-modal");
    $("#new-room-topic").value = "";
    await loadRooms(room.id);
    toast("新群聊已经开场。")
  } catch (error) {
    toast(error.message, "error");
  }
}

function openMobileSidebar() {
  $("#sidebar").classList.add("open");
  $("#mobile-scrim").classList.remove("hidden");
}

function closeMobileSidebar() {
  $("#sidebar").classList.remove("open");
  $("#mobile-scrim").classList.add("hidden");
}

function bindEvents() {
  $("#new-room-button").addEventListener("click", () => {
    renderNewRoomProfiles();
    openModal("room-modal");
  });
  $("#new-social-room-button").addEventListener("click", async () => {
    await loadAgents();
    openModal("social-room-modal");
  });
  $("#expand-scene-button").addEventListener("click", expandSocialScene);
  $("#advanced-scene-button").addEventListener("click", () => openModal("advanced-scene-modal"));
  $("#agent-library-button").addEventListener("click", async () => {
    await loadAgents();
    openModal("agent-library-modal");
  });
  $("#new-agent-template-button").addEventListener("click", () => openAgentForm());
  $("#generate-agent-button").addEventListener("click", generateAgentDraft);
  $("#director-toggle").addEventListener("click", toggleDirector);
  $("#scene-init-cancel").addEventListener("click", cancelSceneInit);
  $("#room-activity").addEventListener("input", (event) => {
    $("#room-activity-output").textContent = activityLabels[Number(event.target.value)];
  });
  $("#room-activity").addEventListener("change", async (event) => {
    const level = Number(event.target.value);
    try {
      await fetchJSON(`/api/social-rooms/${state.currentRoom.id}/activity`, {
        method: "PUT",
        body: JSON.stringify({ activity_level: level }),
      });
      state.currentRoom.activity_level = level;
      if (state.directorRunning) scheduleDirectorTurn();
      toast(`交谈活跃度已调整为“${activityLabels[level]}”。`);
    } catch (error) {
      toast(error.message, "error");
      renderDirectorControls();
    }
  });
  $("#settings-button").addEventListener("click", openSettings);
  $("#new-ai-button").addEventListener("click", () => openAIForm());
  $("#cancel-reply").addEventListener("click", clearReply);
  $("#stop-button").addEventListener("click", () => state.abortController?.abort());
  $("#mobile-menu-button").addEventListener("click", openMobileSidebar);
  $("#mobile-scrim").addEventListener("click", closeMobileSidebar);

  document.querySelectorAll("[data-close-modal]").forEach((button) => {
    button.addEventListener("click", () => closeModal(button.dataset.closeModal));
  });
  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("mousedown", (event) => {
      if (event.target === backdrop && !backdrop.classList.contains("locked")) closeModal(backdrop.id);
    });
  });

  $("#style-chips").addEventListener("click", (event) => {
    const chip = event.target.closest(".style-chip");
    if (!chip) return;
    state.selectedStyle = chip.dataset.style;
    document.querySelectorAll(".style-chip").forEach((item) => item.classList.toggle("active", item === chip));
  });

  $("#composer-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submitModeratorMessage();
  });
  $("#room-form").addEventListener("submit", (event) => {
    event.preventDefault();
    createRoom();
  });
  $("#settings-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveSettings();
  });
  $("#ai-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveAIProfile();
  });
  $("#agent-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveAgent();
  });
  $("#social-room-form").addEventListener("submit", (event) => {
    event.preventDefault();
    createSocialRoom();
  });
  for (const id of ["openness", "initiative", "cooperation", "conflict"]) {
    $(`#agent-${id}`).addEventListener("input", (event) => {
      $(`#agent-${id}-output`).textContent = event.target.value;
    });
  }
  $("#ai-provider").addEventListener("change", (event) => {
    const preset = providerPresets[event.target.value];
    if (preset?.base_url) $("#ai-base-url").value = preset.base_url;
  });

  const input = $("#message-input");
  input.addEventListener("input", () => {
    autoResizeInput();
    updateMentionMenu();
  });
  input.addEventListener("keydown", (event) => {
    if (!$("#mention-menu").classList.contains("hidden")) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const direction = event.key === "ArrowDown" ? 1 : -1;
        state.mentionIndex = (state.mentionIndex + direction + state.mentionMatches.length) % state.mentionMatches.length;
        renderMentionMenu();
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        insertMention(state.mentionMatches[state.mentionIndex]);
        return;
      }
      if (event.key === "Escape") {
        closeMentionMenu();
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitModeratorMessage();
    }
  });
  window.addEventListener("resize", () => {
    positionMentionMenu();
    resetHorizontalLayout();
  });
}

async function init() {
  try {
    bindEvents();
    await loadProfiles();
    await loadAgents();
    await loadRooms();
  } catch (error) {
    toast(`平台初始化失败：${error.message}`, "error");
    const welcome = $("#welcome-card");
    if (welcome) {
      welcome.classList.remove("hidden");
      $("#welcome-title").textContent = "页面没有完成初始化";
      $("#welcome-description").textContent = `请强制刷新页面；如果仍然出现，请保留此信息：${error.message}`;
    }
  }
}

document.addEventListener("DOMContentLoaded", init);
