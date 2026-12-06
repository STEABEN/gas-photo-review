const $ = id => document.getElementById(id);
let state, currentId, draft, filtered = [], page = 0, dirty = false, saving = false, scale = 1, angle = 0;
let scope = 'all', snapshot = null, curating = false;
const activeData = () => snapshot || state.data;
const isSnapshot = () => scope.startsWith('export:');
const imageUrl = id => isSnapshot() ? '/export-image/' + encodeURIComponent(scope.slice(7)) + '/' + id : '/image/' + id;
const pageSize = 35;
const results = ['符合', '不符合', '需复核', 'AI无法可靠判定'];
function badge(text) {
  const el = document.createElement('span');
  el.className = 'badge' + (text === '有问题' ? ' bad' : text === '需复核' ? ' review' : '');
  el.textContent = text;
  return el;
}
function notify(message) {
  $('toast').textContent = message; $('toast').hidden = false;
  clearTimeout(notify.timer); notify.timer = setTimeout(() => $('toast').hidden = true, 6000);
}
function setDirty() {
  dirty = true; $('save').disabled = saving;
  $('editState').textContent = '有未保存的修改';
  selectionControls();
}
function stats() {
  $('stats').replaceChildren();
  const summary = activeData().summary;
  for (const [label, value, style] of [
    ['全部照片', summary.total, ''], ['有问题', summary.by_result['有问题'] || 0, 'bad'],
    ['需复核', summary.by_result['需复核'] || 0, 'warn'], ['已选照片', state.selection.ids.length, '']]) {
    const box = document.createElement('div'); box.className = 'stat ' + style;
    const number = document.createElement('strong'); number.textContent = value;
    const caption = document.createElement('span'); caption.textContent = label;
    box.append(number, caption); $('stats').append(box);
  }
}
function applyFilters() {
  const query = $('search').value.toLowerCase().trim();
  filtered = activeData().photos.filter(p => (scope !== 'selected' || state.selection.ids.includes(p.id)) &&
    (!$('type').value || p.image_type === $('type').value) &&
    (!$('result').value || p.overall_result === $('result').value) &&
    (!$('negative').checked || p.is_negative) &&
    (!query || JSON.stringify([p.id, p.relative_path, p.problem_summary, p.criteria]).toLowerCase().includes(query)));
  page = 0; renderList();
}
function renderList() {
  $('count').textContent = filtered.length + ' 张';
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  page = Math.min(page, pages - 1);
  $('page').textContent = (page + 1) + ' / ' + pages;
  $('prevPage').disabled = page === 0; $('nextPage').disabled = page >= pages - 1;
  $('list').replaceChildren();
  for (const p of filtered.slice(page * pageSize, (page + 1) * pageSize)) {
    const row = document.createElement('button'); row.className = 'photo-row' + (p.id === currentId ? ' active' : '');
    const image = document.createElement('img'); image.src = imageUrl(p.id); image.loading = 'lazy'; image.alt = p.image_type + '缩略图';
    const info = document.createElement('div'); info.className = 'row-info';
    const title = document.createElement('strong'); title.textContent = '#' + String(p.id).padStart(3, '0') + ' · ' + p.image_type;
    const subtitle = document.createElement('small'); subtitle.textContent = p.source_folder + (p.is_negative ? ' · 负样本' : '');
    info.append(title, badge(p.overall_result), subtitle); row.append(image, info);
    row.onclick = () => selectPhoto(p.id);
    const entry = document.createElement('div'); entry.className = 'photo-entry';
    if (!isSnapshot()) {
      const check = document.createElement('input'); check.type = 'checkbox';
      check.checked = state.selection.ids.includes(p.id);
      check.setAttribute('aria-label', '选择照片 #' + p.id);
      check.disabled = curating || saving;
      check.onchange = () => updateSelection([p.id], check.checked);
      entry.append(check);
    }
    entry.append(row); $('list').append(entry);
  }
  if (!filtered.length) { const empty = document.createElement('p'); empty.className = 'empty'; empty.textContent = '没有符合条件的照片'; $('list').append(empty); }
  navigation();
  selectionControls();
}
function navigation() {
  const index = filtered.findIndex(p => p.id === currentId);
  $('position').textContent = index < 0 ? '当前照片在筛选范围外' : (index + 1) + ' / ' + filtered.length;
  $('previous').disabled = saving || index <= 0; $('next').disabled = saving || index < 0 || index >= filtered.length - 1;
}
function transform() {
  $('photo').style.transform = 'rotate(' + angle + 'deg) scale(' + scale + ')';
  $('zoom').textContent = Math.round(scale * 100) + '%';
}
function selectPhoto(id) {
  if (saving || curating) return;
  if (dirty && !confirm('当前修改还未保存，确定放弃并切换照片？')) return;
  currentId = id; dirty = false;
  document.querySelector('.editor-body').hidden = false;
  draft = structuredClone(activeData().photos.find(p => p.id === id));
  scale = 1; angle = 0; transform();
  $('photoTitle').textContent = '#' + String(id).padStart(3, '0') + ' · ' + draft.image_type;
  $('filename').textContent = draft.relative_path.split('/').pop();
  $('photo').hidden = false; $('imageError').hidden = true;
  $('photo').src = imageUrl(id); $('original').href = imageUrl(id);
  $('imageType').textContent = draft.image_type; $('source').textContent = draft.source_folder;
  $('overall').textContent = draft.overall_result; $('path').textContent = draft.relative_path;
  $('isNegative').checked = draft.is_negative; $('summary').value = draft.problem_summary;
  $('criteriaCount').textContent = draft.criteria.length + ' 项';
  $('editState').textContent = isSnapshot() ? '导出时的标注快照' : '已载入文件记录'; $('save').disabled = true;
  $('isNegative').disabled = isSnapshot(); $('summary').readOnly = isSnapshot();
  $('criteria').replaceChildren();
  draft.criteria.forEach(c => {
    const section = document.createElement('div'); section.className = 'criterion';
    const head = document.createElement('div'); head.className = 'criterion-head';
    const title = document.createElement('p'); title.textContent = '第 ' + c.item + ' 项 · ' + c.requirement;
    const scope = document.createElement('small'); scope.textContent = c.scope; title.append(scope);
    const select = document.createElement('select'); select.setAttribute('aria-label', '第' + c.item + '项判定');
    results.forEach(result => select.add(new Option(result, result)));
    select.value = c.result; select.onchange = () => { c.result = select.value; setDirty(); };
    select.disabled = isSnapshot();
    const evidence = document.createElement('textarea'); evidence.rows = 3; evidence.value = c.evidence;
    evidence.setAttribute('aria-label', '第' + c.item + '项依据'); evidence.maxLength = 10000;
    evidence.oninput = () => { c.evidence = evidence.value; setDirty(); };
    evidence.readOnly = isSnapshot();
    head.append(title, select); section.append(head, evidence); $('criteria').append(section);
  });
  renderList(); $('editor')?.scrollTo(0, 0); document.querySelector('.editor-body').scrollTop = 0;
}
async function save() {
  if (!dirty || saving || curating || isSnapshot()) return;
  saving = true; $('save').disabled = true; $('save').textContent = '正在写入';
  selectionControls();
  document.querySelector('.editor-body').inert = true;
  try {
    const response = await fetch('/api/save', { method: 'POST', headers: {'Content-Type': 'application/json', 'X-Review-Token': state.token},
      body: JSON.stringify({ id: currentId, version: state.version, photo: draft }) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || '保存失败');
    state = body; dirty = false; saving = false;
    const oldPage = page; stats(); applyFilters(); page = oldPage;
    selectPhoto(currentId); $('editState').textContent = '已同步到 JSON 和 Excel';
    notify('保存成功，JSON 和 Excel 已更新');
  } catch (error) { notify(error.message); $('editState').textContent = '保存失败，修改仍保留在页面中'; }
  finally {
    saving = false; document.querySelector('.editor-body').inert = false;
    $('save').textContent = '保存修改'; $('save').disabled = !dirty; navigation();
    selectionControls();
  }
}
$('isNegative').onchange = () => { draft.is_negative = $('isNegative').checked; setDirty(); };
$('summary').maxLength = 20000;
$('summary').oninput = () => { draft.problem_summary = $('summary').value; setDirty(); };
['search', 'type', 'result', 'negative'].forEach(id => $(id).addEventListener(id === 'search' ? 'input' : 'change', applyFilters));
$('prevPage').onclick = () => { page--; renderList(); $('list').scrollTop = 0; };
$('nextPage').onclick = () => { page++; renderList(); $('list').scrollTop = 0; };
function move(offset) {
  const index = filtered.findIndex(p => p.id === currentId);
  if (index + offset >= 0 && index + offset < filtered.length) {
    const target = filtered[index + offset]; selectPhoto(target.id);
    if (currentId === target.id) { page = Math.floor((index + offset) / pageSize); renderList(); }
  }
}
$('previous').onclick = () => move(-1); $('next').onclick = () => move(1);
$('zoomIn').onclick = () => { scale = Math.min(4, scale + .25); transform(); };
$('zoomOut').onclick = () => { scale = Math.max(.25, scale - .25); transform(); };
$('resetZoom').onclick = () => { scale = 1; angle = 0; transform(); };
$('rotate').onclick = () => { angle = (angle + 90) % 360; transform(); };
$('photo').onerror = () => { $('photo').hidden = true; $('imageError').hidden = false; };
$('save').onclick = save;
window.onbeforeunload = event => { if (dirty || saving || curating) { event.preventDefault(); event.returnValue = ''; } };
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); save(); }
});
function selectionControls() {
  const busy = curating || saving;
  $('selectedCount').textContent = '已选 ' + state.selection.ids.length + ' 张';
  $('exportSelection').disabled = busy || dirty || !state.selection.ids.length;
  $('selectPage').disabled = busy || isSnapshot() || !filtered.length;
  $('deselectPage').disabled = busy || isSnapshot() || !filtered.length;
  $('scope').disabled = busy;
  $('pickCurrent').disabled = busy || isSnapshot() || currentId == null;
  $('pickCurrent').checked = isSnapshot() || state.selection.ids.includes(currentId);
  document.querySelectorAll('.photo-entry > input').forEach(el => el.disabled = busy);
}
function renderScopes() {
  const select = $('scope');
  select.replaceChildren(new Option('全部照片', 'all'), new Option('已选照片', 'selected'));
  state.exports.forEach(item => select.add(new Option(item.name + '（' + item.count + ' 张）', 'export:' + item.name)));
  select.value = scope;
}
async function post(path, payload) {
  const response = await fetch(path, {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Review-Token': state.token},
    body: JSON.stringify(payload)});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '操作失败');
  return result;
}
async function updateSelection(ids, selected) {
  if (curating || saving || isSnapshot()) return;
  curating = true; selectionControls(); $('selectionState').textContent = '正在保存选择';
  try {
    const result = await post('/api/selection', {ids, selected, selection_version: state.selection.version});
    state.selection = result.selection;
    const oldPage = page; applyFilters(); page = oldPage;
    $('selectionState').textContent = '选择已保存';
    stats();
  } catch (error) { notify(error.message); $('selectionState').textContent = '选择保存失败'; }
  finally { curating = false; renderList(); selectionControls(); }
}
async function switchScope(nextScope) {
  if (curating || saving) return;
  if (dirty && !confirm('当前标注修改还未保存，确定放弃并切换数据？')) {
    $('scope').value = scope; return;
  }
  curating = true; selectionControls();
  try {
    let nextSnapshot = null;
    if (nextScope.startsWith('export:')) {
      const response = await fetch('/api/export/' + encodeURIComponent(nextScope.slice(7)));
      nextSnapshot = await response.json();
      if (!response.ok) throw new Error(nextSnapshot.error || '读取导出批次失败');
    }
    scope = nextScope; snapshot = nextSnapshot; dirty = false;
    if (snapshot) {
      $('search').value = ''; $('type').value = ''; $('result').value = '';
      $('negative').checked = false;
    }
    $('scope').value = scope;
    $('exportNotice').hidden = !snapshot;
    $('exportNotice').textContent = snapshot ? '正在查看导出快照 · ' +
      state.export_root + '/' + scope.slice(7) : '';
    $('files').textContent = snapshot ? state.export_root + '/' + scope.slice(7) + '/标注信息.json' :
      state.json_path + '\n' + state.xlsx_path;
    $('fileHint').textContent = snapshot ? '此处展示导出时的照片、标注与描述。可切回全部照片继续复核，再生成新批次。' :
      '点击保存后同步写回 JSON 与 Excel，原版本保存在同目录的 review_backups 文件夹。';
    $('dataset').textContent = snapshot ? snapshot.export_info.name + ' · ' + snapshot.photos.length + ' 张照片' :
      '已归档照片重新标注 · ' + state.data.photos.length + ' 张照片 · ' +
      (state.data.photos.length - state.matched) + ' 张未匹配';
    stats(); applyFilters();
    curating = false;
    if (filtered.length) selectPhoto(filtered[0].id);
    else {
      currentId = null; draft = null;
      $('photoTitle').textContent = '当前列表没有照片';
      $('filename').textContent = ''; $('photo').hidden = true;
      $('original').removeAttribute('href');
      ['imageType', 'source', 'overall', 'path', 'position'].forEach(id => $(id).textContent = '');
      document.querySelector('.editor-body').hidden = true;
      $('save').disabled = true; $('editState').textContent = '从全部照片中勾选后，可在这里查看';
    }
  } catch (error) { $('scope').value = scope; notify(error.message); }
  finally { curating = false; selectionControls(); }
}
async function exportSelection() {
  if (curating || saving || dirty) return;
  curating = true; selectionControls(); $('exportSelection').textContent = '正在整理文件';
  try {
    const result = await post('/api/export', {
      selection_version: state.selection.version, version: state.version});
    state.exports = result.exports; renderScopes();
    $('exportNotice').hidden = false;
    $('exportNotice').textContent = '已导出 ' + result.exported.count + ' 张照片 · ' + result.path;
    notify('导出成功，可在“查看数据”中选择新批次核对');
    curating = false;
    await switchScope('export:' + result.exported.name);
  } catch (error) { notify(error.message); }
  finally {
    curating = false; $('exportSelection').textContent = '导出已选照片'; selectionControls();
  }
}
$('scope').onchange = () => switchScope($('scope').value);
$('pickCurrent').onchange = () => updateSelection([currentId], $('pickCurrent').checked);
$('selectPage').onclick = () => updateSelection(filtered.slice(page * pageSize, (page + 1) * pageSize).map(p => p.id), true);
$('deselectPage').onclick = () => updateSelection(filtered.slice(page * pageSize, (page + 1) * pageSize).map(p => p.id), false);
$('exportSelection').onclick = exportSelection;
async function init() {
  try {
    const response = await fetch('/api/data'); if (!response.ok) throw new Error('数据读取失败');
    state = await response.json();
    $('connection').textContent = '本地文件已连接';
    $('dataset').textContent = '已归档照片重新标注 · ' + state.data.photos.length + ' 张照片 · ' + (state.data.photos.length - state.matched) + ' 张未匹配';
    $('files').textContent = state.json_path + '\n' + state.xlsx_path;
    [...new Set(state.data.photos.map(p => p.image_type))].sort().forEach(type => $('type').add(new Option(type, type)));
    renderScopes(); stats(); applyFilters(); if (filtered.length) selectPhoto(filtered[0].id);
  } catch (error) { $('connection').textContent = '连接失败'; notify(error.message); }
}
init();
