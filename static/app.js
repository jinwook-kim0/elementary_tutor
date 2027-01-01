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
const statuses = {preparing:'사진 준비 중', pending:'채점 대기', working:'채점 중', done:'채점 완료', error:'채점 오류'};
const path = location.pathname.replace(/\/+$/, '');
const recordsView = path.startsWith('/result/');
const readingView = document.body.hasAttribute('data-reading');
const landingView = document.body.hasAttribute('data-landing');
const base = recordsView ? path.slice('/result'.length) : path;
const subjectBase = base.split('/').slice(0, 3).join('/');
const learner = base.split('/')[1];
const subject = decodeURIComponent(base.split('/')[2] || '수학');
const subjectLabel = subject;
const subjectText = subject === '수학' ? math : esc;
const storageSubject = subject === '국어' ? 'korean' : subject;
const storageKey = subject === '수학' ? `tutor:/${learner || ''}:` : `tutor:/${learner}/${storageSubject}:`;
let learnerName = document.body.dataset.learner || learner || '학생';
if (learner && !readingView && !landingView) { document.title = `${recordsView ? subjectLabel + ' 학습 기록' : '오늘의 ' + subjectLabel} · ${learner}`; }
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
async function api(url, options, requestBase = base) {
  const controller = new AbortController();
  const timeout = !options ? setTimeout(() => controller.abort(), 10000) : null;
  try {
    const requestUrl = !options ? `${requestBase}${url}${url.includes('?')?'&':'?'}_=${Date.now()}` : requestBase + url;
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
  const readingUpload = container.dataset.readingUpload;
  const maxPhotos = readingUpload ? 4 : MAX_PHOTOS;
  container.appendChild(document.querySelector('#upload-template').content.cloneNode(true));
  const pickers = [document.querySelector('#camera-photo'), document.querySelector('#photos')];
  const cameraLabel = document.querySelector('#camera-label');
  const form = document.querySelector('#upload-form');
  const button = document.querySelector('#submit');
  const status = document.querySelector('#upload-status');
  const previews = document.querySelector('#previews');
  const lastQuestion = form.querySelector('#last-question');
  if (readingUpload) {
    form.querySelector('[for="last-question"]').remove();
    lastQuestion.remove();
  }
  const selected = [];
  const version = routeVersion;
  let busy = false;
  let uploadId = '';
  function refreshControls() {
    for (const picker of pickers) picker.disabled = busy || selected.length >= maxPhotos;
    button.disabled = busy || selected.length === 0;
    button.firstChild.textContent = selected.length ? `사진 ${selected.length}장 채점 시작하기 ` : '채점 시작하기 ';
    cameraLabel.textContent = selected.length ? '사진 더 찍기' : readingUpload ? '학습지 사진 찍기' : '문제집 사진 찍기';
    for (const remove of previews.querySelectorAll('button')) remove.disabled = busy;
  }
  function renderPreviews() {
    previews.replaceChildren();
    for (const [index, item] of selected.entries()) {
      const tile = document.createElement('div');
      tile.className = 'photo-tile';
      const image = document.createElement('img');
      if (item.url) image.src = item.url;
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
        if (item.url) URL.revokeObjectURL(item.url);
        previewUrls = previewUrls.filter(url => url !== item.url);
        uploadId = '';
        status.classList.remove('error');
        status.textContent = selected.length ? `사진 ${selected.length}/${maxPhotos}장 준비됨` : '';
        renderPreviews();
      });
      if (item.url) tile.append(image);
      tile.append(number, remove);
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
    const remaining = maxPhotos - selected.length;
    const additions = files.slice(0, remaining);
    busy = true;
    status.classList.remove('error');
    refreshControls();
    try {
      for (const [index, file] of additions.entries()) {
        status.textContent = `사진 준비 중 (${index + 1}/${additions.length})`;
        const preview = await preparePhotoPreview(file);
        if (version !== routeVersion) return;
        const item = {blob:file, name:file.name, url:preview ? URL.createObjectURL(preview) : ''};
        if (item.url) previewUrls.push(item.url);
        selected.push(item);
        uploadId = '';
        renderPreviews();
      }
      status.textContent = files.length > remaining ? `사진 ${selected.length}/${maxPhotos}장 · 최대 ${maxPhotos}장까지 추가했어요.` : `사진 ${selected.length}/${maxPhotos}장 준비됨`;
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
  refreshControls();
  for (const picker of pickers) picker.addEventListener('change', () => addPhotos(picker));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !selected.length) return;
    busy = true;
    status.classList.remove('error');
    refreshControls();
    try {
      const body = new FormData();
      for (const item of selected) {
        body.append('photos', item.blob, item.name);
      }
      status.textContent = '사진을 보내고 있어요…';
      if (readingUpload) {
        const response = await fetch(readingUpload, {method:'POST', body, cache:'no-store'});
        if (!response.ok) {
          const error = new Error((await response.json()).error || '사진을 보내지 못했어요.');
          error.status = response.status;
          throw error;
        }
        location.assign(response.url);
        return;
      }
      body.append('parent', parent);
      body.append('last_question', lastQuestion.value.trim());
      uploadId ||= `${Date.now()}-${Array.from(crypto.getRandomValues(new Uint32Array(3))).join('-')}`;
      body.append('upload_id', uploadId);
      remember('upload', uploadId);
      const job = await api('/api/upload', {method:'POST',body});
      remember('upload', '');
      location.hash = `job/${job.id}`;
    } catch (error) {
      if (!readingUpload) {
        try {
          const recovery = await api(`/api/upload-status/${uploadId}`);
          if (recovery.job) {
            remember('upload', ''); location.hash = `job/${recovery.job.id}`; return;
          }
        } catch (_) {}
      }
      status.textContent = error.status ? error.message : '서버 연결을 확인한 뒤 다시 눌러 주세요. 이미 저장된 사진은 중복 제출되지 않아요.';
      status.classList.add('error');
      busy = false;
      refreshControls();
    }
  });
}

