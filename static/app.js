'use strict';

const $ = (sel) => document.querySelector(sel);

const state = {
  es: null,          // 当前 EventSource
  cat: null,         // 当前分类 courses/signs/homeworks/exams
  keyword: '',       // 签到页签的课程名搜索关键词
  accounts: [],      // 多账号：[{phone, name, uid, current}]
  currentAccount: '', // 当前操作账号（手机号）
  accountCourses: {}, // phone -> 课程缓存
  student: null,
  courses: [],       // 当前账号的课程（查询页签用）
  finished: false,
};

const CAT_META = {
  courses: { title: '课程列表' },
  signs: { title: '正在进行的签到' },
  homeworks: { title: '待完成作业' },
  exams: { title: '考试列表' },
};

const COLUMNS = {
  courses: ['课程名称', '授课老师', '课程ID', '班级ID'],
  signs: ['课程', '课程ID', '授课老师', '签到名称', '签到类型', '状态', '已签到/总人数', '开始时间', '结束时间', '操作'],
  homeworks: ['课程', '课程ID', '授课老师', '作业名称', '状态', '截止时间', '详情'],
  exams: ['课程', '课程ID', '授课老师', '考试名称', '状态', '截止时间', '详情'],
};

const EMPTY_TIP = {
  signs: '当前没有正在进行且未签到的签到',
  homeworks: '没有待完成的作业',
  exams: '没有考试记录',
};

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

function badge(text, kind) {
  return '<span class="badge ' + kind + '">' + esc(text) + '</span>';
}

function typeBadge(type) {
  const map = {
    '普通签到': 'b-blue', '拍照签到': 'b-purple', '手势签到': 'b-orange',
    '位置签到': 'b-green', '二维码签到': 'b-cyan', '签到码签到': 'b-red',
  };
  return badge(type || '未知', map[type] || 'b-gray');
}

function statusBadge(text) {
  if (!text) return '<span class="muted">-</span>';
  if (text.indexOf('未') !== -1) return badge(text, 'b-orange');
  if (text.indexOf('已') !== -1) return badge(text, 'b-green');
  return badge(text, 'b-gray');
}

function showView(id) {
  ['view-login', 'view-menu', 'view-result', 'view-study'].forEach((view) => {
    $('#' + view).hidden = view !== id;
  });
}

function setStatus(text) { $('#result-status').textContent = text; }
function showSpinner(show) { $('#spinner').hidden = !show; }

// ---------------------------------------------------------------- 登录

async function doLogin() {
  const phone = $('#input-phone').value.trim();
  const password = $('#input-password').value;
  const errorEl = $('#login-error');
  errorEl.hidden = true;
  if (!phone || !password) {
    errorEl.textContent = '请输入账号和密码';
    errorEl.hidden = false;
    return;
  }
  const btn = $('#btn-login');
  btn.disabled = true;
  btn.textContent = '登录中…';
  try {
    const res = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, password }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      errorEl.textContent = data.message || '登录失败';
      errorEl.hidden = false;
      return;
    }
    state.accounts = data.accounts || [];
    state.currentAccount = data.current || phone;
    state.accountCourses[state.currentAccount] = data.courses || [];
    state.courses = data.courses || [];
    state.student = data.student || {};
    renderAccountBar();
    showView('view-menu');
  } catch (err) {
    errorEl.textContent = '网络错误：' + err.message;
    errorEl.hidden = false;
  } finally {
    btn.disabled = false;
    btn.textContent = '登 录';
  }
}

// 顶栏账号切换器渲染
function renderAccountBar() {
  const select = $('#account-select');
  select.innerHTML = '';
  state.accounts.forEach((account) => {
    const option = document.createElement('option');
    option.value = account.phone;
    option.textContent = (account.name || account.phone) +
      '（' + account.phone + '）';
    option.selected = account.phone === state.currentAccount;
    select.appendChild(option);
  });
  const hasAccounts = state.accounts.length > 0;
  select.hidden = !hasAccounts;
  $('#btn-add-account').hidden = !hasAccounts;
  $('#btn-logout').hidden = !hasAccounts;
}

// 切换当前操作账号（查询/签到作用对象）
async function switchAccount(phone) {
  if (!phone || phone === state.currentAccount) return;
  try {
    const res = await fetch('/api/account/switch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account: phone }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) return;
    state.accounts = data.accounts || [];
    state.currentAccount = data.current || phone;
    state.courses = state.accountCourses[state.currentAccount] || [];
    closeStream();
    renderAccountBar();
    showView('view-menu');
  } catch (err) { /* 忽略切换失败 */ }
}

async function doLogout() {
  closeStream();
  try {
    const res = await fetch('/api/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account: state.currentAccount }),
    });
    const data = await res.json();
    state.accounts = data.accounts || [];
    state.currentAccount = data.current || '';
    delete state.accountCourses[state.currentAccount];
  } catch (e) { /* 忽略 */ }
  if (!state.accounts.length) {
    state.student = null;
    state.courses = [];
    renderAccountBar();
    $('#input-password').value = '';
    showView('view-login');
  } else {
    renderAccountBar();
    showView('view-menu');
  }
}

