// Google 저장·할 일·알림 화면. 공통 함수는 app.js, 할 일 목록은 tasks.js에 있다.
const syncState = { info: null, preview: null, feature: "" };

const FEATURES = [
  { id: "notes", title: "쪽지 전문 저장", note: "시작 날짜 이후 주고받은 쪽지를 한 건씩 Google 문서로 저장합니다. 올라간 첨부파일은 문서에서 바로 열 수 있고, 직접 고친 문서는 다시 쓰지 않습니다." },
  { id: "files", title: "첨부파일과 공문 저장", note: "받은 파일 폴더에서 첨부파일 시작 날짜 이후의 파일과, 공문 폴더에 새로 넣는 파일을 이름과 상관없이 모두 올립니다." },
  { id: "tasks", title: "완료 여부 맞추기", note: "보낸 할 일의 완료 표시를 이 화면과 Google 할 일에서 똑같이 맞춥니다." },
  { id: "alerts", title: "캘린더 할 일 목록과 미완료 알림", note: "아래에서 고른 시각에 할 일 목록은 소리 없이 넣고, 미완료는 알림을 울립니다. 30일 앞까지 미리 넣어 둡니다." },
];

function sizeText(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  return `${index ? value.toFixed(1) : value}${units[index]}`;
}

function dateText(value) {
  const [year, month, day] = value.split("-").map(Number);
  return `${year}년 ${month}월 ${day}일`;
}

function previewText(feature) {
  const data = syncState.preview;
  const free = data.free === null ? "" : ` 드라이브 남은 공간은 ${sizeText(data.free)}입니다.`;
  const need = feature === "notes" ? data.notes.bytes : data.received.bytes + data.docs.bytes;
  const full = data.free !== null && need > data.free ? " 남은 공간보다 많으니 시작 날짜를 더 늦게 고르거나 공간을 비워 주세요." : "";
  const many = (feature === "notes" ? data.notes.count : data.received.count + data.docs.count) > 500
    ? " 양이 많아 몇 시간 넘게 걸릴 수 있습니다. 최근 것부터 올리고, PC를 끄면 다음에 이어서 합니다." : "";
  return {
    notes: `지금 올라갈 쪽지는 ${data.notes.count}건, 약 ${sizeText(data.notes.bytes)}입니다. 그 전 쪽지 ${data.notes.older.toLocaleString("ko-KR")}건은 올리지 않습니다.${free}${full}${many}`,
    files: `지금 올라갈 파일은 받은 파일 ${data.received.count}개(${sizeText(data.received.bytes)}), 공문 ${data.docs.count}개(${sizeText(data.docs.bytes)})입니다. 내용이 같은 파일은 한 번만 올립니다.${free}${full}${many}`,
    tasks: `완료 여부를 맞출 할 일은 ${data.tasks.count}건입니다.`,
    alerts: `앞으로 30일 동안 할 일 목록과 미완료 알림을 합해 일정 ${data.alerts.count}개를 캘린더에 넣습니다.`,
  }[feature];
}