async function preparePhotoPreview(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve,reject) => {image.onload=resolve;image.onerror=reject;image.src=url;});
    const thumbnail = document.createElement('canvas');
    const scale = Math.min(1, 320 / Math.max(image.naturalWidth,image.naturalHeight));
    thumbnail.width = Math.max(1,Math.round(image.naturalWidth*scale));
    thumbnail.height = Math.max(1,Math.round(image.naturalHeight*scale));
    thumbnail.getContext('2d').drawImage(image,0,0,thumbnail.width,thumbnail.height);
    return await new Promise(resolve=>thumbnail.toBlob(resolve,'image/jpeg',0.78));
  } catch (_) {
    return null;
  } finally { URL.revokeObjectURL(url); }
}
async function home(version) {
  app.innerHTML = `<a class="back" href="/${esc(learner || 'tflight')}">← 과목 선택</a><section class="hero"><h1>오늘도 한 걸음!</h1>${learner?`<p class="learner-name">${esc(learner)}의 학습 기록</p>`:''}<p>${subject !== '수학' ? '푼 문제와 지문·보기가 있는 페이지를 순서대로 올려요.' : '푼 문제를 사진으로 올리고, 어려웠던 문제를 함께 복습해요.'}</p></section><section class="card" id="upload-section"></section><div class="section-heading"><h2>학습 기록</h2><a class="records-link" href="/result/${esc(learner || 'tflight')}/${subject}">전체 기록 →</a></div><section class="card" id="history"><p class="muted">기록을 불러오는 중…</p></section>`;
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
const photoList = job => `<section class="card"><h3>올린 사진 ${job.photos.length}장</h3><div class="photos-list">${job.photos.map((name,index)=>`<a data-photo-index="${index}" href="${base}/photo/${esc(job.id)}/${esc(name)}" target="_blank" rel="noopener"><img loading="lazy" class="detail-photo" src="${base}/thumb/${esc(job.id)}/${esc(name)}" alt="학습 사진 ${index+1}"></a>`).join('')}</div></section>`;

function bindPhotos() {
  const links = [...app.querySelectorAll('[data-photo-index]')];
  const urls = links.map(link => link.href);
  for (const [index, link] of links.entries()) {
    link.addEventListener('click', event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (typeof HTMLDialogElement === 'undefined') return;
      event.preventDefault();
      openPhotos(urls, index);
    });
  }
}

function openPhotos(urls, index) {
  const dialog = document.createElement('dialog');
  dialog.className = 'photo-viewer';
  dialog.setAttribute('aria-label', '올린 사진 보기');
  dialog.innerHTML = '<div class="photo-viewer-bar"><button type="button" data-close>닫기</button><span aria-live="polite"></span><a target="_blank" rel="noopener">원본 열기</a></div><div class="photo-stage"><img draggable="false"></div><div class="photo-viewer-bar"><button type="button" data-prev>← 이전 사진</button><button type="button" data-next>다음 사진 →</button></div>';
  const stage = dialog.querySelector('.photo-stage');
  const image = stage.querySelector('img');
  const original = dialog.querySelector('a');
  const prev = dialog.querySelector('[data-prev]');
  const next = dialog.querySelector('[data-next]');
  const pointers = new Map();
  let scale = 1, x = 0, y = 0, start = null, pinched = false;

  function transform() {
    const limitX = Math.max(0, (image.offsetWidth*scale-stage.clientWidth)/2);
    const limitY = Math.max(0, (image.offsetHeight*scale-stage.clientHeight)/2);
    x = Math.max(-limitX, Math.min(limitX, x));
    y = Math.max(-limitY, Math.min(limitY, y));
    image.style.transform = `translate(${x}px,${y}px) scale(${scale})`;
  }
  function show() {
    scale = 1; x = 0; y = 0;
    transform();
    original.href = urls[index];
    image.src = original.href;
    image.alt = `학습 사진 ${index+1}`;
    dialog.querySelector('span').textContent = `${index+1} / ${urls.length}`;
    prev.disabled = index === 0;
    next.disabled = index === urls.length-1;
  }
  function movePage(step) {
    const target = index+step;
    if (target < 0 || target >= urls.length) return;
    index = target;
    show();
  }
  function midpoint(points) {
    const [a,b] = points;
    return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,gap:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
  }
  stage.addEventListener('pointerdown', event => {
    if (pointers.size >= 2 || event.button > 0) return;
    if (!pointers.size) {
      start = {x:event.clientX,y:event.clientY};
      pinched = scale > 1;
    }
    pointers.set(event.pointerId,{x:event.clientX,y:event.clientY});
    if (pointers.size === 2) pinched = true;
    stage.setPointerCapture(event.pointerId);
  });
  stage.addEventListener('pointermove', event => {
    const previous = pointers.get(event.pointerId);
    if (!previous) return;
    const before = [...pointers.values()];
    const point = {x:event.clientX,y:event.clientY};
    pointers.set(event.pointerId,point);
    if (pointers.size === 2) {
      const a = midpoint(before);
      const b = midpoint([...pointers.values()]);
      const bounds = stage.getBoundingClientRect();
      const factor = Math.max(1,Math.min(5,scale*b.gap/a.gap))/scale;
      x = b.x-bounds.left-bounds.width/2-(a.x-bounds.left-bounds.width/2-x)*factor;
      y = b.y-bounds.top-bounds.height/2-(a.y-bounds.top-bounds.height/2-y)*factor;
      scale *= factor;
    } else if (scale > 1) {
      x += point.x-previous.x;
      y += point.y-previous.y;
    }
    transform();
  });
  function finish(event) {
    if (!pointers.delete(event.pointerId) || pointers.size || !start) return;
    if (!pinched && event.type === 'pointerup') {
      const dx = event.clientX-start.x, dy = event.clientY-start.y;
      if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy)) movePage(dx < 0 ? 1 : -1);
    }
    start = null;
  }
  stage.addEventListener('pointerup',finish);
  stage.addEventListener('pointercancel',finish);
  image.addEventListener('load',transform);
  prev.addEventListener('click',()=>movePage(-1));
  next.addEventListener('click',()=>movePage(1));
  dialog.querySelector('[data-close]').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('keydown',event=>{
    if (event.key === 'ArrowLeft') movePage(-1);
    if (event.key === 'ArrowRight') movePage(1);
  });
  dialog.addEventListener('close',()=>dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  show();
}

function discussionPanel(scope, label, speaker, prompt) {
  const placeholder = prompt || (speaker === 'parent' ? '어떤 유형에서 자주 막혔을까?' : '왜 이렇게 풀어야 해? 내 풀이도 맞는 것 같은데…');
  return `<details class="discussion" data-discussion="${scope}"><summary>${label}</summary><div class="discussion-messages" aria-live="polite"></div>${speaker?`<form><textarea maxlength="1000" rows="2" required aria-label="학습에 대한 질문" placeholder="${placeholder}"></textarea><button type="submit">보내기</button></form>`:''}<p class="muted discussion-status" role="status"></p></details>`;
}

