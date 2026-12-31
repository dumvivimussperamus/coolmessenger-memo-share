// 할 일 화면. 공통 함수(api, showToast, escapeHtml 등)는 app.js에 있다.
const PAGE_SIZE = 30;
const taskState = { items: [], shown: {}, open: new Set(), picked: new Set(), undo: 0, bulk: null };

const SECTIONS = [
  { id: "confirm", title: "완료 확인 필요", note: "보낸 답이 있지만 끝난 일인지 분명하지 않습니다. 내가 보낸 답을 보고 눌러 주세요." },
  { id: "open", title: "미완료", note: "관련된 답을 찾지 못했습니다. 메신저 밖에서 끝낸 일도 여기에 나옵니다." },
  { id: "undated", title: "날짜 없음", note: "기한이 적혀 있지 않은 부탁과 질문 중 아직 끝나지 않은 것입니다." },
  { id: "done", title: "완료", note: "답을 보냈거나 직접 완료로 표시한 일입니다." },
];

function todayText() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date());
}

function sectionOf(task) {
  if (task.status !== "open") return task.status;
  return task.dates.length ? "open" : "undated";
}

function lastDate(task) {
  return task.dates.map((entry) => entry.date).sort().at(-1) || "";
}

function nextDate(task) {
  const today = todayText();
  return task.dates.map((entry) => entry.date).filter((date) => date >= today).sort()[0] || lastDate(task);
}

function matchesTaskSearch(task) {
  const query = refs.searchInput.value.trim().toLocaleLowerCase("ko");
  if (!query) return true;
  return [task.title, task.text, task.person, task.reply?.text, ...(task.reply?.files || [])]
    .join(" ").toLocaleLowerCase("ko").includes(query);
}

function dueLabel(task) {
  if (!task.dates.length) return "<span>날짜 없음</span>";
  const date = nextDate(task);
  const time = task.dates.find((entry) => entry.date === date && entry.time)?.time || "";
  const late = date < todayText() && task.status !== "done";
  const more = task.dates.length > 1 ? ` 외 ${task.dates.length - 1}개` : "";
  return `<span class="${late ? "late" : "due"}">${escapeHtml(formatDate(date))} ${escapeHtml(time)}${more}${late ? " (지남)" : ""}</span>`;
}

function fileLine(files) {
  return files.length ? `<p class="task-files">첨부: ${escapeHtml(files.join(", "))}</p>` : "";
}

function shortDate(value) {
  return String(value || "").slice(5, 16).replace("/", ".");
}

function actionButtons(task) {
  const button = (status, label, style) =>
    `<button class="icon-text-button ${style}" type="button" data-mark="${status}">${label}</button>`;
  const buttons = [];
  if (task.sent) buttons.push("<small>Google 할 일에 있음</small>");
  else if (task.status !== "done") buttons.push(`<label class="task-pick"><input type="checkbox" ${taskState.picked.has(task.source_key) ? "checked" : ""}> 보낼 일로 선택</label>`);
  if (task.status !== "done") buttons.push(button("done", "완료", task.status === "confirm" ? "primary" : "secondary"));
  if (task.status !== "open") buttons.push(button("open", "아직", "secondary"));
  if (task.manual) buttons.push(button("auto", "되돌리기", "ghost"), "<small>직접 표시함</small>");
  return buttons.join("");
}