// ---------------------------------------------------------------- 抓取入口

function openCategory(cat) {
  closeStream();
  state.cat = cat;
  state.finished = false;
  state.keyword = '';
  showView('view-result');
  $('#result-title').textContent = CAT_META[cat].title;
  // 课程名搜索栏仅签到页签显示
  $('#sign-search-bar').hidden = cat !== 'signs';
  resetTable(cat);
  if (cat === 'courses') {
    renderCourses();
  } else {
    streamSSE(cat);
  }
}

function resetTable(cat) {
  $('#result-head').innerHTML = COLUMNS[cat]
    .map((name) => '<th>' + esc(name) + '</th>').join('');
  $('#result-tbody').innerHTML = '';
  $('#empty-tip').hidden = true;
  $('#error-list').hidden = true;
  $('#error-list').innerHTML = '';
  setStatus('');
}

async function renderCourses() {
  showSpinner(true);
  setStatus('正在获取课程…');
  let courses = state.courses;
  if (!courses.length) {
    try {
      const res = await fetch('/api/courses?account=' +
        encodeURIComponent(state.currentAccount));
      const data = await res.json();
      if (res.ok && data.ok) {
        courses = data.courses || [];
        state.courses = courses;
        state.accountCourses[state.currentAccount] = courses;
      }
    } catch (err) { /* 回退使用缓存 */ }
  }
  courses.forEach(appendCourseRow);
  state.finished = true;
  showSpinner(false);
  setStatus('共 ' + courses.length + ' 门课程');
  if (!courses.length) showEmptyTip('未获取到课程，请点击「重新抓取」重试');
}

function appendCourseRow(course) {
  appendRow([
    esc(course.name || '(未命名)'),
    esc(course.teacher || '-'),
    esc(course.courseId || '-'),
    esc(course.clazzId || '-'),
  ]);
}

function showEmptyTip(text) {
  const tip = $('#empty-tip');
  tip.textContent = text;
  tip.hidden = false;
}

function addError(text) {
  const list = $('#error-list');
  const item = document.createElement('div');
  item.className = 'error-item';
  item.textContent = text;
  list.appendChild(item);
  list.hidden = false;
}

// ---------------------------------------------------------------- SSE 流式抓取

async function streamSSE(cat, keyword) {
  showSpinner(true);
  setStatus('正在连接…');
  try {
    const check = await fetch('/api/status').then((r) => r.json());
    if (!check.loggedIn) {
      showSpinner(false);
      setStatus('');
      showView('view-login');
      return;
    }
  } catch (err) { /* 状态检查失败不阻断，继续尝试 SSE */ }

  state.keyword = keyword || '';
  const params = new URLSearchParams();
  if (state.keyword) params.set('keyword', state.keyword);
  if (state.currentAccount) params.set('account', state.currentAccount);
  const qs = params.toString();
  const es = new EventSource('/api/' + cat + (qs ? '?' + qs : ''));
  state.es = es;
  let rowCount = 0;

  es.onmessage = (ev) => {
    let payload;
    try { payload = JSON.parse(ev.data); } catch (e) { return; }
    if (payload.type === 'meta') {
      setStatus(state.keyword
        ? '搜索「' + state.keyword + '」：匹配 ' + payload.total + ' 门课程…'
        : '开始抓取，共 ' + payload.total + ' 门课程…');
    } else if (payload.type === 'course') {
      setStatus('正在抓取 ' + payload.index + '/' + payload.total +
        '：' + payload.course.name);
      payload.rows.forEach((row) => appendTaskRow(cat, payload.course, row));
      rowCount += payload.rows.length;
      if (payload.error) addError(payload.course.name + '：' + payload.error);
    } else if (payload.type === 'done') {
      state.finished = true;
      closeStream();
      showSpinner(false);
      setStatus('抓取完成 · 共 ' + rowCount + ' 条');
      if (!rowCount) {
        showEmptyTip(state.keyword
          ? '没有找到名称包含「' + state.keyword + '」的课程或该课程没有签到记录'
          : (EMPTY_TIP[cat] || '没有符合条件的记录'));
      }
    }
  };

  es.onerror = () => {
    if (!state.finished) setStatus('连接中断，请点击「重新抓取」重试');
    closeStream();
    showSpinner(false);
  };
}