function renderSync() {
  const info = syncState.info;
  if (!info) return;
  $("syncFeatures").innerHTML = FEATURES.map((feature) => `
    <label class="sync-feature"><input type="checkbox" role="switch" data-feature="${feature.id}" ${info[feature.id] ? "checked" : ""}>
      <span>${feature.title}<small>${feature.id === "notes" ? feature.note.replace("시작 날짜", dateText(info.start_date)) : feature.note}</small></span></label>`).join("");
  document.querySelectorAll("[data-feature]").forEach((input) => input.addEventListener("change", () => switchFeature(input)));
  $("receivedDir").textContent = info.received_dir || "선택하지 않음";
  $("docsDir").textContent = info.docs_dir || "선택하지 않음";
  $("rootName").textContent = info.root_name;
  for (const kind of ["list", "alert"]) {
    const [input, value] = [$(`${kind}Time`), info[`${kind}_time`]];
    $(`${kind}On`).checked = Boolean(value);
    input.disabled = !value;
    if (value && document.activeElement !== input) input.value = value;
  }
  $("weekends").checked = info.weekends;
  if (document.activeElement !== $("startDate")) $("startDate").value = info.start_date;
  if (document.activeElement !== $("filesStartDate")) $("filesStartDate").value = info.files_start_same ? "" : info.files_start_date;
  $("oldestNote").textContent = info.oldest ? `이 PC에 남아 있는 가장 오래된 쪽지는 ${dateText(info.oldest)}입니다.` : "";
  const { running, last, error, counts } = info.state;
  const parts = [];
  if (running) parts.push("동기화하는 중입니다.");
  else if (last) parts.push(`마지막 동기화 ${new Date(last * 1000).toLocaleString("ko-KR")}`);
  if (counts.notes) parts.push(`쪽지 ${counts.notes}건 저장`);
  if (counts.files) parts.push(`파일 ${counts.files}개 저장`);
  if (counts.linked) parts.push(`쪽지 ${counts.linked}건에 첨부 정보 반영`);
  if (counts.edited) parts.push(`직접 고친 문서 ${counts.edited}건은 그대로 둠`);
  if (counts.left) parts.push(`${counts.left.toLocaleString("ko-KR")}건이 남아 이어서 올리는 중`);
  if (counts.waiting) parts.push(`파일 ${counts.waiting}개는 저장이 끝나기를 기다리는 중`);
  if (counts.failed) parts.push(`실패 ${counts.failed}건은 다음에 다시 함`);
  if (error) parts.push(error);
  $("syncState").textContent = parts.join(" · ") || "아직 동기화하지 않았습니다.";
  $("syncState").classList.toggle("is-error", Boolean(error));
  $("syncResetButton").classList.toggle("hidden", !error.includes(`'${info.root_name}' 폴더`));
  $("syncRunButton").disabled = !FEATURES.some((feature) => info[feature.id]);
  const missing = FEATURES.some((feature) => !info[`can_${feature.id}`]) || !state.bootstrap.googleCanListCalendars;
  $("reconnectNote").classList.toggle("hidden", !state.bootstrap.googleConnected || !missing);
  renderSendBar();
}

async function loadSync() {
  syncState.info = await api("/api/sync");
  renderSync();
}

async function loadPreview() {
  syncState.preview = await api("/api/sync/preview");
}

async function switchFeature(input) {
  const feature = input.dataset.feature;
  const on = input.checked;
  input.checked = !on; // 서버가 받아들인 뒤에만 바뀐다.
  $("syncConfirm").classList.add("hidden");
  try {
    if (!on) {
      syncState.info = await api("/api/sync/enable", { method: "POST", body: { feature, on: false } });
      renderSync();
      showToast("껐습니다. 이미 올라간 것은 그대로 있습니다.");
      return;
    }
    await loadPreview();
    syncState.feature = feature;
    $("syncConfirmText").textContent = previewText(feature);
    $("syncEnableButton").textContent = `${FEATURES.find((item) => item.id === feature).title} 켜기`;
    $("syncConfirm").classList.remove("hidden");
    $("syncEnableButton").focus();
  } catch (error) { showToast(error.message, 6000); }
}

