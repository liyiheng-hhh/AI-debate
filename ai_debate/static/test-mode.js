const testState = {
  active: false,
  catalog: [],
  runs: [],
  previousRoomId: null,
};

function isTestRoom(room = state.currentRoom) {
  return room?.room_type === "test";
}

function formatSavedTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function renderTestList(container, items, { activeId, emptyText, onClick, title, preview }) {
  container.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "test-empty";
    empty.textContent = emptyText;
    container.appendChild(empty);
    return;
  }
  for (const item of items) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `room-item ${(item.id || item.case_id) === activeId ? "active" : ""}`;
    const name = document.createElement("strong");
    name.textContent = title(item);
    const extra = document.createElement("span");
    extra.textContent = preview(item);
    button.append(name, extra);
    button.addEventListener("click", () => onClick(item));
    container.appendChild(button);
  }
}

function renderTestSidebar() {
  const currentId = state.currentRoom?.id;
  renderTestList($("#test-catalog-list"), testState.catalog, {
    activeId: state.currentRoom?.case_id,
    emptyText: "还没有测试场景。",
    title: (item) => item.title,
    preview: (item) => item.goal,
    onClick: startTestScene,
  });
  const saved = testState.runs.filter((item) => item.saved);
  const drafts = testState.runs.filter((item) => !item.saved);
  renderTestList($("#test-saved-list"), saved, {
    activeId: currentId,
    emptyText: "跑完后点右上角“保存记录”。",
    title: (item) => item.name.replace(/^测试 · /, ""),
    preview: (item) => formatSavedTime(item.updated_at) || truncate(item.last_message || item.topic),
    onClick: (item) => openTestRun(item.id),
  });
  renderTestList($("#test-draft-list"), drafts, {
    activeId: currentId,
    emptyText: "当前没有未保存的测试会话。",
    title: (item) => item.name.replace(/^测试 · /, ""),
    preview: (item) => truncate(item.last_message || "还没有发言"),
    onClick: (item) => openTestRun(item.id),
  });
}

function fillBriefing(title, goal, observations) {
  const card = $("#test-briefing");
  card.classList.remove("hidden");
  $("#test-briefing-title").textContent = title;
  $("#test-briefing-goal").textContent = goal;
  const list = $("#test-briefing-observations");
  list.replaceChildren();
  for (const item of observations || []) {
    const row = document.createElement("li");
    row.textContent = item;
    list.appendChild(row);
  }
}

function renderTestIdle() {
  $("#room-title").textContent = "测试模式";
  const topicText = "从左侧选择一个场景。对话从零开始，使用当前配置的真模型。";
  $("#room-topic").textContent = topicText;
  $("#room-topic").title = topicText;
  document.querySelector(".mode-badge").textContent = "测试模式";
  $("#welcome-card").classList.add("hidden");
  $("#message-list").replaceChildren();
  $("#speaker-buttons").replaceChildren();
  $("#director-row").classList.add("hidden");
  $("#export-button").href = "#";
  $("#save-test-run").classList.add("hidden");
  document.querySelector(".composer-panel").classList.add("hidden");
  fillBriefing(
    "选择一个测试场景",
    "进入后没有预设台词。你可以自己开口，也可以启动混合 Director，和普通社会场景同一套真模型。",
    ["观察自然性、信息差、冲突和沉默是否合理", "跑完后可把聊天记录保存到左侧"],
  );
}

window.renderTestChrome = function renderTestChrome(room) {
  const saveButton = $("#save-test-run");
  if (!testState.active) {
    $("#test-briefing").classList.add("hidden");
    saveButton.classList.add("hidden");
    return;
  }
  if (!room || room.room_type !== "test") {
    saveButton.classList.add("hidden");
    if (!room) renderTestIdle();
    return;
  }
  document.querySelector(".composer-panel").classList.remove("hidden");
  const empty = !room.messages?.length;
  saveButton.classList.toggle("hidden", empty);
  saveButton.disabled = Boolean(room.saved);
  saveButton.textContent = room.saved ? "已保存" : "保存记录";
  if (empty) {
    const briefing = room.test_case || testState.catalog.find((item) => item.case_id === room.case_id);
    fillBriefing(
      briefing?.title || room.name,
      briefing?.goal || "对话从零开始。",
      briefing?.observations || [],
    );
  } else {
    $("#test-briefing").classList.add("hidden");
  }
  renderTestSidebar();
};

