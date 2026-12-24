'use strict';
/* Tiro page. Draws the snapshot webui.WebApp sends (tiro.receive) and sends the user's actions to webui.Api.
   Texts: T() reads app\lang\<code>.txt (the same table the Tk window used); L() holds the few words only this layout
   needs. Nothing here decides how videos are processed. */

const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
let api = null, S = null, STR = {code: 'en', table: {}}, FONTS = [], SIZES = [], CODES = [], PROV = null, HOME = '';
let view = 'main', setPage = 'general', firstRun = false;

/* ------------------------------------------------------------------ strings */
const L10N = {
  'zh-Hans': {
    queue: '队列', drop: '拖入视频，或点击选择', save_to: '保存到', change: '更改', beside: '每个视频旁边',
    tracks: '字幕轨', default: '默认', translation: '翻译服务', translation_line: '翻译：', settings: '设置', general: '常规',
    translation_service: '翻译服务', about: '关于与日志', output_place: '输出位置', out_folder: '保存到此文件夹',
    gpu: '显卡', gpu_note: '没有可用显卡时，主界面顶部会出现一行提示。', model_url: '模型与地址', refresh_list: '刷新列表',
    api_key: 'API 密钥', where_key: '去哪里拿密钥', batch_sub: '一批视频的水印位置通常相同',
    batch_reuse: '确认第一个，后面沿用', batch_each: '每个视频都确认', wm_quality: '去水印画质',
    wm_quality_sub: '只影响去了水印的视频；只加字幕时画面不重新编码', q_lossless: '接近无损', q_lossless_sub: '文件较大',
    q_size: '控制体积', q_size_sub: '和原片差不多大', logos: '固定台标', logo_note: '不勾时，检测到的固定台标（片商标志）保留在画面上，只去其他水印。',
    this_batch: '这一批', seg_reuse: '后面沿用', seg_each: '每个都确认', boxes: '水印框', draw_box: '画一个框',
    delete_box: '删除选中的框', next_change: '下一处变化', compare: '对比去除前后', trial: '试做 5 秒',
    wm_help: '拖动框可移动，拉角或边可缩放，Esc 取消选择；点时间轴或用方向键换画面。', confirm_go: '确认，继续处理', redo_go: '按修正后的框重新去水印',
    redo_same: '这个视频已处理完。把框改好（拖动、加框、删框）后，点下面的按钮重新去水印。',
    pending_n: '个视频待处理，共 {0} 素材', orig_safe: '原视频不会被改动，新文件另存为 .tiro.mkv',
    orig_safe_wm: '原视频不会被改动，新文件另存', count: '第', of_n: '{0} / {1} 个', elapsed: '已用', file_left: '本个剩余',
    all_left: '全部剩余', paused: '已暂停', auto_size: '自动字号', px: '{0} 像素', h_m: '{0} 小时 {1} 分钟',
    m_only: '{0} 分钟', under_min: '不到 1 分钟', done_out: '完成　→ {0}', open_folder: '打开文件夹', retry: '重试',
    confirm_wm: '确认水印', held: '水印位置需要你确认后再继续', step_recognise: '识别', step_translate: '翻译',
    step_wm: '去水印', step_mux: '封装', wait: '等待', st_done: '已完成', st_recognised: '已识别', st_queued: '排队',
    st_recognising: '等识别', st_preparing: '准备中', wm_n_boxes: '{0}%，{1} 个框',
    preview: '预览', auto_px: '自动（这条视频 {0} 像素）', auto: '自动', add_lang: '+ 添加语言', remove_lang: '移除{0}',
    key_missing: '未设置密钥', provider: '服务商',
    provider_sub: '字幕翻译用哪家的模型。只翻译文字，不上传视频。', recommended: '推荐', own_service: '自建或第三方',
    paste_key: '粘贴 API 密钥', test_ok: '测试通过，响应 {0} 秒，已保存', key_saved_ph: '已保存，尾号 {0}；留空继续使用',
    changes_n: '检测到 {0} 处变化', changes_none: '没有检测到位置变化', pos: '第 {0} 个，共 {1} 个', gpu_ok: '{0}，识别和去水印用显卡',
    gpu_ok_n: '有可用的 NVIDIA 显卡', gpu_checking: '正在检查显卡…', gpu_none: '没有 Tiro 能用的 NVIDIA 显卡',
    fresh: '重新识别', fresh_tip: '这次重新识别语音，不用已保存的转写和翻译；再次翻译会产生 API 费用。',
    data_at: '设置、密钥、缓存和日志保存在：{0}', detail: '详情', tasks_tip: '至少开一项；两项都开时同时跑。下次打开记住这次的选择。',
    sample_original: '原文字幕会是这个样子。', ui_settings: '设置', models_hint_found: '列表中有 {0} 个模型',
    fix_wm: '去补掉这处水印',
  },
  'en': {
    queue: 'Queue', drop: 'Drop videos here, or click to choose', save_to: 'Save to', change: 'Change', beside: 'next to each video',
    tracks: 'Subtitle tracks', default: 'Default', translation: 'Translation', translation_line: 'Translation:', settings: 'Settings', general: 'General',
    translation_service: 'Translation', about: 'About & log', output_place: 'Output location', out_folder: 'Save to this folder',
    gpu: 'Graphics card', gpu_note: 'Without a usable graphics card a line at the top of the main screen says so.', model_url: 'Model and address',
    refresh_list: 'Refresh list', api_key: 'API key', where_key: 'Where to get a key', batch_sub: 'Videos in one batch usually carry the watermark in the same place',
    batch_reuse: 'Confirm the first, reuse for the rest', batch_each: 'Confirm every video', wm_quality: 'Watermark removal quality',
    wm_quality_sub: 'Only for videos with watermarks removed; subtitles alone never re-encode the picture', q_lossless: 'Near lossless',
    q_lossless_sub: 'larger file', q_size: 'Keep size', q_size_sub: 'about the original size', logos: 'Fixed logos',
    logo_note: 'When off, detected fixed logos (studio marks) stay in the picture; only the other watermarks are removed.',
    this_batch: 'This batch', seg_reuse: 'Reuse', seg_each: 'Confirm each', boxes: 'Watermark boxes', draw_box: 'Draw a box',
    delete_box: 'Delete selected box', next_change: 'Next change', compare: 'Compare before / after', trial: 'Try 5 seconds',
    wm_help: 'Drag a box to move it, drag an edge or corner to resize, Esc to deselect; click the timeline or use the arrow keys to move in time.',
    confirm_go: 'Confirm and continue', redo_go: 'Redo watermark removal with corrected boxes',
    redo_same: 'This video is done. Correct the boxes (drag, add, delete), then click the button below to redo its watermark removal.', pending_n: 'videos to process, {0} of footage',
    orig_safe: 'Originals are never changed; results are saved as .tiro.mkv', orig_safe_wm: 'Originals are never changed; results are saved as new files',
    count: 'File', of_n: '{0} / {1}', elapsed: 'Elapsed', file_left: 'This file', all_left: 'All', paused: 'Paused',
    auto_size: 'auto size', px: '{0} px', h_m: '{0} h {1} min', m_only: '{0} min', under_min: 'under a minute',
    done_out: 'Done  → {0}', open_folder: 'Open folder', retry: 'Retry', confirm_wm: 'Confirm watermark',
    held: 'The watermark needs your confirmation before this video continues', step_recognise: 'Recognise', step_translate: 'Translate',
    step_wm: 'Watermark', step_mux: 'Mux', wait: 'waiting', st_done: 'done', st_recognised: 'recognised', st_queued: 'queued',
    st_recognising: 'awaiting speech', st_preparing: 'preparing', wm_n_boxes: '{0}%, {1} boxes',
    preview: 'Preview', auto_px: 'Auto ({0} px for this video)', auto: 'Auto', add_lang: '+ Add language', remove_lang: 'Remove {0}',
    key_missing: 'no key set', provider: 'Service',
    provider_sub: 'Which model translates the subtitles. Only text is sent, never the video.', recommended: 'recommended',
    own_service: 'self-hosted or third party', paste_key: 'Paste the API key', test_ok: 'Test passed in {0} s, saved',
    key_saved_ph: 'Saved, ends {0}; leave empty to keep it', changes_n: '{0} changes found', changes_none: 'No changes of place found',
    pos: '{0} of {1}', gpu_ok: '{0}, used for speech and watermarks', gpu_ok_n: 'NVIDIA graphics card available',
    gpu_checking: 'Checking the graphics card…', gpu_none: 'No NVIDIA graphics card Tiro can use',
    fresh: 'Recognise again',
    fresh_tip: 'Recognise speech again this time, ignoring the saved transcript and translation; translating again costs API calls.', data_at: 'Settings, key, cache and log are kept in {0}',
    detail: 'Details', tasks_tip: 'Turn on at least one; with both on they run together. Tiro remembers this choice.',
    sample_original: 'Original-language subtitles look like this.', ui_settings: 'Settings', models_hint_found: '{0} models in the list',
    fix_wm: 'Fix the leftover watermark',
  }
};
const SAMPLE = {'zh-Hans': '梯度下降的每一步，都沿着最陡的方向。', en: 'Each step of gradient descent follows the steepest slope.',
  ja: '勾配降下法の各ステップは、最も急な方向へ進む。', ko: '경사 하강법의 각 단계는 가장 가파른 방향을 따릅니다.',
  fr: 'Chaque pas suit la pente la plus raide.', de: 'Jeder Schritt folgt dem steilsten Gefälle.',
  es: 'Cada paso sigue la pendiente más pronunciada.', pt: 'Cada passo segue a inclinação mais íngreme.',
  it: 'Ogni passo segue la pendenza più ripida.', ru: 'Каждый шаг идёт по самому крутому склону.'};