function discussionCard(scope) {
  const labels = {overall:'전체 학습에 대해 묻기', session:'이번 학습에 대해 묻기'};
  const panel = scope === 'summary'
    ? discussionPanel(scope, recordsView ? '요약 대화 기록' : '요약에 대해 물어보기',
                      recordsView ? null : 'student', '이 부분은 왜 고치면 좋을까?')
    : discussionPanel(scope, labels[scope], 'parent');
  return `<section class="card parent-discussion">${panel}</section>`;
}

function questionResults({questions, summary, weaknesses = [], discussion_indices = [], language_notes = [], refreshSource}) {
  const discussions = new Set(discussion_indices);
  const correct = questions.filter(q => q.status === 'correct');
  const corrections = correct.filter(q => q.correction);
  const ordinaryCorrect = correct.filter(q => !q.correction);
  const mistakes = questions.filter(q => !['correct','unattempted','already_graded'].includes(q.status));
  const count = status => questions.filter(q => q.status === status).length;
  const readable = correct.length + count('incorrect');
  const notes = [
    ['blank', '중간에 건너뛴 문제', ''], ['already_graded', '이전에 채점한 문제', ' · 제외'],
    ['unattempted', '시간 내 풀지 않은 문제', ' · 채점 제외'], ['unreadable', '읽기 어려운 문제', ''],
  ].map(([status, label, suffix]) => {
    const n = count(status);
    return n ? `<p>${label} ${n}개${suffix}</p>` : '';
  }).join('');
  const cards = group => group.map(q => {
    const index = questions.indexOf(q);
    return question(q, index, discussions.has(index), refreshSource != null && q.number === refreshSource);
  }).join('');
  let html = `<section class="score"><strong>${correct.length}<span style="font-size:24px"> / ${readable}</span></strong>
    <p>정답 · ${esc(summary)}</p>${notes}
    <div class="bar"><i style="width:${readable ? correct.length/readable*100 : 0}%"></i></div></section>`;
  if (recordsView && language_notes.length) {
    const quotes = language_notes.map(({index, quote}) => {
      const label = index === 'summary' ? '요약' : `${questions[index]?.number ?? index + 1}번`;
      return `<li>${esc(label)} · “${esc(quote)}”</li>`;
    }).join('');
    html += `<section class="card"><h2>대화에서 짚은 표현</h2><ul class="steps">${quotes}</ul></section>`;
  }
  if (mistakes.length) {
    const title = count('incorrect') ? '오답과 해설' : '풀이와 해설';
    html += `<div class="section-heading"><h2>${title}</h2></div>${cards(mistakes)}`;
  }
  if (ordinaryCorrect.length) {
    html += `<details class="correct-questions"><summary>맞힌 문제 ${ordinaryCorrect.length}개 보기</summary>${cards(ordinaryCorrect)}</details>`;
  }
  if (weaknesses.length) {
    const steps = weaknesses.map(w => `<li>${subjectText(typeof w === 'string' ? w : w.description)}</li>`).join('');
    html += `<section class="card"><h3>다음에 다시 확인해요</h3><ul class="steps">${steps}</ul></section>`;
  }
  if (corrections.length) {
    html += `<div class="section-heading"><h2>대화 후 정답 인정</h2></div>${cards(corrections)}`;
  }
  return html;
}

function question(q, index, hasDiscussion, canRefreshPractice) {
  const label = q.correction ? '정답 인정' : ({incorrect:'다시 풀어 봐요',blank:'함께 풀어 봐요',unreadable:'확인 필요'}[q.status] || '정답');
  const page = q.page ? (/^\d+$/.test(q.page) ? `${q.page}쪽` : q.page) : '';
  const choices = q.choices?.length
    ? `<ol class="question-choices">${q.choices.map(choice => `<li>${subjectText(choice)}</li>`).join('')}</ol>` : '';
  const problem = q.printed_question ? `<div class="problem-text"><h4>문제</h4><p>${subjectText(q.printed_question)}</p>${choices}</div>` : '';
  const discussion = !recordsView || hasDiscussion
    ? discussionPanel(index, recordsView ? '대화 기록' : '이 문제 물어보기', recordsView ? null : 'student') : '';
  return `<article class="card"><div class="question-title"><div><h3>${esc(q.number)}번</h3><p class="topic">${page?`${esc(page)} · `:''}${esc(q.topic)}</p></div><span class="badge ${q.status==='unreadable'?'neutral':q.status==='correct'?'':'warn'}">${label}</span></div>${problem}<div class="answers"><div class="answer ${q.status==='incorrect'?'wrong':''}"><small>내 답</small><strong>${subjectText(q.student_answer || '—')}</strong></div><div class="answer good"><small>${q.correction?'인정한 답':'정답'}</small><strong>${subjectText(q.correct_answer || '—')}</strong></div></div>${diagram(q.diagram)}${q.explanation.length?`<h3>같이 살펴볼까요?</h3><ol class="steps">${q.explanation.map(step=>`<li>${subjectText(step)}</li>`).join('')}</ol>`:''}${discussion}${canRefreshPractice?'<div data-practice-refresh></div>':''}</article>`;
}

