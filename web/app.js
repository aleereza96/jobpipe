'use strict';
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const state = {view:'jobs', filter:'shortlisted', search:'', offset:0, jobs:[], config:null, run:'idle', detail:null, request:0, liveRefreshAt:0, liveRefreshBusy:false};
const labels = {shortlisted:'Shortlisted',applied:'Applied',skipped:'Skipped',low_score:'Low match',needs_review:'Needs eligibility review'};
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let toastTimer;
let jobCvEditor = null;
let jobCvOpenCounter = 0;
function toast(message, error=false){$('#toast').textContent=message;$('#toast').className='toast'+(error?' error':'');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.add('hidden'),6500);}
async function api(path, data){const options=data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Jobpipe':'1'},body:JSON.stringify(data)};const response=await fetch(path,options);const result=await response.json();if(!response.ok)throw new Error(result.error||'Something went wrong');return result;}
function safely(fn){return async event=>{try{await fn(event);}catch(error){toast(error.message,true);}};}
function safeLink(url){try{const value=new URL(url);return ['http:','https:'].includes(value.protocol)?value.href:null;}catch{return null;}}
function date(value){if(!value)return '';const d=new Date(value);return Number.isNaN(d.getTime())?'':d.toLocaleDateString(undefined,{month:'short',day:'numeric'});}
function empty(title,body,action=''){return `<div class="empty"><div class="empty-symbol">✧</div><h3>${escapeHTML(title)}</h3><p>${escapeHTML(body)}</p>${action}</div>`;}
function table(jobs){if(!jobs.length)return empty(state.view==='followups'?'All caught up':'A little room for possibility',state.view==='followups'?'No follow-ups are due. Mark an opportunity as applied and it will appear here after seven days.':state.search?'No roles match your search. Try another company or keyword.':'No jobs in this view yet. Start a search or add a posting to your inbox.');return `<table class="job-table"><thead><tr><th>Role & company</th><th>Location</th><th>AI fit</th><th>${state.view==='followups'?'Applied':'Status'}</th><th aria-label="Details"></th></tr></thead><tbody>${jobs.map(j=>`<tr><td><div class="role-cell"><span class="company-avatar">${escapeHTML((j.company||'?').slice(0,2).toUpperCase())}</span><div><button class="job-title" data-job="${escapeHTML(j.id)}">${escapeHTML(j.title||'Untitled role')}</button><div class="company-name">${escapeHTML(j.company||'Company not listed')}</div></div></div></td><td class="location">${escapeHTML(j.location||'Not listed')}</td><td><span class="score ${j.score<70?'low':''}">${escapeHTML(j.score)}<small>/100</small></span></td><td>${state.view==='followups'?escapeHTML(date(j.applied_at)):`<span class="status ${escapeHTML(j.status)}">${escapeHTML(labels[j.status]||j.status)}</span>`}</td><td><button class="row-arrow" data-job="${escapeHTML(j.id)}" aria-label="View ${escapeHTML(j.title)}">↗</button></td></tr>`).join('')}</tbody></table>`;}
async function loadJobs(){const request=++state.request;const followups=state.view==='followups';const params=new URLSearchParams(followups?{due:'1'}:{status:state.filter,q:state.search,offset:String(state.offset)});if(!followups&&document.querySelector('#review-queue')?.checked)params.set('review','1');const data=await api('/api/jobs?'+params);if(request!==state.request)return;state.pageSize=data.limit||100;state.jobs=data.jobs;const target=followups?'#followups-list':'#jobs-list';$(target).innerHTML=table(data.jobs);if(!followups){$('#result-count').textContent=data.total?`${data.offset+1}–${data.offset+data.jobs.length} of ${data.total} opportunities`:'No opportunities in this view';$('#prev-page').disabled=state.offset===0;$('#next-page').disabled=state.offset+state.pageSize>=data.total;}}
async function loadStats(){const data=await api('/api/stats');$('#candidate-count').textContent=['running','stopping'].includes(state.run)?'Search in progress · completed results appear as they are saved.':data.pending?data.pending+' candidates queued for a future search.':'';$('#stat-total').textContent=data.total.toLocaleString();$('#stat-shortlisted').textContent=data.counts.shortlisted||0;$('#stat-applied').textContent=data.counts.applied||0;$('#stat-due').textContent=data.due;$('#nav-count').textContent=data.counts.shortlisted||0;$('#nav-due').textContent=data.due;}
async function loadSettings(){const data=await api('/api/settings');state.config={current_country:'',authorized_countries:[],relocation_required:false,target_countries:[],english_only:false,exclude_dutch_required:false,language_unknown_policy:'review',required_keywords:[], sponsorship_required:false, unknown_policy:'review', review_limit:10, min_relevance:4, role_keywords:[], include_unknown_location:true, include_relocation_outside_locations:false, exclude_german_required:false, ...data.config};if(!cvDirty){$('#cv-text').value=data.cv;$('#cv-format').value=data.cv_format||'md';}const form=$('#settings-form');for(const [name,value] of Object.entries(state.config)){const input=form.elements.namedItem(name);if(!input)continue;if(input.type==='checkbox')input.checked=value;else input.value=Array.isArray(value)?value.join(', '):value??'';}for(const code of ['de','nl'])form.elements['country_'+code].checked=state.config.target_countries.includes(code);form.elements.greenhouse.value=(data.config.boards?.greenhouse||[]).join(', ');form.elements.lever.value=(data.config.boards?.lever||[]).join(', ');}
async function showView(view){if(!['jobs','followups','inbox','boards','alerts','agents','cv','settings'].includes(view))view='jobs';state.view=view;$$('.view').forEach(el=>el.classList.add('hidden'));$('#'+view+'-view').classList.remove('hidden');$$('.nav').forEach(el=>el.classList.toggle('active',el.dataset.view===view));$('#crumb').textContent={jobs:'Opportunities',followups:'Follow-ups',inbox:'Add a posting',agents:'Agents',alerts:'Job alerts',boards:'Job sources',cv:'My CV',settings:'Preferences'}[view];history.replaceState(null,'','#'+view);if(['jobs','followups'].includes(view))await loadJobs();if(view==='boards')await loadBoards();if(view==='alerts')await loadAlerts();if(view==='agents')await loadAgents();if(['cv','settings'].includes(view))await loadSettings();}
function setFilter(filter){state.filter=filter;state.offset=0;$$('.tabs button').forEach(b=>b.classList.toggle('selected',b.dataset.filter===filter));return showView('jobs');}
function markdown(text){const container=document.createElement('div');for(const line of text.split('\n')){if(!line.trim())continue;const h=line.match(/^(#{1,3})\s+(.+)/);const p=document.createElement(h?(h[1].length===1?'h3':'h'+h[1].length):'p');if(h&&h[1].length===1)p.className='draft-title';p.textContent=h?h[2]:line;container.append(p);}return container.innerHTML;}
async function openJob(id){const opening=jobCvOpenCounter;const job=state.jobs.find(j=>j.id===id);if(!job)return;state.detail=job;const a=job.analysis||{};const url=safeLink(job.url);const list=(title,values)=>Array.isArray(values)&&values.length?`<h3>${title}</h3><ul>${values.map(x=>`<li>${escapeHTML(x)}</li>`).join('')}</ul>`:'';$('#job-detail').innerHTML=`<span class="score ${job.score<70?'low':''}">${escapeHTML(job.score)}<small>/100 AI FIT</small></span><h1 id="detail-title">${escapeHTML(job.title)}</h1><p class="meta">${escapeHTML(job.company)} · ${escapeHTML(job.location||'Location not listed')}</p><div class="detail-actions">${url?`<a class="primary" href="${escapeHTML(url)}" target="_blank" rel="noopener noreferrer">Open posting ↗</a>`:''}${job.status==='shortlisted'?'<button class="secondary" id="mark-applied">Mark as applied</button>':''}${job.status==='applied'?`<span class="status applied">Applied ${escapeHTML(date(job.applied_at))} · Follow-up ${escapeHTML(date(job.follow_up_at))}</span>`:''}</div><div class="analysis-box"><h2>Why this could fit</h2><p>${escapeHTML(a.summary||a.skip||'This posting was filtered before AI scoring.')}</p>${list('Matches',a.matches)}${list('Gaps to consider',a.gaps)}${a.visa_or_relocation_signal?`<p>Visa / relocation signal: ${escapeHTML(a.visa_or_relocation_signal)}</p>`:''}</div><div class="draft-header"><h2>Your application draft</h2><button id="copy-draft" class="subtle-button hidden">Copy draft</button><button id="generate-cv-pdf" class="subtle-button hidden">Generate tailored CV PDF</button></div><div id="draft-content" class="draft loading">Loading draft…</div>`;$('#job-drawer').classList.remove('hidden');$('#drawer-backdrop').classList.remove('hidden');document.body.style.overflow='hidden';$('#close-drawer').focus();const data=await api('/api/draft?'+new URLSearchParams({id}));if(state.detail?.id!==id||opening!==jobCvOpenCounter)return;state.draft=data.text;$('#draft-content').classList.remove('loading');$('#draft-content').innerHTML=data.text?markdown(data.text):empty('No draft for this role','Drafts are created after fit and eligibility checks pass.');$('#copy-draft').classList.toggle('hidden',!data.text);$('#generate-cv-pdf').classList.toggle('hidden',!data.text&&!data.has_job_cv);}
function closeDrawer(){if(!canLeaveJobCv())return;jobCvOpenCounter++;jobCvEditor=null;$('#job-drawer').classList.add('hidden');$('#drawer-backdrop').classList.add('hidden');document.body.style.overflow='';const id=state.detail?.id;state.detail=null;const button=$$('[data-job]').find(el=>el.dataset.job===id);button?.focus();}
async function refreshLiveResults(running, now = Date.now()) {
  if (!running || state.liveRefreshBusy || now - state.liveRefreshAt < 10000) return;
  state.liveRefreshBusy = true;
  state.liveRefreshAt = now;
  try {
    await loadStats();
    if (['jobs','followups'].includes(state.view)) await loadJobs();
  } finally {
    state.liveRefreshBusy = false;
  }
}
async function pollRun(){const data=await api('/api/run');const counts=data.counts;renderFunnel(data);$('#search-counts').textContent=counts?('Found '+counts.found+' · Passed filters '+counts.passed+' · AI jobs started '+counts.sent+' · Shortlisted '+counts.shortlisted+(data.dedup?' · Duplicates merged '+data.dedup.duplicates+' · Already processed '+data.dedup.reused:'')):'';const wasRunning=['running','stopping'].includes(state.run);state.run=data.state;const running=['running','stopping'].includes(data.state);$$('.start-search').forEach(b=>{b.disabled=running;b.querySelector('span').textContent=running?'Search in progress…':'Find opportunities';});$('#stop-search').classList.toggle('hidden',!running);$('#stop-search').disabled=data.state==='stopping';$('#run-state').textContent={idle:'Idle',running:'In progress',stopping:'Stopping…',completed:'Finished',failed:'Needs attention',stopped:'Stopped'}[data.state];$('#run-caption').textContent=data.state==='failed'?'The search stopped with an error. Check the activity below before trying again.':data.state==='completed'?'Search finished. Check the totals below for any jobs that need a retry.':running?'Search is still running. Completed results update below every 10 seconds; each job can require scoring, evidence and drafting.':data.started?'Started '+new Date(data.started).toLocaleTimeString():'Start a search to collect, score, and draft applications.';const logs=$('#run-logs');const stick=logs.scrollHeight-logs.scrollTop-logs.clientHeight<60;logs.textContent=data.logs.join('\n')||'Your progress will appear here.';if(stick)logs.scrollTop=logs.scrollHeight;$('#recheck-filters').disabled=running;$('#save-cv').disabled=running;$('#save-settings').disabled=running;if(running&&!wasRunning)$('#activity-panel').classList.remove('hidden');await refreshLiveResults(running);if(wasRunning&&!running){await loadStats();if(['jobs','followups'].includes(state.view))await loadJobs();}}
async function checkAuth(){const button=$('#check-auth');button.disabled=true;try{const data=await api('/api/auth');$('#auth-message').textContent=data.message;$('#auth-label').textContent=data.ready?'Connected':'Sign-in needed';}finally{button.disabled=false;}}
async function loadBoards() {
  const boards = await api('/api/boards');
  renderCustomSources(boards.custom_sources || []);
  const suggestions = $('#suggested-boards'); suggestions.replaceChildren();
  for (const company of boards.suggested_boards || []) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary'; button.textContent = 'Preview ' + company.name;
    button.addEventListener('click', () => { boardInput.value = company.url; boardInput.dispatchEvent(new Event('input')); boardForm.requestSubmit(); boardForm.scrollIntoView({behavior: 'smooth'}); });
    suggestions.append(button);
  }
  const sites = $('#website-sources');
  sites.replaceChildren();
  for (const site of boards.websites || []) {
    const row = document.createElement('div');
    const label = document.createElement('label');
    label.className = 'checkbox';
    const toggle = document.createElement('input');
    toggle.type = 'checkbox'; toggle.checked = site.enabled;
    const link = document.createElement('a');
    link.href = site.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
    link.textContent = site.name;
    const status = document.createElement('p'); status.setAttribute('role', 'status');
    if (site.id === 'nextleveljobs') status.textContent = 'Uses saved countries: ' + (boards.target_countries?.length ? boards.target_countries.map(c => ({de:'Germany',nl:'Netherlands'})[c]).join(', ') : 'Germany (existing default)') + '.';
    toggle.addEventListener('change', safely(async () => {
      toggle.disabled = true;
      try {
        await api('/api/websites/save', {id: site.id, enabled: toggle.checked});
        status.textContent = toggle.checked ? 'Enabled for your next search.' : 'Source disabled.';
      } catch (error) { toggle.checked = !toggle.checked; throw error; }
      finally { toggle.disabled = false; }
    }));
    label.append(toggle, link);
    const preview = document.createElement('button');
    preview.type = 'button'; preview.className = 'secondary'; preview.textContent = 'Check access';
    preview.addEventListener('click', async () => {
      preview.disabled = true; status.textContent = 'Checking public listings…';
      try {
        const result = await api('/api/websites/preview', {id: site.id});
        status.textContent = result.count + ' sample listings: ' + result.jobs.map(j => j.title).join(' · ') +
          (result.warnings.length ? ' Some job details were unavailable.' : '');
      } catch (error) { status.textContent = error.message; }
      finally { preview.disabled = false; }
    });
    row.append(label, preview, status); sites.append(row);
  }
  const list = $('#boards-list');
  list.replaceChildren();
  const hosts = {greenhouse: 'job-boards.greenhouse.io', lever: 'jobs.lever.co'};
  for (const [kind, host] of Object.entries(hosts)) {
    for (const slug of boards[kind] || []) {
      const row = document.createElement('li');
      const url = 'https://' + host + '/' + encodeURIComponent(slug);
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'subtle-button';
      remove.textContent = 'Remove';
      remove.addEventListener('click', safely(async () => {
        await api('/api/boards/remove', {url});
        await loadBoards();
      }));
      row.append(kind + ' / ' + slug + ' ', remove);
      list.append(row);
    }
  }
  if (!list.children.length) list.textContent = 'No saved boards.';
}

const boardForm = $('#boards-form');
const boardInput = boardForm.elements.url;
const boardSave = $('#boards-save');
let previewedBoard = '';
boardInput.addEventListener('input', () => {
  previewedBoard = '';
  boardSave.disabled = true;
  $('#boards-preview').replaceChildren();
  $('#boards-status').textContent = '';
});
boardForm.addEventListener('submit', safely(async event => {
  event.preventDefault();
  const url = boardInput.value;
  boardSave.disabled = true;
  $('#boards-preview').replaceChildren();
  $('#boards-status').textContent = 'Checking board…';
  try {
    const result = await api('/api/boards/preview', {url});
    if (url !== boardInput.value) return;
    previewedBoard = url;
    $('#boards-status').textContent = result.count + ' open listings. Your location filters apply during searches.';
    for (const job of result.jobs) {
      const item = document.createElement('li');
      item.textContent = [job.title, job.location].filter(Boolean).join(' · ');
      $('#boards-preview').append(item);
    }
    boardSave.disabled = false;
  } catch (error) {
    if (url === boardInput.value) $('#boards-status').textContent = error.message;
  }
}));
boardSave.addEventListener('click', safely(async () => {
  const url = previewedBoard;
  if (!url || url !== boardInput.value) return;
  boardSave.disabled = true;
  try {
    await api('/api/boards/save', {url});
    await loadBoards();
    toast('Source saved for your next search.');
  } finally {
    boardSave.disabled = url !== previewedBoard;
  }
}));

async function loadAlerts() {
  const {configured, accounts, leads} = await api('/api/gmail');
  $('#gmail-setup').open = !configured;
  $('#gmail-connect').disabled = !configured;
  $('#gmail-sync').disabled = !configured || !accounts.length;
  $('#gmail-status').textContent = configured
    ? (accounts.length ? 'Google setup saved. Connected accounts sync when you start a search.' : 'Google setup saved. Choose Connect Gmail to sign in.')
    : 'Upload your Google OAuth JSON in step 1 to enable Connect Gmail.';
  $('#gmail-accounts').replaceChildren();
  for (const account of accounts) {
    const row = document.createElement('p');
    row.textContent = account.email + ' · ' + (account.synced
      ? new Date(account.synced).toLocaleString() : 'Ready to import') + ' ';
    const disconnect = document.createElement('button');
    disconnect.className = 'secondary';
    disconnect.textContent = 'Disconnect';
    disconnect.addEventListener('click', safely(async () => {
      await api('/api/gmail/disconnect', {email: account.email});
      await loadAlerts();
    }));
    row.append(disconnect);
    $('#gmail-accounts').append(row);
  }
  $('#gmail-leads').replaceChildren();
  for (const lead of leads) {
    const row = document.createElement('div');
    const title = document.createElement('a');
    title.href = lead.url;
    title.target = '_blank';
    title.rel = 'noopener noreferrer';
    title.textContent = lead.title;
    const detail = document.createElement('p');
    detail.textContent = lead.source + ' · ' + (lead.ready ? 'Description available' : 'Needs description');
    row.append(title, detail);
    if (!lead.ready) {
      const form = document.createElement('form');
      const description = document.createElement('textarea');
      description.required = true;
      description.maxLength = 12000;
      description.placeholder = 'Paste the job description';
      description.setAttribute('aria-label', 'Job description for ' + lead.title);
      const add = document.createElement('button');
      add.className = 'secondary';
      add.textContent = 'Queue for scoring';
      form.append(description, add);
      form.addEventListener('submit', safely(async event => {
        event.preventDefault();
        await api('/api/gmail/description', {id: lead.id, description: description.value});
        await loadAlerts();
        toast('Posting queued for the next search.');
      }));
      row.append(form);
    }
    row.append(document.createElement('hr'));
    $('#gmail-leads').append(row);
  }
  if (!leads.length) $('#gmail-leads').textContent = 'Imported job alerts will appear here.';
}

$('#gmail-connect').addEventListener('click', safely(async () => {
  const result = await api('/api/gmail/connect', {});
  location.assign(result.url);
}));
$('#gmail-sync').addEventListener('click', safely(async () => {
  const button = $('#gmail-sync');
  button.disabled = true;
  $('#gmail-status').textContent = 'Importing job alerts…';
  try {
    const result = await api('/api/gmail/sync', {});
    await loadAlerts();
    $('#gmail-status').textContent = [
      result.added + ' new alerts imported.', ...result.errors
    ].join(' ');
  } finally {
    button.disabled = false;
  }
}));

$$('.nav').forEach(b=>b.addEventListener('click',safely(()=>showView(b.dataset.view))));
$$('[data-go]').forEach(b=>b.addEventListener('click',safely(()=>showView(b.dataset.go))));
$$('[data-filter]').forEach(b=>b.addEventListener('click',safely(()=>setFilter(b.dataset.filter))));
$('.brand').addEventListener('click',safely(async event=>{event.preventDefault();await showView('jobs');}));
$('#connection').addEventListener('click',safely(async()=>{await showView('settings');await checkAuth();}));
let searchTimer;$('#job-search').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(safely(async()=>{state.search=$('#job-search').value;state.offset=0;await loadJobs();}),220);});
$('#prev-page').addEventListener('click',safely(async()=>{state.offset=Math.max(0,state.offset-(state.pageSize||100));await loadJobs();}));$('#next-page').addEventListener('click',safely(async()=>{state.offset+=(state.pageSize||100);await loadJobs();}));
async function downloadTailoredCv(button, job) {
  button.disabled = true;
  button.textContent = 'Generating PDF…';
  try {
    const response = await fetch('/api/cv/pdf', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Jobpipe': '1'},
      body: JSON.stringify({id: job.id})
    });
    if (!response.ok) throw new Error((await response.json()).error || 'Could not generate the CV PDF.');
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1] || 'tailored-cv.pdf';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } finally {
    button.disabled = false;
    button.textContent = 'Generate tailored CV PDF';
  }
}
document.addEventListener('click', safely(async event => {
  if (event.target.id === 'generate-cv-pdf' && state.detail) {
    await downloadTailoredCv(event.target, state.detail);
  }
}));
document.addEventListener('click',safely(async event=>{const button=event.target.closest('[data-job]');if(button)await openJob(button.dataset.job);if(event.target.id==='copy-draft'){await navigator.clipboard.writeText(state.draft);toast('Draft copied. Review the details before using it.');}if(event.target.id==='mark-applied'){const id=state.detail.id;await api('/api/applied',{id});toast('Marked applied. Follow-up set for seven days from now.');await loadStats();await loadJobs();closeDrawer();}}));
$('#close-drawer').addEventListener('click',closeDrawer);$('#drawer-backdrop').addEventListener('click',closeDrawer);document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer();if(e.key==='Tab'&&!$('#job-drawer').classList.contains('hidden')){const items=[...$('#job-drawer').querySelectorAll('button:not([disabled]),a[href],textarea,summary')].filter(el=>!el.classList.contains('hidden'));const first=items[0],last=items.at(-1);if(e.shiftKey&&document.activeElement===first){last.focus();e.preventDefault();}else if(!e.shiftKey&&document.activeElement===last){first.focus();e.preventDefault();}}});
$$('.start-search').forEach(b=>b.addEventListener('click',safely(async()=>{b.disabled=true;try{await api('/api/run/start',{});$('#activity-panel').classList.remove('hidden');await pollRun();toast('Search started. You can keep browsing.');}finally{b.disabled=['running','stopping'].includes(state.run);}})));
$('#show-activity').addEventListener('click',()=>$('#activity-panel').classList.toggle('hidden'));$('#close-activity').addEventListener('click',()=>$('#activity-panel').classList.add('hidden'));$('#stop-search').addEventListener('click',safely(async()=>{await api('/api/run/stop',{});await pollRun();toast('Stopping the search. Completed jobs are saved.');}));
$('#inbox-form').addEventListener('submit',safely(async e=>{e.preventDefault();const b=e.target.querySelector('button[type=submit]');b.disabled=true;try{await api('/api/inbox',Object.fromEntries(new FormData(e.target)));e.target.reset();toast('Posting added. Start a search to score it.');}finally{b.disabled=false;}}));
const cvEditor = $('#cv-text');
const cvFormat = $('#cv-format');
const cvFile = $('#cv-file');
const cvResults = $('#cv-review-results');
const cvReviewStatus = $('#cv-review-status');
let cvDirty = false;
let cvRevision = 0;

