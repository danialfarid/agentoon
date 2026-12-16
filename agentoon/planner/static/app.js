"use strict";

const boardPlugin = window.plannerPlugin;
let manualOrderKey = boardPlugin ? "plManualOrder:pending" : "plManualOrder";

const STATUSES = ["backlog", "design", "in_progress", "blocked", "done", "deprecated", "abandoned", "icebox"];
const EFFORT_SIZE = (e) => e == null ? "·" : e <= 1 ? "XS" : e === 2 ? "S" : e === 3 ? "M" : e <= 5 ? "L" : "XL";
const EFFORT_BUCKET = (e) => e == null ? 0 : e <= 1 ? 1 : e === 2 ? 2 : e === 3 ? 3 : e <= 5 ? 4 : 5;

const SVG_SHIRT = '<path d="M16 3l5 3.5-2.6 3.4L17 8.6V21H7V8.6L5.6 9.9 3 6.5 8 3c1.1 1.4 2.4 2.1 4 2.1S14.9 4.4 16 3z"/>';
const SVG_ROCKET = '<path d="M12 2c2.8 2 4.2 5.2 4.2 8.4 0 1.2-.2 2.4-.6 3.5l2.9 2.9-3.3.6-1.2 3.6-2-2.8-2 2.8-1.2-3.6-3.3-.6 2.9-2.9c-.4-1.1-.6-2.3-.6-3.5C7.8 7.2 9.2 4 12 2z"/>';
const SVG_GRIP = '<circle cx="9" cy="5" r="1.8"/><circle cx="15" cy="5" r="1.8"/>'
  + '<circle cx="9" cy="12" r="1.8"/><circle cx="15" cy="12" r="1.8"/>'
  + '<circle cx="9" cy="19" r="1.8"/><circle cx="15" cy="19" r="1.8"/>';
const SVG_CAL = '<path d="M7 2v3M17 2v3M4 6h16v15H4zM4 10h16" fill="none" stroke="currentColor" stroke-width="2"/>';
const SVG_PENCIL = '<path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>';
const SVG_PLUS = '<path d="M12 5v14M5 12h14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>';
const SVG_PIN = '<path d="M9 3h6l-1 5 3 3v2h-5v6l-1 1-1-1v-6H4v-2l3-3z"/>';
const SVG_STOPWATCH = '<circle cx="12" cy="13.5" r="7.3" fill="none" stroke="currentColor" stroke-width="2"/>'
  + '<path d="M12 13.5V9.5M9.7 2.6h4.6M18.6 7l1.3-1.3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>';
const SVG_CHECK = '<path d="M5 12.5l4.3 4.3L19 6.7" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>';

const LONG_PRESS_MS = 380;
const ROW_CLICK_DELAY_MS = 240;

const ACTIVE_STATUSES = ["in_progress", "design", "blocked"];
const INFLIGHT_STATUSES = ["in_progress", "design"];
const ARCHIVE_STATUSES = ["deprecated", "abandoned"];
const GOAL_STATUS_ORDER = { in_progress: 0, design: 1, blocked: 2, backlog: 3, icebox: 4 };
const BOOK_PAGE_LIMIT = 6;
const CHILD_CARD_LIMIT = 7;
const TIER_LIMIT = 4;
const LEAF_DEFAULT_FILL = { in_progress: 20, design: 10 };
const LS_SPRINT_MODE = "plannerSprintMode";
const LS_SPRINT_WEEKS = "plannerSprintWeeks";
const LS_PAGE_VIEW = "plannerPageView";

// in-progress description markdown, preserved across editor-engine switches
let _editDraft = null;

// effort-recency tiers for the activity-aware progress bar (§5)
const TIER_OPACITY = { today: 1, d3: 0.82, d7: 0.6, ancient: 0.5 };

const state = {
  items: new Map(),
  sprints: [],
  viewSprintNum: null,
  sprintMode: !boardPlugin && localStorage.getItem(LS_SPRINT_MODE) === "1",
  helpOpen: false,
  pageView: boardPlugin ? "wall" : (localStorage.getItem(LS_PAGE_VIEW) || "cards"),
  selected: null,          // zoom theme: the single focused card
  lastFocused: null,        // the card most recently collapsed (keeps an outline)
  logOpen: null,            // item id whose inline "log progress" input is open
  sort: boardPlugin ? "priority" : (localStorage.getItem("plSort") || "priority"),
  manualOrder: boardPlugin ? {} : JSON.parse(localStorage.getItem(manualOrderKey) || "{}"),
  reorderMode: false,       // drag-to-reorder only while this is on (avoids accidental moves)
  activeOnly: new Set(),
  settings: {               // display variations (try via the ⚙ menu)
    pie: localStorage.getItem("plPie") || "split", // grouped | split (default: separated by letter)
    cols: localStorage.getItem("plCols") || "2",     // wall theme columns: 2 | 4
  },
  showCompleted: new Set(),
  snEditing: new Set(),
  descOpen: new Set(),
  showAllKids: new Set(),
  query: "",
  tagFilters: new Set(),
  drafts: [],
  tipN: 0,
};

const $ = (sel, el = document) => el.querySelector(sel);
const board = $("#board");

async function api(path, opts) {
  opts = opts || {};
  opts.credentials = "same-origin";
  const method = (opts.method || "GET").toUpperCase();
  if (method !== "GET" && window.__plannerCsrf) {            // double-submit CSRF on mutations
    opts.headers = { ...(opts.headers || {}), "X-CSRF-Token": window.__plannerCsrf };
  }
  const res = await fetch(path, opts);
  if (res.status === 401) { showLoginOverlay(); throw new Error("401: not authenticated"); }
  if (res.status === 403) {
    const t = await res.text();
    if (window.__multiuser) alert("You don't have access to do that.");
    throw new Error(`403: ${t}`);
  }
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
  return res.json();
}