function bindDiscussions(jobId) {
  for (const panel of app.querySelectorAll('[data-discussion]')) {
    const scope = panel.dataset.discussion;
    const url = scope === 'overall' ? '/api/discussion/overall' : `/api/discussion/${jobId}/${scope}`;
    const request = options => api(url, options, subjectBase);
    const log = panel.querySelector('.discussion-messages');
    const form = panel.querySelector('form');
    const input = form?.querySelector('textarea');
    const send = form?.querySelector('button');
    const status = panel.querySelector('.discussion-status');
    let timer, busy = false, revision = 0, draft;
    function show(turns) {
      log.innerHTML = turns.map(turn => `<p class="chat-user"><strong>${turn.speaker==='parent'?'parent':esc(learnerName)} &gt;</strong> ${subjectText(turn.text)}</p>${turn.reply?`<p class="chat-reply"><strong>Codex &gt;</strong> ${subjectText(turn.reply)}${turn.correction?' <span class="badge">채점 정정 반영</span>':''}</p>`:''}`).join('');
      const latest = turns[turns.length - 1];
      const pending = latest && ['pending','working'].includes(latest.status);
      if (!form) {
        status.textContent = !turns.length ? '아직 기록된 대화가 없어요.' : pending ? '아직 답변을 준비하고 있어요.' : latest.status === 'error' ? (latest.error || '마지막 질문에 대한 답변이 저장되지 않았어요.') : '';
        if (pending) timer = setTimeout(refresh, 2500);
        return;
      }
      send.disabled = Boolean(pending);
      status.textContent = pending ? '답변을 준비하고 있어요…' : (latest?.error || '');
      if (latest?.status === 'error') {
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'refresh-link';
        retry.textContent = '답변 다시 요청';
        retry.addEventListener('click', () => submit({...latest, retry:true}, false));
        log.append(retry);
      }
      if (!pending && turns.some(turn => turn.correction)) {
        const update = document.createElement('button');
        update.type = 'button';
        update.className = 'refresh-link';
        update.textContent = '정정된 채점 결과 보기';
        update.addEventListener('click', () => {
          if (readingView) location.reload();
          else refreshWaiting();
        });
        log.append(update);
      }
      if (pending) timer = setTimeout(refresh, 2500);
    }
    async function refresh() {
      clearTimeout(timer);
      if (!panel.open || !panel.isConnected || busy) return;
      const requestRevision = ++revision;
      try {
        const {turns} = await request();
        if (requestRevision === revision && panel.open && panel.isConnected) show(turns);
      } catch (_) {
        if (requestRevision !== revision || !panel.open || !panel.isConnected) return;
        status.textContent = '대화를 다시 불러오는 중이에요.';
        timer = setTimeout(refresh, 4000);
      }
    }
    async function submit(payload, clearInput) {
      if (busy) return;
      busy = true;
      ++revision;
      clearTimeout(timer);
      send.disabled = true;
      status.textContent = '질문을 보내고 있어요…';
      try {
        const {turns} = await request({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
        if (clearInput && input.value.trim() === payload.text) input.value = '';
        if (clearInput) draft = undefined;
        if (panel.isConnected) show(turns);
      } catch (error) {
        status.textContent = error.status ? error.message : '연결이 끊겼어요. 다시 보내 주세요.';
        send.disabled = false;
      } finally {
        busy = false;
      }
    }
    panel.addEventListener('toggle', refresh);
    form?.addEventListener('submit', event => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text) return;
      if (draft?.text !== text) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        draft = {text, id:Array.from(bytes, value => value.toString(16).padStart(2,'0')).join('')};
      }
      submit(draft, true);
    });
  }
}
function renderPrint(job, version) {
  if (recordsView) return;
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
      try {
        const updated = await api(`/api/job/${job.id}`);
        if (version === routeVersion) renderDetail(updated,job.id,version);
      }
      catch (_) { if (version === routeVersion) renderPrint(job,version); }
    },version,3500);
  }
}