function cvChanged(clearReview = true) {
  cvDirty = true;
  cvRevision += 1;
  $('#cv-file-status').textContent = 'Unsaved changes.';
  if (clearReview) {
    cvResults.replaceChildren();
    cvReviewStatus.textContent = '';
  }
}

cvEditor.addEventListener('input', () => cvChanged());
cvFormat.addEventListener('change', () => cvChanged());
cvFile.addEventListener('change', safely(async () => {
  const file = cvFile.files[0];
  cvFile.value = '';
  if (!file) return;
  const format = file.name.toLowerCase().split('.').pop();
  if (!['md', 'tex'].includes(format) || file.size > 400000) {
    throw new Error('Choose a Markdown (.md) or LaTeX (.tex) file under 400 KB.');
  }
  const revision = cvRevision;
  const content = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
  if (revision !== cvRevision) return;
  if (!content.trim() || content.length > 100000) {
    throw new Error('CV must contain between 1 and 100,000 characters.');
  }
  cvEditor.value = content;
  cvFormat.value = format;
  cvChanged();
  $('#cv-file-status').textContent = file.name + ' loaded. Save to make it active.';
}));

$('#save-cv').addEventListener('click', safely(async () => {
  const revision = cvRevision;
  const source = cvEditor.value, format = cvFormat.value;
  const button = $('#save-cv');
  button.disabled = true;
  $('#cv-file-status').textContent = 'Saving your CV…';
  try {
    await api('/api/settings', {cv: source, cv_format: format});
    const saved = await api('/api/settings');
    if(saved.cv !== source || saved.cv_format !== format)throw new Error('Saved CV could not be verified. Your editor text is still here; please retry.');
    if (revision === cvRevision) {
      cvDirty = false;
      $('#cv-file-status').textContent = 'Saved and verified on the server at '+new Date().toLocaleTimeString()+'. Existing job scores need explicit rescoring.';
    } else {
      $('#cv-file-status').textContent = 'Earlier version saved. You made more edits while saving; save again to include them.';
    }
    toast('CV saved and verified.');
  } catch(error) {
    cvDirty = true;
    $('#cv-file-status').textContent = 'CV NOT saved: '+error.message+' Your editor text has been kept.';
    throw error;
  } finally {button.disabled=['running','stopping'].includes(state.run);}
}));