function taskRow(task) {
  const row = document.createElement("article");
  const expanded = taskState.open.has(task.source_key);
  row.className = `task-row${task.reply ? "" : " no-reply"}`;
  row.dataset.key = task.source_key;
  row.innerHTML = `
    <div>
      <p class="task-meta">${dueLabel(task)}<span>${escapeHtml(task.person)}</span><span>받음 ${escapeHtml(shortDate(task.message_date))}</span></p>
      <strong>${escapeHtml(task.title)}</strong>
      ${expanded ? `<p class="task-text">${escapeHtml(task.text)}</p>${fileLine(task.files)}` : ""}
      <button class="expand-toggle" type="button" aria-expanded="${expanded}">${expanded ? "접기" : "쪽지 전체 보기"}</button>
    </div>
    ${task.reply ? `<div class="task-reply">
      <p class="task-meta"><span>내가 보낸 답 ${escapeHtml(shortDate(task.reply.date))}</span></p>
      <p class="task-text">${escapeHtml(task.reply.text || "(글 없이 보냄)")}</p>${fileLine(task.reply.files)}
    </div>` : ""}
    <div class="task-actions">${actionButtons(task)}</div>`;
  row.querySelector(".expand-toggle").addEventListener("click", () => {
    expanded ? taskState.open.delete(task.source_key) : taskState.open.add(task.source_key);
    renderTasks();
  });
  row.querySelector(".task-pick input")?.addEventListener("change", (event) => {
    event.target.checked ? taskState.picked.add(task.source_key) : taskState.picked.delete(task.source_key);
    renderSendBar();
  });
  row.querySelectorAll("[data-mark]").forEach((button) => {
    button.addEventListener("click", () => markTask(task, button.dataset.mark));
  });
  return row;
}

function sortTasks(id, tasks) {
  if (id !== "open") return tasks.sort((a, b) => messageTimestamp(b) - messageTimestamp(a));
  const today = todayText();
  // 다가오는 기한이 가까운 순, 그 뒤에 지난 기한이 최근인 순
  return tasks.sort((a, b) => {
    const [left, right] = [nextDate(a), nextDate(b)];
    const [leftLate, rightLate] = [left < today, right < today];
    if (leftLate !== rightLate) return leftLate ? 1 : -1;
    return (leftLate ? right.localeCompare(left) : left.localeCompare(right)) || messageTimestamp(b) - messageTimestamp(a);
  });
}

function renderTasks() {
  const container = $("taskSections");
  const matched = taskState.items.filter(matchesTaskSearch);
  const today = todayText();
  container.innerHTML = "";
  for (const section of SECTIONS) {
    const all = sortTasks(section.id, matched.filter((task) => sectionOf(task) === section.id));
    const hideLate = section.id === "open" && refs.hidePast.checked;
    const tasks = hideLate ? all.filter((task) => lastDate(task) >= today) : all;
    const late = all.length - tasks.length;
    const limit = taskState.shown[section.id] || PAGE_SIZE;
    const element = document.createElement("section");
    element.className = "task-section";
    element.dataset.section = section.id;
    element.innerHTML = `<h2>${section.title} <span>${tasks.length}</span></h2><p>${section.note}${
      late ? ` 기한이 지난 ${late}건은 숨겼습니다.` : ""}</p>`;
    const visible = tasks.slice(0, limit);
    if (visible.length && section.id !== "done") {
      const actions = document.createElement("div");
      actions.className = "section-actions";
      actions.innerHTML = `<button class="icon-text-button secondary" type="button" data-bulk>보이는 ${visible.length}건 전체 완료</button>`;
      actions.querySelector("button").addEventListener("click", () => openBulk(section, visible, tasks.length - visible.length, late));
      element.appendChild(actions);
    }
    if (tasks.length) {
      const list = document.createElement("div");
      list.className = "task-list";
      visible.forEach((task) => list.appendChild(taskRow(task)));
      element.appendChild(list);
    } else {
      element.insertAdjacentHTML("beforeend", '<p class="muted">해당하는 쪽지가 없습니다.</p>');
    }
    if (tasks.length > limit) {
      const more = document.createElement("button");
      more.type = "button";
      more.className = "icon-text-button secondary";
      more.textContent = `${Math.min(PAGE_SIZE, tasks.length - limit)}건 더 보기`;
      more.addEventListener("click", () => {
        taskState.shown[section.id] = limit + PAGE_SIZE;
        renderTasks();
      });
      const all = document.createElement("button");
      all.type = "button";
      all.className = "icon-text-button secondary";
      all.textContent = `남은 ${tasks.length - limit}건 모두 펼치기`;
      all.addEventListener("click", () => {
        taskState.shown[section.id] = tasks.length;
        renderTasks();
      });
      const buttons = document.createElement("div");
      buttons.className = "section-actions task-more";
      buttons.append(more, all);
      element.appendChild(buttons);
    }
    container.appendChild(element);
  }
  $("taskTabCount").textContent = taskState.items.filter((task) => task.status !== "done").length;
  $("undoBar").classList.toggle("hidden", !taskState.undo);
  $("undoText").textContent = `전체 완료로 바꾼 ${taskState.undo}건을 되돌릴 수 있습니다.`;
  renderSendBar();
}