function renderPracticeRefresh(job, version) {
  const container = document.querySelector('[data-practice-refresh]');
  const info = job.practice_refresh;
  if (!container || !info || version !== routeVersion) return;
  clearTimeout(container.printTimer);
  if (!info.remaining) {
    container.textContent = '정정 후 인쇄할 복습 문제가 남아 있지 않아요.';
    return;
  }
  const state = info.print?.status;
  const waiting = state === 'pending' || state === 'submitting';
  container.innerHTML = `<p class="muted">정답으로 인정된 문항의 복습 문제는 갱신 학습지에서 빠져요.</p>${info.has_pdf?`<a class="secondary" href="${base}/pdf-revised/${esc(job.id)}" target="_blank" rel="noopener">갱신 복습지 PDF 보기 ↗</a>`:''}
    ${info.can_print?'<button class="secondary" data-refresh-print type="button">복습문제 갱신 &amp; 인쇄</button>':''}
    <p class="muted" role="status">${waiting?'갱신 학습지를 프린터로 보내고 있어요.':state==='submitted'?'갱신 학습지 출력 요청을 보냈어요.':esc(info.print?.error || '')}</p>`;
  const button = container.querySelector('[data-refresh-print]');
  if (button) button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await api(`/api/refresh-practice/${job.id}`, {method:'POST'});
      renderPracticeRefresh(await api(`/api/job/${job.id}`), version);
    } catch (error) {
      if (!container.isConnected) return;
      container.querySelector('[role=status]').textContent = error.message;
      button.disabled = false;
    }
  });
  if (waiting) container.printTimer = setTimeout(async () => {
    if (!container.isConnected || version !== routeVersion) return;
    try { renderPracticeRefresh(await api(`/api/job/${job.id}`), version); }
    catch (_) { if (container.isConnected) renderPracticeRefresh(job, version); }
  }, 3500);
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
function backLink() {
  return recordsView ? `<a class="back" href="${esc(path)}">← 학습 기록</a>` : '<a class="back" href="#home">← 학습 홈</a>';
}
function detailNavigation() {
  return `<div class="detail-nav">${backLink()}<button id="refresh-detail" type="button" class="refresh-link">↻ 결과 새로고침</button></div>`;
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
  learnerName = job.display_name || learnerName;
  const back = detailNavigation();
  if(job.status !== 'done') {
    const received = job.status === 'preparing' || job.status === 'pending';
    const waitMessage = job.status === 'error' ? job.error
      : job.status === 'preparing' ? '사진을 받았어요. 방향을 확인한 뒤 채점을 시작해요.'
      : '화면을 닫고 나중에 다시 열어도 채점은 계속 진행돼요.';
    if (renderedStatus !== job.status) {
      app.innerHTML = `${back}<section class="card waiting">${job.status==='error'?'':'<div class="spinner"></div>'}<h2>${job.status==='error'?'학습을 완료하지 못했어요':received?'사진을 잘 받았어요!':'열심히 채점하고 있어요'}</h2><p id="wait-message" class="muted">${esc(waitMessage)}</p>${job.status==='error'?(recordsView?'':'<button id="retry" class="primary">다시 시도</button>'):'<p id="batch-progress" class="muted wait-detail"></p>'}</section>${job.photos_ready===false?'':photoList(job)}`;
      renderedStatus = job.status;
      bindDetailRefresh(id,version);
      bindPhotos();
      if (job.status === 'error' && !recordsView) {
        document.querySelector('#retry').addEventListener('click',async event=>{
          event.currentTarget.disabled = true;
          try { await api(`/api/retry/${id}`,{method:'POST'}); renderedStatus = ''; await detail(id,version); }
          catch (err) { const message=document.querySelector('#wait-message'), retry=document.querySelector('#retry'); if(message) message.textContent = err.message; if(retry) retry.disabled = false; }
        });
      }
    } else {
      document.querySelector('#wait-message').textContent = waitMessage;
    }
    const progress = document.querySelector('#batch-progress');
    if (progress) progress.textContent = job.status==='preparing' ? '' : job.progress ? `사진 ${job.progress.completed}/${job.progress.total}장 분석 완료` : '완료되면 자동으로 해설이 표시돼요.';
    schedule(()=>detail(id,version),version,job.status==='error'?8000:5000);
    return;
  }
  const snapshot = JSON.stringify([job.result,job.review,job.practice_refresh?.sources,recordsView ? [job.discussion_indices, job.language_notes] : null]);
  if (renderedStatus==='done' && renderedResult===snapshot) {
    const refresh = document.querySelector('#refresh-detail');
    if (refresh) refresh.textContent = '↻ 결과 새로고침';
    if(job.result.practice.length) renderPrint(job,version);
    renderPracticeRefresh(job,version);
    return;
  }
  const result = job.result;
  const cards = questionResults({...result, discussion_indices: job.discussion_indices,
    language_notes: job.language_notes, refreshSource: job.practice_refresh?.sources[0]});
  app.innerHTML = `${back}<div class="hero"><h1>${esc(result.title)}</h1><p>${job.parent?'복습 결과':'오늘의 채점 결과'}</p></div>${cards}`;
  if (recordsView) {
    app.innerHTML += discussionCard('session');
    if (result.practice.length) {
      app.innerHTML += `<section class="card practice-card"><h2>복습 문제 ${result.practice.length}개</h2><a class="secondary" href="${base}/pdf/${esc(job.id)}" target="_blank" rel="noopener">복습 문제 PDF 보기 ↗</a>${job.review?`<a class="secondary" href="#job/${esc(job.review)}">복습 결과 보기</a>`:''}</section>`;
    }
  } else if(job.parent) {
    app.innerHTML += '<section class="card complete"><h2>오늘의 학습 완료 🎉</h2><p>수고했어요! 어려운 개념은 다음 학습에서 이어가요.</p><a class="secondary" href="#home">홈으로 돌아가기</a></section>';
  } else if(result.practice.length) {
    const carried = Object.keys(job.practice_carryover || {}).length;
    app.innerHTML += `<section class="card practice-card"><h2>복습 문제 ${result.practice.length}개</h2><p>${carried?`지난 복습 오답 ${carried}문제 · 이번 문제집 ${result.practice.length-carried}문제`:"문제지를 풀고 사진을 올려요."}</p><a class="primary" href="${base}/pdf/${esc(job.id)}" target="_blank" rel="noopener">복습 문제 PDF 열기 ↗</a><div id="print-state" style="margin-top:12px"></div>${job.review?`<a class="secondary" href="#job/${esc(job.review)}">복습 결과 보기</a>`:'<div id="upload-section" style="margin-top:18px"></div>'}</section>`;
  } else {
    app.innerHTML += '<section class="card complete"><h2>오늘의 학습 완료 🎉</h2><a class="secondary" href="#home">홈으로 돌아가기</a></section>';
  }
  app.innerHTML += photoList(job);
  if(!recordsView && document.querySelector('#upload-section')) setupUpload(job.id);
  if(result.practice.length) renderPrint(job,version);
  renderPracticeRefresh(job,version);
  bindDetailRefresh(id,version);
  bindPhotos();
  bindDiscussions(job.id);
  renderedResult = snapshot;
  renderedStatus = 'done';
}
function showError(error) {app.innerHTML = `<section class="card"><h2>잠시만요</h2><p class="error">${esc(error.message)}</p>${backLink()}</section>`;}
function route() {
  clearTimeout(timer); releasePreviews(); const version = ++routeVersion;
  renderedStatus = ''; renderedResult = '';
  const hash = location.hash.slice(1);
  ++recordsRequest;
  if (!recordsView) remember('route', hash || 'home');
  if (hash.startsWith('job/')) {
    app.innerHTML = `${detailNavigation()}<section class="card waiting"><div class="spinner"></div><h2>학습 기록을 확인하고 있어요</h2><p id="wait-message" class="muted">연결되면 자동으로 결과를 표시해요.</p></section>`;
    bindDetailRefresh(hash.slice(4),version);
    detail(hash.slice(4),version);
  } else if (recordsView) renderRecords();
  else home(version).catch(showError);
}
function refreshWaiting() {
  const hash = location.hash.slice(1);
  if (!document.hidden && hash.startsWith('job/')) detail(hash.slice(4),routeVersion);
}

function recordCard(record) {
  const time = new Date(record.created).toLocaleTimeString('ko-KR', {timeZone:'Asia/Seoul',hour:'2-digit',minute:'2-digit'});
  const type = record.parent ? '복습' : '문제집';
  const link = `#job/${esc(record.id)}`;
  if (record.status !== 'done') {
    return `<a class="card record-card" href="${link}"><div class="record-heading"><div><p class="topic">${type} · ${esc(time)}</p><h3>${statuses[record.status]}</h3></div><span class="record-arrow">→</span></div></a>`;
  }
  const c = record.counts;
  const checked = c.correct + c.incorrect;
  return `<a class="card record-card" href="${link}"><div class="record-heading"><div><p class="topic">${type} · ${esc(time)}</p><h3>${esc(record.title)}</h3></div><span class="record-arrow">→</span></div><div class="record-stats"><span class="record-score">정답 ${c.correct}/${checked}</span>${c.incorrect?`<span class="badge warn">오답 ${c.incorrect}</span>`:''}${c.blank?`<span class="badge neutral">미응답 ${c.blank}</span>`:''}${c.already_graded?`<span class="badge neutral">이전 채점 ${c.already_graded}</span>`:''}${c.unattempted?`<span class="badge neutral">시간 내 미풀이 ${c.unattempted}</span>`:''}${c.unreadable?`<span class="badge neutral">판독 불가 ${c.unreadable}</span>`:''}</div><p class="record-summary">${esc(record.summary)}</p></a>`;
}