async function reviewCv(action) {
  if(action==='rewrite'&&!$('#cv-edit-prompt').value.trim())throw new Error('Describe the changes you want first.');
  const revision = cvRevision;
  const buttons = [$('#score-cv'), $('#suggest-cv'), $('#rewrite-cv'), $('#natural-cv')];
  buttons.forEach(button => {button.disabled = true;});
  cvResults.replaceChildren();
  cvReviewStatus.textContent = action === 'score' ? 'Scoring CV…' : 'Looking for improvements…';
  try {
    const result = await api('/api/cv/review', {action, cv: cvEditor.value, format: cvFormat.value, prompt: action==='rewrite'?$('#cv-edit-prompt').value:undefined});
    if (revision !== cvRevision) return;
    if(result.agent){const note=document.createElement('p');note.textContent='Agent: '+result.agent.name+' · version '+result.agent.version;cvResults.append(note);}
    if (action === 'score') {
      cvReviewStatus.textContent = 'CV writing score: ' + result.score + '/100';
      const feedback = document.createElement('p');
      feedback.textContent = result.feedback;
      cvResults.append(feedback);
      return;
    }
    cvReviewStatus.textContent = result.edits.length
      ? 'Review each proposed edit before applying it.'
      : 'No edits matched the current CV. Try reviewing a shorter excerpt or edit directly.';
    for (const edit of result.edits) {
      const card = document.createElement('div');
      card.className = 'analysis-box';
      for (const [label, text] of [['Before', edit.before], ['After', edit.after], ['Reason', edit.reason]]) {
        const paragraph = document.createElement('p');
        paragraph.textContent = label + ': ' + text;
        card.append(paragraph);
      }
      const apply = document.createElement('button');
      apply.type = 'button';
      apply.className = 'secondary';
      apply.textContent = 'Apply edit';
      apply.addEventListener('click', safely(() => {
        const parts = cvEditor.value.split(edit.before);
        if (parts.length !== 2) throw new Error('This excerpt changed. Request fresh suggestions.');
        cvEditor.value = parts.join(edit.after);
        cvChanged(false);
        apply.disabled = true;
        apply.textContent = 'Applied';
      }));
      card.append(apply);
      cvResults.append(card);
    }
  } catch (error) {
    if (revision === cvRevision) cvReviewStatus.textContent = '';
    throw error;
  } finally {
    buttons.forEach(button => {button.disabled = false;});
  }
}