function appendTaskRow(cat, course, row) {
  const base = [
    esc(course.name || '(未命名)'),
    esc(course.courseId || '-'),
    esc(course.teacher || '-'),
  ];
  let cells;
  if (cat === 'signs') {
    const canSign = row.activeId && row.signStatus === '未签到' &&
      row.ongoing !== false;
    const hasCount = row.signedCount !== '' && row.signedCount != null;
    const countCell = hasCount
      ? esc(row.signedCount) + '/' +
        esc(row.totalCount == null || row.totalCount === '' ? '-' : row.totalCount)
      : '<span class="muted">-</span>';
    cells = base.concat([
      esc(row.name || '-'),
      typeBadge(row.signType),
      statusBadge(row.signStatus),
      countCell,
      esc(row.startTime || '-'),
      esc(row.endTime || '-'),
      canSign
        ? '<button class="btn-ghost btn-sign" data-course-id="' + esc(course.courseId) +
          '" data-class-id="' + esc(course.clazzId) +
          '" data-active-id="' + esc(row.activeId) +
          '" data-name="' + esc(row.name) +
          '">远程签到</button>'
        : '<span class="muted">-</span>',
    ]);
  } else {  // homeworks / exams
    cells = base.concat([
      esc(row.title || '-'),
      statusBadge(row.status),
      esc(row.deadline || '-'),
      row.url
        ? '<a class="detail-link" href="' + esc(row.url) + '" target="_blank" rel="noopener">查看</a>'
        : '<span class="muted">-</span>',
    ]);
  }
  appendRow(cells);
}

function appendRow(cells) {
  const tr = document.createElement('tr');
  tr.innerHTML = cells.map((cell) => '<td>' + cell + '</td>').join('');
  $('#result-tbody').appendChild(tr);
}

function closeStream() {
  if (state.es) {
    state.es.close();
    state.es = null;
  }
}

// ---------------------------------------------------------------- 章节自动化学习（多账号并行）

// 每账号一个学习会话：phone -> {es, running, chapter, currentVideoLine, els}
const studySessions = {};
// 配置区当前选中账号的课程章节缓存
const studyConfig = { chapters: [] };

function openStudy() {
  showView('view-study');
  // 账号下拉：与顶栏账号列表同步
  const accountSelect = $('#study-account');
  accountSelect.innerHTML = '';
  state.accounts.forEach((account) => {
    const option = document.createElement('option');
    option.value = account.phone;
    option.textContent = (account.name || account.phone) +
      '（' + account.phone + '）';
    option.selected = account.phone === state.currentAccount;
    accountSelect.appendChild(option);
  });
  if (state.accounts.length) loadStudyCourses(accountSelect.value);
}

// 学习页切换账号 → 加载该账号课程
async function loadStudyCourses(phone) {
  const select = $('#study-course');
  select.innerHTML = '';
  $('#chapter-panel').hidden = true;
  studyConfig.chapters = [];
  if (!phone) return;
  let courses = state.accountCourses[phone];
  if (!courses || !courses.length) {
    try {
      const res = await fetch('/api/courses?account=' +
        encodeURIComponent(phone));
      const data = await res.json();
      if (res.ok && data.ok) {
        courses = data.courses || [];
        state.accountCourses[phone] = courses;
      }
    } catch (err) { courses = []; }
  }
  (courses || []).forEach((course) => {
    const option = document.createElement('option');
    option.value = course.courseId;
    option.textContent = (course.name || '(未命名)') +
      '（' + (course.teacher || '-') + '）';
    select.appendChild(option);
  });
}

