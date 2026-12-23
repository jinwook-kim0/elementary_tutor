const app = document.querySelector('#app');
const date = document.querySelector('#date');
date.textContent = new Intl.DateTimeFormat('ko-KR', {month:'long',day:'numeric',weekday:'short'}).format(new Date());
const esc = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
function math(value) {
  const pattern = /(^|[^\d/□㉠-㉻])(?:(\d+|[□㉠-㉻])(?:\s*(?:과|와)\s*|\s+))?(\d+|[□㉠-㉻]|\([\d□㉠-㉻ +×÷−\-*]+\))\/(\d+|[□㉠-㉻]|\([\d□㉠-㉻ +×÷−\-*]+\))(?![\d/])/g;
  const text = String(value ?? '');
  let output = '', previous = 0;
  for (const match of text.matchAll(pattern)) {
    output += esc(text.slice(previous, match.index));
    const [, prefix, whole, numerator, denominator] = match;
    output += esc(prefix);
    const spoken = `${whole ? whole + '과 ' : ''}${denominator}분의 ${numerator}`;
    output += `<span class="math-number" aria-label="${esc(spoken)}">${whole ? `<span>${esc(whole)}</span>` : ''}<span class="fraction" aria-hidden="true"><span>${esc(numerator)}</span><span>${esc(denominator)}</span></span></span>`;
    previous = match.index + match[0].length;
  }
  return output + esc(text.slice(previous));
}
function diagram(elements) {
  if (!elements || !elements.length) return '';
  const shapes = elements.map(({kind, points, label, stroke, fill, dashed}) => {
    const p = points.map(Number);
    const style = `stroke="${esc(stroke)}" fill="${esc(fill)}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"${dashed ? ' stroke-dasharray="6 5"' : ''}`;
    if (kind === 'text') return `<text x="${p[0]}" y="${p[1]}" text-anchor="middle" fill="${esc(stroke)}" font-size="16">${esc(label)}</text>`;
    if (kind === 'circle') return `<circle cx="${p[0]}" cy="${p[1]}" r="${p[2]}" ${style}/>`;
    if (kind === 'line') return `<line x1="${p[0]}" y1="${p[1]}" x2="${p[2]}" y2="${p[3]}" ${style}/>`;
    if (kind === 'polygon' || kind === 'polyline') return `<${kind} points="${p.join(' ')}" ${style}/>`;
    return '';
  }).join('');
  return `<div class="diagram"><svg viewBox="0 0 400 240" role="img" aria-label="도형 풀이 그림">${shapes}</svg></div>`;
}
let timer;
let routeVersion = 0;
let previewUrls = [];
const MAX_PHOTOS = 50;
const statuses = {pending:'채점 대기', working:'채점 중', done:'채점 완료', error:'채점 오류'};
const path = location.pathname.replace(/\/+$/, '');
const recordsView = path.startsWith('/result/');
const base = recordsView ? path.slice('/result'.length) : path;
const storageKey = `tutor:${base || '/'}:`;
const learner = base.slice(1);
if (learner) { document.title = `${recordsView?'학습 기록':'오늘의 수학'} · ${learner}`; }
let renderedStatus = '';
let renderedResult = '';
let detailRequest = 0;
let recordsRequest = 0;