$('#score-cv').addEventListener('click', safely(() => reviewCv('score')));
$('#suggest-cv').addEventListener('click', safely(() => reviewCv('suggest')));
$('#rewrite-cv').addEventListener('click', safely(() => reviewCv('rewrite')));
$('#natural-cv').addEventListener('click', safely(() => reviewCv('natural')));

$('#settings-form').addEventListener('submit',e=>e.preventDefault());
$('#save-settings').addEventListener('click',safely(async()=>{const f=$('#settings-form');if(!f.reportValidity())return;const changes={};for(const key of ['review_limit','min_score','min_salary_eur','min_relevance','max_llm_jobs_per_run','workers','ai_timeout_seconds','arbeitnow_pages'])changes[key]=Number(f.elements[key].value);const csv=key=>f.elements[key].value.split(',').map(x=>x.trim()).filter(Boolean);for(const key of ['authorized_countries','required_keywords','include_keywords','exclude_keywords','location_keywords','role_keywords','visa_keywords'])changes[key]=csv(key);for(const key of ['current_country','language_unknown_policy','unknown_policy','candidate_note','anthropic_model','ai_provider'])changes[key]=f.elements[key].value;changes.codex_model=f.elements.codex_model.value.trim()||null;for(const key of ['relocation_required','english_only','exclude_dutch_required','sponsorship_required','use_arbeitnow','include_unknown_location','include_relocation_outside_locations','exclude_german_required'])changes[key]=f.elements[key].checked;changes.target_countries=['de','nl'].filter(code=>f.elements['country_'+code].checked);changes.boards={greenhouse:csv('greenhouse'),lever:csv('lever')};await api('/api/settings',{config:changes});await loadSettings();toast('Preferences saved for your next search.');}));
$('#check-auth').addEventListener('click',safely(checkAuth));
(async()=>{try{await Promise.all([loadStats(),showView(location.hash.slice(1)||'jobs'),pollRun()]);}catch(e){toast(e.message,true);}})();
setInterval(()=>pollRun().catch(()=>{}),2500);

