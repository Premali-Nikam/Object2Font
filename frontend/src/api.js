// API client for Object2Font FastAPI backend

async function request(url, options = {}) {
  const res = await fetch(url, {
    ...options,
    headers: options.body instanceof FormData
      ? options.headers
      : { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      msg = data.detail || data.message || msg;
    } catch {
      const txt = await res.text();
      if (txt) msg = txt.slice(0, 220);
    }
    throw new Error(msg);
  }
  const ctype = res.headers.get('content-type') || '';
  if (ctype.includes('application/json')) return res.json();
  return res.text();
}

export const api = {
  health: () => request('/api/health'),
  getSettings: () => request('/api/settings'),
  saveSettings: (payload) => request('/api/settings', { method: 'POST', body: JSON.stringify(payload) }),
  listSamples: () => request('/api/samples'),
  listProjects: () => request('/api/projects'),
  createProject: (payload) => request('/api/projects', { method: 'POST', body: JSON.stringify(payload) }),
  getProject: (id) => request(`/api/projects/${id}`),
  updateProject: (id, payload) => request(`/api/projects/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteProject: (id) => request(`/api/projects/${id}`, { method: 'DELETE' }),

  uploadReference: (projectId, file, charLabel, removeBg = true, bgTolerance = 38) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('char_label', charLabel || 'A');
    fd.append('remove_bg', String(removeBg));
    fd.append('bg_tolerance', String(bgTolerance));
    return request(`/api/projects/${projectId}/references`, { method: 'POST', body: fd });
  },
  addSampleReference: (projectId, sampleId, charLabel = 'A') =>
    request(`/api/projects/${projectId}/references/from-sample`, {
      method: 'POST',
      body: JSON.stringify({ sample_id: sampleId, char_label: charLabel }),
    }),
  updateReference: (projectId, refId, payload) =>
    request(`/api/projects/${projectId}/references/${refId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteReference: (projectId, refId) =>
    request(`/api/projects/${projectId}/references/${refId}`, { method: 'DELETE' }),

  analyze: (projectId) => request(`/api/projects/${projectId}/analyze`, { method: 'POST' }),

  generate: (projectId, payload) =>
    request(`/api/projects/${projectId}/generate`, { method: 'POST', body: JSON.stringify(payload) }),
  regenerateGlyph: (projectId, char, mode) =>
    request(`/api/projects/${projectId}/glyphs/regenerate`, {
      method: 'POST',
      body: JSON.stringify({ char, mode }),
    }),
  uploadGlyph: (projectId, char, file, removeBg = true) => {
    const fd = new FormData();
    fd.append('char', char);
    fd.append('remove_bg', String(removeBg));
    fd.append('file', file);
    return request(`/api/projects/${projectId}/glyphs/upload`, { method: 'POST', body: fd });
  },
  updateGlyph: (projectId, payload) =>
    request(`/api/projects/${projectId}/glyphs`, { method: 'PATCH', body: JSON.stringify(payload) }),

  buildFont: (projectId) => request(`/api/projects/${projectId}/build-font`, { method: 'POST' }),
  exportUrl: (projectId, kind) => `/api/projects/${projectId}/export/${kind}`,
};