function remember(key, value) {
  try { value ? localStorage.setItem(storageKey + key, value) : localStorage.removeItem(storageKey + key); } catch (_) {}
}
function recall(key) {
  try { return localStorage.getItem(storageKey + key); } catch (_) { return null; }
}
function schedule(callback, version, delay = 5000) {
  if (version !== routeVersion) return;
  clearTimeout(timer);
  timer = setTimeout(callback, delay);
}
async function api(url, options) {
  const controller = new AbortController();
  const timeout = !options ? setTimeout(() => controller.abort(), 10000) : null;
  try {
    const requestUrl = !options ? `${base}${url}${url.includes('?')?'&':'?'}_=${Date.now()}` : base + url;
    const response = await fetch(requestUrl, {...options, signal:controller.signal, cache:'no-store'});
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || '요청에 실패했어요.');
      error.status = response.status;
      throw error;
    }
    return result;
  } finally { clearTimeout(timeout); }
}
function releasePreviews() { previewUrls.forEach(URL.revokeObjectURL); previewUrls = []; }
function setupUpload(parent = '') {
  const container = document.querySelector('#upload-section');
  container.appendChild(document.querySelector('#upload-template').content.cloneNode(true));
  const pickers = [document.querySelector('#camera-photo'), document.querySelector('#photos')];
  const cameraLabel = document.querySelector('#camera-label');
  const form = document.querySelector('#upload-form');
  const button = document.querySelector('#submit');
  const status = document.querySelector('#upload-status');
  const previews = document.querySelector('#previews');
  const selected = [];
  const version = routeVersion;
  let busy = false;
  let uploadId = '';
  function refreshControls() {
    for (const picker of pickers) picker.disabled = busy || selected.length >= MAX_PHOTOS;
    button.disabled = busy || selected.length === 0;
    button.firstChild.textContent = selected.length ? `사진 ${selected.length}장 채점 시작하기 ` : '채점 시작하기 ';
    cameraLabel.textContent = selected.length ? '사진 더 찍기' : '문제집 사진 찍기';
    for (const remove of previews.querySelectorAll('button')) remove.disabled = busy;
  }
  function renderPreviews() {
    previews.replaceChildren();
    for (const [index, item] of selected.entries()) {
      const tile = document.createElement('div');
      tile.className = 'photo-tile';
      const image = document.createElement('img');
      image.src = item.url;
      image.alt = `선택한 사진 ${index + 1}`;
      const number = document.createElement('span');
      number.className = 'photo-number';
      number.textContent = String(index + 1);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'remove-photo';
      remove.setAttribute('aria-label', `사진 ${index + 1} 삭제`);
      remove.textContent = '×';
      remove.addEventListener('click', () => {
        if (busy) return;
        selected.splice(index, 1);
        URL.revokeObjectURL(item.url);
        previewUrls = previewUrls.filter(url => url !== item.url);
        uploadId = '';
        status.classList.remove('error');
        status.textContent = selected.length ? `사진 ${selected.length}/${MAX_PHOTOS}장 준비됨` : '';
        renderPreviews();
      });
      tile.append(image, number, remove);
      previews.append(tile);
    }
    refreshControls();
  }
  async function addPhotos(picker) {
    const files = Array.from(picker.files);
    // A camera capture replaces the input's FileList. Retain each image in a
    // separate array and clear the picker so subsequent captures append to it.
    picker.value = '';
    if (!files.length || busy) return;
    const remaining = MAX_PHOTOS - selected.length;
    const additions = files.slice(0, remaining);
    busy = true;
    status.classList.remove('error');
    refreshControls();
    try {
      for (const [index, file] of additions.entries()) {
        status.textContent = `사진 준비 중 (${index + 1}/${additions.length})`;
        const prepared = await preparePhoto(file);
        if (version !== routeVersion) return;
        const item = {blob:prepared.blob, name:prepared.name, url:URL.createObjectURL(prepared.preview)};
        previewUrls.push(item.url);
        selected.push(item);
        uploadId = '';
        renderPreviews();
      }
      status.textContent = files.length > remaining ? `사진 ${selected.length}/${MAX_PHOTOS}장 · 최대 ${MAX_PHOTOS}장까지 추가했어요.` : `사진 ${selected.length}/${MAX_PHOTOS}장 준비됨`;
    } catch (_) {
      if (version !== routeVersion) return;
      status.textContent = '일부 사진을 추가하지 못했어요. 다시 선택해 주세요.';
      status.classList.add('error');
    } finally {
      if (version === routeVersion) {
        busy = false;
        refreshControls();
      }
    }
  }
  for (const picker of pickers) picker.addEventListener('change', () => addPhotos(picker));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !selected.length) return;
    busy = true;
    status.classList.remove('error');
    refreshControls();
    try {
      const body = new FormData();
      body.append('parent', parent);
      body.append('last_question', document.querySelector('#last-question').value.trim());
      uploadId ||= `${Date.now()}-${Array.from(crypto.getRandomValues(new Uint32Array(3))).join('-')}`;
      body.append('upload_id', uploadId);
      for (const item of selected) {
        body.append('photos', item.blob, item.name);
      }
      status.textContent = '사진을 보내고 있어요…';
      remember('upload', uploadId);
      const job = await api('/api/upload', {method:'POST',body});
      remember('upload', '');
      location.hash = `job/${job.id}`;
    } catch (error) {
      try {
        const recovery = await api(`/api/upload-status/${uploadId}`);
        if (recovery.job) {
          remember('upload', ''); location.hash = `job/${recovery.job.id}`; return;
        }
      } catch (_) {}
      status.textContent = error.status ? error.message : '서버 연결을 확인한 뒤 다시 눌러 주세요. 이미 저장된 사진은 중복 제출되지 않아요.';
      status.classList.add('error');
      busy = false;
      refreshControls();
    }
  });
}
async function preparePhoto(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve,reject) => {image.onload=resolve;image.onerror=reject;image.src=url;});
    const scale = Math.min(1, 2400 / Math.max(image.naturalWidth,image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth*scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight*scale));
    const context = canvas.getContext('2d');
    context.fillStyle='#fff'; context.fillRect(0,0,canvas.width,canvas.height); context.drawImage(image,0,0,canvas.width,canvas.height);
    const thumbnail = document.createElement('canvas');
    const thumbnailScale = Math.min(1, 320 / Math.max(canvas.width,canvas.height));
    thumbnail.width = Math.max(1,Math.round(canvas.width*thumbnailScale));
    thumbnail.height = Math.max(1,Math.round(canvas.height*thumbnailScale));
    thumbnail.getContext('2d').drawImage(canvas,0,0,thumbnail.width,thumbnail.height);
    const [blob, preview] = await Promise.all([
      new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',0.86)),
      new Promise(resolve=>thumbnail.toBlob(resolve,'image/jpeg',0.78))
    ]);
    if (!blob) throw new Error('사진 변환 실패');
    return {blob, preview:preview || blob, name:'photo.jpg'};
  } catch (_) {
    const blob = new Blob([await file.arrayBuffer()],{type:file.type});
    return {blob, preview:blob, name:file.name};
  } finally { URL.revokeObjectURL(url); }
}
async function home(version) {
  app.innerHTML = `<section class="hero"><h1>오늘도 한 걸음!</h1>${learner?`<p class="learner-name">${esc(learner)}의 학습 기록</p>`:''}<p>푼 문제를 사진으로 올리고, 어려웠던 문제를 함께 복습해요.</p></section><section class="card" id="upload-section"></section><div class="section-heading"><h2>학습 기록</h2><a class="records-link" href="/result/${esc(learner || 'tflight')}">전체 기록 →</a></div><section class="card" id="history"><p class="muted">기록을 불러오는 중…</p></section>`;
  setupUpload();
  await refreshHistory(version);
}
async function refreshHistory(version) {
  try {
    const data = await api('/api/jobs');
    if (version !== routeVersion) return;
    const recovered = recall('upload');
    const job = recovered && data.jobs.find(item => item.upload_id === recovered);
    if (job) { remember('upload', ''); location.hash = `job/${job.id}`; return; }
    const history = document.querySelector('#history');
    history.innerHTML = data.jobs.length ? data.jobs.map(job => `<a class="history" href="#job/${esc(job.id)}"><div><strong>${job.parent?'복습 문제':'문제집 채점'}</strong><span class="muted">${esc(job.created.slice(0,10))} · 사진 ${job.photos.length}장</span></div><span class="badge ${job.status==='done'?'':'neutral'}">${statuses[job.status]}</span></a>`).join('') : '<p class="muted empty">아직 학습 기록이 없어요.</p>';
  } catch (_) {
    if (version !== routeVersion) return;
    const history = document.querySelector('#history');
    if (!history.querySelector('.history')) history.innerHTML = '<p class="muted">서버 연결을 기다리고 있어요. 자동으로 다시 확인할게요.</p>';
  }
  schedule(()=>refreshHistory(version),version,8000);
}
const photoList = job => `<section class="card"><h3>올린 사진 ${job.photos.length}장</h3><div class="photos-list">${job.photos.map((name,index)=>`<a href="${base}/photo/${esc(job.id)}/${esc(name)}" target="_blank" rel="noopener"><img loading="lazy" class="detail-photo" src="${base}/thumb/${esc(job.id)}/${esc(name)}" alt="학습 사진 ${index+1}"></a>`).join('')}</div></section>`;
function question(q) {
  const label = {incorrect:'다시 풀어 봐요',blank:'함께 풀어 봐요',unreadable:'확인 필요'}[q.status] || '정답';
  const page = q.page ? (/^\d+$/.test(q.page) ? `${q.page}쪽` : q.page) : '';
  const problem = q.printed_question ? `<div class="problem-text"><h4>문제</h4><p>${math(q.printed_question)}</p></div>` : '';
  return `<article class="card"><div class="question-title"><div><h3>${esc(q.number)}번</h3><p class="topic">${page?`${esc(page)} · `:''}${esc(q.topic)}</p></div><span class="badge ${q.status==='unreadable'?'neutral':'warn'}">${label}</span></div>${problem}<div class="answers"><div class="answer ${q.status==='incorrect'?'wrong':''}"><small>내 답</small><strong>${math(q.student_answer || '—')}</strong></div><div class="answer good"><small>정답</small><strong>${math(q.correct_answer || '—')}</strong></div></div>${diagram(q.diagram)}<h3>같이 살펴볼까요?</h3><ol class="steps">${q.explanation.map(step=>`<li>${math(step)}</li>`).join('')}</ol></article>`;
}
function renderPrint(job, version) {
  const container = document.querySelector('#print-state');
  if (!container || version !== routeVersion) return;
  const state = job.print || {};
  const labels = {
    pending: '복습 문제를 자동으로 출력할 준비 중이에요.',
    submitting: '프린터로 복습 문제를 보내고 있어요.',
    submitted: '프린터에 출력 요청을 보냈어요.',
    failed: state.error,
    unknown: state.error
  };
  container.innerHTML = `<p class="${state.status==='failed'||state.status==='unknown'?'error':'muted'}">${esc(labels[state.status] || 'PDF를 열거나 프린터로 바로 출력할 수 있어요.')}</p>${!state.status || state.status==='failed' || state.status==='unknown'?`<button class="secondary" id="send-print">${state.status?'출력 다시 요청':'프린터로 출력'}</button>`:''}`;
  const button = document.querySelector('#send-print');
  if (button) button.addEventListener('click',async ()=>{
    button.disabled = true;
    try { renderPrint(await api(`/api/print/${job.id}`,{method:'POST'}),version); }
    catch (error) { if (version === routeVersion) { container.querySelector('p').textContent = error.message; button.disabled = false; } }
  });
  if (state.status==='pending' || state.status==='submitting') {
    schedule(async ()=>{
      try { renderPrint(await api(`/api/job/${job.id}`),version); }
      catch (_) { if (version === routeVersion) renderPrint(job,version); }
    },version,3500);
  }
}
async function detail(id, version) {
  const request = ++detailRequest;
  clearTimeout(timer);
  let job;
  try {
    job = await api(`/api/job/${id}`);
  } catch (error) {
    if (version !== routeVersion || request !== detailRequest) return;
    if (error.status === 404) { showError(error); return; }
    const message = document.querySelector('#wait-message');
    if (renderedStatus === 'done' && document.querySelector('#refresh-detail')) {
      document.querySelector('#refresh-detail').textContent = '↻ 연결 재시도 중';
    } else if (message) message.textContent = '잠시 연결이 끊겼어요. 사진은 저장되어 있으며 자동으로 다시 확인할게요.';
    else {
      renderedStatus = '';
      app.innerHTML = `${detailNavigation()}<section class="card waiting"><div class="spinner"></div><h2>연결을 기다리고 있어요</h2><p id="wait-message" class="muted">서버에 다시 연결되면 학습 기록을 보여줄게요.</p></section>`;
      bindDetailRefresh(id,version);
    }
    schedule(()=>detail(id,version),version);
    return;
  }
  if (version !== routeVersion || request !== detailRequest) return;
  try {
    renderDetail(job,id,version);
  } catch (error) {
    console.error('학습 결과 표시 오류',error);
    renderedStatus = '';
    app.innerHTML = `${detailNavigation()}<section class="card waiting"><h2>학습 결과를 다시 확인하고 있어요</h2><p id="wait-message" class="muted">잠시 뒤 자동으로 다시 확인할게요.</p></section>`;
    bindDetailRefresh(id,version);
    schedule(()=>detail(id,version),version);
  }
}
function detailNavigation() {
  return '<div class="detail-nav"><a class="back" href="#home">← 학습 홈</a><button id="refresh-detail" type="button" class="refresh-link">↻ 결과 새로고침</button></div>';
}
function bindDetailRefresh(id,version) {
  const button = document.querySelector('#refresh-detail');
  if (button) button.addEventListener('click',async()=>{
    button.disabled = true;
    button.textContent = '↻ 확인 중…';
    await detail(id,version);
    if (version !== routeVersion) return;
    const current = document.querySelector('#refresh-detail');
    if (current) {
      current.disabled = false;
      if (renderedStatus === 'done') {
        current.textContent = '✓ 최신 결과 확인';
        setTimeout(()=>{ if(current.isConnected && current.textContent==='✓ 최신 결과 확인') current.textContent='↻ 결과 새로고침'; },1800);
      } else if (current.textContent==='↻ 확인 중…') current.textContent='↻ 결과 새로고침';
    }
  });
}
function renderDetail(job,id,version) {
  const back = detailNavigation();
  if(job.status !== 'done') {
    if (renderedStatus !== job.status) {
      app.innerHTML = `${back}<section class="card waiting">${job.status==='error'?'':'<div class="spinner"></div>'}<h2>${job.status==='error'?'채점을 완료하지 못했어요':job.status==='pending'?'사진을 잘 받았어요!':'열심히 채점하고 있어요'}</h2><p id="wait-message" class="muted">${job.status==='error'?esc(job.error):'사진은 저장됐어요. 화면을 닫고 나중에 다시 열어도 채점은 계속 진행돼요.'}</p>${job.status==='error'?'<button id="retry" class="primary">채점 다시 시도</button>':'<p id="batch-progress" class="muted wait-detail"></p>'}</section>${photoList(job)}`;
      renderedStatus = job.status;
      bindDetailRefresh(id,version);
      if (job.status === 'error') {
        document.querySelector('#retry').addEventListener('click',async event=>{
          event.currentTarget.disabled = true;
          try { await api(`/api/retry/${id}`,{method:'POST'}); renderedStatus = ''; await detail(id,version); }
          catch (err) { const message=document.querySelector('#wait-message'), retry=document.querySelector('#retry'); if(message) message.textContent = err.message; if(retry) retry.disabled = false; }
        });
      }
    } else {
      document.querySelector('#wait-message').textContent = job.status==='error' ? job.error : '사진은 저장됐어요. 화면을 닫고 나중에 다시 열어도 채점은 계속 진행돼요.';
    }
    const progress = document.querySelector('#batch-progress');
    if (progress) progress.textContent = job.progress ? `사진 ${job.progress.completed}/${job.progress.total}장 분석 완료` : '완료되면 자동으로 해설이 표시돼요.';
    schedule(()=>detail(id,version),version,job.status==='error'?8000:5000);
    return;
  }
  const snapshot = JSON.stringify([job.result,job.review]);
  if (renderedStatus==='done' && renderedResult===snapshot) {
    const refresh = document.querySelector('#refresh-detail');
    if (refresh) refresh.textContent = '↻ 결과 새로고침';
    if(job.result.practice.length) renderPrint(job,version);
    return;
  }
  const result = job.result;
  const correct = result.questions.filter(q=>q.status==='correct');
  const readable = result.questions.filter(q=>q.status==='correct' || q.status==='incorrect').length;
  const blanks = result.questions.filter(q=>q.status==='blank').length;
  const unattempted = result.questions.filter(q=>q.status==='unattempted').length;
  const duplicates = result.questions.filter(q=>q.status==='already_graded').length;
  const mistakes = result.questions.filter(q=>!['correct','unattempted','already_graded'].includes(q.status));
  const unreadable = result.questions.filter(q=>q.status==='unreadable').length;
  app.innerHTML = `${back}<div class="hero"><h1>${esc(result.title)}</h1><p>${job.parent?'복습 결과':'오늘의 채점 결과'}</p></div><section class="score"><strong>${correct.length}<span style="font-size:24px"> / ${readable}</span></strong><p>정답 · ${esc(result.summary)}</p>${blanks?`<p>중간에 건너뛴 문제 ${blanks}개</p>`:''}${duplicates?`<p>이전에 채점한 문제 ${duplicates}개 · 제외</p>`:''}${unattempted?`<p>시간 내 풀지 않은 문제 ${unattempted}개 · 채점 제외</p>`:''}${unreadable?`<p>읽기 어려운 문제 ${unreadable}개</p>`:''}<div class="bar"><i style="width:${readable?correct.length/readable*100:0}%"></i></div></section>${mistakes.length?`<div class="section-heading"><h2>${mistakes.some(q=>q.status==='incorrect')?'오답과 해설':'풀이와 해설'}</h2></div>`+mistakes.map(question).join(''):''}${correct.length?`<section class="card"><h3>잘 맞힌 문제</h3><div class="correct-list" style="margin-top:10px">${correct.map(q=>`<span>✓ ${esc(q.number)}번</span>`).join('')}</div></section>`:''}${result.weaknesses.length?`<section class="card"><h3>다음에 다시 확인해요</h3><ul class="steps">${result.weaknesses.map(w=>`<li>${math(typeof w==='string'?w:w.description)}</li>`).join('')}</ul></section>`:''}`;
  if(job.parent) {
    app.innerHTML += '<section class="card complete"><h2>오늘의 학습 완료 🎉</h2><p>수고했어요! 어려운 개념은 다음 학습에서 이어가요.</p><a class="secondary" href="#home">홈으로 돌아가기</a></section>';
  } else if(result.practice.length) {
    app.innerHTML += `<section class="card practice-card"><h2>복습 문제 ${result.practice.length}개</h2><p>문제지를 풀고 사진을 올려요.</p><a class="primary" href="${base}/pdf/${esc(job.id)}" target="_blank" rel="noopener">복습 문제 PDF 열기 ↗</a><div id="print-state" style="margin-top:12px"></div>${job.review?`<a class="secondary" href="#job/${esc(job.review)}">복습 결과 보기</a>`:'<div id="upload-section" style="margin-top:18px"></div>'}</section>`;
  } else {
    app.innerHTML += '<section class="card complete"><h2>오늘의 학습 완료 🎉</h2><a class="secondary" href="#home">홈으로 돌아가기</a></section>';
  }
  app.innerHTML += photoList(job);
  if(document.querySelector('#upload-section')) setupUpload(job.id);
  if(result.practice.length) renderPrint(job,version);
  bindDetailRefresh(id,version);
  renderedResult = snapshot;
  renderedStatus = 'done';
}
function showError(error) {app.innerHTML = `<section class="card"><h2>잠시만요</h2><p class="error">${esc(error.message)}</p><a class="secondary" href="#home">홈으로 돌아가기</a></section>`;}
function route() {
  clearTimeout(timer); releasePreviews(); const version = ++routeVersion;
  renderedStatus = ''; renderedResult = '';
  const hash = location.hash.slice(1);
  remember('route', hash || 'home');
  if (hash.startsWith('job/')) {
    app.innerHTML = `${detailNavigation()}<section class="card waiting"><div class="spinner"></div><h2>학습 기록을 확인하고 있어요</h2><p id="wait-message" class="muted">연결되면 자동으로 결과를 표시해요.</p></section>`;
    bindDetailRefresh(hash.slice(4),version);
    detail(hash.slice(4),version);
  } else home(version).catch(showError);
}
function refreshWaiting() {
  const hash = location.hash.slice(1);
  if (!document.hidden && hash.startsWith('job/')) detail(hash.slice(4),routeVersion);
}