const fmt = (v, a) => v.replace(/\{(\d+)\}/g, (m, i) => a[+i] !== undefined ? a[+i] : m);
function T(k, ...a) { const v = STR.table[k]; return v == null ? '[' + k + ']' : fmt(v, a); }
function L(k, ...a) { const t = L10N[STR.code] || L10N.en; const v = t[k] != null ? t[k] : L10N.en[k]; return v == null ? k : fmt(v, a); }
const zh = () => STR.code === 'zh-Hans';
const langName = c => T('lang.' + c);

function fmtDur(sec) {
  const m = Math.round((sec || 0) / 60);
  if (!sec) return '';
  if (m < 1) return L('under_min');
  return m >= 60 ? L('h_m', Math.floor(m / 60), m % 60) : L('m_only', m);
}
function fmtClock(s) { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; }

function applyStatic() {
  document.documentElement.lang = STR.code;
  $$('[data-key]').forEach(e => { e.textContent = T(e.dataset.key); });
  $$('[data-l]').forEach(e => { e.textContent = L(e.dataset.l); });
  $('#gear').setAttribute('aria-label', L('ui_settings'));
  $('#freshText').textContent = L('fresh');
  $('#namingNote').textContent = (zh() ? '文件名为“<视频名>.tiro.mkv”；' : 'Files are named "<video>.tiro.mkv"; ') + T('output.naming');
  $('#homeNote').textContent = L('data_at', HOME);
  buildTrackRows();
  buildProviders();
}

/* ------------------------------------------------------------------ dot-matrix numerals */
const G = {'0': ['01110', '10001', '10011', '10101', '11001', '10001', '01110'], '1': ['00100', '01100', '00100', '00100', '00100', '00100', '01110'],
  '2': ['01110', '10001', '00001', '00010', '00100', '01000', '11111'], '3': ['11110', '00001', '00001', '01110', '00001', '00001', '11110'],
  '4': ['10001', '10001', '10001', '11111', '00001', '00001', '00001'], '5': ['11111', '10000', '11110', '00001', '00001', '10001', '01110'],
  '6': ['01110', '10000', '10000', '11110', '10001', '10001', '01110'], '7': ['11111', '00001', '00010', '00100', '01000', '01000', '01000'],
  '8': ['01110', '10001', '10001', '01110', '10001', '10001', '01110'], '9': ['01110', '10001', '10001', '01111', '00001', '00001', '01110'],
  '%': ['11001', '11001', '00010', '00100', '01000', '10011', '10011'], 'T': ['11111', '00100', '00100', '00100', '00100', '00100', '00100'],
  'I': ['01110', '00100', '00100', '00100', '00100', '00100', '01110'], 'R': ['11110', '10001', '10001', '11110', '10100', '10010', '10001'],
  'O': ['01110', '10001', '10001', '10001', '10001', '10001', '01110'], '-': ['00000', '00000', '00000', '11111', '00000', '00000', '00000']};
G['0'] = ['01110', '10001', '10001', '10001', '10001', '10001', '01110'];
function drawDM(svg, text) {
  if (svg.dataset.drawn === text) return;
  svg.dataset.drawn = text;
  const h = +svg.dataset.h, p = h / 7, r = p * 0.42; let x = 0, o = '';
  for (const ch of text) { const g = G[ch] || G['-']; for (let j = 0; j < 7; j++) for (let i = 0; i < 5; i++) if (g[j][i] === '1') o += `<circle cx="${(x + i * p + p / 2).toFixed(2)}" cy="${(j * p + p / 2).toFixed(2)}" r="${r.toFixed(2)}" fill="#fff"/>`; x += 6 * p; }
  svg.setAttribute('width', Math.max(1, x - p)); svg.setAttribute('height', h); svg.setAttribute('viewBox', `0 0 ${Math.max(1, x - p)} ${h}`); svg.innerHTML = o;
}

/* ------------------------------------------------------------------ views */
function show(v, page) {
  view = v;
  document.body.classList.remove('v-main', 'v-set', 'v-wm');
  document.body.classList.add('v-' + v);
  if (v === 'set') { setPage = page || setPage; $$('.nv').forEach(n => n.classList.toggle('on', n.dataset.page === setPage)); $$('.pane').forEach(p => p.classList.toggle('on', p.dataset.pane === setPage)); if (setPage === 'translation') loadProviderPage(); }
  if (v === 'wm') { requestAnimationFrame(layoutStage); $('#cv').focus(); }
  hideTip();
}

/* ------------------------------------------------------------------ receive */
window.tiro = {
  receive(kind, data) {
    if (kind === 'render') render(data);
    else if (kind === 'frame') onFrame(data);
    else if (kind === 'compare') onCompare(data);
    else if (kind === 'style_frame') { if (data && data.src) { pvSrc = data.src; $('#pvImg').src = data.src; if (S) renderPreview(S); } }
    else if (kind === 'strings') { STR = data; refreshProvInfo(); applyStatic(); if (S) render(S); }
  }
};

async function refreshProvInfo() { /* provider names follow the language */
  if (!PROV) return;
  for (const p of PROV.order) PROV.list[p].name = T('provider.' + p);
}

/* ------------------------------------------------------------------ render */
let lastSample = null;
function render(st) {
  S = st;
  document.body.classList.toggle('running', !st.idle);
  for (const ev of st.events || []) {
    if (ev.open === 'wm') show('wm');
    else if (ev.open === 'main' && view === 'wm') show('main');
    else if (ev.open === 'settings') { firstRun = !!ev.first; show('set', ev.page); }
    if (ev.alert) alertBox(ev.alert, ev.fix, ev.t);
  }
  const sample = st.pv ? st.pv.source : null;
  if (sample && sample !== lastSample) { lastSample = sample; pvSrc = null; api.style_frame(); }
  if (!sample && lastSample) { lastSample = null; pvSrc = null; }
  renderHero(st); renderQueue(st); renderTracks(st); renderPreview(st); renderCta(st); renderSettings(st); renderWm(st);
}