async function refreshTestRuns() {
  testState.runs = await fetchJSON("/api/test-runs");
  renderTestSidebar();
}

async function enterTestMode() {
  if (state.generating) {
    toast("请先停止当前发言，再进入测试模式。", "error");
    return;
  }
  stopDirector(false);
  testState.active = true;
  testState.previousRoomId = state.currentRoom?.id || null;
  document.body.classList.add("test-mode");
  $("#main-sidebar-body").classList.add("hidden");
  $("#main-sidebar-label").classList.add("hidden");
  $("#room-list").classList.add("hidden");
  $("#test-sidebar-body").classList.remove("hidden");
  try {
    testState.catalog = await fetchJSON("/api/test-scenes");
    await refreshTestRuns();
    state.currentRoom = null;
    renderTestIdle();
    renderTestSidebar();
    closeMobileSidebar();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function exitTestMode() {
  if (state.generating) {
    toast("请先停止当前发言，再返回群聊。", "error");
    return;
  }
  stopDirector(false);
  testState.active = false;
  document.body.classList.remove("test-mode");
  $("#main-sidebar-body").classList.remove("hidden");
  $("#main-sidebar-label").classList.remove("hidden");
  $("#room-list").classList.remove("hidden");
  $("#test-sidebar-body").classList.add("hidden");
  $("#test-briefing").classList.add("hidden");
  $("#save-test-run").classList.add("hidden");
  document.querySelector(".composer-panel").classList.remove("hidden");
  const preferred = testState.previousRoomId;
  testState.previousRoomId = null;
  await loadRooms(preferred);
  closeMobileSidebar();
}

async function startTestScene(item) {
  if (state.generating) {
    toast("请先停止当前发言。", "error");
    return;
  }
  if (window.isSceneInitOpen?.()) {
    toast("正在初始化场景，请先取消或等待完成。");
    return;
  }
  try {
    stopDirector(false);
    const room = await window.runSceneInitStream(`/api/test-scenes/${item.case_id}/runs/stream`, {
      title: "正在初始化测试场景",
      cancelMessage: "已取消，未进入该测试场景。",
    });
    if (!room) return;
    state.currentRoom = room;
    clearReply();
    renderCurrentRoom();
    await refreshTestRuns();
    toast(`已进入「${item.title}」，对话从零开始。`);
    closeMobileSidebar();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function openTestRun(roomId) {
  if (state.generating) {
    toast("请先停止当前发言。", "error");
    return;
  }
  try {
    stopDirector(false);
    state.currentRoom = await fetchJSON(`/api/rooms/${roomId}`);
    clearReply();
    renderCurrentRoom();
    renderTestSidebar();
    closeMobileSidebar();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function saveCurrentTestRun() {
  if (!isTestRoom()) return;
  try {
    const room = await fetchJSON(`/api/test-runs/${state.currentRoom.id}/save`, { method: "POST" });
    room.messages = state.currentRoom.messages;
    state.currentRoom = room;
    renderCurrentRoom();
    await refreshTestRuns();
    toast("聊天记录已保存。也可继续用右上角导出 Markdown。");
  } catch (error) {
    toast(error.message, "error");
  }
}

function bindTestMode() {
  $("#test-mode-button").addEventListener("click", enterTestMode);
  $("#exit-test-mode").addEventListener("click", exitTestMode);
  $("#save-test-run").addEventListener("click", saveCurrentTestRun);
}

document.addEventListener("DOMContentLoaded", bindTestMode);