$("syncEnableButton").addEventListener("click", async () => {
  try {
    syncState.info = await api("/api/sync/enable", {
      method: "POST", body: { feature: syncState.feature, on: true, preview_id: syncState.preview.id } });
    $("syncConfirm").classList.add("hidden");
    renderSync();
    showToast("켰습니다.");
  } catch (error) { showToast(error.message, 6000); }
});
$("syncCancelButton").addEventListener("click", () => $("syncConfirm").classList.add("hidden"));
$("syncPreviewButton").addEventListener("click", async () => {
  try {
    await loadPreview();
    $("syncState").classList.remove("is-error");
    $("syncState").textContent = FEATURES.map((feature) => previewText(feature.id)).join("\n");
  } catch (error) { showToast(error.message, 6000); }
});
$("syncRunButton").addEventListener("click", async () => {
  try {
    await api("/api/sync/run", { method: "POST", body: {} });
    showToast("동기화를 시작했습니다.");
    setTimeout(() => loadSync().catch(() => {}), 3000);
  } catch (error) { showToast(error.message, 6000); }
});
async function saveAlertOptions(changes, message) {
  try {
    syncState.info = await api("/api/sync/alert-options", { method: "POST", body: changes });
    showToast(message);
  } catch (error) { showToast(error.message, 6000); }
  document.activeElement?.blur();
  renderSync();
}
const FIRST_TIME = { list: "08:00", alert: "12:20" };
for (const kind of ["list", "alert"]) {
  $(`${kind}On`).addEventListener("change", (event) => saveAlertOptions(
    { [`${kind}_time`]: event.target.checked ? $(`${kind}Time`).value || FIRST_TIME[kind] : "" }, event.target.checked ? "켰습니다." : "껐습니다."));
  $(`${kind}Time`).addEventListener("change", (event) => {
    if (event.target.value) saveAlertOptions({ [`${kind}_time`]: event.target.value }, "시각을 바꿨습니다.");
  });
}
for (const [id, name] of [["startDate", "start_date"], ["filesStartDate", "files_start_date"]]) {
  $(id).addEventListener("change", async (event) => {
    const before = syncState.info;
    if (event.target.value ? event.target.value < "2000" : id === "startDate") return; // 연도를 적는 중
    try {
      syncState.info = await api("/api/sync/start-dates", { method: "POST", body: { [name]: event.target.value } });
      $("syncConfirm").classList.add("hidden");
      const off = (before.notes && !syncState.info.notes) || (before.files && !syncState.info.files);
      showToast(off ? "더 오래된 것까지 올라가게 되어 저장을 껐습니다. 올라갈 양을 확인하고 다시 켜 주세요." : "시작 날짜를 바꿨습니다.", 6000);
    } catch (error) { showToast(error.message, 6000); }
    document.activeElement?.blur();
    renderSync();
  });
}
$("weekends").addEventListener("change", (event) => saveAlertOptions({ weekends: event.target.checked }, "바꿨습니다."));
$("syncResetButton").addEventListener("click", async () => {
  if (!confirm(`새 '${syncState.info.root_name}' 폴더로 다시 시작할까요?\n드라이브에 있던 파일은 지우지 않습니다. ${dateText(syncState.info.start_date)} 이후의 쪽지와 파일이 새 폴더에 다시 올라가며, 저장 기능을 다시 켜야 시작합니다.`)) return;
  try {
    syncState.info = await api("/api/sync/reset-folder", { method: "POST", body: {} });
    renderSync();
  } catch (error) { showToast(error.message, 6000); }
});
document.querySelectorAll("[data-folder]").forEach((button) => button.addEventListener("click", async () => {
  button.disabled = true;
  try {
    const wasOn = syncState.info.files;
    syncState.info = await api("/api/sync/folder", { method: "POST", body: { kind: button.dataset.folder } });
    renderSync();
    if (wasOn && !syncState.info.files) showToast("폴더가 바뀌어 파일 저장을 껐습니다. 올라갈 양을 확인하고 다시 켜 주세요.", 6000);
  } catch (error) { showToast(error.message, 6000); }
  finally { button.disabled = false; }
}));
$("settingsButton").addEventListener("click", () => loadSync().catch((error) => showToast(error.message, 6000)));

// ---- 할 일 보내기 ----

function renderSendBar() {
  const count = taskState.picked.size;
  $("sendBar").classList.toggle("hidden", !count || $("tasksView").classList.contains("hidden"));
  $("sendCount").textContent = `${count}건 선택함`;
}

$("sendClearButton").addEventListener("click", () => { taskState.picked.clear(); renderTasks(); });
$("sendOpenButton").addEventListener("click", async () => {
  try {
    const { items } = await api("/api/google/tasks/draft", {
      method: "POST", body: { source_keys: [...taskState.picked], days: periodDays() } });
    $("sendList").innerHTML = items.map((item) => `
      <fieldset data-key="${item.source_key}" data-ref="${escapeHtml(item.ref)}">
        <label>제목<input name="title" maxlength="1000" value="${escapeHtml(item.title)}"></label>
        <label>마감일<input name="due" type="date" value="${escapeHtml(item.due)}"></label>
        <label>메모<textarea name="notes" rows="5" maxlength="7900">${escapeHtml(item.notes)}</textarea></label>
      </fieldset>`).join("");
    const ready = syncState.info?.can_tasks;
    $("sendConfirmButton").disabled = !ready;
    $("sendConfirmButton").textContent = ready ? `${items.length}건 보내기` : "Google 연결 후 보낼 수 있음";
    $("sendDialog").showModal();
  } catch (error) { showToast(error.message, 6000); }
});
$("sendConfirmButton").addEventListener("click", async () => {
  const items = [...document.querySelectorAll("#sendList fieldset")].map((field) => ({
    source_key: Number(field.dataset.key), ref: field.dataset.ref,
    title: field.elements.title.value, due: field.elements.due.value, notes: field.elements.notes.value,
  }));
  $("sendConfirmButton").disabled = true;
  try {
    const { sent } = await api("/api/google/tasks/send", { method: "POST", body: { items } });
    taskState.picked.clear();
    $("sendDialog").close();
    showToast(`Google 할 일에 ${sent}건을 보냈습니다.`);
    await loadTasks(false);
  } catch (error) { showToast(error.message, 7000); }
  finally { $("sendConfirmButton").disabled = false; }
});