function mountModelSettings(container) {
  const panel = document.querySelector('#model-settings-template').content.firstElementChild.cloneNode(true);
  container.append(panel);
  if (landingView) panel.querySelector('summary').textContent = '기본 모델 설정';
  if (readingView) panel.querySelector('summary').textContent = '출제·채점·대화 모델 설정';
  const form = panel.querySelector('form');
  const model = form.querySelector('[name=model]');
  const effort = form.querySelector('[name=effort]');
  const save = form.querySelector('[type=submit]');
  const refresh = panel.querySelector('[data-refresh-models]');
  const current = panel.querySelector('[data-current-model]');
  const status = panel.querySelector('[role=status]');
  const endpoint = landingView ? path : base;
  const inherit = panel.querySelector('[data-inherit]');
  let catalog = null, selected = null, busy = false;
  inherit.addEventListener('click', async () => {
    if (busy) return;
    inherit.disabled = true;
    try {
      await api('/api/model-settings', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({inherit:true})}, endpoint);
      await load();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      inherit.disabled = false;
    }
  });

  function updateEfforts(preferred, useDefault) {
    const entry = catalog?.find(item => item.model === model.value);
    effort.replaceChildren(new Option('추론 수준 선택', ''));
    for (const value of entry?.efforts || []) effort.add(new Option(value, value));
    if (entry?.efforts.includes(preferred)) effort.value = preferred;
    else if (entry && useDefault) {
      effort.value = entry.efforts.find(value => value === 'medium') ||
        (entry.efforts.includes(entry.default_effort) ? entry.default_effort : entry.efforts[0]);
    }
    effort.disabled = busy || !entry;
    save.disabled = busy || !entry || !effort.value;
  }

  async function load(force = false) {
    if (busy) return;
    busy = true;
    refresh.disabled = model.disabled = effort.disabled = save.disabled = true;
    status.textContent = 'Codex 모델 목록을 확인하고 있어요…';
    try {
      const response = await api('/api/model-settings' + (force ? '?refresh=1' : ''), undefined, endpoint);
      selected = response.selected;
      inherit.hidden = landingView || response.inherited;
      catalog = response.models;
      current.textContent = `${selected.model} · ${selected.effort}${response.inherited ? ' (기본)' : ''}`;
      model.replaceChildren(new Option('모델 선택', ''));
      for (const entry of catalog || []) model.add(new Option(entry.label, entry.model));
      const active = catalog?.find(entry => entry.model === selected.model);
      model.value = active ? active.model : '';
      status.textContent = !catalog ? '목록을 확인하지 못했어요. 현재 설정은 유지돼요.'
        : !active ? '저장된 모델이 현재 목록에 없어요. 계속 사용하려면 목록에서 다른 모델을 선택해 주세요.'
        : !active.efforts.includes(selected.effort) ? '저장된 추론 수준이 현재 목록에 없어요. 지원하는 수준을 선택해 주세요.' : '';
    } catch (error) {
      catalog = null;
      status.textContent = error.status ? error.message : '모델 목록을 확인하지 못했어요.';
    } finally {
      busy = refresh.disabled = false;
      model.disabled = !catalog?.length;
      updateEfforts(selected?.effort, false);
    }
  }

  panel.addEventListener('toggle', () => { if (panel.open) load(); });
  refresh.addEventListener('click', () => load(true));
  model.addEventListener('change', () => updateEfforts(effort.value || selected?.effort, true));
  effort.addEventListener('change', () => { save.disabled = !model.value || !effort.value; });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !model.value || !effort.value) return;
    busy = refresh.disabled = model.disabled = effort.disabled = save.disabled = true;
    try {
      const body = JSON.stringify({model: model.value, effort: effort.value});
      const result = await api('/api/model-settings', {method:'POST',headers:{'Content-Type':'application/json'},body}, endpoint);
      inherit.hidden = landingView;
      selected = result.selected;
      current.textContent = `${selected.model} · ${selected.effort}`;
      status.textContent = readingView ? '저장했어요. 다음 출제, 채점, 대화부터 적용돼요.' : '저장했어요. 다음 채점과 대화부터 적용돼요.';
    } catch (error) {
      status.textContent = error.status ? error.message : '설정을 저장하지 못했어요. 다시 시도해 주세요.';
    } finally {
      busy = refresh.disabled = model.disabled = effort.disabled = save.disabled = false;
    }
  });
}

async function renderRecords() {
  const request = ++recordsRequest;
  clearTimeout(timer);
  if (!document.querySelector('#record-list')) {
    app.innerHTML = `<div class="detail-nav"><a class="back" href="/result/${esc(learner)}">← 종합 기록</a><button id="refresh-records" type="button" class="refresh-link">↻ 기록 새로고침</button></div><section class="hero"><h1>${subjectLabel} 학습 기록</h1><p id="record-owner">${esc(learnerName)}의 일별 학습과 복습 결과</p></section>${discussionCard('overall')}<div data-model-settings></div><div data-student-instructions></div><div id="record-list"><p class="muted">기록을 불러오는 중…</p></div>`;
    document.querySelector('#refresh-records').addEventListener('click',renderRecords);
    mountModelSettings(document.querySelector('[data-model-settings]'));
    mountStudentInstructions(document.querySelector('[data-student-instructions]'));
    bindDiscussions();
  }
  try {
    const data = await api('/api/records');
    if (request !== recordsRequest) return;
    learnerName = data.display_name || learnerName;
    document.querySelector('#record-owner').textContent = learnerName + '의 일별 학습과 복습 결과';
    const days = new Map();
    for (const record of data.records) {
      const day = record.id.split('/')[0];
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(record);
    }
    document.querySelector('#record-list').innerHTML = days.size ? [...days].map(([day, records]) => `<section class="record-day"><div class="section-heading"><h2>${esc(day)}</h2><span class="muted">${records.length}회 학습</span></div>${records.map(recordCard).join('')}</section>`).join('') : `<section class="card empty"><h2>아직 학습 기록이 없어요.</h2></section>`;
    timer = setTimeout(renderRecords, data.records.some(record=>['preparing','pending','working'].includes(record.status))?5000:15000);
  } catch (_) {
    if (request !== recordsRequest) return;
    document.querySelector('#record-list').innerHTML = '<section class="card"><p class="muted">서버 연결을 기다리고 있어요. 자동으로 다시 확인할게요.</p></section>';
    timer = setTimeout(renderRecords, 5000);
  }
}