const originalOpenJob = openJob;
openJob = async function(id) {
 if(!state.jobs.some(job=>job.id===id)||!canLeaveJobCv())return;
 const opening=++jobCvOpenCounter;jobCvEditor=null;
 await originalOpenJob(id);
 if(state.detail?.id!==id||opening!==jobCvOpenCounter)return;
 mountJobCv(id);
 const a=state.detail.analysis||{};
 const section=document.createElement('section');
 section.innerHTML='<p>'+escapeHTML(Object.entries(a.agents||{}).map(([stage,agent])=>stage+': '+agent.name+' v'+agent.version).join(' · '))+'</p><h2>Eligibility and evidence</h2><p>'+escapeHTML(a.eligibility?.status||'Not assessed — run a new search')+'</p>'+
 (a.eligibility?.checks||[]).map(x=>'<p>'+escapeHTML(x.requirement)+': '+escapeHTML(x.assessment)+'</p>').join('')+
 '<p>'+escapeHTML(a.evidence_status||'Evidence not available for this older analysis')+'</p>'+
 (a.evidence||[]).map(x=>'<h3>'+escapeHTML(x.requirement)+' · '+escapeHTML(x.assessment)+'</h3><p>Posting: '+escapeHTML(x.posting_evidence)+'</p><p>CV: '+escapeHTML(x.cv_evidence||'No supporting quote')+'</p>').join('');
 for(const [label,decision] of [['Interested','interested'],['Not for me','dismissed'],['Clear feedback','clear']]){
  const button=document.createElement('button');button.className='secondary';button.textContent=label;
  button.onclick=safely(async()=>{
   const reason=decision==='dismissed'?prompt('Why is this not for you? (optional)'):'';
   if(reason===null)return;
   await api('/api/feedback',{id,decision,reason});toast('Feedback saved');await loadJobs();
  });section.append(button);
 }
  const sources=document.createElement('p');
 sources.textContent='Sources: '+(state.detail.sources||[]).map(x=>x.url||x.source_id).join(' · ');
 section.append(sources);
 const languageNote=document.createElement('p'); languageNote.textContent=a.language ? 'Language: English ' + a.language.english + (a.language.required_languages.length ? ' · Explicit requirements: ' + a.language.required_languages.join(', ') : '') : 'Language: not assessed in this older analysis'; section.append(languageNote);
 const cvNote=document.createElement('p');cvNote.textContent='Scored CV: '+(state.detail.cv_match||'older or unknown');section.append(cvNote);
 if(state.detail.status!=='applied'){
  const rescore=document.createElement('button');rescore.className='secondary';rescore.textContent='Rescore with saved CV';
  rescore.onclick=safely(()=>requestRescore([id]));section.append(rescore);
 }
 $('#job-detail').append(section);
};

const queueToggle=document.createElement('label');
queueToggle.className='checkbox';
queueToggle.innerHTML='<input type="checkbox" id="review-queue"> Focused review queue';
document.querySelector('#job-search').parentElement.append(queueToggle);
queueToggle.querySelector('input').addEventListener('change',safely(async()=>{state.offset=0;await loadJobs();}));

$('#gmail-client-upload').addEventListener('change', safely(async event => {
 const file=event.target.files[0];if(!file)return;
 try {
  if(file.size>20000)throw new Error('Choose the small JSON downloaded from Google.');
  let client;try{client=JSON.parse(await file.text());}catch{throw new Error('This is not a valid JSON file.');}
  await api('/api/gmail/setup',{client});
  $('#gmail-setup-result').textContent='Google setup saved. Choose Connect Gmail to sign in.';
  await loadAlerts();
 } finally {event.target.value='';}
}));

