import { api } from './api.js';
import { icons } from './icons.js';

const CHARSETS = {
  uppercase: Array.from('ABCDEFGHIJKLMNOPQRSTUVWXYZ'),
  lowercase: Array.from('abcdefghijklmnopqrstuvwxyz'),
  numbers: Array.from('0123456789'),
  punctuation: Array.from('!?.,:;-+*/&@#()'),
};
const ALL_CHARS = [
  ...CHARSETS.uppercase,
  ...CHARSETS.lowercase,
  ...CHARSETS.numbers,
  ...CHARSETS.punctuation,
];

const state = {
  page: 'dashboard',
  settings: {
    has_gemini_key: false,
    gemini_key_masked: '',
    gemini_model: 'gemini-2.5-flash-image',
    has_hf_token: false,
    hf_token_masked: '',
    hf_model: 'black-forest-labs/FLUX.1-schnell',
    has_pollinations_key: false,
    pollinations_key_masked: '',
    pollinations_model: 'flux',
    has_rembg: false,
    has_potrace: false,
  },
  samples: [],
  projects: [],
  activeProject: null,
  busy: false,
  busyLabel: '',

  // Upload options
  uploadChar: 'A',
  uploadRemoveBg: true,
  uploadTolerance: 38,

  // Generator view options
  genCharset: 'core',
  genFilter: 'all',
  genViewMode: 'image', // image | vector
  genEngine: 'local',   // local | ai

  // Editor
  editChar: 'A',

  // Preview
  previewText: 'OBJECT 2 FONT\n12345',
  previewMode: 'both', // image | vector | both
  previewSize: 72,
  previewTracking: 2,
  previewWordGap: 26,
  previewBg: 'dark',
  loadedFontFamily: null,
  loadedFontKey: '',

  // Modals
  showNewModal: false,
  showSettingsModal: false,
  toasts: [],
};

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function toast(message, type = 'info') {
  const id = Date.now() + Math.random();
  state.toasts.push({ id, message, type });
  renderToasts();
  setTimeout(() => {
    state.toasts = state.toasts.filter((t) => t.id !== id);
    renderToasts();
  }, 4200);
}

function renderToasts() {
  let host = document.getElementById('toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'toast-host';
    host.className = 'toast-stack';
    document.body.appendChild(host);
  }
  host.innerHTML = state.toasts
    .map((t) => `<div class="toast ${esc(t.type)}">${t.type === 'success' ? icons.check : t.type === 'error' ? icons.x : icons.spark}<span>${esc(t.message)}</span></div>`)
    .join('');
}

async function setBusy(busy, label = '') {
  state.busy = busy;
  state.busyLabel = label;
  render();
}

function glyphMap(project = state.activeProject) {
  const map = new Map();
  for (const g of project?.glyphs || []) map.set(g.char, g);
  return map;
}

async function ensureLiveFontLoaded(project = state.activeProject) {
  if (!project || !project.font_urls?.ttf || !project.font_version) {
    state.loadedFontFamily = null;
    state.loadedFontKey = '';
    return;
  }
  const key = `${project.id}_v${project.font_version}`;
  if (state.loadedFontKey === key) return;
  try {
    const family = `O2F_${project.id.replace(/[^A-Za-z0-9]/g, '')}_v${project.font_version}`;
    const ff = new FontFace(family, `url(${project.font_urls.ttf})`);
    await ff.load();
    document.fonts.add(ff);
    state.loadedFontFamily = family;
    state.loadedFontKey = key;
    if (state.page === 'preview') render();
  } catch (err) {
    console.warn('Could not load compiled TTF preview:', err);
  }
}

async function boot() {
  try {
    const [settings, samples, projects] = await Promise.all([
      api.getSettings(),
      api.listSamples(),
      api.listProjects(),
    ]);
    state.settings = settings;
    state.samples = samples;
    state.projects = projects;
    if (projects.length > 0 && !state.activeProject) {
      state.activeProject = await api.getProject(projects[0].id);
      state.genEngine = state.activeProject.generation_mode || 'local';
      await ensureLiveFontLoaded(state.activeProject);
    }
  } catch (err) {
    toast(`Backend connection failed: ${err.message}`, 'error');
  }
  render();
}

async function refreshProjects() {
  state.projects = await api.listProjects();
}

async function selectProject(id, goToPage = null) {
  try {
    state.activeProject = await api.getProject(id);
    state.genEngine = state.activeProject.generation_mode || 'local';
    await ensureLiveFontLoaded(state.activeProject);
    if (goToPage) state.page = goToPage;
    render();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function quickStartFromSample(sample) {
  try {
    await setBusy(true, `Creating "${sample.name}" workspace...`);
    const prj = await api.createProject({
      name: `${sample.name} Type`,
      description: sample.description,
      output_mode: 'both',
      generation_mode: 'local',
      sample_id: sample.id,
    });
    state.activeProject = prj;
    await refreshProjects();
    state.page = 'upload';
    toast(`Loaded ${sample.name} sample & analyzed its style!`, 'success');
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    await setBusy(false);
  }
}

// ─── Layout Helpers ───────────────────────────────────────────────────────────

function renderSidebar() {
  const p = state.activeProject;
  const primaryRef = p?.references?.[0];
  const hasProject = Boolean(p);
  const readyCount = p?.glyphs?.filter((g) => g.status === 'ready').length || 0;

  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: icons.home, step: '01', always: true },
    { id: 'upload', label: 'Upload & Style', icon: icons.upload, step: '02' },
    { id: 'generate', label: 'Generator', icon: icons.spark, step: '03' },
    { id: 'editor', label: 'Letter Editor', icon: icons.edit, step: '04' },
    { id: 'preview', label: 'Font Preview', icon: icons.type, step: '05' },
    { id: 'export', label: 'Export & Fonts', icon: icons.download, step: '06' },
  ];

  return `
    <aside class="sidebar">
      <div class="brand" data-nav="dashboard">
        <div class="brand-mark">O2</div>
        <div>
          <div class="brand-title">Object2Font</div>
          <div class="brand-sub">AI Typography Studio</div>
        </div>
      </div>

      ${hasProject ? `
        <div class="active-project-pill">
          <div class="active-project-thumb checker">
            ${primaryRef ? `<img src="${esc(primaryRef.image_url)}" alt="${esc(primaryRef.char_label)}" />` : `<span style="color:var(--text-dim);font-weight:700">A</span>`}
          </div>
          <div class="active-project-meta">
            <div class="active-project-label">Active Project</div>
            <div class="active-project-name" title="${esc(p.name)}">${esc(p.name)}</div>
          </div>
        </div>
      ` : ''}

      <nav class="nav-list">
        ${navItems.map((item) => `
          <button class="nav-item ${state.page === item.id ? 'active' : ''}" data-nav="${item.id}" ${!item.always && !hasProject ? 'disabled' : ''}>
            ${item.icon}
            <span>${esc(item.label)}</span>
            <span class="nav-step">${item.id === 'generate' && readyCount ? readyCount : item.step}</span>
          </button>
        `).join('')}
      </nav>

      <div class="sidebar-footer">
        <div class="engine-status">
          <span class="status-dot ${state.settings.has_gemini_key ? 'ai' : ''}"></span>
          <span>${state.settings.has_gemini_key ? 'Gemini AI + Local Ready' : 'Local Texture Engine'}</span>
        </div>
        <button class="btn btn-sm" id="btn-open-settings" style="width:100%">
          ${icons.settings}
          <span>AI & Engine Settings</span>
        </button>
      </div>
    </aside>
  `;
}

// ─── Page 1: Dashboard ────────────────────────────────────────────────────────