/* the big preview: real frame, the subtitle look of the chosen track, the watermark boxes */
let pvSrc = null;
function renderPreview(st) {
  const P = st.pv, stage = $('#stagePv'), pv = $('#pv');
  document.body.classList.toggle('has-video', st.videos.length > 0);
  const lbl = $('#pvLbl'), edit = $('#pvEdit');
  if (!P || !pvSrc) { pv.hidden = true; lbl.hidden = true; edit.hidden = true; return; }
  const pad = 14, SW = stage.clientWidth, SH = stage.clientHeight;
  const s = Math.min((SW - 2 * pad) / P.w, (SH - 2 * pad) / P.h);
  const w = Math.max(1, Math.round(P.w * s)), h = Math.max(1, Math.round(P.h * s));
  Object.assign(pv.style, { width: w + 'px', height: h + 'px', left: Math.round((SW - w) / 2) + 'px', top: Math.round((SH - h) / 2) + 'px' });
  pv.hidden = false;
  // subtitle: the track focused in the right panel, else the default track, else the first ticked one
  const ticked = st.tracks.filter(t => t.checked);
  const code = (pvCode && ticked.some(t => t.code === pvCode)) ? pvCode : (ticked.some(t => t.code === st.default) ? st.default : (ticked[0] || {}).code);
  const t = st.tracks.find(x => x.code === code);
  const cap = $('#pvCap');
  const bits = [P.name];
  if (st.tasks.subs && t) {
    const px = t.size === 'auto' ? P.auto_px : +t.size;
    cap.textContent = code === 'original' ? L('sample_original') : (SAMPLE[code] || SAMPLE.en);
    cap.style.fontFamily = `"${t.font}", sans-serif`;
    cap.style.fontSize = Math.max(6, (px || P.h * 0.05) * h / P.h).toFixed(1) + 'px';
    cap.hidden = false;
    bits.push(langName(code), t.font, t.size === 'auto' ? L('auto_px', P.auto_px) : t.size + ' px');
  } else cap.hidden = true;
  lbl.textContent = bits.join(' · '); lbl.title = P.source; lbl.hidden = false;
  // watermark boxes, in the detector's frame coordinates
  const bhtml = (st.tasks.wm ? P.boxes : []).map(b => `<div class="bx${b.kept ? ' kept' : ''}" style="left:${(100 * b.x / P.fw).toFixed(3)}%;top:${(100 * b.y / P.fh).toFixed(3)}%;width:${(100 * b.w / P.fw).toFixed(3)}%;height:${(100 * b.h / P.fh).toFixed(3)}%"></div>`).join('');
  const bx = $('#pvBoxes'); if (bx.dataset.html !== bhtml) { bx.innerHTML = bhtml; bx.dataset.html = bhtml; }
  // the way into the watermark editor for this video
  if (st.tasks.wm && st.idle && P.index >= 0) {
    const txt = P.box_status === 'detecting' ? T('wmstatus.detecting', P.det_pct || 0) : (P.box_status ? T('wmstatus.' + P.box_status) : T('task.wm'));
    $('#pvEditText').textContent = txt;
    edit.classList.toggle('warn', P.box_status === 'mismatch' || P.box_status === 'pending');
    edit.dataset.i = P.index; edit.hidden = false;
  } else edit.hidden = true;
}

function renderHero(st) {
  const banner = $('#gpuBanner');
  banner.hidden = st.gpu !== 'none' && st.python_ok;
  if (!banner.hidden) $('#gpuText').textContent = st.python_ok ? L('gpu_none') : S.message;
  const subsOn = st.tasks.subs, wmOn = st.tasks.wm;
  setSwitch($('#taskSubs'), subsOn, st.idle); setSwitch($('#taskWm'), wmOn, st.idle);
  const hero = $('#hero'), num = $('#heroNum');
  if (st.idle || !st.run) {
    const n = st.todo.count;
    // no job: no counter and no line; the drop zone below says what to do
    hero.classList.toggle('nonum', !n);
    if (n) drawDM(num, String(n).padStart(2, '0'));
    $('#heroT1').textContent = n ? L('pending_n', fmtDur(st.todo.seconds) || '—') : '';
    $('#heroT2').textContent = '';
    return;
  }
  const r = st.run;
  const pct = Math.round(100 * (r.progress || 0)) + '%';
  hero.classList.remove('nonum');
  drawDM(num, pct);
  $('#heroT1').textContent = r.count > 1 ? `${L('of_n', r.index, r.count)} · ${r.name || ''}` : (r.name || '');
  $('#heroT2').textContent = r.activity || '';
  $('#runName').textContent = r.name || '';
  $('#runPct').textContent = pct;
  const chips = (r.steps || []).map(s => {
    const name = L('step_' + s.key);
    let txt = name;
    if (s.state === 'now') txt = name + (s.pct != null ? ` ${s.pct}%` : '');
    else if (s.state === 'wait') txt = name + ' ' + L('wait');
    return `<span class="st ${s.state === 'done' ? 'done' : s.state === 'now' ? 'now' : ''}">${s.state === 'done' ? '<span class="i">&#xE73E;</span>' : ''}${esc(txt)}</span>`;
  });
  $('#pipe').innerHTML = chips.join('<span class="ar i">&#xE76C;</span>');
  const dots = $('#dots'); const width = dots.clientWidth || 500; const count = Math.max(10, Math.floor(width / 9));
  const fill = Math.round(count * (r.progress || 0));
  if (dots.childElementCount !== count) dots.innerHTML = '<i></i>'.repeat(count);
  Array.from(dots.children).forEach((d, k) => d.classList.toggle('f', k < fill));
  const meta = [`<span>${esc(L('count'))}<b>${esc(L('of_n', r.index, r.count))}</b></span>`];
  if (st.paused) meta.unshift(`<span class="paused">${esc(L('paused'))}</span>`);
  if (r.elapsed) meta.push(`<span>${esc(L('elapsed'))}<b>${esc(r.elapsed)}</b></span>`);
  if (r.file_eta) meta.push(`<span>${esc(L('file_left'))}<b>${esc(r.file_eta)}</b></span>`);
  if (r.all_eta && r.count > 1) meta.push(`<span>${esc(L('all_left'))}<b>${esc(r.all_eta)}</b></span>`);
  $('#meta').innerHTML = meta.join('');
}
function setSwitch(b, on, enabled) { b.setAttribute('aria-checked', on ? 'true' : 'false'); b.disabled = !enabled; }

function trackStatus(t) {
  if (t.state === 'done') return t.code === 'original' ? L('st_recognised') : L('st_done');
  if (t.state === 'translating') return (t.pct || 0) + '%';
  if (t.state === 'transcribing') return L('step_recognise') + ' ' + (t.pct || 0) + '%';
  return L('st_' + t.state);
}