function saveItem(payload) {
  if (boardPlugin) return boardPlugin.update(payload);
  return api("/api/items", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

async function patchAndRefresh(payload) {
  await saveItem(payload);
  await refreshKeepingOpen();
}

function sprintAction(payload) {
  return api("/api/sprints", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

async function loadAll() {
  const [items, sprints] = await Promise.all([api("/api/items"), api("/api/sprints")]);
  state.items = new Map(items.map(r => [r.id, r]));
  pruneManualOrder(); // drop drag-order entries for items that no longer exist
  state.sprints = sprints;
  const active = activeSprint();
  if (state.viewSprintNum === null || !sprints.some(s => s.sprint_num === state.viewSprintNum)) {
    state.viewSprintNum = active ? active.sprint_num : null;
  }
  state.selected = selectionFromUrl();
  if (state.selected && !FOCUS_VIEWS.has(state.pageView)) expandCardPath(state.selected);
  loadTip();
  render();
}

async function refreshKeepingOpen() {
  if (boardPlugin) return boardPlugin.refresh();
  const [items, sprints] = await Promise.all([api("/api/items"), api("/api/sprints")]);
  state.items = new Map(items.map(r => [r.id, r]));
  state.sprints = sprints;
  render();
}

const LOCAL_TIPS = [
  "Tiny steps stack into mountains. Take one today.",
  "Curiosity is a renewable resource. Spend it freely.",
  "Today is a great day to make something slightly better.",
  "Momentum loves a quick win. Grab one.",
];

async function loadTip() {
  const n = state.tipN;
  let message;
  if (!boardPlugin) {
    try {
      const response = await api(`/api/daily_tip?n=${n}`);
      if (response?.source !== "error" && typeof response?.tip === "string") message = response.tip.trim();
    } catch (error) {
      console.warn("Daily tip unavailable, using a local tip", error);
      message = "";
    }
  }
  if (n !== state.tipN) return;
  const day = Date.parse(todayIso()) / 86400000;
  renderTopbarTip(message || LOCAL_TIPS[(day + n) % LOCAL_TIPS.length]);
}

function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function daysBetween(iso) {
  if (!iso) return null;
  return Math.round((new Date(todayIso()) - new Date(iso.slice(0, 10))) / 86400000);
}

function activeSprint() {
  return state.sprints.find(s => s.state === "active") || state.sprints[state.sprints.length - 1] || null;
}

function viewedSprint() {
  return state.sprints.find(s => s.sprint_num === state.viewSprintNum) || activeSprint();
}

function childrenOf(id) {
  return [...state.items.values()].filter(it => it.parent_id === id);
}

function descendantsOf(id, seen = new Set()) {
  const out = [];
  for (const child of childrenOf(id)) {
    if (seen.has(child.id)) continue;
    seen.add(child.id);
    out.push(child, ...descendantsOf(child.id, seen));
  }
  return out;
}

function leafNodesOf(id) {
  return descendantsOf(id).filter(d => childrenOf(d.id).length === 0);
}

function isTopLevel(it) {
  return !it.parent_id || !state.items.has(it.parent_id);
}

function ancestorChain(id) {
  const chain = [];
  let cur = state.items.get(id);
  const guard = new Set();
  while (cur && !guard.has(cur.id)) {
    guard.add(cur.id);
    chain.unshift(cur.id);
    cur = cur.parent_id ? state.items.get(cur.parent_id) : null;
  }
  return chain;
}

// descOpen = a card is expanded inline (full description + comments + its
// children as a page-view list). The whole board is one expandable tree.
function descOpen(id) { return state.descOpen.has(id); }
function toggleDesc(it) {
  if (state.descOpen.has(it.id)) state.descOpen.delete(it.id);
  else state.descOpen.add(it.id);
  render();
}

function focusTask(it) {
  state.query = $("#search").value = ""; state.tagFilters.clear();
  state.descOpen.add(it.id);
  applySelection(it.id, {clicked:it.id}); pushSelectionUrl();
}

function cardActionButtons(it) {
  const controls = el("span", "card-view-controls");
  if (boardPlugin && childrenOf(it.id).some(child => boardPlugin.matchesDomain(child))) {
    const active = state.activeOnly.has(it.id);
    const filter = el("button", "card-view-button active-children", "●"); filter.type = "button";
    filter.setAttribute("aria-label", "Active children: " + (it.title || it.id)); filter.setAttribute("aria-pressed", String(active));
    filter.onclick = event => {
      event.stopPropagation(); const previous = new Set(state.activeOnly);
      if (active) state.activeOnly.delete(it.id); else state.activeOnly.add(it.id);
      const save = boardPlugin.updatePreferences({activeOnly:[...state.activeOnly]}); const revision = boardPlugin.settingsRevision;
      save.catch(() => { if (revision === boardPlugin.settingsRevision) { state.activeOnly=previous; render(); } }); render();
    };
    controls.append(filter);
  }
  const expand = el("button", "card-view-button");
  expand.innerHTML = svgIcon(descOpen(it.id) ? '<path d="m5 14 7-7 7 7"/>' : '<path d="m5 10 7 7 7-7"/>', 14, false);
  expand.type = "button"; expand.setAttribute("aria-label", (descOpen(it.id) ? "Collapse " : "Expand ") + (it.title || it.id));
  expand.setAttribute("aria-expanded", String(descOpen(it.id)));
  expand.onclick = event => { event.stopPropagation(); toggleDesc(it); };
  const focus = el("button", "card-view-button"); focus.innerHTML = svgIcon('<path d="M8 3H3v5M16 3h5v5M3 16v5h5M21 16v5h-5"/>', 14, false); focus.type = "button";
  focus.setAttribute("aria-label", "Focus " + (it.title || it.id));
  focus.onclick = event => { event.stopPropagation(); focusTask(it); };
  controls.append(expand, focus); return controls;
}

// Focus a card. Clicking the already-focused card steps UP to its parent (or
// root for a top-level card) so you stay in context instead of jumping to root.
function selectCard(it) {
  const next = state.selected === it.id ? (isTopLevel(it) ? null : it.parent_id) : it.id;
  if (boardPlugin && next && state.items.has(next) && !boardPlugin.matchesDomain(state.items.get(next))) {
    boardPlugin.navigateDomain("", next); return;
  }
  applySelection(next, { clicked: it.id });
  pushSelectionUrl();
}
// Apply a selection id (null = root) and re-render. `clicked` is the card the
// user acted on — used for the "last collapsed" outline. `scroll` brings the
// focused card into view; `lastFocused` lets history restore the collapse mark.
function applySelection(next, { clicked = null, scroll = true, lastFocused } = {}) {
  if (boardPlugin && state.createDraft && next !== state.createDraft.parent) return;
  if (boardPlugin && next && next !== state.selected) state.descOpen.add(next);
  if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
  const drillingIn = clicked != null && next === clicked;
  state.selected = next;
  if (next && !FOCUS_VIEWS.has(state.pageView)) expandCardPath(next);
  state.lastFocused = lastFocused !== undefined ? lastFocused : ((!drillingIn && clicked != null) ? clicked : null);
  state.snEditing.clear();
  render();
  // focus mode removes siblings/ancestors, so the focused card can shift off
  // screen — bring it back into view (minimal). Root (null) never scrolls.
  if (next && scroll) requestAnimationFrame(() => {
    const t = board.querySelector(`[data-row-id="${CSS.escape(next)}"]`);
    if (t) t.scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
}
// reflect the current selection in the URL hash so Back/Forward navigate it
function pushSelectionUrl() {
  const h = state.selected ? "#" + encodeURIComponent(state.selected) : "";
  const st = { selected: state.selected, lastFocused: state.lastFocused };
  if ((location.hash || "") !== h) history.pushState(st, "", h || location.pathname + location.search);
  else history.replaceState(st, ""); // keep state (e.g. lastFocused) current
}
function selectionFromUrl() {
  const id = decodeURIComponent((location.hash || "").replace(/^#/, ""));
  return id && state.items.has(id) && (!boardPlugin || boardPlugin.matchesDomain(state.items.get(id))) ? id : null;
}
// Back/Forward: restore the selection (and its collapse outline) without an
// auto-scroll — history navigation shouldn't yank the page around.
window.addEventListener("popstate", (e) => {
  if (boardPlugin && state.createDraft) {
    const hash = state.selected ? "#" + encodeURIComponent(state.selected) : "";
    history.replaceState({selected:state.selected}, "", location.pathname + location.search + hash);
    return;
  }
  applySelection(selectionFromUrl(), { scroll: false, lastFocused: e.state?.lastFocused ?? null });
});

// clicking a card body — select (zoom theme) or expand (other themes)
function cardClick(it, event) {
  if (boardPlugin) return;
  if (filtersActive()) {
    if (!boardPlugin) return toggleDesc(it);
    state.query = $("#search").value = ""; state.tagFilters.clear();
    applySelection(it.id, {clicked:it.id}); pushSelectionUrl(); return;
  }
  // don't yank out of the focused card's editor mid-edit — same "stays open until
  // Done when edited" contract the mousedown-outside handler honors (use Done/crumb)
  if (state.selected === it.id && window.PlannerEditor && PlannerEditor.isOpen() && PlannerEditor.isEdited()) return;
  FOCUS_VIEWS.has(state.pageView) ? selectCard(it) : toggleDesc(it);
}

function expandCardPath(id) {
  for (const key of ancestorChain(id)) {
    const item = state.items.get(key);
    state.descOpen.add(key);
    if (!isTopLevel(item)) state.showAllKids.add(item.parent_id);
    if (item.status !== "done") continue;
    const sprint = state.sprintMode && viewedSprint();
    if (!isTopLevel(item) && (!sprint || inSprint(state.items.get(item.parent_id), sprint))) {
      state.showCompleted.add("parent:" + item.parent_id);
    } else {
      state.showCompleted.add(!sprint ? "roots" : sprintKey(sprint, !inSprint(item, sprint) ? "older" : sprintMemberOpen(item, sprint) ? "later" : "current"));
    }
  }
}

// reveal a (possibly deep) item: expand its whole ancestor path, then scroll to
// it. Used by dependency / blocked-by links.
function revealItem(id) {
  if (!state.items.has(id)) return;
  expandCardPath(id);
  render();
  requestAnimationFrame(() => {
    const t = board.querySelector(`[data-row-id="${CSS.escape(id)}"]`);
    if (t) t.scrollIntoView({ block: "center", behavior: "smooth" });
  });
}

function slugify(text) {
  let slug = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60);
  if (!slug) slug = "item";
  let candidate = slug, n = 2;
  while (state.items.has(candidate)) candidate = `${slug}-${n++}`;
  return candidate;
}

function itemTags(it) {
  return (it.tags || "").split(",").map(t => t.trim()).filter(Boolean);
}

function depsList(it) {
  return it.depends_on_ids || (it.depends_on || "").split(",").map(t => t.trim()).filter(Boolean);
}

const ABBREV_STOPWORDS = new Set(["the", "a", "an", "of", "to", "for", "and", "in", "on",
  "with", "vs", "via", "from", "as", "at", "by"]);

// a stable, non-misleading 2-letter tag derived from the title (initials of the
// first two significant words; falls back to the first two letters)
function abbrevText(it) {
  const words = (it.title || it.id).split(/[^A-Za-z0-9]+/)
    .filter(w => w && !ABBREV_STOPWORDS.has(w.toLowerCase()));
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  const w = (words[0] || it.id).replace(/[^A-Za-z0-9]/g, "");
  return (w.slice(0, 2) || "··").toUpperCase();
}

function buildAbbrev(it) {
  const badge = el("span", "abbr-badge", abbrevText(it));
  badge.title = it.id;
  return badge;
}

// PIE glasses are 5-level; effort (points) maps onto t-shirt levels for the glass
const EFFORT_LEVEL_TO_PTS = { 1: 1, 2: 2, 3: 3, 4: 5, 5: 8 };
const TASK_SIZES = ["XS", "S", "M", "L", "XL"];
function taskEI(it) {
  let points = it.effort;
  if (points == null && childrenOf(it.id).length) {
    const leaves = leafNodesOf(it.id);
    if (leaves.length && leaves.every(leaf => leaf.effort != null)) points = leaves.reduce((sum, leaf) => sum + leaf.effort, 0);
  }
  const level = it.size ? TASK_SIZES.indexOf(it.size) + 1 : points == null ? 3 : points <= 1 ? 1 : points <= 2 ? 2 : points <= 3 ? 3 : points <= 5 ? 4 : 5;
  const impact = it.impact ?? 3;
  return {points, level, impact, size:TASK_SIZES[level - 1], ratio: impact / level};
}
function compareTaskEI(a, b) {
  const left = taskEI(a), right = taskEI(b);
  if (left.ratio == null || right.ratio == null) return left.ratio == null && right.ratio == null ? a.id.localeCompare(b.id) : left.ratio == null ? 1 : -1;
  return right.ratio - left.ratio || right.impact - left.impact || a.id.localeCompare(b.id);
}
function fiveLevel(norm) { return norm <= 0 ? 0 : Math.min(5, Math.max(1, Math.ceil(norm * 5))); }
function effortLevel(it) {
  if (childrenOf(it.id).length) {
    const r = rolledEffort(it);
    return r && r.total ? EFFORT_BUCKET(Math.round(r.total / Math.max(r.leafCount, 1))) : 0;
  }
  return EFFORT_BUCKET(it.effort);
}

function ageDays(it) {
  if (!it.created_est) return null;
  return Math.max(0, daysBetween(it.created_est) ?? 0);
}

function ageLabel(days) {
  if (days === null) return "";
  if (days < 1) return "today";
  if (days < 7) return `${days}d`;
  if (days < 30) return `${Math.floor(days / 7)}w`;
  if (days < 365) return `${Math.floor(days / 30)}mo`;
  return `${Math.floor(days / 365)}y`;
}

function filtersActive() {
  return state.query.trim() !== "" || state.tagFilters.size > 0;
}

function matchesFilters(it) {
  for (const tag of state.tagFilters) {
    if (!itemTags(it).includes(tag)) return false;
  }
  const q = state.query.trim().toLowerCase();
  if (!q) return true;
  if (q.startsWith("#")) {
    const tag = q.slice(1);
    return itemTags(it).some(t => t.toLowerCase().startsWith(tag));
  }
  const hay = `${it.id} ${it.title || ""} ${it.summary || ""} ${it.tags || ""} ${it.notes || ""}`.toLowerCase();
  return q.split(/\s+/).every(part => hay.includes(part));
}

function isPinned(it) { return it.priority === "P0"; }
function priScore(it) { return it.priority_score || 0; }

function sortByScoreDesc(a, b) {
  if (boardPlugin && state.sort === "ei") return compareTaskEI(a, b);
  return (isPinned(b) - isPinned(a)) || priLevel(b) - priLevel(a)
    || priScore(b) - priScore(a) || a.id.localeCompare(b.id);
}
function sortDone(a, b) {
  return (b.done_date || "").localeCompare(a.done_date || "")
    || (b.last_updated_est || "").localeCompare(a.last_updated_est || "");
}
function goalSort(a, b) {
  return (isPinned(b) - isPinned(a))
    || (GOAL_STATUS_ORDER[a.status] ?? 5) - (GOAL_STATUS_ORDER[b.status] ?? 5)
    || priLevel(b) - priLevel(a)
    || priScore(b) - priScore(a)
    || a.id.localeCompare(b.id);
}
// most-recent activity timestamp (effort burns, else last update / creation).
// memoized per render — parentRecency walks the subtree, so don't recompute it
// inside every sort comparison.
let _activityMemo = new Map();
function lastActivity(it) {
  let v = _activityMemo.get(it.id);
  if (v === undefined) { v = parentRecency(it) || it.last_updated_est || it.created_est || ""; _activityMemo.set(it.id, v); }
  return v;
}
function byActivityDesc(a, b) {
  return (isPinned(b) - isPinned(a)) || lastActivity(b).localeCompare(lastActivity(a)) || goalSort(a, b);
}
// top-level order follows the chosen sort; children always order by activity so
// the most-relevant ones fill the mini-view glimpse
function sortGoals(items) {
  if (state.sort === "created") {
    return [...items].sort((a, b) => (isPinned(b) - isPinned(a)) || (b.created_est || "").localeCompare(a.created_est || "") || goalSort(a, b));
  }
  if (state.sort === "active") return [...items].sort(byActivityDesc);
  if (state.sort === "ei") { // EI score = impact / effort (priority_score)
    if (boardPlugin) return [...items].sort(compareTaskEI);
    return [...items].sort((a, b) => (isPinned(b) - isPinned(a)) || priScore(b) - priScore(a) || goalSort(a, b));
  }
  if (state.sort === "manual") return [...items].sort(byManual);
  return [...items].sort(goalSort);
}
// manual drag order, persisted per browser (single self-hosted user). Items with
// a recorded position sort first by it; the rest fall back to priority order.
function manualPos(id) { const v = state.manualOrder[id]; return v == null ? null : v; }
// keep plManualOrder from growing forever — forget ids that aren't live items
function pruneManualOrder() {
  if (boardPlugin) return;
  let changed = false;
  for (const id of Object.keys(state.manualOrder)) if (!state.items.has(id)) { delete state.manualOrder[id]; changed = true; }
  if (changed) localStorage.setItem(manualOrderKey, JSON.stringify(state.manualOrder));
}
function byManual(a, b) {
  const oa = manualPos(a.id), ob = manualPos(b.id);
  if (oa != null && ob != null) return oa - ob || goalSort(a, b);
  if (oa != null) return -1;
  if (ob != null) return 1;
  return goalSort(a, b);
}
// reposition `draggedId` to just before `beforeId` (or end if null) within `ids`,
// reassign sequential positions, persist, and switch to manual sort
function applyManualReorder(ids, draggedId, beforeId) {
  const previous = {...state.manualOrder};
  const order = ids.filter(x => x !== draggedId);
  const at = beforeId == null ? order.length : order.indexOf(beforeId);
  order.splice(at < 0 ? order.length : at, 0, draggedId);
  order.forEach((id, i) => { state.manualOrder[id] = i; });
  if (boardPlugin) {
    const save = boardPlugin.updatePreferences({manualOrder:{...state.manualOrder}, sort:"manual"});
    const revision = boardPlugin.settingsRevision;
    save.catch(() => { if (revision === boardPlugin.settingsRevision) { state.manualOrder=previous; render(); } });
  }
  else localStorage.setItem(manualOrderKey, JSON.stringify(state.manualOrder));
  state.sort = "manual"; if (!boardPlugin) localStorage.setItem("plSort", "manual");
  const sel = $("#sort-by"); if (sel) sel.value = "manual";
  render();
}

// make the direct, id-bearing children of `container` draggable to reposition.
// `ids` is the current display order; on drop we persist a manual order and
// switch the sort to "manual". Dragging never starts from an interactive control.
let _dndDragId = null; // shared across lists so cross-list moves are detected (and ignored cleanly)
function wireCardDnd(container, ids) {
  if (!state.reorderMode) return; // drag only in reorder mode, so cards don't move on a stray drag
  const idOf = (c) => c.dataset.rowId || c.querySelector("[data-row-id]")?.dataset.rowId || null;
  const cards = [...container.children].filter(card => ids.includes(idOf(card)));
  if (boardPlugin) {
    const peers = cards.filter(card => {
      const item = state.items.get(idOf(card));
      return item && !isClosed(item);
    });
    if (peers.length < 2) return;
    const peerIds = peers.map(idOf);
    for (const card of peers) {
      const id = idOf(card);
      const grip = el("button", "task-reorder-grip", "⠿");
      grip.type = "button"; grip.draggable = true;
      grip.setAttribute("aria-label", `Reorder ${state.items.get(id)?.title || id}; use arrow keys`);
      const row = card.matches("[data-row-id]") ? card : card.querySelector("[data-row-id]");
      const slot = row?.querySelector(":scope > .qa, :scope > .wall-l1 > .qa, :scope > .row-l1 > .qa");
      if (!slot) continue;
      slot.replaceChildren(grip);
      grip.addEventListener("dragstart", e => {
        e.stopPropagation(); _dndDragId = id;
        e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", id);
      });
      grip.addEventListener("dragend", e => { e.stopPropagation(); _dndDragId = null; peers.forEach(c => c.classList.remove("drop-before", "drop-after")); });
      grip.addEventListener("keydown", e => {
        if (!["ArrowUp", "ArrowLeft", "ArrowDown", "ArrowRight"].includes(e.key)) return;
        e.preventDefault(); e.stopPropagation();
        const index = peerIds.indexOf(id), delta = ["ArrowUp", "ArrowLeft"].includes(e.key) ? -1 : 1;
        const target = index + delta;
        if (target < 0 || target >= peerIds.length) return;
        const remaining = peerIds.filter(value => value !== id);
        applyManualReorder(peerIds, id, remaining[target] ?? null);
      });
      card.addEventListener("dragover", e => {
        if (_dndDragId && !peerIds.includes(_dndDragId)) { e.stopPropagation(); return; }
        if (!peerIds.includes(_dndDragId) || _dndDragId === id) return;
        e.preventDefault(); e.stopPropagation();
        peers.forEach(c => c.classList.remove("drop-before", "drop-after"));
        card.classList.add(e.clientY > card.getBoundingClientRect().top + card.getBoundingClientRect().height / 2 ? "drop-after" : "drop-before");
      });
      card.addEventListener("drop", e => {
        if (_dndDragId && !peerIds.includes(_dndDragId)) { e.stopPropagation(); return; }
        if (!peerIds.includes(_dndDragId)) return;
        e.preventDefault(); e.stopPropagation();
        if (_dndDragId !== id) {
          const remaining = peerIds.filter(value => value !== _dndDragId);
          const index = remaining.indexOf(id);
          const after = e.clientY > card.getBoundingClientRect().top + card.getBoundingClientRect().height / 2;
          const dragged = _dndDragId; _dndDragId = null;
          applyManualReorder(peerIds, dragged, after ? (remaining[index + 1] ?? null) : id);
        }
        _dndDragId = null;
      });
    }
    return;
  }
  const clearMarks = () => cards.forEach(c => c.classList.remove("drop-before", "drop-after"));
  const inList = () => _dndDragId && ids.includes(_dndDragId); // only reorder within the same list
  for (const card of cards) {
    // an expanded card is being read/edited — don't let it be grabbed (still a drop target)
    if (!card.classList.contains("open")) card.setAttribute("draggable", "true");
    card.addEventListener("dragstart", (e) => {
      if (e.target.closest('input, textarea, button, select, a, .qa-menu, [contenteditable="true"]')) { e.preventDefault(); return; }
      e.stopPropagation(); // a nested card's drag shouldn't also start its parent's
      _dndDragId = idOf(card);
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/plain", _dndDragId); } catch (_) {}
      requestAnimationFrame(() => card.classList.add("dragging"));
    });
    card.addEventListener("dragend", (e) => { e.stopPropagation(); _dndDragId = null; card.classList.remove("dragging"); clearMarks(); });
    card.addEventListener("dragover", (e) => {
      if (!inList() || idOf(card) === _dndDragId) return; // no drop indicator for cross-list drags
      e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = "move";
      const r = card.getBoundingClientRect();
      const after = (e.clientY - r.top) > r.height / 2;
      clearMarks(); card.classList.add(after ? "drop-after" : "drop-before");
    });
    card.addEventListener("drop", (e) => {
      if (!inList()) return;
      e.preventDefault(); e.stopPropagation();
      const dropId = idOf(card);
      const r = card.getBoundingClientRect();
      const after = (e.clientY - r.top) > r.height / 2;
      clearMarks();
      if (_dndDragId !== dropId) {
        const idx = ids.indexOf(dropId);
        const beforeId = after ? (ids[idx + 1] ?? null) : dropId;
        applyManualReorder(ids, _dndDragId, beforeId);
      }
      _dndDragId = null;
    });
  }
}

function effectiveStatus(it) {
  // an item with unmet dependencies reads as blocked (§3) without rewriting state
  if (it.dep_blocked && it.status !== "done" && !ARCHIVE_STATUSES.includes(it.status)) return "blocked";
  return it.status;
}

function completionFraction(it) {
  if (it.status === "done") return 1;
  if (ARCHIVE_STATUSES.includes(it.status)) return 0;
  if (it.effort && it.effort_done != null) return Math.min(it.effort_done / it.effort, 1);
  if (it.progress_pct != null && it.progress_pct > 0) return Math.min(it.progress_pct, 100) / 100;
  return (LEAF_DEFAULT_FILL[it.status] || 0) / 100;
}

function effortUnits(it) { return boardPlugin && it.size ? EFFORT_LEVEL_TO_PTS[TASK_SIZES.indexOf(it.size) + 1] : (it.effort || 1); }

function sprintMemberOpen(it, sprint) {
  return it.sprint != null && it.sprint <= sprint.sprint_num
    && (!it.done_date || it.done_date > sprint.end_date);
}

function sprintDoneInWindow(it, sprint) {
  return it.sprint != null && it.sprint <= sprint.sprint_num && it.done_date
    && it.done_date >= sprint.start_date && it.done_date <= sprint.end_date;
}

function inSprint(it, sprint) {
  return sprintMemberOpen(it, sprint) || sprintDoneInWindow(it, sprint);
}

function boardChildren(id, forceActive = false) {
  if (boardPlugin) {
    const children = childrenOf(id).filter(item => boardPlugin.matchesDomain(item));
    return (forceActive || state.activeOnly.has(id)) ? children.filter(item => hasActiveBranch(item)) : children;
  }
  const sprint = state.sprintMode && viewedSprint();
  if (!sprint || (state.selected && FOCUS_VIEWS.has(state.pageView))) return childrenOf(id);
  if (!inSprint(state.items.get(id), sprint)) return [];
  return childrenOf(id).filter(child => inSprint(child, sprint));
}

function hasActiveBranch(item, seen = new Set()) {
  if (seen.has(item.id)) return false;
  seen.add(item.id);
  if (item.status === "in_progress" || item.extra.is_live === true || ["active", "running"].includes(item.extra.status)) return true;
  return childrenOf(item.id).filter(child => boardPlugin.matchesDomain(child)).some(child => hasActiveBranch(child, seen));
}

// ---------------------------------------------------------------- render

// render preserves the window scroll position — no click should ever jump the
// page (the logo, which explicitly scrolls to top, overrides this afterwards).
function render() {
  if (boardPlugin && document.querySelector(".qa-menu.pie-pop, .qa-menu.estimate-pop")) closeQaMenus();
  const chatInput = document.activeElement?.matches(".task-chat textarea") ? document.activeElement : null;
  const chatSelection = chatInput ? [chatInput.selectionStart, chatInput.selectionEnd, chatInput.selectionDirection] : null;
  const y = window.scrollY;
  _activityMemo.clear();               // per-render cache for lastActivity()
  _ztRenderPrev = _ztPrevSelected;     // snapshot for every zoom section this render
  renderBoard();
  _ztPrevSelected = state.selected;    // commit once, after all sections + any reconcile
  const selected = state.items.get(state.selected);
  _ztOpenSelection = selected && !isClosed(selected) ? selected.id : null;
  window.scrollTo(0, y);
  boardPlugin?.chat?.refresh();
  if (chatInput?.isConnected && chatSelection) {
    chatInput.focus({preventScroll:true});
    chatInput.setSelectionRange(...chatSelection);
  }
}

function renderBoard() {
  board.innerHTML = "";
  renderCounts();
  renderDatalist();
  renderFilterBar();
  if (!boardPlugin) renderSprintBar();
  renderPageViewToggle();
  if (state.helpOpen) renderHelpPanel();
  if (filtersActive()) { renderFlatResults(); return; }
  if (boardPlugin && state.selected && state.items.has(state.selected)) {
    renderWall(board, [], {noLimit:true}, "focused"); return;
  }
  if (FOCUS_VIEWS.has(state.pageView) && state.selected) {
    ztPaths();
    const root = state.items.get(ancestorChain(state.selected)[0]);
    if (root && (isClosed(root) || (state.sprintMode && viewedSprint()))) {
      renderItemsInMode(board, [root], { noLimit: true });
      return;
    }
  }
  if (state.sprintMode && viewedSprint()) { renderSprintBoard(); return; }
  renderNormalBoard();
}

function renderNormalBoard() {
  const all = [...state.items.values()];
  const top = boardPlugin ? all.filter(item => boardPlugin.matchesDomain(item) &&
    (!item.parent_id || !state.items.has(item.parent_id) || !boardPlugin.matchesDomain(state.items.get(item.parent_id)))) : all.filter(isTopLevel);

  const doneAll = top.filter(it => it.status === "done");
  const archived = top.filter(it => ARCHIVE_STATUSES.includes(it.status)).sort(sortDone);

  const active = sortGoals(top.filter(it => ACTIVE_STATUSES.includes(it.status)));
  const backlog = sortGoals(top.filter(it => it.status === "backlog"));
  const icebox = sortGoals(top.filter(it => it.status === "icebox"));
  renderSection(boardPlugin ? "Tasks" : "Goals", active,
    { sectionKey: "goals", addStatus: "in_progress", addLabel: "+ add",
      finished: doneAll, archived, emptyHint: boardPlugin ? "No active tasks — add one." : "No active goals — add one." });
  if (backlog.length || (boardPlugin && state.createDraft && !state.createDraft.parent && state.createDraft.status === "backlog")) renderSection("Backlog", backlog, { sectionKey: "backlog", addStatus: "backlog", addLabel: "+ add" });
  if (icebox.length) renderSection("Icebox", icebox, { sectionKey: "icebox", addStatus: "icebox", addLabel: "+ add" });
}

function renderSprintBoard() {
  const sprint = viewedSprint();
  const all = [...state.items.values()];
  const roots = all.filter(it => inSprint(it, sprint) &&
    (isTopLevel(it) || !inSprint(state.items.get(it.parent_id), sprint)));
  const open = roots.filter(it => !ARCHIVE_STATUSES.includes(it.status) && sprintMemberOpen(it, sprint));
  const doneIn = roots.filter(it => it.status === "done" && sprintDoneInWindow(it, sprint));
  const extras = all.filter(it => isTopLevel(it) && !inSprint(it, sprint));
  const doneGeneral = extras.filter(it => it.status === "done").sort(sortDone);
  const archived = [...roots, ...extras].filter(it => ARCHIVE_STATUSES.includes(it.status)).sort(sortDone);

  const inProgress = open.filter(it => ACTIVE_STATUSES.includes(it.status)).sort(goalSort);
  const rest = open.filter(it => !ACTIVE_STATUSES.includes(it.status) && it.status !== "done").sort(sortByScoreDesc);
  const doneLater = open.filter(it => it.status === "done");
  renderSection(`Sprint ${sprint.sprint_num} — In Progress`, inProgress,
    { sectionKey: "sprint-wip", addStatus: "in_progress", sprint, finished: doneIn, older: doneGeneral, archived,
      emptyHint: "Nothing in flight — assign items via the Sprint field or the → S button." });
  renderSection("Committed / Not Started", rest,
    { sectionKey: "sprint-backlog", addStatus: "backlog", sprint, finished: doneLater, finishedKey: sprintKey(sprint, "later"),
      emptyHint: "No committed backlog for this sprint." });
}

function renderTopbarTip(message) {
  $("#topbar-tip .tip-text").textContent = message;
}

function renderHelpPanel() {
  const panel = el("div", "help-panel");
  const rows = [
    ["PIE glasses", "Three little glasses fill bottom-up: <b>P</b>riority (amber), <b>I</b>mpact (green), <b>E</b>ffort (cyan). Click the glasses to open a popover, then click a glass at any height to set it. P and I are yours to set; <b>E for a parent is the sum of its subtasks</b>."],
    ["⊕ log time", "Leaf tasks show a <b>⊕</b> before the glasses — opens the time-log card. Log points, watch the bar fill, hit milestones."],
    ["two-line cards", "Line 1 is glance state — all editable in place (glasses, ETA, the <b>＋</b> to add tags, the <b>⠿</b> menu for status / move / depends-on). Line 2 shows the description; click the card to expand."],
    ["expand & tree", "Click a card to open it inline: full description (markdown), then its subtasks as <b>indented cards</b> you can keep opening, then comments. Collapsed cards show subtasks as <b>book pages</b> folding in from the left. The logo collapses everything and jumps to the top."],
    ["progress bar", "Colour tracks <b>recency</b>: vibrant cyan = logged today, fading to a gray-amber <b>ancient</b> tone after a week untouched. Each day's logged effort is a brighter layered segment. A <b>+/−</b> tail flags a recent estimate change."],
    ["dependencies", "<b>⠿ → Depends on…</b> sets the items that must finish first (id autocomplete). The inverse <b>blocks</b> list fills in automatically, and an item with an unfinished dependency reads as blocked. Paste doc links right into the description (markdown)."],
    ["done discipline", "<b>Done</b> (in the ⠿ menu) only appears once logged effort reaches the estimate. Escape hatch: <b>double-click the far-right of a task's bar</b> to log the remainder and finish in one move."],
    ["pin", "For a hard external deadline, <b>📌 pin</b> an item (in the ⠿ menu) to force it to the top."],
    ["daily tip", "A friendly tip of the day sits in the header. Click it for another."],
    ["search & sprints", "Type to filter, or <b>#tag</b>. Enable sprints with the checkbox — unfinished work carries forward automatically."],
  ];
  for (const [key, html] of rows) {
    const row = el("div", "hp-row");
    row.appendChild(el("span", "hp-key", key));
    const txt = el("span");
    txt.innerHTML = html;
    row.appendChild(txt);
    panel.appendChild(row);
  }
  board.appendChild(panel);
}

// The rich description editor lives in static/editor/ (window.PlannerEditor).
// `splitMd` maps the editor's markdown back to our summary (first line) + notes.
function splitMd(md) {
  const lines = (md || "").split("\n");
  return {
    summary: (lines[0] || "").trim() || null,
    notes: lines.slice(1).join("\n").replace(/^\n+/, "").trimEnd() || null,
  };
}

// persist a description edit (used by autosave + on close); updates local state
// so the next render shows the new text, without re-rendering mid-edit.
function saveDescription(it) {
  return async (md) => {
    const { summary, notes } = splitMd(md);
    await saveItem({ id: it.id, summary, notes });
    const cur = state.items.get(it.id);
    if (cur) { cur.summary = summary; cur.notes = notes; }
  };
}

function renderFlatResults() {
  const matches = [...state.items.values()].filter(it => (!boardPlugin || boardPlugin.matchesDomain(it)) && matchesFilters(it)).sort(sortByScoreDesc);
  const tpl = $("#tpl-section").content.cloneNode(true);
  tpl.querySelector(".section-title").textContent = "Results";
  tpl.querySelector(".section-count").textContent = String(matches.length);
  tpl.querySelector(".btn-add-here").remove();
  const rowsEl = tpl.querySelector(".rows");
  for (const it of matches) rowsEl.appendChild(buildRowWrap(it, { showCrumb: true, flat: true }));
  if (!matches.length) rowsEl.innerHTML = `<div class="empty-hint">No matches.</div>`;
  board.appendChild(tpl);
}

function renderCounts() {
  const counts = {};
  for (const it of state.items.values()) if (!boardPlugin || boardPlugin.matchesDomain(it)) counts[it.status] = (counts[it.status] || 0) + 1;
  const act = (counts.in_progress || 0) + (counts.design || 0) + (counts.blocked || 0);
  $("#counts").textContent =
    `${act} active · ${counts.backlog || 0} backlog · ${counts.icebox || 0} icebox · ${counts.done || 0} done`;
}

function renderDatalist() {
  if (boardPlugin) return;
  $("#all-ids").innerHTML = [...state.items.keys()].sort()
    .map(id => `<option value="${id}"></option>`).join("");
}

function renderFilterBar() {
  const bar = $("#filterbar");
  bar.innerHTML = "";
  if (!state.tagFilters.size) { bar.hidden = true; return; }
  bar.hidden = false;
  bar.appendChild(el("span", "filter-label", "Filtering by"));
  for (const tag of state.tagFilters) {
    const pill = el("span", "filter-pill");
    pill.append(el("span", null, `#${tag}`), el("span", "x", "×"));
    pill.onclick = () => { state.tagFilters.delete(tag); render(); };
    bar.appendChild(pill);
  }
  const clear = el("span", "filter-clear", "clear all");
  clear.onclick = () => { state.tagFilters.clear(); render(); };
  bar.appendChild(clear);
}

function renderSprintBar() {
  const bar = $("#sprintbar");
  $("#sprint-mode").checked = state.sprintMode;
  bar.innerHTML = "";
  if (!state.sprintMode) { bar.hidden = true; return; }
  bar.hidden = false;

  if (!state.sprints.length) {
    const weeksInput = el("input", "weeks-input");
    weeksInput.type = "number"; weeksInput.min = 1; weeksInput.max = 8;
    weeksInput.value = localStorage.getItem(LS_SPRINT_WEEKS) || 2;
    const startBtn = el("button", "btn btn-accent btn-sm", "Start Sprint 1");
    startBtn.onclick = async () => {
      const weeks = parseInt(weeksInput.value) || 2;
      localStorage.setItem(LS_SPRINT_WEEKS, String(weeks));
      state.sprints = await sprintAction({ action: "start", weeks });
      state.viewSprintNum = activeSprint()?.sprint_num ?? null;
      render();
    };
    bar.append(el("span", "sprint-meta", "No sprints yet —"), startBtn,
      el("span", "sprint-meta", "length (weeks):"), weeksInput);
    return;
  }

  const sprint = viewedSprint();
  const idx = state.sprints.findIndex(s => s.sprint_num === sprint.sprint_num);

  const prev = el("button", "sprint-arrow", "‹");
  prev.disabled = idx <= 0;
  prev.onclick = () => { state.viewSprintNum = state.sprints[idx - 1].sprint_num; render(); };
  bar.appendChild(prev);

  const chips = el("div", "sprint-chips");
  for (const s of state.sprints) {
    const chip = el("span", "sprint-chip"
      + (s.sprint_num === sprint.sprint_num ? " viewed" : "")
      + (s.state === "active" ? " active-sprint" : ""), `S${s.sprint_num}`);
    chip.onclick = () => { state.viewSprintNum = s.sprint_num; render(); };
    chips.appendChild(chip);
  }
  bar.appendChild(chips);

  const next = el("button", "sprint-arrow", "›");
  next.disabled = idx >= state.sprints.length - 1;
  next.onclick = () => { state.viewSprintNum = state.sprints[idx + 1].sprint_num; render(); };
  bar.appendChild(next);

  const daysLeft = Math.max(0, Math.round((new Date(sprint.end_date) - new Date(todayIso())) / 86400000));
  const meta = el("span", "sprint-meta");
  meta.innerHTML = `<b>Sprint ${sprint.sprint_num}</b> · ${sprint.start_date} → ${sprint.end_date}`
    + (sprint.state === "active" ? ` · <span class="days-left">${daysLeft}d left</span>` : " · closed");
  bar.appendChild(meta);

  const memberAll = [...state.items.values()]
    .filter(it => inSprint(it, sprint));
  const done = memberAll.filter(it => it.status === "done" && sprintDoneInWindow(it, sprint)).length;
  const inflight = memberAll.filter(it => INFLIGHT_STATUSES.includes(it.status)).length;
  const blocked = memberAll.filter(it => it.status === "blocked").length;
  bar.appendChild(buildSegmentBar("sprint-progress", done, inflight, blocked, memberAll.length));
  bar.appendChild(el("span", "sprint-counts",
    `${done}✓ ${inflight}⚡ ${blocked}⛔ / ${memberAll.length}`));

  if (sprint.state === "active") {
    const actions = el("div", "sprint-actions");
    const extendBtn = el("button", "btn btn-sm", "+1w");
    extendBtn.onclick = async () => {
      state.sprints = await sprintAction({ action: "extend", sprint_num: sprint.sprint_num, days: 7 });
      render();
    };
    const endBtn = el("button", "btn btn-sm btn-danger-ghost", "End now");
    endBtn.onclick = async () => {
      state.sprints = await sprintAction({ action: "end_early", sprint_num: sprint.sprint_num });
      state.viewSprintNum = activeSprint()?.sprint_num ?? null;
      render();
    };
    const weeksInput = el("input", "weeks-input");
    weeksInput.type = "number"; weeksInput.min = 1; weeksInput.max = 8;
    weeksInput.value = sprint.length_weeks || 2;
    weeksInput.title = "Sprint length (weeks) — re-derives end date from start";
    weeksInput.onchange = async () => {
      const weeks = parseInt(weeksInput.value) || 2;
      localStorage.setItem(LS_SPRINT_WEEKS, String(weeks));
      state.sprints = await sprintAction({ action: "set_weeks", sprint_num: sprint.sprint_num, weeks });
      render();
    };
    actions.append(extendBtn, endBtn, weeksInput, el("span", "sprint-meta", "wks"));
    bar.appendChild(actions);
  }
}

function buildSegmentBar(cls, done, inflight, blocked, total) {
  const barEl = el("div", cls);
  if (total > 0) {
    for (const [seg, count] of [["seg-done", done], ["seg-inflight", inflight], ["seg-blocked", blocked]]) {
      if (!count) continue;
      const div = el("div", seg);
      div.style.width = `${(count / total) * 100}%`;
      barEl.appendChild(div);
    }
  }
  return barEl;
}

function renderSection(title, items, opts = {}) {
  // focus mode (zoom/grid + a selection): hide whole sections that don't hold
  // the selected card's branch, so siblings in OTHER sections aren't a distraction
  if (FOCUS_VIEWS.has(state.pageView) && state.selected) {
    const chain = new Set(ancestorChain(state.selected));
    if (!items.some(i => chain.has(i.id))) return;
  }
  const tpl = $("#tpl-section").content.cloneNode(true);
  const titleEl = tpl.querySelector(".section-title");
  titleEl.textContent = title;
  // clicking a section heading clears the focus and returns to the root level
  if (FOCUS_VIEWS.has(state.pageView)) {
    titleEl.classList.add("section-title-link");
    titleEl.title = "Back to all (clear focus)";
    titleEl.onclick = () => {
      if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
      state.selected = null; state.lastFocused = null; state.snEditing.clear();
      pushSelectionUrl();
      render(); // no scroll — stay where you are
    };
  }
  tpl.querySelector(".section-count").textContent = String(items.length);
  const addBtn = tpl.querySelector(".btn-add-here");
  if (opts.addStatus) {
    if (boardPlugin) { addBtn.classList.add("task-plus"); addBtn.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v12M2 8h12"/></svg>'; addBtn.setAttribute("aria-label", "Add task"); }
    else addBtn.textContent = "+ add";
    attachAddPicker(addBtn, { parentId: opts.parentId || null, sprint: opts.sprint?.sprint_num ?? null, status: opts.addStatus });
  } else {
    addBtn.remove();
  }
  const rowsEl = tpl.querySelector(".rows");
  for (const draft of state.drafts.filter(d => d.sectionKey === opts.sectionKey)) {
    rowsEl.appendChild(buildDraftCard(draft));
  }
  // the whole section renders in the active page-view mode (cards shows every
  // item; tiers/zoom/stack/map transform the board)
  if (boardPlugin && !state.selected) {
    const grid = buildWallGrid([...items, ...(opts.finished || []).sort(sortDone), ...(opts.archived || [])], opts, 2, null, opts.finishedKey || "roots");
    if (state.createDraft && !state.createDraft.parent && state.createDraft.status === opts.addStatus) grid.appendChild(buildTaskDraft());
    rowsEl.appendChild(grid);
  } else {
    renderItemsInMode(rowsEl, items,
      { sprint: opts.sprint, showCrumb: !!opts.sprint, noLimit: true }, opts.sectionKey || "section");
  }
  const showFinished = opts.finished && !(FOCUS_VIEWS.has(state.pageView) && state.selected);
  if (showFinished && !boardPlugin) {
    renderFinished(rowsEl, opts.finished.sort(sortDone), opts.finishedKey || (opts.sprint ? sprintKey(opts.sprint) : "roots"), opts);
    if (opts.older?.length) {
      rowsEl.append(el("small", "counts", "Outside sprint"));
      renderFinished(rowsEl, opts.older, sprintKey(opts.sprint, "older"), opts);
    }
    for (const item of opts.archived || []) renderFinished(rowsEl, [item], null, opts);
  }
  // append as a DOM node (not innerHTML +=, which would re-parse and strip the
  // draft cards' event listeners), and suppress it while a draft is open here
  const hasDraft = state.drafts.some(d => d.sectionKey === opts.sectionKey);
  if (!items.length && !opts.finished?.length && !opts.archived?.length && !opts.older?.length && !hasDraft && opts.emptyHint) rowsEl.appendChild(el("div", "empty-hint", opts.emptyHint));
  board.appendChild(tpl);
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

// keyboard accessibility: make a card focusable via Tab and activatable with
// Enter/Space (only when the focus is on the card itself, not a nested control).
// `id` lets us restore keyboard focus to the same card after the re-render, so a
// second Space collapses what the first one expanded.
function makeActivatable(node, fn, label, id) {
  node.tabIndex = 0;
  if (label) node.setAttribute("aria-label", label);
  node.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target === node) {
      e.preventDefault();
      if (boardPlugin && e.shiftKey && id && state.items.has(id)) { focusTask(state.items.get(id)); return; }
      fn();
      if (id) requestAnimationFrame(() => {
        const t = board.querySelector(`[data-row-id="${CSS.escape(id)}"]`);
        if (t) t.focus({ preventScroll: true });
      });
    }
  });
}

// ---------------------------------------------------------------- rows

function buildRowWrap(it, opts = {}) {
  const open = descOpen(it.id);
  const wrap = el("div", "row-wrap" + (open ? " open" : ""));
  wrap.appendChild(isClosed(it) ? buildFinishedCard(it) : buildRow(it, opts));
  if (open && !(boardPlugin && isClosed(it))) {
    // description, then children (page view), then comments
    wrap.appendChild(boardPlugin ? boardPlugin.detail(it) : buildDetail(it));
    if (!opts.flat) {
      const cards = buildChildCards(it, opts);
      if (cards) wrap.appendChild(cards);
      wrap.appendChild(buildAddSubtaskBar(it));
    }
    if (!boardPlugin) wrap.appendChild(buildCommentsSection(it));
  } else if (!isClosed(it) && !opts.flat && !OVERLAP_VIEWS.has(state.pageView)) {
    // collapsed → children peek out as folded book pages (cards/tiers modes).
    // In the overlap themes (fold/deck) the stacking itself is the glimpse.
    const pages = buildBookPages(it);
    if (pages) wrap.appendChild(pages);
  }
  return wrap;
}

// collapsed glance: children as "book pages" folding in from the left and
// shrinking. Click a page to open this branch (and that child).
function roleChrome(it, fallback) {
  if (!boardPlugin?.roleIcon) return fallback();
  const nodes = [];
  const icon = boardPlugin.roleIcon(it, effectiveStatus(it));
  if (icon) nodes.push(icon);
  if (it.extra.is_live === true) { const dot=el("span", "task-live-dot"); dot.setAttribute("role", "img"); dot.setAttribute("aria-label", "Agent active"); nodes.push(dot); }
  return nodes;
}

function agentProgressLabel(it, fraction) {
  const descendants = descendantsOf(it.id);
  const done = descendants.length ? descendants.filter(child => child.status === "done").length : (it.status === "done" ? 1 : 0);
  return `${Math.round(fraction * 100)}% · ${done}/${descendants.length || 1}`;
}

function buildBookPages(it) {
  const kids = boardChildren(it.id).sort(goalSort);
  if (!kids.length) return null;
  const stack = el("div", "book-pages");
  const visible = kids.slice(0, BOOK_PAGE_LIMIT);
  visible.forEach((k, idx) => {
    const page = el("div", "book-page");
    page.style.fontSize = `${Math.max(8, 12 - idx * 1.1)}px`;
    page.style.marginLeft = `${idx * 16}px`;
    page.style.opacity = String(Math.max(0.4, 1 - idx * 0.13));
    page.style.zIndex = String(visible.length - idx);
    const st = effectiveStatus(k);
    page.append(
      ...roleChrome(k, () => [el("span", `bp-dot stp-${st}`), buildAbbrev(k)]),
      el("span", "bp-title", k.title || k.id),
      ...(isClosed(k) ? [] : [buildMiniProgress(k)]));
    page.onclick = (e) => {
      e.stopPropagation();
      if (k.status === "done") state.showCompleted.add("parent:" + it.id);
      state.descOpen.add(it.id); state.descOpen.add(k.id); render();
    };
    stack.appendChild(page);
  });
  if (kids.length > visible.length) {
    const more = el("div", "book-page bp-more", `+${kids.length - visible.length} more`);
    more.style.marginLeft = `${visible.length * 16}px`;
    more.style.fontSize = "8px";
    more.onclick = (e) => { e.stopPropagation(); state.descOpen.add(it.id); render(); };
    stack.appendChild(more);
  }
  return stack;
}

// ----- pluggable view registry -----------------------------------------
// Each theme is { glyph, label, desc, render(cont, items, opts, rootKey) }.
// Add a theme by adding an entry here + a CSS block; the toggle + dispatch
// pick it up automatically.
const VIEWS = {
  cards: { glyph: "▤", label: "Cards", render: renderCards,
    desc: "Cards — full nested cards" },
  tiers: { glyph: "≣", label: "Tiers", render: renderTiers,
    desc: "Tiers — indented one-liners, 4 then more" },
  fold: { glyph: "📚", label: "Fold", render: renderFold,
    desc: "Fold — real cards stacked like a book; expand to fan them open" },
  deck: { glyph: "🂠", label: "Deck", render: renderDeck,
    desc: "Deck — real cards stacked like a deck; click a card's title to focus, neighbours zoom out" },
  zoom: { glyph: "🔍", label: "Zoom", render: renderZoomTree,
    desc: "Zoom tree — one line each; a card's children fade out unless it's selected. Click to focus + read its description; click the description to edit." },
  grid: { glyph: "▦", label: "Grid", render: renderGridTree,
    desc: "Grid — each goal is a card; its children show as a subdued multi-column overview. Click a goal to expand its children to full rows." },
  wall: { glyph: "⊞", label: "Wall", render: renderWall,
    desc: "Wall — compact 2-line cards side by side in 2 or 4 columns (⚙ to switch). Title on top, progress + timing below. Drag a card to reposition it." },
};
const PAGE_VIEW_ORDER = ["cards", "tiers", "fold", "deck", "zoom", "grid", "wall"];
const OVERLAP_VIEWS = new Set(["fold", "deck"]); // themes where cards physically overlap
const FOCUS_VIEWS = new Set(["zoom", "grid", "wall"]); // one-card-per-goal focus trees
if (!VIEWS[state.pageView]) state.pageView = "cards"; // drop retired themes (zoom/stack/map)

// Render a list of items (a board section's items, or one card's children) in
// the active page-view theme. `rootKey` scopes the show-more limit.
function renderItemsInMode(host, items, opts = {}, rootKey = "root") {
  const mode = opts.flat || !VIEWS[state.pageView] ? "cards" : state.pageView;
  if (mode === "cards") { renderCards(host, items, opts, rootKey); return; }
  // zoom + grid share the one-card-per-goal structure (the `zt-tree` class)
  const cont = el("div", "pv-cont pv-" + mode + (FOCUS_VIEWS.has(mode) ? " zt-tree" : ""));
  VIEWS[mode].render(cont, items, opts, rootKey);
  host.appendChild(cont);
}

function sprintKey(sprint, group = "current") {
  return `sprint:${sprint.sprint_num}:${group}`;
}

function buildFinishedCard(item) {
  const card = el("div", item.status === "done" ? "finished-card" : "finished-card archived");
  card.dataset.rowId = item.id;
  let scope = null;
  if (boardPlugin) {
    const parent = boardPlugin.parentLink(item); scope = boardPlugin.scopeLabel(item);
    if (parent) card.append(parent);
  }
  const title = item.title || item.id;
  const dot = el("span", "bp-dot stp-" + item.status);
  dot.title = item.status;
  const titleSpan = el("span", "finished-title", title);
  if (boardPlugin) titleSpan.title = title;
  card.append(...roleChrome(item, () => [dot]), titleSpan);
  if (scope) card.append(scope);
  if (boardPlugin) card.append(cardActionButtons(item));
  if (item.status !== "done") card.append(el("small", null, item.status));
  if (boardPlugin?.agentButton) card.append(boardPlugin.estimateControl(item), ...(descOpen(item.id) ? [buildEtaChip(item)] : []), boardPlugin.agentButton(item));
  card.append(buildActionMenu(item, card));
  if (boardPlugin) card.append(boardPlugin.activity(item));
  if (!boardPlugin) card.onclick = event => {
    if (event.target.closest("button, .qa, .estimate-anchor, .zt-edit, .task-description, input, textarea, select, a")) return;
    event.stopPropagation();
    cardClick(item, event);
  };
  if (!boardPlugin) makeActivatable(card, () => cardClick(item), item.status + ": " + title, item.id);
  if (boardPlugin && descOpen(item.id)) card.appendChild(buildSelectedBody(item));
  return card;
}

function renderFinished(host, items, key, opts = {}) {
  if (!items.length) return;
  const list = el("div", "finished-list");
  host.append(list);
  const open = state.showCompleted.has(key);
  const visible = open ? items : items.slice(0, 1);
  for (const item of visible) {
    if (state.pageView === "wall") {
      const branch = el("div", "wall-branch");
      branch.append(buildWallCard(item, opts));
      if (open || items.length === 1 || descendantsOf(item.id).some(child => !isClosed(child))) {
        appendWallChildren(branch, item, opts, 1);
      }
      list.append(branch);
    } else if (FOCUS_VIEWS.has(state.pageView)) {
      list.append(buildFinishedCard(item));
    } else {
      list.append(buildRowWrap(item, opts));
    }
  }
  if (items.length === 1) return;
  const toggle = el("button", "completed-toggle", open ? "Show less ▾" : `+${items.length - 1} more ▸`);
  toggle.type = "button";
  toggle.dataset.group = key;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.onclick = event => {
    event.stopPropagation();
    if (open) state.showCompleted.delete(key);
    else state.showCompleted.add(key);
    render();
    board.querySelector(`.completed-toggle[data-group="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
  };
  list.querySelector(".finished-card > .qa").before(toggle);
}

function renderChildGroups(host, parent, ordered, renderGroup, opts = {}) {
  const work = ordered.filter(item => !isClosed(item));
  if (work.length) renderGroup(work);
  renderFinished(host, ordered.filter(item => item.status === "done").sort(sortDone), "parent:" + parent.id, opts);
  for (const item of ordered.filter(item => ARCHIVE_STATUSES.includes(item.status))) {
    renderFinished(host, [item], null, opts);
  }
}

// expanded view: a card's children, in the active theme, with the guide line.
function buildChildCards(it, opts) {
  const kids = sortGoals(boardChildren(it.id));
  const drafts = state.drafts.filter(d => d.sectionKey === `sub-${it.id}`);
  if (!kids.length && !drafts.length) return null;
  const cont = el("div", "child-cards-wrap");
  for (const d of drafts) cont.appendChild(buildDraftCard(d));
  renderChildGroups(cont, it, kids, group => renderItemsInMode(cont, group, opts, it.id), opts);
  return cont;
}

function showMoreBtn(key, hidden) {
  const more = el("div", "show-more", `Show ${hidden} more`);
  more.onclick = (e) => { e.stopPropagation(); state.showAllKids.add(key); render(); };
  return more;
}

// (cards) full nested cards, each its own collapsible card. 7 then more.
function renderCards(host, items, opts, rootKey) {
  const showAll = state.showAllKids.has(rootKey);
  const visible = showAll ? items : items.slice(0, opts.noLimit ? items.length : CHILD_CARD_LIMIT);
  for (const k of visible) host.appendChild(buildRowWrap(k, opts));
  wireCardDnd(host, items.map(k => k.id)); // full list so a capped "show more" tail keeps its slots
  if (!showAll && items.length > visible.length) host.appendChild(showMoreBtn(rootKey, items.length - visible.length));
}

// "Wall" — compact 2-line cards in 2/4 columns, navigated like the grid: click a
// card to focus it (it becomes the root), its parents show as a breadcrumb above
// to step back, and its children fill the wall. Line 1 = title; line 2 = PIE +
// progress + timing. Drag to reposition (in reorder mode).
function wallColumns() { return !boardPlugin && state.settings.cols === "4" ? 4 : 2; }

function renderWall(host, items, opts, rootKey) {
  const cols = wallColumns();
  const sel = state.selected ? state.items.get(state.selected) : null;
  if (sel) {
    // breadcrumb holds only the ANCESTORS (Goals › parent › …) — the clicked
    // card itself stays focused below, so its (non-leaf) description is editable
    host.appendChild(buildWallCrumb(state.selected));
    const focusWrap = el("div", "wall-focused");
    focusWrap.appendChild(buildWallCard(sel, opts));   // the focused card, prominent
    if (!boardPlugin) focusWrap.appendChild(buildSelectedBody(sel));
    host.appendChild(focusWrap);
    appendWallChildren(host, sel, opts, cols);
    // buildSelectedBody already carries the add bar when it shows the editor (leaf / editing)
    if (!boardPlugin && !isClosed(sel) && !isLeaf(sel) && !state.snEditing.has(sel.id)) host.appendChild(buildAddSubtaskBar(sel));
    return;
  }
  const showAll = state.showAllKids.has(rootKey);
  const visible = showAll ? items : items.slice(0, opts.noLimit ? items.length : CHILD_CARD_LIMIT);
  host.appendChild(buildWallGrid(visible, opts, cols, items.map(k => k.id)));
  if (!showAll && items.length > visible.length) host.appendChild(showMoreBtn(rootKey, items.length - visible.length));
}

function appendWallChildren(host, parent, opts, cols, preview = false) {
  const filter = boardPlugin && (opts.activeFilter || state.activeOnly.has(parent.id));
  const kids = sortGoals(boardChildren(parent.id, filter));
  if (boardPlugin) {
    const draft = state.createDraft?.parent === parent.id;
    if (kids.length || draft) {
      const grid = buildWallGrid(kids, {...opts, preview, activeFilter:filter}, preview ? 1 : 2, null, "parent:" + parent.id);
      if (draft) grid.appendChild(buildTaskDraft());
      host.appendChild(grid);
    }
    return;
  }
  renderChildGroups(host, parent, kids, group => host.appendChild(buildWallGrid(group, opts, cols)), opts);
}

function buildTaskDraft() {
  const draft = state.createDraft;
  const form = el("form", "wall-card task-draft");
  const input = document.createElement("input");
  input.type = "text"; input.required = true; input.maxLength = 120; input.value = draft.title;
  input.placeholder = "Task title"; input.setAttribute("aria-label", "Task title");
  const error = el("span", "task-draft-error", draft.error || ""); error.setAttribute("role", "alert");
  const size = document.createElement("select"); size.setAttribute("aria-label", "Optional size");
  size.add(new Option("Size (default M)", "")); for (const value of TASK_SIZES) size.add(new Option(value, value));
  size.value = draft.size || ""; size.onchange = () => { draft.size = size.value; };
  const date = document.createElement("input"); date.type = "date"; date.setAttribute("aria-label", "Optional end date");
  date.value = draft.etaDate || ""; date.onchange = () => { draft.etaDate = date.value; };
  input.oninput = () => { draft.title = input.value; };
  input.onkeydown = event => {
    event.stopPropagation();
    if (event.key === "Escape") { event.preventDefault(); state.createDraft = null; render(); }
  };
  form.onclick = event => event.stopPropagation();
  form.onsubmit = async event => {
    event.preventDefault(); event.stopPropagation();
    if (draft.saving || !input.value.trim()) return;
    draft.saving = true; input.disabled = true; error.textContent = "";
    try {
      const created = await boardPlugin.saveDraft(input.value.trim(), draft.status, draft.parent, size.value, date.value);
      state.createDraft = null;
      await boardPlugin.refresh();
      applySelection(created.id, {clicked:created.id}); pushSelectionUrl();
    } catch (failure) { draft.saving = false; input.disabled = false; draft.error = failure.message; error.textContent = failure.message; input.focus(); }
  };
  for (const field of [size, date]) field.onkeydown = event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); state.createDraft=null; render(); } };
  form.append(input, size, date, error);
  requestAnimationFrame(() => { if (input.isConnected) input.focus(); });
  return form;
}

function buildWallGrid(list, opts, cols, dndIds, finishedKey) {
  const wall = el("div", "wall wall-c" + cols);
  const done = boardPlugin ? list.filter(item => item.status === "done" && !hasActiveBranch(item)).sort(sortDone) : [];
  const visible = boardPlugin ? list.filter(item => item.status !== "done" || hasActiveBranch(item)) : list;
  const groups = new Map();
  for (const item of done) {
    const key = boardPlugin.domain && finishedKey === "roots" ? (item.parent_id ? "parent:" + item.parent_id : "roots") : finishedKey;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  for (const [key, items] of groups) if (items.length === 1 || state.showCompleted.has(key)) visible.push(...items);
  for (const item of visible) {
    const branch = el("div", "wall-branch");
    const card = buildWallCard(item, opts);
    const parentLink = boardPlugin && isClosed(item) ? card.querySelector(":scope > .task-parent-link") : null;
    if (parentLink) branch.append(parentLink);
    for (const [key, siblings] of groups) if (siblings.length > 1 && state.showCompleted.has(key) && siblings[0] === item) {
      const collapse = el("button", "finished-recollapse"); collapse.innerHTML = svgIcon('<path d="m5 14 7-7 7 7"/>', 14, false);
      collapse.type = "button"; collapse.dataset.group = key;
      collapse.setAttribute("aria-label", "Collapse completed tasks"); collapse.setAttribute("aria-expanded", "true");
      collapse.onclick = event => { event.stopPropagation(); state.showCompleted.delete(key); render(); board.querySelector(`[data-group="${CSS.escape(key)}"]`)?.focus({preventScroll:true}); };
      card.appendChild(collapse);
    }
    branch.appendChild(card);
    if (!opts.preview) appendWallChildren(branch, item, opts, 1, true);
    wall.appendChild(branch);
  }
  for (const [key, group] of groups) {
    if (group.length < 2 || !key) continue;
    const open = state.showCompleted.has(key);
    if (open) continue;
    const toggle = el("button", open ? "finished-recollapse" : "finished-stack");
    toggle.type = "button";
    toggle.dataset.group = key;
    toggle.setAttribute("aria-expanded", String(!!open));
    if (open) toggle.textContent = "Collapse completed tasks";
    else {
      toggle.setAttribute("aria-label", `Expand ${group.length} completed tasks, starting with ${group[0].title || group[0].id}`);
      const front = el("span", "finished-stack-front");
      front.append(...roleChrome(group[0], () => [el("span", "bp-dot stp-done")]), el("span", "finished-stack-title", group[0].title || group[0].id));
      const scope = boardPlugin.scopeLabel(group[0]);
      if (scope) front.append(scope);
      toggle.appendChild(front);
    }
    toggle.onclick = () => {
      if (open) state.showCompleted.delete(key); else state.showCompleted.add(key);
      render();
      board.querySelector(`[data-group="${CSS.escape(key)}"]`)?.focus({preventScroll:true});
    };
    const parent = boardPlugin.parentLink(group[0]);
    if (parent && !open) { const cell = el("div", "wall-branch"); cell.append(parent, toggle); wall.appendChild(cell); }
    else wall.appendChild(toggle);
    if (!open && !opts.preview) {
      const active = group.flatMap(item => boardChildren(item.id, opts.activeFilter)).filter(item => !isClosed(item));
      for (const item of active) {
        const branch = el("div", "wall-branch");
        branch.appendChild(buildWallCard(item, opts));
        if (!opts.preview) appendWallChildren(branch, item, opts, 1, true);
        wall.appendChild(branch);
      }
    }
  }
  // Keep each completed sibling group in the same position when its stack opens.
  for (const [key, group] of groups) {
    if (group.length > 1 && !state.showCompleted.has(key)) {
      const stack = [...wall.children].find(child => child.matches?.(`[data-group="${CSS.escape(key)}"]`) || child.querySelector?.(`.finished-stack[data-group="${CSS.escape(key)}"]`));
      if (stack) wall.append(stack);
    } else {
      for (const item of group) {
        const branch = [...wall.children].find(child => child.querySelector?.(`[data-row-id="${CSS.escape(item.id)}"]`));
        if (branch) wall.append(branch);
      }
    }
  }
  wireCardDnd(wall, dndIds || list.map(k => k.id));
  return wall;
}

// breadcrumb of the focused card's ancestors (Focus › Goal › … ) — click to step up
function buildWallCrumb(selId) {
  const crumb = el("div", "wall-crumb");
  const toRoot = () => { applySelection(null, {}); pushSelectionUrl(); };
  const root = el("span", "wall-crumb-item", boardPlugin ? "Tasks" : "Goals");
  root.onclick = toRoot;
  makeActivatable(root, toRoot);
  crumb.appendChild(root);
  // ancestors only — the focused card itself is shown below, not in the crumb
  for (const aid of ancestorChain(selId)) {
    if (aid === selId) continue;
    const a = state.items.get(aid);
    if (!a) continue;
    crumb.appendChild(el("span", "wall-crumb-sep", "›"));
    const c = el("span", "wall-crumb-item", a.title || a.id);
    c.onclick = () => {
      if (boardPlugin && !boardPlugin.matchesDomain(a)) boardPlugin.navigateDomain("", aid);
      else { applySelection(aid, {}); pushSelectionUrl(); }
    };
    makeActivatable(c, c.onclick);
    crumb.appendChild(c);
  }
  if (boardPlugin && state.items.has(selId)) {
    crumb.appendChild(el("span", "wall-crumb-sep", "›"));
    const current = el("span", "wall-crumb-item on", state.items.get(selId).title || selId);
    current.setAttribute("aria-current", "page");
    crumb.appendChild(current);
  }
  return crumb;
}

function buildWallCard(it, opts = {}) {
  if (isClosed(it)) {
    const card = buildFinishedCard(it);
    if (boardPlugin && opts.preview) {
      const hints = boardChildren(it.id, opts.activeFilter).map(child => child.title || child.id);
      if (hints.length) card.querySelector(".finished-title")?.after(el("span", "task-child-hints", hints.join(" · ")));
    }
    return card;
  }
  const card = el("div", "wall-card");
  card.dataset.rowId = it.id;
  let scope = null;
  if (boardPlugin) {
    const parent = boardPlugin.parentLink(it); scope = boardPlugin.scopeLabel(it);
    if (parent) card.append(parent);
  }
  // line 1: status + abbreviation + title (+ rename) + actions
  const l1 = el("div", "wall-l1");
  const titleWrap = el("div", "title-wrap wall-title-wrap");
  const title = el("span", "row-title wall-title");
  title.appendChild(document.createTextNode(it.title || it.id));
  const pencil = el("span", "title-pencil"); pencil.innerHTML = svgIcon(SVG_PENCIL, 12);
  titleWrap.append(...roleChrome(it, () => [buildAbbrev(it)]), title, pencil);
  if (scope) titleWrap.insertBefore(scope, pencil);
  if (boardPlugin && opts.preview) {
    const hints = boardChildren(it.id, opts.activeFilter).map(child => child.title || child.id);
    if (hints.length) titleWrap.insertBefore(el("span", "task-child-hints", hints.join(" · ")), pencil);
  }
  wireTitleEdit(it, card, titleWrap, title, pencil);
  if (!boardPlugin?.roleIcon) l1.append(el("span", `bp-dot stp-${effectiveStatus(it)}`));
  l1.append(titleWrap, ...(boardPlugin ? [cardActionButtons(it)] : []), buildActionMenu(it, card));
  card.appendChild(l1);
  // line 2: PIE + progress + timing
  const l2 = el("div", "wall-l2");
  l2.append(buildPie(it), buildProgressBar(it));
  if (boardPlugin) { if (descOpen(it.id)) l2.append(buildEtaChip(it)); l2.append(boardPlugin.controls(it)); }
  else l2.append(buildEtaChip(it), buildLogButton(it));
  card.appendChild(l2);
  if (boardPlugin) card.append(boardPlugin.activity(it));
  if (boardPlugin && descOpen(it.id)) card.append(buildSelectedBody(it));
  // the whole card navigates (like grid chips / zoom lines), except its own
  // controls; the title-wrap has its own click (stopPropagation) for edit
  if (!boardPlugin) card.onclick = (e) => {
    if (e.target.closest('input, textarea, button, select, a, .qa-menu, .pie-glasses, .eta-chip, .estimate-anchor, .zt-edit, .task-description, .ubar, .title-wrap, .title-pencil')) return;
    cardClick(it, e);
  };
  if (!boardPlugin) makeActivatable(card, () => cardClick(it), it.title || it.id, it.id);
  return card;
}

// compact one-line node used by tiers
function buildTierLine(k) {
  const line = el("div", "tier-line");
  line.dataset.rowId = k.id; // so addItemInline can find + edit a freshly-added tier line
  const st = effectiveStatus(k);
  line.append(...roleChrome(k, () => [el("span", `bp-dot stp-${st}`), buildAbbrev(k)]), el("span", "tier-title", k.title || k.id));
  line.appendChild(buildMiniProgress(k));
  if (boardChildren(k.id).length) line.appendChild(el("span", "tier-caret", descOpen(k.id) ? "▾" : "▸"));
  line.onclick = (e) => { e.stopPropagation(); toggleDesc(k); };
  makeActivatable(line, () => toggleDesc(k), k.title || k.id, k.id);
  return line;
}

// (tiers) one-liners; first level flat, each deeper level indented. 4 then more.
function renderTiers(cont, items, opts, rootKey) {
  const showAll = state.showAllKids.has(rootKey) || items.some(item => descOpen(item.id));
  const visible = showAll ? items : items.slice(0, TIER_LIMIT);
  for (const k of visible) {
    const node = el("div", "tier-node");
    node.appendChild(buildTierLine(k));
    if (descOpen(k.id)) {
      if (boardPlugin) node.appendChild(boardPlugin.detail(k));
      const subKids = boardChildren(k.id).sort(goalSort);
      const sub = el("div", "tier-children");
      if (subKids.length) renderChildGroups(sub, k, subKids, group => renderTiers(sub, group, opts, k.id), opts);
      else sub.appendChild(el("div", "tier-leaf", "— no subtasks —"));
      node.appendChild(sub);
    }
    cont.appendChild(node);
  }
  if (!showAll && items.length > visible.length) cont.appendChild(showMoreBtn(rootKey, items.length - visible.length));
}

// (fold) REAL cards stacked like a book — each overlaps the one above so only
// its title strip shows; expanding any card (or hovering the stack) fans the
// whole thing open. Click a title strip to open that card.
function renderFold(cont, items, opts) {
  if (items.some(k => descOpen(k.id))) cont.classList.add("fanned");
  items.forEach((k, idx) => {
    const isOpen = descOpen(k.id);
    const card = el("div", "deck-card fold-card" + (isOpen ? " open" : ""));
    card.style.zIndex = String(isOpen ? 999 : idx + 1); // later cards on top → their strip peeks
    card.appendChild(buildRowWrap(k, opts));
    cont.appendChild(card);
  });
}

// (deck) REAL cards stacked like a deck of playing cards — neighbours zoom out
// from the focused card; click a card to bring it into focus.
function renderDeck(cont, items, opts) {
  const focusIdx = items.findIndex(k => descOpen(k.id));
  items.forEach((k, idx) => {
    const isOpen = descOpen(k.id);
    const card = el("div", "deck-card" + (isOpen ? " focus" : ""));
    // distance from the focused card (or from the top, so older ones zoom out
    // even before anything is focused)
    const dist = focusIdx < 0 ? idx : Math.abs(idx - focusIdx);
    if (!isOpen) card.style.setProperty("--dz", String(Math.max(0.55, 1 - dist * 0.06)));
    card.style.zIndex = String(isOpen ? 999 : 200 - dist);
    card.appendChild(buildRowWrap(k, opts));
    cont.appendChild(card);
  });
}

// (zoom) the full tree, one line each, indented per level. A card's children
// are zoomed out (fading by ~the 5th, non-interactive) UNLESS that card is on
// the selected path — then they un-zoom to full size with a smooth transition.
// Clicking a card selects it (shows a read-only description); clicking the
// description opens the editor + comments.
function isClosed(it) { return it.status === "done" || ARCHIVE_STATUSES.includes(it.status); }
function isLeaf(it) { return childrenOf(it.id).length === 0; }

let _ztPrevSelected = null; // selection as of the last completed render (committed in render())
let _ztRenderPrev = null;   // its snapshot for the current render's sections
let _ztOpenSelection = null;
function ztPaths() {
  const selected = state.items.get(state.selected);
  if (state.selected && (!selected || (_ztOpenSelection === selected.id && isClosed(selected)))) {
    if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
    state.selected = selected && !isTopLevel(selected) ? selected.parent_id : null;
    state.snEditing.clear(); _editDraft = null;
    const hash = state.selected ? "#" + encodeURIComponent(state.selected) : "";
    if (location.hash !== hash) history.replaceState({ selected: state.selected }, "", hash || location.pathname + location.search);
  }
  // drop a stale "just collapsed" marker if that card vanished or got closed
  if (state.lastFocused) {
    const f = state.items.get(state.lastFocused);
    if (!f || isClosed(f)) state.lastFocused = null;
  }
  return {
    path: state.selected ? new Set(ancestorChain(state.selected)) : new Set(),
    prevPath: _ztRenderPrev ? new Set(ancestorChain(_ztRenderPrev)) : new Set(),
  };
}
// when a card is selected, hide its siblings (and higher-level cards): at any
// level that holds a card on the selected path, show ONLY that card. The
// selected card's own children carry no path member, so they all stay.
function focusFilterFor(items, pathSet, sel) {
  if (sel && items.some(i => pathSet.has(i.id))) return items.filter(i => pathSet.has(i.id));
  return items;
}
function focusFilter(items, path) { return focusFilterFor(items, path, state.selected); }
// which of `items` were on screen the previous render (same focus rule, prior
// selection) — used to suppress animations on cards that just (re)appeared
function prevShownIds(items, prevPath) {
  return new Set(focusFilterFor(items, prevPath, _ztRenderPrev).map(i => i.id));
}
function renderFocusChildren(host, parent, path, full, renderGroup) {
  const kids = boardChildren(parent.id).sort(byActivityDesc);
  if (path.has(parent.id) && parent.id !== state.selected) {
    renderGroup(focusFilter(kids, path), kids);
    return;
  }
  if (!full) {
    const work = kids.filter(item => !isClosed(item));
    if (work.length) renderGroup(work, kids);
    return;
  }
  renderChildGroups(host, parent, kids, group => renderGroup(group, kids));
}
function renderZoomTree(cont, items, opts) {
  const { path, prevPath } = ztPaths();
  walkZoom(cont, focusFilter(items, path), path, prevPath, true); // top level renders full
}
// `full` = render these items as full cards (buildRow — PIE, tags, progress,
// work-log, actions). The top level and the children of a selected card are
// full; everything else is the small glimpse line.
function walkZoom(host, items, path, prevPath, full) {
  for (const k of items) {
    const sel = state.selected === k.id;
    const node = el("div", "zt-node" + (sel ? " selected" : "") + (state.lastFocused === k.id ? " last-focused" : ""));
    // ancestors of the focused card render "light" (title + progress, dimmed)
    const ancestor = state.selected && state.selected !== k.id && path.has(k.id);
    node.appendChild(isClosed(k) ? buildFinishedCard(k) : ancestor ? buildLightCard(k) : (full ? buildRow(k, {}) : buildZoomLine(k)));
    if (sel) node.appendChild(buildSelectedBody(k)); // selected → read-only desc / editor
    renderFocusChildren(node, k, path, full, (group, kids) => {
      const childFull = path.has(k.id); // children expand to full only on the selected path
      const wasFull = prevPath.has(k.id);
      const growing = childFull && !wasFull;     // children just un-zoomed this render
      const collapsing = !childFull && wasFull;  // children just collapsed this render
      const wasShown = prevShownIds(kids, prevPath); // don't animate cards that just (re)appeared
      const wrap = el("div", "zt-children" + (childFull ? " full" : " zoomed"));
      group.forEach((c, ci) => {
        const cell = el("div", "zt-cell");
        // exponential decay: first child ≈ 2/3, then ~1/3, ~1/7 … so the first
        // two read clearly and the rest fall away to nothing by ~the 5th
        const z = 0.67 * Math.pow(0.47, ci);
        const anim = wasShown.has(c.id);
        if (childFull) {
          // animate growing in only on the render where it became full, from the
          // glimpse size it had a moment ago (so it's continuous)
          if (growing && anim) { cell.classList.add("zt-growing"); cell.style.setProperty("--from", String(z)); }
        } else {
          cell.style.zoom = String(Math.max(z, 0.0001));
          if (z < 0.04) cell.classList.add("zt-gone");
          else if (collapsing && anim) { // shrink back from full into the glimpse (skip the invisible ones)
            cell.classList.add("zt-collapsing");
            cell.style.setProperty("--from", String(Math.min(1 / z, 16)));
          }
        }
        walkZoom(cell, [c], path, prevPath, childFull); // selected card → full children
        wrap.appendChild(cell);
      });
      node.appendChild(wrap);
    });
    host.appendChild(node);
  }
}

// an ancestor on the focus path — light/dimmed, just title + progress, so the
// focused card and its children stand out. Click to step back up to it.
function buildLightCard(k) {
  const line = el("div", "zt-line zt-ancestor");
  line.dataset.rowId = k.id;
  line.append(...roleChrome(k, () => []), el("span", "zt-title", k.title || k.id));
  line.append(buildMiniProgress(k));
  line.onclick = (e) => { e.stopPropagation(); selectCard(k); };
  makeActivatable(line, () => selectCard(k), k.title || k.id, k.id);
  return line;
}

// a simple one-liner for the zoom tree: title (left-aligned) + progress bar.
// Looks like a normal card (border + background), no status accent.
function buildZoomLine(k) {
  const line = el("div", "zt-line");
  line.append(...roleChrome(k, () => []), el("span", "zt-title", k.title || k.id));
  line.append(buildMiniProgress(k));
  line.onclick = (e) => { e.stopPropagation(); selectCard(k); };
  return line;
}

// ---- grid theme: same one-card-per-goal structure, but the glimpse is a
// subdued multi-column grid of all the children (status dot + title + progress)
// instead of the zoom. Selecting a goal expands its children to full rows.
function renderGridTree(cont, items, opts) {
  const { path, prevPath } = ztPaths();
  const shown = focusFilter(items, path);
  walkGrid(cont, shown, path, prevPath, true);
  // drag to reposition goals at the root level (manual sort)
  if (!state.selected) wireCardDnd(cont, shown.map(k => k.id));
}
function walkGrid(host, items, path, prevPath, full) {
  for (const k of items) {
    const sel = state.selected === k.id;
    const node = el("div", "zt-node" + (sel ? " selected" : "") + (state.lastFocused === k.id ? " last-focused" : ""));
    // ancestors of the focused card render "light" (title + progress, dimmed)
    const ancestor = state.selected && state.selected !== k.id && path.has(k.id);
    node.appendChild(isClosed(k) ? buildFinishedCard(k) : ancestor ? buildLightCard(k) : (full ? buildRow(k, {}) : buildZoomLine(k)));
    if (sel) node.appendChild(buildSelectedBody(k));
    renderFocusChildren(node, k, path, full, (group, kids) => {
      const childFull = path.has(k.id);
      if (childFull) {
        // expanded → full rows (recurse), grow in on the transition render
        const growing = !prevPath.has(k.id);
        const wasShown = prevShownIds(kids, prevPath);
        const wrap = el("div", "zt-children full");
        for (const c of group) {
          const grow = growing && wasShown.has(c.id); // don't animate cards that just (re)appeared
          const cell = el("div", "zt-cell" + (grow ? " zt-growing" : ""));
          if (grow) cell.style.setProperty("--from", "0.5");
          walkGrid(cell, [c], path, prevPath, true);
          wrap.appendChild(cell);
        }
        node.appendChild(wrap);
      } else {
        // glimpse → subdued grid of every child, for an at-a-glance overview.
        // fade it in when it appears on de-select (chips can't morph from rows)
        const collapsing = prevPath.has(k.id);
        const grid = el("div", "zt-grid" + (collapsing ? " zt-grid-in" : ""));
        for (const c of group) grid.appendChild(buildGridChip(c));
        node.appendChild(grid);
      }
    });
    host.appendChild(node);
  }
}
// a small subdued chip: status dot + title + mini progress bar
function buildGridChip(k) {
  const chip = el("div", "zt-chip");
  chip.append(
    ...roleChrome(k, () => [el("span", `bp-dot stp-${effectiveStatus(k)}`)]),
    el("span", "zt-chip-title", k.title || k.id),
    ...(isClosed(k) && boardPlugin ? [] : [buildMiniProgress(k)]));
  chip.title = k.title || k.id;
  chip.onclick = (e) => { e.stopPropagation(); selectCard(k); };
  makeActivatable(chip, () => selectCard(k), k.title || k.id, k.id);
  return chip;
}

// the body shown under the SELECTED card: a read-only description (click to
// edit), or the editor + comments when editing.
function buildSelectedBody(it) {
  if (boardPlugin) {
    const body = el("div", "zt-edit");
    body.append(boardPlugin.detail(it), buildAddSubtaskBar(it));
    return body;
  }
  if (isClosed(it)) {
    const body = el("div", "zt-edit");
    const description = buildDescDisplay(it);
    description.onclick = null;
    description.removeAttribute("title");
    if (description.classList.contains("empty")) description.textContent = "(no description)";
    body.append(description, buildCommentsSection(it));
    return body;
  }
  // a leaf has no children to fill the space, so open straight into edit mode
  // (editable description + comments) rather than a near-empty read-only line
  if (state.snEditing.has(it.id) || isLeaf(it)) {
    const box = el("div", "zt-edit");
    box.onclick = (e) => e.stopPropagation();
    box.appendChild(buildDescEditor(it));
    box.appendChild(buildCommentsSection(it));
    box.appendChild(buildAddSubtaskBar(it));
    // render any in-progress "+ Add subtask" drafts (focus trees don't go
    // through buildChildCards, which is where drafts normally materialize)
    for (const d of state.drafts.filter(d => d.sectionKey === `sub-${it.id}`)) box.appendChild(buildDraftCard(d));
    return box;
  }
  const desc = el("div", "zt-desc");
  const full = [(it.summary || "").trim(), (it.notes || "").trim()].filter(Boolean).join(" — ");
  if (full) desc.innerHTML = mdToHtml(full); else desc.textContent = "No description yet — click to add";
  desc.title = "Click to edit description + comments";
  desc.onclick = (e) => {
    if (e.target.tagName === "A") return;
    e.stopPropagation();
    if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
    state.snEditing.clear(); _editDraft = null;
    state.snEditing.add(it.id);
    render();
  };
  return desc;
}

function buildMiniProgress(it) {
  const kids = childrenOf(it.id);
  let frac;
  if (kids.length) {
    const leaves = leafNodesOf(it.id);
    const totalU = leaves.reduce((s, l) => s + effortUnits(l), 0) || 1;
    const doneU = leaves.reduce((s, l) => s + effortUnits(l) * completionFraction(l), 0);
    frac = doneU / totalU;
  } else {
    frac = completionFraction(it);
  }
  const wrap = el("span", "stp-prog");
  const fill = el("div", effectiveStatus(it) === "blocked" ? "stp-fill blk" : "stp-fill");
  fill.style.width = `${Math.round(frac * 100)}%`;
  wrap.appendChild(fill);
  if (boardPlugin) wrap.appendChild(el("span", "mini-label", agentProgressLabel(it, frac)));
  return wrap;
}

function buildRow(it, opts = {}) {
  const row = el("div", "row");
  row.dataset.rowId = it.id;
  let scope = null;
  if (boardPlugin) {
    const parent = boardPlugin.parentLink(it); scope = boardPlugin.scopeLabel(it);
    if (parent) row.append(parent);
  }

  // ---- line 1
  const line1 = el("div", "row-l1");
  if (!boardPlugin) line1.appendChild(buildPie(it));

  const titleWrap = el("div", "title-wrap");
  const title = el("span", "row-title");
  if (isPinned(it)) {
    const pin = el("span", "pin-mark");
    pin.innerHTML = svgIcon(SVG_PIN, 11);
    pin.title = "Pinned to top";
    title.appendChild(pin);
  }
  title.appendChild(document.createTextNode(it.title || it.id));
  title.appendChild(el("span", "rid", it.id));
  const pencil = el("span", "title-pencil");
  pencil.innerHTML = svgIcon(SVG_PENCIL, 12);
  pencil.title = boardPlugin ? "Rename" : "Rename (click the pencil or double-click the title)";
  titleWrap.append(...roleChrome(it, () => [buildAbbrev(it)]), title, pencil);
  if (scope) titleWrap.insertBefore(scope, pencil);
  wireTitleEdit(it, row, titleWrap, title, pencil);
  line1.appendChild(titleWrap);
  if (boardPlugin) line1.appendChild(buildPie(it));

  if (opts.showCrumb && it.parent_id) line1.appendChild(el("span", "parent-crumb", it.parent_id));
  if (opts.sprint && it.sprint != null && it.sprint < opts.sprint.sprint_num) {
    line1.appendChild(el("span", "carry-badge", `carry S${it.sprint}`));
  }
  for (const tag of itemTags(it).slice(0, 2)) {
    const tagEl = el("span", "tag", tag);
    const toggleTag = () => { state.tagFilters.has(tag) ? state.tagFilters.delete(tag) : state.tagFilters.add(tag); render(); };
    tagEl.onclick = (e) => { e.stopPropagation(); toggleTag(); };
    tagEl.tabIndex = -1; // out of the global Tab order, but ←/→ can rove onto it
    tagEl.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); toggleTag(); } };
    line1.appendChild(tagEl);
  }
  if (!boardPlugin) line1.append(buildTagAdd(it));
  if (!boardPlugin || descOpen(it.id)) line1.append(buildEtaChip(it));
  line1.appendChild(buildProgressBar(it));
  line1.appendChild(boardPlugin ? boardPlugin.controls(it) : buildLogButton(it));
  line1.appendChild(buildAgePill(it));
  if (boardPlugin) line1.appendChild(cardActionButtons(it));
  line1.appendChild(buildActionMenu(it, row));
  row.appendChild(line1);
  if (boardPlugin) row.append(boardPlugin.activity(it));

  // only the title expands/collapses — clicking tags, glasses, the bar, etc. does
  // their own thing. (keyboard Enter/Space on the focused card still toggles.)
  if (!boardPlugin) makeActivatable(row, () => cardClick(it), it.title || it.id, it.id);
  return row;
}


function wireTitleEdit(it, row, titleWrap, title, pencil) {
  const edit = (e) => {
    if (e) e.stopPropagation();
    clearTimeout(row._navTimer);
    clearTimeout(titleWrap._clickT);
    titleWrap._clickT = null;
    startTitleEdit(it, title);
  };
  pencil.onclick = edit;
  if (boardPlugin) {
    pencil.tabIndex = 0; pencil.setAttribute("role", "button"); pencil.setAttribute("aria-label", "Rename " + (it.title || it.id));
    pencil.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); edit(event); } };
    return;
  }
  // The title owns its own click handling (stopPropagation keeps the row's nav
  // timer out of it): a lone click drills in after a short window, a second
  // click inside that window edits. This is far more reliable than racing the
  // browser's native dblclick against the row-nav debounce.
  titleWrap.onclick = (e) => {
    e.stopPropagation();
    if (titleWrap._clickT) {
      clearTimeout(titleWrap._clickT);
      titleWrap._clickT = null;
      edit();
    } else {
      titleWrap._clickT = setTimeout(() => { titleWrap._clickT = null; cardClick(it); }, 260);
    }
  };
  titleWrap.ondblclick = (e) => e.preventDefault();
}

function svgIcon(path, sizePx, filled = true) {
  return `<svg width="${sizePx}" height="${sizePx}" viewBox="0 0 24 24"`
    + ` fill="${filled ? "currentColor" : "none"}"`
    + `${filled ? "" : ' stroke="currentColor" stroke-width="2"'}>${path}</svg>`;
}

// a small vertical "glass" that fills bottom-up; `level` of 5 cells are lit
function glass(kind, level, title) {
  const g = el("span", `pie-glass pie-${kind}`);
  for (let i = 5; i >= 1; i--) g.appendChild(el("span", "glass-cell" + (i <= level ? " on" : "")));
  g.title = title;
  return g;
}

function buildAgePill(it) {
  const days = ageDays(it);
  if (days === null) return el("span", "age-pill", "—");
  const pill = el("span", "age-pill", ageLabel(days));
  pill.title = `created ${(it.created_est || "").slice(0, 10)} · ${days} days ago`;
  return pill;
}

// ---------------------------------------------------------------- PIE (§4)

// priority level shown in the P glass: the manual level if set, else the
// derived rank bucketed to 1-5
function priLevel(it) {
  if (boardPlugin) return it.priority_level ?? 3;
  return it.priority_level != null ? Math.min(it.priority_level, 5) : fiveLevel(it.priority_norm || 0);
}

function effortTip(it) {
  if (childrenOf(it.id).length) {
    const r = rolledEffort(it);
    return `Effort — sum of ${boardPlugin ? "task" : "subtask"} effort (${r?.total ?? 0} pts across ${leafNodesOf(it.id).length} leaves)`;
  }
  return "Effort — points of work to finish this task";
}

function buildPie(it) {
  const wrap = el("div", "pie");
  const split = state.settings.pie === "split";
  if (!split && !boardPlugin) wrap.appendChild(el("span", "pie-label", "PIE"));
  const glasses = el("span", "pie-glasses pop-anchor" + (split ? " pie-split" : ""));
  attachPiePopover(glasses, it); // popover appended on click
  paintGlasses(glasses, it);
  wrap.appendChild(glasses);
  return wrap;
}

// (re)paint the P/I/E glass columns inside a .pie-glasses anchor, leaving any
// attached popover in place — lets the picker update the card's glasses live
// without a full board render (which would disturb an open editor / popover)
function paintGlasses(glasses, it) {
  glasses.querySelectorAll(":scope > .pie-pair, :scope > .pie-glass, :scope > .task-ei").forEach(n => n.remove());
  const menu = glasses.querySelector(":scope > .qa-menu"); // keep the popover last (may be null at build)
  if (boardPlugin) {
    const value = taskEI(it);
    const text = Number.isInteger(value.ratio) ? String(value.ratio) : value.ratio.toFixed(2);
    const label = `Impact level ${value.impact}${it.impact == null ? " (default)" : ""}; size ${value.size}; EI ${value.impact} ÷ ${value.level} = ${text}`;
    const display = el("span", "task-ei");
    display.title = label; display.setAttribute("aria-label", label); display.setAttribute("role", "img");
    const ei = el("span", "task-ei-value");
    const parts = text.split("."); ei.append(document.createTextNode("EI " + parts[0]));
    if (parts[1]) ei.appendChild(el("small", "ei-fraction", "." + parts[1]));
    display.append(el("span", "task-priority", `P ${it.priority_level ?? 3}`), ei);
    glasses.insertBefore(display, menu);
    return;
  }
  const split = state.settings.pie === "split";
  const specs = [
    ["p", priLevel(it), `Priority${it.priority_level != null ? ` ${it.priority_level}` : " (auto)"} — click to set`, "P"],
    ["i", Math.min(it.impact || 0, 5), `Impact: ${it.impact ?? "?"}/5`, "I"],
    ["e", effortLevel(it), effortTip(it), "E"],
  ];
  for (const [k, lvl, tip, letter] of specs) {
    let node;
    if (split) { node = el("span", "pie-pair"); node.append(el("span", "pie-letter", letter), glass(k, lvl, tip)); }
    else node = glass(k, lvl, tip);
    glasses.insertBefore(node, menu);
  }
}

function attachPiePopover(anchor, it) {
  attachPopover(anchor, (menu) => {
    menu.classList.add("pie-pop");
    renderPiePopBody(menu, it, anchor);
  });
}

// One minimal view: three glasses. Click anywhere on a glass to set its
// fullness to that height. The popover STAYS OPEN (set P, I and E in one go);
// each set persists and repaints the card's glasses in place — no full render,
// so an open editor / other popover isn't disturbed.
function renderPiePopBody(menu, it, anchor) {
  menu.innerHTML = "";
  if (boardPlugin) {
    const set = async (field, value) => {
      if (menu._piePending) return;
      const previous = it[field]; it[field] = value; paintGlasses(anchor, it);
      menu._piePending = true;
      for (const control of menu.querySelectorAll(".glass-cell-big")) control.disabled = true;
      try { await boardPlugin.update({id:it.id, [field]:value}); menu._pieDirty = true; }
      catch (error) { it[field] = previous; }
      finally {
        menu._piePending = false;
        if (anchor.isConnected) paintGlasses(anchor, it);
        if (menu.isConnected) renderPiePopBody(menu, it, anchor);
        if (menu._pieClosed) refreshClosedPie(menu);
      }
    };
    const cols = el("div", "glass-cols");
    const effort = taskEI(it);
    cols.append(glassCol("p", "P", it.priority_level ?? 3, true, String(it.priority_level ?? 3), "Priority", level => set("priority_level", level)),
      glassCol("i", "I", effort.impact, true, String(it.impact ?? 3), "Impact", level => set("impact", level)),
      glassCol("e", "E", effort.level, true, effort.size, "Effort", level => set("size", TASK_SIZES[level - 1])));
    menu.appendChild(cols);
    const done = el("button", "btn btn-accent btn-sm pie-done", "Done");
    done.type = "button";
    done.onclick = event => { event.stopPropagation(); closeQaMenus(); };
    menu.appendChild(done);
    return;
  }
  const repaint = () => { renderPiePopBody(menu, it, anchor); if (anchor) paintGlasses(anchor, it); };
  const set = (field, value) => {
    const prev = it[field];
    it[field] = value;             // optimistic
    repaint();
    saveItem({ id: it.id, [field]: value }).catch(() => { it[field] = prev; repaint(); }); // roll back on failure
  };
  const hasKids = childrenOf(it.id).length > 0;
  const cols = el("div", "glass-cols");
  cols.appendChild(glassCol("p", "P", priLevel(it), true,
    it.priority_level != null ? `${it.priority_level}` : "auto",
    "Priority — set how urgent this is (1–5)",
    (lvl) => set("priority_level", lvl)));
  cols.appendChild(glassCol("i", "I", Math.min(it.impact || 0, 5), true,
    it.impact ? `${it.impact}` : "—",
    "Impact — how much this moves the needle (1–5)",
    (lvl) => set("impact", lvl)));
  cols.appendChild(glassCol("e", "E", effortLevel(it), !hasKids,
    hasKids ? `${rolledEffort(it)?.total ?? 0}` : (it.effort ? `${it.effort}` : "—"),
    effortTip(it),
    (lvl) => set("effort", EFFORT_LEVEL_TO_PTS[lvl])));
  menu.appendChild(cols);
  const done = el("button", "btn btn-accent btn-sm pie-done", "Done");
  done.onclick = (e) => { e.stopPropagation(); closeQaMenus(); };
  menu.appendChild(done);
}

function glassCol(kind, label, level, editable, valueText, labelTip, onSet) {
  const col = el("div", "glass-col");
  const k = el("div", `glass-k pie-${kind}`, label);
  if (labelTip) k.title = labelTip;
  col.appendChild(k);
  const g = el("div", `pie-glass-big pie-${kind}` + (editable ? " editable" : ""));
  if (labelTip) g.title = labelTip;
  const cells = [];
  for (let i = 5; i >= 1; i--) {
    const cell = el(boardPlugin && editable ? "button" : "div", "glass-cell-big" + (i <= level ? " on" : ""));
    if (boardPlugin && editable) {
      cell.type = "button";
      const tip = `${labelTip} level ${i}` + (kind === "e" ? ` (${TASK_SIZES[i-1]})` : "");
      cell.setAttribute("aria-label", tip); cell.title = tip;
    }
    cell._lvl = i;
    if (editable) {
      cell.onmouseenter = () => cells.forEach(c => c.classList.toggle("preview", c._lvl <= i && c._lvl > level));
      cell.onclick = (e) => { e.stopPropagation(); onSet(i); }; // popover stays open until Done/click-away
    }
    cells.push(cell);
    g.appendChild(cell);
  }
  if (editable) g.onmouseleave = () => cells.forEach(c => c.classList.remove("preview"));
  col.appendChild(g);
  col.appendChild(el("div", "glass-v", valueText));
  return col;
}

// ---------------------------------------------------------------- popovers

function refreshClosedPie(menu) {
  if (!menu._pieDirty || menu._piePending) return;
  menu._pieDirty = false;
  setTimeout(() => boardPlugin.refresh(true), 0);
}

function closeQaMenus() {
  for (const menu of document.querySelectorAll(".qa-menu")) {
    if (boardPlugin && (menu.classList.contains("pie-pop") || menu.classList.contains("estimate-pop"))) menu._pieClosed = true;
    menu.remove();
    if (boardPlugin && menu._pieClosed) refreshClosedPie(menu);
  }
}

function attachPopover(anchor, build) {
  anchor.onclick = (e) => {
    e.stopPropagation();
    const existing = anchor.querySelector(".qa-menu");
    closeQaMenus();
    if (existing) return;
    const menu = el("div", "qa-menu pop");
    menu.onclick = (ev) => ev.stopPropagation();
    build(menu);
    anchor.appendChild(menu);
    if (menu._onOpen) menu._onOpen();
  };
}

function attachTimeLogPopover(anchor, it) {
  attachPopover(anchor, (menu) => {
    menu.classList.add("timelog-pop");
    const grid = el("div", "timelog");

    grid.appendChild(el("div", "tl-title", it.title || it.id));

    const big = el("div", "tl-big");
    const done = document.createElement("input");
    done.type = "number"; done.min = 0; done.className = "tl-done";
    done.value = it.effort_done ?? 0;
    const slash = el("span", "tl-slash", "/");
    const total = document.createElement("input");
    total.type = "number"; total.min = 1; total.className = "tl-est";
    total.value = it.effort ?? ""; total.placeholder = "?";
    big.append(done, slash, total, el("span", "tl-unit", "pts"));
    grid.appendChild(big);

    const previewBar = el("div", "tl-preview");
    const previewFill = el("div", "tl-preview-fill");
    previewBar.appendChild(previewFill);
    grid.appendChild(previewBar);
    const pctLabel = el("div", "tl-pct");
    grid.appendChild(pctLabel);

    const updatePreview = () => {
      const d = parseInt(done.value) || 0, t = parseInt(total.value) || 0;
      const frac = t > 0 ? Math.min(d / t, 1) : 0;
      previewFill.style.width = `${frac * 100}%`;
      pctLabel.textContent = t > 0 ? `${Math.round(frac * 100)}% · ${Math.max(t - d, 0)} pts left` : "set an estimate";
    };

    const quick = el("div", "tl-quick");
    for (const pts of [1, 2, 3, 5, 8, 13]) {
      const b = el("button", null, `+${pts}`);
      b.title = `Log ${pts} more point${pts === 1 ? "" : "s"}`;
      b.onclick = () => { done.value = (parseInt(done.value) || 0) + pts; updatePreview(); updateBtnLabel(); };
      quick.appendChild(b);
    }
    grid.appendChild(quick);

    const logBtn = el("button", "tl-logbtn");
    const updateBtnLabel = () => {
      const prev = it.effort_done || 0;
      const next = parseInt(done.value) || 0;
      const delta = next - prev;
      logBtn.textContent = delta > 0 ? `✓ Log ${delta} point${delta === 1 ? "" : "s"}`
        : delta < 0 ? `↶ Undo ${-delta}`
        : "Save";
    };
    done.oninput = total.oninput = () => { updatePreview(); updateBtnLabel(); };
    updatePreview(); updateBtnLabel();

    logBtn.onclick = async () => {
      const spot = spotOf(anchor); // capture before closeQaMenus + re-render detach it
      const prevDone = it.effort_done || 0;
      const nextDone = done.value === "" ? null : parseInt(done.value);
      const nextTotal = total.value === "" ? null : parseInt(total.value);
      const delta = (nextDone ?? 0) - prevDone;
      closeQaMenus();
      const patch = { id: it.id, effort_done: nextDone, effort: nextTotal };
      const wasNotStarted = it.status !== "in_progress" && it.status !== "done";
      if (wasNotStarted && delta > 0) {
        patch.status = "in_progress";
        patch.started_date = it.started_date || todayIso();
      }
      const wouldComplete = nextTotal && nextDone != null && nextDone >= nextTotal && it.status !== "done";
      if (wouldComplete) { patch.status = "done"; patch.done_date = todayIso(); }
      await patchAndRefresh(patch);
      if (delta > 0 || wouldComplete) {
        const newPct = nextTotal ? Math.round((nextDone / nextTotal) * 100) : 0;
        const msg = wouldComplete ? `🎉 Complete!` : `<b>+${delta}</b> · ${newPct}% done`;
        celebrate(spot, msg, wouldComplete ? 70 : (newPct % 25 === 0 && newPct > 0 ? 44 : 20));
      }
    };
    grid.appendChild(logBtn);
    menu.appendChild(grid);
    setTimeout(() => { done.focus(); done.select(); }, 30);
  });
}

function buildTagAdd(it) {
  const add = el("span", "tag-add", "＋");
  add.title = "Add a tag";
  add.onclick = (e) => {
    e.stopPropagation();
    const input = document.createElement("input");
    input.className = "tag-add-input";
    input.placeholder = "tag…";
    input.setAttribute("autocomplete", "off");
    input.onclick = (ev) => ev.stopPropagation();
    input.onkeydown = async (ev) => {
      ev.stopPropagation();
      if (ev.key === "Enter") {
        const v = input.value.trim().replace(/[,#]/g, "");
        const tags = itemTags(it);
        if (v && !tags.includes(v)) await patchAndRefresh({ id: it.id, tags: [...tags, v].join(",") });
        else render();
      } else if (ev.key === "Escape") render();
    };
    input.onblur = () => render();
    add.replaceWith(input);
    input.focus();
  };
  return add;
}

function buildEtaChip(it) {
  const chip = el("span", "eta-chip pop-anchor" + (it.eta_date ? " has-eta" : ""));
  chip.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24">${SVG_CAL}</svg>`
    + `<span>${it.eta_date ? it.eta_date.slice(5) : boardPlugin ? "" : "—"}</span>`;
  chip.title = it.eta_date ? `ETA ${it.eta_date} — click to change` : "No ETA — click to set";
  if (boardPlugin) { chip.tabIndex=0; chip.setAttribute("role", "button"); chip.setAttribute("aria-label", chip.title); chip.onkeydown=event=>{ if (event.key==="Enter" || event.key===" ") { event.preventDefault(); event.stopPropagation(); chip.click(); } }; }
  attachPopover(chip, (menu) => {
    const row = el("div", "pop-row");
    const input = document.createElement("input");
    input.type = "date";
    input.value = it.eta_date || "";
    input.style.width = "150px";
    if (boardPlugin) {
      const showPicker = () => {
        if (typeof input.showPicker === "function") {
          try { input.showPicker(); } catch (error) { if (!(error instanceof DOMException) || !["NotAllowedError", "InvalidStateError"].includes(error.name)) throw error; }
        }
      };
      input.onclick = event => { event.stopPropagation(); showPicker(); };
      menu._onOpen = showPicker;
    }
    const save = async value => {
      input.disabled = clear.disabled = true;
      try { await patchAndRefresh({ id: it.id, eta_date: value }); closeQaMenus(); }
      catch (error) { message.textContent = error.message; input.disabled = clear.disabled = false; }
    };
    input.onchange = () => save(input.value || null);
    const clear = el("button", "btn btn-sm", "Clear");
    clear.onclick = event => { event.stopPropagation(); save(null); };
    const message = el("div", "eta-error"); message.setAttribute("role", "alert");
    row.append(input, clear);
    menu.append(row, message);
    setTimeout(() => {
      input.focus();
      if (!boardPlugin && typeof input.showPicker === "function") {
        try { input.showPicker(); } catch (e) { /* user gesture required in some browsers */ }
      }
    }, 30);
  });
  return chip;
}

function spotOf(node) {
  const r = node.getBoundingClientRect();
  return { cx: r.left + r.width / 2, cy: r.top + r.height / 2 };
}

// `target` may be a live DOM node OR a {cx,cy} captured before an await —
// callers that re-render must capture the spot first, since render() detaches
// the original node (a detached node's rect is all-zero → confetti at 0,0).
function celebrate(target, msgHtml, particleCount = 18) {
  const toast = el("div", "toast");
  toast.innerHTML = msgHtml;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 1850);
  const spot = target && typeof target.getBoundingClientRect === "function"
    ? spotOf(target) : (target || { cx: window.innerWidth / 2, cy: window.innerHeight / 2 });
  const cx = spot.cx, cy = spot.cy;
  const palette = ["#4ade80", "#6c8cff", "#fbbf24", "#22d3ee", "#c084fc", "#ff9a3c"];
  for (let i = 0; i < particleCount; i++) {
    const p = el("div", "confetti");
    p.style.left = `${cx}px`; p.style.top = `${cy}px`;
    p.style.background = palette[i % palette.length];
    const angle = (Math.PI * 2 * i) / particleCount + Math.random() * 0.4;
    const vel = 60 + Math.random() * 90;
    p.style.setProperty("--dx", `${Math.cos(angle) * vel}px`);
    p.style.setProperty("--dy", `${Math.sin(angle) * vel - 50}px`);
    document.body.appendChild(p);
    setTimeout(() => p.remove(), 950);
  }
}

function doneAllowed(it) {
  // §7 — Done only once logged effort meets the estimate; no estimate → free
  if (!it.effort) return true;
  return (it.effort_done ?? 0) >= it.effort;
}

function buildActionMenu(it, row) {
  const qa = el("div", "qa");
  if (boardPlugin && !boardPlugin.actions(it).length) return qa;
  const hasKids = childrenOf(it.id).length > 0;
  const handle = el("button", "qa-handle");
  if (boardPlugin) { handle.textContent = "…"; handle.setAttribute("aria-label", "Task actions"); }
  else handle.innerHTML = svgIcon(SVG_GRIP, 15);
  handle.title = "Actions";

  const action = (menu, label, fn) => {
    const b = el("button", null, label);
    b.onclick = async (ev) => { ev.stopPropagation(); closeQaMenus(); await fn(); };
    menu.appendChild(b);
  };
  const sub = (menu, label, builder) => {
    const b = el("button", null, label);
    b.onclick = (ev) => { ev.stopPropagation(); builder(menu); };
    menu.appendChild(b);
  };
  const back = (menu) => {
    const b = el("button", "qa-back", "‹ back");
    b.onclick = (ev) => { ev.stopPropagation(); renderMain(menu); };
    menu.appendChild(b);
  };

  const renderMain = (menu) => {
    menu.innerHTML = "";
    if (boardPlugin) {
      for (const [label, run] of boardPlugin.actions(it)) action(menu, label, run);
      return;
    }
    if (it.status !== "in_progress" && it.status !== "done")
      action(menu, "▶ Start now", () =>
        patchAndRefresh({ id: it.id, status: "in_progress", started_date: it.started_date || todayIso() }));
    if (!hasKids && it.effort && it.status !== "done" && (it.effort_done ?? 0) < it.effort)
      action(menu, `+1 point done (${it.effort_done ?? 0}/${it.effort})`, () =>
        patchAndRefresh({ id: it.id, effort_done: (it.effort_done ?? 0) + 1 }));
    if (!hasKids && it.status !== "done" && doneAllowed(it))
      action(menu, "✓ Done today", () =>
        patchAndRefresh({ id: it.id, status: "done", done_date: todayIso(),
                          ...(it.effort ? { effort_done: it.effort } : {}) }));
    action(menu, isPinned(it) ? "📌 Unpin" : "📌 Pin to top", () =>
      patchAndRefresh({ id: it.id, priority: isPinned(it) ? null : "P0" }));
    if (it.status === "blocked")
      action(menu, "Unblock", () =>
        patchAndRefresh({ id: it.id, status: it.started_date ? "in_progress" : "backlog",
                          blocked_by: null, blocked_note: null }));
    else sub(menu, "⛔ Block…", renderBlock);
    sub(menu, "↪ Move…", renderMove);
    sub(menu, "🔗 Depends on…", renderDeps);
    menu.appendChild(el("div", "qa-sep"));
    for (const [label, status] of [["→ Backlog", "backlog"], ["→ Icebox", "icebox"], ["→ Archive", "deprecated"]]) {
      if (it.status === status) continue;
      action(menu, label, () => patchAndRefresh({ id: it.id, status }));
    }
  };

  const renderBlock = (menu) => {
    menu.innerHTML = ""; back(menu);
    const inp = document.createElement("input");
    inp.className = "qa-input"; inp.placeholder = "blocked by id, or a reason…";
    inp.setAttribute("list", "all-ids");
    inp.onclick = (e) => e.stopPropagation();
    inp.onkeydown = async (e) => {
      e.stopPropagation();
      if (e.key !== "Enter") return;
      const v = inp.value.trim(); const isId = state.items.has(v);
      closeQaMenus();
      await patchAndRefresh({ id: it.id, status: "blocked", blocked_by: isId ? v : null, blocked_note: isId ? null : (v || null) });
    };
    menu.appendChild(inp);
    setTimeout(() => inp.focus(), 20);
  };

  const renderMove = (menu) => {
    menu.innerHTML = ""; back(menu);
    const f = el("div", "qa-fields");
    f.appendChild(el("label", null, "Move to parent"));
    const pin = document.createElement("input");
    pin.className = "qa-input"; pin.value = it.parent_id || ""; pin.placeholder = "none (top-level goal)";
    pin.setAttribute("list", "all-ids"); pin.onclick = (e) => e.stopPropagation();
    pin.onchange = async () => { closeQaMenus(); await patchAndRefresh({ id: it.id, parent_id: pin.value.trim() || null }); };
    f.appendChild(pin);
    if (state.sprints.length) {
      f.appendChild(el("label", null, "Move to sprint"));
      const sel = document.createElement("select");
      sel.className = "qa-input"; sel.onclick = (e) => e.stopPropagation();
      for (const [v, t] of sprintOptions()) {
        const o = el("option", null, t); o.value = v;
        if (String(it.sprint ?? "") === v) o.selected = true;
        sel.appendChild(o);
      }
      sel.onchange = async () => { closeQaMenus(); await patchAndRefresh({ id: it.id, sprint: sel.value === "" ? null : sel.value }); };
      f.appendChild(sel);
    }
    menu.appendChild(f);
    setTimeout(() => pin.focus(), 20);
  };

  const renderDeps = (menu) => {
    menu.innerHTML = ""; back(menu);
    menu.appendChild(buildDepsEditor(it));
  };

  handle.onclick = (e) => {
    e.stopPropagation();
    const existing = qa.querySelector(".qa-menu");
    closeQaMenus();
    if (existing) return;
    const menu = el("div", "qa-menu");
    menu.onclick = (ev) => ev.stopPropagation();
    renderMain(menu);
    qa.appendChild(menu);
  };
  qa.appendChild(handle);
  return qa;
}

// ---------------------------------------------------------------- progress bar (§5)

function rolledEffort(it) {
  const leaves = leafNodesOf(it.id);
  if (!leaves.length) return null;
  const total = leaves.reduce((s, l) => s + (l.effort || 0), 0);
  const done = leaves.reduce((s, l) => s + Math.min(l.effort_done || 0, l.effort || 0), 0);
  return { total, done, leafCount: leaves.length };
}

function effortTier(iso) {
  const d = daysBetween(iso);
  if (d === null) return null;
  if (d <= 0) return "today";
  if (d <= 3) return "d3";
  if (d <= 7) return "d7";
  return "ancient";
}

function leafRecency(it) {
  // most-recent burn date for this leaf
  return it.last_effort_date || null;
}

function parentRecency(it) {
  const dates = leafNodesOf(it.id).map(leafRecency).filter(Boolean);
  return dates.length ? dates.sort().slice(-1)[0] : null;
}

function buildProgressBar(it) {
  const wrap = el("div", "ubar-wrap");
  const kids = childrenOf(it.id);
  const barEl = el("div", "ubar");
  const counts = el("span", "ubar-counts");

  if (kids.length) {
    buildParentBar(it, barEl, counts);
  } else if (ARCHIVE_STATUSES.includes(it.status)) {
    barEl.appendChild(el("div", "retired-mark"));
    counts.textContent = it.status === "deprecated" ? "dep" : "abnd";
    barEl.title = `retired: ${it.status}`;
  } else {
    buildLeafBar(it, barEl, counts);
  }
  if (boardPlugin) wrap.append(barEl);
  else wrap.append(barEl, counts);
  if (boardPlugin && barEl.querySelector(".block-mark")) {
    const reason = it.extra.pending_follow_up ? "Blocked: pending follow-up" : (it.depends_on ? "Blocked by dependency: " + it.depends_on : "Blocked");
    const progress = barEl.querySelector(".ubar-label")?.textContent || "";
    barEl.title = [reason, progress].filter(Boolean).join(" · ");
    barEl.setAttribute("role", "img"); barEl.setAttribute("aria-label", barEl.title);
  }
  return wrap;
}

// log-progress control (leaf, not done). Click → a small dropdown popover
// (PIE-style): type the points you accomplished + ✓/Enter. Keeps the confetti.
function buildLogButton(it) {
  if (childrenOf(it.id).length || isClosed(it)) return el("span", "log-slot");
  const btn = el("button", "log-btn");
  btn.innerHTML = svgIcon(SVG_STOPWATCH, 15);
  btn.title = "Log progress";
  attachLogPopover(btn, it);
  return btn;
}
function attachLogPopover(anchor, it) {
  attachPopover(anchor, (menu) => {
    menu.classList.add("log-pop");
    const cur = it.effort_done || 0;
    menu.appendChild(el("div", "log-pop-title",
      `Log progress${it.effort ? ` · ${cur}/${it.effort} pts` : cur ? ` · ${cur} pts` : ""}`));

    let amount = 1;
    const chips = [];
    const inp = document.createElement("input");
    inp.type = "number"; inp.className = "log-amt";
    const submit = () => { const spot = spotOf(anchor); closeQaMenus(); if (amount) logEffort(it, amount, spot); };
    const sync = () => { inp.value = String(amount); chips.forEach(([b, n]) => b.classList.toggle("on", n === amount)); };
    inp.oninput = () => { amount = parseInt(inp.value) || 0; chips.forEach(([b, n]) => b.classList.toggle("on", n === amount)); };
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === "Enter") { e.preventDefault(); submit(); } };

    // − [amount] +  (minus supported, for corrections)
    const step = el("div", "log-step");
    const mk = (sym, d, t) => { const b = el("button", "log-step-btn", sym); b.title = t; b.onclick = (e) => { e.stopPropagation(); amount += d; sync(); }; return b; };
    step.append(mk("−", -1, "Less"), inp, mk("+", 1, "More"));
    menu.appendChild(step);

    // selectable quick amounts (click to choose, then Done)
    const quick = el("div", "log-quick");
    for (const n of [1, 2, 3, 5, 8]) {
      const b = el("button", null, String(n));
      b.onclick = (e) => { e.stopPropagation(); amount = n; sync(); };
      quick.appendChild(b); chips.push([b, n]);
    }
    menu.appendChild(quick);
    sync();

    // Done — checks the progress in, like the description editor's Done
    const done = el("button", "btn btn-accent btn-sm log-done", "Done");
    done.onclick = (e) => { e.stopPropagation(); submit(); };
    menu.appendChild(done);

    // reversible history — each past burn can be unapplied (logs the reverse,
    // which itself becomes a new entry on top)
    const burns = (it.effort_events || []).filter(ev => ev.kind === "burn").slice().reverse();
    if (burns.length) {
      const hist = el("div", "log-hist");
      hist.appendChild(el("div", "log-hist-head", "History"));
      for (const ev of burns.slice(0, 6)) {
        const row = el("div", "log-hist-row");
        row.append(
          el("span", "log-hist-date", (ev.est || ev.date || "").slice(5, 16).replace("T", " ")), // MM-DD HH:MM
          el("span", "log-hist-delta" + (ev.delta < 0 ? " neg" : ""), (ev.delta > 0 ? "+" : "") + ev.delta));
        const undo = el("button", "log-hist-undo", "↩");
        undo.title = `Unapply (log ${ev.delta > 0 ? -ev.delta : "+" + (-ev.delta)})`;
        undo.onclick = (e) => { e.stopPropagation(); const spot = spotOf(anchor); closeQaMenus(); logEffort(it, -ev.delta, spot); };
        row.appendChild(undo);
        hist.appendChild(row);
      }
      menu.appendChild(hist);
    }
    setTimeout(() => { inp.focus(); inp.select(); }, 30);
  });
}
// add `delta` points to a leaf's effort_done, starting/completing it as needed
async function logEffort(it, delta, spot) {
  const prevDone = it.effort_done || 0;
  const nextDone = Math.max(0, prevDone + delta); // minus can correct, never below 0
  if (nextDone === prevDone) { if (spot) celebrate(spot, "nothing to undo", 0); return; } // clamped no-op
  const total = it.effort ?? null;
  const patch = { id: it.id, effort_done: nextDone };
  if (delta > 0 && it.status !== "in_progress" && it.status !== "done") {
    patch.status = "in_progress"; patch.started_date = it.started_date || todayIso();
  }
  // only an upward crossing completes — a subtraction/correction never re-completes
  const wouldComplete = delta > 0 && total && nextDone >= total && it.status !== "done";
  if (wouldComplete) { patch.status = "done"; patch.done_date = todayIso(); }
  await patchAndRefresh(patch);
  // celebrate progress, never a correction (no misleading "+-N" / confetti on a decrease)
  if (spot && (delta > 0 || wouldComplete)) celebrate(spot, wouldComplete ? "🎉 Complete!" : `<b>+${delta}</b>`, wouldComplete ? 70 : 24);
}

function buildParentBar(it, barEl, counts) {
  const leaves = leafNodesOf(it.id);
  const allDesc = descendantsOf(it.id);
  const totalU = leaves.reduce((s, l) => s + effortUnits(l), 0) || 1;
  const doneU = leaves.reduce((s, l) => s + effortUnits(l) * completionFraction(l), 0);
  const inflightU = leaves.filter(l => INFLIGHT_STATUSES.includes(l.status))
    .reduce((s, l) => s + effortUnits(l) * (1 - completionFraction(l)), 0);
  // only the UN-done portion of a blocked leaf — its done portion is already in
  // doneU, so counting full units here would over-fill the bar past 100%
  const blockedU = leaves.filter(l => effectiveStatus(l) === "blocked")
    .reduce((s, l) => s + effortUnits(l) * (1 - completionFraction(l)), 0);
  const tier = parentRecency(it) ? effortTier(parentRecency(it)) : null;
  for (const [seg, units] of [["seg-done", doneU], ["seg-inflight", inflightU], ["seg-blocked", blockedU]]) {
    if (units <= 0) continue;
    const div = el("div", seg + (seg === "seg-inflight" && tier === "ancient" ? " ancient" : ""));
    div.style.width = `${(units / totalU) * 100}%`;
    barEl.appendChild(div);
  }
  if (it.status === "blocked") barEl.appendChild(el("div", "block-mark"));
  if (tier === "ancient" && doneU < totalU) barEl.appendChild(ancientMark(parentRecency(it)));
  const pct = Math.round((doneU / totalU) * 100);
  const leftU = Math.round(totalU - doneU);
  // no ETA here — the ETA chip sits right beside the bar
  barEl.appendChild(el("span", "ubar-label", boardPlugin ? agentProgressLabel(it, doneU / totalU) : `${pct}% · ${leftU}u left`));
  const nDone = allDesc.filter(d => d.status === "done").length;
  const nFlight = allDesc.filter(d => INFLIGHT_STATUSES.includes(d.status)).length;
  const nBlock = allDesc.filter(d => effectiveStatus(d) === "blocked").length;
  counts.innerHTML = `<span class="c-done">${nDone}✓</span>`
    + (nFlight ? ` <span class="c-flight">${nFlight}⚡</span>` : "")
    + (nBlock ? ` <span class="c-block">${nBlock}⛔</span>` : "")
    + ` /${allDesc.length}`;
  barEl.title = boardPlugin ? `${pct}% done (effort-weighted)` : `${pct}% done (effort-weighted: ${doneU.toFixed(1)}/${totalU} pts across ${leaves.length} leaf tasks). ${leftU} points remaining.`;
}

function ancientMark(iso) {
  const m = el("span", "ancient-mark", "⏳");
  m.title = `untouched ${ageLabel(daysBetween(iso))} — getting stale`;
  return m;
}

function buildLeafBar(it, barEl, counts) {
  const st = effectiveStatus(it);
  const frac = completionFraction(it);
  const tier = effortTier(leafRecency(it));
  const burns = (it.effort_events || []).filter(e => e.kind === "burn" && e.delta > 0);
  const scopes = (it.effort_events || []).filter(e => e.kind === "scope");

  if (it.status === "done") {
    const div = el("div", "seg-done");
    div.style.width = "100%";
    barEl.appendChild(div);
  } else if (frac > 0 && it.effort && burns.length) {
    // progressive layered segments — each day's logged effort, recent = brighter
    let acc = 0;
    for (const e of burns) {
      // clamp to the real completion fraction, not 100% — positive-only burns
      // can sum past net effort_done if it was lowered then re-raised
      const w = Math.min(e.delta / it.effort, Math.max(frac - acc, 0));
      if (w <= 0) continue;
      const seg = el("div", "seg-eff" + (effortTier(e.date) === "ancient" ? " ancient" : ""));
      seg.style.width = `${w * 100}%`;
      seg.style.opacity = String(TIER_OPACITY[effortTier(e.date)] ?? 0.7);
      seg.title = `${e.delta > 0 ? "+" : ""}${e.delta} on ${e.date}`;
      barEl.appendChild(seg);
      acc += w;
    }
    if (acc < frac) {
      const seg = el("div", "seg-eff" + (tier === "ancient" ? " ancient" : ""));
      seg.style.width = `${(frac - acc) * 100}%`;
      seg.style.opacity = String(TIER_OPACITY[tier] ?? 0.5);
      barEl.appendChild(seg);
    }
  } else if (frac > 0) {
    const seg = el("div", "seg-eff" + (tier === "ancient" ? " ancient" : ""));
    seg.style.width = `${frac * 100}%`;
    // unknown recency (no recorded burn) should read muted, not vibrant "today"
    seg.style.opacity = String(TIER_OPACITY[tier] ?? 0.6);
    barEl.appendChild(seg);
  }

  if (st === "blocked") barEl.appendChild(el("div", "block-mark"));
  if (tier === "ancient" && st !== "done" && frac > 0) barEl.appendChild(ancientMark(leafRecency(it)));

  // scope-change tail (recent estimate revision)
  const recentScope = scopes.filter(s => (daysBetween(s.date) ?? 999) <= 30).slice(-1)[0];
  if (recentScope) {
    const sign = recentScope.delta > 0 ? "+" : recentScope.delta < 0 ? "−" : "=";
    const cls = recentScope.delta > 0 ? "grew" : recentScope.delta < 0 ? "shrunk" : "same";
    const tail = el("div", `scope-tail ${cls}`, sign);
    tail.title = `estimate ${recentScope.delta > 0 ? "grew" : recentScope.delta < 0 ? "shrank" : "unchanged"}`
      + ` by ${Math.abs(recentScope.delta)} on ${recentScope.date}`;
    barEl.appendChild(tail);
  }

  let label = boardPlugin ? agentProgressLabel(it, frac) : "";
  if (!boardPlugin) {
    if (it.effort && it.effort_done != null) label = `${it.effort_done}/${it.effort}u`;
    else if (frac > 0) label = `${Math.round(frac * 100)}%`;
  }
  if (label) barEl.appendChild(el("span", "ubar-label", label));

  if (st === "blocked") counts.innerHTML = `<span class="c-block">⛔</span>`;
  else if (it.status === "done") counts.innerHTML = `<span class="c-done">✓</span>`;

  // the bar is display-only — time is logged with the ⏱ button (clicking the bar
  // used to set progress, which caused accidental time changes on misclicks)
  if (it.status !== "done") {
    barEl.title = `${st}`
      + (!boardPlugin && it.effort ? ` · ${it.effort_done ?? 0}/${it.effort} pts` : "")
      + (boardPlugin ? "" : " — log time with the ⏱ button");
  } else {
    barEl.title = `done${it.done_date ? ` ${it.done_date}` : ""}`;
  }
}

// ---------------------------------------------------------------- detail

function startTitleEdit(it, titleSpan) {
  const fresh = _freshItem === it.id;          // a brand-new "+ add" item
  _freshItem = null;
  const input = document.createElement("input");
  input.className = "title-edit";
  input.value = it.title || it.id;
  input.onclick = (e) => e.stopPropagation();
  input.ondblclick = (e) => e.stopPropagation();
  let settled = false;
  const isDefault = (v) => !v || v === "New goal" || v === "New subtask";
  const commit = async () => {
    if (settled) return; settled = true;
    const v = input.value.trim();
    // an abandoned add (left at its default/empty title) is archived, not kept,
    // so an accidental "+ add" doesn't leave a stray active row (there's no delete)
    if (fresh && isDefault(v)) await patchAndRefresh({ id: it.id, status: "deprecated" });
    else if (v && v !== it.title) {
      if (boardPlugin) {
        try { await patchAndRefresh({ id: it.id, title: v }); }
        finally { render(); }
      } else await patchAndRefresh({ id: it.id, title: v });
    }
    else render();
  };
  input.onkeydown = (e) => {
    if (boardPlugin && (e.key === "Enter" || e.key === "Escape")) e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); commit(); }
    else if (e.key === "Escape") { settled = true; if (fresh) patchAndRefresh({ id: it.id, status: "deprecated" }); else render(); }
  };
  input.onblur = () => commit();
  titleSpan.replaceWith(input);
  input.focus();
  input.select();
}

function autoSaveInput(it, label, name, value, type = "text", attrs = {}) {
  const field = fieldInput(label, name, value, type, attrs);
  const input = field.querySelector("input");
  input.onchange = async () => {
    await patchAndRefresh({ id: it.id, [name]: input.value === "" ? null : input.value });
  };
  return field;
}

function autoSaveSelect(it, label, name, value, options) {
  const field = fieldSelect(label, name, value, options);
  const sel = field.querySelector("select");
  sel.onchange = async () => {
    await patchAndRefresh({ id: it.id, [name]: sel.value === "" ? null : sel.value });
  };
  return field;
}

function buildDepsEditor(it) {
  const sec = el("div", "deps-section");
  const deps = depsList(it);
  const blocks = it.blocks || [];

  const depHead = el("div", "deps-head");
  depHead.append(el("span", "deps-label", "Depends on"),
    el("span", "deps-hint", "must finish before this can start"));
  sec.appendChild(depHead);

  const chips = el("div", "deps-chips");
  for (const d of deps) {
    const target = state.items.get(d);
    const blocked = target && target.status !== "done"
      && !ARCHIVE_STATUSES.includes(target.status);
    const chip = el("span", "dep-chip" + (blocked ? " unmet" : " met"));
    chip.append(el("span", "dep-id", target ? (target.title || d) : `${d} (?)`));
    const x = el("span", "dep-x", "×");
    x.onclick = async (e) => {
      e.stopPropagation();
      const next = deps.filter(v => v !== d);
      await patchAndRefresh({ id: it.id, depends_on: next.join(",") || null });
    };
    chip.appendChild(x);
    if (target) { chip.style.cursor = "pointer"; chip.onclick = (e) => { e.stopPropagation(); revealItem(d); }; }
    chips.appendChild(chip);
  }
  const addInput = document.createElement("input");
  addInput.className = "dep-add";
  addInput.placeholder = "+ add dependency id…";
  addInput.setAttribute("list", "all-ids");
  addInput.onkeydown = async (e) => {
    if (e.key !== "Enter") return;
    const v = addInput.value.trim();
    if (!v || v === it.id || deps.includes(v)) { addInput.value = ""; return; }
    await patchAndRefresh({ id: it.id, depends_on: [...deps, v].join(",") });
  };
  chips.appendChild(addInput);
  sec.appendChild(chips);

  if (blocks.length) {
    const blkHead = el("div", "deps-head");
    blkHead.append(el("span", "deps-label", "Blocks"),
      el("span", "deps-hint", `${blocks.length} item${blocks.length === 1 ? "" : "s"} wait on this (derived)`));
    sec.appendChild(blkHead);
    const blkChips = el("div", "deps-chips");
    for (const b of blocks) {
      const target = state.items.get(b);
      const chip = el("span", "dep-chip blocks");
      chip.textContent = target ? (target.title || b) : b;
      if (target) { chip.style.cursor = "pointer"; chip.onclick = (e) => { e.stopPropagation(); revealItem(b); }; }
      blkChips.appendChild(chip);
    }
    sec.appendChild(blkChips);
  }
  return sec;
}

// minimal, XSS-safe markdown → HTML (escape first, then apply patterns). Good
// enough to paste doc links and lightly format descriptions & comments.
function escHtml(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
function mdToHtml(text) {
  if (!text) return "";
  let s = escHtml(text);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/(^|\s)(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  s = s.replace(/^#{1,6}\s?(.*)$/gm, "<strong>$1</strong>");
  s = s.replace(/^\s*[-*]\s+(.*)$/gm, "• $1");
  s = s.replace(/\n/g, "<br>");
  return s;
}

// The expansion is deliberately minimal: the full description (markdown,
// editable) and the comments thread. Everything else is set inline on the
// card's own line (PIE glasses, ETA chip, tags, the ⠿ actions menu).
function buildDetail(it) {
  const detail = el("div", "detail");

  if (it.dep_blocked && (it.unmet_deps || []).length) {
    const info = el("div", "blocked-info");
    info.appendChild(document.createTextNode("⛔ waiting on: "));
    (it.unmet_deps || []).forEach((d, i) => {
      const a = el("span", "dep-link", state.items.get(d)?.title || d);
      a.onclick = (e) => { e.stopPropagation(); revealItem(d); };
      info.appendChild(a);
      if (i < it.unmet_deps.length - 1) info.appendChild(document.createTextNode(", "));
    });
    detail.appendChild(info);
  }
  if (it.status === "blocked" && (it.blocked_by || it.blocked_note)) {
    const info = el("div", "blocked-info");
    info.textContent = `⛔ blocked${it.blocked_by ? ` by ${it.blocked_by}` : ""}${it.blocked_note ? ` — ${it.blocked_note}` : ""}`;
    if (it.blocked_by && state.items.has(it.blocked_by)) {
      info.style.cursor = "pointer"; info.onclick = (e) => { e.stopPropagation(); revealItem(it.blocked_by); };
    }
    detail.appendChild(info);
  }

  // description — the rich editor when editing, else the rendered markdown.
  detail.appendChild(state.snEditing.has(it.id) ? buildDescEditor(it) : buildDescDisplay(it));
  return detail;
}

// smoothly collapse the editor element to nothing, then run `after` (re-render).
// Used on Done so the tall editor shrinks into the compact description instead
// of vanishing in one jump.
function collapseEditor(editorEl, after) {
  editorEl.style.height = editorEl.scrollHeight + "px";
  editorEl.style.overflow = "hidden";
  editorEl.style.transition = "height .24s ease, opacity .2s ease";
  void editorEl.offsetHeight;            // flush styles so the transition runs
  editorEl.style.height = "0px";
  editorEl.style.opacity = "0";
  let fired = false;
  const fin = () => { if (fired) return; fired = true; after(); };
  editorEl.addEventListener("transitionend", (ev) => { if (ev.propertyName === "height") fin(); }, { once: true });
  setTimeout(fin, 320);                   // fallback if transitionend doesn't fire
}

// the rich editor (window.PlannerEditor) + its action row. Autosaves in the
// background; only one open at a time, selectable engine, fullscreen.
function buildDescEditor(it) {
  const editor = el("div", "sn-editor");
  editor.onclick = (e) => e.stopPropagation();
  const host = el("div", "tui-wrap");
  const initialMd = (_editDraft && _editDraft.id === it.id)
    ? _editDraft.md : ((it.summary || "") + (it.notes ? `\n${it.notes}` : ""));
  PlannerEditor.open(host, initialMd, { onSave: saveDescription(it) });

  const actions = el("div", "detail-actions");
  const done = el("button", "btn btn-accent btn-sm", "Done");
  done.onclick = () => {
    PlannerEditor.close();               // flush + save the markdown synchronously
    _editDraft = null;
    // a leaf's body IS the editor, so "Done" steps back up to its parent;
    // a parent just returns to its read-only description
    if (FOCUS_VIEWS.has(state.pageView) && state.selected === it.id && isLeaf(it)) {
      collapseEditor(editor, () => { applySelection(it.parent_id || null, {}); pushSelectionUrl(); });
    } else {
      state.snEditing.delete(it.id);
      collapseEditor(editor, render);
    }
  };
  const fsBtn = el("button", "btn btn-ghost btn-sm", "⛶ Fullscreen (double ⌘/Ctrl)");
  fsBtn.onclick = () => PlannerEditor.toggleFullscreen();
  const sel = document.createElement("select");
  sel.className = "editor-select";
  sel.title = "Editor — compare which handles code / toolbars best";
  for (const k of PlannerEditor.EDITORS) {
    const o = el("option", null, PlannerEditor.LABELS[k]); o.value = k;
    if (PlannerEditor.getEditor() === k) o.selected = true;
    sel.appendChild(o);
  }
  sel.onchange = () => {
    PlannerEditor.flush(); // persist current edits before swapping engines (else they'd be lost)
    _editDraft = { id: it.id, md: PlannerEditor.getMarkdown() ?? initialMd };
    PlannerEditor.setEditor(sel.value);
    PlannerEditor.closeNow();
    render();
  };
  actions.append(done, fsBtn, sel);
  editor.append(host, actions);
  return editor;
}

// read-only rendered description; click to switch to the editor
function buildDescDisplay(it) {
  const full = [(it.summary || "").trim(), (it.notes || "").trim()].filter(Boolean).join("\n");
  const line = el("div", "sn-line sn-full" + (full ? "" : " empty"));
  if (full) line.innerHTML = mdToHtml(full); else line.textContent = "add a description…";
  line.title = "Click to edit";
  line.onclick = (e) => {
    if (e.target.tagName === "A") return;
    e.stopPropagation();
    if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
    state.snEditing.clear(); _editDraft = null;
    state.snEditing.add(it.id);
    render();
  };
  return line;
}

function buildAddSubtaskBar(it) {
  if (boardPlugin && !boardPlugin.canAdd(it)) return document.createDocumentFragment();
  const actions = el("div", "detail-actions");
  const subBtn = el("button", boardPlugin ? "task-plus" : "btn btn-sm", boardPlugin ? "" : "+ add");
  if (boardPlugin) { subBtn.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v12M2 8h12"/></svg>'; subBtn.setAttribute("aria-label", "Add child task"); }
  attachAddPicker(subBtn, { parentId: it.id, sprint: state.sprintMode ? viewedSprint()?.sprint_num : null });
  actions.appendChild(subBtn);
  return actions;
}

function buildCommentsSection(it) {
  const sec = el("div", "comments");
  sec.onclick = (e) => e.stopPropagation();
  sec.appendChild(el("div", "subtasks-head", "Comments"));
  const list = el("div", "history-list comments-list", "loading…");
  sec.appendChild(list);
  loadComments(it.id, list);
  const inputRow = el("div", "comment-input");
  // a textarea that starts compact and grows when focused (markdown supported);
  // ⌘/Ctrl+Enter or the Post button submits
  const input = document.createElement("textarea");
  input.className = "comment-area";
  input.rows = 1;
  input.placeholder = "Add a comment… (⌘/Ctrl+Enter to post, markdown ok)";
  input.onfocus = () => inputRow.classList.add("expanded");
  const post = async () => {
    const body = input.value.trim();
    if (!body) return;
    input.value = "";
    await api(`/api/items/${encodeURIComponent(it.id)}/comments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ body }),
    });
    loadComments(it.id, list);
  };
  input.onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); post(); } };
  const btn = el("button", "btn btn-sm", "Post");
  btn.onclick = post;
  inputRow.append(input, btn);
  sec.appendChild(inputRow);
  return sec;
}

async function loadComments(id, listEl) {
  const comments = await api(`/api/items/${encodeURIComponent(id)}/comments`);
  listEl.innerHTML = "";
  if (!comments.length) {
    listEl.appendChild(el("div", "empty-hint", "No comments yet."));
    return;
  }
  for (const c of comments) {
    const div = el("div", "history-entry comment-entry");
    const ts = (c.comment_est || "").slice(0, 16).replace("T", " ");
    div.innerHTML = `<span class="hts">${ts}</span><span class="cbody">${mdToHtml(c.body)}</span>`;
    listEl.appendChild(div);
  }
}


function fieldInput(label, name, value, type = "text", attrs = {}) {
  const field = el("div", "field");
  const lab = el("label", null, label);
  const input = document.createElement("input");
  input.type = type;
  input.name = name;
  input.value = value ?? "";
  for (const [k, v] of Object.entries(attrs)) input.setAttribute(k, v);
  field.append(lab, input);
  return field;
}

function fieldSelect(label, name, value, options) {
  const field = el("div", "field");
  const lab = el("label", null, label);
  const sel = document.createElement("select");
  sel.name = name;
  for (const [val, text] of options) {
    const opt = el("option", null, text);
    opt.value = val;
    if (String(value ?? "") === val) opt.selected = true;
    sel.appendChild(opt);
  }
  field.append(lab, sel);
  return field;
}

function sprintOptions() {
  const act = activeSprint();
  return [["", "—"], ...state.sprints.map(s =>
    [String(s.sprint_num), `S${s.sprint_num}${act && s.sprint_num === act.sprint_num ? " (current)" : ""}`])];
}

function collectForm(form, id) {
  const payload = { id };
  for (const input of form.querySelectorAll("input[name], select[name], textarea[name]")) {
    payload[input.name] = input.value === "" ? null : input.value;
  }
  return payload;
}

// create a real item right away and edit its title in place — no separate draft
// form. Everything else (PIE, tags, effort, …) is set with the same inline
// controls as any other card.
let _freshItem = null; // a just-added item — archived if its title-edit is abandoned
// one "+ add" button; a small picker chooses what to add. In a card it's
// Subtask (child) vs Goal (top-level); in a section it's Goal vs Task.
function attachAddPicker(btn, { parentId = null, sprint = null, status = null } = {}) {
  if (boardPlugin) { btn.onclick = () => boardPlugin.create(status || "backlog", state.items.get(parentId)); return; }
  attachPopover(btn, (menu) => {
    menu.classList.add("add-pop");
    const opt = (label, opts) => {
      const b = el("button", "add-pop-opt", label);
      b.onclick = (e) => { e.stopPropagation(); closeQaMenus(); addItemInline(opts); };
      menu.appendChild(b);
    };
    if (parentId) {
      opt("↳ Subtask", { status: "backlog", parentId, sprint });
      opt("◎ Goal (top-level)", { status: "in_progress", parentId: null, sprint, sectionKey: "goals" });
    } else {
      // "Task" lands in this section (Backlog/Icebox keep their status; Focus → backlog)
      const taskStatus = status === "icebox" ? "icebox" : "backlog";
      opt("◎ Goal", { status: "in_progress", parentId: null, sprint, sectionKey: "goals" });
      opt("○ Task", { status: taskStatus, parentId: null, sprint, sectionKey: taskStatus });
    }
  });
}

async function addItemInline({ status, parentId = null, sprint = null, sectionKey = null }) {
  if (boardPlugin) return boardPlugin.create(status, state.items.get(parentId));
  const label = parentId ? "subtask" : "goal";
  const id = slugify(`new ${label}`);
  await saveItem({ id, title: `New ${label}`, status, parent_id: parentId, sprint });
  await refreshKeepingOpen();
  _freshItem = id;
  // make sure the new card is actually rendered so its title-edit can open:
  // focus the parent / go to root in focus views (the filter hides siblings),
  // and lift the "show N more" cap on its list (tiers/cards limit rows)
  if (FOCUS_VIEWS.has(state.pageView)) { state.selected = parentId || null; state.lastFocused = null; pushSelectionUrl(); }
  state.showAllKids.add(parentId || sectionKey || "section");
  render();
  requestAnimationFrame(() => {
    const it = state.items.get(id);
    const card = board.querySelector(`[data-row-id="${CSS.escape(id)}"]`);
    const span = card && (card.querySelector(".row-title") || card.querySelector(".tier-title"));
    if (it && span) startTitleEdit(it, span);
  });
}

function startDraft({ status, parentId = null, sprint = null, tags = "", sectionKey = null }) {
  state.drafts.push({ status, parent_id: parentId, sprint, tags, sectionKey,
                      draftKey: Math.random().toString(36).slice(2) });
  // A "sub-<id>" draft renders inside that item's detail, so make sure that
  // card is expanded. Every other draft renders in whatever board section is
  // already on screen (its add button lives there), so a plain re-render shows
  // it — navigating would change the view and orphan the draft.
  const subId = sectionKey && sectionKey.startsWith("sub-") ? sectionKey.slice(4) : null;
  if (subId) state.descOpen.add(subId);
  render();
}

function buildDraftCard(draft) {
  const wrap = el("div", "row-wrap open");
  const detail = el("div", "detail");
  detail.style.borderRadius = "10px";
  detail.style.borderTop = `1px solid var(--border-light)`;

  const fields = el("div", "fields");
  const titleField = fieldInput("Title (id auto-derives)", "title", "", "text", { placeholder: "New item title…" });
  titleField.classList.add("field-wide");
  fields.appendChild(titleField);
  fields.appendChild(fieldInput("Effort (points)", "effort", "", "number", { min: 1, placeholder: "pts" }));
  fields.appendChild(fieldSelect("Impact", "impact", "",
    [["", "—"], ["1", "1 🍃"], ["2", "2 ✨"], ["3", "3 ⭐"], ["4", "4 🔥"], ["5", "5 🚀"]]));
  fields.appendChild(fieldInput("Tags", "tags", draft.tags || "", "text", { placeholder: "trader,feat" }));
  fields.appendChild(fieldInput("Parent", "parent_id", draft.parent_id || "", "text", { list: "all-ids" }));
  if (state.sprints.length) fields.appendChild(fieldSelect("Sprint", "sprint", draft.sprint, sprintOptions()));
  const summaryField = fieldInput("Summary", "summary", "");
  summaryField.classList.add("field-wide");
  fields.appendChild(summaryField);
  detail.appendChild(fields);

  const statusInput = document.createElement("input");
  statusInput.type = "hidden";
  statusInput.name = "status";
  statusInput.value = draft.status;
  detail.appendChild(statusInput);

  const notes = document.createElement("textarea");
  notes.className = "notes-area";
  notes.name = "notes";
  notes.placeholder = "Goal / sub-tasks / notes…";
  notes.style.minHeight = "70px";
  detail.appendChild(notes);

  const actions = el("div", "detail-actions");
  const createBtn = el("button", "btn btn-accent btn-sm", "Create");
  createBtn.onclick = async () => {
    const title = detail.querySelector('input[name="title"]').value.trim();
    if (!title) { detail.querySelector('input[name="title"]').focus(); return; }
    const payload = collectForm(detail, slugify(title));
    state.drafts = state.drafts.filter(d => d.draftKey !== draft.draftKey);
    await saveItem(payload);
    await refreshKeepingOpen();
  };
  const cancelBtn = el("button", "btn btn-ghost btn-sm btn-danger-ghost", "Cancel");
  cancelBtn.onclick = () => {
    state.drafts = state.drafts.filter(d => d.draftKey !== draft.draftKey);
    render();
  };
  actions.append(createBtn, cancelBtn);
  detail.appendChild(actions);

  wrap.appendChild(detail);
  setTimeout(() => detail.querySelector('input[name="title"]')?.focus(), 30);
  return wrap;
}

// ---------------------------------------------------------------- events

$("#search").addEventListener("input", e => {
  if (boardPlugin && state.createDraft) { e.target.value = state.query; return; }
  state.query = e.target.value;
  render();
});

$("#btn-new").addEventListener("click", () => {
  // a top-level "New" lands in the goals / sprint-backlog section — clear
  // filters so that board section is actually showing
  state.query = ""; const s = $("#search"); if (s) s.value = "";
  state.tagFilters.clear();
  addItemInline({ status: "backlog", sprint: state.sprintMode ? viewedSprint()?.sprint_num : null,
                  sectionKey: state.sprintMode ? "sprint-backlog" : "backlog" });
});

$("#btn-help").addEventListener("click", () => {
  state.helpOpen = !state.helpOpen;
  render();
});

// sort selector (priority / last active / last created)
(() => {
  const sel = $("#sort-by");
  if (!sel) return;
  sel.value = state.sort;
  sel.onchange = () => { const previous=state.sort; state.sort = sel.value; if (boardPlugin) { const save=boardPlugin.updatePreferences({sort:state.sort}); const revision=boardPlugin.settingsRevision; save.catch(() => { if (revision === boardPlugin.settingsRevision) { state.sort=previous; sel.value=previous; render(); } }); } else localStorage.setItem("plSort", sel.value); render(); };
})();

// reorder-mode toggle: enables drag-to-reposition (and switches to manual sort)
$("#btn-reorder")?.addEventListener("click", () => {
  const previousSort = state.sort;
  state.reorderMode = !state.reorderMode;
  if (state.reorderMode && state.sort !== "manual") {
    state.sort = "manual"; if (!boardPlugin) localStorage.setItem("plSort", "manual");
    const s = $("#sort-by"); if (s) s.value = "manual";
  }
  $("#btn-reorder").classList.toggle("on", state.reorderMode);
  document.body.classList.toggle("reordering", state.reorderMode);
  if (boardPlugin) { const save=boardPlugin.updatePreferences({reorderMode:state.reorderMode, sort:state.sort}); const revision=boardPlugin.settingsRevision; save.catch(() => { if (revision !== boardPlugin.settingsRevision) return; state.reorderMode=!state.reorderMode; state.sort=previousSort; $("#sort-by").value=state.sort; $("#btn-reorder").classList.toggle("on", state.reorderMode); document.body.classList.toggle("reordering", state.reorderMode); render(); }); }
  render();
});

function settingsRow(label, key, ls, options) {
  const row = el("div", "settings-row");
  row.appendChild(el("div", "settings-label", label));
  const sel = document.createElement("select");
  sel.className = "settings-select";
  for (const [v, t] of options) {
    const o = el("option", null, t); o.value = v;
    if (state.settings[key] === v) o.selected = true;
    sel.appendChild(o);
  }
  sel.onchange = () => { state.settings[key] = sel.value; localStorage.setItem(ls, sel.value); render(); };
  row.appendChild(sel);
  return row;
}
attachPopover($("#btn-settings"), (menu) => {
  menu.classList.add("settings-pop");
  menu.appendChild(settingsRow("PIE glasses", "pie", "plPie",
    [["grouped", "Grouped (PIE)"], ["split", "Split (P · I · E)"]]));
  menu.appendChild(settingsRow("Wall columns", "cols", "plCols",
    [["2", "2 columns"], ["4", "4 columns"]]));
});

function renderPageViewToggle() {
  const wrap = $("#pageview-toggle");
  if (!wrap) return;
  if (boardPlugin) { wrap.hidden = true; $("#btn-settings").hidden = true; return; }
  wrap.innerHTML = "";
  for (const key of PAGE_VIEW_ORDER) {
    const v = VIEWS[key];
    const b = el("button", "pv-btn" + (state.pageView === key ? " active" : ""), v.glyph);
    b.title = v.desc;
    b.onclick = () => {
      // tear the editor down (it lives inside the board we're about to rebuild)
      if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
      state.snEditing.clear(); _editDraft = null;
      _ztPrevSelected = state.selected; // entering a view isn't a collapse
      state.lastFocused = null;         // don't carry a stale outline across views
      state.pageView = key;
      if (state.selected && !FOCUS_VIEWS.has(key)) expandCardPath(state.selected);
      localStorage.setItem(LS_PAGE_VIEW, key);
      render();
    };
    wrap.appendChild(b);
  }
}

// logo → collapse everything + back to the top
$("#brand").addEventListener("click", () => {
  if (boardPlugin && state.createDraft) return;
  if (window.PlannerEditor && PlannerEditor.isOpen()) { PlannerEditor.close(); PlannerEditor.closeNow(); }
  state.descOpen.clear();
  state.showAllKids.clear();
  state.drafts = [];
  state.snEditing.clear();
  state.selected = null; _ztPrevSelected = null; state.lastFocused = null;
  state.showCompleted.clear();
  state.query = ""; const s = $("#search"); if (s) s.value = "";
  state.tagFilters.clear();
  pushSelectionUrl(); // keep the hash in sync with the cleared focus
  render();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

$("#sprint-mode").addEventListener("change", e => {
  state.sprintMode = e.target.checked;
  localStorage.setItem(LS_SPRINT_MODE, state.sprintMode ? "1" : "0");
  render();
});

document.addEventListener("click", closeQaMenus);

// collapse the open description editor with the same height animation Done uses
// (autosave + the flush in close() keep the content safe)
function closeDescEditor() {
  const ed = document.querySelector(".sn-editor");
  if (window.PlannerEditor) PlannerEditor.close(); // flush + save + tear down
  state.snEditing.clear(); _editDraft = null;
  const s = state.selected && state.items.get(state.selected);
  // a focused leaf has no read-only fallback, so clicking out steps up to parent
  if (s && FOCUS_VIEWS.has(state.pageView) && isLeaf(s)) {
    const up = () => { applySelection(s.parent_id || null, {}); pushSelectionUrl(); };
    if (ed) collapseEditor(ed, up); else up();
  } else if (ed) collapseEditor(ed, render); else render();
}

// one editor at a time: a mousedown outside the open editor (and its floating
// menus) collapses it — UNLESS it has unsaved edits, in which case it stays
// open until Done is clicked (so a stray click can't yank you out mid-edit).
const EDITOR_KEEP_SEL = ".sn-editor, .zt-edit, .qa-menu, [data-tippy-root], .milkdown," +
  " .toastui-editor-popup, .cm-tooltip, .ProseMirror-prompt, .editor-toolbar, .tippy-box";
document.addEventListener("mousedown", (e) => {
  if (!window.PlannerEditor || !PlannerEditor.isOpen()) return;
  if (e.target.closest(EDITOR_KEEP_SEL)) return;
  if (PlannerEditor.isEdited()) return; // edited → keep open until Done
  // a focused leaf IS its editor, so an outside click would step it up to its
  // parent — but the same press then re-clicks the leaf's title and re-expands
  // it. So a focused leaf collapses ONLY via its title (→ selectCard) or Done;
  // ignore stray clicks here. (clicking another card still navigates via that
  // card's own handler, which closes the editor through applySelection.)
  const s = state.selected && state.items.get(state.selected);
  if (s && FOCUS_VIEWS.has(state.pageView) && isLeaf(s)) return;
  e.preventDefault(); e.stopPropagation();
  closeDescEditor();
}, true);

document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    if (window.PlannerEditor && PlannerEditor.exitFullscreen()) { e.preventDefault(); return; }
    if (state.snEditing.size) return; // don't collapse the board while editing
  }
  if (e.key === "/" && document.activeElement !== $("#search") &&
      !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    e.preventDefault();
    $("#search").focus();
  }
  if (e.key === "Escape" && !document.querySelector(".qa-menu")
      && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    if (state.descOpen.size) { state.descOpen.clear(); render(); }
  }
});

// arrow-key navigation: ↑/↓ move between cards, ←/→ move within the focused
// card's controls (title, tags, log, actions, …)
// ↑/↓ move between full cards only (goal/expanded rows + tier lines), not the
// tiny read-only glimpse chips/breadcrumbs
const CARD_SEL = ':is(.row, .tier-line, .wall-card, .finished-card)[tabindex="0"]';
document.addEventListener("keydown", (e) => {
  if (!e.key.startsWith("Arrow")) return;
  const a = document.activeElement;
  if (!a || ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName) || a.isContentEditable) return;
  const card = a.matches(CARD_SEL) ? a : a.closest(CARD_SEL);
  if (!card) return;
  const visible = (n) => n.offsetParent !== null;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const cards = [...board.querySelectorAll(CARD_SEL)].filter(visible);
    const next = cards[cards.indexOf(card) + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) next.focus();
  } else { // ← / → within the card
    e.preventDefault();
    const items = [card, ...card.querySelectorAll('button, .tag, [tabindex="0"], a[href]')]
      .filter((v, i, arr) => arr.indexOf(v) === i && visible(v));
    const next = items[items.indexOf(a) + (e.key === "ArrowRight" ? 1 : -1)];
    if (next) next.focus();
  }
}, true);

// double-tap ⌘/Ctrl (pressed + released twice, alone) toggles editor fullscreen
let _modTapAt = 0, _modCombo = false;
document.addEventListener("keydown", (e) => {
  if (e.key === "Meta" || e.key === "Control") _modCombo = false;
  else if (e.key !== "Shift" && e.key !== "Alt") _modCombo = true;
});
document.addEventListener("keyup", (e) => {
  if (e.key !== "Meta" && e.key !== "Control") return;
  if (_modCombo) { _modCombo = false; return; }
  const now = performance.now();
  if (now - _modTapAt < 450) {
    _modTapAt = 0;
    if (window.PlannerEditor && PlannerEditor.isOpen()) PlannerEditor.toggleFullscreen();
  } else {
    _modTapAt = now;
  }
});

// ---- multi-user auth bootstrap (no-op in single-user mode, where /api/auth/me 404s) ----
async function bootstrapAuth() {
  let res;
  try {
    res = await fetch("/api/auth/me", { credentials: "same-origin" });
  } catch (e) { loadAll(); return; }                     // offline / no backend → behave as before
  if (res.status === 404) { window.__multiuser = false; loadAll(); return; }  // single-user
  window.__multiuser = true;
  if (res.status === 401) { showLoginOverlay(); return; }
  const me = await res.json();
  window.__plannerCsrf = me.csrf_token;
  window.__me = me;
  try {
    const projects = await api("/api/projects");
    window.__projects = projects;
    const saved = localStorage.getItem("plActiveProject");
    const active = (saved && projects.some(p => p.project_id === saved)) ? saved
                 : (projects[0] && projects[0].project_id) || "default";
    setActiveProject(active, false);
    renderUserBar(me, projects, active);
  } catch (e) { /* projects optional */ }
  loadAll();
}

function setActiveProject(pid, reload) {
  localStorage.setItem("plActiveProject", pid);
  document.cookie = `pproj=${pid}; path=/; samesite=lax`;
  if (reload) loadAll();
}

function renderUserBar(me, projects, active) {
  const bar = document.querySelector(".topbar-right");
  if (!bar || document.getElementById("mu-bar")) return;
  const wrap = document.createElement("span");
  wrap.id = "mu-bar";
  wrap.style.cssText = "display:flex;gap:8px;align-items:center;";
  const sel = document.createElement("select");
  sel.className = "editor-select";
  sel.title = "Active project";
  for (const p of projects) {
    const o = document.createElement("option");
    o.value = p.project_id; o.textContent = p.name + (p.visibility === "private" ? " 🔒" : "");
    if (p.project_id === active) o.selected = true;
    sel.appendChild(o);
  }
  sel.onchange = () => setActiveProject(sel.value, true);
  const who = document.createElement("span");
  who.style.cssText = "font-size:12px;color:var(--text-dim);";
  who.textContent = me.email;
  const out = document.createElement("button");
  out.className = "btn btn-sm"; out.textContent = "Logout";
  out.onclick = async () => {
    await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin",
      headers: { "X-CSRF-Token": window.__plannerCsrf || "" } });
    location.reload();
  };
  wrap.append(sel, who, out);
  bar.prepend(wrap);
}

function showLoginOverlay() {
  if (document.getElementById("mu-login")) return;
  const ov = document.createElement("div");
  ov.id = "mu-login";
  ov.style.cssText = "position:fixed;inset:0;z-index:5000;background:rgba(8,10,15,0.9);"
    + "display:flex;align-items:center;justify-content:center;";
  ov.innerHTML = `
    <form id="mu-login-form" style="background:var(--bg-card);border:1px solid var(--border-light);
      border-radius:12px;padding:24px;width:320px;display:flex;flex-direction:column;gap:10px;">
      <h2 style="margin:0 0 6px;font-size:16px;color:var(--text);">Sign in</h2>
      <input id="mu-email" type="email" placeholder="email" autocomplete="username"
        style="padding:8px;border-radius:7px;border:1px solid var(--border);background:var(--bg-input);color:var(--text);">
      <input id="mu-pw" type="password" placeholder="password" autocomplete="current-password"
        style="padding:8px;border-radius:7px;border:1px solid var(--border);background:var(--bg-input);color:var(--text);">
      <div id="mu-err" style="color:var(--red);font-size:12px;min-height:14px;"></div>
      <button class="btn btn-accent" type="submit">Sign in</button>
      <a href="/api/auth/google/start" class="btn btn-sm" style="text-align:center;text-decoration:none;">Sign in with Google</a>
    </form>`;
  document.body.appendChild(ov);
  document.getElementById("mu-login-form").onsubmit = async (e) => {
    e.preventDefault();
    const err = document.getElementById("mu-err");
    err.textContent = "";
    const r = await fetch("/api/auth/login", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: document.getElementById("mu-email").value,
                             password: document.getElementById("mu-pw").value }) });
    if (r.ok) location.reload();
    else err.textContent = "Invalid email or password.";
  };
}

$("#topbar-tip .tip-text").onclick = () => { state.tipN++; loadTip(); };
if (boardPlugin) {
  $("#pageview-toggle").title = "Task layout";
  document.querySelector(".sprint-toggle").remove();
  $("#btn-help").remove();
  boardPlugin.mount({
    description(markdown) {
      const line = buildDescDisplay({summary:markdown});
      line.onclick = null;
      line.removeAttribute("title");
      return line;
    },
    setItems(items, storageScope, preferences) {
      if (preferences) {
        state.sort = preferences.sort; state.manualOrder = {...preferences.manualOrder};
        state.reorderMode = preferences.reorderMode; state.activeOnly = new Set(preferences.activeOnly);
        $("#sort-by").value = state.sort;
        $("#btn-reorder").classList.toggle("on", state.reorderMode);
        document.body.classList.toggle("reordering", state.reorderMode);
      }
      state.items = new Map(items.map(item => [item.id, item]));
      const selected = selectionFromUrl();
      if (selected && selected !== state.selected) state.descOpen.add(selected);
      if (selected && selected !== state.selected && !FOCUS_VIEWS.has(state.pageView)) expandCardPath(selected);
      state.selected = selected && boardPlugin.matchesDomain(state.items.get(selected)) ? selected : null;
      pruneManualOrder();
      render();
    },
    startDraft(status, parent) {
      if (state.createDraft) return;
      state.query = $("#search").value = ""; state.tagFilters.clear();
      state.createDraft = {status, parent:parent?.id || null, title:"", saving:false};
      applySelection(parent?.id || null, {}); pushSelectionUrl();
    },
    hasDraft: () => Boolean(state.createDraft),
    selected: () => state.items.get(state.selected) || null,
    rerender: () => render(),
    focus(id) {
      state.query = $("#search").value = "";
      state.tagFilters.clear();
      state.descOpen.clear();
      expandCardPath(id);
      applySelection(id);
      pushSelectionUrl();
    },
    busy: () => Boolean(_dndDragId || state.createDraft || document.querySelector(".qa-menu, .title-edit, .dragging, .sn-editor") || window.PlannerEditor?.isOpen())
  });
} else bootstrapAuth();