const agentStages={scoring:'Job scoring',evidence:'Evidence review',drafting:'Application drafting',cv_score:'CV scoring',cv_edit:'CV editing and suggestions',cv_natural:'Natural wording'};
let agentLibrary=[], agentAssignments={}, editingAgent=null;
function captureAgent(){
 const agent=agentLibrary.find(a=>a.id===editingAgent);if(!agent)return;
 agent.name=$('#agent-name').value;agent.instructions=$('#agent-instructions').value;
 agent.provider=$('#agent-provider').value;agent.model=$('#agent-model').value.trim();
}
function captureAssignments(){
 for(const stage of Object.keys(agentStages)){const select=document.getElementById('assign-'+stage);if(select)agentAssignments[stage]=select.value||null;}
}
function renderAgent(){
 const agent=agentLibrary.find(a=>a.id===editingAgent);
 for(const key of ['name','instructions','provider','model']){const input=document.getElementById('agent-'+key);input.disabled=!agent;input.value=agent?.[key]||(key==='provider'?'inherit':'');}
}
function renderAgents(){
 const select=$('#agent-select');select.replaceChildren();
 for(const agent of agentLibrary){const option=document.createElement('option');option.value=agent.id;option.textContent=agent.name||'Unnamed agent';select.append(option);}
 select.value=editingAgent||'';renderAgent();
 const target=$('#agent-assignments');target.replaceChildren();
 for(const [stage,name] of Object.entries(agentStages)){
  const label=document.createElement('label');label.textContent=name;
  const choice=document.createElement('select');choice.id='assign-'+stage;
  const defaultOption=document.createElement('option');defaultOption.value='';defaultOption.textContent='Jobpipe default';choice.append(defaultOption);
  for(const agent of agentLibrary){const option=document.createElement('option');option.value=agent.id;option.textContent=agent.name||'Unnamed agent';choice.append(option);}
  choice.value=agentAssignments[stage]||'';label.append(choice);target.append(label);
 }
}
async function loadAgents(){
 const data=await api('/api/settings');agentLibrary=structuredClone(data.config.agents||[]);
 agentAssignments={...(data.config.agent_assignments||{})};editingAgent=agentLibrary[0]?.id||null;renderAgents();
}
$('#agent-select').addEventListener('change',()=>{captureAgent();captureAssignments();editingAgent=$('#agent-select').value;renderAgents();});
$('#agent-new').addEventListener('click',()=>{captureAgent();captureAssignments();const agent={id:crypto.randomUUID(),name:'New agent',instructions:'',provider:'inherit',model:'',version:1};agentLibrary.push(agent);editingAgent=agent.id;renderAgents();});
$('#agent-duplicate').addEventListener('click',()=>{captureAgent();captureAssignments();const source=agentLibrary.find(a=>a.id===editingAgent);if(!source)return;const agent={...source,id:crypto.randomUUID(),name:source.name+' copy',version:1};agentLibrary.push(agent);editingAgent=agent.id;renderAgents();});
$('#agent-delete').addEventListener('click',()=>{captureAssignments();agentLibrary=agentLibrary.filter(a=>a.id!==editingAgent);for(const stage of Object.keys(agentAssignments))if(agentAssignments[stage]===editingAgent)agentAssignments[stage]=null;editingAgent=agentLibrary[0]?.id||null;renderAgents();});
$('#save-agents').addEventListener('click',safely(async()=>{captureAgent();captureAssignments();await api('/api/settings',{config:{agents:agentLibrary,agent_assignments:agentAssignments}});await loadAgents();toast('Agents and assignments saved.');}));
for(const [stage,name] of Object.entries(agentStages)){const option=document.createElement('option');option.value=stage;option.textContent=name;$('#agent-test-stage').append(option);}
$('#agent-test').addEventListener('click',safely(async()=>{
 captureAgent();captureAssignments();const button=$('#agent-test');button.disabled=true;$('#agent-test-result').textContent='Running preview…';
 try{const result=await api('/api/agents/test',{config:{agents:agentLibrary,agent_assignments:agentAssignments},stage:$('#agent-test-stage').value,sample:$('#agent-sample').value});$('#agent-test-result').textContent=JSON.stringify(result,null,2);}
 catch(error){$('#agent-test-result').textContent=error.message;throw error;}finally{button.disabled=false;}
}));

$('#agent-export').addEventListener('click',()=>{
 captureAgent();captureAssignments();const url=URL.createObjectURL(new Blob([JSON.stringify({agents:agentLibrary,agent_assignments:agentAssignments},null,2)],{type:'application/json'}));
 const link=document.createElement('a');link.href=url;link.download='jobpipe-agents.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
});
$('#agent-import').addEventListener('change',safely(async event=>{
 const file=event.target.files[0];if(!file)return;
 try{if(file.size>250000)throw new Error('Agent file is too large.');const data=JSON.parse(await file.text());
 if(!Array.isArray(data.agents)||data.agents.length>30||!data.agent_assignments||typeof data.agent_assignments!=='object'||
 data.agents.some(a=>!a||typeof a.id!=='string'||typeof a.name!=='string'||typeof a.instructions!=='string'))throw new Error('Invalid agent file.');
 agentLibrary=data.agents;agentAssignments=data.agent_assignments;editingAgent=agentLibrary[0]?.id||null;renderAgents();toast('Imported for review. Save to activate.');}
 finally{event.target.value='';}
}));

let codexPollBusy=false;
async function pollCodexLogin(){
 if(codexPollBusy)return;codexPollBusy=true;
 try{
  const data=await api('/api/auth/login');const active=['starting','waiting'].includes(data.state);
  $('#codex-login-status').textContent=data.message;$('#codex-connect').disabled=active;
  $('#codex-cancel').classList.toggle('hidden',!active);$('#codex-logout').disabled=active;
  $('#codex-device').classList.toggle('hidden',!data.code);
  $('#codex-device-code').textContent=data.code||'';
  $('#codex-login-link').removeAttribute('href');
  if(data.url==='https://auth.openai.com/codex/device')$('#codex-login-link').href=data.url;
  if(data.state==='connected'){$('#auth-message').textContent='Codex is connected';$('#auth-label').textContent='Connected';}
 }finally{codexPollBusy=false;}
}
$('#codex-connect').addEventListener('click',safely(async()=>{await api('/api/auth/login',{});await pollCodexLogin();}));
$('#codex-cancel').addEventListener('click',safely(async()=>{await api('/api/auth/cancel',{});await pollCodexLogin();}));
$('#codex-logout').addEventListener('click',safely(async()=>{await api('/api/auth/logout',{});await pollCodexLogin();await checkAuth();}));
setInterval(()=>{if(state.view==='settings')pollCodexLogin().catch(()=>{});},2000);

async function requestRescore(ids){
 const plan=await api('/api/rescore/preview',ids?{ids}:{});
 const message='Rescore '+plan.count+' job(s) using your SAVED CV and current AI settings? This uses AI allowance and replaces successful scores and drafts. Applied and dismissed jobs are excluded. Batch size follows Jobs per search. Unsaved CV edits are not included.'+String.fromCharCode(10)+plan.jobs.map(j=>j.title).join(String.fromCharCode(10))+(plan.unavailable?' — '+plan.unavailable+' jobs have no saved description.':'');
 if(!confirm(message))return;
 await api('/api/rescore/start',{token:plan.token});$('#activity-panel').classList.remove('hidden');closeDrawer();await pollRun();toast('Rescoring started.');
}
$('#rescore-batch').addEventListener('click',safely(()=>requestRescore()));