async function loadChapters() {
  const phone = $('#study-account').value;
  const courseId = $('#study-course').value;
  if (!phone) { alert('请先选择账号'); return; }
  if (!courseId) { alert('请先选择课程'); return; }
  const btn = $('#btn-load-chapters');
  btn.disabled = true;
  btn.textContent = '加载中…';
  try {
    const res = await fetch('/api/study/chapters?account=' +
      encodeURIComponent(phone) + '&courseId=' + encodeURIComponent(courseId));
    const data = await res.json();
    if (!res.ok || !data.ok) {
      alert(data.message || data.error || '章节获取失败：未知错误');
      return;
    }
    studyConfig.chapters = data.chapters || [];
    if (studyConfig.chapters.length === 0) {
      alert('未获取到章节数据：该课程可能暂无章节，或学习通页面结构已更新，请稍后重试');
    }
    renderChapters();
  } catch (err) {
    alert('网络错误：' + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '加载章节';
  }
}

function renderChapters() {
  const list = $('#chapter-list');
  list.innerHTML = '';
  studyConfig.chapters.forEach((chapter, index) => {
    const li = document.createElement('li');
    li.className = 'chapter-item';
    li.innerHTML =
      '<label class="check"><input type="checkbox" class="chapter-check" value="' +
      esc(chapter.knowledgeId) + '" checked> ' +
      '<span class="chapter-name">' + esc(chapter.name || ('章节 ' + (index + 1))) +
      (chapter.finished ? ' ' + '<span class="badge b-green">已完成</span>' : '') +
      '</span></label>';
    list.appendChild(li);
  });
  $('#chapter-panel').hidden = studyConfig.chapters.length === 0;
  $('#chapter-count').textContent = '共 ' + studyConfig.chapters.length + ' 个章节';
}

async function startStudy() {
  const phone = $('#study-account').value;
  if (!phone) { alert('请先选择账号'); return; }
  if (studySessions[phone] && studySessions[phone].running) {
    alert('该账号已有学习任务进行中');
    return;
  }
  const knowledgeIds = Array.from(document.querySelectorAll('.chapter-check:checked'))
    .map((input) => input.value);
  if (!knowledgeIds.length) { alert('请至少选择一个章节'); return; }
  const doVideo = $('#study-video').checked;
  const doDoc = $('#study-doc').checked;
  const doQuiz = $('#study-quiz').checked;
  if (!doVideo && !doDoc && !doQuiz) { alert('请至少选择一种任务类型'); return; }
  const payload = {
    account: phone,
    courseId: $('#study-course').value,
    knowledgeIds,
    speed: parseFloat($('#study-speed').value) || 1,
    doVideo,
    doDoc,
    doQuiz,
    review: $('#study-review').checked,
    ai: {
      baseUrl: $('#ai-base-url').value.trim(),
      apiKey: $('#ai-key').value.trim(),
      model: $('#ai-model').value.trim(),
    },
  };
  if (doQuiz && !payload.ai.apiKey) {
    if (!confirm('未配置 AI API Key，测验将被跳过。继续吗？')) return;
  }
  try {
    const res = await fetch('/api/study/prepare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) { alert(data.message || '启动失败'); return; }
    if (data.warning) alert(data.warning);
  } catch (err) {
    alert('网络错误：' + err.message);
    return;
  }

  // 为该账号创建独立进度面板并开始接收事件流
  const session = createStudySession(phone);
  const es = new EventSource('/api/study/run?account=' +
    encodeURIComponent(phone));
  session.es = es;
  session.running = true;
  es.onmessage = (ev) => {
    let event;
    try { event = JSON.parse(ev.data); } catch (e) { return; }
    handleStudyEvent(session, event);
  };
  es.onerror = () => {
    if (session.running) addStudyLog(session, 'log', '连接中断');
    finishStudy(session);
  };
}

// 创建（或复用）某账号的学习进度面板
function createStudySession(phone) {
  if (studySessions[phone]) {
    const old = studySessions[phone];
    if (old.es) old.es.close();
    old.panel.remove();
  }
  const account = state.accounts.find((a) => a.phone === phone) || {};
  const panel = document.createElement('div');
  panel.className = 'card study-session';
  panel.innerHTML =
    '<div class="study-session-head">' +
    '  <div><h3>' + esc(account.name || phone) +
    '（' + esc(phone) + '）</h3>' +
    '  <span class="session-meta"></span></div>' +
    '  <button class="btn-ghost btn-stop-session" type="button">停止</button>' +
    '</div>' +
    '<div class="study-stats">' +
    '  <span>章节 <b class="stat-chapters">0/0</b></span>' +
    '  <span>视频 <b class="stat-videos">0</b></span>' +
    '  <span>文档 <b class="stat-docs">0</b></span>' +
    '  <span>测验 <b class="stat-quizzes">0</b></span>' +
    '  <span>错误 <b class="stat-errors">0</b></span>' +
    '  <span>已运行 <b class="stat-elapsed">0 分钟</b></span>' +
    '</div>' +
    '<div class="study-now">' +
    '  <div class="study-now-head">' +
    '    <span class="now-pos muted">准备中…</span>' +
    '    <b class="now-pct"></b>' +
    '  </div>' +
    '  <div class="progress-bar task"><div class="progress-fill task-fill task-progress" style="width:0%"></div></div>' +
    '</div>' +
    '<div class="progress-bar"><div class="progress-fill study-progress" style="width:0%"></div></div>' +
    '<div class="study-log"></div>';
  $('#study-logs').appendChild(panel);
  const session = {
    phone,
    es: null,
    running: false,
    chapter: '',
    currentVideoLine: null,
    panel,
    els: {
      chapters: panel.querySelector('.stat-chapters'),
      videos: panel.querySelector('.stat-videos'),
      docs: panel.querySelector('.stat-docs'),
      quizzes: panel.querySelector('.stat-quizzes'),
      errors: panel.querySelector('.stat-errors'),
      elapsed: panel.querySelector('.stat-elapsed'),
      meta: panel.querySelector('.session-meta'),
      nowPos: panel.querySelector('.now-pos'),
      nowPct: panel.querySelector('.now-pct'),
      taskProgress: panel.querySelector('.task-progress'),
      studyProgress: panel.querySelector('.study-progress'),
      log: panel.querySelector('.study-log'),
      stopBtn: panel.querySelector('.btn-stop-session'),
    },
  };
  session.els.stopBtn.addEventListener('click', () => stopStudy(session));
  studySessions[phone] = session;
  return session;
}

function finishStudy(session) {
  session.running = false;
  if (session.es) {
    session.es.close();
    session.es = null;
  }
  session.els.stopBtn.textContent = '已结束';
  session.els.stopBtn.disabled = true;
}

async function stopStudy(session) {
  try {
    await fetch('/api/study/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account: session.phone }),
    });
  } catch (e) { /* 忽略 */ }
  addStudyLog(session, 'log', '正在停止…（等待当前任务点结束）');
}

function handleStudyEvent(session, event) {
  switch (event.type) {
    case 'meta':
      addStudyLog(session, 'log', '任务开始，共 ' +
        (event.stats.chaptersTotal || 0) + ' 个章节');
      break;
    case 'chapter_start':
      session.chapter = event.name || '';
      setNowPosition(session, '章节「' + session.chapter + '」加载任务点中…', 0);
      addStudyLog(session, 'chapter', '▶ ' + (event.name || ''));
      break;
    case 'chapter_done':
      if (event.stats) {
        setStudyStats(session, event.stats);
        setStudyProgress(session, (event.stats.chaptersDone || 0) /
          Math.max(event.stats.chaptersTotal || 0, 1));
      }
      addStudyLog(session, 'done', '√ 章节完成：' + (event.name || ''));
      break;
    case 'video_start':
      session.currentVideoLine = addStudyLog(session, 'video',
        '视频：' + (event.name || '') + ' 0%');
      setNowPosition(session, '视频「' + (event.name || '') + '」播放中', 0);
      setTaskProgress(session, 0);
      break;
    case 'video_progress':
      if (session.currentVideoLine) {
        const percent = event.duration
          ? Math.round(event.played / event.duration * 100) : 0;
        session.currentVideoLine.textContent =
          '视频：' + (event.name || '') + ' ' + percent + '%（' +
          event.played + '/' + event.duration + ' 秒）';
        setNowPosition(session, '视频「' + (event.name || '') + '」播放中 ' +
          event.played + '/' + event.duration + ' 秒', percent);
        setTaskProgress(session, percent);
      }
      break;
    case 'video_done':
      addStudyLog(session, 'done', '√ 视频完成：' + (event.name || '') +
        '（' + event.played + '/' + event.duration + ' 秒）');
      session.currentVideoLine = null;
      setNowPosition(session, '视频「' + (event.name || '') + '」已完成', 100);
      setTaskProgress(session, 100);
      break;
    case 'doc_start':
      addStudyLog(session, 'video', '阅读文档：' + (event.name || ''));
      setNowPosition(session, '文档「' + (event.name || '') + '」翻页阅读中…', 0);
      setTaskProgress(session, 0);
      break;
    case 'doc_progress': {
      const pct = event.total
        ? Math.round((event.page || 0) / event.total * 100) : 0;
      setNowPosition(session, '文档「' + (event.name || '') + '」阅读 ' +
        (event.page || 0) + '/' + (event.total || 0) + ' 页', pct);
      setTaskProgress(session, pct);
      break;
    }
    case 'doc_done':
      addStudyLog(session, 'done', '√ 文档已读：' + (event.name || ''));
      setNowPosition(session, '文档「' + (event.name || '') + '」已完成', 100);
      setTaskProgress(session, 100);
      break;
    case 'quiz_start':
      addStudyLog(session, 'chapter', '✎ 开始测验：' + (event.name || ''));
      setNowPosition(session, '测验「' + (event.name || '') + '」答题中', 0);
      setTaskProgress(session, 0);
      break;
    case 'quiz_done':
      addStudyLog(session, 'done', '√ 测验完成：' + (event.name || '') +
        '（对 ' + (event.correct || 0) + '/' + (event.total || 0) + ' 题）');
      renderQuizAnswers(session, event);
      setNowPosition(session, '测验「' + (event.name || '') + '」已完成', 100);
      setTaskProgress(session, 100);
      break;
    case 'quiz_error':
      addStudyLog(session, 'error', '测验失败：' + (event.message || ''));
      break;
    case 'error':
      addStudyLog(session, 'error', '× ' + (event.message || '未知错误'));
      break;
    case 'fatal':
      addStudyLog(session, 'error', '✖ ' + (event.message || '任务异常终止'));
      finishStudy(session);
      break;
    case 'log':
      addStudyLog(session, 'log', event.message || '');
      break;
    case 'heartbeat':
      handleHeartbeat(session, event);
      break;
    case 'done':
      if (event.stats) setStudyStats(session, event.stats);
      setStudyProgress(session, 1);
      setNowPosition(session, '全部任务已完成', 100);
      setTaskProgress(session, 100);
      addStudyLog(session, 'done', '全部完成：章节 ' +
        (event.stats.chaptersDone || 0) + '/' +
        (event.stats.chaptersTotal || 0) + '，视频 ' + (event.stats.videos || 0) +
        ' 个，测验 ' + (event.stats.quizzes || 0) + ' 个，错误 ' +
        (event.stats.errors || 0) + ' 处');
      finishStudy(session);
      break;
  }
}

function handleHeartbeat(session, event) {
  const pos = event.pos || {};
  const elapsed = event.elapsed || 0;
  session.els.elapsed.textContent = fmtElapsed(elapsed);
  if (event.stats) setStudyStats(session, event.stats);
  if (pos.stats) setStudyStats(session, pos.stats);
  const parts = [];
  if (pos.chapter) parts.push('章节「' + pos.chapter + '」');
  let pct = 0;
  if (pos.taskType === 'video' && pos.duration) {
    pct = Math.round((pos.played || 0) / pos.duration * 100);
    parts.push('视频「' + pos.task + '」' + (pos.played || 0) + '/' +
      pos.duration + ' 秒（' + pct + '%）');
  } else if (pos.taskType === 'doc') {
    if (pos.duration) {
      pct = Math.round((pos.played || 0) / pos.duration * 100);
      parts.push('文档「' + pos.task + '」阅读 ' + (pos.played || 0) + '/' +
        pos.duration + ' 页（' + pct + '%）');
    } else {
      parts.push('文档「' + pos.task + '」翻页阅读中');
    }
  } else if (pos.taskType === 'quiz') {
    parts.push('测验「' + pos.task + '」答题中');
  } else if (pos.chapter) {
    parts.push('加载任务点中');
  }
  if (parts.length) setNowPosition(session, parts.join(' · '), pct);
  const st = pos.stats || event.stats || {};
  addStudyLog(session, 'beat', '⏱ [' + new Date().toLocaleTimeString('zh-CN', {
    hour12: false }) + '] 已运行 ' + fmtElapsed(elapsed) + ' · 章节 ' +
    (st.chaptersDone || 0) + '/' + (st.chaptersTotal || 0) + ' · 视频 ' +
    (st.videos || 0) + ' · 文档 ' + (st.docs || 0) + ' · 错误 ' +
    (st.errors || 0) + ' · 当前：' + (parts.join('，') || '等待中'));
}

function fmtElapsed(seconds) {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return s ? (m + ' 分 ' + s + ' 秒') : (m + ' 分钟');
}

function setNowPosition(session, text, percent) {
  session.els.nowPos.textContent = text;
  session.els.nowPct.textContent = percent ? percent + '%' : '';
}

function setTaskProgress(session, percent) {
  session.els.taskProgress.style.width =
    Math.min(Math.max(percent, 0), 100) + '%';
}

function renderQuizAnswers(session, event) {
  const questions = event.questions || [];
  questions.forEach((question) => {
    const indexes = (event.answers || {})[question.index] || [];
    const answer = indexes.length
      ? indexes.map((i) => question.options && question.options[i] !== undefined
        ? String.fromCharCode(65 + i) : '?').join('')
      : '?';
    addStudyLog('quiz', '  ' + (question.index + 1) + '. [' +
      (TYPE_LABELS[question.type] || '题目') + '] ' +
      truncateText(question.title || '', 42) + ' → ' + answer);
  });
}

function truncateText(text, max) {
  return text.length > max ? text.slice(0, max) + '…' : text;
}

function addStudyLog(session, kind, text) {
  const line = document.createElement('div');
  line.className = 'log-line log-' + kind;
  line.textContent = text;
  const log = session.els.log;
  log.appendChild(line);
  // 限制日志条数，避免长任务内存膨胀
  while (log.children.length > 600) {
    log.removeChild(log.firstChild);
  }
  log.scrollTop = log.scrollHeight;
  return line;
}

function setStudyStats(session, stats) {
  session.els.chapters.textContent =
    (stats.chaptersDone || 0) + '/' + (stats.chaptersTotal || 0);
  session.els.videos.textContent = stats.videos || 0;
  session.els.docs.textContent = stats.docs || 0;
  session.els.quizzes.textContent = stats.quizzes || 0;
  session.els.errors.textContent = stats.errors || 0;
}

function setStudyProgress(session, ratio) {
  const percent = Math.round(Math.min(Math.max(ratio, 0), 1) * 100);
  session.els.studyProgress.style.width = percent + '%';
}

// ---------------------------------------------------------------- 事件绑定

document.querySelectorAll('.menu-card').forEach((card) => {
  card.addEventListener('click', () => {
    if (card.dataset.cat === 'study') openStudy();
    else openCategory(card.dataset.cat);
  });
});
$('#btn-login').addEventListener('click', doLogin);
$('#input-password').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter') doLogin();
});
$('#btn-logout').addEventListener('click', doLogout);
$('#btn-back').addEventListener('click', () => {
  closeStream();
  showView('view-menu');
});
$('#btn-refresh').addEventListener('click', () => {
  if (!state.cat) return;
  if (state.cat === 'courses') {
    openCategory('courses');
    return;
  }
  // 其他页签：保留签到搜索关键词重新抓取
  closeStream();
  state.finished = false;
  resetTable(state.cat);
  streamSSE(state.cat, state.keyword);
});
$('#btn-back-study').addEventListener('click', () => showView('view-menu'));
$('#btn-load-chapters').addEventListener('click', loadChapters);
$('#btn-start-study').addEventListener('click', startStudy);
$('#study-account').addEventListener('change', (ev) => {
  loadStudyCourses(ev.target.value);
});
$('#account-select').addEventListener('change', (ev) => {
  switchAccount(ev.target.value);
});
$('#btn-add-account').addEventListener('click', () => {
  showView('view-login');
});
$('#chapter-all').addEventListener('change', (ev) => {
  document.querySelectorAll('.chapter-check').forEach((input) => {
    input.checked = ev.target.checked;
  });
});