function renderDashboard() {
  return `
    <div class="hero">
      <div>
        <div class="eyebrow">${icons.spark} Object Lettering → Digital Typeface</div>
        <h1>Turn any <span class="gradient-text">physical object</span> into a complete font.</h1>
        <p>
          Upload one sample letter made of flowers, leaves, wood, candy, or everyday objects.
          Object2Font extracts its material style, generates A–Z, a–z, and 0–9, keeps photographic
          image typography, and compiles installable <strong>.TTF</strong> &amp; <strong>.OTF</strong> fonts.
        </p>
        <div class="topbar-actions">
          <button class="btn btn-primary" id="btn-new-project">${icons.plus} New Font Project</button>
          ${state.activeProject ? `<button class="btn" data-nav="upload">Continue "${esc(state.activeProject.name)}" ${icons.arrowRight}</button>` : ''}
        </div>
      </div>
      <div class="hero-showcase">
        ${state.samples.map((s) => `
          <button class="hero-tile checker" data-quick-sample="${esc(s.id)}" title="Start instantly with ${esc(s.name)}">
            <img src="${esc(s.image_url)}" alt="${esc(s.name)}" />
            <span>${esc(s.name.split(' ')[0])}</span>
          </button>
        `).join('')}
      </div>
    </div>

    <div class="topbar" style="margin-bottom:14px">
      <div>
        <h2 style="margin:0;font-size:20px;font-family:var(--font-display)">Recent Typeface Projects</h2>
        <p class="page-desc" style="font-size:13.5px;margin-top:3px">Pick up where you left off or launch a fresh object-letter experiment.</p>
      </div>
      <span class="badge badge-violet">${state.projects.length} Project${state.projects.length === 1 ? '' : 's'}</span>
    </div>

    ${state.projects.length === 0 ? `
      <div class="card empty-state">
        <p>No projects yet. Click <strong>New Font Project</strong> or pick a starter sample above.</p>
      </div>
    ` : `
      <div class="grid-3">
        ${state.projects.map((p) => {
          const ready = p.glyph_counts?.ready || 0;
          const pct = Math.min(100, Math.round((ready / 36) * 100));
          const isActive = state.activeProject?.id === p.id;
          return `
            <div class="card project-card" data-open-project="${esc(p.id)}" style="${isActive ? 'border-color:rgba(139,92,246,0.5)' : ''}">
              <div class="project-preview checker">
                ${p.preview_url ? `<img src="${esc(p.preview_url)}" alt="${esc(p.name)}" />` : `<div style="font-size:46px;font-weight:800;color:rgba(255,255,255,0.12);font-family:var(--font-display)">Aa</div>`}
              </div>
              <div>
                <div class="project-meta-row">
                  <strong style="font-size:16px">${esc(p.name)}</strong>
                  <button class="icon-chip" data-delete-project="${esc(p.id)}" title="Delete project" style="opacity:1">${icons.trash}</button>
                </div>
                <div style="font-size:12.5px;color:var(--text-muted);margin-top:4px">${esc(p.material_label || 'Awaiting sample analysis')}</div>
              </div>
              <div>
                <div class="project-meta-row" style="font-size:11.5px;color:var(--text-dim);margin-bottom:6px">
                  <span>${ready} characters generated</span>
                  <span>${p.font_version > 0 ? `v1.${p.font_version}` : 'No font yet'}</span>
                </div>
                <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
              </div>
              <div class="project-meta-row">
                <span class="badge ${p.output_mode === 'both' ? 'badge-violet' : 'badge-mint'}">${esc(p.output_mode === 'both' ? 'Image + Vector' : p.output_mode)}</span>
                <span class="badge">${p.references_count || 0} ref${p.references_count === 1 ? '' : 's'}</span>
              </div>
            </div>
          `;
        }).join('')}
      </div>
    `}
  `;
}

// ─── Page 2: Upload & Style Analysis ──────────────────────────────────────────

function renderUploadPage() {
  const p = state.activeProject;
  const refs = p.references || [];
  const style = p.style || {};
  const palette = style.palette || [];
  const metrics = style.metrics || {};

  const metricDefs = [
    { key: 'texture_roughness', label: 'Texture Detail' },
    { key: 'organic_irregularity', label: 'Organic Edge Irregularity' },
    { key: 'edge_density', label: 'Edge Complexity', scale: 2.2 },
    { key: 'saturation', label: 'Color Saturation' },
    { key: 'brightness', label: 'Brightness' },
    { key: 'stroke_weight', label: 'Stroke Weight', scale: 2.6 },
  ];

  return `
    <div class="topbar">
      <div>
        <h1 class="page-title">Upload &amp; <span class="gradient-text">Style Analysis</span></h1>
        <p class="page-desc">Upload one sample letter (or add A, B, O, S references for stronger style consistency). Object2Font removes the background, crops the letter, and extracts its material DNA.</p>
      </div>
      <div class="topbar-actions">
        <button class="btn" id="btn-reanalyze" ${refs.length ? '' : 'disabled'}>${icons.refresh} Re-analyze Style</button>
        <button class="btn btn-primary" data-nav="generate" ${refs.length ? '' : 'disabled'}>Next: Generate Alphabet ${icons.arrowRight}</button>
      </div>
    </div>

    <div class="split-layout">
      <div style="display:flex;flex-direction:column;gap:18px">
        <div class="card">
          <h3 class="card-title">${icons.upload} Add Reference Letter(s)</h3>
          <p class="card-sub">PNG, JPG, or WebP on a clean/solid background works best for automatic cutout.</p>

          <div class="grid-3" style="margin-bottom:14px">
            <div class="field" style="margin:0">
              <label>Letter Label</label>
              <input class="input" id="upload-char" maxlength="1" value="${esc(state.uploadChar)}" placeholder="A" />
            </div>
            <div class="field" style="margin:0">
              <label>BG Tolerance <span class="val-badge">${state.uploadTolerance}</span></label>
              <input type="range" id="upload-tol" min="10" max="90" value="${state.uploadTolerance}" />
            </div>
            <div class="field" style="margin:0;justify-content:center">
              <label style="justify-content:flex-start;gap:8px;cursor:pointer;margin-top:14px">
                <input type="checkbox" id="upload-rmbg" ${state.uploadRemoveBg ? 'checked' : ''} />
                <span>Auto-remove background</span>
              </label>
            </div>
          </div>

          <div class="dropzone" id="dropzone">
            <div class="dropzone-icon">${icons.upload}</div>
            <div style="font-weight:700;font-size:15px">Drop your object letter image here</div>
            <div style="color:var(--text-muted);font-size:13px;margin-top:4px">or click to browse from your computer</div>
            <input type="file" id="file-input" accept="image/*" style="display:none" />
          </div>

          <div style="margin-top:14px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span style="font-size:12px;color:var(--text-dim)">Or try a built-in sample:</span>
            ${state.samples.map((s) => `
              <button class="btn btn-sm" data-add-sample="${esc(s.id)}">+ ${esc(s.name)}</button>
            `).join('')}
          </div>
        </div>

        <div class="card">
          <div class="project-meta-row">
            <h3 class="card-title" style="margin:0">Reference Set (${refs.length})</h3>
            <span class="badge badge-violet">Tip: 1–4 refs (A, B, O, S)</span>
          </div>
          ${refs.length === 0 ? `
            <div class="empty-state" style="padding:28px 10px">No reference letters uploaded yet.</div>
          ` : `
            <div class="ref-grid">
              ${refs.map((r) => `
                <div class="ref-card ${r.is_primary ? 'primary' : ''}">
                  <div class="ref-img-box checker">
                    <img src="${esc(r.image_url)}" alt="${esc(r.char_label)}" />
                    ${r.is_primary ? `<span class="badge badge-amber" style="position:absolute;top:8px;left:8px">${icons.star} Primary</span>` : ''}
                  </div>
                  <div class="ref-body">
                    <div class="project-meta-row">
                      <strong style="font-family:var(--font-mono)">Letter "${esc(r.char_label)}"</strong>
                      <div style="display:flex;gap:4px">
                        ${!r.is_primary ? `<button class="icon-chip" data-primary-ref="${esc(r.id)}" title="Set as primary">${icons.star}</button>` : ''}
                        <button class="icon-chip" data-delete-ref="${esc(r.id)}" title="Remove">${icons.trash}</button>
                      </div>
                    </div>
                    <label style="font-size:11px;color:var(--text-muted);display:flex;justify-content:space-between">
                      <span>BG Tol</span><span class="val-badge">${r.bg_tolerance}</span>
                    </label>
                    <input type="range" min="10" max="90" value="${r.bg_tolerance}" data-ref-tol="${esc(r.id)}" />
                  </div>
                </div>
              `).join('')}
            </div>
          `}
        </div>
      </div>

      <div class="card card-lg">
        <h3 class="card-title">${icons.spark} Visual Style Profile</h3>
        <p class="card-sub">Automatically computed from your isolated object letter(s) using OpenCV &amp; K-means color analysis.</p>

        ${!palette.length ? `
          <div class="empty-state" style="padding:36px 10px">Upload a sample letter to extract its palette, material, and AI prompt.</div>
        ` : `
          <div style="margin-bottom:14px">
            <div style="font-size:11.5px;color:var(--text-dim);text-transform:uppercase;letter-spacing:0.08em">Detected Material</div>
            <div style="font-size:20px;font-weight:700;font-family:var(--font-display);margin-top:4px">${esc(style.material_label || 'Custom Material')}</div>
            <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">
              ${(style.style_tags || []).map((tag) => `<span class="badge badge-violet">${esc(tag)}</span>`).join('')}
            </div>
          </div>

          <div style="font-size:11.5px;color:var(--text-dim);text-transform:uppercase;letter-spacing:0.08em">Dominant Palette</div>
          <div class="palette-row">
            ${palette.map((sw) => `
              <div class="swatch">
                <div class="swatch-color" style="background:${esc(sw.hex)}"></div>
                <div class="swatch-info">${esc(sw.hex)}</div>
              </div>
            `).join('')}
          </div>

          <div style="margin:16px 0">
            ${metricDefs.map((m) => {
              const raw = Number(metrics[m.key] ?? 0);
              const pct = Math.max(4, Math.min(100, Math.round(raw * (m.scale || 1) * 100)));
              return `
                <div class="metric-row">
                  <div class="metric-label"><span>${esc(m.label)}</span><span class="val-badge">${pct}%</span></div>
                  <div class="metric-bar"><div class="metric-fill" style="width:${pct}%"></div></div>
                </div>
              `;
            }).join('')}
          </div>

          <div class="field" style="margin-bottom:0">
            <label>Synthesized AI Style Prompt <button class="btn btn-sm btn-ghost" id="btn-copy-prompt">${icons.copy} Copy</button></label>
            <textarea class="textarea" readonly>${esc(style.prompt || '')}</textarea>
          </div>
        `}
      </div>
    </div>
  `;
}