function mountStudentInstructions(container) {
  const endpoint = `${path}/api/instructions`;
  container.innerHTML = `<details class="card instruction-editor">
    <summary>${landingView ? '공통' : readingView ? '독해' : subjectLabel} Codex 지침 편집</summary>
    <form>
      <label for="instruction-file">지침 파일</label>
      <select id="instruction-file" disabled></select>
      <label for="instruction-markdown">Markdown</label>
      <textarea id="instruction-markdown" rows="15" spellcheck="false" disabled></textarea>
      <button type="submit" class="primary" disabled>저장</button>
      <p class="muted" role="status"></p>
    </form>
  </details>`;
  const panel = container.querySelector('details');
  const form = panel.querySelector('form');
  const select = form.querySelector('select');
  const editor = form.querySelector('textarea');
  const save = form.querySelector('button');
  const status = form.querySelector('[role="status"]');
  const documents = new Map();
  let active, opening = false;

  async function openDocument(filename) {
    select.disabled = editor.disabled = save.disabled = true;
    status.textContent = '지침을 불러오고 있어요.';
    try {
      if (!documents.has(filename)) {
        const file = await api(`${endpoint}/${encodeURIComponent(filename)}`, undefined, '');
        documents.set(filename, {...file, draft:file.markdown});
      }
      active = filename;
      editor.value = documents.get(active).draft;
      editor.disabled = false;
      save.disabled = editor.value === documents.get(active).markdown;
      status.textContent = '';
    } catch (error) {
      if (active) {
        select.value = active;
        editor.disabled = false;
        save.disabled = editor.value === documents.get(active).markdown;
      }
      status.textContent = error.message;
    } finally {
      select.disabled = false;
    }
  }

  panel.addEventListener('toggle', async () => {
    if (!panel.open || opening || active) return;
    opening = true;
    status.textContent = '지침 목록을 불러오고 있어요.';
    try {
      const {documents:files} = await api(endpoint, undefined, '');
      const groups = new Map();
      for (const {name, area, label} of files) {
        if (!groups.has(area)) {
          const group = document.createElement('optgroup');
          group.label = area;
          groups.set(area, group);
        }
        groups.get(area).append(new Option(`${label} · ${name}`, name));
      }
      select.replaceChildren(...groups.values());
      await openDocument(select.value);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      opening = false;
    }
  });
  select.addEventListener('change', () => openDocument(select.value));
  editor.addEventListener('input', () => {
    const file = documents.get(active);
    file.draft = editor.value;
    save.disabled = file.draft === file.markdown;
    status.textContent = save.disabled ? '' : '저장하지 않은 변경사항이 있어요.';
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (save.disabled) return;
    const {draft, revision} = documents.get(active);
    select.disabled = editor.disabled = save.disabled = true;
    status.textContent = '저장하고 있어요.';
    try {
      const file = await api(`${endpoint}/${encodeURIComponent(active)}`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({markdown:draft, revision})
      }, '');
      documents.set(active, {...file, draft:file.markdown});
      editor.value = file.markdown;
      status.textContent = '저장했어요. 다음 Codex 호출부터 적용돼요.';
    } catch (error) {
      status.textContent = error.message;
      save.disabled = false;
    } finally {
      select.disabled = editor.disabled = false;
    }
  });
}

if (landingView) {
  const registration = document.querySelector('[data-register-student]');
  if (registration) mountRegistration(registration);
  if (document.body.dataset.legacyMath && location.hash.startsWith('#job/')) {
    location.replace(document.body.dataset.legacyMath + location.search + location.hash);
  }
  const instructions = document.querySelector('[data-student-instructions]');
  if (instructions) mountStudentInstructions(instructions);
  const models = document.querySelector('[data-model-settings]');
  if (models) mountModelSettings(models);
} else if (readingView) {
  bindPhotos();
  const settings = document.querySelector('[data-model-settings]');
  if (settings) mountModelSettings(settings);
  const instructions = document.querySelector('[data-student-instructions]');
  if (instructions) mountStudentInstructions(instructions);
  if (document.querySelector('[data-reading-upload]')) setupUpload();
  const results = app.querySelector('[data-questions]');
  if (results) results.innerHTML = questionResults(JSON.parse(results.dataset.questions));
  for (const slot of app.querySelectorAll('[data-chat]')) {
    slot.innerHTML = discussionCard(slot.dataset.chat);
  }
  bindDiscussions(results?.dataset.job);
  const readingChat = document.querySelector('#reading-discussion .discussion');
  if (readingChat) {
    const openChat = () => { if (location.hash === '#reading-discussion') readingChat.open = true; };
    window.addEventListener('hashchange', openChat);
    openChat();
  }
  const copyForm = document.querySelector('[data-copy-summary]');
  if (copyForm) copyForm.addEventListener('submit', async event => {
    event.preventDefault();
    const button = copyForm.querySelector('button');
    const status = copyForm.querySelector('[role="status"]');
    if (button.disabled) return;
    button.disabled = true;
    status.textContent = '';
    try {
      const response = await fetch(copyForm.action, {
        method:'POST', body:new URLSearchParams(new FormData(copyForm)), cache:'no-store'
      });
      if (!response.ok) throw new Error((await response.json()).error || '따라 쓴 문장을 저장하지 못했어요.');
      const target = new URL(response.url);
      target.hash = 'reading-passage';
      if (target.pathname === location.pathname && target.search === location.search) {
        history.replaceState(null, '', target.href);
        location.reload();
      } else {
        location.assign(target.href);
      }
    } catch (error) {
      status.textContent = error.message;
      button.disabled = false;
    }
  });
} else if (recordsView) {
  document.querySelector('.brand').href = path;
  window.addEventListener('hashchange',route);
  const refreshRecordView = () => location.hash.startsWith('#job/') ? refreshWaiting() : renderRecords();
  window.addEventListener('pageshow',event=>{ if(event.persisted) refreshRecordView(); });
  document.addEventListener('visibilitychange',()=>{ if(!document.hidden) refreshRecordView(); });
  route();
} else {
  window.addEventListener('hashchange',route);
  window.addEventListener('online',refreshWaiting);
  window.addEventListener('pageshow',event=>{ if(event.persisted) refreshWaiting(); });
  document.addEventListener('visibilitychange',refreshWaiting);
  const savedRoute = recall('route');
  if (!location.hash && savedRoute && savedRoute.startsWith('job/')) location.replace(`#${savedRoute}`);
  else route();
}
function studentFields(registering) {
  const grades = Array.from({length:12}, (_,index) => {
    const school = index < 6 ? '초등학교' : index < 9 ? '중학교' : '고등학교';
    const year = index < 6 ? index + 1 : (index - 6) % 3 + 1;
    return `<option value="${index + 1}">${school} ${year}학년</option>`;
  });
  return `
    <label>이름<input class="text-input" name="display_name" placeholder="학습 화면에 표시할 이름" maxlength="40" required></label>
    <label>생년월일 <span class="muted">(선택)</span>
      <input class="text-input" name="birth_date" type="date" min="1900-01-01"></label>
    <output class="muted" data-age></output>
    <label>현재 학년<select name="grade" ${registering ? 'required' : ''}>
      <option value="">${registering ? '학년 선택' : '미설정'}</option>${grades.join('')}</select></label>
    <label class="profile-notify"><input name="notify" type="checkbox"> 채점 결과 알림</label>`;
}

