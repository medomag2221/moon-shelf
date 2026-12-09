const $ = (selector) => document.querySelector(selector);
const state = {
  q: "", tags: [], tagMode: "all", sort: "favorited_at", direction: "desc",
  page: 1, pageSize: 24, seed: 1, tagCatalog: [], loading: false,
};

const escapeHtml = (value = "") => String(value).replace(/[&<>'"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[c]));
const formatNumber = n => new Intl.NumberFormat("ru-RU", {notation: n >= 10000 ? "compact" : "standard", maximumFractionDigits: 1}).format(n || 0);
const formatDate = value => value ? new Intl.DateTimeFormat("ru-RU", {day:"numeric", month:"short", year:"numeric"}).format(new Date(value)) : "дата неизвестна";
const debounce = (fn, ms=250) => { let timer; return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); }; };

function readUrlState() {
  const p = new URLSearchParams(location.search);
  state.q = p.get("q") || "";
  state.tags = p.getAll("tag");
  state.tagMode = p.get("tag_mode") || "all";
  state.sort = p.get("sort") || "favorited_at";
  state.direction = p.get("direction") || "desc";
  state.page = Math.max(1, Number(p.get("page")) || 1);
  state.seed = Number(p.get("seed")) || 1;
}

function writeUrlState() {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  state.tags.forEach(tag => p.append("tag", tag));
  if (state.tagMode !== "all") p.set("tag_mode", state.tagMode);
  if (state.sort !== "favorited_at") p.set("sort", state.sort);
  if (state.direction !== "desc") p.set("direction", state.direction);
  if (state.page > 1) p.set("page", state.page);
  if (state.sort === "random") p.set("seed", state.seed);
  history.replaceState(null, "", p.size ? `?${p}` : location.pathname);
}

function syncControls() {
  $("#search").value = state.q;
  $("#sort").value = state.sort === "random" ? "favorited_at" : state.sort;
  $("#direction").value = state.direction;
  $("#tagMode").value = state.tagMode;
  renderTags();
}

function renderTags() {
  const query = $("#tagSearch").value.trim().toLowerCase();
  const tags = state.tagCatalog.filter(t => t.name.toLowerCase().includes(query));
  $("#tagList").innerHTML = tags.map(t => `<button class="tag-chip ${state.tags.includes(t.name) ? "active" : ""}" data-tag="${escapeHtml(t.name)}">${escapeHtml(t.name)} <small>${t.count}</small></button>`).join("") || `<span class="tag-hint">Теги не найдены</span>`;
  $("#selectedTags").innerHTML = state.tags.map(t => `<button class="tag-chip active" data-tag="${escapeHtml(t)}">${escapeHtml(t)} ×</button>`).join("");
  $("#tagHint").textContent = `выбрано ${state.tags.length}`;
}

function toggleTag(tag) {
  state.tags = state.tags.includes(tag) ? state.tags.filter(t => t !== tag) : [...state.tags, tag];
  state.page = 1;
  renderTags();
  loadItems();
}

function cardHtml(item) {
  const tags = item.tags.slice(0, 3).map(t => `<span>${escapeHtml(t)}</span>`).join("");
  const image = item.image_url
    ? `<img src="${escapeHtml(item.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.parentElement.innerHTML='<div class=&quot;cover-fallback&quot;>◐</div>'">`
    : `<div class="cover-fallback">◐</div>`;
  const byline = [item.author, item.series].filter(Boolean).join(" · ") || item.translator || "Без указания автора";
  return `<article class="card">
    <a class="cover" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${image}<span class="date-badge">В избранном · ${formatDate(item.favorited_at)}</span></a>
    <div class="card-body">
      <h2><a href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title)}</a></h2>
      <div class="byline" title="${escapeHtml(byline)}">${escapeHtml(byline)}</div>
      <div class="mini-tags">${tags}</div>
      <div class="metrics">
        <span class="metric" title="Просмотры">◉ ${formatNumber(item.views)}</span>
        <span class="metric rating" title="Рейтинг">♥ ${formatNumber(item.rating)}</span>
        <span class="metric" title="Комментарии">▣ ${formatNumber(item.comments)}</span>
      </div>
    </div>
  </article>`;
}