function renderQueue(st) {
  const q = $('#queue');
  q.classList.toggle('empty', !st.videos.length);
  q.classList.toggle('multi', st.videos.length > 1);
  $('#qCount').textContent = st.videos.length || '';
  $('#addBtn').disabled = !st.idle;
  $('#mClear').disabled = !st.idle || !st.videos.length;
  $('#mLog').disabled = !st.can.log;
  $('#mOpenOut').disabled = !st.can.open_output;
  const run = st.run, cur = run && !st.idle ? run.index - 1 : -1;
  const curSource = run && run.name;
  const html = st.videos.map(v => {
    let dot = '', detail = '', right = '', cls = 'row';
    const name = esc(v.name);
    if (v.i === st.selected) cls += ' sel';
    if (v.state === 'done') { dot = 'done'; detail = esc(L('done_out', v.output)); right = v.can_open ? `<button class="pill" data-act="open" data-i="${v.i}"><span class="i">&#xE8B7;</span>${esc(L('open_folder'))}</button>` : ''; }
    else if (v.state === 'failed') { dot = 'bad'; detail = `<span class="err">${esc(T('status.failed'))}：${esc(v.error)}</span>`; right = `<button class="pill" data-act="retry" data-i="${v.i}" ${st.idle || st.can.pause ? "" : "disabled"}>${esc(T('videos.retry'))}</button>`; }
    else if (v.state === 'running' && !st.idle) {
      cls += ' cur'; dot = 'now';
      const parts = (run.tracks || []).map(t => `<span>${esc(langName(t.code))} <b>${esc(trackStatus(t))}</b></span>`);
      if (run.wm) parts.push(`<span>${esc(L('step_wm'))} <b>${esc(run.wm.stage === 'inpainting' || run.wm.pct ? L('wm_n_boxes', run.wm.pct, run.wm.boxes) : L('wait'))}</b></span>`);
      detail = `<div class="lg">${parts.join('')}</div>`;
      right = `<span>${Math.round(100 * (v.progress || 0))}%</span>`;
      return `<div class="${cls}" data-i="${v.i}" role="option" aria-selected="${v.i === st.selected}"><span class="s ${dot}" style="margin-top:5px"></span><div><div class="n" title="${esc(v.source)}">${name}</div>${detail}</div><span class="r">${right}</span></div>`;
    }
    else if (v.held) { dot = 'hold'; detail = esc(L('held')); right = `<button class="pill w" data-act="editor" data-i="${v.i}">${esc(L('confirm_wm'))}</button>`; }
    else if (!st.idle) { detail = esc(v.status); right = esc(v.duration); }
    else {
      const bits = [];
      if (v.state === 'probing') bits.push(esc(v.status));
      if (v.w) bits.push(`${v.w}×${v.h}`);
      if (v.w && st.tasks.subs) bits.push(`${esc(L('auto_size'))} ${v.auto_px}`);
      if (v.output) bits.push('→ ' + esc(v.output));
      detail = bits.join('<span class="gap"></span>');
      if (st.tasks.wm && v.box_status) {
        const txt = v.box_status === 'detecting' ? T('wmstatus.detecting', v.det_pct || 0) : T('wmstatus.' + v.box_status);
        right += `<button class="pill ${v.box_status === 'mismatch' || v.box_status === 'pending' ? 'warn' : ''}" data-act="editor" data-i="${v.i}">${esc(txt)}</button>`;
      } else if (st.tasks.wm && v.w) {
        right += `<button class="pill" data-act="editor" data-i="${v.i}">${esc(T('task.wm'))}</button>`;
      }
      right += `<span>${esc(v.duration)}</span><button class="x" data-act="remove" data-i="${v.i}" aria-label="${esc(T('videos.remove'))}">&#xE8BB;</button>`;
    }
    return `<div class="${cls}" data-i="${v.i}" role="option" aria-selected="${v.i === st.selected}"><span class="s ${dot}"></span><div><div class="n" title="${esc(v.source)}">${name}</div><div class="d" title="${esc(v.detail || v.output_full || '')}">${detail}</div></div><span class="r">${right}</span></div>`;
  }).join('');
  const rows = $('#rows');
  if (rows.dataset.html !== html) { const top = rows.scrollTop; rows.innerHTML = html; rows.dataset.html = html; rows.scrollTop = top; }
  $('#saveWhere').textContent = st.output.mode === 'folder' && st.output.folder ? st.output.folder : L('beside');
  const msg = $('#msg');
  let m = '';
  if (!st.idle && st.run && st.run.activity && st.message_is_idle) m = `${st.run.activity} · ${st.run.name}`;
  else if (!st.message_is_idle) m = st.message;
  if (!st.idle && st.run && st.run.activity && (st.message === T('msg.running') || st.message === T('msg.paused'))) m = `${st.run.activity} · ${st.run.name}`;
  msg.textContent = (m || '').split('\n')[0];
  msg.title = m || '';
  msg.classList.toggle('bad', /失败|错误|failed|error/i.test(m) && st.idle);
}

/* subtitle track rows: built once, values refreshed without stealing focus */
let pvCode = null;
function buildTrackRows() {
  if (!CODES.length) return;
  const sizeOpts = `<option value="auto">${esc(L('auto'))}</option>` + SIZES.map(n => `<option value="${n}">${n}</option>`).join('');
  $('#trackRows').innerHTML = CODES.map(c => `
    <div class="lr" data-code="${c}" hidden>
      <button class="rm i" data-f="remove" aria-label="${esc(L('remove_lang', langName(c)))}" title="${esc(L('remove_lang', langName(c)))}">&#xE711;</button>
      <span class="ln">${esc(langName(c))}</span>
      <select class="field" data-f="font" aria-label="${esc(T('subs.font'))} ${esc(langName(c))}">${FONTS.map(f => `<option>${esc(f)}</option>`).join('')}</select>
      <span style="display:flex;gap:4px;min-width:0"><input class="field" data-f="size" style="min-width:0;width:100%" placeholder="${esc(L('auto'))}" aria-label="${esc(T('subs.size'))} ${esc(langName(c))}" spellcheck="false" autocomplete="off"><button type="button" class="field" data-f="auto" style="padding:0 6px;width:auto;flex-shrink:0">${esc(L('auto'))}</button></span>
      <button class="star" data-f="default" aria-pressed="false" aria-label="${esc(T('subs.default'))} ${esc(langName(c))}">&#xE734;</button>
    </div>`).join('') + `<datalist id="sizeList">${SIZES.map(n => `<option value="${n}">`).join('')}<option value="${esc(L('auto'))}"></datalist>`;
  void sizeOpts;
  if (S) renderTracks(S);
}
function sizeLabel(v) { return v === 'auto' ? L('auto') : String(v); }
function renderTracks(st) {
  const panel = $('#langPanel');
  panel.classList.toggle('off', !st.tasks.subs);
  const enabled = st.idle && st.tasks.subs;
  // only the chosen languages are listed; the rest are offered by "+ add language"
  for (const t of st.tracks) {
    const row = $(`.lr[data-code="${t.code}"]`); if (!row) continue;
    row.hidden = !t.checked;
    row.querySelector('[data-f=remove]').disabled = !enabled;
    const font = row.querySelector('[data-f=font]'); if (document.activeElement !== font) font.value = t.font; font.disabled = !enabled || !t.checked;
    row.querySelector('[data-f=auto]').disabled = !enabled || !t.checked;
    const size = row.querySelector('[data-f=size]'); if (document.activeElement !== size) { size.value = sizeLabel(t.size); size.classList.toggle('bad', !validSize(t.size)); } size.disabled = !enabled || !t.checked;
    const star = row.querySelector('[data-f=default]'); const on = st.default === t.code;
    star.setAttribute('aria-pressed', on); star.innerHTML = on ? '&#xE735;' : '&#xE734;'; star.disabled = !enabled;
  }
  const rest = st.tracks.filter(t => !t.checked).map(t => t.code);
  const add = $('#addLang');
  const opts = `<option value="" disabled>${esc(L('add_lang'))}</option>` + rest.map(c => `<option value="${c}">${esc(langName(c))}</option>`).join('');
  if (add.dataset.html !== opts) { add.innerHTML = opts; add.dataset.html = opts; }
  add.value = ''; add.hidden = !rest.length; add.disabled = !enabled; add.setAttribute('aria-label', L('add_lang'));
  $('#fresh').checked = !!st.fresh; $('#fresh').disabled = !enabled;
  // no key saved means no provider summary at all (providers.summary needs the stored key)
  const p = st.provider;
  $('#provDot').classList.toggle('bad', !p);
  const pt = $('#provText'); pt.classList.toggle('bad', !p);
  pt.textContent = p ? modelName(p) : L('key_missing');
  $('#provLine').disabled = !st.idle;
}
/* "claude-sonnet-5-5" -> "Claude Sonnet 5.5"; other model ids are shown as configured; no model -> the service name */
function modelName(p) {
  const m = String(p.model || '').trim();
  const c = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/i.exec(m);
  if (c) return `Claude ${c[1][0].toUpperCase()}${c[1].slice(1).toLowerCase()} ${c[2]}${c[3] ? '.' + c[3] : ''}`;
  return m || p.name || '';
}
function validSize(v) { return v === 'auto' || (/^\d+$/.test(String(v)) && +v >= 8 && +v <= 144); }