function recordCard(record) {
  const time = new Date(record.created).toLocaleTimeString('ko-KR', {timeZone:'Asia/Seoul',hour:'2-digit',minute:'2-digit'});
  const type = record.parent ? '복습' : '문제집';
  const link = `${base}#job/${esc(record.id)}`;
  if (record.status !== 'done') {
    return `<a class="card record-card" href="${link}"><div class="record-heading"><div><p class="topic">${type} · ${esc(time)}</p><h3>${statuses[record.status]}</h3></div><span class="record-arrow">→</span></div></a>`;
  }
  const c = record.counts;
  const checked = c.correct + c.incorrect;
  return `<a class="card record-card" href="${link}"><div class="record-heading"><div><p class="topic">${type} · ${esc(time)}</p><h3>${esc(record.title)}</h3></div><span class="record-arrow">→</span></div><div class="record-stats"><span class="record-score">정답 ${c.correct}/${checked}</span>${c.incorrect?`<span class="badge warn">오답 ${c.incorrect}</span>`:''}${c.blank?`<span class="badge neutral">미응답 ${c.blank}</span>`:''}${c.already_graded?`<span class="badge neutral">이전 채점 ${c.already_graded}</span>`:''}${c.unattempted?`<span class="badge neutral">시간 내 미풀이 ${c.unattempted}</span>`:''}${c.unreadable?`<span class="badge neutral">판독 불가 ${c.unreadable}</span>`:''}</div><p class="record-summary">${esc(record.summary)}</p></a>`;
}