// ─── Page 3: Character Generator ──────────────────────────────────────────────

function renderGeneratePage() {
  const p = state.activeProject;
  const gMap = glyphMap(p);
  const s = p.settings || {};
  const refsCount = p.references?.length || 0;

  let displayChars = ALL_CHARS;
  if (state.genFilter === 'uppercase') displayChars = CHARSETS.uppercase;
  else if (state.genFilter === 'lowercase') displayChars = CHARSETS.lowercase;
  else if (state.genFilter === 'numbers') displayChars = CHARSETS.numbers;
  else if (state.genFilter === 'punctuation') displayChars = CHARSETS.punctuation;

  const readyCount = (p.glyphs || []).filter((g) => g.status === 'ready').length;

  return `
    <div class="topbar">
      <div>
        <h1 class="page-title">Character <span class="gradient-text">Generator</span></h1>
        <p class="page-desc">Generate a style-consistent alphabet using your extracted object textures locally (zero API key required) or via the Gemini AI Image Generation API.</p>
      </div>
      <div class="topbar-actions">
        <span class="badge badge-mint">${readyCount} / ${ALL_CHARS.length} ready</span>
        <button class="btn btn-primary" data-nav="preview" ${readyCount ? '' : 'disabled'}>Preview Font ${icons.arrowRight}</button>
      </div>
    </div>

    <div class="card" style="margin-bottom:18px">
      <div class="grid-4" style="align-items:end">
        <div class="field" style="margin:0">
          <label>Generation Engine</label>
          <select class="select" id="gen-engine">
            <option value="local" ${state.genEngine === 'local' ? 'selected' : ''}>Local Engine (Free, Exact Match)</option>
            <option value="pollinations" ${state.genEngine === 'pollinations' ? 'selected' : ''}>Pollinations.ai (Free Cloud AI — No Key)</option>
            <option value="huggingface" ${state.genEngine === 'huggingface' ? 'selected' : ''}>Hugging Face FLUX ${state.settings.has_hf_token ? '(Token Ready)' : '(Free Token)'}</option>
            <option value="ai" ${state.genEngine === 'ai' ? 'selected' : ''}>Gemini AI API ${state.settings.has_gemini_key ? '(Key Ready)' : '(Paid Tier)'}</option>
          </select>
        </div>
        <div class="field" style="margin:0">
          <label>Character Set</label>
          <select class="select" id="gen-charset">
            <option value="core" ${state.genCharset === 'core' ? 'selected' : ''}>A–Z + 0–9 (36 glyphs)</option>
            <option value="uppercase" ${state.genCharset === 'uppercase' ? 'selected' : ''}>Uppercase A–Z (26)</option>
            <option value="lowercase" ${state.genCharset === 'lowercase' ? 'selected' : ''}>Lowercase a–z (26)</option>
            <option value="numbers" ${state.genCharset === 'numbers' ? 'selected' : ''}>Numbers 0–9 (10)</option>
            <option value="punctuation" ${state.genCharset === 'punctuation' ? 'selected' : ''}>Punctuation &amp; Symbols (15)</option>
            <option value="full" ${state.genCharset === 'full' ? 'selected' : ''}>Full Typeface (77 glyphs)</option>
          </select>
        </div>
        <div class="field" style="margin:0">
          <label>Organic Roughness <span class="val-badge">${Math.round((s.organic_roughness ?? 0.45) * 100)}%</span></label>
          <input type="range" id="param-rough" min="0" max="1" step="0.05" value="${s.organic_roughness ?? 0.45}" />
        </div>
        <button class="btn btn-primary" id="btn-generate" ${refsCount === 0 || state.busy ? 'disabled' : ''}>
          ${state.busy ? '<span class="spinner"></span>' : icons.spark}
          <span>${state.busy ? esc(state.busyLabel || 'Generating...') : 'Generate Set'}</span>
        </button>
      </div>

      <div class="grid-4" style="margin-top:16px;padding-top:14px;border-top:1px solid var(--border)">
        <div class="field" style="margin:0">
          <label>Material Transfer Mode</label>
          <select class="select" id="param-transfer">
            <option value="auto" ${(s.transfer_mode || 'auto') === 'auto' ? 'selected' : ''}>Auto Detect (Recommended)</option>
            <option value="matcap" ${s.transfer_mode === 'matcap' ? 'selected' : ''}>3D Glossy &amp; Gradient (Exact Match)</option>
            <option value="patch" ${s.transfer_mode === 'patch' ? 'selected' : ''}>Object Texture Patch (Floral/Leaf/Wood)</option>
          </select>
        </div>
        <div class="field" style="margin:0">
          <label>Texture / Band Scale <span class="val-badge">${Number(s.texture_scale ?? 1.0).toFixed(2)}x</span></label>
          <input type="range" id="param-texscale" min="0.6" max="1.7" step="0.05" value="${s.texture_scale ?? 1.0}" />
        </div>
        <div class="field" style="margin:0">
          <label>Highlight / Bevel <span class="val-badge">${Math.round((s.bevel_strength ?? 0.65) * 100)}%</span></label>
          <input type="range" id="param-bevel" min="0" max="1" step="0.05" value="${s.bevel_strength ?? 0.65}" />
        </div>
        <div class="field" style="margin:0">
          <label>Studio Drop Shadow <span class="val-badge">${Math.round((s.shadow_strength ?? 0.45) * 100)}%</span></label>
          <input type="range" id="param-shadow" min="0" max="1" step="0.05" value="${s.shadow_strength ?? 0.45}" />
        </div>
      </div>
    </div>

    <div class="project-meta-row" style="margin-bottom:14px;flex-wrap:wrap">
      <div class="segmented">
        ${['all', 'uppercase', 'lowercase', 'numbers', 'punctuation'].map((f) => `
          <button class="seg-btn ${state.genFilter === f ? 'active' : ''}" data-gen-filter="${f}">
            ${f === 'all' ? 'All' : f.charAt(0).toUpperCase() + f.slice(1)}
          </button>
        `).join('')}
      </div>

      <div class="segmented">
        <button class="seg-btn ${state.genViewMode === 'image' ? 'active' : ''}" data-gen-view="image">Image (PNG)</button>
        <button class="seg-btn ${state.genViewMode === 'vector' ? 'active' : ''}" data-gen-view="vector">Vector (SVG)</button>
      </div>
    </div>

    <div class="glyph-grid">
      ${displayChars.map((ch) => {
        const g = gMap.get(ch);
        const ready = g && g.status === 'ready';
        const isVector = state.genViewMode === 'vector';
        return `
          <div class="glyph-card ${ready && !g.approved ? 'rejected' : ''}" data-edit-char="${esc(ch)}">
            <div class="glyph-stage ${isVector ? 'checker-light' : 'checker'}">
              ${ready
                ? `<img src="${esc(isVector ? g.svg_url : g.image_url)}" alt="${esc(ch)}" loading="lazy" />`
                : `<div class="glyph-placeholder">${esc(ch)}</div>`
              }
              ${ready ? `
                <div class="glyph-actions">
                  <button class="icon-chip" data-regen-char="${esc(ch)}" title="Regenerate ${esc(ch)}">${icons.refresh}</button>
                  <button class="icon-chip" data-toggle-approve="${esc(ch)}" title="${g.approved ? 'Reject' : 'Approve'}">${g.approved ? icons.check : icons.x}</button>
                </div>
              ` : ''}
            </div>
            <div class="glyph-footer">
              <span class="glyph-char">${esc(ch)}</span>
              ${ready
                ? `<span class="badge ${g.approved ? 'badge-mint' : 'badge-magenta'}" style="font-size:10px;padding:2px 6px">${g.approved ? esc(g.source) : 'off'}</span>`
                : `<span style="font-size:10px;color:var(--text-dim)">pending</span>`
              }
            </div>
          </div>
        `;
      }).join('')}
    </div>
  `;
}