$('#download-my-cv').addEventListener('click',safely(async()=>{
 const button=$('#download-my-cv');button.disabled=true;button.textContent='Generating PDF…';
 try{
  const response=await fetch('/api/cv/download',{method:'POST',headers:{'Content-Type':'application/json','X-Jobpipe':'1'},body:JSON.stringify({cv:cvEditor.value,format:cvFormat.value})});
  if(!response.ok)throw new Error((await response.json()).error||'Could not generate PDF.');
  const url=URL.createObjectURL(await response.blob());const link=document.createElement('a');
  link.href=url;link.download='my-cv.pdf';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 }finally{button.disabled=false;button.textContent='Download PDF';}
}));

function renderCustomSources(sources) {
  const list = $('#custom-sources-list'); list.replaceChildren();
  if (!sources.length) { list.textContent = 'No custom sources saved yet.'; return; }
  for (const source of sources) {
    const row = document.createElement('div');
    const label = document.createElement('label'); label.className = 'checkbox';
    const toggle = document.createElement('input'); toggle.type = 'checkbox'; toggle.checked = source.enabled;
    const link = document.createElement('a'); link.href = source.url; link.textContent = source.name;
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    toggle.addEventListener('change', safely(async () => {
      toggle.disabled = true;
      try { await api('/api/sources/toggle', {id: source.id, enabled: toggle.checked}); }
      catch (error) { toggle.checked = !toggle.checked; throw error; }
      finally { toggle.disabled = false; }
    }));
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'subtle-button'; remove.textContent = 'Remove';
    remove.addEventListener('click', safely(async () => { await api('/api/sources/remove', {id: source.id}); await loadBoards(); }));
    label.append(toggle, link); row.append(label, remove); list.append(row);
  }
}
let customSourceToken = '';
let customTestVersion = 0;
const customForm = $('#custom-source-form');
customForm.addEventListener('input', () => {
  customTestVersion++; customSourceToken = ''; $('#custom-save').disabled = true;
  $('#custom-preview').replaceChildren(); $('#custom-status').textContent = '';
});
customForm.addEventListener('submit', async event => {
  event.preventDefault();
  const version = ++customTestVersion; customSourceToken = '';
  $('#custom-save').disabled = true; $('#custom-test').disabled = true;
  $('#custom-preview').replaceChildren(); $('#custom-status').textContent = 'Testing public listings…';
  try {
    const result = await api('/api/sources/test', {name: customForm.elements.name.value, url: customForm.elements.url.value});
    if (version !== customTestVersion) return;
    customSourceToken = result.token; $('#custom-save').disabled = false;
    $('#custom-status').textContent = result.count + ' listings found in this sample. Your Preferences apply during searches.' + (result.warnings.length ? ' Some links could not be imported.' : '');
    for (const job of result.jobs) { const item = document.createElement('li'); item.textContent = [job.title, job.company, job.location].filter(Boolean).join(' · '); $('#custom-preview').append(item); }
  } catch (error) { if (version === customTestVersion) $('#custom-status').textContent = error.message; }
  finally { $('#custom-test').disabled = false; }
});
$('#custom-save').addEventListener('click', safely(async () => {
  const token = customSourceToken; if (!token) return;
  $('#custom-save').disabled = true;
  try {
    await api('/api/sources/save', {token});
    if (token === customSourceToken) { customSourceToken = ''; $('#custom-status').textContent = 'Source saved and enabled for your next search.'; }
    await loadBoards();
  } catch (error) { if (token === customSourceToken) $('#custom-save').disabled = false; throw error; }
}));

$('#check-setup').addEventListener('click', safely(async () => {
  const button = $('#check-setup'); button.disabled = true;
  $('#setup-status').textContent = 'Checking this installation…'; $('#setup-checks').replaceChildren();
  try {
    const result = await api('/api/setup');
    $('#setup-status').textContent = (result.ok ? 'Installation checks passed. ' : 'Some setup steps need attention. ') + result.message;
    for (const check of result.checks) {
      const row = document.createElement('li'); row.textContent = (check.ok ? '✓ ' : '⚠ ') + check.name + ': ' + check.message; $('#setup-checks').append(row);
    }
  } finally { button.disabled = false; }
}));

function renderFunnel(data) {
  const list = $('#search-funnel'); list.replaceChildren();
  $('#funnel-caption').textContent = data.funnel?.progress_incomplete ? 'Interrupted search · progress counts are incomplete' : data.funnel_saved ? 'Most recently recorded search' : 'Search breakdown';
  const funnel = data.funnel; if (!funnel) return;
  const active = ['running','stopping'].includes(data.state);
  if (active) {
    const item=document.createElement('li');
    const started=data.counts?.sent || 0;
    item.textContent=(funnel.scored+funnel.failed)+' of '+funnel.selected_for_ai+' selected AI jobs finished · '+Math.max(0,started-funnel.scored-funnel.failed)+' processing · '+Math.max(0,funnel.selected_for_ai-started)+' not started yet';
    list.append(item);
  }
  const stages = [['Collected references',funnel.collected],['Unique unprocessed candidates',funnel.unique_candidates],['Already processed references',funnel.previously_processed],['Passed local filters',funnel.passed],['Selected for AI',funnel.selected_for_ai],['Deferred by your AI limit',funnel.deferred],['AI jobs completed · scoring/evidence/drafting finished',funnel.scored],['AI failures · retry next search',funnel.failed],['Needs eligibility review',funnel.needs_review]];
  for (const [label,value] of stages) { const item=document.createElement('li'); item.textContent=label+': '+value; list.append(item); }
  for (const [reason,count] of Object.entries(funnel.rejected || {})) { const item=document.createElement('li'); item.textContent='Rejected — '+reason+': '+count; list.append(item); }
  if (funnel.reconsidered?.requeued) { const item=document.createElement('li'); item.textContent='Recovered after filter changes: '+funnel.reconsidered.requeued; list.append(item); }
}
$('#recheck-filters').addEventListener('click', safely(async () => {
  const button=$('#recheck-filters'); button.disabled=true;
  try {
    const result=await api('/api/search/recheck',{});
    $('#recheck-result').textContent=result.checked+' previously rejected jobs checked; '+result.requeued+' queued for your next search; '+result.still_rejected+' still excluded'+(result.unavailable?'; '+result.unavailable+' missing saved descriptions':'')+'. No AI calls used.';
    await loadStats(); await loadJobs();
  } finally { button.disabled=false; }
}));