async function renderRecords() {
  const request = ++recordsRequest;
  clearTimeout(timer);
  document.querySelector('.brand').href = `${base}#home`;
  if (!document.querySelector('#record-list')) {
    app.innerHTML = `<div class="detail-nav"><a class="back" href="${base}#home">← 학습하기</a><button id="refresh-records" type="button" class="refresh-link">↻ 기록 새로고침</button></div><section class="hero"><h1>학습 기록</h1><p>${esc(learner)}의 일별 학습과 복습 결과</p></section><div id="record-list"><p class="muted">기록을 불러오는 중…</p></div>`;
    document.querySelector('#refresh-records').addEventListener('click',renderRecords);
  }
  try {
    const data = await api('/api/records');
    if (request !== recordsRequest) return;
    const days = new Map();
    for (const record of data.records) {
      const day = record.id.split('/')[0];
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(record);
    }
    document.querySelector('#record-list').innerHTML = days.size ? [...days].map(([day, records]) => `<section class="record-day"><div class="section-heading"><h2>${esc(day)}</h2><span class="muted">${records.length}회 학습</span></div>${records.map(recordCard).join('')}</section>`).join('') : `<section class="card empty"><h2>아직 학습 기록이 없어요.</h2><a class="secondary" href="${base}#home">학습 시작하기</a></section>`;
    timer = setTimeout(renderRecords, data.records.some(record=>record.status==='working'||record.status==='pending')?5000:15000);
  } catch (_) {
    if (request !== recordsRequest) return;
    document.querySelector('#record-list').innerHTML = '<section class="card"><p class="muted">서버 연결을 기다리고 있어요. 자동으로 다시 확인할게요.</p></section>';
    timer = setTimeout(renderRecords, 5000);
  }
}

if (recordsView) {
  renderRecords();
  window.addEventListener('pageshow',event=>{ if(event.persisted) renderRecords(); });
  document.addEventListener('visibilitychange',()=>{ if(!document.hidden) renderRecords(); });
} else {
  window.addEventListener('hashchange',route);
  window.addEventListener('online',refreshWaiting);
  window.addEventListener('pageshow',event=>{ if(event.persisted) refreshWaiting(); });
  document.addEventListener('visibilitychange',refreshWaiting);
  const savedRoute = recall('route');
  if (!location.hash && savedRoute && savedRoute.startsWith('job/')) location.replace(`#${savedRoute}`);
  else route();
}
