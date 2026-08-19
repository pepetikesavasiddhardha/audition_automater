const form = document.querySelector('#screening-form');
const input = document.querySelector('#video-input');
const dropZone = document.querySelector('#drop-zone');
const videoList = document.querySelector('#video-list');
const count = document.querySelector('#video-count');
const results = document.querySelector('#rankings');
const list = document.querySelector('#candidate-list');
const detail = document.querySelector('#detail-panel');
const shortlistCount = document.querySelector('#shortlist-count');
const referenceVideo = document.querySelector('#reference-video');
const referenceFileName = document.querySelector('#reference-file-name');
const apiMessage = document.querySelector('#api-message');
const loadShortlist = document.querySelector('#load-shortlist');
let videos = [];
const tones = ['#ffd3b7', '#cde8dd', '#d9d2ff', '#ffe49b', '#bde4f1'];

function fileSize(bytes) { return bytes ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : 'Demo tape'; }
function renderVideos() {
  videoList.innerHTML = '';
  videos.forEach((file, index) => {
    const node = document.querySelector('#video-template').content.cloneNode(true);
    node.querySelector('strong').textContent = file.name;
    node.querySelector('small').textContent = fileSize(file.size);
    node.querySelector('.remove-video').onclick = () => { videos.splice(index, 1); renderVideos(); };
    videoList.append(node);
  });
  count.textContent = `${videos.length} video${videos.length === 1 ? '' : 's'}`;
}
function addFiles(files) { videos = [...videos, ...[...files].filter(file => file.type.startsWith('video/'))]; renderVideos(); }
input.addEventListener('change', event => addFiles(event.target.files));
referenceVideo.addEventListener('change', event => {
  const [file] = event.target.files;
  referenceFileName.textContent = file ? `Reference selected: ${file.name}` : 'No reference video selected';
});
['dragenter','dragover'].forEach(type => dropZone.addEventListener(type, event => { event.preventDefault(); dropZone.classList.add('dragover'); }));
['dragleave','drop'].forEach(type => dropZone.addEventListener(type, event => { event.preventDefault(); dropZone.classList.remove('dragover'); }));
dropZone.addEventListener('drop', event => addFiles(event.dataTransfer.files));