function renderPagination(current, pages) {
  if (pages <= 1) { $("#pagination").innerHTML = ""; return; }
  const values = [...new Set([1, current-2, current-1, current, current+1, current+2, pages].filter(n => n >= 1 && n <= pages))];
  let previous = 0;
  const parts = [];
  for (const n of values) {
    if (n - previous > 1) parts.push(`<span>…</span>`);
    parts.push(`<button class="page-button ${n === current ? "active" : ""}" data-page="${n}">${n}</button>`);
    previous = n;
  }
  $("#pagination").innerHTML = parts.join("");
}

function renderSkeletons() {
  $("#grid").innerHTML = Array.from({length: 10}, () => `<article class="card"><div class="cover skeleton-line"></div><div class="card-body"><div class="skeleton-line"></div></div></article>`).join("");
}

async function loadItems() {
  if (state.loading) return;
  state.loading = true;
  writeUrlState();
  renderSkeletons();
  const p = new URLSearchParams({q: state.q, tag_mode: state.tagMode, sort: state.sort, direction: state.direction, page: state.page, page_size: state.pageSize, seed: state.seed});
  state.tags.forEach(tag => p.append("tag", tag));
  try {
    const response = await fetch(`api/items?${p}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    $("#resultCount").textContent = new Intl.NumberFormat("ru-RU").format(data.total);
    $("#grid").innerHTML = data.items.map(cardHtml).join("");
    $("#emptyState").classList.toggle("hidden", data.items.length > 0);
    $("#grid").classList.toggle("hidden", data.items.length === 0);
    renderPagination(data.page, data.pages);
    const bits = [];
    if (state.q) bits.push(`по запросу «${state.q}»`);
    if (state.tags.length) bits.push(`${state.tagMode === "all" ? "все теги" : "любой тег"}: ${state.tags.join(", ")}`);
    if (state.sort === "random") bits.push("случайный порядок");
    $("#activeSummary").textContent = bits.join(" · ");
  } catch (error) {
    showToast(`Не удалось загрузить коллекцию: ${error.message}`, true);
    $("#grid").innerHTML = "";
  } finally { state.loading = false; }
}

async function loadTags() {
  const response = await fetch("api/tags");
  if (response.ok) state.tagCatalog = await response.json();
  renderTags();
}

async function loadStats() {
  try {
    const [stats, session] = await Promise.all([
      fetch("api/stats").then(response => response.json()),
      fetch("api/browser-session").then(response => response.json()).catch(() => ({})),
    ]);
    const cloudflare = stats.status === "error" && /cloudflare|interactive browser check/i.test(stats.error || "");
    const showBrowser = stats.status !== "running" && (session.active || cloudflare);
    const progress = stats.total_pages ? ` ${stats.current_page}/${stats.total_pages}` : "";
    const cache = stats.total_thumbnails ? ` · превью ${stats.cached_thumbnails}/${stats.total_thumbnails}` : "";
    const label = stats.status === "running" ? `Идёт обновление…${progress}` : session.active ? "Серверный браузер открыт" : cloudflare ? "Последнее обновление остановлено Cloudflare" : stats.finished_at ? `Обновлено ${formatDate(stats.finished_at)} · ${stats.item_count} работ${cache}` : `Ежедневно в ${stats.schedule}`;
    $("#syncState").textContent = label;
    if (stats.status === "error" && !cloudflare) {
      $("#syncState").textContent = `Ошибка обновления: ${(stats.error || "неизвестная ошибка").split("\n")[0]}`;
    }
    $("#verifyButton").classList.toggle("hidden", !showBrowser);
    $("#verifyButton").textContent = session.active ? "Открыть браузер" : "Пройти проверку";
    if (stats.status === "running") setTimeout(loadStats, 4000);
    if (stats.status === "ok" && window.lastStatus === "running") { await Promise.all([loadTags(), loadItems()]); showToast("Индекс обновлён"); }
    if (stats.status === "error" && window.lastStatus === "running") showToast(`Ошибка обновления: ${stats.error || "неизвестная ошибка"}`, true);
    window.lastStatus = stats.status;
  } catch (_) {}
}

function noVncUrl() {
  const base = location.pathname.endsWith("/") ? location.pathname : `${location.pathname}/`;
  const socketPath = `${base.replace(/^\//, "")}browser/websockify`;
  return `${base}browser/vnc.html?autoconnect=1&resize=scale&path=${encodeURIComponent(socketPath)}`;
}

async function openVerification() {
  const response = await fetch("api/browser-session", {method:"POST"});
  if (!response.ok) { const body = await response.json().catch(() => ({})); showToast(body.detail || "Не удалось открыть браузер", true); return; }
  $("#browserFrame").src = noVncUrl();
  $("#browserNewTab").href = noVncUrl();
  $("#browserHint").textContent = "Если избранное уже открыто, можно начать синхронизацию.";
  $("#browserDialog").showModal();
}

async function closeVerification() {
  await fetch("api/browser-session", {method:"DELETE"});
  $("#browserFrame").src = "about:blank";
  $("#browserDialog").close();
}

async function completeVerification() {
  $("#completeVerification").disabled = true;
  const response = await fetch("api/browser-session/complete", {method:"POST"});
  $("#completeVerification").disabled = false;
  if (!response.ok) { const body = await response.json().catch(() => ({})); showToast(body.detail || "Не удалось сохранить сессию", true); return; }
  $("#browserFrame").src = "about:blank";
  $("#browserDialog").close();
  showToast("Cookies сохранены, синхронизация запущена");
  window.lastStatus = "running";
  setTimeout(loadStats, 1200);
}

async function startSync() {
  const response = await fetch("api/sync", {method:"POST"});
  if (response.status === 409) await loadStats();
  if (!response.ok) { const body = await response.json().catch(() => ({})); showToast(body.detail || "Не удалось начать обновление", true); return; }
  showToast("Обновление запущено");
  window.lastStatus = "running";
  setTimeout(loadStats, 1200);
}

function showToast(message, error=false) {
  const toast = $("#toast"); toast.textContent = message; toast.classList.toggle("error", error); toast.classList.add("show");
  clearTimeout(window.toastTimer); window.toastTimer = setTimeout(() => toast.classList.remove("show"), 4500);
}

readUrlState();
syncControls();
$("#search").addEventListener("input", debounce(e => { state.q = e.target.value.trim(); state.page = 1; loadItems(); }));
$("#sort").addEventListener("change", e => { state.sort = e.target.value; state.page = 1; loadItems(); });
$("#direction").addEventListener("change", e => { state.direction = e.target.value; state.page = 1; loadItems(); });
$("#tagMode").addEventListener("change", e => { state.tagMode = e.target.value; state.page = 1; loadItems(); });
$("#tagSearch").addEventListener("input", renderTags);
$("#tagList").addEventListener("click", e => { const b = e.target.closest("[data-tag]"); if (b) toggleTag(b.dataset.tag); });
$("#selectedTags").addEventListener("click", e => { const b = e.target.closest("[data-tag]"); if (b) toggleTag(b.dataset.tag); });
$("#pagination").addEventListener("click", e => { const b = e.target.closest("[data-page]"); if (b) { state.page = Number(b.dataset.page); loadItems(); scrollTo({top:0, behavior:"smooth"}); } });
$("#randomButton").addEventListener("click", () => { state.sort = "random"; state.seed = Math.floor(Math.random() * 2147483646) + 1; state.page = 1; loadItems(); });
$("#clearFilters").addEventListener("click", () => { Object.assign(state, {q:"", tags:[], tagMode:"all", sort:"favorited_at", direction:"desc", page:1}); syncControls(); loadItems(); });
$("#syncButton").addEventListener("click", startSync);
$("#verifyButton").addEventListener("click", openVerification);
$("#cancelVerification").addEventListener("click", closeVerification);
$("#completeVerification").addEventListener("click", completeVerification);
$("#openFilters").addEventListener("click", () => $("#filters").classList.add("open"));
$("#closeFilters").addEventListener("click", () => $("#filters").classList.remove("open"));
window.addEventListener("popstate", () => { readUrlState(); syncControls(); loadItems(); });

Promise.all([loadTags(), loadItems(), loadStats()]);
