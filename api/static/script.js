async function search() {
  const token = document.getElementById('token').value.trim();
  const docId = document.getElementById('docId').value.trim();
  const query = document.getElementById('query').value.trim();
  const tParagraph = document.getElementById('tParagraph').checked;
  const tTable = document.getElementById('tTable').checked;
  const tImage = document.getElementById('tImage').checked;
  const pStart = document.getElementById('pStart').value;
  const pEnd = document.getElementById('pEnd').value;

  const types = [];
  if (tParagraph) types.push('paragraph');
  if (tTable) types.push('table');
  if (tImage) types.push('image');

  const body = {
    query,
    filters: {
      types,
      page_range: (pStart && pEnd) ? [parseInt(pStart), parseInt(pEnd)] : null
    },
    top_k: 20,
    include_snippets: true
  };

  const status = document.getElementById('status');
  status.textContent = 'Searching...';

  const res = await fetch(`/v1/docs/${encodeURIComponent(docId)}/search`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': `Bearer ${token}`
    },
    body: JSON.stringify(body)
  });

  const resultsDiv = document.getElementById('results');
  resultsDiv.innerHTML = '';
  if (!res.ok) {
    const txt = await res.text();
    status.textContent = `Error ${res.status}: ${txt}`;
    return;
  }
  const data = await res.json();
  status.textContent = `Found ${data.hits.length} hits`;

  for (const h of data.hits) {
    const el = document.createElement('div');
    el.className = 'hit';
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `type=${h.type}  page=${h.page_no}  score=${h.score}  (sem=${h.reason.semantic}, lex=${h.reason.lexical})`;
    const snip = document.createElement('div');
    snip.className = 'snippet';
    snip.textContent = h.snippet ? h.snippet.text : '';
    const box = document.createElement('div');
    if (h.bbox) {
      box.className = 'bbox';
      box.textContent = `bbox: x1=${h.bbox.x1}, y1=${h.bbox.y1}, x2=${h.bbox.x2}, y2=${h.bbox.y2}`;
      box.style.opacity = 0.8;
      box.style.fontSize = '12px';
      box.style.marginTop = '6px';
    }
    el.appendChild(meta);
    el.appendChild(snip);
    if (h.bbox) el.appendChild(box);
    resultsDiv.appendChild(el);
  }
}

document.getElementById('btnSearch').addEventListener('click', () => {
  search().catch(err => {
    const status = document.getElementById('status');
    status.textContent = 'Error: ' + err.message;
  });
});