function renderCta(st) {
  $('#startBtn').disabled = !st.can.start;
  $('#pauseBtn').disabled = !st.can.pause;
  $('#cancelBtn').disabled = !st.can.cancel;
  $('#pauseText').textContent = st.paused ? T('btn.resume') : T('btn.pause');
  $('#pauseIco').innerHTML = st.paused ? '&#xE768;' : '&#xE769;';
  $('#cancelBtn').setAttribute('aria-label', T('btn.cancel'));
}

function renderSettings(st) {
  $$('[data-out]').forEach(b => { b.setAttribute('aria-checked', st.output.mode === b.dataset.out); b.setAttribute('role', 'radio'); b.disabled = !st.idle; });
  const fb = $('#folderBox'); if (document.activeElement !== fb) fb.value = st.output.folder || ''; fb.disabled = !st.idle;
  $('#browseBtn').disabled = !st.idle;
  $$('#uiSeg button').forEach(b => b.setAttribute('aria-pressed', b.dataset.ui === st.lang));
  const g = $('#gpuLine');
  g.classList.toggle('bad', st.gpu === 'none'); g.classList.toggle('busy', st.gpu === 'checking');
  $('#gpuState').textContent = st.gpu === 'checking' ? L('gpu_checking') : st.gpu === 'none' ? L('gpu_none') : (st.gpu_name ? L('gpu_ok', st.gpu_name) : L('gpu_ok_n'));
  $$('[data-batch]').forEach(b => { const on = st.wm_opts.batch === b.dataset.batch; if (b.classList.contains('opt')) { b.setAttribute('aria-checked', on); b.setAttribute('role', 'radio'); } else b.setAttribute('aria-pressed', on); b.disabled = !st.idle; });
  $$('[data-quality]').forEach(b => { b.setAttribute('aria-checked', st.wm_opts.quality === b.dataset.quality); b.setAttribute('role', 'radio'); b.disabled = !st.idle; });
  $('#logoSet').checked = st.wm_opts.logo; $('#logoWm').checked = st.wm_opts.logo;
  $('#aboutLog').disabled = !st.can.log;
}

/* ------------------------------------------------------------------ settings > translation */
let pp = null; // provider page state
function buildProviders() {
  if (!PROV) return;
  $('#provList').innerHTML = PROV.order.map(p => `<button class="opt" role="radio" data-prov="${p}"><span class="rd"></span><span>${esc(T('provider.' + p))}</span>${p === 'anthropic' ? `<span class="sub">${esc(L('recommended'))}</span>` : p === 'compatible' ? `<span class="sub">${esc(L('own_service'))}</span>` : ''}</button>`).join('');
  if (pp) drawProviderPage();
}
function loadProviderPage() {
  const saved = PROV.saved;
  const cur = saved ? saved.provider : 'anthropic';
  const models = {}; for (const p of PROV.order) models[p] = saved && saved.provider === p ? saved.model : PROV.list[p].model;
  pp = {cur, models, url: saved && saved.provider === 'compatible' ? saved.base_url : '', lists: {}, listState: {}, tried: new Set(), busy: false, status: null};
  $('#keyBox').value = ''; $('#urlBox').value = pp.url;
  drawProviderPage(); fetchModels();
}
function slot() { return pp.cur + '|' + (pp.cur === 'compatible' ? $('#urlBox').value.trim().replace(/\/+$/, '') : ''); }
function drawProviderPage() {
  const p = pp.cur, saved = PROV.saved;
  $('#provHead').textContent = firstRun ? T('setup.heading_first') : L('provider');
  $('#provIntro').textContent = L('provider_sub');
  $$('[data-prov]').forEach(b => b.setAttribute('aria-checked', b.dataset.prov === p));
  const mb = $('#modelBox'); if (document.activeElement !== mb) mb.value = pp.models[p] || '';
  const def = PROV.list[p].model;
  const ids = pp.lists[slot()];
  $('#modelList').innerHTML = (ids || (def ? [def] : [])).map(x => `<option value="${esc(x)}">`).join('');
  let hint = def ? T('setup.model_default', def) : T('setup.model_required');
  const ls = pp.listState[slot()];
  if (ids) hint += '\n' + T('setup.models_found', ids.length); else if (ls === 'loading') hint += '\n' + T('setup.models_loading'); else if (ls === 'failed') hint += '\n' + T('setup.models_failed');
  $('#modelHint').textContent = hint;
  const compat = p === 'compatible';
  $('#urlBox').disabled = !compat; $('#urlWrap').classList.toggle('dis', !compat);
  $('#urlBox').placeholder = compat ? 'https://…/v1' : (zh() ? '仅“其他兼容 OpenAI 的服务”需要填写' : 'Only for other OpenAI-compatible services');
  const same = saved && saved.provider === p;
  $('#keyBox').placeholder = same ? L('key_saved_ph', saved.mask) : L('paste_key');
  $('#keyLink').disabled = !PROV.list[p].keys_page;
  $('#provLater').textContent = T(firstRun ? 'setup.later' : 'setup.cancel');
  const line = $('#testLine');
  if (pp.status) { line.hidden = false; line.className = 'okline' + (pp.status.kind === 'bad' ? ' bad' : pp.status.kind === 'busy' ? ' busy' : ''); $('#testText').textContent = pp.status.text; }
  else line.hidden = true;
  $('#testSave').disabled = pp.busy;
}
async function fetchModels(force) {
  const s = slot(), [p, url] = s.split('|');
  const key = $('#keyBox').value.trim();
  const tryKey = s + '|' + key;
  if ((p === 'compatible' && !url) || pp.listState[s] === 'loading' || (!force && (pp.lists[s] || pp.tried.has(tryKey)))) return;
  if (!key && !(PROV.saved && PROV.saved.provider === p)) return;
  pp.listState[s] = 'loading'; drawProviderPage();
  const ids = await api.list_models(p, url, key);
  if (ids && ids.length) { pp.lists[s] = ids; delete pp.listState[s]; } else { pp.listState[s] = 'failed'; pp.tried.add(tryKey); }
  if (view === 'set' && setPage === 'translation') drawProviderPage();
}
async function testSave() {
  if (pp.busy) return;
  pp.models[pp.cur] = $('#modelBox').value.trim();
  pp.busy = true; pp.status = {kind: 'busy', text: T('setup.testing')}; drawProviderPage();
  const r = await api.test_save(pp.cur, pp.models[pp.cur], $('#urlBox').value.trim(), $('#keyBox').value.trim());
  pp.busy = false;
  if (r && r.ok) { PROV = r.providers; refreshProvInfo(); $('#keyBox').value = ''; pp.status = {kind: 'ok', text: L('test_ok', r.seconds)}; firstRun = false; }
  else pp.status = {kind: 'bad', text: (r && r.message) || T('err.unexpected')};
  drawProviderPage();
}