// ─── Page 4: Letter Editor ────────────────────────────────────────────────────

function renderEditorPage() {
  const p = state.activeProject;
  const gMap = glyphMap(p);
  let activeChar = state.editChar;
  if (!gMap.has(activeChar) && p.glyphs?.length) {
    activeChar = p.glyphs[0].char;
    state.editChar = activeChar;
  }
  const g = gMap.get(activeChar);
  const tf = g?.transform || {};

  return `
    <div class="topbar">
      <div>
        <h1 class="page-title">Character <span class="gradient-text">Editor</span></h1>
        <p class="page-desc">Refine scale, alignment, contrast, and vectorization threshold for any character. Changes rebuild the binary mask &amp; SVG outline instantly.</p>
      </div>
      <div class="topbar-actions">
        ${g ? `<button class="btn ${g.approved ? 'btn-success' : 'btn-danger'}" id="btn-ed-approve">${g.approved ? `${icons.check} Approved` : `${icons.x} Rejected`}</button>` : ''}
        <button class="btn" id="btn-ed-regen" ${p.references?.length ? '' : 'disabled'}>${icons.refresh} Regenerate "${esc(activeChar)}"</button>
        <button class="btn btn-primary" id="btn-ed-upload">${icons.upload} Replace Image</button>
        <input type="file" id="ed-file-input" accept="image/*" style="display:none" />
      </div>
    </div>

    <div class="glyph-strip">
      ${ALL_CHARS.map((ch) => {
        const has = gMap.has(ch);
        return `<button class="strip-btn ${ch === activeChar ? 'active' : ''} ${has ? '' : 'missing'}" data-strip-char="${esc(ch)}">${esc(ch)}</button>`;
      }).join('')}
    </div>

    ${!g ? `
      <div class="card empty-state">
        <p>Character <strong>"${esc(activeChar)}"</strong> hasn't been generated yet.</p>
        <button class="btn btn-primary" id="btn-ed-regen-empty">${icons.spark} Generate "${esc(activeChar)}" Now</button>
      </div>
    ` : `
      <div class="split-layout">
        <div class="editor-canvases">
          <div class="editor-canvas-card">
            <div class="editor-canvas-head"><span>Image Typography</span><span class="badge">PNG</span></div>
            <div class="editor-canvas-stage checker"><img src="${esc(g.image_url)}" alt="${esc(activeChar)}" /></div>
          </div>
          <div class="editor-canvas-card">
            <div class="editor-canvas-head"><span>Binary Mask</span><span class="badge">Threshold</span></div>
            <div class="editor-canvas-stage" style="background:#08080e"><img src="${esc(g.mask_url)}" alt="mask" /></div>
          </div>
          <div class="editor-canvas-card">
            <div class="editor-canvas-head"><span>Vector Glyph</span><span class="badge badge-violet">SVG</span></div>
            <div class="editor-canvas-stage checker-light"><img src="${esc(g.svg_url)}" alt="svg" /></div>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">Transform &amp; Vectorize "${esc(activeChar)}"</h3>
          <p class="card-sub">All edits are non-destructive and persist to SQLite.</p>

          <div class="field">
            <label>Scale <span class="val-badge">${Number(tf.scale ?? 1).toFixed(2)}x</span></label>
            <input type="range" id="ed-scale" min="0.5" max="1.6" step="0.02" value="${tf.scale ?? 1}" />
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Offset X <span class="val-badge">${Math.round((tf.offset_x ?? 0) * 100)}%</span></label>
              <input type="range" id="ed-ox" min="-0.3" max="0.3" step="0.01" value="${tf.offset_x ?? 0}" />
            </div>
            <div class="field">
              <label>Offset Y <span class="val-badge">${Math.round((tf.offset_y ?? 0) * 100)}%</span></label>
              <input type="range" id="ed-oy" min="-0.3" max="0.3" step="0.01" value="${tf.offset_y ?? 0}" />
            </div>
          </div>
          <div class="field">
            <label>Rotation <span class="val-badge">${Math.round(tf.rotation ?? 0)}°</span></label>
            <input type="range" id="ed-rot" min="-45" max="45" step="1" value="${tf.rotation ?? 0}" />
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Brightness <span class="val-badge">${Number(tf.brightness ?? 1).toFixed(2)}</span></label>
              <input type="range" id="ed-bright" min="0.5" max="1.6" step="0.04" value="${tf.brightness ?? 1}" />
            </div>
            <div class="field">
              <label>Contrast <span class="val-badge">${Number(tf.contrast ?? 1).toFixed(2)}</span></label>
              <input type="range" id="ed-contrast" min="0.5" max="1.8" step="0.04" value="${tf.contrast ?? 1}" />
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Vector Threshold <span class="val-badge">${tf.threshold ?? 128}</span></label>
              <input type="range" id="ed-thresh" min="15" max="240" step="1" value="${tf.threshold ?? 128}" />
            </div>
            <div class="field">
              <label>Smoothing <span class="val-badge">${Number(tf.smoothing ?? 2).toFixed(1)}</span></label>
              <input type="range" id="ed-smooth" min="0" max="5" step="0.5" value="${tf.smoothing ?? 2}" />
            </div>
          </div>

          <label style="display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text-muted);margin-bottom:16px;cursor:pointer">
            <input type="checkbox" id="ed-invert" ${tf.invert ? 'checked' : ''} />
            <span>Invert vector silhouette</span>
          </label>

          <div class="grid-2">
            <button class="btn" id="btn-ed-reset">Reset</button>
            <button class="btn btn-primary" id="btn-ed-apply">${icons.check} Apply Changes</button>
          </div>
        </div>
      </div>
    `}
  `;
}

// ─── Page 5: Font Preview ─────────────────────────────────────────────────────

function renderImageFontSpecimen(text) {
  const gMap = glyphMap(state.activeProject);
  const lines = text.split('\n');
  const h = state.previewSize;
  const track = state.previewTracking;
  const wordGap = state.previewWordGap;

  return lines.map((line) => `
    <div class="image-font-line" style="margin-bottom:${Math.round(h * 0.18)}px">
      ${Array.from(line).map((ch) => {
        if (ch === ' ') return `<span style="display:inline-block;width:${wordGap}px"></span>`;
        const g = gMap.get(ch) || gMap.get(ch.toUpperCase()) || gMap.get(ch.toLowerCase());
        if (g && g.status === 'ready') {
          return `<span class="image-font-glyph" style="height:${h}px;margin:0 ${track * 0.5}px"><img src="${esc(g.image_url)}" alt="${esc(ch)}" /></span>`;
        }
        return `<span class="image-font-fallback" style="font-size:${Math.round(h * 0.72)}px">${esc(ch)}</span>`;
      }).join('')}
    </div>
  `).join('');
}