// 签到页签：按课程名搜索该课程的全部签到活动
function searchSigns() {
  const keyword = $('#sign-keyword').value.trim();
  closeStream();
  state.finished = false;
  resetTable('signs');
  // 空关键词 = 恢复默认「正在进行的签到」
  streamSSE('signs', keyword || '');
}
$('#btn-sign-search').addEventListener('click', searchSigns);
$('#sign-keyword').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter') searchSigns();
});

// ---------------------------------------------------------------- 远程签到

const signState = {
  courseId: '',
  classId: '',
  activeId: '',
  name: '',
  signType: '',
  location: null,
  selectedObjectId: '',
};

// 表格内「远程签到」按钮（事件委托）
$('#result-tbody').addEventListener('click', (ev) => {
  const btn = ev.target.closest('.btn-sign');
  if (!btn) return;
  openSignModal({
    courseId: btn.dataset.courseId,
    classId: btn.dataset.classId,
    activeId: btn.dataset.activeId,
    name: btn.dataset.name,
  });
});

function closeSignModal() {
  $('#sign-modal').hidden = true;
}

$('#sign-modal-close').addEventListener('click', closeSignModal);
$('#sign-modal').addEventListener('click', (ev) => {
  if (ev.target === $('#sign-modal')) closeSignModal();
});