/* ------------------------------------------------------------------ watermark editor */
let selBox = -1, drawMode = false, frameSrc = null, drag = null, localT = null, cmp = null, cmpTimer = 0;
function renderWm(st) {
  const w = st.wm;
  $('#wmName').textContent = w.name || '';
  $('#wmPos').textContent = w.index >= 0 ? L('pos', w.index + 1, st.videos.length) : '';
  const info = $('#wmInfo'); info.textContent = w.redo && !w.redo_changed && !w.note && !w.error ? L('redo_same') : w.info; info.classList.toggle('bad', !!w.error);
  if (selBox >= w.boxes.length) selBox = -1;
  if (!w.editable && drawMode) drawMode = false;
  $('#tDraw').disabled = !w.editable; $('#tDraw').setAttribute('aria-pressed', drawMode);
  $('#tDel').disabled = !w.editable || selBox < 0;
  $('#tRedetect').disabled = !w.can_redetect;
  $('#tNext').disabled = !w.can_next;
  $('#tTrial').disabled = !w.can_trial;
  $('#tCompare').disabled = !w.has_trial; $('#tCompare').setAttribute('aria-pressed', w.comparing);
  $('#logoWm').disabled = false;
  const go = $('#wmGo'); go.dataset.l = w.redo ? 'redo_go' : 'confirm_go'; go.textContent = L(go.dataset.l);
  go.disabled = !st.can.start || !w.editable || (w.redo && !w.redo_changed);
  $('#cv').classList.toggle('draw', drawMode);
  const hint = $('#drawHint'); hint.hidden = !drawMode; hint.textContent = T('wm.draw_hint');
  $('#cmp').hidden = !w.comparing; $('#cv').style.visibility = w.comparing ? 'hidden' : '';
  if (!w.comparing && cmp) { cmp = null; clearInterval(cmpTimer); }
  const changes = w.changes || [];
  $('#chips').innerHTML = `<span class="k">${esc(changes.length ? L('changes_n', changes.length) : (w.det_state === 'done' ? L('changes_none') : ''))}</span>` +
    changes.map(t => `<button class="pill${Math.abs(t - w.t) < 0.5 ? ' w' : ''}" data-seek="${t}">${esc(fmtClock(t))}</button>`).join('');
  layoutStage(); drawBoxes(); drawTimeline();
}
function onFrame(d) { if (!d) return; frameSrc = d.src; const img = $('#frame'); if (d.src) { img.src = d.src; img.hidden = false; } else img.hidden = true; }
function onCompare(d) {
  clearInterval(cmpTimer); cmp = d;
  if (!d) return;
  $('#cmpLoad').hidden = d.before.length > 0;
  let k = 0; const step = () => { if (!cmp || !cmp.before.length) return; k = (k + 1) % cmp.before.length; $('#cmpA').src = cmp.before[k]; $('#cmpB').src = cmp.after[k]; $('#cmpT').textContent = fmtClock(cmp.start + k / 8); };
  if (d.before.length) { step(); cmpTimer = setInterval(step, 125); }
}
function layoutStage() {
  if (!S || view !== 'wm') return;
  const size = S.wm.size, wrap = $('#cvwrap'), cv = $('#cv');
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (!size || W < 20 || H < 20) { cv.style.width = W + 'px'; cv.style.height = Math.min(H, W * 9 / 16) + 'px'; return; }
  const s = Math.min(W / size[0], H / size[1]);
  cv.style.width = Math.floor(size[0] * s) + 'px'; cv.style.height = Math.floor(size[1] * s) + 'px';
  if (cmp === null) $('#cmpLoad').hidden = !S.wm.comparing ? true : false;
}
function boxLabel(b, i) { return (b.logo ? T('wm.logo_box', i + 1) : T('wm.box', i + 1)) + (b.kept ? ' · ' + T('wm.logo_kept') : '') + (i === selBox ? ' · ' + T('wm.selected') : ''); }
function drawBoxes(live) {
  if (!S) return;
  const w = S.wm, host = $('#boxes');
  if (!w.size) { host.innerHTML = ''; return; }
  const [VW, VH] = w.size;
  const boxes = w.boxes.map((b, i) => (live && live.i === i) ? Object.assign({}, b, live.box) : b);
  host.innerHTML = boxes.map((b, i) => {
    const cls = 'box' + (i === selBox ? ' sel' : '') + (b.dim ? ' dim' : '') + (b.kept ? ' kept' : '');
    const st = `left:${100 * b.x / VW}%;top:${100 * b.y / VH}%;width:${100 * b.w / VW}%;height:${100 * b.h / VH}%`;
    const hs = [[-1, -1], [0, -1], [1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0]].map(([hx, hy]) =>
      `<i data-h="${hx},${hy}" style="left:calc(${(hx + 1) * 50}% - 5px);top:calc(${(hy + 1) * 50}% - 5px);cursor:${hx === hy && hx ? 'nwse' : hx === -hy && hx ? 'nesw' : hx ? 'ew' : 'ns'}-resize"></i>`).join('');
    return `<div class="${cls}" data-b="${i}" style="${st}"><span class="tag${b.y / VH < 0.06 ? ' below' : ''}">${esc(boxLabel(b, i))}</span>${hs}</div>`;
  }).join('') + (live && live.rubber ? `<div class="rubber" style="left:${100 * live.rubber.x / VW}%;top:${100 * live.rubber.y / VH}%;width:${100 * live.rubber.w / VW}%;height:${100 * live.rubber.h / VH}%"></div>` : '');
}
function toVideo(ev) {
  const r = $('#cv').getBoundingClientRect(), [VW, VH] = S.wm.size;
  return [Math.min(Math.max((ev.clientX - r.left) / r.width, 0), 1) * VW, Math.min(Math.max((ev.clientY - r.top) / r.height, 0), 1) * VH];
}
function cvDown(ev) {
  if (!S || !S.wm.size || !S.wm.editable || ev.button !== 0) return;
  $('#cv').focus();
  const p = toVideo(ev);
  if (drawMode) { drag = {mode: 'draw', start: p}; $('#cv').setPointerCapture(ev.pointerId); return; }
  const boxEl = ev.target.closest('.box');
  if (!boxEl) { selBox = -1; renderWm(S); return; }
  const i = +boxEl.dataset.b, b = S.wm.boxes[i];
  selBox = i;
  const h = ev.target.dataset.h ? ev.target.dataset.h.split(',').map(Number) : null;
  drag = {mode: h ? 'resize' : 'move', h, start: p, orig: {x: b.x, y: b.y, w: b.w, h: b.h}, i, moved: false};
  $('#cv').setPointerCapture(ev.pointerId);
  renderWm(S);
}
function cvMove(ev) {
  if (!drag) return;
  const p = toVideo(ev), [VW, VH] = S.wm.size;
  const dx = p[0] - drag.start[0], dy = p[1] - drag.start[1];
  if (drag.mode === 'draw') { const a = drag.start; drag.rect = {x: Math.min(a[0], p[0]), y: Math.min(a[1], p[1]), w: Math.abs(dx), h: Math.abs(dy)}; drawBoxes({rubber: drag.rect}); return; }
  if (!drag.moved && Math.abs(dx) < 1 && Math.abs(dy) < 1) return;
  drag.moved = true;
  const o = drag.orig, min = 8; let box;
  if (drag.mode === 'move') box = {x: Math.round(Math.min(Math.max(o.x + dx, 0), VW - o.w)), y: Math.round(Math.min(Math.max(o.y + dy, 0), VH - o.h)), w: o.w, h: o.h};
  else {
    let [x0, y0, x1, y1] = [o.x, o.y, o.x + o.w, o.y + o.h]; const [hx, hy] = drag.h;
    if (hx < 0) x0 = Math.min(Math.max(0, o.x + dx), x1 - min); else if (hx > 0) x1 = Math.max(Math.min(VW, x1 + dx), x0 + min);
    if (hy < 0) y0 = Math.min(Math.max(0, o.y + dy), y1 - min); else if (hy > 0) y1 = Math.max(Math.min(VH, y1 + dy), y0 + min);
    box = {x: Math.round(x0), y: Math.round(y0), w: Math.round(x1 - x0), h: Math.round(y1 - y0)};
  }
  drag.box = box; drawBoxes({i: drag.i, box});
}
function cvUp() {
  const d = drag; drag = null;
  if (!d) return;
  if (d.mode === 'draw') { drawMode = false; if (d.rect && d.rect.w >= 8 && d.rect.h >= 8) { selBox = S.wm.boxes.length; api.box_add(d.rect.x, d.rect.y, d.rect.w, d.rect.h); } else renderWm(S); return; }
  if (d.moved && d.box) api.box_set(d.i, d.box.x, d.box.y, d.box.w, d.box.h);
}
function drawTimeline(tOverride) {
  if (!S) return;
  const w = S.wm, dur = w.duration || 0, t = tOverride != null ? tOverride : (localT != null ? localT : w.t);
  const f = dur ? Math.min(1, t / dur) : 0;
  $('#tlFill').style.width = (100 * f) + '%'; $('#tlHead').style.left = (100 * f) + '%';
  $('#tlMarks').innerHTML = dur ? (w.changes || []).map(c => `<span class="mk" style="left:${100 * c / dur}%"></span>`).join('') : '';
  const now = $('#tlNow'); now.textContent = dur ? fmtClock(t) : ''; now.style.left = (100 * f) + '%';
  $('#tlEnd').textContent = dur ? fmtClock(dur) : '';
  $('#tl').setAttribute('aria-valuenow', Math.round(t)); $('#tl').setAttribute('aria-valuemax', Math.round(dur));
}
let tlDrag = false;
function tlAt(ev) { const r = $('#tl').getBoundingClientRect(); return Math.min(Math.max((ev.clientX - r.left) / r.width, 0), 1) * (S.wm.duration || 0); }