function renderPreviewPage() {
  const p = state.activeProject;
  const hasFont = Boolean(state.loadedFontFamily);
  const readyCount = (p.glyphs || []).filter((g) => g.status === 'ready' && g.approved).length;
  const s = p.settings || {};

  return `
    <div class="topbar">
      <div>
        <h1 class="page-title">Font <span class="gradient-text">Preview Studio</span></h1>
        <p class="page-desc">Type any headline or phrase to compare your photographic <strong>Image Font</strong> against your compiled <strong>Vector .TTF Font</strong> in real time.</p>
      </div>
      <div class="topbar-actions">
        <button class="btn" id="btn-rebuild-font" ${readyCount ? '' : 'disabled'}>${icons.refresh} Rebuild TTF / OTF</button>
        <button class="btn btn-primary" data-nav="export" ${readyCount ? '' : 'disabled'}>Go to Export ${icons.arrowRight}</button>
      </div>
    </div>

    <div class="card" style="margin-bottom:18px">
      <div class="grid-3" style="margin-bottom:14px">
        <div class="field" style="margin:0;grid-column:span 2">
          <label>Live Specimen Text</label>
          <textarea class="textarea" id="preview-input" style="min-height:60px;font-family:var(--font-ui);font-size:15px">${esc(state.previewText)}</textarea>
        </div>
        <div class="field" style="margin:0">
          <label>Quick Presets</label>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button class="btn btn-sm" data-preset="OBJECT 2 FONT">Title</button>
            <button class="btn btn-sm" data-preset="ABCDEFGHIJKLM&#10;NOPQRSTUVWXYZ">A–Z</button>
            <button class="btn btn-sm" data-preset="0123456789">0–9</button>
            <button class="btn btn-sm" data-preset="HELLO WORLD&#10;2026">Poster</button>
          </div>
        </div>
      </div>

      <div class="grid-4" style="align-items:center">
        <div class="field" style="margin:0">
          <label>Font Size <span class="val-badge">${state.previewSize}px</span></label>
          <input type="range" id="prev-size" min="32" max="150" value="${state.previewSize}" />
        </div>
        <div class="field" style="margin:0">
          <label>Letter Spacing <span class="val-badge">${state.previewTracking}px</span></label>
          <input type="range" id="prev-track" min="-14" max="32" value="${state.previewTracking}" />
        </div>
        <div class="field" style="margin:0">
          <label>Word Spacing <span class="val-badge">${state.previewWordGap}px</span></label>
          <input type="range" id="prev-word" min="8" max="72" value="${state.previewWordGap}" />
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap">
          <div class="segmented">
            ${['image', 'vector', 'both'].map((m) => `
              <button class="seg-btn ${state.previewMode === m ? 'active' : ''}" data-prev-mode="${m}">${m === 'both' ? 'Compare' : m.charAt(0).toUpperCase() + m.slice(1)}</button>
            `).join('')}
          </div>
        </div>
      </div>

      <div style="margin-top:12px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
        <div style="display:flex;align-items:center;gap:8px">
          <span style="font-size:12px;color:var(--text-dim)">Canvas:</span>
          ${['dark', 'light', 'paper', 'poster'].map((b) => `
            <button class="btn btn-sm ${state.previewBg === b ? 'btn-primary' : ''}" data-prev-bg="${b}">${b}</button>
          `).join('')}
        </div>
        <span class="badge ${hasFont ? 'badge-mint' : 'badge-amber'}">
          ${hasFont ? `Live TTF Loaded (v1.${p.font_version})` : 'Click Rebuild TTF/OTF to compile vector font'}
        </span>
      </div>
    </div>

    ${(state.previewMode === 'image' || state.previewMode === 'both') ? `
      <div class="specimen-stage bg-${esc(state.previewBg)}" style="margin-bottom:18px">
        <span class="badge badge-violet" style="align-self:flex-start">Image-Based Object Typography (Full Texture &amp; Color)</span>
        <div id="live-image-specimen">${renderImageFontSpecimen(state.previewText)}</div>
      </div>
    ` : ''}

    ${(state.previewMode === 'vector' || state.previewMode === 'both') ? `
      <div class="specimen-stage bg-${esc(state.previewBg)}">
        <span class="badge badge-mint" style="align-self:flex-start">Compiled Digital Vector Font (${esc(s.font_family || p.name)}.ttf)</span>
        <div id="live-vector-specimen" class="vector-font-output" style="font-family:${hasFont ? `'${esc(state.loadedFontFamily)}', ` : ''}var(--font-display);font-size:${state.previewSize}px;letter-spacing:${state.previewTracking}px;word-spacing:${Math.max(0, state.previewWordGap - 16)}px;white-space:pre-wrap">${esc(state.previewText)}</div>
      </div>
    ` : ''}
  `;
}

// ─── Page 6: Export & Download ────────────────────────────────────────────────

function renderExportPage() {
  const p = state.activeProject;
  const approvedGlyphs = (p.glyphs || []).filter((g) => g.status === 'ready' && g.approved);
  const s = p.settings || {};

  const deliverables = [
    {
      ext: '.TTF',
      title: 'TrueType Font',
      desc: 'Universal installable font for Windows, macOS, Microsoft Word, Photoshop, Canva Pro, and web @font-face.',
      color: 'var(--violet-soft)',
      textColor: '#c4b5fd',
      kind: 'ttf',
    },
    {
      ext: '.OTF',
      title: 'OpenType CFF Font',
      desc: 'Professional cubic Bezier PostScript outlines favored by Illustrator, InDesign, Figma, and print foundries.',
      color: 'var(--magenta-soft)',
      textColor: '#fda4af',
      kind: 'otf',
    },
    {
      ext: '.PNG',
      title: 'Object Image Pack (ZIP)',
      desc: 'High-resolution transparent PNGs preserving every real object texture, petal, leaf, color, and shadow.',
      color: 'var(--amber-soft)',
      textColor: '#fcd34d',
      kind: 'png',
    },
    {
      ext: '.SVG',
      title: 'Vector Glyph Pack (ZIP)',
      desc: 'Clean scalable SVG path outlines for every approved glyph — ideal for logos, lasers, Cricut, and FontForge.',
      color: 'var(--mint-soft)',
      textColor: '#6ee7b7',
      kind: 'svg',
    },
  ];

  return `
    <div class="topbar">
      <div>
        <h1 class="page-title">Export &amp; <span class="gradient-text">Download</span></h1>
        <p class="page-desc">Compile your final typeface and download installable fonts, transparent object artwork, clean SVG vectors, or the complete project file.</p>
      </div>
      <div class="topbar-actions">
        <button class="btn btn-primary" id="btn-export-rebuild" ${approvedGlyphs.length ? '' : 'disabled'}>${icons.refresh} Compile Latest TTF &amp; OTF</button>
      </div>
    </div>

    <div class="split-layout">
      <div class="grid-2">
        ${deliverables.map((d) => `
          <div class="card export-card">
            <div>
              <div class="export-icon" style="background:${d.color};color:${d.textColor}">${d.ext}</div>
              <h3 class="card-title" style="margin-top:12px">${esc(d.title)}</h3>
              <p class="card-sub" style="margin-bottom:0">${esc(d.desc)}</p>
            </div>
            <a class="btn ${d.kind === 'ttf' || d.kind === 'otf' ? 'btn-primary' : ''}" href="${esc(api.exportUrl(p.id, d.kind))}" ${approvedGlyphs.length ? '' : 'style="pointer-events:none;opacity:0.4"'}>
              ${icons.download} Download ${d.ext}
            </a>
          </div>
        `).join('')}
      </div>

      <div style="display:flex;flex-direction:column;gap:18px">
        <div class="card">
          <h3 class="card-title">Font Metadata &amp; Naming</h3>
          <div class="field">
            <label>Font Family Name</label>
            <input class="input" id="exp-family" value="${esc(s.font_family || p.name)}" />
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Default Tracking</label>
              <input class="input" type="number" id="exp-spacing" value="${s.letter_spacing ?? 0}" />
            </div>
            <div class="field">
              <label>Word Space</label>
              <input class="input" type="number" id="exp-wordspace" value="${s.word_spacing ?? 240}" />
            </div>
          </div>
          <button class="btn btn-sm" id="btn-save-font-meta" style="width:100%">Save &amp; Recompile</button>
        </div>

        <div class="card">
          <h3 class="card-title">Typeface Summary</h3>
          <div class="kv-row"><span style="color:var(--text-muted)">Material</span><strong>${esc(p.material_label || 'Custom')}</strong></div>
          <div class="kv-row"><span style="color:var(--text-muted)">Approved Glyphs</span><strong>${approvedGlyphs.length}</strong></div>
          <div class="kv-row"><span style="color:var(--text-muted)">Font Build</span><strong>${p.font_version > 0 ? `v1.${p.font_version}` : 'Pending'}</strong></div>
          <div class="kv-row"><span style="color:var(--text-muted)">Vector Engine</span><strong>fontTools ${state.settings.has_potrace ? '+ Potrace' : '+ OpenCV Bezier'}</strong></div>
          <div style="margin-top:14px">
            <a class="btn btn-sm" href="${esc(api.exportUrl(p.id, 'json'))}" style="width:100%">${icons.download} Export Project JSON</a>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">How to Install on Windows</h3>
          <ol style="margin:8px 0 0;padding-left:18px;font-size:13px;color:var(--text-muted);line-height:1.65">
            <li>Download your <strong>.TTF</strong> or <strong>.OTF</strong> font above.</li>
            <li>Right-click the file in Explorer and choose <strong>Install</strong> (or double-click → <strong>Install</strong>).</li>
            <li>Restart Word, Photoshop, Figma, or PowerPoint — your new typeface appears under <strong>${esc(s.font_family || p.name)}</strong>.</li>
          </ol>
        </div>
      </div>
    </div>
  `;
}

// ─── Modals ───────────────────────────────────────────────────────────────────