// ---- 전체 완료 ----

function openBulk(section, tasks, folded, late) {
  taskState.bulk = tasks.map((task) => task.source_key);
  const kept = [];
  if (folded) kept.push(`아직 펼치지 않은 ${folded}건`);
  if (late) kept.push(`숨긴 기한 지난 ${late}건`);
  if (refs.searchInput.value.trim()) kept.push("검색에서 걸러진 것");
  $("bulkText").textContent = `'${section.title}'에서 지금 보이는 ${tasks.length}건을 완료로 바꿉니다.${
    kept.length ? ` ${kept.join(", ")}은 그대로 둡니다.` : ""} 바꾼 뒤 '전체 되돌리기'로 되돌릴 수 있습니다.`;
  $("bulkConfirmButton").textContent = `${tasks.length}건 완료로 바꾸기`;
  $("bulkDialog").showModal();
}

$("bulkConfirmButton").addEventListener("click", async () => {
  const button = $("bulkConfirmButton");
  button.disabled = true;
  try {
    const { changed } = await api("/api/tasks/mark-many", { method: "POST", body: { source_keys: taskState.bulk } });
    $("bulkDialog").close();
    await loadTasks(false, true);
    showToast(`${changed}건을 완료로 바꿨습니다.`);
  } catch (error) { showToast(error.message, 6000); }
  finally { button.disabled = false; }
});

$("undoButton").addEventListener("click", async () => {
  try {
    const { restored } = await api("/api/tasks/undo-many", { method: "POST", body: {} });
    await loadTasks(false, true);
    showToast(`${restored}건을 되돌렸습니다.`);
  } catch (error) { showToast(error.message, 6000); }
});

async function markTask(task, mark) {
  const status = mark === "auto" ? null : mark;
  try {
    const { undo } = await api("/api/tasks/mark", { method: "POST", body: { source_key: task.source_key, status } });
    taskState.undo = undo;
    task.manual = status !== null;
    task.status = status || task.auto_status;
    if (task.status === "done") taskState.picked.delete(task.source_key);
    renderTasks();
    showToast({ done: "완료로 표시했습니다.", open: "아직 안 한 일로 표시했습니다.", auto: "자동 판정으로 되돌렸습니다." }[mark]);
  } catch (error) {
    showToast(error.message, 6000);
  }
}

async function loadTasks(force = false, keepShown = false) {
  $("tasksLoading").classList.remove("hidden");
  try {
    const data = await api(`/api/tasks?days=${refs.periodSelect.value}&force=${force ? 1 : 0}`);
    taskState.items = data.items;
    taskState.picked = new Set(data.items.filter((task) => !task.sent && taskState.picked.has(task.source_key)).map((task) => task.source_key));
    taskState.undo = data.undo;
    if (!keepShown) taskState.shown = {};
    renderTasks();
  } catch (error) {
    showToast(error.message, 6000);
  } finally {
    $("tasksLoading").classList.add("hidden");
  }
}

function showView(view) {
  const calendar = view === "calendar";
  $("tasksView").classList.toggle("hidden", calendar);
  $("calendarView").classList.toggle("hidden", !calendar);
  $("actionBar").classList.toggle("hidden", !calendar);
  document.querySelectorAll(".calendar-only").forEach((item) => item.classList.toggle("hidden", !calendar));
  document.querySelectorAll(".message-tab").forEach((tab) => {
    const active = tab.dataset.view === view;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  });
  renderSendBar();
  updateDivider();
}

document.querySelectorAll(".message-tab").forEach((tab) => tab.addEventListener("click", () => showView(tab.dataset.view)));
refs.searchInput.addEventListener("input", renderTasks);
refs.hidePast.addEventListener("change", renderTasks);
refs.periodSelect.addEventListener("change", () => loadTasks(false));
$("refreshButton").addEventListener("click", () => loadTasks(true));