/* ------------------------------------------------------------------ tooltips and notices */
const TIPS = {
  sizeTip: () => T('subs.hint'), freshTip: () => L('fresh_tip'),
  saveTip: () => `${S && !S.tasks.subs ? L('orig_safe_wm') : L('orig_safe')}\n${S ? S.output.this : ''}\n${S ? S.output.contents : ''}\n${T('output.naming')}`,
  gpuTip: () => T('gpu.none'), modelTip: () => T('setup.model_default', (PROV && pp) ? (PROV.list[pp.cur].model || '—') : ''),
  urlTip: () => T('setup.base_url_hint'), keyTip: () => T('setup.key_hint') + '\n\n' + T('setup.intro', HOME),
};
function showTip(el) {
  const f = TIPS[el.id]; if (!f) return;
  const box = $('#tipbox'); box.textContent = f(); box.hidden = false;
  const r = el.getBoundingClientRect(), bw = box.offsetWidth, bh = box.offsetHeight;
  let x = Math.min(window.innerWidth - bw - 8, Math.max(8, r.left + r.width / 2 - bw / 2)), y = r.top - bh - 8;
  if (y < 8) y = r.bottom + 8;
  box.style.left = x + 'px'; box.style.top = y + 'px';
}
function hideTip() { $('#tipbox').hidden = true; }
/* fix: index of a finished video whose watermark is not fully gone; its button opens the editor at second t, where
   the editor's own button redoes that video with the corrected boxes. */
function alertBox(text, fix, t) {
  $('#toastText').textContent = text;
  const b = $('#toastFix'), has = Number.isInteger(fix);
  b.hidden = !has;
  b.textContent = L('fix_wm');
  b.onclick = has ? async () => { $('#toast').hidden = true; await api.open_editor(fix); if (t) await api.seek(t); } : null;
  $('#toast').hidden = false;
  (has ? b : $('#toastOk')).focus();
}