async function openSignModal(sign) {
  Object.assign(signState, {
    courseId: sign.courseId,
    classId: sign.classId,
    activeId: sign.activeId,
    name: sign.name || '',
    signType: '',
    location: null,
    selectedObjectId: '',
  });
  $('#sign-modal-title').textContent = '远程签到：' + (sign.name || sign.activeId);
  $('#sign-modal-tip').textContent = '加载签到详情…';
  $('#sign-photo-block').hidden = true;
  $('#sign-code-block').hidden = true;
  $('#sign-location-block').hidden = true;
  $('#sign-qrcode-block').hidden = true;
  $('#sign-photo-grid').innerHTML = '';
  $('#sign-photo-empty').hidden = true;
  $('#sign-code-value').textContent = '';
  $('#sign-location-value').textContent = '';
  $('#sign-result').textContent = '';
  $('#sign-result').className = 'sign-result';
  $('#sign-submit').disabled = true;
  $('#sign-submit').hidden = false;
  $('#sign-submit').textContent = '签到';
  $('#sign-modal').hidden = false;

  try {
    const res = await fetch('/api/sign/options?account=' +
      encodeURIComponent(state.currentAccount) + '&courseId=' +
      encodeURIComponent(sign.courseId) + '&classId=' +
      encodeURIComponent(sign.classId) + '&activeId=' +
      encodeURIComponent(sign.activeId));
    const data = await res.json();
    if (!res.ok || !data.ok) {
      $('#sign-modal-tip').textContent = data.message || '签到详情获取失败';
      return;
    }
    renderSignOptions(data);
  } catch (err) {
    $('#sign-modal-tip').textContent = '网络错误：' + err.message;
  }
}