function bindBirthDate(form, registering) {
  const birth = form.elements.birth_date;
  const grade = form.elements.grade;
  const output = form.querySelector('[data-age]');
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone:'Asia/Seoul', year:'numeric', month:'2-digit', day:'2-digit'
  }).formatToParts(new Date());
  const today = Object.fromEntries(parts.map(({type,value}) => [type,value]));
  birth.max = `${today.year}-${today.month}-${today.day}`;
  let suggest = registering;
  grade.addEventListener('change', () => { suggest = !grade.value; });
  function updateAge() {
    const valid = birth.value && birth.validity.valid;
    if (!valid) {
      output.textContent = '';
      if (suggest) grade.value = '';
      return;
    }
    const birthYear = Number(birth.value.slice(0,4));
    const age = Number(today.year) - birthYear - Number(birth.max.slice(5) < birth.value.slice(5));
    output.textContent = `만 ${age}세`;
    if (suggest) {
      const schoolYear = Number(today.year) - Number(Number(today.month) < 3);
      const estimated = schoolYear - birthYear - 6;
      grade.value = estimated >= 1 && estimated <= 12 ? String(estimated) : '';
      if (grade.value) output.textContent += ' · 추천 학년을 확인해 주세요.';
    }
  }
  birth.addEventListener('input', updateAge);
  return updateAge;
}

function formSettings(form) {
  const settings = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    if (input.type === 'checkbox') settings[input.name] = input.checked;
    else if (input.name === 'grade') settings.grade = Number(input.value) || null;
    else settings[input.name] = input.value;
  }
  return settings;
}

function mountRegistration(container) {
  container.innerHTML = `<form>${studentFields(true)}
    <p role="status" class="error"></p>
    <div class="registration-actions">
      <button type="button" class="secondary">취소</button>
      <button class="primary" type="submit">학생 추가</button>
    </div>
  </form>`;
  const form = container.querySelector('form');
  const status = form.querySelector('[role=status]');
  const submit = form.querySelector('[type=submit]');
  const cancel = form.querySelector('[type=button]');
  bindBirthDate(form, true);
  cancel.addEventListener('click', () => {
    if (document.referrer && new URL(document.referrer).origin === location.origin) {
      history.back();
      return;
    }
    app.innerHTML = `<section class="card"><h2>등록을 취소했어요.</h2>
      <a class="secondary" href="${esc(path)}">다시 입력하기</a></section>`;
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = cancel.disabled = true;
    status.textContent = '';
    try {
      const result = await api(`/${learner}/register`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(formSettings(form))
      }, '');
      if (recordsView && base.split('/')[2] && !result.subjects.includes(subject)) {
        location.replace('/result/' + learner);
      } else {
        location.reload();
      }
    } catch (error) {
      status.textContent = error.message;
      submit.disabled = cancel.disabled = false;
    }
  });
}

function mountProfileSettings(container) {
  const endpoint = path + '/api/profile';
  const difficulty = {easy:'쉬움', medium:'보통', hard:'어려움'};
  const span = {one:'한 단락', two:'두 단락', 'three-four':'서너 단락', whole:'글 전체'};
  const options = labels => Object.entries(labels).map(([value,label]) =>
    `<option value="${value}">${label}</option>`).join('');
  const fields = readingView ? `
    <label>난이도<select name="difficulty">${options(difficulty)}</select></label>
    <label>지문 분량<select name="span">${options(span)}</select></label>
    <label><input name="auto_adjust" type="checkbox"> 학습 5회마다 난이도·분량 자동 조정</label>` : studentFields(false);
  container.innerHTML = `<details class="card instruction-editor"><summary>${readingView ? '독해 난이도와 분량' : '학생 프로필'}</summary>
    <form hidden>${fields}<button class="primary">저장</button></form>
    <p class="muted" role="status"></p><div data-changes></div></details>`;
  const panel = container.querySelector('details');
  const form = panel.querySelector('form');
  const status = panel.querySelector('[role=status]');
  const updateAge = readingView ? null : bindBirthDate(form, false);
  const changeLog = panel.querySelector('[data-changes]');
  let previous, busy = false;
  function show(data) {
    previous = data.settings;
    for (const [key,value] of Object.entries(previous)) {
      const input = form.elements.namedItem(key);
      if (input.type === 'checkbox') input.checked = value;
      else input.value = value ?? '';
    }
    if (updateAge) updateAge();
    form.hidden = false;
    if (data.history?.length) {
      const label = item => `${difficulty[item.difficulty]} · ${span[item.span]} · 자동 ${item.auto_adjust ? '켬' : '끔'}`;
      changeLog.innerHTML = '<h3>최근 변경</h3>' + data.history.slice().reverse().map(item =>
        `<p>${esc(item.date.slice(0,10))} · ${esc(item.reason)}<br><span class="muted">${label(item.previous)} → ${label(item.current)}</span></p>`).join('');
    }
  }
  panel.addEventListener('toggle', async () => {
    if (!panel.open || previous || busy) return;
    busy = true;
    try {
      show(await api(endpoint, undefined, ''));
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !previous) return;
    const settings = formSettings(form);
    busy = true;
    try {
      show(await api(endpoint, {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({settings, previous})}, ''));
      if (!readingView) app.querySelector('.hero p').textContent = previous.display_name;
      status.textContent = '저장했어요.';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
    }
  });
}

const profileSettings = document.querySelector('[data-profile-settings]');
if (profileSettings) mountProfileSettings(profileSettings);