/* ------------------------------------------------------------------ events */
function wire() {
  $('#gear').onclick = () => show('set', 'general');
  $('#setBack').onclick = () => show('main');
  $$('.nv').forEach(n => n.onclick = () => show('set', n.dataset.page));
  $('#taskSubs').onclick = () => api.set_tasks(!S.tasks.subs, S.tasks.wm);
  $('#taskWm').onclick = () => api.set_tasks(S.tasks.subs, !S.tasks.wm);
  $('#addBtn').onclick = () => api.browse();
  $('#drop').onclick = () => api.browse();
  $('#pvEdit').onclick = e => api.open_editor(+e.currentTarget.dataset.i);
  const menu = $('#menu'), more = $('#moreBtn');
  const closeMenu = () => { menu.hidden = true; more.setAttribute('aria-expanded', 'false'); };
  more.onclick = e => { e.stopPropagation(); const open = menu.hidden; menu.hidden = !open; more.setAttribute('aria-expanded', open); if (open) (menu.querySelector('button:not(:disabled)') || more).focus(); };
  document.addEventListener('click', e => { if (!menu.hidden && !menu.contains(e.target)) closeMenu(); });
  $('#mOpenOut').onclick = () => { closeMenu(); api.open_output(S.selected); };
  $('#mClear').onclick = () => { closeMenu(); api.clear(); };
  $('#mLog').onclick = () => { closeMenu(); api.open_log(); };
  $('#aboutLog').onclick = () => api.open_log();
  $('#aboutOut').onclick = () => api.open_output(S.selected);
  $('#saveChange').onclick = () => show('set', 'general');
  $('#rows').addEventListener('click', e => {
    const act = e.target.closest('[data-act]'); const row = e.target.closest('.row');
    if (act) {
      e.stopPropagation(); const i = +act.dataset.i;
      if (act.dataset.act === 'remove') api.remove([i]);
      else if (act.dataset.act === 'open') api.open_output(i);
      else if (act.dataset.act === 'retry') api.retry(i);
      else if (act.dataset.act === 'editor') api.open_editor(i);
      return;
    }
    if (row) { api.select(+row.dataset.i); $('#rows').focus(); }
  });
  $('#rows').addEventListener('dblclick', e => { const row = e.target.closest('.row'); if (row && S.tasks.wm && S.idle) api.open_editor(+row.dataset.i); });
  // subtitle rows
  $('#trackRows').addEventListener('click', e => {
    const b = e.target.closest('button[data-f]'); if (!b) return;
    const row = b.closest('.lr'), code = row.dataset.code;
    if (b.dataset.f === 'remove') {
      // keep keyboard focus in the list: the next shown row's remove button, else the add control
      const next = Array.from($$('#trackRows .lr')).filter(r => !r.hidden && r !== row)[0];
      if (pvCode === code) pvCode = null;
      api.set_track(code, 'checked', false);
      (next ? next.querySelector('[data-f=remove]') : $('#addLang')).focus();
    } else if (b.dataset.f === 'auto') { pvCode = code; api.set_track(code, 'size', 'auto'); } else { pvCode = code; api.set_track(code, 'default', true); }
  });
  $('#addLang').addEventListener('change', e => {
    const code = e.target.value; if (!code) return;
    pvCode = code; api.set_track(code, 'checked', true);
  });
  $('#trackRows').addEventListener('change', e => {
    const f = e.target.dataset.f; if (!f) return;
    const code = e.target.closest('.lr').dataset.code; pvCode = code;
    let v = e.target.value.trim(); if (f === 'size' && (v === L('auto') || v === '' || /^auto$/i.test(v))) v = 'auto';
    api.set_track(code, f, v);
  });
  $('#trackRows').addEventListener('focusin', e => { const r = e.target.closest('.lr'); if (r) { pvCode = r.dataset.code; if (S) renderTracks(S); } });
  $('#trackRows').addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.dataset.f === 'size') e.target.blur(); });
  $('#fresh').onchange = e => api.set_fresh(e.target.checked);
  $('#provLine').onclick = () => { firstRun = false; show('set', 'translation'); };
  $('#startBtn').onclick = () => api.start(false);
  $('#pauseBtn').onclick = () => api.pause();
  $('#cancelBtn').onclick = () => api.cancel();
  // settings
  $$('[data-out]').forEach(b => b.onclick = () => api.set_output(b.dataset.out, null));
  $('#folderBox').addEventListener('change', e => api.set_output('folder', e.target.value));
  $('#folderBox').addEventListener('keydown', e => { if (e.key === 'Enter') e.target.blur(); });
  $('#browseBtn').onclick = () => api.pick_folder();
  $$('#uiSeg button').forEach(b => b.onclick = () => api.set_ui_language(b.dataset.ui));
  $$('[data-batch]').forEach(b => b.onclick = () => api.set_wm_option('batch', b.dataset.batch));
  $$('[data-quality]').forEach(b => b.onclick = () => api.set_wm_option('quality', b.dataset.quality));
  $('#logoSet').onchange = e => api.set_wm_option('logo', e.target.checked);
  $('#logoWm').onchange = e => api.set_wm_option('logo', e.target.checked);
  $('#provList').addEventListener('click', e => {
    const b = e.target.closest('[data-prov]'); if (!b || !pp) return;
    pp.models[pp.cur] = $('#modelBox').value.trim(); pp.cur = b.dataset.prov; pp.status = null;
    $('#modelBox').value = pp.models[pp.cur] || ''; drawProviderPage(); fetchModels();
  });
  $('#refreshModels').onclick = () => fetchModels(true);
  $('#keyBox').addEventListener('input', () => { if (pp && !pp.busy && pp.status) { pp.status = null; drawProviderPage(); } });
  $('#keyBox').addEventListener('blur', () => fetchModels());
  $('#urlBox').addEventListener('blur', () => { drawProviderPage(); fetchModels(); });
  $('#keyLink').onclick = () => { const u = PROV.list[pp.cur].keys_page; if (u) api.open_url(u); };
  $('#testSave').onclick = testSave;
  $('#provLater').onclick = () => { firstRun = false; show('main'); };
  $('[data-pane=translation]').addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') testSave(); });
  // editor
  $('#wmBack').onclick = () => { api.close_editor(); show('main'); };
  $('#wmGo').onclick = () => api.start(true);
  $('#tDraw').onclick = () => { drawMode = !drawMode; renderWm(S); $('#cv').focus(); };
  $('#tDel').onclick = () => { if (selBox >= 0) { api.box_delete(selBox); selBox = -1; } };
  $('#tRedetect').onclick = () => { selBox = -1; api.redetect(); };
  $('#tNext').onclick = () => api.next_change();
  $('#tTrial').onclick = () => api.trial();
  $('#tCompare').onclick = () => api.toggle_compare();
  $('#chips').addEventListener('click', e => { const b = e.target.closest('[data-seek]'); if (b) api.seek(+b.dataset.seek); });
  const cv = $('#cv');
  cv.addEventListener('pointerdown', cvDown); cv.addEventListener('pointermove', cvMove);
  cv.addEventListener('pointerup', cvUp); cv.addEventListener('pointercancel', () => { drag = null; drawBoxes(); });
  const tl = $('#tl');
  tl.addEventListener('pointerdown', e => { if (!S.wm.duration || S.wm.comparing) return; tlDrag = true; tl.setPointerCapture(e.pointerId); localT = tlAt(e); drawTimeline(); });
  tl.addEventListener('pointermove', e => { if (tlDrag) { localT = tlAt(e); drawTimeline(); } });
  tl.addEventListener('pointerup', () => { if (tlDrag) { tlDrag = false; const t = localT; localT = null; api.seek(t); } });
  window.addEventListener('resize', () => { layoutStage(); if (S) { renderHero(S); renderTracks(S); renderPreview(S); } });
  // drag-over look (the drop itself is taken by webui.main on the document)
  let depth = 0;
  document.body.addEventListener('dragenter', () => { depth++; document.body.classList.add('dragging'); });
  // a drop is only allowed where dragover is cancelled; without this WebView2 refuses the files
  document.addEventListener('dragover', e => { e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = S && S.idle ? 'copy' : 'none'; });
  document.body.addEventListener('dragleave', () => { if (--depth <= 0) { depth = 0; document.body.classList.remove('dragging'); } });
  document.body.addEventListener('drop', () => { depth = 0; document.body.classList.remove('dragging'); });
  // tooltips
  $$('.tip').forEach(el => { el.tabIndex = 0; el.setAttribute('role', 'button'); el.setAttribute('aria-label', '?');
    el.addEventListener('mouseenter', () => showTip(el)); el.addEventListener('mouseleave', hideTip);
    el.addEventListener('focus', () => showTip(el)); el.addEventListener('blur', hideTip); });
  $('#toastOk').onclick = () => { $('#toast').hidden = true; };
  // keyboard
  document.addEventListener('keydown', e => {
    const typing = /INPUT|SELECT|TEXTAREA/.test(e.target.tagName);
    if (e.key === 'Escape') { hideTip(); if (!$('#toast').hidden) { $('#toast').hidden = true; return; } if (!menu.hidden) { closeMenu(); more.focus(); return; }
      if (view === 'wm') { if (drawMode) { drawMode = false; renderWm(S); } else if (selBox >= 0) { selBox = -1; renderWm(S); } return; }
      if (view === 'set' && !typing) { show('main'); return; } }
    if (typing || !S) return;
    if (view === 'main') {
      if ((e.key === 'Delete' || e.key === 'Backspace') && S.selected >= 0 && S.idle) { e.preventDefault(); api.remove([S.selected]); }
      else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && S.videos.length && e.target.closest('#rows')) {
        e.preventDefault(); const n = Math.min(S.videos.length - 1, Math.max(0, S.selected + (e.key === 'ArrowDown' ? 1 : -1))); api.select(n);
      }
    } else if (view === 'wm') {
      if ((e.key === 'Delete' || e.key === 'Backspace') && selBox >= 0 && S.wm.editable) { e.preventDefault(); api.box_delete(selBox); selBox = -1; }
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); const step = (e.shiftKey ? 10 : 1) * (e.key === 'ArrowLeft' ? -1 : 1); api.seek((S.wm.t || 0) + step); }
      else if (e.key.toLowerCase() === 'n') api.next_change();
    }
  });
}

/* ------------------------------------------------------------------ boot */
async function boot() {
  api = window.pywebview.api;
  const init = await api.ready();
  STR = init.strings; FONTS = init.fonts; SIZES = init.sizes; CODES = init.codes; PROV = init.providers; HOME = init.home || '';
  firstRun = !!init.first_run;
  drawDM($('.logo'), 'TIRO');
  wire(); applyStatic();
  show(firstRun ? 'set' : 'main', firstRun ? 'translation' : undefined);
  render(init.state);
  document.body.classList.remove('booting');
}
if (window.pywebview && window.pywebview.api && window.pywebview.api.ready) boot();
else window.addEventListener('pywebviewready', boot, {once: true});