function renderModals() {
  let html = '';
  if (state.showNewModal) {
    html += `
      <div class="modal-backdrop" id="modal-backdrop">
        <div class="modal">
          <div class="project-meta-row" style="margin-bottom:16px">
            <h2 style="margin:0;font-family:var(--font-display)">Create New Font Project</h2>
            <button class="icon-chip" id="modal-close">${icons.x}</button>
          </div>
          <div class="field">
            <label>Project / Typeface Name</label>
            <input class="input" id="new-name" placeholder="e.g. Autumn Leaf Display" value="My Object Font" />
          </div>
          <div class="field">
            <label>Description (optional)</label>
            <input class="input" id="new-desc" placeholder="Describe the physical objects used..." />
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Output Mode</label>
              <select class="select" id="new-output">
                <option value="both" selected>Both Image &amp; Vector (Recommended)</option>
                <option value="image">Image-Based Only</option>
                <option value="vector">Vector Font Only</option>
              </select>
            </div>
            <div class="field">
              <label>Starter Sample (optional)</label>
              <select class="select" id="new-sample">
                <option value="">Blank (I'll upload my own photo)</option>
                ${state.samples.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join('')}
              </select>
            </div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:10px">
            <button class="btn" id="modal-cancel">Cancel</button>
            <button class="btn btn-primary" id="modal-create">${icons.plus} Create Project</button>
          </div>
        </div>
      </div>
    `;
  }

  if (state.showSettingsModal) {
    html += `
      <div class="modal-backdrop" id="modal-backdrop">
        <div class="modal">
          <div class="project-meta-row" style="margin-bottom:16px">
            <h2 style="margin:0;font-family:var(--font-display)">AI &amp; Engine Settings</h2>
            <button class="icon-chip" id="modal-close">${icons.x}</button>
          </div>
          <p class="card-sub"><strong>Local Engine</strong> and <strong>Pollinations.ai</strong> work completely free with zero API keys. Add optional keys below for <strong>Hugging Face FLUX</strong> (free token) or <strong>Google Gemini</strong> (paid tier).</p>

          <div style="padding:12px 14px;border-radius:12px;background:rgba(52,211,153,0.06);border:1px solid rgba(52,211,153,0.22);margin-bottom:14px">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <strong style="font-size:13px">Pollinations.ai</strong>
              <span class="badge badge-mint">Free • No Key Needed</span>
            </div>
            <div class="grid-2">
              <div class="field" style="margin:0">
                <label>Model</label>
                <input class="input" id="set-pol-model" list="pol-models-list" value="${esc(state.settings.pollinations_model || 'flux')}" />
                <datalist id="pol-models-list">
                  <option value="flux"></option>
                  <option value="turbo"></option>
                  <option value="zimage"></option>
                </datalist>
              </div>
              <div class="field" style="margin:0">
                <label>API Key (Optional) ${state.settings.has_pollinations_key ? `<span class="badge badge-mint">Saved</span>` : ''}</label>
                <input class="input" type="password" id="set-pol-key" placeholder="Optional — leave blank for free tier" />
              </div>
            </div>
          </div>

          <div style="padding:12px 14px;border-radius:12px;background:rgba(139,92,246,0.07);border:1px solid rgba(139,92,246,0.24);margin-bottom:14px">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <strong style="font-size:13px">Hugging Face Inference (FLUX)</strong>
              <span class="badge badge-violet">${state.settings.has_hf_token ? 'Token Saved' : 'Free Token'}</span>
            </div>
            <div class="field" style="margin-bottom:8px">
              <label>Access Token ${state.settings.has_hf_token ? `<span class="badge badge-mint">${esc(state.settings.hf_token_masked)}</span>` : ''}</label>
              <input class="input" type="password" id="set-hf-token" placeholder="hf_... (from huggingface.co/settings/tokens)" />
            </div>
            <div class="field" style="margin:0">
              <label>Model ID</label>
              <input class="input" id="set-hf-model" list="hf-models-list" value="${esc(state.settings.hf_model || 'black-forest-labs/FLUX.1-schnell')}" />
              <datalist id="hf-models-list">
                <option value="black-forest-labs/FLUX.1-schnell"></option>
                <option value="stabilityai/stable-diffusion-xl-base-1.0"></option>
              </datalist>
            </div>
          </div>

          <div style="padding:12px 14px;border-radius:12px;background:rgba(255,255,255,0.03);border:1px solid var(--border);margin-bottom:14px">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <strong style="font-size:13px">Google Gemini AI (Image-to-Image)</strong>
              <span class="badge badge-amber">Requires Billing</span>
            </div>
            <div class="field" style="margin-bottom:8px">
              <label>Gemini API Key ${state.settings.has_gemini_key ? `<span class="badge badge-mint">Saved: ${esc(state.settings.gemini_key_masked)}</span>` : ''}</label>
              <input class="input" type="password" id="set-gemini-key" placeholder="AIza... (leave blank to keep existing)" />
            </div>
            <div class="field" style="margin:0">
              <label>Gemini Image Model</label>
              <input class="input" id="set-gemini-model" list="gemini-models-list" value="${esc(state.settings.gemini_model)}" />
              <datalist id="gemini-models-list">
                <option value="gemini-2.5-flash-image"></option>
                <option value="gemini-3.1-flash-lite-image"></option>
              </datalist>
            </div>
          </div>
          <div class="card" style="padding:12px 14px;margin-bottom:16px;background:rgba(255,255,255,0.03)">
            <div class="kv-row"><span>fontTools (.TTF / .OTF)</span><span class="badge badge-mint">Installed</span></div>
            <div class="kv-row"><span>OpenCV Vector Tracer</span><span class="badge badge-mint">Installed</span></div>
            <div class="kv-row"><span>rembg Neural Cutout</span><span class="badge ${state.settings.has_rembg ? 'badge-mint' : 'badge-amber'}">${state.settings.has_rembg ? 'Installed' : 'Optional'}</span></div>
            <div class="kv-row"><span>Potrace CLI</span><span class="badge ${state.settings.has_potrace ? 'badge-mint' : 'badge-amber'}">${state.settings.has_potrace ? 'Installed' : 'Optional'}</span></div>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:10px">
            <button class="btn" id="modal-cancel">Close</button>
            <button class="btn btn-primary" id="modal-save-settings">${icons.check} Save Settings</button>
          </div>
        </div>
      </div>
    `;
  }
  return html;
}

// ─── Main Render & Event Wiring ───────────────────────────────────────────────

function render() {
  const root = document.getElementById('app');
  let pageHtml = '';
  if (state.page === 'dashboard' || !state.activeProject) pageHtml = renderDashboard();
  else if (state.page === 'upload') pageHtml = renderUploadPage();
  else if (state.page === 'generate') pageHtml = renderGeneratePage();
  else if (state.page === 'editor') pageHtml = renderEditorPage();
  else if (state.page === 'preview') pageHtml = renderPreviewPage();
  else if (state.page === 'export') pageHtml = renderExportPage();

  root.innerHTML = `
    <div class="shell">
      ${renderSidebar()}
      <main class="main">${pageHtml}</main>
    </div>
    ${renderModals()}
  `;

  bindEvents();
}