function renderSignOptions(data) {
  const type = data.signType || '普通签到';
  signState.signType = type;
  signState.location = data.location || null;
  $('#sign-modal-tip').textContent = '签到类型：' + type;

  // 拍照签到：照片选择
  if (type === '拍照签到') {
    const grid = $('#sign-photo-grid');
    grid.innerHTML = '';
    const photos = data.photos || [];
    photos.forEach((objectId) => {
      const item = document.createElement('div');
      item.className = 'sign-photo-item';
      item.title = '他人已提交的照片，点击选用';
      const img = document.createElement('img');
      img.src = 'https://p.ananas.chaoxing.com/star3/270_160c/' +
        objectId + '.png';
      img.loading = 'lazy';
      img.alt = '签到照片';
      item.appendChild(img);
      item.addEventListener('click', () => {
        grid.querySelectorAll('.sign-photo-item').forEach((el) => {
          el.classList.remove('selected');
        });
        item.classList.add('selected');
        signState.selectedObjectId = objectId;
        $('#sign-submit').disabled = false;
      });
      grid.appendChild(item);
    });
    $('#sign-photo-empty').hidden = photos.length > 0;
    $('#sign-photo-block').hidden = false;
    // 未选照片前不可提交（拍照签到必须带图）
    $('#sign-submit').disabled = true;
  } else if (type === '二维码签到') {
    // 二维码签到：展示二维码供手机扫码（不代提交）
    $('#sign-qrcode-block').hidden = false;
    $('#sign-submit').hidden = true;
    renderSignQrcode(data.qrcode || '');
    return;
  } else {
    // 非拍照签到：无附加材料即可直接提交
    $('#sign-submit').disabled = false;
  }

  // 手势 / 签到码：显示码（仅展示，服务端自动校验）
  if (type === '手势签到' || type === '签到码签到') {
    $('#sign-code-value').textContent = data.signcode || '（未公开）';
    $('#sign-code-block').hidden = false;
  }

  // 位置签到：显示要求位置，默认按该位置提交；缺坐标则禁止提交
  if (type === '位置签到') {
    const loc = signState.location;
    if (loc && loc.latitude && loc.longitude &&
        loc.latitude !== '0' && loc.longitude !== '0') {
      $('#sign-location-value').innerHTML =
        '地点：' + esc(loc.text || '（未指定）') + '<br>' +
        '经纬度：' + esc(loc.latitude) + ' , ' + esc(loc.longitude);
      $('#sign-location-block').hidden = false;
      $('#sign-submit').disabled = false;
    } else {
      $('#sign-location-value').innerHTML =
        '地点：' + esc((loc && loc.text) || '（未指定）') + '<br>' +
        '<span style="color:#b91c1c">未能获取教师指定位置的经纬度，' +
        '请稍后重试或手动签到</span>';
      $('#sign-location-block').hidden = false;
      $('#sign-submit').disabled = true;
    }
  }
}

