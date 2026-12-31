// 글씨 크기와 일정 등록 화면의 두 칸 배치. 고른 값은 서버 설정에 저장해 다시 켜도 유지한다.
const DEFAULT_LAYOUT = { text_size: "normal", list_share: null, review_first: false };
const SHARE_MIN = 30;
const SHARE_MAX = 80;
let layout = { ...DEFAULT_LAYOUT };

// 글씨가 커지면 같은 화면도 좁은 셈이므로, 글씨 크기로 나눈 너비로 배치를 고른다.
function fitWidth() {
  const root = document.documentElement;
  const width = window.innerWidth / (parseFloat(getComputedStyle(root).fontSize) / 16);
  for (const limit of [980, 900, 760, 620]) root.classList.toggle(`w${limit}`, width <= limit);
  updateDivider();
}

function currentShare() {
  const list = $("listPane").offsetWidth;
  const review = $("reviewPane").offsetWidth;
  return list + review ? Math.round((list / (list + review)) * 100) : 75;
}

function updateDivider() {
  const divider = $("paneDivider");
  const share = layout.list_share ?? currentShare();
  divider.setAttribute("aria-valuemin", SHARE_MIN);
  divider.setAttribute("aria-valuemax", SHARE_MAX);
  divider.setAttribute("aria-valuenow", share);
  divider.setAttribute("aria-valuetext", `메시지 칸 ${share}%`);
}

function applyLayout(value) {
  layout = { ...DEFAULT_LAYOUT, ...value };
  document.documentElement.dataset.textSize = layout.text_size;
  $("textSizeSelect").value = layout.text_size;
  const [list, divider, review, workspace] = [$("listPane"), $("paneDivider"), $("reviewPane"), $("workspace")];
  // 눈에 보이는 순서와 Tab 키 순서가 같도록 실제 순서를 바꾼다.
  const first = layout.review_first ? review : list;
  if (workspace.firstElementChild !== first) workspace.append(first, divider, layout.review_first ? list : review);
  const share = layout.list_share;
  const sizes = share === null
    ? ["minmax(0, 1fr)", "22.5rem"]
    : [`minmax(20rem, ${share}fr)`, `minmax(17rem, ${100 - share}fr)`];
  if (layout.review_first) sizes.reverse();
  workspace.style.setProperty("--pane-first", sizes[0]);
  workspace.style.setProperty("--pane-second", sizes[1]);
  fitWidth();
}

async function saveLayout(change) {
  applyLayout({ ...layout, ...change });
  try {
    await api("/api/ui", { method: "POST", body: change });
  } catch (error) { showToast(error.message, 6000); }
}

function limitShare(value) {
  return Math.min(SHARE_MAX, Math.max(SHARE_MIN, Math.round(value)));
}

$("textSizeSelect").addEventListener("change", (event) => saveLayout({ text_size: event.target.value }));
$("swapPanesButton").addEventListener("click", () => saveLayout({ review_first: !layout.review_first }));
$("resetPanesButton").addEventListener("click", () => {
  saveLayout({ list_share: null, review_first: false });
  showToast("두 칸을 원래대로 돌렸습니다.");
});

$("paneDivider").addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  event.preventDefault();
  const divider = event.currentTarget;
  const workspace = $("workspace");
  const before = layout.list_share;
  divider.focus();
  divider.setPointerCapture(event.pointerId);
  divider.classList.add("is-dragging");
  workspace.classList.add("is-dragging");
  const move = (moved) => {
    const box = workspace.getBoundingClientRect();
    const left = ((moved.clientX - box.left) / box.width) * 100;
    applyLayout({ ...layout, list_share: limitShare(layout.review_first ? 100 - left : left) });
  };
  const stop = () => {
    divider.classList.remove("is-dragging");
    workspace.classList.remove("is-dragging");
    divider.removeEventListener("pointermove", move);
    divider.removeEventListener("lostpointercapture", stop);
    if (layout.list_share !== before) saveLayout({ list_share: layout.list_share });
  };
  divider.addEventListener("pointermove", move);
  divider.addEventListener("lostpointercapture", stop); // 놓거나 끊기면 항상 온다.
});

let keyTimer = 0;
$("paneDivider").addEventListener("keydown", (event) => {
  const now = layout.list_share ?? currentShare();
  const toward = layout.review_first ? -1 : 1; // 화살표 방향대로 경계가 움직이게 한다.
  const next = { ArrowRight: now + 2 * toward, ArrowLeft: now - 2 * toward, Home: SHARE_MIN, End: SHARE_MAX }[event.key];
  if (next === undefined) return;
  event.preventDefault();
  applyLayout({ ...layout, list_share: limitShare(next) });
  clearTimeout(keyTimer);
  keyTimer = setTimeout(() => saveLayout({ list_share: layout.list_share }), 300);
});

window.addEventListener("resize", fitWidth);
fitWidth();