function escapeHtml(value) { return String(value).replace(/[&<>'"]/g, character => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', "'":'&#039;', '"':'&quot;' })[character]); }
function initials(name) { return name.split(/\s+/).map(word => word[0]).join('').slice(0, 2).toUpperCase(); }
function prepareCandidates(candidates) {
  return candidates.map((candidate, index) => ({
    ...candidate,
    initials: initials(candidate.name),
    tone: tones[index % tones.length],
    summary: String(candidate.evaluation || 'No written evaluation was returned for this candidate.'),
    evidence: String(candidate.evaluation || 'No written evaluation was returned for this candidate.').split(/(?<=[.!?])\s+/).slice(0, 2).map((text, evidenceIndex) => [evidenceIndex ? '01:00' : '00:20', text])
  }));
}
function renderDetail(candidate) {
  detail.innerHTML = `<div class="detail-top"><div class="detail-name"><div class="candidate-avatar" style="background:${candidate.tone}">${escapeHtml(candidate.initials)}</div><div><h3>${escapeHtml(candidate.name)}</h3><p>Audition ${escapeHtml(document.querySelector('#audition-id').value || '—')} · ${escapeHtml(document.querySelector('#role').value || '—')}</p></div></div><span class="match-badge">${escapeHtml(candidate.label)}</span></div><div class="score-grid">${candidate.metrics.map(([name, score]) => `<div class="metric"><b>${escapeHtml(score)}</b><span>${escapeHtml(name)}</span></div>`).join('')}</div><div class="evaluation-block"><h4>Evaluation</h4><p>${escapeHtml(candidate.summary)}</p></div><div class="evidence-block"><h4>Moments that matter</h4>${candidate.evidence.map(([time, text]) => `<div class="evidence"><span class="time">${escapeHtml(time)}</span><p>${escapeHtml(text)}</p></div>`).join('')}</div>`;
}
function renderCandidates(candidates) {
  const preparedCandidates = prepareCandidates(Array.isArray(candidates) ? candidates.slice(0, 5) : []);
  list.innerHTML = '';
  shortlistCount.textContent = preparedCandidates.length ? `Top ${preparedCandidates.length} by overall match` : 'Overall match';
  if (!preparedCandidates.length) {
    list.innerHTML = '<p class="fine-print">No saved evaluations were found for this audition.</p>';
    detail.innerHTML = '<div class="evaluation-block"><h4>No shortlist yet</h4><p>Upload one or more valid actor videos to create the first evaluation.</p></div>';
    return;
  }
  preparedCandidates.forEach((candidate, index) => {
    const button = document.createElement('button');
    button.className = `candidate ${index === 0 ? 'active' : ''}`;
    button.innerHTML = `<span class="rank">${String(index + 1).padStart(2, '0')}</span><span class="candidate-avatar" style="background:${candidate.tone}">${escapeHtml(candidate.initials)}</span><span><strong>${escapeHtml(candidate.name)}</strong><small>${escapeHtml(candidate.label)}</small></span><span class="candidate-score">${escapeHtml(candidate.score)}</span>`;
    button.onclick = () => { document.querySelectorAll('.candidate').forEach(item => item.classList.remove('active')); button.classList.add('active'); renderDetail(candidate); };
    list.append(button);
  });
  renderDetail(preparedCandidates[0]);
}
async function fetchSavedShortlist() {
  const auditionId = document.querySelector('#audition-id').value.trim();
  const auditionName = document.querySelector('#audition').value.trim();
  if (!auditionId || !auditionName) throw new Error('Enter both the audition name and audition ID to load its shortlist.');
  const query = new URLSearchParams({ audition_name: auditionName });
  const response = await fetch(`/api/auditions/${encodeURIComponent(auditionId)}/rankings?${query}`);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || 'Saved shortlist could not be loaded.');
  return data;
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (!videos.length) { alert('Add at least one video before screening.'); return; }
  form.classList.add('loading');
  document.querySelector('#screen-button-label').textContent = 'Analyzing performances…';
  try {
    const payload = new FormData();
    payload.append('studio_name', document.querySelector('#studio').value);
    payload.append('audition_name', document.querySelector('#audition').value);
    payload.append('audition_id', document.querySelector('#audition-id').value);
    payload.append('role_name', document.querySelector('#role').value);
    payload.append('casting_instructions', document.querySelector('#notes').value);
    videos.forEach(video => payload.append('videos', video));
    if (referenceVideo.files[0]) payload.append('reference_video', referenceVideo.files[0]);
    const response = await fetch('/api/screen', { method: 'POST', body: payload });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'Screening could not be completed.');
    // Reload from ClickHouse after saving so this includes every candidate ever
    // screened for the same audition name and ID, not just this upload batch.
    const shortlistData = await fetchSavedShortlist();
    showResults(shortlistData, 'screened');
    apiMessage.textContent = `${data.created.evaluations} new evaluation(s) saved. ${data.skipped_duplicates.evaluations} duplicate(s) skipped.`;
  } catch (error) {
    apiMessage.textContent = error.message;
  } finally {
    form.classList.remove('loading');
    document.querySelector('#screen-button-label').textContent = 'Screen auditions';
  }
});
function showResults(data, context) {
  const shortlist = Array.isArray(data.shortlist) ? data.shortlist : data.candidates;
  const totalCandidates = Number.isFinite(data.count) ? data.count : (Array.isArray(data.candidates) ? data.candidates.length : 0);
  results.classList.remove('hidden');
  document.querySelector('#results-subtitle').textContent = context === 'saved'
    ? `${totalCandidates} stored candidate${totalCandidates === 1 ? '' : 's'} loaded from ClickHouse.`
    : `${totalCandidates} candidate${totalCandidates === 1 ? '' : 's'} compared against your brief. Showing the top ${Math.min(totalCandidates, 5)}.`;
  renderCandidates(shortlist);
  results.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
loadShortlist.addEventListener('click', async () => {
  apiMessage.textContent = 'Loading saved shortlist…';
  try {
    const data = await fetchSavedShortlist();
    showResults(data, 'saved');
    apiMessage.textContent = '';
  } catch (error) {
    apiMessage.textContent = error.message;
  }
});
fetch('/api/health').then(response => {
  if (!response.ok) throw new Error();
  apiMessage.textContent = 'Backend connected.';
}).catch(() => { apiMessage.textContent = 'Backend unavailable. Start the FastAPI server to screen auditions.'; });
document.querySelector('#new-screening').onclick = () => { results.classList.add('hidden'); window.scrollTo({top: 0, behavior: 'smooth'}); };