function renderSignQrcode(dataUri) {
  const img = $('#sign-qrcode-img');
  const tip = $('#sign-qrcode-tip');
  if (dataUri) {
    img.src = dataUri;
    img.hidden = false;
    tip.hidden = true;
  } else {
    img.hidden = true;
    tip.hidden = false;
    tip.textContent = '未能获取二维码图片，请扫描教师屏幕上的二维码，' +
      '或点击「刷新二维码」重试';
  }
}

// 刷新二维码：重新请求 options 拿最新二维码
$('#sign-qrcode-refresh').addEventListener('click', () => {
  $('#sign-qrcode-tip').hidden = false;
  $('#sign-qrcode-tip').textContent = '正在获取二维码…';
  fetch('/api/sign/options?account=' + encodeURIComponent(state.currentAccount) +
    '&courseId=' + encodeURIComponent(signState.courseId) +
    '&classId=' + encodeURIComponent(signState.classId) +
    '&activeId=' + encodeURIComponent(signState.activeId))
    .then((res) => res.json())
    .then((data) => {
      if (data.ok) renderSignQrcode(data.qrcode || '');
      else renderSignQrcode('');
    })
    .catch(() => renderSignQrcode(''));
});

// 上传自己的照片 → 选中并允许提交
$('#sign-photo-upload').addEventListener('click', async () => {
  const file = $('#sign-photo-file').files[0];
  if (!file) {
    showSignResult(false, '请先选择一张照片');
    return;
  }
  const btn = $('#sign-photo-upload');
  btn.disabled = true;
  btn.textContent = '上传中…';
  try {
    const form = new FormData();
    form.append('photo', file);
    const res = await fetch('/api/sign/upload?account=' +
      encodeURIComponent(state.currentAccount), { method: 'POST', body: form });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      showSignResult(false, data.message || '照片上传失败');
      return;
    }
    // 把自己的照片加入网格并选中
    const grid = $('#sign-photo-grid');
    grid.querySelectorAll('.sign-photo-item').forEach((el) => {
      el.classList.remove('selected');
    });
    const item = document.createElement('div');
    item.className = 'sign-photo-item selected';
    const img = document.createElement('img');
    img.src = 'https://p.ananas.chaoxing.com/star3/270_160c/' +
      data.objectId + '.png';
    img.alt = '我的照片';
    item.appendChild(img);
    grid.prepend(item);
    $('#sign-photo-empty').hidden = true;
    signState.selectedObjectId = data.objectId;
    $('#sign-submit').disabled = false;
    showSignResult(true, '照片已上传并选用，点击「签到」提交');
  } catch (err) {
    showSignResult(false, '上传失败：' + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '上传并使用';
  }
});

$('#sign-submit').addEventListener('click', async () => {
  const btn = $('#sign-submit');
  btn.disabled = true;
  btn.textContent = '签到中…';
  const payload = {
    account: state.currentAccount,
    courseId: signState.courseId,
    classId: signState.classId,
    activeId: signState.activeId,
    name: (state.student && state.student.name) || '',
  };
  if (signState.signType === '拍照签到') {
    if (!signState.selectedObjectId) {
      showSignResult(false, '请先选择或上传照片');
      btn.disabled = false;
      btn.textContent = '签到';
      return;
    }
    payload.objectId = signState.selectedObjectId;
  }
  if (signState.signType === '位置签到' &&
      signState.location && $('#sign-use-location').checked) {
    payload.address = signState.location.text;
    payload.latitude = signState.location.latitude;
    payload.longitude = signState.location.longitude;
  }
  try {
    const res = await fetch('/api/sign/do', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (data.ok) {
      showSignResult(true, '√ ' + (data.message || '签到成功'));
      setTimeout(closeSignModal, 1500);
    } else {
      showSignResult(false, data.message || '签到失败');
    }
  } catch (err) {
    showSignResult(false, '网络错误：' + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '签到';
  }
});

function showSignResult(ok, message) {
  const el = $('#sign-result');
  el.textContent = message;
  el.className = 'sign-result ' + (ok ? 'ok' : 'fail');
}

// ---------------------------------------------------------------- 初始化

// 页面加载：服务端仍有账号会话时直接恢复（刷新页面不掉登录态）
(async () => {
  try {
    const res = await fetch('/api/status');
    const data = await res.json();
    if (data.loggedIn && (data.accounts || []).length) {
      state.accounts = data.accounts || [];
      state.currentAccount = data.current || '';
      renderAccountBar();
      showView('view-menu');
    }
  } catch (err) { /* 状态检查失败按未登录处理 */ }
})();