function canLeaveJobCv() {
  if (!jobCvEditor) return true;
  if (jobCvEditor.saving) { toast('Please wait for this CV to finish saving.'); return false; }
  return !(jobCvEditor.dirty || jobCvEditor.proposal || jobCvEditor.generating) || confirm('Leave this job and discard unsaved CV changes or proposals?');
}
window.addEventListener('beforeunload', event => {
  if (jobCvEditor && (jobCvEditor.dirty || jobCvEditor.proposal || jobCvEditor.saving || jobCvEditor.generating)) { event.preventDefault(); event.returnValue=''; }
});
function mountJobCv(id) {
  const section=document.createElement('details');
  section.className='job-cv';
  section.innerHTML=`<summary>CV for this job</summary><p>Create a separate Markdown CV for this role. Your base CV stays unchanged, including any original LaTeX file. Review every factual claim before using it.</p><p class="job-cv-status" role="status" aria-live="polite">Open to load your CV.</p><div class="job-cv-fields hidden"><label>Job-specific CV (Markdown)<textarea class="job-cv-text" maxlength="100000" rows="18"></textarea></label><label>What would you like to change?<textarea class="job-cv-prompt" maxlength="6000" rows="4" placeholder="Emphasize transferable frontend experience for this Vue/Nuxt role. Include any real Vue projects you want to add, with their details."></textarea></label><p>The posting guides emphasis; it does not establish experience. AI uses the agent assigned to application drafting.</p><div class="job-cv-actions"><button class="secondary" data-action="generate">Propose CV for this job</button><button class="primary" data-action="save">Save for this job</button><button class="secondary" data-action="download">Download PDF</button><button class="subtle-button" data-action="reset">Use current base CV</button></div><div class="job-cv-proposal hidden"><h3>Review proposed CV</h3><div class="job-cv-notes"></div><div class="draft job-cv-preview"></div><button class="secondary" data-action="apply">Use proposed CV</button><button class="subtle-button" data-action="discard">Discard proposal</button></div></div>`;
  $('#job-detail .analysis-box').after(section);
  const editor={id,section,dirty:false,proposal:null,generating:false,saving:false,loaded:false,version:0};
  jobCvEditor=editor;
  const text=section.querySelector('.job-cv-text'),promptBox=section.querySelector('.job-cv-prompt'),status=section.querySelector('.job-cv-status');
  const current=()=>jobCvEditor===editor && state.detail?.id===id;
  const message=value=>{status.textContent=value;};
  const refresh=()=>{
    for(const button of section.querySelectorAll('[data-action]')) {
      const action=button.dataset.action;
      button.disabled=editor.working || editor.saving || editor.generating || (action==='generate'&&!editor.description_available);
    }
  };
  const clearProposal=()=>{editor.proposal=null;section.querySelector('.job-cv-proposal').classList.add('hidden');};
  text.addEventListener('input',()=>{editor.version++;editor.dirty=true;clearProposal();message('Unsaved changes to this job CV.');});
  promptBox.addEventListener('input',()=>{editor.version++;clearProposal();});
  section.addEventListener('toggle',async()=>{
    if(!section.open||editor.loaded||editor.loading)return;
    editor.loading=true;message('Loading job CV…');
    try {
      const data=await api('/api/job-cv?'+new URLSearchParams({id}));
      if(!current())return;
      Object.assign(editor,data,{loaded:true,dirty:!data.saved,baseline:data.cv});text.value=data.cv;
      section.querySelector('.job-cv-fields').classList.remove('hidden');
      message((data.saved?'Loaded saved job CV.':'Starting from a copy of your base CV. Save it when ready.')+(data.base_changed?' Your base CV has changed; this saved copy is preserved.':'')+(!data.description_available?' No saved job description is available, so AI tailoring is disabled. You can still edit and save manually.':''));refresh();
    } catch(error) { if(current())message(error.message+' Close and reopen this section to retry.'); }
    finally {editor.loading=false;}
  });
  section.addEventListener('click',async event=>{
    const button=event.target.closest('[data-action]');if(!button||button.disabled||!editor.loaded)return;
    const action=button.dataset.action;
    editor.working=true;refresh();
    try {
      if(action==='discard'){clearProposal();return;}
      if(action==='apply'){
        if(!editor.proposal)return;
        text.value=editor.proposal.cv;editor.version++;editor.dirty=true;clearProposal();message('Proposal added to the editor. Review it, then save for this job.');return;
      }
      if(action==='reset'){
        if((editor.dirty||editor.proposal)&&!confirm('Replace the editor contents with your current base CV? Your saved job CV will stay unchanged until you save.'))return;
        button.disabled=true;
        const version=editor.version;
        const data=await api('/api/job-cv?'+new URLSearchParams({id,base:'1'}));
        if(!current()||editor.version!==version)return;
        text.value=data.cv;editor.base_fingerprint=data.base_fingerprint;editor.version++;editor.dirty=true;clearProposal();message('Current base CV copied into the editor. Save to replace this job’s copy.');return;
      }
      if(action==='generate'){
        editor.generating=true;clearProposal();refresh();message('Preparing a proposal. This may take a few minutes…');
        const version=editor.version;
        const data=await api('/api/job-cv/generate',{id,cv:text.value,prompt:promptBox.value});
        if(!current())return;
        if(editor.version!==version){message('Your edits changed while AI was working. The old proposal was discarded; generate again when ready.');return;}
        editor.proposal=data;
        section.querySelector('.job-cv-preview').innerHTML=markdown(data.cv);
        section.querySelector('.job-cv-notes').textContent=(data.notes||[]).join('\n')+(data.agent?.name?'\nPrepared by '+data.agent.name:'');
        section.querySelector('.job-cv-proposal').classList.remove('hidden');message('Proposal ready. Review it below; your editor and saved CV have not changed.');return;
      }
      if(action==='save'){
        editor.saving=true;refresh();const snapshot=text.value;
        const data=await api('/api/job-cv/save',{id,cv:snapshot,revision:editor.revision,base_fingerprint:editor.base_fingerprint});
        if(!current())return;
        editor.revision=data.revision;editor.baseline=snapshot;editor.dirty=text.value!==snapshot;
        message(editor.dirty?'Saved. You have additional unsaved edits.':'Saved for this job. Your base CV is unchanged.');
        $('#generate-cv-pdf')?.classList.remove('hidden');return;
      }
      if(action==='download'){
        button.disabled=true;
        const response=await fetch('/api/job-cv/download',{method:'POST',headers:{'Content-Type':'application/json','X-Jobpipe':'1'},body:JSON.stringify({id,cv:text.value})});
        if(!response.ok){const data=await response.json();throw new Error(data.error||'PDF generation failed');}
        const url=URL.createObjectURL(await response.blob());const link=document.createElement('a');link.href=url;link.download='job-cv.pdf';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
        if(current())message('PDF generated from the editor contents. Downloading does not save changes.');
      }
    } catch(error) {if(current())message(error.message);}
    finally {editor.working=false;editor.generating=false;editor.saving=false;if(current())refresh();}
  });
}