function bindEvents() {
  // Navigation
  document.querySelectorAll('[data-nav]').forEach((el) => {
    el.addEventListener('click', async () => {
      const target = el.dataset.nav;
      if (target !== 'dashboard' && !state.activeProject) return;
      state.page = target;
      if (target === 'preview' || target === 'export') await ensureLiveFontLoaded();
      render();
    });
  });

  // Modals open/close
  document.getElementById('btn-new-project')?.addEventListener('click', () => {
    state.showNewModal = true;
    render();
  });
  document.getElementById('btn-open-settings')?.addEventListener('click', () => {
    state.showSettingsModal = true;
    render();
  });
  document.getElementById('modal-close')?.addEventListener('click', closeModals);
  document.getElementById('modal-cancel')?.addEventListener('click', closeModals);
  document.getElementById('modal-backdrop')?.addEventListener('click', (e) => {
    if (e.target.id === 'modal-backdrop') closeModals();
  });

  document.getElementById('modal-create')?.addEventListener('click', async () => {
    const name = document.getElementById('new-name').value.trim();
    const description = document.getElementById('new-desc').value.trim();
    const output_mode = document.getElementById('new-output').value;
    const sample_id = document.getElementById('new-sample').value || null;
    if (!name) return toast('Please enter a project name.', 'error');
    closeModals();
    try {
      await setBusy(true, 'Creating project...');
      const prj = await api.createProject({ name, description, output_mode, sample_id });
      state.activeProject = prj;
      await refreshProjects();
      state.page = 'upload';
      toast(`Project "${name}" created!`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  });

  document.getElementById('modal-save-settings')?.addEventListener('click', async () => {
    const keyInput = document.getElementById('set-gemini-key').value.trim();
    const modelInput = document.getElementById('set-gemini-model').value.trim();
    const hfTokenInput = document.getElementById('set-hf-token').value.trim();
    const hfModelInput = document.getElementById('set-hf-model').value.trim();
    const polKeyInput = document.getElementById('set-pol-key').value.trim();
    const polModelInput = document.getElementById('set-pol-model').value.trim();
    try {
      const payload = {
        gemini_model: modelInput,
        hf_model: hfModelInput,
        pollinations_model: polModelInput,
      };
      if (keyInput) payload.gemini_api_key = keyInput;
      if (hfTokenInput) payload.hf_token = hfTokenInput;
      if (polKeyInput) payload.pollinations_api_key = polKeyInput;
      state.settings = await api.saveSettings(payload);
      closeModals();
      toast('Settings saved!', 'success');
      render();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  // Dashboard
  document.querySelectorAll('[data-quick-sample]').forEach((el) => {
    el.addEventListener('click', () => {
      const s = state.samples.find((x) => x.id === el.dataset.quickSample);
      if (s) quickStartFromSample(s);
    });
  });
  document.querySelectorAll('[data-open-project]').forEach((el) => {
    el.addEventListener('click', (e) => {
      if (e.target.closest('[data-delete-project]')) return;
      selectProject(el.dataset.openProject, 'upload');
    });
  });
  document.querySelectorAll('[data-delete-project]').forEach((el) => {
    el.addEventListener('click', async (e) => {
      e.stopPropagation();
      const id = el.dataset.deleteProject;
      if (!confirm('Delete this project and all its generated glyphs?')) return;
      try {
        await api.deleteProject(id);
        await refreshProjects();
        if (state.activeProject?.id === id) {
          state.activeProject = state.projects.length ? await api.getProject(state.projects[0].id) : null;
        }
        toast('Project deleted.', 'info');
        render();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });

  // Upload page
  const dropzone = document.getElementById('dropzone');
  const fileInput = document.getElementById('file-input');
  document.getElementById('upload-char')?.addEventListener('input', (e) => {
    state.uploadChar = e.target.value.toUpperCase().slice(0, 1);
  });
  document.getElementById('upload-rmbg')?.addEventListener('change', (e) => {
    state.uploadRemoveBg = e.target.checked;
  });
  document.getElementById('upload-tol')?.addEventListener('input', (e) => {
    state.uploadTolerance = Number(e.target.value);
    const badge = e.target.previousElementSibling?.querySelector('.val-badge');
    if (badge) badge.textContent = String(state.uploadTolerance);
  });

  const handleUploadFile = async (file) => {
    if (!file || !state.activeProject) return;
    try {
      await setBusy(true, 'Processing sample & analyzing style...');
      await api.uploadReference(
        state.activeProject.id,
        file,
        state.uploadChar || 'A',
        state.uploadRemoveBg,
        state.uploadTolerance,
      );
      state.activeProject = await api.getProject(state.activeProject.id);
      await refreshProjects();
      toast('Sample uploaded and style analyzed!', 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  };

  dropzone?.addEventListener('click', () => fileInput?.click());
  dropzone?.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('drag'); });
  dropzone?.addEventListener('dragleave', () => dropzone.classList.remove('drag'));
  dropzone?.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('drag');
    const file = e.dataTransfer?.files?.[0];
    if (file) handleUploadFile(file);
  });
  fileInput?.addEventListener('change', (e) => {
    const file = e.target.files?.[0];
    if (file) handleUploadFile(file);
  });

  document.querySelectorAll('[data-add-sample]').forEach((el) => {
    el.addEventListener('click', async () => {
      try {
        await setBusy(true, 'Adding starter sample...');
        await api.addSampleReference(state.activeProject.id, el.dataset.addSample, state.uploadChar || 'A');
        state.activeProject = await api.getProject(state.activeProject.id);
        await refreshProjects();
        toast('Sample added and style updated!', 'success');
      } catch (err) {
        toast(err.message, 'error');
      } finally {
        await setBusy(false);
      }
    });
  });
  document.querySelectorAll('[data-primary-ref]').forEach((el) => {
    el.addEventListener('click', async () => {
      await api.updateReference(state.activeProject.id, el.dataset.primaryRef, { is_primary: true });
      state.activeProject = await api.getProject(state.activeProject.id);
      render();
    });
  });
  document.querySelectorAll('[data-delete-ref]').forEach((el) => {
    el.addEventListener('click', async () => {
      await api.deleteReference(state.activeProject.id, el.dataset.deleteRef);
      state.activeProject = await api.getProject(state.activeProject.id);
      await refreshProjects();
      render();
    });
  });
  document.querySelectorAll('[data-ref-tol]').forEach((el) => {
    el.addEventListener('change', async () => {
      const tol = Number(el.value);
      await api.updateReference(state.activeProject.id, el.dataset.refTol, { bg_tolerance: tol, remove_bg: true });
      state.activeProject = await api.getProject(state.activeProject.id);
      toast('Background cutout updated!', 'success');
      render();
    });
  });
  document.getElementById('btn-reanalyze')?.addEventListener('click', async () => {
    try {
      await api.analyze(state.activeProject.id);
      state.activeProject = await api.getProject(state.activeProject.id);
      toast('Style profile refreshed!', 'success');
      render();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  document.getElementById('btn-copy-prompt')?.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(state.activeProject?.style?.prompt || '');
      toast('AI prompt copied to clipboard!', 'success');
    } catch {
      toast('Copy failed — select text manually.', 'error');
    }
  });

  // Generator page
  document.getElementById('gen-engine')?.addEventListener('change', async (e) => {
    state.genEngine = e.target.value;
    if (state.genEngine === 'ai' && !state.settings.has_gemini_key) {
      toast('Add your Gemini API key in AI Settings (note: requires billing).', 'info');
      state.showSettingsModal = true;
    } else if (state.genEngine === 'huggingface' && !state.settings.has_hf_token) {
      toast('Add your free Hugging Face token (hf_...) in AI Settings.', 'info');
      state.showSettingsModal = true;
    }
    await api.updateProject(state.activeProject.id, { generation_mode: state.genEngine });
    render();
  });
  document.getElementById('gen-charset')?.addEventListener('change', (e) => {
    state.genCharset = e.target.value;
  });

  const bindParamSlider = (id, key, fmt) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', () => {
      const badge = el.previousElementSibling?.querySelector('.val-badge');
      if (badge) badge.textContent = fmt(Number(el.value));
    });
    el.addEventListener('change', async () => {
      const val = Number(el.value);
      const next = { ...(state.activeProject.settings || {}), [key]: val };
      state.activeProject = await api.updateProject(state.activeProject.id, { settings: next });
    });
  };
  bindParamSlider('param-rough', 'organic_roughness', (v) => `${Math.round(v * 100)}%`);
  bindParamSlider('param-texscale', 'texture_scale', (v) => `${v.toFixed(2)}x`);
  bindParamSlider('param-bevel', 'bevel_strength', (v) => `${Math.round(v * 100)}%`);
  bindParamSlider('param-shadow', 'shadow_strength', (v) => `${Math.round(v * 100)}%`);
  document.getElementById('param-transfer')?.addEventListener('change', async (e) => {
    const next = { ...(state.activeProject.settings || {}), transfer_mode: e.target.value };
    state.activeProject = await api.updateProject(state.activeProject.id, { settings: next });
  });

  document.getElementById('btn-generate')?.addEventListener('click', async () => {
    if (state.genEngine === 'ai' && !state.settings.has_gemini_key) {
      state.showSettingsModal = true;
      render();
      return toast('Please enter a Gemini API key first (or switch to Local / Pollinations.ai).', 'error');
    }
    if (state.genEngine === 'huggingface' && !state.settings.has_hf_token) {
      state.showSettingsModal = true;
      render();
      return toast('Please enter your free Hugging Face token (hf_...) first.', 'error');
    }
    const busyLabels = {
      local: 'Synthesizing characters...',
      pollinations: 'Generating via Pollinations.ai...',
      huggingface: 'Generating via Hugging Face FLUX...',
      ai: 'Calling Gemini AI...',
    };
    try {
      await setBusy(true, busyLabels[state.genEngine] || 'Generating...');
      const res = await api.generate(state.activeProject.id, {
        charset: state.genCharset,
        mode: state.genEngine,
        overwrite: true,
      });
      state.activeProject = res.project;
      await ensureLiveFontLoaded(state.activeProject);
      await refreshProjects();
      if (res.errors?.length) {
        toast(`Generated ${res.generated_count} chars (${res.errors.length} error: ${res.errors[0].error})`, 'error');
      } else {
        toast(`Generated ${res.generated_count} characters & compiled TTF/OTF!`, 'success');
      }
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  });

  document.querySelectorAll('[data-gen-filter]').forEach((el) => {
    el.addEventListener('click', () => { state.genFilter = el.dataset.genFilter; render(); });
  });
  document.querySelectorAll('[data-gen-view]').forEach((el) => {
    el.addEventListener('click', () => { state.genViewMode = el.dataset.genView; render(); });
  });
  document.querySelectorAll('[data-edit-char]').forEach((el) => {
    el.addEventListener('click', (e) => {
      if (e.target.closest('[data-regen-char]') || e.target.closest('[data-toggle-approve]')) return;
      state.editChar = el.dataset.editChar;
      state.page = 'editor';
      render();
    });
  });
  document.querySelectorAll('[data-regen-char]').forEach((el) => {
    el.addEventListener('click', async (e) => {
      e.stopPropagation();
      const ch = el.dataset.regenChar;
      try {
        await setBusy(true, `Regenerating "${ch}"...`);
        const res = await api.regenerateGlyph(state.activeProject.id, ch, state.genEngine);
        state.activeProject = res.project;
        toast(`Regenerated "${ch}"!`, 'success');
      } catch (err) {
        toast(err.message, 'error');
      } finally {
        await setBusy(false);
      }
    });
  });
  document.querySelectorAll('[data-toggle-approve]').forEach((el) => {
    el.addEventListener('click', async (e) => {
      e.stopPropagation();
      const ch = el.dataset.toggleApprove;
      const g = glyphMap().get(ch);
      if (!g) return;
      const res = await api.updateGlyph(state.activeProject.id, { char: ch, approved: !g.approved });
      state.activeProject = res.project;
      render();
    });
  });

  // Editor page
  document.querySelectorAll('[data-strip-char]').forEach((el) => {
    el.addEventListener('click', () => { state.editChar = el.dataset.stripChar; render(); });
  });
  const regenActive = async () => {
    try {
      await setBusy(true, `Regenerating "${state.editChar}"...`);
      const res = await api.regenerateGlyph(state.activeProject.id, state.editChar, state.genEngine);
      state.activeProject = res.project;
      toast(`Generated fresh "${state.editChar}"!`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  };
  document.getElementById('btn-ed-regen')?.addEventListener('click', regenActive);
  document.getElementById('btn-ed-regen-empty')?.addEventListener('click', regenActive);
  document.getElementById('btn-ed-approve')?.addEventListener('click', async () => {
    const g = glyphMap().get(state.editChar);
    if (!g) return;
    const res = await api.updateGlyph(state.activeProject.id, { char: state.editChar, approved: !g.approved });
    state.activeProject = res.project;
    render();
  });
  document.getElementById('btn-ed-upload')?.addEventListener('click', () => document.getElementById('ed-file-input')?.click());
  document.getElementById('ed-file-input')?.addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await setBusy(true, `Replacing "${state.editChar}"...`);
      const res = await api.uploadGlyph(state.activeProject.id, state.editChar, file, true);
      state.activeProject = res.project;
      toast(`Replaced "${state.editChar}" with your custom image!`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  });
  document.getElementById('btn-ed-apply')?.addEventListener('click', async () => {
    try {
      const transform = {
        scale: Number(document.getElementById('ed-scale').value),
        offset_x: Number(document.getElementById('ed-ox').value),
        offset_y: Number(document.getElementById('ed-oy').value),
        rotation: Number(document.getElementById('ed-rot').value),
        brightness: Number(document.getElementById('ed-bright').value),
        contrast: Number(document.getElementById('ed-contrast').value),
        threshold: Number(document.getElementById('ed-thresh').value),
        smoothing: Number(document.getElementById('ed-smooth').value),
        invert: Boolean(document.getElementById('ed-invert').checked),
      };
      await setBusy(true, 'Rebuilding mask & SVG...');
      const res = await api.updateGlyph(state.activeProject.id, { char: state.editChar, transform });
      state.activeProject = res.project;
      toast(`Updated "${state.editChar}"!`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  });
  document.getElementById('btn-ed-reset')?.addEventListener('click', async () => {
    const res = await api.updateGlyph(state.activeProject.id, {
      char: state.editChar,
      transform: { scale: 1, offset_x: 0, offset_y: 0, rotation: 0, brightness: 1, contrast: 1, threshold: 128, smoothing: 2, invert: false },
    });
    state.activeProject = res.project;
    toast('Reset glyph transforms.', 'info');
    render();
  });
  ['ed-scale', 'ed-ox', 'ed-oy', 'ed-rot', 'ed-bright', 'ed-contrast', 'ed-thresh', 'ed-smooth'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', () => {
      const badge = el.previousElementSibling?.querySelector('.val-badge');
      if (!badge) return;
      const v = Number(el.value);
      if (id === 'ed-scale') badge.textContent = `${v.toFixed(2)}x`;
      else if (id === 'ed-ox' || id === 'ed-oy') badge.textContent = `${Math.round(v * 100)}%`;
      else if (id === 'ed-rot') badge.textContent = `${Math.round(v)}°`;
      else if (id === 'ed-thresh') badge.textContent = `${v}`;
      else if (id === 'ed-smooth') badge.textContent = v.toFixed(1);
      else badge.textContent = v.toFixed(2);
    });
  });

  // Preview page (update specimen nodes smoothly without full re-render on typing!)
  const updateLivePreviewDom = () => {
    const imgEl = document.getElementById('live-image-specimen');
    if (imgEl) imgEl.innerHTML = renderImageFontSpecimen(state.previewText);
    const vecEl = document.getElementById('live-vector-specimen');
    if (vecEl) {
      vecEl.textContent = state.previewText;
      vecEl.style.fontSize = `${state.previewSize}px`;
      vecEl.style.letterSpacing = `${state.previewTracking}px`;
      vecEl.style.wordSpacing = `${Math.max(0, state.previewWordGap - 16)}px`;
    }
  };
  document.getElementById('preview-input')?.addEventListener('input', (e) => {
    state.previewText = e.target.value;
    updateLivePreviewDom();
  });
  document.getElementById('prev-size')?.addEventListener('input', (e) => {
    state.previewSize = Number(e.target.value);
    const b = e.target.previousElementSibling?.querySelector('.val-badge');
    if (b) b.textContent = `${state.previewSize}px`;
    updateLivePreviewDom();
  });
  document.getElementById('prev-track')?.addEventListener('input', (e) => {
    state.previewTracking = Number(e.target.value);
    const b = e.target.previousElementSibling?.querySelector('.val-badge');
    if (b) b.textContent = `${state.previewTracking}px`;
    updateLivePreviewDom();
  });
  document.getElementById('prev-word')?.addEventListener('input', (e) => {
    state.previewWordGap = Number(e.target.value);
    const b = e.target.previousElementSibling?.querySelector('.val-badge');
    if (b) b.textContent = `${state.previewWordGap}px`;
    updateLivePreviewDom();
  });
  document.querySelectorAll('[data-preset]').forEach((el) => {
    el.addEventListener('click', () => {
      state.previewText = el.dataset.preset;
      const ta = document.getElementById('preview-input');
      if (ta) ta.value = state.previewText;
      updateLivePreviewDom();
    });
  });
  document.querySelectorAll('[data-prev-mode]').forEach((el) => {
    el.addEventListener('click', () => { state.previewMode = el.dataset.prevMode; render(); });
  });
  document.querySelectorAll('[data-prev-bg]').forEach((el) => {
    el.addEventListener('click', () => { state.previewBg = el.dataset.prevBg; render(); });
  });

  const compileFonts = async () => {
    try {
      await setBusy(true, 'Compiling .TTF & .OTF fonts...');
      const res = await api.buildFont(state.activeProject.id);
      state.activeProject = res.project;
      await ensureLiveFontLoaded(state.activeProject);
      await refreshProjects();
      toast(`Compiled ${res.font.glyph_count} glyphs into TTF & OTF!`, 'success');
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      await setBusy(false);
    }
  };
  document.getElementById('btn-rebuild-font')?.addEventListener('click', compileFonts);
  document.getElementById('btn-export-rebuild')?.addEventListener('click', compileFonts);

  document.getElementById('btn-save-font-meta')?.addEventListener('click', async () => {
    const family = document.getElementById('exp-family').value.trim();
    const spacing = Number(document.getElementById('exp-spacing').value || 0);
    const wordSpace = Number(document.getElementById('exp-wordspace').value || 240);
    const next = {
      ...(state.activeProject.settings || {}),
      font_family: family || state.activeProject.name,
      letter_spacing: spacing,
      word_spacing: wordSpace,
    };
    state.activeProject = await api.updateProject(state.activeProject.id, { settings: next });
    await compileFonts();
  });
}

function closeModals() {
  state.showNewModal = false;
  state.showSettingsModal = false;
  render();
}

boot();
