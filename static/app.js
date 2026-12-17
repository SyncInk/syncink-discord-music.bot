// ================================================================
// SyncInk Radio • High-Performance Reactive Dashboard Client
// Production Single-Page Application • Real-Time WebSocket Gateway
// Target Live-State Synchronization Latency: <1 second
// ================================================================

// Base path detection for mounting at syncink.site/dashboard/radio or localhost:8888/
const BASE_PATH = (window.SYNCINK_BASE_PATH !== undefined)
  ? window.SYNCINK_BASE_PATH
  : (window.location.pathname.startsWith('/dashboard/radio') ? '/dashboard/radio' : '');

const DEFAULT_LOGO = `${BASE_PATH}/static/syncink-main.jpg`;
const DEFAULT_COVER_THEME = {
  primary: '#8055D9',
  secondary: '#B9A2F2',
  primary_rgb: '128, 85, 217',
  secondary_rgb: '185, 162, 242',
  is_default: true
};

function isUnofficialVideoArtUrl(url) {
  if (!url || typeof url !== 'string') return false;
  const low = url.trim().toLowerCase();
  return (
    low.includes('ytimg.com') ||
    low.includes('img.youtube.com') ||
    low.includes('yt3.ggpht.com') ||
    low.includes('youtube.com/') ||
    low.includes('youtu.be/')
  );
}

function resolveArtUrl(url) {
  if (
    !url ||
    typeof url !== 'string' ||
    url.includes('74l9su.png') ||
    url.includes('radio-bot.jpg') ||
    url.includes('syncink-main.jpg') ||
    isUnofficialVideoArtUrl(url)
  ) {
    return DEFAULT_LOGO;
  }
  return url;
}

function setArtworkSmooth(imgEl, nextSrc) {
  if (!imgEl) return;
  const target = nextSrc || DEFAULT_LOGO;
  if (imgEl.getAttribute('data-art-src') === target) return;
  imgEl.setAttribute('data-art-src', target);
  imgEl.onerror = () => {
    imgEl.onerror = null;
    imgEl.setAttribute('data-art-src', DEFAULT_LOGO);
    imgEl.src = DEFAULT_LOGO;
  };
  imgEl.classList.add('artwork-swapping');
  imgEl.src = target;
  const unswap = () => imgEl.classList.remove('artwork-swapping');
  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(() => setTimeout(unswap, 45));
  } else {
    setTimeout(unswap, 45);
  }
}

const _coverThemeCache = {};
let _activeThemeArtUrl = '';

function _rgbToHex(r, g, b) {
  const h = v => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0');
  return `#${h(r)}${h(g)}${h(b)}`;
}

function _hsvToRgb(h, s, v) {
  const i = Math.floor(h * 6);
  const f = h * 6 - i;
  const p = v * (1 - s);
  const q = v * (1 - f * s);
  const t = v * (1 - (1 - f) * s);
  let r = 0, g = 0, b = 0;
  switch (i % 6) {
    case 0: r = v; g = t; b = p; break;
    case 1: r = q; g = v; b = p; break;
    case 2: r = p; g = v; b = t; break;
    case 3: r = p; g = q; b = v; break;
    case 4: r = t; g = p; b = v; break;
    case 5: r = v; g = p; b = q; break;
  }
  return [r * 255, g * 255, b * 255];
}

function _rgbToHsv(r, g, b) {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const d = max - min;
  const s = max === 0 ? 0 : d / max;
  const v = max;
  let h = 0;
  if (d !== 0) {
    switch (max) {
      case r: h = (g - b) / d + (g < b ? 6 : 0); break;
      case g: h = (b - r) / d + 2; break;
      case b: h = (r - g) / d + 4; break;
    }
    h /= 6;
  }
  return [h, s, v];
}

async function _extractCanvasPalette(imageUrl) {
  return new Promise(resolve => {
    try {
      const img = new Image();
      img.crossOrigin = 'anonymous';
      const proxyUrl = `${BASE_PATH}/api/artwork/proxy?url=${encodeURIComponent(imageUrl)}`;
      const timer = setTimeout(() => resolve(null), 3500);
      img.onload = () => {
        clearTimeout(timer);
        try {
          const canvas = document.createElement('canvas');
          canvas.width = 36;
          canvas.height = 36;
          const ctx = canvas.getContext('2d', { willReadFrequently: true });
          if (!ctx) return resolve(null);
          ctx.drawImage(img, 0, 0, 36, 36);
          const data = ctx.getImageData(0, 0, 36, 36).data;
          const bins = {};
          for (let i = 0; i < data.length; i += 4) {
            if (data[i + 3] < 128) continue;
            const [h, s, v] = _rgbToHsv(data[i], data[i + 1], data[i + 2]);
            if (v < 0.14 || s < 0.20 || (s < 0.25 && v > 0.90)) continue;
            const weight = (0.18 + Math.pow(s, 1.4) * 2.4) * (0.35 + Math.min(v, 0.94));
            const bucket = Math.floor(h * 24) % 24;
            if (!bins[bucket]) bins[bucket] = { w: 0, h: 0, s: 0, v: 0 };
            bins[bucket].w += weight;
            bins[bucket].h += h * weight;
            bins[bucket].s += s * weight;
            bins[bucket].v += v * weight;
          }
          const entries = Object.values(bins);
          if (!entries.length) return resolve(null);
          entries.sort((a, b) => b.w - a.w);
          const best = entries[0];
          const w = Math.max(best.w, 1e-6);
          const hue = ((best.h / w) % 1 + 1) % 1;
          const avgS = best.s / w;
          const avgV = best.v / w;
          const priS = Math.max(0.56, Math.min(0.90, avgS));
          const priV = Math.max(0.64, Math.min(0.86, avgV));
          const [pr, pg, pb] = _hsvToRgb(hue, priS, priV).map(Math.round);
          const secS = Math.max(0.32, priS * 0.65);
          const secV = Math.min(0.98, Math.max(0.88, priV + 0.16));
          const [sr, sg, sb] = _hsvToRgb(hue, secS, secV).map(Math.round);
          resolve({
            primary: _rgbToHex(pr, pg, pb),
            secondary: _rgbToHex(sr, sg, sb),
            primary_rgb: `${pr}, ${pg}, ${pb}`,
            secondary_rgb: `${sr}, ${sg}, ${sb}`,
            is_default: false
          });
        } catch (_) {
          resolve(null);
        }
      };
      img.onerror = () => {
        clearTimeout(timer);
        resolve(null);
      };
      img.src = proxyUrl;
    } catch (_) {
      resolve(null);
    }
  });
}

function _setCoverThemePalette(theme) {
  const t = theme || DEFAULT_COVER_THEME;
  const root = document.documentElement;
  if (!root) return;
  root.style.setProperty('--cover-primary', t.primary || DEFAULT_COVER_THEME.primary);
  root.style.setProperty('--cover-secondary', t.secondary || DEFAULT_COVER_THEME.secondary);
  root.style.setProperty('--cover-primary-rgb', t.primary_rgb || DEFAULT_COVER_THEME.primary_rgb);
  root.style.setProperty('--cover-secondary-rgb', t.secondary_rgb || DEFAULT_COVER_THEME.secondary_rgb);
}

async function applyDynamicCoverTheme(rawUrl) {
  const resolved = resolveArtUrl(rawUrl);
  if (!resolved || resolved === DEFAULT_LOGO || resolved.endsWith('/syncink-main.jpg')) {
    _activeThemeArtUrl = DEFAULT_LOGO;
    _setCoverThemePalette(DEFAULT_COVER_THEME);
    return;
  }
  if (_activeThemeArtUrl === resolved && _coverThemeCache[resolved]) {
    _setCoverThemePalette(_coverThemeCache[resolved]);
    return;
  }
  _activeThemeArtUrl = resolved;
  if (_coverThemeCache[resolved]) {
    _setCoverThemePalette(_coverThemeCache[resolved]);
    return;
  }
  let palette = null;
  try {
    const res = await fetch(`/api/artwork/theme?url=${encodeURIComponent(resolved)}`);
    if (res.ok) {
      palette = await res.json();
    }
  } catch (_) {}

  // Browser canvas fallback ensures poster theme extraction works even if server lacks Pillow
  if (!palette || palette.is_default) {
    const canvasPalette = await _extractCanvasPalette(resolved);
    if (canvasPalette && !canvasPalette.is_default) {
      palette = canvasPalette;
    }
  }

  const finalPalette = palette || DEFAULT_COVER_THEME;
  _coverThemeCache[resolved] = finalPalette;
  if (_activeThemeArtUrl === resolved) {
    _setCoverThemePalette(finalPalette);
  }
}

// Transparently prefix API calls under /dashboard/radio and intercept Terms gate 403s
const _nativeFetch = window.fetch;
window.fetch = async function(resource, init) {
  if (typeof resource === 'string' && resource.startsWith('/api/')) {
    resource = `${BASE_PATH}${resource}`;
  }
  const res = await _nativeFetch(resource, init);
  if (res && res.status === 403 && typeof resource === 'string' && resource.includes('/api/')) {
    try {
      const cloned = res.clone();
      const body = await cloned.json();
      if (body && body.code === 'TERMS_ACCEPTANCE_REQUIRED' && typeof handleLegalAcceptanceRequired === 'function') {
        handleLegalAcceptanceRequired(body);
      }
    } catch (_) {}
  }
  return res;
};

const switchView = navigateTo;

const state = {
  currentView: 'overview',
  currentUser: null,
  legal: null,
  whatsNew: null,
  _modalTrap: null,
  servers: [],
  activeGuildId: null,
  playback: {
    guild_id: null,
    server_name: 'Server',
    server_icon: DEFAULT_LOGO,
    connected: false,
    channel_name: null,
    channel_id: null,
    listeners: 0,
    is_playing: false,
    is_paused: false,
    current_track: null,
    position: 0,
    duration: 0,
    volume: 100,
    active_filter: 'off',
    active_filter_name: 'Off (Clean Default)',
    active_filter_params: { bass: 0, mid: 0, treble: 0, speed: 1, pitch: 1, rotation: 0, reverb: 0, width: 0 },
    active_filter_headphones: false,
    active_filter_speed_locked: false,
    is_live_radio: false,
    active_speed: 1.0,
    repeat_mode: 'off',
    autoplay: false,
    is_247: false,
    radio_station: null,
    active_radio_info: null,
    queue: [],
    queue_size: 0,
    autoplay_meta: null,
    prefetched_track: null,
    server_time: Date.now() / 1000
  },
  filters: {
    loaded: false,
    loading: false,
    applyingId: null,
    activeFilter: 'off',
    activeFilterName: 'Off (Clean Default)',
    activeParams: { bass: 0, mid: 0, treble: 0, speed: 1, pitch: 1, rotation: 0, reverb: 0, width: 0 },
    activeSpeed: 1.0,
    headphonesRecommended: false,
    speedDisabledForLive: false,
    nothingPlaying: true,
    isLiveRadio: false,
    canControl: false,
    permissionReason: null,
    groups: [],
    customSpecs: [],
    savedPresets: [],
    draggingKeys: new Set(),
    keyRepeating: new Set(),
    _pendingApplyCount: 0,
    _lastLocalCommitAt: 0,
    _sliderSpecMap: {},
    lastError: null
  },
  radioCountries: [],
  activeRadioCountry: 'India',
  activeRadioCategory: 'countries',
  activeRadioGenre: '',
  libraryTab: 'all',
  historyTimeframe: 'all',
  analyticsTimeframe: 'all',
  ws: null,
  wsReconnectAttempts: 0,
  wsLatencySec: 0,
  wsPingTimer: null,
  localTicker: null,
  debounceTimer: null,
  mutedBeforeVolume: 100,
  playbackClock: {
    basePos: 0,
    anchorPerf: typeof performance !== 'undefined' ? performance.now() : 0,
    playing: false,
    playbackToken: 0,
    trackKey: ''
  },
  lyrics: {
    open: false,
    expanded: false,
    mobileTab: 'artwork',
    autoScroll: true,
    manualScrollPauseUntil: 0,
    trackKey: '',
    playbackToken: 0,
    manualQuery: '',
    userOffsetSec: 0,
    loading: false,
    found: false,
    synced: false,
    instrumental: false,
    is_radio: false,
    track_title: '',
    artist_name: '',
    source: '',
    lines: [],
    plain_lines: [],
    activeIndex: -1,
    message: '',
    timer: null,
    rafId: 0
  }
};

// ------------------- INITIALIZATION -------------------
window.addEventListener('DOMContentLoaded', async () => {
  initIcons();
  initSidebarToggle();
  initLyricsSystem();
  resolveStaticRouteLinks();
  await checkAuthStatus();
  const isBlockedByTerms = Boolean(state.currentUser && state.legal && !state.legal.accepted);
  if (!isBlockedByTerms) {
    await loadServers();
  }
  initRouting();
  if (!isBlockedByTerms) {
    initWebSocket();
  }
  startLocalPlaybackTicker();
  checkUrlParams();
  if (!isBlockedByTerms) {
    await checkSpotifyStatus();
  }
  refreshSidebarStatus();
  setInterval(refreshSidebarStatus, 15000);
  await evaluatePostAuthModals();

  const blockInput = document.getElementById('audia-block-input');
  if (blockInput) {
    blockInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        blockArtistFromInput();
      }
    });
  }

  // Close search suggestions on outside click
  document.addEventListener('click', (e) => {
    const searchBox = document.getElementById('overview-quick-play-input');
    const dropdown = document.getElementById('search-suggestions-dropdown');
    if (dropdown && !dropdown.contains(e.target) && e.target !== searchBox) {
      dropdown.classList.add('hidden');
    }
  });
});

function initIcons(scopeRoot = null) {
  if (!window.lucide) return;
  const root = scopeRoot && scopeRoot.querySelector ? scopeRoot : document;
  if (!root.querySelector('i[data-lucide]')) return;
  window.lucide.createIcons();
}

function swapLucideIcon(el, nextIconName) {
  if (!el) return;
  if (el.getAttribute('data-lucide') === nextIconName && el.tagName.toLowerCase() === 'svg') return;
  if (el.tagName.toLowerCase() === 'svg') {
    const cls = el.getAttribute('class') || '';
    const id = el.id || '';
    const placeholder = document.createElement('i');
    if (id) placeholder.id = id;
    if (cls) placeholder.className = cls;
    placeholder.setAttribute('data-lucide', nextIconName);
    el.replaceWith(placeholder);
    if (window.lucide) window.lucide.createIcons();
  } else {
    el.setAttribute('data-lucide', nextIconName);
    if (window.lucide) window.lucide.createIcons();
  }
}

// ------------------- ROUTING & VIEW NAVIGATION -------------------
function initRouting() {
  const pathSlug = window.location.pathname.replace(/^\/dashboard\/radio\/?/, '/').replace(/^\/+|\/+$/g, '');
  const knownRoutes = ['overview', 'radio', 'audia', 'filters', 'library', 'history', 'analytics', 'servers', 'admin'];
  const initialHash = window.location.hash.replace('#', '');
  const initialView = initialHash || (knownRoutes.includes(pathSlug) ? pathSlug : 'overview');
  navigateTo(initialView);
  window.addEventListener('hashchange', () => {
    const newHash = window.location.hash.replace('#', '') || 'overview';
    navigateTo(newHash);
  });
}

function navigateTo(viewId) {
  // Guard admin view
  if (viewId === 'admin' && (!state.currentUser || !state.currentUser.is_admin)) {
    showToast('System Admin section is restricted to authorized SyncInk Administrators.', 'warning');
    viewId = 'overview';
  }

  state.currentView = viewId;
  window.location.hash = viewId;

  // Toggle view panels
  document.querySelectorAll('.view-panel').forEach(panel => {
    panel.classList.add('hidden');
  });

  const activePanel = document.getElementById(`view-${viewId}`);
  if (activePanel) {
    activePanel.classList.remove('hidden');
  }

  // Update navigation items active state (desktop + mobile drawer)
  document.querySelectorAll('#sidebar .nav-item[data-view], #mobile-drawer .nav-item[data-view]').forEach(item => {
    const isCurrent = item.getAttribute('data-view') === viewId;
    const isHidden = item.classList.contains('hidden');
    const baseCls = 'nav-item group flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-[13.5px] font-medium whitespace-nowrap border transition-[background-color,color,border-color] duration-150';
    if (isCurrent) {
      item.className = `${baseCls} active-nav text-white bg-brand-primary/20 border-brand-primary/35${isHidden ? ' hidden' : ''}`;
    } else {
      item.className = `${baseCls} border-transparent text-[#9E9EAD] hover:text-white hover:bg-brand-surface${isHidden ? ' hidden' : ''}`;
    }
    const iconBox = item.querySelector('.nav-icon');
    if (iconBox) {
      iconBox.className = isCurrent
        ? 'nav-icon w-5 h-5 flex items-center justify-center shrink-0 text-brand-secondary transition-colors'
        : 'nav-icon w-5 h-5 flex items-center justify-center shrink-0 text-[#8E8EA0] group-hover:text-brand-secondary transition-colors';
    }
  });

  // Close mobile drawer if open
  closeMobileMenu();

  // Load view-specific data
  if (viewId === 'overview') loadOverviewData();
  else if (viewId === 'radio') loadRadioView();
  else if (viewId === 'audia') loadAudiaView();
  else if (viewId === 'filters') loadFiltersView();
  else if (viewId === 'library') loadLibraryView();
  else if (viewId === 'history') loadListeningHistory();
  else if (viewId === 'analytics') loadAnalytics();
  else if (viewId === 'servers') loadServersView();
  else if (viewId === 'admin') loadAdminDiagnostics();

  initIcons();
}

function initSidebarToggle() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  const savedCollapsed = localStorage.getItem('syncink_sidebar_collapsed') === '1';
  sidebar.classList.toggle('sidebar-collapsed', savedCollapsed);
  const btn = document.getElementById('btn-toggle-sidebar');
  if (btn) btn.setAttribute('aria-expanded', savedCollapsed ? 'false' : 'true');
}

function toggleDesktopSidebar() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  const isCollapsed = sidebar.classList.toggle('sidebar-collapsed');
  try {
    localStorage.setItem('syncink_sidebar_collapsed', isCollapsed ? '1' : '0');
  } catch (e) {}
  const btn = document.getElementById('btn-toggle-sidebar');
  if (btn) btn.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
}

function toggleMobileMenu() {
  const drawer = document.getElementById('mobile-drawer');
  const backdrop = document.getElementById('mobile-drawer-backdrop');
  drawer.classList.toggle('-translate-x-full');
  backdrop.classList.toggle('hidden');
}

function closeMobileMenu() {
  const drawer = document.getElementById('mobile-drawer');
  const backdrop = document.getElementById('mobile-drawer-backdrop');
  if (drawer) drawer.classList.add('-translate-x-full');
  if (backdrop) backdrop.classList.add('hidden');
}

// ------------------- AUTHENTICATION & PROFILE -------------------
async function checkAuthStatus() {
  try {
    const res = await fetch('/api/auth/me');
    const data = await res.json();
    state.legal = data.legal || null;
    if (data.whats_new) state.whatsNew = data.whats_new;
    const demoLabel = document.getElementById('demo-mode-label');

    const demoBtn = document.getElementById('demo-mode-btn');
    if (data.authenticated && data.user) {
      document.body.classList.add('is-authenticated');
      document.body.classList.remove('is-unauthenticated');
      state.currentUser = data.user;
      document.getElementById('login-btn').classList.add('hidden');
      const pill = document.getElementById('user-profile-pill');
      pill.classList.remove('hidden');
      pill.classList.add('flex');
      document.getElementById('user-avatar').src = data.user.avatar_url;
      document.getElementById('user-username').innerText = data.user.username;
      document.getElementById('user-tag').innerText = data.user.discriminator !== '0' ? `#${data.user.discriminator}` : '';

      if (demoBtn) {
        demoBtn.style.setProperty('display', 'none', 'important');
        demoBtn.classList.add('hidden');
        demoBtn.classList.remove('inline-flex');
      }

      // Personalized greeting
      const greetingEl = document.getElementById('overview-greeting');
      if (greetingEl) {
        greetingEl.innerText = `Welcome back, ${data.user.username}`;
      }

      // Show Admin navigation if user is authorized
      const adminSection = document.getElementById('nav-admin-section');
      const mobileAdmin = document.getElementById('mobile-nav-admin');
      if (data.user.is_admin) {
        if (adminSection) adminSection.classList.remove('hidden');
        if (mobileAdmin) mobileAdmin.classList.remove('hidden');
      } else {
        if (adminSection) adminSection.classList.add('hidden');
        if (mobileAdmin) mobileAdmin.classList.add('hidden');
      }
    } else {
      document.body.classList.add('is-unauthenticated');
      document.body.classList.remove('is-authenticated');
      state.currentUser = null;
      const loginBtn = document.getElementById('login-btn');
      if (loginBtn) {
        loginBtn.classList.remove('hidden');
        loginBtn.href = `${BASE_PATH}/api/auth/discord/login`;
      }
      const pill = document.getElementById('user-profile-pill');
      pill.classList.add('hidden');
      pill.classList.remove('flex');
      const greetingEl = document.getElementById('overview-greeting');
      if (greetingEl) {
        greetingEl.innerText = 'Welcome to SyncInk Radio';
      }
      const adminSection = document.getElementById('nav-admin-section');
      const mobileAdmin = document.getElementById('mobile-nav-admin');
      if (adminSection) adminSection.classList.add('hidden');
      if (mobileAdmin) mobileAdmin.classList.add('hidden');
      if (demoBtn) {
        demoBtn.style.setProperty('display', 'inline-flex', 'important');
        demoBtn.classList.remove('hidden');
        demoBtn.classList.add('inline-flex');
      }
      if (demoLabel) demoLabel.innerText = 'Demo Mode';
    }
  } catch (e) {
    console.warn('Auth check error:', e);
  }
}

async function toggleDemoMode() {
  try {
    const res = await fetch('/api/auth/demo', { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      await checkAuthStatus();
      if (state.currentUser && state.legal && !state.legal.accepted) {
        await evaluatePostAuthModals();
        return;
      }
      showToast(data.message || 'Demo mode updated', 'success');
      await loadServers();
      initWebSocket();
      switchView('overview');
      await evaluatePostAuthModals();
    }
  } catch (err) {
    showToast('Failed to toggle demo mode', 'error');
  }
}

function openLogoutModal() {
  const modal = document.getElementById('modal-confirm-logout');
  if (modal) modal.classList.remove('hidden');
}

function closeLogoutModal(e) {
  if (e && e.target !== e.currentTarget && e.target !== document.getElementById('modal-confirm-logout')) return;
  const modal = document.getElementById('modal-confirm-logout');
  if (modal) modal.classList.add('hidden');
}

async function performLogout() {
  try {
    await fetch('/api/auth/logout', { method: 'POST' });
    state.currentUser = null;
    window.location.reload();
  } catch (e) {
    console.error('Logout error:', e);
    showToast('Failed to sign out', 'error');
  }
}

async function logout() {
  openLogoutModal();
}

// ------------------- REAL-TIME WEBSOCKET GATEWAY (<1s LATENCY) -------------------
function _sendWsPing() {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    try {
      state.ws.send(JSON.stringify({ type: 'ping', client_perf: performance.now() }));
    } catch (_) {}
  }
}

function initWebSocket() {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${protocol}//${window.location.host}${BASE_PATH}/ws`;

  try {
    state.ws = new WebSocket(wsUrl);

    state.ws.onopen = () => {
      state.wsReconnectAttempts = 0;
      const dot = document.getElementById('gateway-dot');
      const status = document.getElementById('gateway-status');
      if (dot) dot.className = 'w-2 h-2 rounded-full bg-emerald-400 shrink-0';
      if (status) status.innerText = 'Live Status';

      _sendWsPing();
      if (state.wsPingTimer) clearInterval(state.wsPingTimer);
      state.wsPingTimer = setInterval(_sendWsPing, 20000);

      // Resubscribe to currently selected server
      if (state.activeGuildId) {
        state.ws.send(JSON.stringify({ type: 'subscribe', guild_id: state.activeGuildId }));
      }
    };

    state.ws.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.event === 'error' && payload.code === 'TERMS_ACCEPTANCE_REQUIRED') {
          handleLegalAcceptanceRequired(payload);
        } else if (payload.event === 'pong' && typeof payload.client_perf === 'number') {
          const rttMs = Math.max(0, performance.now() - payload.client_perf);
          state.wsLatencySec = Math.min(1.5, Math.max(0.0, (rttMs / 1000.0) * 0.5));
        } else if (payload.event === 'playback_update') {
          if (!state.activeGuildId || state.activeGuildId === payload.guild_id) {
            updatePlaybackState(payload.data);
            if (state.currentView === 'history') loadListeningHistory();
            if (state.currentView === 'analytics') loadAnalytics();
          }
        } else if (payload.event === 'playback_tick') {
          if (!state.activeGuildId || state.activeGuildId === payload.guild_id) {
            applyPlaybackTick(payload.data);
          }
        }
      } catch (err) {
        console.warn('[WS Parse Error]', err);
      }
    };

    state.ws.onclose = () => {
      if (state.wsPingTimer) {
        clearInterval(state.wsPingTimer);
        state.wsPingTimer = null;
      }
      const dot = document.getElementById('gateway-dot');
      const status = document.getElementById('gateway-status');
      if (dot) dot.className = 'w-2 h-2 rounded-full bg-brand-secondary shrink-0';
      if (status) status.innerText = 'Reconnecting…';

      const delay = Math.min(8000, 1000 * Math.pow(1.5, state.wsReconnectAttempts++));
      setTimeout(initWebSocket, delay);
    };

    state.ws.onerror = () => {
      if (state.ws) state.ws.close();
    };
  } catch (e) {
    console.warn('[WS Init Failed]', e);
  }
}

function subscribeToGuild(guildId) {
  state.activeGuildId = guildId;
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ type: 'subscribe', guild_id: guildId }));
  }
  fetchGuildSnapshot(guildId);
}

async function fetchGuildSnapshot(guildId) {
  try {
    const res = await fetch(`/api/servers/${guildId}`);
    if (res.ok) {
      const data = await res.json();
      updatePlaybackState(data);
    }
  } catch (e) {
    console.warn('Snapshot fetch error:', e);
  }
}

// ------------------- PLAYBACK TIMELINE & TICKER -------------------
function syncPlaybackClockFromState(data, isFullState = true) {
  const prevClock = state.playbackClock || { basePos: 0, anchorPerf: performance.now(), playing: false, playbackToken: 0, trackKey: '' };
  const nextPlaying = Boolean(data.is_playing && !data.is_paused && data.audio_started !== false);
  const rawServerPos = Math.max(0, Number(data.position !== undefined ? data.position : (state.playback.position || 0)));
  // Compensate for one-way WS/API network transit latency while active audio is playing
  const netComp = nextPlaying ? Math.min(1.25, Math.max(0.0, Number(state.wsLatencySec || 0))) : 0.0;
  const durCap = Number(data.duration || state.playback.duration || 0);
  const nextPos = durCap > 0 ? Math.min(durCap, rawServerPos + netComp) : (rawServerPos + netComp);
  const nextToken = Number(data.playback_token !== undefined ? data.playback_token : (prevClock.playbackToken || 0));
  const trk = isFullState ? data.current_track : state.playback.current_track;
  const rad = isFullState ? data.radio_station : state.playback.radio_station;
  const nextTrackKey = trk
    ? `${trk.url || trk.title || ''}::${trk.author || ''}::${trk.is_radio ? 'radio' : 'track'}`
    : (rad ? `radio::${rad}` : '');

  const tokenChanged = (nextToken > 0 && prevClock.playbackToken > 0 && nextToken !== prevClock.playbackToken);
  const trackChanged = Boolean(nextTrackKey !== prevClock.trackKey);
  const jumpedBack = (prevClock.basePos > 6 && rawServerPos < 2.5 && Boolean(data.is_playing || !data.is_paused));
  const playStateChanged = (prevClock.playing !== nextPlaying);
  const currentInterpolated = getInterpolatedPlaybackSeconds();
  const signedDiff = nextPos - currentInterpolated;
  const absDrift = Math.abs(signedDiff);

  // Snap hard only on token/track/state transitions or major seek/jump (>0.85s); never yank backwards on minor network jitter
  if (tokenChanged || trackChanged || jumpedBack || playStateChanged || !nextPlaying || absDrift > 0.85) {
    state.playbackClock = {
      basePos: nextPos,
      anchorPerf: performance.now(),
      playing: nextPlaying,
      playbackToken: nextToken,
      trackKey: nextTrackKey
    };
    state.playback.position = nextPos;
  } else if (absDrift > 0.18) {
    // Micro-nudge (25% blend) keeps multi-minute playback dead locked without jarring snaps
    const blended = currentInterpolated + signedDiff * 0.25;
    state.playbackClock.basePos = blended;
    state.playbackClock.anchorPerf = performance.now();
    state.playbackClock.playbackToken = nextToken;
    state.playbackClock.trackKey = nextTrackKey;
  } else {
    state.playbackClock.playbackToken = nextToken;
    state.playbackClock.trackKey = nextTrackKey;
  }

  if (tokenChanged || jumpedBack) {
    state.lyrics.activeIndex = -1;
    state.lyrics.manualScrollPauseUntil = 0;
  }
  return { tokenChanged, jumpedBack, trackChanged, playStateChanged };
}

function applyPlaybackTick(tick) {
  if (!tick || typeof tick !== 'object') return;
  const prevPlayingState = Boolean(state.playback.is_playing && !state.playback.is_paused);
  if (tick.is_playing !== undefined) state.playback.is_playing = tick.is_playing;
  if (tick.is_paused !== undefined) state.playback.is_paused = tick.is_paused;
  if (tick.duration !== undefined && tick.duration > 0) state.playback.duration = tick.duration;
  if (tick.repeat_mode !== undefined) state.playback.repeat_mode = tick.repeat_mode;
  if (tick.playback_token !== undefined) state.playback.playback_token = tick.playback_token;
  if (tick.audio_started !== undefined) state.playback.audio_started = tick.audio_started;
  if (tick.prefetched_track !== undefined) state.playback.prefetched_track = tick.prefetched_track;

  const { tokenChanged, jumpedBack, playStateChanged } = syncPlaybackClockFromState(tick, false);
  const nextPlayingState = Boolean(state.playback.is_playing && !state.playback.is_paused);
  renderTimelineOnly();
  checkUpcomingTrackNotice();
  if (prevPlayingState !== nextPlayingState || playStateChanged) {
    renderBottomPlayer();
    renderSpotlightCard();
  }
  if (tokenChanged || jumpedBack || playStateChanged) {
    syncLyricsActiveLine(true);
    _updateLyricsRafLoopState();
  }
}

function startLocalPlaybackTicker() {
  if (state.localTicker) clearInterval(state.localTicker);
  let analyticsSubTicks = 0;
  state.localTicker = setInterval(() => {
    analyticsSubTicks = (analyticsSubTicks + 1) % 4;

    // 1. Unified single-clock timeline (locked to 20ms PCM frames + performance.now)
    if (state.playbackClock.playing) {
      state.playback.position = getInterpolatedPlaybackSeconds();
      renderTimelineOnly();
      checkUpcomingTrackNotice();
    } else {
      dismissUpcomingBanner();
    }

    // 2. Real-time Analytics Live 1-Second Sync with Discord Voice
    if (analyticsSubTicks === 0 && state.currentView === 'analytics' && state.currentUser) {
      tickAnalyticsEverySecond();
    }
  }, 250);
}

function checkUpcomingTrackNotice() {
  const banner = document.getElementById('upcoming-track-banner');
  if (!banner) return;
  if (!state.playback.is_playing || state.playback.is_paused || !state.playback.duration || state.playback.duration < 15) {
    banner.classList.add('hidden');
    return;
  }

  const remaining = state.playback.duration - state.playback.position;
  if (remaining <= 10 && remaining > 0) {
    const countdownEl = document.getElementById('upcoming-countdown');
    const secsLeft = Math.max(1, Math.min(10, Math.ceil(remaining)));
    if (countdownEl) countdownEl.innerText = secsLeft;

    const titleEl = document.getElementById('upcoming-track-title');
    const artistEl = document.getElementById('upcoming-track-artist');
    const sourceEl = document.getElementById('upcoming-track-source');
    const imgEl = document.getElementById('upcoming-track-img');

    const nextTrack = (state.playback.queue && state.playback.queue[0]) || null;
    const pref = state.playback.prefetched_track || null;
    const curReq = state.playback.current_track && (state.playback.current_track.requested_by_name || state.playback.current_track.requested_by);

    if (nextTrack) {
      const nextReq = nextTrack.requested_by_name || nextTrack.requested_by || curReq || 'Listener';
      if (titleEl) titleEl.innerText = nextTrack.title || nextTrack.clean_title || 'Queued Track';
      if (artistEl) artistEl.innerText = nextTrack.author || 'Next Track';
      if (sourceEl) sourceEl.innerText = nextTrack.is_autoplay ? 'Smart AutoPlay' : `By ${nextReq}`;
      if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(nextTrack.thumbnail));
      banner.classList.remove('hidden');
    } else if (state.playback.autoplay) {
      if (pref && pref.title) {
        const prefReq = pref.requested_by_name || curReq || 'Audia AI';
        if (titleEl) titleEl.innerText = pref.title;
        if (artistEl) artistEl.innerText = pref.author || 'Smart AutoPlay';
        if (sourceEl) sourceEl.innerText = `Smart AutoPlay • ${prefReq}`;
        if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(pref.thumbnail));
      } else {
        if (titleEl) titleEl.innerText = 'Selecting Next Track…';
        if (artistEl) artistEl.innerText = curReq ? `Smart AutoPlay for ${curReq}` : 'Matching your taste profile';
        if (sourceEl) sourceEl.innerText = 'Smart AutoPlay';
        if (imgEl) setArtworkSmooth(imgEl, DEFAULT_LOGO);
      }
      banner.classList.remove('hidden');
    } else {
      banner.classList.add('hidden');
    }
  } else {
    banner.classList.add('hidden');
  }
}

function dismissUpcomingBanner() {
  const banner = document.getElementById('upcoming-track-banner');
  if (banner) banner.classList.add('hidden');
}

function tickAnalyticsEverySecond() {
  state.analyticsTickCount = (state.analyticsTickCount || 0) + 1;
  const isLive = state.analyticsLiveActive || (state.playback && state.playback.is_playing && !state.playback.is_paused);

  if (isLive) {
    state.analyticsLiveSeconds = (state.analyticsLiveSeconds || 0) + 1;
    const totalSec = (state.analyticsBaseSeconds || 0) + state.analyticsLiveSeconds;
    const totalHoursEl = document.getElementById('analytics-total-hours');
    if (totalHoursEl) {
      const hrs = Math.floor(totalSec / 3600);
      const mins = Math.floor((totalSec % 3600) / 60);
      const secs = totalSec % 60;
      if (hrs > 0) {
        totalHoursEl.innerHTML = `${hrs}h ${mins}m <span class="text-xs text-emerald-400 font-mono">${secs}s</span>`;
      } else {
        totalHoursEl.innerHTML = `${mins}m <span class="text-xs text-emerald-400 font-mono">${secs}s</span>`;
      }
    }

    const liveClockEl = document.getElementById('analytics-live-clock');
    if (liveClockEl) {
      liveClockEl.innerText = formatDuration(state.playback.position || state.analyticsLiveSeconds);
    }
  }

  // Resync silently from backend every 5 seconds
  if (state.analyticsTickCount % 5 === 0) {
    fetchAnalyticsSilently();
  }
}

async function fetchAnalyticsSilently() {
  if (state.currentView !== 'analytics' || !state.currentUser) return;
  try {
    const gidParam = state.activeGuildId ? `&guild_id=${state.activeGuildId}` : '';
    const res = await fetch(`/api/analytics?timeframe=${state.analyticsTimeframe}${gidParam}`);
    if (res.ok) {
      const data = await res.json();
      state.analyticsBaseSeconds = (data.total_seconds || 0) - (data.live_elapsed || 0);
      state.analyticsLiveActive = data.live_active;
      if (data.live_active) {
        state.analyticsLiveSeconds = data.live_elapsed || 0;
        const banner = document.getElementById('analytics-live-banner');
        if (banner) {
          banner.classList.remove('hidden');
          banner.classList.add('flex');
          if (data.live_track) {
            const titleEl = document.getElementById('analytics-live-title');
            const artistEl = document.getElementById('analytics-live-artist');
            const artEl = document.getElementById('analytics-live-art');
            const serverEl = document.getElementById('analytics-live-server');
            if (titleEl) titleEl.innerText = data.live_track.title;
            if (artistEl) artistEl.innerText = `${data.live_track.author || 'Artist'} • ${data.live_channel_name || 'Voice'}`;
            if (artEl) {
              artEl.onerror = () => { artEl.onerror = null; artEl.src = DEFAULT_LOGO; };
              artEl.src = resolveArtUrl(data.live_track.thumbnail);
            }
            if (serverEl) serverEl.innerText = data.live_guild_name || 'Discord Server';
          }
        }
      }
      const totalTracksEl = document.getElementById('analytics-total-tracks');
      if (totalTracksEl && data.total_tracks !== undefined) totalTracksEl.innerText = data.total_tracks;
      const peakHourEl = document.getElementById('analytics-peak-hour');
      if (peakHourEl && data.peak_listening_hour) peakHourEl.innerText = data.peak_listening_hour;
    }
  } catch (e) {
    // silent catch
  }
}

function updatePlaybackState(data) {
  state.playback = Object.assign({}, state.playback, data);
  syncPlaybackClockFromState(data, true);
  const statLatency = document.getElementById('stat-latency');
  if (statLatency) {
    const lat = data.voice_latency || data.latency_ms;
    if (lat && data.connected) {
      statLatency.innerText = `${Math.round(lat)} ms`;
    } else if (data.connected === false) {
      statLatency.innerText = '-- ms';
    }
  }
  renderBottomPlayer();
  renderSpotlightCard();
  renderQueueDrawer();
  syncMobileFullPlayer();
  checkUpcomingTrackNotice();
  onPlaybackTrackUpdatedForLyrics();
  syncFiltersStateFromPlayback(data);
  const activeCover = data.current_track
    ? data.current_track.thumbnail
    : (data.active_radio_info && data.active_radio_info.favicon);
  applyDynamicCoverTheme(activeCover);
  initIcons();
}

function renderTimelineOnly() {
  const currentEl = document.getElementById('player-current-time');
  const totalEl = document.getElementById('player-total-time');
  const barEl = document.getElementById('player-progress-bar');
  const knobEl = document.getElementById('player-progress-knob');
  const mobileBarEl = document.getElementById('player-progress-bar-mobile');

  // Mobile Fullscreen Player elements
  const mfpCurrentEl = document.getElementById('mfp-current-time');
  const mfpTotalEl = document.getElementById('mfp-total-time');
  const mfpBarEl = document.getElementById('mfp-progress-bar');

  const livePos = getInterpolatedPlaybackSeconds();
  state.playback.position = livePos;
  const curFormatted = formatDuration(livePos);
  const totFormatted = state.playback.duration > 0 ? formatDuration(state.playback.duration) : 'LIVE';

  if (currentEl) currentEl.innerText = curFormatted;
  if (totalEl) totalEl.innerText = totFormatted;
  if (mfpCurrentEl) mfpCurrentEl.innerText = curFormatted;
  if (mfpTotalEl) mfpTotalEl.innerText = totFormatted;

  if (state.playback.duration > 0) {
    const pct = Math.min(100, Math.max(0, (livePos / state.playback.duration) * 100));
    if (barEl) barEl.style.width = `${pct}%`;
    if (knobEl) knobEl.style.left = `${pct}%`;
    if (mobileBarEl) mobileBarEl.style.width = `${pct}%`;
    if (mfpBarEl) mfpBarEl.style.width = `${pct}%`;
  } else {
    const defaultWidth = state.playback.is_playing ? '100%' : '0%';
    if (barEl) barEl.style.width = defaultWidth;
    if (knobEl) knobEl.style.left = defaultWidth;
    if (mobileBarEl) mobileBarEl.style.width = defaultWidth;
    if (mfpBarEl) mfpBarEl.style.width = defaultWidth;
  }
}

function renderBottomPlayer() {
  const track = state.playback.current_track;
  const titleEl = document.getElementById('player-track-title');
  const artistEl = document.getElementById('player-track-artist');
  const imgEl = document.getElementById('player-track-img');
  const playPauseIcon = document.getElementById('icon-playpause');
  const playPauseIconMobile = document.getElementById('icon-playpause-mobile');
  const volumeSlider = document.getElementById('player-volume-slider');
  const queueBadge = document.getElementById('player-queue-badge');
  const serverLabel = document.getElementById('player-server-label');

  if (track) {
    if (titleEl) titleEl.innerText = track.title;
    if (artistEl) artistEl.innerText = track.author || (track.is_radio ? 'Live Radio Stream' : 'SyncInk Platform');
    if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(track.thumbnail));
  } else if (state.playback.radio_station) {
    if (titleEl) titleEl.innerText = state.playback.radio_station;
    if (artistEl) artistEl.innerText = '24/7 Continuous Live Radio';
    if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(state.playback.active_radio_info && state.playback.active_radio_info.favicon));
  } else {
    if (titleEl) titleEl.innerText = 'Nothing is playing';
    if (artistEl) artistEl.innerText = 'Select a server or start with /play';
    if (imgEl) setArtworkSmooth(imgEl, DEFAULT_LOGO);
  }

  // Play/Pause icon toggle (both desktop & mobile)
  const isPlaying = state.playback.is_playing && !state.playback.is_paused;
  if (playPauseIcon) {
    swapLucideIcon(playPauseIcon, isPlaying ? 'pause' : 'play');
  }
  if (playPauseIconMobile) {
    swapLucideIcon(playPauseIconMobile, isPlaying ? 'pause' : 'play');
  }

  if (volumeSlider) volumeSlider.value = state.playback.volume;
  if (queueBadge) queueBadge.innerText = `Queue (${state.playback.queue_size || state.playback.queue.length})`;
  if (serverLabel) serverLabel.innerText = state.playback.server_name || 'Server';

  // Loop button styling
  const loopBtn = document.getElementById('player-btn-loop');
  if (loopBtn) {
    if (state.playback.repeat_mode !== 'off') {
      loopBtn.className = 'text-brand-secondary p-1 font-bold';
    } else {
      loopBtn.className = 'text-[#9E9EAD] hover:text-white p-1';
    }
  }

  // Autoplay toggle button state
  const apBtn = document.getElementById('audia-autoplay-toggle-btn');
  if (apBtn) {
    if (state.playback.autoplay) {
      apBtn.className = 'px-5 py-2 rounded-xl text-xs font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 hover:bg-emerald-500/30 transition-all';
      apBtn.innerText = 'AutoPlay Active ✓';
    } else {
      apBtn.className = 'px-5 py-2 rounded-xl text-xs font-bold bg-brand-primary text-white hover:bg-purple-600 transition-all';
      apBtn.innerText = 'Enable AutoPlay';
    }
  }

  renderTimelineOnly();
  syncMobileFullPlayer();
}

function openMobileFullPlayer() {
  closeLyricsPanel();
  const mfp = document.getElementById('mobile-full-player');
  if (!mfp) return;
  syncMobileFullPlayer();
  mfp.classList.remove('hidden');
  syncLyricsActiveLine(true);
  _updateLyricsRafLoopState();
  initIcons(mfp);
}

function closeMobileFullPlayer() {
  const mfp = document.getElementById('mobile-full-player');
  if (mfp) mfp.classList.add('hidden');
  _updateLyricsRafLoopState();
}

function syncMobileFullPlayer() {
  const track = state.playback.current_track;
  const titleEl = document.getElementById('mfp-track-title');
  const artistEl = document.getElementById('mfp-track-artist');
  const imgEl = document.getElementById('mfp-track-img');
  const backdropEl = document.getElementById('mfp-backdrop-img');
  const miniArtEl = document.getElementById('mfp-lyrics-mini-art');
  const miniTitleEl = document.getElementById('mfp-lyrics-mini-title');
  const miniArtistEl = document.getElementById('mfp-lyrics-mini-artist');
  const playPauseIcon = document.getElementById('icon-mfp-playpause');
  const serverLabel = document.getElementById('mfp-server-label');

  let resolvedArt = DEFAULT_LOGO;
  let resolvedTitle = 'Nothing is playing';
  let resolvedArtist = 'Select a server or /play';

  if (track) {
    resolvedTitle = track.title;
    resolvedArtist = track.author || 'Artist';
    resolvedArt = resolveArtUrl(track.thumbnail);
  } else if (state.playback.radio_station) {
    resolvedTitle = state.playback.radio_station;
    resolvedArtist = '24/7 Live Radio';
    resolvedArt = resolveArtUrl(state.playback.active_radio_info && state.playback.active_radio_info.favicon);
  }

  if (titleEl) titleEl.innerText = resolvedTitle;
  if (artistEl) artistEl.innerText = resolvedArtist;
  if (imgEl) setArtworkSmooth(imgEl, resolvedArt);
  if (backdropEl) setArtworkSmooth(backdropEl, resolvedArt);
  if (miniArtEl) setArtworkSmooth(miniArtEl, resolvedArt);
  if (miniTitleEl) miniTitleEl.innerText = resolvedTitle;
  if (miniArtistEl) miniArtistEl.innerText = resolvedArtist;

  const isPlaying = state.playback.is_playing && !state.playback.is_paused;
  if (playPauseIcon) {
    swapLucideIcon(playPauseIcon, isPlaying ? 'pause' : 'play');
  }
  const srv = state.servers.find(s => String(s.id) === String(state.activeGuildId));
  if (serverLabel) serverLabel.innerText = state.playback.server_name || (srv ? srv.name : 'Discord Server');
}

function renderSpotlightCard() {
  const titleEl = document.getElementById('spotlight-track-title');
  const artistEl = document.getElementById('spotlight-track-artist');
  const imgEl = document.getElementById('spotlight-track-img');
  const playBtnText = document.getElementById('spotlight-play-btn-text');
  const statusLabel = document.getElementById('spotlight-status-label');

  const track = state.playback.current_track;
  if (track) {
    if (titleEl) titleEl.innerText = track.title;
    if (artistEl) artistEl.innerText = `${track.author || 'Artist'} • ${state.playback.channel_name || 'Voice Channel'}`;
    if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(track.thumbnail));
    if (statusLabel) statusLabel.innerText = state.playback.is_paused ? 'Paused' : 'Live On Discord';
    if (playBtnText) playBtnText.innerText = state.playback.is_paused ? 'Resume' : 'Pause';
  } else if (state.playback.radio_station) {
    if (titleEl) titleEl.innerText = state.playback.radio_station;
    if (artistEl) artistEl.innerText = `Live Worldwide Radio • ${state.playback.channel_name || 'Voice Channel'}`;
    if (imgEl) setArtworkSmooth(imgEl, resolveArtUrl(state.playback.active_radio_info && state.playback.active_radio_info.favicon));
    if (statusLabel) statusLabel.innerText = '24/7 Live Radio';
    if (playBtnText) playBtnText.innerText = state.playback.is_paused ? 'Resume' : 'Pause';
  } else {
    if (titleEl) titleEl.innerText = 'Music is currently idle';
    if (artistEl) artistEl.innerText = 'Select a station or enter any song name above to start listening';
    if (imgEl) setArtworkSmooth(imgEl, DEFAULT_LOGO);
    if (statusLabel) statusLabel.innerText = 'Ready';
    if (playBtnText) playBtnText.innerText = 'Play Lo-Fi';
  }
}

function renderQueueDrawer() {
  const listEl = document.getElementById('queue-drawer-list');
  if (!listEl) return;
  listEl.innerHTML = '';

  // Current playing header card in drawer
  if (state.playback.current_track) {
    const curr = state.playback.current_track;
    const currDiv = document.createElement('div');
    currDiv.className = 'p-3 rounded-2xl bg-brand-primary/10 border border-brand-primary/30 mb-2';
    currDiv.innerHTML = `
      <div class="flex items-center gap-3">
        <img src="${resolveArtUrl(curr.thumbnail)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-10 h-10 rounded-xl object-cover shrink-0">
        <div class="min-w-0 flex-1">
          <span class="text-[10px] font-bold text-brand-secondary uppercase tracking-wider">Now Playing</span>
          <p class="font-bold text-xs text-white truncate">${escapeHtml(curr.title)}</p>
          <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(curr.author || 'Artist')}</p>
        </div>
      </div>
    `;
    listEl.appendChild(currDiv);
  }

  // AutoPlay Up Next Prediction Card
  if (state.playback.autoplay && (state.playback.prefetched_track || state.playback.autoplay_meta)) {
    const pref = state.playback.prefetched_track;
    const meta = state.playback.autoplay_meta;
    const apDiv = document.createElement('div');
    apDiv.className = 'p-3 rounded-2xl bg-[#1b1926] border border-brand-primary/35 mb-2';
    apDiv.innerHTML = `
      <div class="flex items-center gap-2 mb-1.5">
        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="#B9A2F2" stroke-width="1.75" stroke-linecap="round"><path d="M3 10v0M6.5 7v6M10 4v12M13.5 6.5v7M17 8.5v3"/></svg>
        <span class="text-[10px] font-semibold text-brand-secondary uppercase tracking-wider">Audia AI AutoPlay Up Next</span>
      </div>
      <p class="font-bold text-xs text-white truncate">${pref ? escapeHtml(pref.title) : 'Smart Selection'}</p>
      <p class="text-[11px] text-[#9E9EAD] truncate">${pref ? escapeHtml(pref.author) : 'Diverse Match'}</p>
      ${meta && meta.reason ? `<p class="text-[10px] text-brand-secondary/80 mt-1 italic leading-tight">"${escapeHtml(meta.reason)}"</p>` : ''}
    `;
    listEl.appendChild(apDiv);
  }

  // Queue tracks
  if (!state.playback.queue || state.playback.queue.length === 0) {
    if (!state.playback.current_track) {
      listEl.innerHTML += '<div class="text-center py-10 text-[#6B6A78] text-xs">No upcoming tracks in queue.<br>Use <code>/play</code> in Discord or search above.</div>';
    }
    return;
  }

  state.playback.queue.forEach((t, i) => {
    const div = document.createElement('div');
    div.className = 'flex items-center gap-3 p-2.5 rounded-xl bg-brand-surface/70 border border-brand-border/30 hover:border-brand-primary/50 text-xs transition-colors';
    div.innerHTML = `
      <span class="font-mono text-[#6B6A78] w-4 text-center shrink-0">${i + 1}</span>
      <img src="${resolveArtUrl(t.thumbnail)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-9 h-9 rounded-lg object-cover shrink-0">
      <div class="min-w-0 flex-1">
        <p class="font-semibold text-white truncate">${escapeHtml(t.title)}</p>
        <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(t.author || 'Artist')}</p>
      </div>
      <span class="font-mono text-[11px] text-[#6B6A78] shrink-0">${t.formatted_duration || ''}</span>
      <button onclick="removeQueueTrack(${i})" class="text-[#9E9EAD] hover:text-rose-400 p-1" title="Remove">
        <i data-lucide="trash-2" class="w-3.5 h-3.5"></i>
      </button>
    `;
    listEl.appendChild(div);
  });
}

function toggleQueueDrawer() {
  const drawer = document.getElementById('queue-drawer');
  if (!drawer) return;
  const willOpen = drawer.classList.contains('translate-x-full');
  if (willOpen) closeLyricsPanel();
  drawer.classList.toggle('translate-x-full');
  initIcons();
}

// ------------------- 120FPS REAL-TIME SYNCHRONIZED LYRICS ENGINE -------------------
const _lyricsNodeCache = {
  desktop: [],
  mobile: [],
  renderedActiveIdx: -1,
  lastProgressStr: ''
};

function _getLyricsOffsetKey(trackKey) {
  return `syncink_lyric_offset::${trackKey || 'default'}`;
}

function _renderLyricsOffsetBadges() {
  const val = Number(state.lyrics.userOffsetSec || 0);
  const label = (val > 0 ? `+${val.toFixed(2).replace(/\.?0+$/, '')}s` : (val < 0 ? `${val.toFixed(2).replace(/\.?0+$/, '')}s` : '0.0s'));
  ['lyrics-offset-badge', 'mfp-lyrics-offset-badge'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerText = label;
  });
}

function loadLyricsOffsetForTrack(trackKey) {
  let offset = 0;
  try {
    const saved = localStorage.getItem(_getLyricsOffsetKey(trackKey));
    if (saved !== null) {
      const parsed = parseFloat(saved);
      if (Number.isFinite(parsed)) offset = Math.max(-15, Math.min(15, parsed));
    }
  } catch (_) {}
  state.lyrics.userOffsetSec = offset;
  _renderLyricsOffsetBadges();
}

function nudgeLyricsOffset(deltaSec) {
  const next = Math.max(-15, Math.min(15, Math.round(((state.lyrics.userOffsetSec || 0) + deltaSec) * 100) / 100));
  state.lyrics.userOffsetSec = next;
  try {
    localStorage.setItem(_getLyricsOffsetKey(state.lyrics.trackKey), String(next));
  } catch (_) {}
  _renderLyricsOffsetBadges();
  syncLyricsActiveLine(true);
}

function resetLyricsOffset() {
  state.lyrics.userOffsetSec = 0;
  try {
    localStorage.removeItem(_getLyricsOffsetKey(state.lyrics.trackKey));
  } catch (_) {}
  _renderLyricsOffsetBadges();
  syncLyricsActiveLine(true);
}

function _isLyricsVisualStageActive() {
  if (state.lyrics.open) return true;
  const mfp = document.getElementById('mobile-full-player');
  if (mfp && !mfp.classList.contains('hidden') && state.lyrics.mobileTab === 'lyrics') {
    return true;
  }
  return false;
}

function _lyricsRafStep() {
  state.lyrics.rafId = 0;
  if (!_isLyricsVisualStageActive() || !state.playbackClock.playing || !state.lyrics.found || !state.lyrics.synced || state.lyrics.manualQuery) {
    return;
  }
  syncLyricsActiveLine(false);
  state.lyrics.rafId = requestAnimationFrame(_lyricsRafStep);
}

function _updateLyricsRafLoopState() {
  const shouldRunRaf = Boolean(
    typeof requestAnimationFrame === 'function' &&
    _isLyricsVisualStageActive() &&
    state.playbackClock.playing &&
    state.lyrics.found &&
    state.lyrics.synced &&
    !state.lyrics.manualQuery
  );
  if (shouldRunRaf && !state.lyrics.rafId) {
    state.lyrics.rafId = requestAnimationFrame(_lyricsRafStep);
  } else if (!shouldRunRaf && state.lyrics.rafId) {
    cancelAnimationFrame(state.lyrics.rafId);
    state.lyrics.rafId = 0;
  }
}

function initLyricsSystem() {
  ['lyrics-panel-scroll', 'mfp-lyrics-lines'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    const pauseAuto = () => {
      if (!state.lyrics.synced || !state.lyrics.found) return;
      state.lyrics.manualScrollPauseUntil = performance.now() + 4500;
      updateLyricsResyncVisibility();
    };
    el.addEventListener('wheel', pauseAuto, { passive: true });
    el.addEventListener('touchstart', pauseAuto, { passive: true });
    el.addEventListener('touchmove', pauseAuto, { passive: true });
    el.addEventListener('click', (e) => {
      const lineEl = e.target && e.target.closest ? e.target.closest('.lyric-line[data-lyric-time]') : null;
      if (!lineEl || !state.lyrics.synced || state.lyrics.manualQuery) return;
      const tSec = parseFloat(lineEl.getAttribute('data-lyric-time'));
      if (!Number.isFinite(tSec) || !state.activeGuildId || !state.playback.current_track) return;
      if (state.playback.current_track.is_radio || state.playback.current_track.is_live) return;
      const targetPos = Math.max(0, tSec - Number(state.lyrics.userOffsetSec || 0));
      state.lyrics.manualScrollPauseUntil = 0;
      sendControlAction('seek', { position: targetPos });
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && state.lyrics.open) {
      closeLyricsPanel();
    }
  });

  // Low-overhead fallback interval (400ms) keeps spotlight lyric pill alive when drawer is closed;
  // whenever lyrics drawer or mobile lyrics view is open, native 120fps requestAnimationFrame takes over.
  if (state.lyrics.timer) clearInterval(state.lyrics.timer);
  state.lyrics.timer = setInterval(() => {
    if (!state.lyrics.rafId) {
      syncLyricsActiveLine(false);
      _updateLyricsRafLoopState();
    }
  }, 400);

  renderLyricsContainers();
}

function getInterpolatedPlaybackSeconds() {
  const dur = Number(state.playback.duration || 0);
  const elapsedSinceAnchor = state.playbackClock.playing
    ? Math.max(0, (performance.now() - state.playbackClock.anchorPerf) / 1000.0)
    : 0.0;
  let pos = Number(state.playbackClock.basePos || 0) + elapsedSinceAnchor;
  if (dur > 0) pos = Math.min(dur, pos);
  return Math.max(0, pos);
}

function onPlaybackTrackUpdatedForLyrics() {
  const track = state.playback.current_track;
  const radioName = state.playback.radio_station;
  const nextKey = track
    ? `${track.title || ''}::${track.author || ''}::${track.is_radio ? 'radio' : 'track'}`
    : (radioName ? `radio::${radioName}` : '');
  const nextToken = Number(state.playback.playback_token || 0);

  syncLyricsHeaderArtwork();

  if (state.lyrics.manualQuery) {
    return;
  }
  if (nextKey === state.lyrics.trackKey) {
    if (nextToken > 0 && nextToken !== state.lyrics.playbackToken) {
      state.lyrics.playbackToken = nextToken;
      state.lyrics.activeIndex = -1;
      _lyricsNodeCache.renderedActiveIdx = -1;
      state.lyrics.manualScrollPauseUntil = 0;
      syncLyricsActiveLine(true);
      _updateLyricsRafLoopState();
      return;
    }
    syncLyricsActiveLine(false);
    _updateLyricsRafLoopState();
    return;
  }

  state.lyrics.trackKey = nextKey;
  state.lyrics.playbackToken = nextToken;
  state.lyrics.activeIndex = -1;
  _lyricsNodeCache.renderedActiveIdx = -1;
  state.lyrics.manualScrollPauseUntil = 0;
  loadLyricsOffsetForTrack(nextKey);

  if (!nextKey) {
    state.lyrics.loading = false;
    state.lyrics.found = false;
    state.lyrics.synced = false;
    state.lyrics.is_radio = false;
    state.lyrics.lines = [];
    state.lyrics.plain_lines = [];
    state.lyrics.track_title = '';
    state.lyrics.artist_name = '';
    state.lyrics.message = 'Play any song via /play or the quick bar to unlock real-time glowing lyrics.';
    renderLyricsContainers();
    _updateLyricsRafLoopState();
    return;
  }

  if ((track && (track.is_radio || track.platform === 'radio')) || (!track && radioName)) {
    state.lyrics.loading = false;
    state.lyrics.found = false;
    state.lyrics.synced = false;
    state.lyrics.is_radio = true;
    state.lyrics.lines = [];
    state.lyrics.plain_lines = [];
    state.lyrics.track_title = track ? track.title : radioName;
    state.lyrics.artist_name = track ? (track.author || '24/7 Live Radio') : '24/7 Live Radio';
    state.lyrics.message = 'Synchronized lyrics are unavailable for live 24/7 radio streams. Use the search icon above to look up any song manually.';
    renderLyricsContainers();
    _updateLyricsRafLoopState();
    return;
  }

  fetchLyricsForTrack({
    title: track.title || '',
    author: track.author || '',
    duration: Number(track.duration || 0),
    guildId: state.activeGuildId
  });
}

function syncLyricsHeaderArtwork() {
  const track = state.playback.current_track;
  const art = track
    ? resolveArtUrl(track.thumbnail)
    : (state.playback.radio_station ? resolveArtUrl(state.playback.active_radio_info && state.playback.active_radio_info.favicon) : DEFAULT_LOGO);
  const title = state.lyrics.manualQuery
    ? (state.lyrics.track_title || state.lyrics.manualQuery)
    : (track ? track.title : (state.playback.radio_station || 'Real-Time Lyrics'));
  const artist = state.lyrics.manualQuery
    ? (state.lyrics.artist_name || 'Manual Lyrics Lookup')
    : (track ? (track.author || 'Artist') : (state.playback.radio_station ? '24/7 Live Radio' : 'Play any track or search below'));

  const artIds = ['lyrics-panel-art', 'lyrics-backdrop-art', 'lyrics-theatre-cover'];
  artIds.forEach(id => {
    const el = document.getElementById(id);
    if (el) setArtworkSmooth(el, art);
  });

  const panelTitle = document.getElementById('lyrics-panel-title');
  const panelArtist = document.getElementById('lyrics-panel-artist');
  const theatreTitle = document.getElementById('lyrics-theatre-title');
  const theatreArtist = document.getElementById('lyrics-theatre-artist');
  const theatreSource = document.getElementById('lyrics-theatre-source');

  if (panelTitle) panelTitle.innerText = title;
  if (panelArtist) panelArtist.innerText = artist;
  if (theatreTitle) theatreTitle.innerText = title;
  if (theatreArtist) theatreArtist.innerText = artist;
  if (theatreSource) {
    theatreSource.innerText = state.lyrics.found
      ? `${state.lyrics.source || 'LRCLIB'} • ${state.lyrics.synced ? 'Time-Synced LRC' : 'Full Lyrics'}`
      : 'SyncInk Lyrics Engine';
  }
}

async function fetchLyricsForTrack({ title = '', author = '', duration = 0, guildId = null, isManual = false }) {
  state.lyrics.loading = true;
  state.lyrics.found = false;
  state.lyrics.synced = false;
  state.lyrics.lines = [];
  state.lyrics.plain_lines = [];
  state.lyrics.activeIndex = -1;
  _lyricsNodeCache.renderedActiveIdx = -1;
  state.lyrics.message = '';
  renderLyricsContainers();

  try {
    const params = new URLSearchParams();
    if (title) params.set('title', title);
    if (author) params.set('artist', author);
    if (duration > 0) params.set('duration', String(Math.round(duration)));
    if (guildId && !isManual) params.set('guild_id', String(guildId));

    const res = await fetch(`/api/lyrics?${params.toString()}`, { cache: 'no-store' });
    const data = await res.json();

    // Prevent stale async response from overwriting newer track
    if (!isManual) {
      const currentTrack = state.playback.current_track;
      const curTitle = currentTrack ? (currentTrack.title || '') : '';
      if (title && curTitle && curTitle !== title) return;
    }

    state.lyrics.loading = false;
    state.lyrics.found = Boolean(data.found);
    state.lyrics.synced = Boolean(data.synced);
    state.lyrics.instrumental = Boolean(data.instrumental);
    state.lyrics.is_radio = Boolean(data.is_radio);
    state.lyrics.track_title = data.track_title || title;
    state.lyrics.artist_name = data.artist_name || author;
    state.lyrics.source = data.source || '';
    state.lyrics.lines = Array.isArray(data.lines) ? data.lines : [];
    state.lyrics.plain_lines = Array.isArray(data.plain_lines) ? data.plain_lines : [];
    state.lyrics.message = data.message || '';
    state.lyrics.activeIndex = -1;
    _lyricsNodeCache.renderedActiveIdx = -1;

    syncLyricsHeaderArtwork();
    renderLyricsContainers();
    syncLyricsActiveLine(true);
    _updateLyricsRafLoopState();
  } catch (err) {
    state.lyrics.loading = false;
    state.lyrics.found = false;
    state.lyrics.message = 'Unable to reach lyrics service right now.';
    renderLyricsContainers();
    _updateLyricsRafLoopState();
  }
}

function renderLyricsContainers() {
  const desktopContainer = document.getElementById('lyrics-panel-scroll');
  const mobileContainer = document.getElementById('mfp-lyrics-lines');
  const badge = document.getElementById('lyrics-sync-badge');
  const mfpPill = document.getElementById('mfp-lyrics-sync-pill');
  const readyDot = document.getElementById('lyrics-ready-dot');
  const mfpIndicator = document.getElementById('mfp-sync-indicator');

  const isSynced = Boolean(state.lyrics.found && state.lyrics.synced && !state.lyrics.manualQuery);
  if (badge) {
    if (state.lyrics.found) {
      badge.classList.remove('hidden');
      badge.innerText = state.lyrics.synced ? (state.lyrics.manualQuery ? 'LRC' : 'LIVE SYNC') : 'LYRICS';
    } else {
      badge.classList.add('hidden');
    }
  }
  if (mfpPill) {
    if (state.lyrics.loading) mfpPill.innerText = 'LOADING';
    else if (state.lyrics.found && state.lyrics.synced) mfpPill.innerText = 'LIVE SYNC';
    else if (state.lyrics.found) mfpPill.innerText = 'LYRICS';
    else mfpPill.innerText = state.lyrics.is_radio ? 'RADIO' : 'IDLE';
  }
  if (readyDot) readyDot.classList.toggle('hidden', !isSynced);
  if (mfpIndicator) mfpIndicator.classList.toggle('hidden', !isSynced);

  let html = '';
  if (state.lyrics.loading) {
    html = `
      <div class="space-y-4 py-8">
        <div class="skeleton h-6 w-3/4"></div>
        <div class="skeleton h-7 w-5/6"></div>
        <div class="skeleton h-6 w-2/3"></div>
        <div class="skeleton h-7 w-4/5"></div>
        <div class="skeleton h-6 w-1/2"></div>
      </div>
    `;
  } else if (!state.lyrics.found) {
    const emptyMsg = state.lyrics.message
      || (state.lyrics.instrumental
        ? 'This track is marked instrumental — enjoy the audio vibes!'
        : (state.lyrics.trackKey || state.lyrics.manualQuery
          ? 'No synchronized lyrics found for this track yet.'
          : 'Play a song via /play or search to watch live glowing lyrics sync with the beat.'));
    html = `
      <div class="h-full min-h-[260px] flex flex-col items-center justify-center text-center px-4 py-10">
        <div class="w-12 h-12 rounded-2xl bg-brand-primary/15 border border-brand-primary/35 flex items-center justify-center mb-3 text-brand-secondary">
          <i data-lucide="mic-2" class="w-5 h-5"></i>
        </div>
        <p class="text-sm font-bold text-white mb-1">${escapeHtml(state.lyrics.track_title || 'Synchronized Lyrics')}</p>
        <p class="text-xs text-[#9E9EAD] max-w-xs leading-relaxed">${escapeHtml(emptyMsg)}</p>
      </div>
    `;
  } else if (state.lyrics.synced && state.lyrics.lines.length > 0) {
    html = state.lyrics.lines.map((ln, idx) => {
      const txt = ln.text === '♪' ? '♪  •  •  •' : ln.text;
      return `<div class="lyric-line text-lg md:text-[21px] cursor-pointer select-text" data-lyric-idx="${idx}" data-lyric-time="${ln.time}">${escapeHtml(txt)}</div>`;
    }).join('');
    html += `<div class="pt-6 pb-8 text-[11px] font-mono text-[#6B6A78] px-3.5">Source: ${escapeHtml(state.lyrics.source || 'LRCLIB')} • Tap any line to jump</div>`;
  } else {
    html = state.lyrics.plain_lines.map((txt, idx) =>
      `<div class="lyric-line lyric-plain text-base md:text-lg select-text" data-lyric-idx="${idx}">${escapeHtml(txt)}</div>`
    ).join('');
    html += `<div class="pt-6 pb-8 text-[11px] font-mono text-[#6B6A78] px-3.5">Static Lyrics • Source: ${escapeHtml(state.lyrics.source || 'LRCLIB')}</div>`;
  }

  if (desktopContainer) desktopContainer.innerHTML = html;
  if (mobileContainer) mobileContainer.innerHTML = html;

  _lyricsNodeCache.desktop = desktopContainer ? Array.from(desktopContainer.querySelectorAll('.lyric-line[data-lyric-idx]')) : [];
  _lyricsNodeCache.mobile = mobileContainer ? Array.from(mobileContainer.querySelectorAll('.lyric-line[data-lyric-idx]')) : [];
  _lyricsNodeCache.renderedActiveIdx = -1;
  _lyricsNodeCache.lastProgressStr = '';

  updateLyricsLiveBadges(-1);
  updateLyricsResyncVisibility();
  initIcons(desktopContainer || mobileContainer);
}

function _findActiveLyricIndex(lines, checkTime) {
  let lo = 0;
  let hi = lines.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].time <= checkTime) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

function syncLyricsActiveLine(forceScroll = false) {
  if (!state.lyrics.found || !state.lyrics.synced || !state.lyrics.lines.length || state.lyrics.manualQuery) {
    updateLyricsLiveBadges(-1);
    return;
  }

  // Add subtle +0.16s visual reading anticipation + any user-adjusted per-song offset
  const rawPos = getInterpolatedPlaybackSeconds();
  const effectivePos = Math.max(0, rawPos + Number(state.lyrics.userOffsetSec || 0));
  const checkTime = effectivePos + 0.16;
  const lines = state.lyrics.lines;
  const activeIdx = _findActiveLyricIndex(lines, checkTime);

  const prevRendered = _lyricsNodeCache.renderedActiveIdx;
  const idxChanged = (activeIdx !== state.lyrics.activeIndex || activeIdx !== prevRendered);
  state.lyrics.activeIndex = activeIdx;

  // Update GPU scaleX progress (--lyric-progress) seamlessly at 120fps
  let progressVal = 0.08;
  if (activeIdx >= 0) {
    const startT = Number(lines[activeIdx].time || 0);
    const nextT = (activeIdx + 1 < lines.length) ? Number(lines[activeIdx + 1].time) : (startT + 4.5);
    const span = Math.max(0.4, nextT - startT);
    progressVal = Math.min(1.0, Math.max(0.06, (effectivePos - startT) / span));
  }
  const progressStr = progressVal.toFixed(3);

  const targets = [
    { cid: 'lyrics-panel-scroll', nodes: _lyricsNodeCache.desktop },
    { cid: 'mfp-lyrics-lines', nodes: _lyricsNodeCache.mobile }
  ];

  const canAutoScroll = state.lyrics.autoScroll && (forceScroll || performance.now() > state.lyrics.manualScrollPauseUntil);

  for (let t = 0; t < targets.length; t++) {
    const container = document.getElementById(targets[t].cid);
    const nodes = targets[t].nodes;
    if (!container || !nodes || !nodes.length) continue;

    if (idxChanged || forceScroll) {
      if (forceScroll || Math.abs(activeIdx - prevRendered) > 1 || prevRendered < 0) {
        // Full O(N) pass only on track start / seek / force resync
        for (let i = 0; i < nodes.length; i++) {
          const n = nodes[i];
          const isAct = (i === activeIdx);
          const isPassed = (activeIdx >= 0 && i < activeIdx);
          if (n.classList.contains('lyric-active') !== isAct) n.classList.toggle('lyric-active', isAct);
          if (n.classList.contains('lyric-passed') !== isPassed) n.classList.toggle('lyric-passed', isPassed);
          if (!isAct) n.style.removeProperty('--lyric-progress');
        }
      } else {
        // O(1) differential swap: deactivate previous line cleanly, activate new line
        const prevNode = nodes[prevRendered];
        if (prevNode) {
          prevNode.classList.remove('lyric-active');
          prevNode.classList.add('lyric-passed');
          prevNode.style.removeProperty('--lyric-progress');
        }
        const nextNode = activeIdx >= 0 ? nodes[activeIdx] : null;
        if (nextNode) {
          nextNode.classList.remove('lyric-passed');
          nextNode.classList.add('lyric-active');
        }
      }

      if (canAutoScroll && container.clientHeight > 0) {
        if (activeIdx >= 0 && nodes[activeIdx]) {
          const targetEl = nodes[activeIdx];
          const centerTop = Math.max(0, targetEl.offsetTop - (container.clientHeight * 0.42) + (targetEl.clientHeight / 2));
          container.scrollTo({ top: centerTop, behavior: forceScroll ? 'auto' : 'smooth' });
        } else if (activeIdx < 0 && effectivePos < 2.0) {
          container.scrollTo({ top: 0, behavior: forceScroll ? 'auto' : 'smooth' });
        }
      }
    }

    if (activeIdx >= 0 && nodes[activeIdx] && (progressStr !== _lyricsNodeCache.lastProgressStr || idxChanged || forceScroll)) {
      nodes[activeIdx].style.setProperty('--lyric-progress', progressStr);
    }
  }

  _lyricsNodeCache.renderedActiveIdx = activeIdx;
  _lyricsNodeCache.lastProgressStr = progressStr;

  if (idxChanged || forceScroll) {
    updateLyricsLiveBadges(activeIdx);
  }
  updateLyricsResyncVisibility();
}

function updateLyricsLiveBadges(activeIdx) {
  const pill = document.getElementById('spotlight-live-lyric-pill');
  const pillText = document.getElementById('spotlight-live-lyric-text');
  const mfpPreview = document.getElementById('mfp-lyric-preview');
  const mfpPreviewText = document.getElementById('mfp-lyric-preview-text');

  const lines = state.lyrics.lines || [];
  let currentText = '';
  if (state.lyrics.found && state.lyrics.synced && activeIdx >= 0 && lines[activeIdx]) {
    currentText = lines[activeIdx].text === '♪' ? '♪ Instrumental' : lines[activeIdx].text;
  } else if (state.lyrics.found && state.lyrics.synced && lines.length > 0 && state.playback.is_playing) {
    currentText = lines[0].text === '♪' ? '♪ Intro...' : lines[0].text;
  }

  if (pill && pillText) {
    if (currentText && !state.lyrics.manualQuery) {
      if (pillText.innerText !== `♪ ${currentText}`) pillText.innerText = `♪ ${currentText}`;
      pill.classList.remove('hidden');
      pill.classList.add('inline-flex');
    } else {
      pill.classList.add('hidden');
      pill.classList.remove('inline-flex');
    }
  }

  if (mfpPreview && mfpPreviewText) {
    if (currentText && !state.lyrics.manualQuery) {
      if (mfpPreviewText.innerText !== `♪ ${currentText}`) mfpPreviewText.innerText = `♪ ${currentText}`;
      mfpPreview.classList.remove('hidden');
    } else {
      mfpPreview.classList.add('hidden');
    }
  }
}

function updateLyricsResyncVisibility() {
  const pausedByUser = state.lyrics.synced && state.lyrics.found && (
    !state.lyrics.autoScroll || performance.now() < state.lyrics.manualScrollPauseUntil
  );
  const desktopPill = document.getElementById('lyrics-resync-pill');
  const mobilePill = document.getElementById('mfp-lyrics-resync-btn');
  if (desktopPill) desktopPill.classList.toggle('hidden', !pausedByUser);
  if (mobilePill) mobilePill.classList.toggle('hidden', !pausedByUser);
}

function toggleLyricsPanel() {
  const panel = document.getElementById('lyrics-panel');
  if (!panel) return;
  const isClosed = panel.classList.contains('translate-x-full');
  if (isClosed) {
    const qDrawer = document.getElementById('queue-drawer');
    if (qDrawer) qDrawer.classList.add('translate-x-full');
    panel.classList.remove('translate-x-full');
    state.lyrics.open = true;
    const btn = document.getElementById('player-btn-lyrics');
    if (btn) btn.classList.add('border-brand-secondary/70', 'bg-brand-primary/20');
    syncLyricsHeaderArtwork();
    syncLyricsActiveLine(true);
    _updateLyricsRafLoopState();
  } else {
    closeLyricsPanel();
  }
}

function closeLyricsPanel() {
  const panel = document.getElementById('lyrics-panel');
  if (panel) {
    panel.classList.add('translate-x-full');
    panel.classList.remove('lyrics-theatre-mode');
  }
  state.lyrics.open = false;
  state.lyrics.expanded = false;
  const btn = document.getElementById('player-btn-lyrics');
  if (btn) btn.classList.remove('border-brand-secondary/70', 'bg-brand-primary/20');
  const icon = document.getElementById('lyrics-expand-icon');
  if (icon) swapLucideIcon(icon, 'maximize-2');
  _updateLyricsRafLoopState();
}

function toggleLyricsTheatreMode() {
  const panel = document.getElementById('lyrics-panel');
  if (!panel) return;
  state.lyrics.expanded = panel.classList.toggle('lyrics-theatre-mode');
  const icon = document.getElementById('lyrics-expand-icon');
  if (icon) swapLucideIcon(icon, state.lyrics.expanded ? 'minimize-2' : 'maximize-2');
  syncLyricsActiveLine(true);
}

function toggleLyricsAutoScroll() {
  state.lyrics.autoScroll = !state.lyrics.autoScroll;
  if (state.lyrics.autoScroll) {
    state.lyrics.manualScrollPauseUntil = 0;
  }
  const btn = document.getElementById('lyrics-autoscroll-btn');
  const icon = document.getElementById('lyrics-autoscroll-icon');
  if (btn) {
    btn.className = state.lyrics.autoScroll
      ? 'is-active p-2 rounded-xl border transition-colors'
      : 'p-2 rounded-xl text-[#9E9EAD] hover:text-white hover:bg-white/[0.06] border border-transparent transition-colors';
  }
  if (icon) swapLucideIcon(icon, state.lyrics.autoScroll ? 'lock' : 'unlock');
  updateLyricsResyncVisibility();
  if (state.lyrics.autoScroll) syncLyricsActiveLine(true);
}

function resumeLyricsAutoScroll() {
  state.lyrics.autoScroll = true;
  state.lyrics.manualScrollPauseUntil = 0;
  const btn = document.getElementById('lyrics-autoscroll-btn');
  const icon = document.getElementById('lyrics-autoscroll-icon');
  if (btn) btn.className = 'is-active p-2 rounded-xl border transition-colors';
  if (icon) swapLucideIcon(icon, 'lock');
  updateLyricsResyncVisibility();
  syncLyricsActiveLine(true);
}

function toggleLyricsSearchBar() {
  const bar = document.getElementById('lyrics-search-bar');
  const inp = document.getElementById('lyrics-search-input');
  if (!bar) return;
  const hidden = bar.classList.toggle('hidden');
  if (!hidden && inp) inp.focus();
}

function searchManualLyrics() {
  const inp = document.getElementById('lyrics-search-input');
  const q = inp ? inp.value.trim() : '';
  if (!q) return;
  state.lyrics.manualQuery = q;
  fetchLyricsForTrack({ title: q, isManual: true });
}

function resetLyricsToCurrentTrack() {
  const inp = document.getElementById('lyrics-search-input');
  if (inp) inp.value = '';
  state.lyrics.manualQuery = '';
  state.lyrics.trackKey = '';
  onPlaybackTrackUpdatedForLyrics();
}

function switchMobilePlayerTab(tab) {
  state.lyrics.mobileTab = tab === 'lyrics' ? 'lyrics' : 'artwork';
  const artView = document.getElementById('mfp-view-artwork');
  const lyrView = document.getElementById('mfp-view-lyrics');
  const btnArt = document.getElementById('mfp-tab-btn-artwork');
  const btnLyr = document.getElementById('mfp-tab-btn-lyrics');
  const quickBtn = document.getElementById('mfp-btn-lyrics-quick');

  const isLyr = state.lyrics.mobileTab === 'lyrics';
  if (artView) {
    artView.classList.toggle('hidden', isLyr);
    artView.classList.toggle('flex', !isLyr);
  }
  if (lyrView) {
    lyrView.classList.toggle('hidden', !isLyr);
    lyrView.classList.toggle('flex', isLyr);
  }
  if (btnArt) {
    btnArt.className = !isLyr
      ? 'mfp-tab-active px-3.5 py-1 rounded-full text-[11px] font-bold shadow-sm transition-colors'
      : 'px-3.5 py-1 rounded-full text-[11px] font-bold text-[#B8B7C7] hover:text-white transition-colors';
  }
  if (btnLyr) {
    btnLyr.className = isLyr
      ? 'mfp-tab-active px-3.5 py-1 rounded-full text-[11px] font-bold shadow-sm transition-colors flex items-center gap-1.5'
      : 'px-3.5 py-1 rounded-full text-[11px] font-bold text-[#B8B7C7] hover:text-white transition-colors flex items-center gap-1.5';
  }
  if (quickBtn) {
    quickBtn.className = isLyr ? 'text-white p-1' : 'text-[#9E9EAD] hover:text-white p-1';
  }
  if (isLyr) {
    syncLyricsActiveLine(true);
  }
  _updateLyricsRafLoopState();
}

function toggleMobilePlayerLyricsTab() {
  switchMobilePlayerTab(state.lyrics.mobileTab === 'lyrics' ? 'artwork' : 'lyrics');
}

// ------------------- PLAYER CONTROLS & COMMANDS -------------------
async function sendControlAction(action, payload = {}, options = {}) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to control playback!', 'warning');
    return false;
  }
  if (!state.activeGuildId) {
    showToast('Please select a Discord server first in the top bar!', 'warning');
    return false;
  }

  const toastKey = options.replaceKey || (action === 'play' ? 'playback-status' : '');
  if (options.pendingMessage) {
    showToast(options.pendingMessage, 'info', toastKey ? { replaceKey: toastKey } : {});
  }

  try {
    const res = await fetch(`/api/servers/${state.activeGuildId}/control`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign({ action }, payload))
    });
    const result = await readApiPayload(res, 'Could not complete playback command.');
    if (result.status === 401) {
      showToast('Authentication required. Please log in with Discord.', 'warning', toastKey ? { replaceKey: toastKey } : {});
      return false;
    }
    if (!result.ok) {
      const errMsg = result.error || (result.status === 403
        ? 'You do not have permission to control playback on this server.'
        : 'Could not complete playback command.');
      showToast(errMsg, 'error', toastKey ? { replaceKey: toastKey } : {});
      return false;
    }
    const data = result.data || {};
    if (data.success && data.state) {
      updatePlaybackState(data.state);
    }
    if (data.message || options.successMessage) {
      showToast(data.message || options.successMessage, 'success', toastKey ? { replaceKey: toastKey } : {});
    }
    return true;
  } catch (err) {
    console.error('Player action failed:', err);
    showToast(
      formatDashboardError(err, 'Could not complete playback command.'),
      'error',
      toastKey ? { replaceKey: toastKey } : {}
    );
    return false;
  }
}

function togglePlayPause() {
  if (!state.currentUser) {
    showToast('Please log in with Discord to control playback!', 'warning');
    return;
  }
  if (state.playback.is_playing && !state.playback.is_paused) {
    sendControlAction('pause');
  } else if (state.playback.is_paused) {
    sendControlAction('resume');
  } else {
    // If idle, quick start lo-fi
    tunePresetRadio('lofi');
  }
}

function controlPlayer(action) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to control playback!', 'warning');
    return;
  }
  sendControlAction(action);
}

function removeQueueTrack(index) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to modify queue!', 'warning');
    return;
  }
  sendControlAction('remove_track', { index });
}

function handleSeek(e) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to seek tracks!', 'warning');
    return;
  }
  const track = state.playback.current_track;
  if (state.playback.duration <= 0 || !track || track.is_radio || track.is_live) return;
  const bar = e.currentTarget;
  const rect = bar.getBoundingClientRect();
  const clickX = e.clientX - rect.left;
  const pct = Math.max(0, Math.min(1, clickX / rect.width));
  const targetSec = Math.floor(pct * state.playback.duration);
  state.playback.position = targetSec;
  state.playbackClock.basePos = targetSec;
  state.playbackClock.anchorPerf = performance.now();
  state.playbackClock.playing = false;
  state.lyrics.activeIndex = -1;
  renderTimelineOnly();
  syncLyricsActiveLine(true);
  sendControlAction('seek', { position: targetSec }, { replaceKey: 'playback-status' });
}

function changeVolume(val) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to adjust volume!', 'warning');
    return;
  }
  clearTimeout(state.debounceTimer);
  state.debounceTimer = setTimeout(() => {
    sendControlAction('volume', { volume: parseInt(val) });
  }, 100);
}

function toggleMute() {
  if (!state.currentUser) {
    showToast('Please log in with Discord to adjust volume!', 'warning');
    return;
  }
  const volumeSlider = document.getElementById('player-volume-slider');
  const iconVolume = document.getElementById('icon-volume');
  if (state.playback.volume > 0) {
    state.mutedBeforeVolume = state.playback.volume;
    changeVolume(0);
    if (volumeSlider) volumeSlider.value = 0;
    if (iconVolume) iconVolume.setAttribute('data-lucide', 'volume-x');
  } else {
    const restore = state.mutedBeforeVolume || 100;
    changeVolume(restore);
    if (volumeSlider) volumeSlider.value = restore;
    if (iconVolume) iconVolume.setAttribute('data-lucide', 'volume-2');
  }
  initIcons();
}

function cycleLoopMode() {
  if (!state.currentUser) {
    showToast('Please log in with Discord to set repeat mode!', 'warning');
    return;
  }
  const modes = ['off', 'track', 'queue'];
  const next = modes[(modes.indexOf(state.playback.repeat_mode) + 1) % modes.length];
  sendControlAction('loop', { mode: next });
  showToast(`Repeat mode: ${next.toUpperCase()}`, 'info');
}

function handleSearchInput(val) {
  clearTimeout(state.searchDebounceTimer);
  const dropdown = document.getElementById('search-suggestions-dropdown');
  if (!dropdown) return;
  const query = (val || '').trim();
  if (query.length < 2) {
    dropdown.classList.add('hidden');
    dropdown.innerHTML = '';
    return;
  }
  state.searchDebounceTimer = setTimeout(async () => {
    try {
      const res = await fetch(`/api/search/suggestions?q=${encodeURIComponent(query)}`);
      if (!res.ok) return;
      const data = await res.json();
      const suggestions = data.suggestions || [];
      dropdown.innerHTML = '';
      if (suggestions.length === 0) {
        dropdown.innerHTML = '<div class="p-3 text-center text-xs text-[#6B6A78]">No official lyrics-supported songs found</div>';
        dropdown.classList.remove('hidden');
        return;
      }
      suggestions.forEach(item => {
        const div = document.createElement('div');
        div.className = 'flex items-center gap-3 p-2.5 rounded-xl hover:bg-brand-surface-elevated cursor-pointer group transition-all';
        div.onclick = () => selectSearchSuggestion(item);
        const lyrBadge = item.lyrics_synced
          ? '<span class="text-[9px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded-md bg-brand-primary/25 border border-brand-primary/40 text-brand-secondary shrink-0">Synced</span>'
          : (item.has_lyrics
            ? '<span class="text-[9px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded-md bg-white/[0.06] border border-white/10 text-[#C8C7D8] shrink-0">Lyrics</span>'
            : '<span class="text-[9px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded-md bg-white/[0.04] text-[#8E8EA0] shrink-0">Official</span>');
        div.innerHTML = `
          <img src="${resolveArtUrl(item.thumbnail)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-10 h-10 rounded-lg object-cover border border-brand-border/40 shrink-0 shadow">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5 min-w-0">
              <p class="text-xs font-bold text-white group-hover:text-brand-secondary truncate transition-colors">${escapeHtml(item.title)}</p>
              ${lyrBadge}
            </div>
            <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(item.artist)}</p>
          </div>
          <span class="text-[10px] text-[#6B6A78] font-mono mr-1 shrink-0">${item.duration ? formatDuration(item.duration) : ''}</span>
          <button class="w-7 h-7 rounded-lg bg-brand-primary/20 text-brand-secondary group-hover:bg-brand-primary group-hover:text-white flex items-center justify-center transition-all shrink-0">
            <i data-lucide="play" class="w-3.5 h-3.5 fill-current"></i>
          </button>
        `;
        dropdown.appendChild(div);
      });
      initIcons();
      dropdown.classList.remove('hidden');
    } catch (e) {
      console.warn('Search suggestions error:', e);
    }
  }, 250);
}

function handleSearchFocus() {
  const input = document.getElementById('overview-quick-play-input');
  if (input && input.value.trim().length >= 2) {
    handleSearchInput(input.value);
  }
}

function selectSearchSuggestion(itemOrTitle, maybeArtist = '') {
  const isObj = itemOrTitle && typeof itemOrTitle === 'object';
  const title = isObj ? String(itemOrTitle.title || '') : String(itemOrTitle || '');
  const artist = isObj ? String(itemOrTitle.artist || '') : String(maybeArtist || '');
  const expectedDuration = isObj ? Number(itemOrTitle.duration || 0) : 0;
  const artwork = isObj ? String(itemOrTitle.thumbnail || '') : '';

  const input = document.getElementById('overview-quick-play-input');
  const isGeneric = !artist || ['Song Result', 'Music Result', 'Music Track', 'Song'].includes(artist.trim());
  const fullQuery = isGeneric ? title.trim() : `${title} ${artist}`.trim();
  if (input) input.value = fullQuery;
  const dropdown = document.getElementById('search-suggestions-dropdown');
  if (dropdown) dropdown.classList.add('hidden');
  sendControlAction('play', {
    query: fullQuery,
    title: title.trim(),
    artist: isGeneric ? '' : artist.trim(),
    expected_duration: expectedDuration > 0 ? expectedDuration : null,
    artwork: artwork && artwork.startsWith('http') ? artwork : '',
    prefer_official_music: true
  }, {
    replaceKey: 'playback-status',
    pendingMessage: `Starting "${title}" on Discord...`,
    successMessage: `Playing "${title}" on Discord`
  });
}

function triggerQuickPlay() {
  if (!state.currentUser) {
    showToast('Please log in with Discord to play music in a server!', 'warning');
    return;
  }
  const input = document.getElementById('overview-quick-play-input');
  const query = input.value.trim();
  if (!query) return;
  const dropdown = document.getElementById('search-suggestions-dropdown');
  if (dropdown) dropdown.classList.add('hidden');
  const isRawUrlOrRadio = /^https?:\/\//i.test(query) || /^radio:/i.test(query);
  sendControlAction('play', {
    query,
    prefer_official_music: !isRawUrlOrRadio
  }, {
    replaceKey: 'playback-status',
    pendingMessage: `Searching "${query}"...`
  }).then((ok) => {
    if (ok && input) input.value = '';
  });
}

function tunePresetRadio(stationId) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to stream radio in a server!', 'warning');
    return;
  }
  sendControlAction('play', { query: `radio:${stationId}` }, {
    replaceKey: 'playback-status',
    pendingMessage: `Tuning into ${stationId.toUpperCase()} Radio...`,
    successMessage: `Tuned into ${stationId.toUpperCase()} Radio`
  });
}

function toggleServerAutoplay() {
  if (!state.currentUser) {
    showToast('Please log in with Discord to toggle autoplay!', 'warning');
    return;
  }
  sendControlAction('autoplay', { enabled: !state.playback.autoplay });
}

async function toggleLikeCurrentTrack() {
  const track = state.playback.current_track;
  if (!track) {
    showToast('Nothing is currently playing to favorite!', 'warning');
    return;
  }
  try {
    await fetch('/api/library/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        item_type: 'song',
        item_id: track.url || track.title,
        title: track.title,
        subtitle: track.author || 'Artist',
        image_url: track.thumbnail,
        url: track.url
      })
    });
    // Send feedback to Audia AI engine
    await fetch('/api/audia/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'like',
        artist: track.author,
        track_title: track.title
      })
    });
    showToast(`Added "${track.title}" to My Library!`, 'success');
  } catch (err) {
    showToast('Failed to save favorite: ' + err, 'error');
  }
}

// ------------------- SERVER SELECTOR & SERVERS VIEW -------------------
async function loadServers() {
  const activeName = document.getElementById('active-server-name');
  const activeIcon = document.getElementById('active-server-icon');
  const dropdownList = document.getElementById('server-dropdown-list');

  if (!state.currentUser) {
    state.servers = [];
    state.activeGuildId = null;
    if (activeName) activeName.innerText = 'Login with Discord';
    if (activeIcon) activeIcon.src = DEFAULT_LOGO;
    if (dropdownList) {
      dropdownList.innerHTML = `
        <div class="p-4 text-center text-xs text-[#9E9EAD]">
          <i data-lucide="shield-lock" class="w-8 h-8 mx-auto mb-2 text-brand-secondary"></i>
          <p class="font-bold text-white mb-1">Login Required</p>
          <p class="mb-3 text-[11px] leading-relaxed">Sign in with your Discord account to see and manage your servers.</p>
          <a href="${BASE_PATH}/api/auth/discord/login" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold text-white bg-gradient-to-r from-brand-primary to-purple-600 hover:shadow-lg transition-all cursor-pointer">
            <i data-lucide="log-in" class="w-3.5 h-3.5"></i> Login with Discord
          </a>
        </div>
      `;
      initIcons();
    }
    const statGuilds = document.getElementById('stat-guilds');
    if (statGuilds) statGuilds.innerText = '0';
    const statListeners = document.getElementById('stat-listeners');
    if (statListeners) statListeners.innerText = '0';
    const statRadio = document.getElementById('stat-radio');
    if (statRadio) statRadio.innerText = '0';
    return;
  }

  try {
    const res = await fetch('/api/servers');
    if (res.status === 401) {
      state.servers = [];
      state.activeGuildId = null;
      if (activeName) activeName.innerText = 'Login with Discord';
      return;
    }
    const data = await res.json();
    state.servers = data.servers || [];

    if (dropdownList) dropdownList.innerHTML = '';

    if (state.servers.length > 0) {
      let savedGuildId = null;
      try {
        savedGuildId = localStorage.getItem('syncink_active_guild_id');
      } catch (e) {}

      if (savedGuildId && state.servers.find(s => String(s.id) === String(savedGuildId))) {
        state.activeGuildId = state.servers.find(s => String(s.id) === String(savedGuildId)).id;
      } else if (!state.activeGuildId || !state.servers.find(s => String(s.id) === String(state.activeGuildId))) {
        state.activeGuildId = state.servers[0].id;
      }

      state.servers.forEach(s => {
        const item = document.createElement('div');
        item.className = 'flex items-center gap-2.5 p-2 rounded-xl hover:bg-brand-surface-elevated cursor-pointer text-xs font-medium';
        item.onclick = () => selectServer(s.id);
        item.innerHTML = `
          <img src="${s.icon}" class="w-6 h-6 rounded-lg object-cover">
          <span class="truncate flex-1">${escapeHtml(s.name)}</span>
          ${s.connected ? '<span class="w-2 h-2 rounded-full bg-emerald-500"></span>' : ''}
        `;
        if (dropdownList) dropdownList.appendChild(item);
      });

      const active = state.servers.find(s => String(s.id) === String(state.activeGuildId)) || state.servers[0];
      selectServer(active.id, false);
    } else {
      state.activeGuildId = null;
      if (activeName) activeName.innerText = 'No Shared Servers';
      if (dropdownList) {
        dropdownList.innerHTML = `
          <div class="p-3 text-center text-xs text-[#9E9EAD]">
            <p class="mb-2">No servers found where both you and SyncInk Radio are present.</p>
            <a href="https://discord.com/oauth2/authorize?client_id=1500567606648897819&permissions=37055488&scope=bot%20applications.commands" target="_blank" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold text-white bg-brand-primary hover:bg-purple-600 transition-all">
              <i data-lucide="plus-circle" class="w-3.5 h-3.5"></i> Invite Bot
            </a>
          </div>
        `;
        initIcons();
      }
    }

    // Update Overview Stats
    const statGuilds = document.getElementById('stat-guilds');
    if (statGuilds) statGuilds.innerText = state.servers.length;
    let totalListeners = state.servers.reduce((acc, s) => acc + (s.listeners || 0), 0);
    const statListeners = document.getElementById('stat-listeners');
    if (statListeners) statListeners.innerText = totalListeners;

    const statRadio = document.getElementById('stat-radio');
    if (statRadio) {
      let activeRadioCount = state.servers.filter(s => s.radio_station).length;
      statRadio.innerText = activeRadioCount;
    }

    const statLatency = document.getElementById('stat-latency');
    if (statLatency) {
      const active = state.servers.find(s => String(s.id) === String(state.activeGuildId)) || state.servers[0];
      const lat = (active && (active.voice_latency || active.latency_ms)) || (state.servers.find(s => s.voice_latency || s.latency_ms)?.voice_latency);
      statLatency.innerText = (lat && active && active.connected) ? `${Math.round(lat)} ms` : '-- ms';
    }
  } catch (err) {
    console.warn('Servers load error:', err);
  }
}

function toggleServerDropdown() {
  const dd = document.getElementById('server-dropdown');
  if (dd) dd.classList.toggle('hidden');
}

function selectServer(guildId, fetchNow = true) {
  state.activeGuildId = guildId;
  try {
    localStorage.setItem('syncink_active_guild_id', String(guildId));
  } catch (e) {}

  const s = state.servers.find(srv => String(srv.id) === String(guildId));
  if (s) {
    const activeName = document.getElementById('active-server-name');
    const activeIcon = document.getElementById('active-server-icon');
    if (activeName) activeName.innerText = s.name;
    if (activeIcon) activeIcon.src = s.icon;
  }
  const dd = document.getElementById('server-dropdown');
  if (dd) dd.classList.add('hidden');
  subscribeToGuild(guildId);

  // If on a guild-dependent view, refresh data for this server
  if (fetchNow) {
    if (state.currentView === 'history') loadListeningHistory();
    else if (state.currentView === 'analytics') loadAnalytics();
    else if (state.currentView === 'overview') loadOverviewData();
    else if (state.currentView === 'filters') loadFiltersView();
  }
}

function loadServersView() {
  const container = document.getElementById('servers-full-list');
  if (!container) return;
  container.innerHTML = '';

  if (!state.currentUser) {
    container.innerHTML = `
      <div class="col-span-full glass-panel p-8 sm:p-12 rounded-3xl text-center border border-brand-primary/30 max-w-xl mx-auto my-8 space-y-4 shadow-2xl">
        <div class="w-16 h-16 rounded-2xl bg-brand-primary/20 border border-brand-primary/40 flex items-center justify-center mx-auto text-brand-secondary">
          <i data-lucide="shield-lock" class="w-8 h-8"></i>
        </div>
        <h3 class="text-xl sm:text-2xl font-bold text-white">Discord Login Required</h3>
        <p class="text-xs sm:text-sm text-[#9E9EAD] leading-relaxed">
          Please log in with your Discord account to see and manage the servers where you have music permissions.
        </p>
        <div class="pt-3">
          <a href="${BASE_PATH}/api/auth/discord/login" class="inline-flex items-center gap-2 px-6 py-3 rounded-xl text-xs sm:text-sm font-bold text-white bg-gradient-to-r from-brand-primary to-purple-600 hover:shadow-lg hover:shadow-brand-primary/30 transition-all cursor-pointer">
            <i data-lucide="log-in" class="w-4 h-4"></i> Login with Discord
          </a>
        </div>
      </div>
    `;
    initIcons();
    return;
  }

  if (state.servers.length === 0) {
    container.innerHTML = `
      <div class="col-span-full glass-panel p-8 sm:p-12 rounded-3xl text-center border border-brand-border/40 max-w-xl mx-auto my-8 space-y-4">
        <div class="w-16 h-16 rounded-2xl bg-brand-surface border border-brand-border/40 flex items-center justify-center mx-auto text-[#9E9EAD]">
          <i data-lucide="server-off" class="w-8 h-8"></i>
        </div>
        <h3 class="text-xl font-bold text-white">No Shared Servers Found</h3>
        <p class="text-xs text-[#9E9EAD] leading-relaxed">
          You don't share any servers with SyncInk Radio yet, or you don't have permissions to manage playback.
        </p>
        <div class="pt-3">
          <a href="https://discord.com/oauth2/authorize?client_id=1500567606648897819&permissions=37055488&scope=bot%20applications.commands" target="_blank" class="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-brand-secondary bg-brand-primary/20 border border-brand-primary/40 hover:bg-brand-primary hover:text-white transition-all">
            <i data-lucide="plus-circle" class="w-4 h-4"></i> Invite SyncInk Radio
          </a>
        </div>
      </div>
    `;
    initIcons();
    return;
  }

  state.servers.forEach(s => {
    const card = document.createElement('div');
    card.className = 'glass-panel p-5 rounded-2xl flex flex-col justify-between';
    card.innerHTML = `
      <div>
        <div class="flex items-center gap-3.5 mb-3">
          <img src="${s.icon}" class="w-12 h-12 rounded-2xl border border-brand-border/40 object-cover">
          <div class="min-w-0 flex-1">
            <h4 class="font-bold text-sm truncate">${escapeHtml(s.name)}</h4>
            <span class="inline-block mt-0.5 text-[10px] font-bold px-2 py-0.5 rounded-full badge-violet uppercase">${s.permission}</span>
          </div>
        </div>
        <div class="space-y-1.5 text-xs text-[#9E9EAD] mb-4">
          <p class="flex items-center justify-between">
            <span>Voice Status:</span>
            <span class="font-semibold ${s.connected ? 'text-emerald-400' : 'text-[#6B6A78]'}">${s.connected ? 'Streaming in ' + (s.voice_channel || 'Voice') : 'Idle'}</span>
          </p>
          <p class="flex items-center justify-between">
            <span>Listeners:</span>
            <span class="font-semibold text-white">${s.listeners || 0}</span>
          </p>
          ${s.current_track ? `<p class="truncate text-[11px] text-brand-secondary"><i data-lucide="music" class="w-3 h-3 inline"></i> ${escapeHtml(s.current_track)}</p>` : ''}
          ${s.radio_station ? `<p class="truncate text-[11px] text-purple-400"><i data-lucide="radio" class="w-3 h-3 inline"></i> ${escapeHtml(s.radio_station)}</p>` : ''}
        </div>
      </div>
      <div class="flex items-center gap-2 pt-2 border-t border-brand-border/20">
        <button onclick="selectServer('${s.id}')" class="flex-1 py-2 rounded-xl text-xs font-bold bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white transition-all">
          Connect Dashboard
        </button>
        ${s.can_manage ? `
          <button onclick="openServerSettings('${s.id}')" class="p-2 rounded-xl bg-brand-surface border border-brand-border/40 hover:text-white text-[#9E9EAD]" title="Server Settings">
            <i data-lucide="settings" class="w-4 h-4"></i>
          </button>
        ` : ''}
      </div>
    `;
    container.appendChild(card);
  });
  initIcons();
}

async function openServerSettings(guildId) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to view server settings!', 'warning');
    return;
  }
  try {
    const res = await fetch(`/api/servers/${guildId}/settings`);
    const result = await readApiPayload(res, 'Could not load server settings.');
    if (result.status === 401) {
      showToast('Authentication required. Please log in with Discord.', 'warning');
      return;
    }
    if (!result.ok) {
      showToast(result.error || 'Could not load server settings.', 'error');
      return;
    }
    const data = result.data || {};
    const card = document.getElementById('server-settings-card');
    if (!card) return;
    card.classList.remove('hidden');

    const s = state.servers.find(srv => srv.id === guildId);
    document.getElementById('settings-server-name').innerText = `${s ? s.name : 'Server'} Settings`;

    const chanSelect = document.getElementById('setting-music-channel');
    chanSelect.innerHTML = '<option value="">All Channels Allowed</option>';
    (data.available_channels || []).forEach(c => {
      chanSelect.innerHTML += `<option value="${c.id}" ${data.music_channel_id === c.id ? 'selected' : ''}>#${escapeHtml(c.name)}</option>`;
    });

    const voiceSelect = document.getElementById('setting-voice-channel');
    voiceSelect.innerHTML = '<option value="">Auto-Detect Non-Empty Voice</option>';
    (data.available_voice_channels || []).forEach(vc => {
      voiceSelect.innerHTML += `<option value="${vc.id}" ${data.default_voice_channel_id === vc.id ? 'selected' : ''}>🔊 ${escapeHtml(vc.name)}</option>`;
    });

    const roleSelect = document.getElementById('setting-dj-role');
    roleSelect.innerHTML = '<option value="">No DJ Role Restriction</option>';
    (data.available_roles || []).forEach(r => {
      roleSelect.innerHTML += `<option value="${r.id}" ${data.dj_role_id === r.id ? 'selected' : ''}>@${escapeHtml(r.name)}</option>`;
    });

    document.getElementById('setting-max-volume').value = data.max_volume || 100;
    document.getElementById('setting-max-vol-val').innerText = (data.max_volume || 100) + '%';
    document.getElementById('setting-autoplay').checked = Boolean(data.autoplay_enabled);
    document.getElementById('setting-247').checked = Boolean(data.is_247);
    document.getElementById('setting-announcements').checked = Boolean(data.announcements_enabled);
    document.getElementById('setting-playback-notifs').checked = Boolean(data.playback_notifications);

    card.scrollIntoView({ behavior: 'smooth' });
  } catch (err) {
    showToast('Failed to load settings: ' + err, 'error');
  }
}

function closeServerSettings() {
  const card = document.getElementById('server-settings-card');
  if (card) card.classList.add('hidden');
}

async function saveServerSettings() {
  if (!state.activeGuildId) return;
  const music_channel_id = document.getElementById('setting-music-channel').value;
  const default_voice_channel_id = document.getElementById('setting-voice-channel').value;
  const dj_role_id = document.getElementById('setting-dj-role').value;
  const max_volume = parseInt(document.getElementById('setting-max-volume').value);
  const autoplay_enabled = document.getElementById('setting-autoplay').checked;
  const is_247 = document.getElementById('setting-247').checked;
  const announcements_enabled = document.getElementById('setting-announcements').checked;
  const playback_notifications = document.getElementById('setting-playback-notifs').checked;

  try {
    const res = await fetch(`/api/servers/${state.activeGuildId}/settings`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        music_channel_id,
        default_voice_channel_id,
        dj_role_id,
        max_volume,
        autoplay_enabled,
        is_247,
        announcements_enabled,
        playback_notifications
      })
    });
    if (res.ok) {
      showToast('Server settings successfully updated!', 'success');
      closeServerSettings();
      loadServers();
    } else {
      const result = await readApiPayload(res, 'Could not save server settings.');
      showToast(result.error || 'Permission denied', 'error');
    }
  } catch (err) {
    showToast(formatDashboardError(err, 'Could not save server settings.'), 'error');
  }
}

// ------------------- VIEW 1: OVERVIEW DATA -------------------
async function loadOverviewData() {
  const container = document.getElementById('overview-recs-grid');
  if (!state.currentUser) {
    if (container) {
      container.innerHTML = `
        <div class="col-span-full glass-panel p-6 sm:p-8 rounded-2xl text-center border border-brand-primary/30 max-w-xl mx-auto space-y-3 shadow-xl">
          <div class="w-12 h-12 rounded-xl bg-brand-primary/20 border border-brand-primary/40 flex items-center justify-center mx-auto text-brand-secondary">
            <i data-lucide="shield-lock" class="w-6 h-6"></i>
          </div>
          <h4 class="text-base font-bold text-white">Login Required for Audia AI</h4>
          <p class="text-xs text-[#9E9EAD] max-w-md mx-auto leading-relaxed">
            Please log in with your Discord account so Audia AI can analyze your listening habits, track favorites, and generate personalized song recommendations.
          </p>
          <div class="pt-2">
            <a href="${BASE_PATH}/api/auth/discord/login" class="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white bg-gradient-to-r from-brand-primary to-purple-600 hover:shadow-lg hover:shadow-brand-primary/30 transition-all">
              <i data-lucide="log-in" class="w-4 h-4"></i> Login with Discord
            </a>
          </div>
        </div>
      `;
      initIcons();
    }
    const recHistContainer = document.getElementById('overview-recent-tracks');
    if (recHistContainer) {
      recHistContainer.innerHTML = '<div class="col-span-full py-8 text-center text-[#6B6A78] text-xs">Log in to view your recent playback history.</div>';
    }
    return;
  }

  // Load AI recommendations
  try {
    const res = await fetch('/api/audia/recommendations');
    const data = await res.json();
    if (container) {
      container.innerHTML = '';
      if (!data.authenticated) {
        container.innerHTML = '<div class="col-span-full py-8 text-center text-[#6B6A78] text-xs">Please log in to load recommendations.</div>';
        return;
      }
      (data.recommendations || []).slice(0, 6).forEach(rec => {
        const coverSrc = resolveArtUrl(rec.thumbnail);
        const card = document.createElement('div');
        card.className = 'glass-card-interactive p-4 flex flex-col justify-between';
        card.innerHTML = `
          <div>
            <div class="flex items-center justify-between mb-2.5">
              <span class="text-[10px] font-bold px-2 py-0.5 rounded-full badge-violet uppercase">${escapeHtml(rec.genre || 'Pop')}</span>
              <span class="text-[10px] text-brand-secondary font-medium flex items-center gap-1 font-mono tabular-nums">
                ${Math.round((rec.confidence || 0.9) * 100)}% match
              </span>
            </div>
            <div class="flex items-center gap-3">
              <img src="${coverSrc}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-12 h-12 rounded-xl artwork-cover-img border border-brand-border/40 shrink-0 shadow">
              <div class="min-w-0 flex-1">
                <h4 class="font-bold text-sm text-white truncate">${escapeHtml(rec.title)}</h4>
                <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(rec.artist)}</p>
              </div>
            </div>
            <p class="text-[10px] text-[#6B6A78] mt-2.5 line-clamp-2 italic">"${escapeHtml(rec.reason)}"</p>
          </div>
          <div class="flex items-center gap-2 mt-3 pt-2.5 border-t border-brand-border/20">
            <button type="button" data-rec-play class="flex-1 py-1.5 rounded-lg text-xs font-bold bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white transition-all flex items-center justify-center gap-1">
              <i data-lucide="play" class="w-3 h-3 fill-current"></i> Play
            </button>
            <button type="button" data-rec-fav class="p-1.5 rounded-lg bg-brand-surface border border-brand-border/30 text-[#9E9EAD] hover:text-rose-400" title="Favorite">
              <i data-lucide="heart" class="w-3.5 h-3.5"></i>
            </button>
          </div>
        `;
        const playBtn = card.querySelector('[data-rec-play]');
        if (playBtn) {
          playBtn.onclick = () => sendControlAction('play', {
            query: `${rec.title} ${rec.artist}`.trim(),
            title: rec.title,
            artist: rec.artist,
            artwork: rec.thumbnail && String(rec.thumbnail).startsWith('http') ? rec.thumbnail : '',
            prefer_official_music: true
          }, { replaceKey: 'playback-status', pendingMessage: `Starting "${rec.title}"...` });
        }
        const favBtn = card.querySelector('[data-rec-fav]');
        if (favBtn) favBtn.onclick = () => bookmarkSong(rec.title, rec.artist, rec.thumbnail);
        container.appendChild(card);
      });
      initIcons();
    }
  } catch (e) {
    console.warn('Overview recs error:', e);
  }

  // Load recently played tracks
  try {
    const res = await fetch('/api/history?limit=4');
    const data = await res.json();
    const container = document.getElementById('overview-recent-tracks');
    if (container) {
      container.innerHTML = '';
      (data.history || []).forEach(h => {
        const card = document.createElement('div');
        card.className = 'glass-card-interactive p-3.5 flex items-center gap-3';
        card.innerHTML = `
          <img src="${resolveArtUrl(h.thumbnail_url)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-11 h-11 rounded-xl object-cover shrink-0">
          <div class="min-w-0 flex-1">
            <h4 class="font-bold text-xs text-white truncate">${escapeHtml(h.track_title)}</h4>
            <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(h.track_author || 'Artist')}</p>
          </div>
          <button onclick="sendControlAction('play', { query: '${escapeHtml(h.track_title)}' })" class="p-2 rounded-xl bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white" title="Replay">
            <i data-lucide="play" class="w-3.5 h-3.5 fill-current"></i>
          </button>
        `;
        container.appendChild(card);
      });
      initIcons();
    }
  } catch (e) {
    console.warn('Overview history error:', e);
  }
}

// ------------------- VIEW 2: RADIO & DISCOVER -------------------
async function loadRadioView() {
  await loadRadioCountries();
  await loadRadioGenres();
  await loadRadioStations(state.activeRadioCountry);
}

function switchRadioTab(tab) {
  state.activeRadioCategory = tab;
  ['countries', 'popular', 'trending'].forEach(t => {
    const el = document.getElementById(`rtab-${t}`);
    if (el) {
      if (t === tab) {
        el.className = 'px-4 py-1.5 rounded-xl text-xs font-bold bg-brand-primary text-white';
      } else {
        el.className = 'px-4 py-1.5 rounded-xl text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white';
      }
    }
  });

  const countriesBar = document.getElementById('radio-countries-bar');
  if (tab === 'countries') {
    if (countriesBar) countriesBar.classList.remove('hidden');
    loadRadioStations(state.activeRadioCountry);
  } else if (tab === 'popular') {
    if (countriesBar) countriesBar.classList.add('hidden');
    loadPopularRadio();
  } else if (tab === 'trending') {
    if (countriesBar) countriesBar.classList.add('hidden');
    loadTrendingRadio();
  }
}

async function loadRadioCountries() {
  try {
    const res = await fetch('/api/radio/countries');
    const data = await res.json();
    state.radioCountries = data.countries || [];

    const bar = document.getElementById('radio-countries-bar');
    if (!bar) return;
    bar.innerHTML = '';

    state.radioCountries.slice(0, 30).forEach(c => {
      const btn = document.createElement('button');
      const isSelected = c.name === state.activeRadioCountry;
      btn.className = isSelected
        ? 'px-3.5 py-1.5 rounded-xl text-xs font-bold whitespace-nowrap bg-brand-primary text-white shadow-md shadow-brand-primary/30 shrink-0'
        : 'px-3.5 py-1.5 rounded-xl text-xs font-semibold whitespace-nowrap bg-brand-surface text-[#9E9EAD] hover:text-white border border-brand-border/40 shrink-0';
      btn.innerText = `${c.flag || '🌐'} ${c.name} (${c.stationcount || 0})`;
      btn.onclick = () => {
        state.activeRadioCountry = c.name;
        loadRadioCountries();
        loadRadioStations(c.name);
      };
      bar.appendChild(btn);
    });
  } catch (e) {
    console.warn('Countries error:', e);
  }
}

async function loadRadioGenres() {
  try {
    const res = await fetch('/api/radio/genres');
    const data = await res.json();
    const bar = document.getElementById('radio-genres-bar');
    if (!bar) return;
    bar.innerHTML = '';

    const allBtn = document.createElement('button');
    allBtn.className = !state.activeRadioGenre
      ? 'px-3 py-1 rounded-lg text-xs font-bold bg-brand-primary/30 text-brand-secondary border border-brand-primary/50 shrink-0'
      : 'px-3 py-1 rounded-lg text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white border border-brand-border/40 shrink-0';
    allBtn.innerText = 'All Genres';
    allBtn.onclick = () => {
      state.activeRadioGenre = '';
      loadRadioGenres();
      loadRadioStations(state.activeRadioCountry);
    };
    bar.appendChild(allBtn);

    (data.genres || []).slice(0, 15).forEach(g => {
      const btn = document.createElement('button');
      const isSelected = g.name.toLowerCase() === state.activeRadioGenre.toLowerCase();
      btn.className = isSelected
        ? 'px-3 py-1 rounded-lg text-xs font-bold bg-brand-primary/30 text-brand-secondary border border-brand-primary/50 shrink-0'
        : 'px-3 py-1 rounded-lg text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white border border-brand-border/40 shrink-0';
      btn.innerText = `#${g.name}`;
      btn.onclick = () => {
        state.activeRadioGenre = g.name;
        loadRadioGenres();
        loadRadioStations(state.activeRadioCountry, g.name);
      };
      bar.appendChild(btn);
    });
  } catch (e) {
    console.warn('Genres error:', e);
  }
}

async function loadRadioStations(country, genre = state.activeRadioGenre, query = '') {
  try {
    const sort = document.getElementById('radio-sort-select') ? document.getElementById('radio-sort-select').value : 'votes';
    const url = `/api/radio/stations?country=${encodeURIComponent(country)}&genre=${encodeURIComponent(genre)}&query=${encodeURIComponent(query)}&sort=${sort}&limit=60`;
    const res = await fetch(url);
    const data = await res.json();
    renderRadioCards(data.stations || []);
  } catch (err) {
    console.error('Radio stations load error:', err);
  }
}

async function loadPopularRadio() {
  try {
    const res = await fetch('/api/radio/popular');
    const data = await res.json();
    renderRadioCards(data.stations || []);
  } catch (err) {
    console.error('Popular radio error:', err);
  }
}

async function loadTrendingRadio() {
  try {
    const res = await fetch('/api/radio/trending');
    const data = await res.json();
    renderRadioCards(data.stations || []);
  } catch (err) {
    console.error('Trending radio error:', err);
  }
}

function renderRadioCards(stations) {
  const grid = document.getElementById('radio-stations-grid');
  if (!grid) return;
  grid.innerHTML = '';

  if (stations.length === 0) {
    grid.innerHTML = '<div class="col-span-full py-16 text-center text-[#6B6A78] text-xs">No radio stations matched your filters.</div>';
    return;
  }

  stations.forEach(st => {
    const card = document.createElement('div');
    card.className = 'glass-card-interactive p-4 flex flex-col justify-between';
    card.innerHTML = `
      <div>
        <div class="flex items-center gap-3 mb-2.5">
          <img src="${st.favicon}" class="w-10 h-10 rounded-xl object-cover border border-brand-border/40 shrink-0 bg-[#101014]">
          <div class="min-w-0 flex-1">
            <h4 class="font-bold text-sm truncate text-white">${escapeHtml(st.name)}</h4>
            <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(st.country || 'Global')} • ${escapeHtml(st.tags || 'Live')}</p>
          </div>
        </div>
        <div class="flex items-center gap-2 text-[10px] text-[#6B6A78] mb-3 font-mono">
          <span class="px-1.5 py-0.5 rounded bg-brand-surface border border-brand-border/30 text-white">${st.bitrate || 128} kbps</span>
          <span class="px-1.5 py-0.5 rounded bg-brand-surface border border-brand-border/30">${st.codec || 'MP3'}</span>
          <span class="ml-auto text-brand-secondary font-semibold"><i data-lucide="thumbs-up" class="w-3 h-3 inline"></i> ${st.votes || 0}</span>
        </div>
      </div>
      <div class="flex items-center gap-2 pt-2.5 border-t border-brand-border/20">
        <button onclick="tuneStation(${JSON.stringify(st).replace(/"/g, '&quot;')})" class="flex-1 py-1.5 rounded-lg text-xs font-bold bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white transition-all flex items-center justify-center gap-1.5">
          <i data-lucide="radio" class="w-3.5 h-3.5"></i> Tune In
        </button>
        <button onclick="bookmarkStation(${JSON.stringify(st).replace(/"/g, '&quot;')})" class="p-1.5 rounded-lg bg-brand-surface border border-brand-border/30 text-[#9E9EAD] hover:text-rose-400" title="Bookmark">
          <i data-lucide="heart" class="w-3.5 h-3.5"></i>
        </button>
      </div>
    `;
    grid.appendChild(card);
  });
  initIcons();
}

function debounceRadioSearch() {
  clearTimeout(state.debounceTimer);
  state.debounceTimer = setTimeout(() => {
    const q = document.getElementById('radio-search-input').value.trim();
    loadRadioStations(state.activeRadioCountry, state.activeRadioGenre, q);
  }, 300);
}

async function tuneStation(st) {
  if (!state.currentUser) {
    showToast('Please log in with Discord to tune radio in a server!', 'warning');
    return;
  }
  if (!state.activeGuildId) {
    showToast('Please select a Discord server first in the top bar!', 'warning');
    return;
  }

  showToast(`Tuning into ${st.name}...`, 'info', { replaceKey: 'playback-status' });
  try {
    const res = await fetch('/api/radio/tune', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        guild_id: state.activeGuildId,
        station_name: st.name,
        country: st.country,
        url: st.url,
        favicon: st.favicon
      })
    });
    const result = await readApiPayload(res, 'Could not tune radio station.');
    if (result.status === 401) {
      showToast('Authentication required. Please log in with Discord.', 'warning', { replaceKey: 'playback-status' });
      return;
    }
    if (!result.ok) {
      showToast(result.error || 'Could not tune radio station.', 'error', { replaceKey: 'playback-status' });
      return;
    }
    showToast(`Tuned into ${st.name}!`, 'success', { replaceKey: 'playback-status' });
  } catch (err) {
    showToast(formatDashboardError(err, 'Could not tune radio station.'), 'error', { replaceKey: 'playback-status' });
  }
}

async function bookmarkStation(st) {
  try {
    await fetch('/api/library/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        item_type: 'radio',
        item_id: st.stationuuid || st.name,
        title: st.name,
        subtitle: st.country,
        image_url: st.favicon,
        url: st.url
      })
    });
    showToast(`Saved "${st.name}" to My Library!`, 'success');
  } catch (err) {
    showToast('Failed to save favorite: ' + err, 'error');
  }
}

async function bookmarkSong(title, artist, thumbnailUrl = '') {
  try {
    const cleanThumb = resolveArtUrl(thumbnailUrl);
    await fetch('/api/library/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        item_type: 'song',
        item_id: `${artist} - ${title}`,
        title: title,
        subtitle: artist,
        image_url: cleanThumb,
        url: `https://www.youtube.com/results?search_query=${encodeURIComponent(artist + ' ' + title)}`
      })
    });
    showToast(`Added "${title}" to My Library!`, 'success');
  } catch (err) {
    showToast(formatDashboardError(err, 'Failed to save favorite.'), 'error');
  }
}

// ------------------- VIEW 3: AUDIA AI STUDIO -------------------
async function loadAudiaView() {
  await loadAudiaProfile();
  await loadAudiaStudioRecommendations();
}

async function loadAudiaProfile() {
  try {
    const res = await fetch('/api/audia/profile');
    const data = await res.json();

    const dm = document.getElementById('audia-discovery-mode');
    if (dm) dm.value = data.discovery_mode || 'balanced';

    const gm = document.getElementById('audia-genre-mood');
    if (gm) gm.value = data.manual_mood ? `${data.manual_mood}|${data.manual_genre}` : '';

    const lang = document.getElementById('audia-language');
    if (lang) lang.value = data.manual_language || '';

    const artistsList = document.getElementById('audia-artists-list');
    if (artistsList) {
      artistsList.innerHTML = '';
      if (!data.top_artists || data.top_artists.length === 0) {
        artistsList.innerHTML = '<span class="text-xs text-[#6B6A78]">No learned artists yet. Stream songs in voice channels to continuously train Audia AI.</span>';
      } else {
        data.top_artists.forEach(a => {
          const badge = document.createElement('span');
          badge.className = 'inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-brand-surface border border-brand-border/40 text-xs font-medium text-white';

          const nameEl = document.createElement('span');
          nameEl.textContent = a.artist;

          const scoreEl = document.createElement('span');
          scoreEl.className = 'text-[10px] font-semibold text-brand-secondary bg-brand-primary/20 px-1.5 py-0.5 rounded-md font-mono tabular-nums';
          scoreEl.textContent = a.affinity;

          const banBtn = document.createElement('button');
          banBtn.type = 'button';
          banBtn.className = 'text-[#6B6A78] hover:text-rose-400 transition-colors p-0.5 rounded';
          banBtn.title = `Block ${a.artist}`;
          banBtn.innerHTML = '<i data-lucide="ban" class="w-3 h-3"></i>';
          banBtn.addEventListener('click', () => blockArtist(a.artist));

          badge.appendChild(nameEl);
          badge.appendChild(scoreEl);
          badge.appendChild(banBtn);
          artistsList.appendChild(badge);
        });
      }
    }

    // Blocked Artists & Unblock UI
    const blocked = Array.isArray(data.blocked_artists) ? data.blocked_artists.filter(b => String(b || '').trim()) : [];
    const blockedCount = document.getElementById('audia-blocked-count');
    if (blockedCount) {
      blockedCount.textContent = `${blocked.length} blocked`;
    }
    const blockedList = document.getElementById('audia-blocked-list');
    if (blockedList) {
      blockedList.innerHTML = '';
      if (blocked.length === 0) {
        blockedList.innerHTML = '<span class="text-xs text-[#6B6A78]">No artists are currently blocked.</span>';
      } else {
        blocked.forEach(artistName => {
          const chip = document.createElement('div');
          chip.className = 'inline-flex items-center gap-2 pl-3 pr-1.5 py-1.5 rounded-xl bg-[#14131a] border border-rose-500/25 text-xs text-white';

          const label = document.createElement('span');
          label.className = 'font-medium';
          label.textContent = artistName;

          const btnUnblock = document.createElement('button');
          btnUnblock.type = 'button';
          btnUnblock.className = 'inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium bg-brand-primary/20 hover:bg-brand-primary/35 text-brand-secondary hover:text-white transition-colors';
          btnUnblock.textContent = 'Unblock';
          btnUnblock.title = `Unblock ${artistName}`;
          btnUnblock.addEventListener('click', () => unblockArtist(artistName));

          chip.appendChild(label);
          chip.appendChild(btnUnblock);
          blockedList.appendChild(chip);
        });
      }
    }
    initIcons();
  } catch (err) {
    console.warn('Audia load error:', err);
  }
}

async function loadAudiaStudioRecommendations() {
  const container = document.getElementById('audia-recommendations-list');
  if (!container) return;

  if (!state.currentUser) {
    container.innerHTML = `
      <div class="col-span-full glass-panel p-8 rounded-2xl text-center border border-brand-primary/30 space-y-3 shadow-xl">
        <div class="w-12 h-12 rounded-xl bg-brand-primary/20 border border-brand-primary/40 flex items-center justify-center mx-auto text-brand-secondary">
          <i data-lucide="shield-lock" class="w-6 h-6"></i>
        </div>
        <h4 class="text-base font-bold text-white">Login Required for Audia AI Recommendations</h4>
        <p class="text-xs text-[#9E9EAD] max-w-md mx-auto">Log in with Discord so Audia AI can analyze your listening history, favorite genres, and musical taste.</p>
        <div class="pt-2">
          <a href="${BASE_PATH}/api/auth/discord/login" class="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white bg-brand-primary hover:bg-purple-600 transition-all">
            <i data-lucide="log-in" class="w-4 h-4"></i> Login with Discord
          </a>
        </div>
      </div>
    `;
    initIcons();
    return;
  }

  try {
    const res = await fetch('/api/audia/recommendations');
    const data = await res.json();
    container.innerHTML = '';

    (data.recommendations || []).forEach(r => {
      const coverSrc = resolveArtUrl(r.thumbnail);
      const card = document.createElement('div');
      card.className = 'glass-card-interactive p-4 flex flex-col justify-between';
      card.innerHTML = `
        <div>
          <div class="flex items-center justify-between mb-2.5">
            <span class="text-[10px] font-bold px-2 py-0.5 rounded-full badge-violet uppercase">${escapeHtml(r.genre || 'Smart')}</span>
            <span class="text-[11px] text-brand-secondary font-medium flex items-center gap-1 font-mono tabular-nums">
              ${Math.round((r.confidence || 0.92) * 100)}% match
            </span>
          </div>
          <div class="flex items-center gap-3">
            <img src="${coverSrc}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-12 h-12 rounded-xl artwork-cover-img border border-brand-border/40 shrink-0 shadow">
            <div class="min-w-0 flex-1">
              <h4 class="font-bold text-sm text-white truncate">${escapeHtml(r.title)}</h4>
              <p class="text-xs text-[#9E9EAD] truncate">${escapeHtml(r.artist)}</p>
            </div>
          </div>
          <div class="p-2.5 rounded-xl bg-[#14131a] border border-brand-border/30 mt-3">
            <p class="text-[11px] text-brand-secondary leading-snug italic">"${escapeHtml(r.reason)}"</p>
          </div>
        </div>
        <div class="flex items-center gap-2 mt-4 pt-2.5 border-t border-brand-border/20">
          <button type="button" data-audia-play class="flex-1 py-1.5 rounded-lg text-xs font-bold bg-brand-primary text-white hover:bg-purple-600 transition-all flex items-center justify-center gap-1.5">
            <i data-lucide="play" class="w-3.5 h-3.5 fill-current"></i> Play Now
          </button>
          <button type="button" data-audia-fav class="p-2 rounded-lg bg-brand-surface border border-brand-border/30 text-[#9E9EAD] hover:text-rose-400" title="Favorite">
            <i data-lucide="heart" class="w-3.5 h-3.5"></i>
          </button>
        </div>
      `;
      const playBtn = card.querySelector('[data-audia-play]');
      if (playBtn) {
        playBtn.onclick = () => sendControlAction('play', {
          query: `${r.title} ${r.artist}`.trim(),
          title: r.title,
          artist: r.artist,
          artwork: r.thumbnail && String(r.thumbnail).startsWith('http') ? r.thumbnail : '',
          prefer_official_music: true
        }, { replaceKey: 'playback-status', pendingMessage: `Starting "${r.title}"...` });
      }
      const favBtn = card.querySelector('[data-audia-fav]');
      if (favBtn) favBtn.onclick = () => bookmarkSong(r.title, r.artist, r.thumbnail);
      container.appendChild(card);
    });
    initIcons();
  } catch (e) {
    console.warn('Studio recs error:', e);
  }
}

async function updateAudiaSettings() {
  const discovery_mode = document.getElementById('audia-discovery-mode').value;
  const genreMoodRaw = document.getElementById('audia-genre-mood').value;
  const manual_language = document.getElementById('audia-language').value;

  let manual_mood = '';
  let manual_genre = '';
  if (genreMoodRaw.includes('|')) {
    const parts = genreMoodRaw.split('|');
    manual_mood = parts[0];
    manual_genre = parts[1];
  }

  try {
    await fetch('/api/audia/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ discovery_mode, manual_mood, manual_genre, manual_language })
    });
    showToast('Audia AI preferences updated!', 'success');
    loadAudiaStudioRecommendations();
  } catch (err) {
    showToast('Failed to update Audia settings: ' + err, 'error');
  }
}

async function blockArtist(artist) {
  const cleaned = String(artist || '').trim();
  if (!cleaned) return;
  try {
    const res = await fetch('/api/audia/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'block', artist: cleaned })
    });
    if (!res.ok) {
      showToast('Please log in with Discord to manage blocked artists.', 'warning');
      return;
    }
    showToast(`Blocked "${cleaned}" from recommendations`, 'info');
    await loadAudiaProfile();
    loadAudiaStudioRecommendations();
  } catch (e) {
    console.error('Block artist error:', e);
  }
}

async function unblockArtist(artist) {
  const cleaned = String(artist || '').trim();
  if (!cleaned) return;
  try {
    const res = await fetch('/api/audia/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'unblock', artist: cleaned })
    });
    if (!res.ok) {
      showToast('Please log in with Discord to manage blocked artists.', 'warning');
      return;
    }
    showToast(`Unblocked "${cleaned}"`, 'success');
    await loadAudiaProfile();
    loadAudiaStudioRecommendations();
  } catch (e) {
    console.error('Unblock artist error:', e);
  }
}

async function blockArtistFromInput() {
  const input = document.getElementById('audia-block-input');
  if (!input) return;
  const val = input.value.trim();
  if (!val) {
    showToast('Enter an artist name to block.', 'warning');
    return;
  }
  await blockArtist(val);
  input.value = '';
}

// ------------------- VIEW 4: MY LIBRARY & PLAYLISTS -------------------
async function loadLibraryView() {
  if (state.libraryTab === 'playlists') {
    document.getElementById('library-favorites-list').classList.add('hidden');
    document.getElementById('library-playlists-section').classList.remove('hidden');
    loadCustomPlaylists();
  } else {
    document.getElementById('library-favorites-list').classList.remove('hidden');
    document.getElementById('library-playlists-section').classList.add('hidden');
    loadLibraryFavorites();
  }
}

function switchLibraryTab(tab) {
  state.libraryTab = tab;
  ['all', 'song', 'radio', 'playlists'].forEach(t => {
    const el = document.getElementById(`lib-tab-${t}`);
    if (el) {
      if (t === tab) {
        el.className = 'px-4 py-1.5 rounded-xl text-xs font-bold bg-brand-primary text-white';
      } else {
        el.className = 'px-4 py-1.5 rounded-xl text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white';
      }
    }
  });
  loadLibraryView();
}

async function loadLibraryFavorites() {
  try {
    const typeParam = state.libraryTab !== 'all' ? `?item_type=${state.libraryTab}` : '';
    const res = await fetch(`/api/library/favorites${typeParam}`);
    const data = await res.json();
    const container = document.getElementById('library-favorites-list');
    if (!container) return;
    container.innerHTML = '';

    if (!data.favorites || data.favorites.length === 0) {
      container.innerHTML = '<div class="col-span-full py-16 text-center text-[#6B6A78] text-xs">Your library is currently empty.<br>Click the heart icon on any song or radio station to bookmark it!</div>';
      return;
    }

    data.favorites.forEach(f => {
      const card = document.createElement('div');
      card.className = 'glass-panel p-4 rounded-2xl flex items-center justify-between gap-3';
      card.innerHTML = `
        <div class="flex items-center gap-3 min-w-0">
          <img src="${resolveArtUrl(f.image_url)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-12 h-12 rounded-xl object-cover border border-brand-border/40 shrink-0">
          <div class="min-w-0">
            <h4 class="font-bold text-sm text-white truncate">${escapeHtml(f.title)}</h4>
            <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(f.subtitle || f.item_type)}</p>
          </div>
        </div>
        <div class="flex items-center gap-1.5 shrink-0">
          <button onclick="sendControlAction('play', { query: '${escapeHtml(f.title)}' })" class="p-2 rounded-xl bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white" title="Play">
            <i data-lucide="play" class="w-4 h-4 fill-current"></i>
          </button>
          <button onclick="removeFavorite(${f.id})" class="p-2 rounded-xl text-[#9E9EAD] hover:text-rose-400" title="Remove">
            <i data-lucide="trash-2" class="w-4 h-4"></i>
          </button>
        </div>
      `;
      container.appendChild(card);
    });
    initIcons();
  } catch (e) {
    console.warn('Library error:', e);
  }
}

async function removeFavorite(id) {
  try {
    await fetch(`/api/library/favorites/${id}`, { method: 'DELETE' });
    loadLibraryFavorites();
    showToast('Removed from library', 'info');
  } catch (e) {
    console.error('Remove favorite error:', e);
  }
}

async function loadCustomPlaylists() {
  try {
    const res = await fetch('/api/playlists');
    const data = await res.json();
    const container = document.getElementById('library-playlists-grid');
    if (!container) return;
    container.innerHTML = '';

    if (!data.playlists || data.playlists.length === 0) {
      container.innerHTML = '<div class="col-span-full py-16 text-center text-[#6B6A78] text-xs">No custom playlists created yet.<br>Click "+ New Playlist" above to start building a collection!</div>';
      return;
    }

    data.playlists.forEach(p => {
      const card = document.createElement('div');
      card.className = 'glass-panel p-5 rounded-2xl flex flex-col justify-between group hover:border-brand-primary/60 transition-all';
      card.innerHTML = `
        <div>
          <div class="flex items-center justify-between mb-3">
            <div class="w-12 h-12 rounded-2xl bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-indigo-400 group-hover:scale-105 transition-transform">
              <i data-lucide="list-music" class="w-6 h-6"></i>
            </div>
            <span class="text-[11px] font-mono text-brand-secondary bg-brand-primary/15 px-2 py-0.5 rounded-lg border border-brand-primary/30">${p.track_count || 0} tracks</span>
          </div>
          <h4 class="font-bold text-base text-white truncate">${escapeHtml(p.name)}</h4>
          <p class="text-xs text-[#9E9EAD] mt-1 line-clamp-2">${escapeHtml(p.description || 'Custom playlist')}</p>
        </div>
        <div class="flex items-center gap-2 mt-5 pt-3 border-t border-brand-border/20">
          <button onclick="playPlaylist(${p.id})" class="flex-1 py-2 rounded-xl text-xs font-bold bg-brand-primary hover:bg-purple-600 text-white flex items-center justify-center gap-1.5 transition-all shadow-md">
            <i data-lucide="play" class="w-3.5 h-3.5 fill-current"></i> Play All
          </button>
          <button onclick="openPlaylistTracksModal(${p.id}, '${escapeHtml(p.name)}', '${escapeHtml(p.description || '')}')" class="px-3 py-2 rounded-xl text-xs font-semibold bg-brand-surface border border-brand-border/40 hover:text-white text-[#9E9EAD] transition-all" title="View & Edit Tracks">
            <i data-lucide="eye" class="w-3.5 h-3.5 inline mr-1"></i> Tracks
          </button>
          <button onclick="deletePlaylist(${p.id})" class="p-2 rounded-xl text-[#9E9EAD] hover:text-rose-400 hover:bg-white/5 transition-all" title="Delete Playlist">
            <i data-lucide="trash-2" class="w-4 h-4"></i>
          </button>
        </div>
      `;
      container.appendChild(card);
    });
    initIcons();
  } catch (e) {
    console.warn('Playlists error:', e);
  }
}

let activeViewingPlaylistId = null;

async function playPlaylist(id) {
  if (!state.activeGuildId) {
    showToast('Please select a Discord server first before playing!', 'warning');
    return;
  }
  try {
    showToast('Starting playlist playback in Discord voice channel...', 'info', { replaceKey: 'playback-status' });
    const res = await fetch(`/api/playlists/${id}/play`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ guild_id: state.activeGuildId })
    });
    const result = await readApiPayload(res, 'Failed to start playlist.');
    const data = result.data || {};
    if (result.ok) {
      showToast(`Playing playlist "${data.playlist_name}" (${data.enqueued_count} tracks queued)!`, 'success', { replaceKey: 'playback-status' });
      closePlaylistTracksModal();
      navigateTo('overview');
      if (state.activeGuildId) {
        subscribeToGuild(state.activeGuildId);
      }
    } else {
      showToast(result.error || 'Failed to start playlist', 'error', { replaceKey: 'playback-status' });
    }
  } catch (err) {
    showToast(formatDashboardError(err, 'Failed to start playlist.'), 'error', { replaceKey: 'playback-status' });
  }
}

function playCurrentOpenedPlaylist() {
  if (activeViewingPlaylistId) {
    playPlaylist(activeViewingPlaylistId);
  }
}

async function openPlaylistTracksModal(pid, name, desc) {
  activeViewingPlaylistId = pid;
  const modal = document.getElementById('modal-playlist-tracks');
  const nameEl = document.getElementById('plt-modal-name');
  const descEl = document.getElementById('plt-modal-desc');
  const listEl = document.getElementById('plt-tracks-list');
  if (!modal || !listEl) return;

  if (nameEl) nameEl.innerHTML = `<i data-lucide="list-music" class="w-5 h-5 text-indigo-400 shrink-0"></i> ${escapeHtml(name)}`;
  if (descEl) descEl.innerText = desc || 'Manage songs in this collection';

  listEl.innerHTML = '<div class="py-8 text-center text-xs text-[#9E9EAD]">Loading tracks...</div>';
  modal.classList.remove('hidden');
  initIcons();

  try {
    const res = await fetch(`/api/playlists/${pid}/tracks`);
    const data = await res.json();
    listEl.innerHTML = '';
    const tracks = data.tracks || [];
    if (tracks.length === 0) {
      listEl.innerHTML = '<div class="py-8 text-center text-xs text-[#6B6A78]">This playlist is currently empty.<br>Add songs using the "Add to Playlist" button while listening!</div>';
      return;
    }
    tracks.forEach((t, idx) => {
      const item = document.createElement('div');
      item.className = 'flex items-center gap-3 p-2.5 rounded-xl bg-brand-surface/60 border border-brand-border/30 hover:border-brand-primary/40 transition-all';
      item.innerHTML = `
        <span class="text-xs font-mono text-[#6B6A78] w-5 text-center">${idx + 1}</span>
        <img src="${resolveArtUrl(t.thumbnail)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-9 h-9 rounded-lg object-cover shrink-0">
        <div class="min-w-0 flex-1">
          <p class="text-xs font-bold text-white truncate">${escapeHtml(t.title)}</p>
          <p class="text-[11px] text-[#9E9EAD] truncate">${escapeHtml(t.author || 'Artist')}</p>
        </div>
        <span class="text-xs text-[#6B6A78] font-mono">${t.duration ? formatDuration(t.duration) : ''}</span>
        <button onclick="sendControlAction('play', { query: '${escapeHtml(t.url || t.title)}' })" class="p-1.5 text-brand-secondary hover:text-white" title="Play Now">
          <i data-lucide="play" class="w-4 h-4 fill-current"></i>
        </button>
        <button onclick="removeTrackFromPlaylist(${pid}, ${t.id})" class="p-1.5 text-[#6B6A78] hover:text-rose-400" title="Remove Track">
          <i data-lucide="trash-2" class="w-4 h-4"></i>
        </button>
      `;
      listEl.appendChild(item);
    });
    initIcons();
  } catch (err) {
    listEl.innerHTML = '<div class="py-6 text-center text-xs text-rose-400">Failed to load playlist tracks</div>';
  }
}

function closePlaylistTracksModal(e) {
  if (e && e.target !== e.currentTarget) return;
  const modal = document.getElementById('modal-playlist-tracks');
  if (modal) modal.classList.add('hidden');
}

async function removeTrackFromPlaylist(pid, trackId) {
  try {
    await fetch(`/api/playlists/${pid}/tracks/${trackId}`, { method: 'DELETE' });
    showToast('Track removed from playlist', 'info');
    openPlaylistTracksModal(pid, '', '');
    loadCustomPlaylists();
  } catch (err) {
    showToast('Failed to remove track: ' + err, 'error');
  }
}

async function openAddToPlaylistModal() {
  const track = state.playback.current_track;
  if (!track) {
    showToast('Play a song first to add it to a playlist!', 'warning');
    return;
  }
  const modal = document.getElementById('modal-add-to-playlist');
  const songTitle = document.getElementById('atp-song-title');
  const songArtist = document.getElementById('atp-song-artist');
  const songImg = document.getElementById('atp-song-img');
  const listEl = document.getElementById('atp-playlists-list');
  if (!modal) return;

  if (songTitle) songTitle.innerText = track.title;
  if (songArtist) songArtist.innerText = track.author || 'Artist';
  if (songImg) songImg.src = resolveArtUrl(track.thumbnail);

  listEl.innerHTML = '<div class="py-4 text-center text-xs text-[#9E9EAD]">Loading your playlists...</div>';
  modal.classList.remove('hidden');
  initIcons();

  try {
    const res = await fetch('/api/playlists');
    const data = await res.json();
    listEl.innerHTML = '';
    const playlists = data.playlists || [];
    if (playlists.length === 0) {
      listEl.innerHTML = `
        <div class="py-4 text-center text-xs text-[#6B6A78]">
          <p class="mb-2">No custom playlists created yet.</p>
          <button onclick="closeAddToPlaylistModal(); openCreatePlaylistModal();" class="px-3 py-1.5 rounded-lg text-xs font-bold text-white bg-brand-primary">Create New Playlist</button>
        </div>
      `;
      return;
    }
    playlists.forEach(p => {
      const row = document.createElement('div');
      row.className = 'flex items-center justify-between p-2.5 rounded-xl bg-[#14131a] hover:bg-brand-surface-elevated border border-brand-border/30 cursor-pointer transition-all';
      row.onclick = () => saveCurrentTrackToPlaylist(p.id, p.name);
      row.innerHTML = `
        <div class="min-w-0 flex-1">
          <p class="text-xs font-bold text-white truncate">${escapeHtml(p.name)}</p>
          <p class="text-[10px] text-[#9E9EAD]">${p.track_count || 0} tracks</p>
        </div>
        <button class="px-3 py-1 rounded-lg text-xs font-bold bg-brand-primary/20 text-brand-secondary hover:bg-brand-primary hover:text-white transition-all">
          Add
        </button>
      `;
      listEl.appendChild(row);
    });
    initIcons();
  } catch (err) {
    listEl.innerHTML = '<div class="py-4 text-center text-xs text-rose-400">Failed to load playlists</div>';
  }
}

function closeAddToPlaylistModal(e) {
  if (e && e.target !== e.currentTarget) return;
  const modal = document.getElementById('modal-add-to-playlist');
  if (modal) modal.classList.add('hidden');
}

async function saveCurrentTrackToPlaylist(pid, playlistName) {
  const track = state.playback.current_track;
  if (!track) return;
  try {
    const res = await fetch(`/api/playlists/${pid}/tracks`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: track.title,
        author: track.author || 'Artist',
        url: track.url || '',
        duration: track.duration || 0,
        thumbnail: track.thumbnail || '',
        platform: track.platform || 'youtube'
      })
    });
    if (res.ok) {
      showToast(`Added "${track.title}" to ${playlistName}!`, 'success');
      closeAddToPlaylistModal();
      loadCustomPlaylists();
    } else {
      showToast('Failed to add track to playlist', 'error');
    }
  } catch (err) {
    showToast('Error: ' + err, 'error');
  }
}

function openCreatePlaylistModal() {
  const modal = document.getElementById('modal-create-playlist');
  if (modal) modal.classList.remove('hidden');
}

function closeCreatePlaylistModal() {
  const modal = document.getElementById('modal-create-playlist');
  if (modal) modal.classList.add('hidden');
}

async function submitCreatePlaylist() {
  const name = document.getElementById('new-playlist-name').value.trim();
  const desc = document.getElementById('new-playlist-desc').value.trim();
  if (!name) {
    showToast('Please enter a playlist name!', 'warning');
    return;
  }
  try {
    const res = await fetch('/api/playlists', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, description: desc })
    });
    if (res.ok) {
      showToast(`Created playlist "${name}"!`, 'success');
      closeCreatePlaylistModal();
      document.getElementById('new-playlist-name').value = '';
      document.getElementById('new-playlist-desc').value = '';
      loadCustomPlaylists();
    }
  } catch (err) {
    showToast('Failed to create playlist: ' + err, 'error');
  }
}

async function deletePlaylist(id) {
  try {
    await fetch(`/api/playlists/${id}`, { method: 'DELETE' });
    showToast('Playlist deleted', 'info');
    loadCustomPlaylists();
  } catch (e) {
    console.error('Delete playlist error:', e);
  }
}

// ------------------- TRANSFERABLE / IMPORT PLAYLIST LOGIC -------------------
let importDestMode = 'new';

function setImportDestinationMode(mode) {
  importDestMode = mode;
  const newBtn = document.getElementById('import-dest-new-btn');
  const existBtn = document.getElementById('import-dest-exist-btn');
  const newField = document.getElementById('import-dest-new-field');
  const existField = document.getElementById('import-dest-exist-field');

  if (mode === 'new') {
    if (newBtn) newBtn.className = 'py-1.5 px-3 rounded-xl text-xs font-bold bg-brand-primary text-white border border-brand-primary/60 transition-all';
    if (existBtn) existBtn.className = 'py-1.5 px-3 rounded-xl text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white border border-brand-border/40 transition-all';
    if (newField) newField.classList.remove('hidden');
    if (existField) existField.classList.add('hidden');
  } else {
    if (existBtn) existBtn.className = 'py-1.5 px-3 rounded-xl text-xs font-bold bg-brand-primary text-white border border-brand-primary/60 transition-all';
    if (newBtn) newBtn.className = 'py-1.5 px-3 rounded-xl text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white border border-brand-border/40 transition-all';
    if (existField) existField.classList.remove('hidden');
    if (newField) newField.classList.add('hidden');
    populateImportPlaylistSelect();
  }
}

async function populateImportPlaylistSelect() {
  const select = document.getElementById('import-target-playlist-select');
  if (!select) return;
  try {
    const res = await fetch('/api/playlists');
    const data = await res.json();
    select.innerHTML = '<option value="">Select a playlist...</option>';
    if (data.playlists && data.playlists.length > 0) {
      data.playlists.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = `${p.name} (${p.track_count || 0} tracks)`;
        select.appendChild(opt);
      });
    } else {
      select.innerHTML = '<option value="">No existing playlists found</option>';
    }
  } catch (e) {
    console.error('Error loading playlists for select:', e);
  }
}

function openImportPlaylistModal(focusQuickAdd = false) {
  if (!state.currentUser) {
    showToast('Please log in with Discord first to manage personal playlists!', 'warning');
    return;
  }
  const modal = document.getElementById('modal-import-playlist');
  if (modal) {
    modal.classList.remove('hidden');
    const urlInput = document.getElementById('import-playlist-url');
    if (urlInput) urlInput.value = '';
    const nameInput = document.getElementById('import-playlist-name');
    if (nameInput) nameInput.value = '';
    const msg = document.getElementById('import-status-msg');
    if (msg) {
      msg.className = 'hidden';
      msg.textContent = '';
    }
    setImportDestinationMode('new');

    const quickImportWrap = document.getElementById('spotify-quick-import-wrap');
    if (quickImportWrap) {
      quickImportWrap.classList.remove('hidden');
      loadUserSpotifyPlaylists();
    }

    initIcons();

    if (focusQuickAdd) {
      setTimeout(() => {
        const qa = document.getElementById('spotify-quick-add-url');
        if (qa) qa.focus();
      }, 100);
    }
  }
}

function closeImportPlaylistModal(e) {
  if (e && e.target !== e.currentTarget && e.target !== document.getElementById('modal-import-playlist')) return;
  const modal = document.getElementById('modal-import-playlist');
  if (modal) modal.classList.add('hidden');
}

async function submitImportPlaylist() {
  const url = document.getElementById('import-playlist-url').value.trim();
  if (!url) {
    showToast('Please paste a Spotify or YouTube Music playlist link!', 'warning');
    return;
  }

  const customName = document.getElementById('import-playlist-name').value.trim();
  const targetPlaylistId = document.getElementById('import-target-playlist-select') ? document.getElementById('import-target-playlist-select').value : null;

  if (importDestMode === 'existing' && !targetPlaylistId) {
    showToast('Please select a target playlist to import into!', 'warning');
    return;
  }

  const submitBtn = document.getElementById('btn-submit-import-playlist');
  const statusMsg = document.getElementById('import-status-msg');

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i data-lucide="loader" class="w-3.5 h-3.5 animate-spin"></i><span>Importing tracks...</span>';
    initIcons();
  }

  if (statusMsg) {
    statusMsg.className = 'text-xs py-2 px-3 rounded-xl bg-brand-primary/20 text-brand-secondary border border-brand-primary/40 block';
    statusMsg.textContent = 'Extracting and importing tracks from playlist source. This may take a few moments...';
  }

  try {
    const res = await fetch('/api/playlists/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url: url,
        mode: importDestMode,
        custom_name: customName,
        playlist_id: targetPlaylistId ? parseInt(targetPlaylistId) : null
      })
    });

    const result = await readApiPayload(res, 'Failed to import playlist.');
    const data = result.data || {};
    if (result.ok && data.success) {
      showToast(`Successfully imported ${data.imported_count} tracks into "${data.playlist_name}"!`, 'success');
      closeImportPlaylistModal();
      loadCustomPlaylists();
      switchLibraryTab('playlists');
    } else {
      const errMsg = result.error || 'Failed to import playlist.';
      if (statusMsg) {
        statusMsg.className = 'text-xs py-2 px-3 rounded-xl bg-rose-500/20 text-rose-300 border border-rose-500/40 block';
        statusMsg.textContent = errMsg;
      }
      showToast(errMsg, 'error');
    }
  } catch (err) {
    console.error('Import playlist error:', err);
    const cleanErr = formatDashboardError(err, 'Could not import playlist right now.');
    if (statusMsg) {
      statusMsg.className = 'text-xs py-2 px-3 rounded-xl bg-rose-500/20 text-rose-300 border border-rose-500/40 block';
      statusMsg.textContent = cleanErr;
    }
    showToast(cleanErr, 'error');
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.innerHTML = '<i data-lucide="download" class="w-3.5 h-3.5"></i><span>Import Tracks</span>';
      initIcons();
    }
  }
}

// ------------------- VIEW 5: LISTENING HISTORY -------------------
async function loadListeningHistory() {
  const tbody = document.getElementById('history-table-body');
  if (!tbody) return;

  if (!state.currentUser) {
    tbody.innerHTML = `
      <tr>
        <td colspan="6" class="py-12 text-center text-[#9E9EAD]">
          <div class="max-w-xs mx-auto space-y-2">
            <p class="text-sm font-semibold text-white">Discord Login Required</p>
            <p class="text-xs text-[#6B6A78]">Log in with Discord to view and search your listening history.</p>
            <a href="${BASE_PATH}/api/auth/discord/login" class="inline-block mt-2 px-4 py-2 rounded-xl text-xs font-bold bg-brand-primary hover:bg-purple-600 text-white transition-all">Login with Discord</a>
          </div>
        </td>
      </tr>
    `;
    return;
  }

  try {
    const q = document.getElementById('history-search-input') ? document.getElementById('history-search-input').value.trim() : '';
    const scopeEl = document.getElementById('history-scope-select');
    const scope = scopeEl ? scopeEl.value : 'all';
    const gidParam = state.activeGuildId ? `&guild_id=${state.activeGuildId}` : '';
    const scopeParam = scope === 'guild' ? '&scope=guild' : '';
    const res = await fetch(`/api/history?timeframe=${state.historyTimeframe}&query=${encodeURIComponent(q)}${gidParam}${scopeParam}&limit=80`);
    const data = await res.json();
    tbody.innerHTML = '';

    if (!data.history || data.history.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="py-12 text-center text-[#6B6A78]">No listening history recorded for this scope or period.</td></tr>';
      return;
    }

    data.history.forEach(h => {
      const isLive = h.is_live_now || h.played_at === 'Now Playing';
      const tr = document.createElement('tr');
      tr.className = isLive ? 'bg-brand-primary/15 border-l-2 border-brand-secondary hover:bg-brand-primary/20 transition-colors' : 'hover:bg-brand-surface/40 transition-colors';

      const trackTitle = h.track_title || 'Unknown Track';
      const trackAuthor = h.track_author || 'Artist';
      const queryTarget = (trackAuthor && trackAuthor !== 'Unknown Artist' && trackAuthor !== 'Various Artists' && trackAuthor !== 'Artist')
        ? `${trackAuthor} - ${trackTitle}`
        : trackTitle;

      tr.innerHTML = `
        <td class="px-4 py-3">
          <div class="flex items-center gap-3">
            <img src="${resolveArtUrl(h.thumbnail_url)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-8 h-8 rounded-lg object-cover shrink-0 shadow">
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <span class="font-medium text-white truncate max-w-[180px] sm:max-w-xs">${escapeHtml(trackTitle)}</span>
                ${isLive ? '<span class="hidden sm:inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[9px] font-bold bg-brand-primary/40 text-brand-secondary border border-brand-primary/50 shrink-0"><span class="w-1.5 h-1.5 rounded-full bg-emerald-400"></span> LIVE</span>' : ''}
              </div>
              <p class="text-[11px] text-[#9E9EAD] truncate sm:hidden">${escapeHtml(trackAuthor)}</p>
            </div>
          </div>
        </td>
        <td class="px-4 py-3 text-[#9E9EAD] hidden sm:table-cell truncate max-w-xs">${escapeHtml(trackAuthor)}</td>
        <td class="px-4 py-3 text-[#9E9EAD] hidden md:table-cell uppercase font-semibold text-[10px]">${escapeHtml(h.platform || 'audio')}</td>
        <td class="px-4 py-3 font-mono text-[#9E9EAD] tabular-nums">${h.duration ? formatDuration(h.duration) : '—'}</td>
        <td class="px-4 py-3 text-right whitespace-nowrap ${isLive ? 'text-brand-secondary font-semibold' : 'text-[#6B6A78]'}">
          ${isLive ? '<span class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10px] font-bold bg-brand-primary/30 text-brand-secondary"><span class="w-1.5 h-1.5 rounded-full bg-emerald-400"></span> Now Playing</span>' : (h.played_at ? formatRelativeTime(h.played_at) : '')}
        </td>
        <td class="px-4 py-3 text-right whitespace-nowrap">
          <button type="button" class="btn-hist-play text-brand-secondary hover:text-white p-1" title="Replay">
            <i data-lucide="play" class="w-3.5 h-3.5 fill-current"></i>
          </button>
          ${isLive || h.id >= 800000 ? '' : `
          <button type="button" class="btn-hist-del text-[#6B6A78] hover:text-rose-400 p-1" title="Delete">
            <i data-lucide="trash-2" class="w-3.5 h-3.5"></i>
          </button>`}
        </td>
      `;
      const playBtn = tr.querySelector('.btn-hist-play');
      if (playBtn) playBtn.addEventListener('click', () => sendControlAction('play', { query: queryTarget }));
      const delBtn = tr.querySelector('.btn-hist-del');
      if (delBtn) delBtn.addEventListener('click', () => deleteHistoryItem(h.id));
      tbody.appendChild(tr);
    });
    initIcons();
  } catch (err) {
    console.warn('History load error:', err);
  }
}

function switchHistoryTimeframe(tf) {
  state.historyTimeframe = tf;
  ['all', '24h', '7d', '30d'].forEach(t => {
    const el = document.getElementById(`hist-tf-${t}`);
    if (el) {
      if (t === tf) {
        el.className = 'px-3.5 py-1.5 rounded-xl text-xs font-bold bg-brand-primary text-white';
      } else {
        el.className = 'px-3.5 py-1.5 rounded-xl text-xs font-semibold bg-brand-surface text-[#9E9EAD] hover:text-white';
      }
    }
  });
  loadListeningHistory();
}

function debounceHistorySearch() {
  clearTimeout(state.debounceTimer);
  state.debounceTimer = setTimeout(loadListeningHistory, 300);
}

async function deleteHistoryItem(id) {
  try {
    await fetch(`/api/history/${id}`, { method: 'DELETE' });
    loadListeningHistory();
    showToast('Entry deleted', 'info');
  } catch (e) {
    console.error('Delete history error:', e);
  }
}

async function confirmClearHistory() {
  if (!confirm('Are you sure you want to clear your entire listening history? This cannot be undone.')) return;
  try {
    await fetch('/api/history/clear', { method: 'POST' });
    loadListeningHistory();
    showToast('Listening history cleared', 'info');
  } catch (e) {
    console.error('Clear history error:', e);
  }
}

// ------------------- VIEW 6: ANALYTICS -------------------
async function loadAnalytics() {
  if (!state.currentUser) {
    document.getElementById('analytics-total-hours').innerText = '0 hrs';
    document.getElementById('analytics-total-tracks').innerText = '0';
    document.getElementById('analytics-peak-hour').innerText = '--';
    const banner = document.getElementById('analytics-live-banner');
    if (banner) { banner.classList.add('hidden'); banner.classList.remove('flex'); }
    const chartContainer = document.getElementById('analytics-hourly-chart');
    if (chartContainer) chartContainer.innerHTML = '<div class="w-full text-center py-8 text-xs text-[#6B6A78]">Log in with Discord to view your activity chart.</div>';
    const artistsContainer = document.getElementById('analytics-top-artists');
    if (artistsContainer) artistsContainer.innerHTML = '<div class="p-6 text-center text-xs text-[#6B6A78]">Log in to view top artists.</div>';
    const tracksContainer = document.getElementById('analytics-top-tracks');
    if (tracksContainer) tracksContainer.innerHTML = '<div class="p-6 text-center text-xs text-[#6B6A78]">Log in to view top tracks.</div>';
    return;
  }

  try {
    const scopeEl = document.getElementById('analytics-scope-select');
    const scope = scopeEl ? scopeEl.value : 'all';
    const gidParam = state.activeGuildId ? `&guild_id=${state.activeGuildId}` : '';
    const scopeParam = scope === 'guild' ? '&scope=guild' : '';
    const res = await fetch(`/api/analytics?timeframe=${state.analyticsTimeframe}${gidParam}${scopeParam}`);
    const data = await res.json();

    state.analyticsBaseSeconds = (data.total_seconds || 0) - (data.live_elapsed || 0);
    state.analyticsLiveActive = data.live_active;
    state.analyticsLiveSeconds = data.live_elapsed || 0;

    // Handle Live Playback Status Banner
    const banner = document.getElementById('analytics-live-banner');
    if (banner) {
      if (data.live_active) {
        banner.classList.remove('hidden');
        banner.classList.add('flex');
        if (data.live_track) {
          const titleEl = document.getElementById('analytics-live-title');
          const artistEl = document.getElementById('analytics-live-artist');
          const artEl = document.getElementById('analytics-live-art');
          const serverEl = document.getElementById('analytics-live-server');
          if (titleEl) titleEl.innerText = data.live_track.title;
          if (artistEl) artistEl.innerText = `${data.live_track.author || 'Artist'} • ${data.live_channel_name || 'Voice'}`;
          if (artEl) {
            artEl.onerror = () => { artEl.onerror = null; artEl.src = DEFAULT_LOGO; };
            artEl.src = resolveArtUrl(data.live_track.thumbnail);
          }
          if (serverEl) serverEl.innerText = data.live_guild_name || 'Discord Server';
        }
      } else {
        banner.classList.add('hidden');
        banner.classList.remove('flex');
      }
    }

    // Format live stream time
    const totalSec = data.total_seconds || 0;
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    if (data.live_active) {
      document.getElementById('analytics-total-hours').innerHTML = `${hrs}h ${mins}m <span class="text-xs text-emerald-400 font-mono">${secs}s</span>`;
      // Ensure real-time 1-second live ticker runs smoothly while on analytics
      if (!state.analyticsTicker) {
        state.analyticsTicker = setInterval(() => {
          if (state.currentView !== 'analytics' || !state.analyticsLiveActive) return;
          state.analyticsLiveSeconds++;
          const liveTotal = state.analyticsBaseSeconds + state.analyticsLiveSeconds;
          const curHrs = Math.floor(liveTotal / 3600);
          const curMins = Math.floor((liveTotal % 3600) / 60);
          const curSecs = liveTotal % 60;
          const hoursEl = document.getElementById('analytics-total-hours');
          if (hoursEl) {
            hoursEl.innerHTML = `${curHrs}h ${curMins}m <span class="text-xs text-emerald-400 font-mono animate-pulse">${curSecs}s</span>`;
          }
        }, 1000);
      }
    } else {
      document.getElementById('analytics-total-hours').innerText = `${data.total_hours || 0} hrs`;
      if (state.analyticsTicker) {
        clearInterval(state.analyticsTicker);
        state.analyticsTicker = null;
      }
    }

    document.getElementById('analytics-total-tracks').innerText = data.total_tracks || 0;
    document.getElementById('analytics-peak-hour').innerText = data.peak_listening_hour || '--';

    // Render Hourly Distribution Bar Chart
    const chartContainer = document.getElementById('analytics-hourly-chart');
    if (chartContainer) {
      chartContainer.innerHTML = '';
      const distribution = data.hourly_distribution || new Array(24).fill(0);
      const maxVal = Math.max(...distribution, 1);

      distribution.forEach((count, hour) => {
        const heightPct = Math.max(8, Math.round((count / maxVal) * 100));
        const bar = document.createElement('div');
        bar.className = 'flex-1 rounded-t-md transition-all duration-300 hover:opacity-80 group relative cursor-pointer';
        bar.style.height = `${heightPct}%`;
        bar.style.backgroundColor = count > 0 ? (heightPct > 65 ? '#8055D9' : '#B9A2F2') : 'rgba(128, 85, 217, 0.15)';
        bar.innerHTML = `
          <div class="hidden group-hover:block absolute bottom-full left-1/2 -translate-x-1/2 mb-1.5 px-2 py-1 bg-[#191820] border border-brand-border rounded-lg text-[10px] font-mono whitespace-nowrap z-30 shadow-xl">
            ${hour}:00 • ${count} plays
          </div>
        `;
        chartContainer.appendChild(bar);
      });
    }

    // Top Artists
    const artistsContainer = document.getElementById('analytics-top-artists');
    if (artistsContainer) {
      artistsContainer.innerHTML = '';
      if (!data.top_artists || data.top_artists.length === 0) {
        artistsContainer.innerHTML = '<div class="p-6 text-center text-xs text-[#6B6A78]">No artist plays recorded yet.</div>';
      } else {
        data.top_artists.forEach((a, i) => {
          const div = document.createElement('div');
          div.className = 'flex items-center justify-between p-3 rounded-xl bg-brand-surface/70 border border-brand-border/30 text-xs';
          div.innerHTML = `
            <div class="flex items-center gap-2.5">
              <span class="font-mono text-[#6B6A78] w-4">${i + 1}</span>
              <span class="font-bold text-white">${escapeHtml(a.track_author)}</span>
            </div>
            <span class="font-semibold text-brand-secondary">${a.play_count} plays</span>
          `;
          artistsContainer.appendChild(div);
        });
      }
    }

    // Top Tracks
    const tracksContainer = document.getElementById('analytics-top-tracks');
    if (tracksContainer) {
      tracksContainer.innerHTML = '';
      if (!data.top_tracks || data.top_tracks.length === 0) {
        tracksContainer.innerHTML = '<div class="p-6 text-center text-xs text-[#6B6A78]">No track plays recorded yet.</div>';
      } else {
        data.top_tracks.forEach((t, i) => {
          const div = document.createElement('div');
          div.className = 'flex items-center justify-between p-3 rounded-xl bg-brand-surface/70 border border-brand-border/30 text-xs';
          div.innerHTML = `
            <div class="flex items-center gap-2.5 min-w-0">
              <span class="font-mono text-[#6B6A78] w-4">${i + 1}</span>
              <img src="${resolveArtUrl(t.thumbnail_url)}" onerror="this.onerror=null;this.src=DEFAULT_LOGO" class="w-7 h-7 rounded-lg object-cover shrink-0">
              <span class="font-bold text-white truncate max-w-xs">${escapeHtml(t.track_title)}</span>
            </div>
            <span class="font-semibold text-brand-secondary shrink-0">${t.play_count} plays</span>
          `;
          tracksContainer.appendChild(div);
        });
      }
    }
  } catch (err) {
    console.warn('Analytics error:', err);
  }
}

function switchAnalyticsTimeframe(tf) {
  state.analyticsTimeframe = tf;
  ['24h', '7d', '30d', '90d', 'all'].forEach(t => {
    const el = document.getElementById(`an-tf-${t}`);
    if (el) {
      if (t === tf) {
        el.className = 'px-3 py-1 rounded-lg font-bold bg-brand-primary text-white';
      } else {
        el.className = 'px-3 py-1 rounded-lg font-semibold text-[#9E9EAD] hover:text-white';
      }
    }
  });
  loadAnalytics();
}

// ------------------- VIEW 8: SYSTEM ADMIN -------------------
async function loadAdminDiagnostics() {
  try {
    const res = await fetch('/api/admin/status');
    if (!res.ok) {
      showToast('System Admin access restricted.', 'error');
      navigateTo('overview');
      return;
    }
    const data = await res.json();
    const container = document.getElementById('admin-details-grid');
    if (!container) return;

    container.innerHTML = `
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Bot Gateway Status</p>
        <p class="text-2xl font-extrabold text-emerald-400 mt-1">${data.status.toUpperCase()}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">${data.bot_name}</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Gateway Latency</p>
        <p class="text-2xl font-extrabold text-brand-secondary mt-1">${data.latency_ms} ms</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">Discord WebSocket Heartbeat</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Connected Discord Guilds</p>
        <p class="text-2xl font-extrabold text-white mt-1">${data.guilds}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">Ecosystem servers</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Active Voice Sessions</p>
        <p class="text-2xl font-extrabold text-purple-400 mt-1">${data.active_voice_sessions}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">${data.total_voice_listeners || 0} active listeners</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Active Radio Streams</p>
        <p class="text-2xl font-extrabold text-brand-secondary mt-1 tabular-nums">${data.active_radio_streams}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">24/7 continuous audio</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Web Clients (/ws)</p>
        <p class="text-2xl font-extrabold text-sky-400 mt-1">${data.web_clients}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">Subscribed dashboard sockets</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">Host Platform</p>
        <p class="text-base font-bold text-white mt-1 truncate">${data.os || 'Windows'}</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">Python ${data.python_version || '3.11'}</p>
      </div>
      <div class="glass-panel p-5 rounded-2xl">
        <p class="text-xs text-[#9E9EAD] font-medium">RAM Utilization</p>
        <p class="text-2xl font-extrabold text-rose-400 mt-1">${data.memory ? data.memory.percent : 42}%</p>
        <p class="text-[11px] text-[#6B6A78] mt-1">${data.memory ? data.memory.used_mb : 512} MB used</p>
      </div>
    `;
  } catch (err) {
    console.warn('Admin status error:', err);
  }
}

// ------------------- USER PREFERENCES MODAL -------------------
function openPreferencesModal() {
  if (state.currentUser && state.legal && !state.legal.accepted) {
    openLegalConsentModal();
    return;
  }
  const modal = document.getElementById('modal-preferences');
  if (modal) {
    modal.classList.remove('hidden');
    _bindAccessibleModal(modal, { lockDismiss: false, onRequestClose: closePreferencesModal });
  }
  if (state.currentUser && state.currentUser.preferences) {
    const p = state.currentUser.preferences;
    if (document.getElementById('pref-timezone')) document.getElementById('pref-timezone').value = p.timezone || 'UTC';
    if (document.getElementById('pref-language')) document.getElementById('pref-language').value = p.language || 'en';
    if (document.getElementById('pref-private-listening')) document.getElementById('pref-private-listening').checked = Boolean(p.private_listening);
  }
  const delBtn = document.getElementById('btn-open-delete-data');
  const delNote = document.getElementById('pref-delete-data-note');
  if (delBtn && delNote) {
    const isRealUser = Boolean(state.currentUser && !state.currentUser.is_demo && String(state.currentUser.id) !== '999888777');
    delBtn.disabled = !isRealUser;
    if (!state.currentUser) {
      delNote.innerText = 'Sign in with Discord to delete personal account data stored on SyncInk Radio.';
    } else if (!isRealUser) {
      delNote.innerText = 'Demo accounts use shared preview data and do not store personal user records.';
    } else {
      delNote.innerText = 'Delete your saved playlists, favorites, history, presets, Spotify link, and AI taste profile.';
    }
  }
}

function closePreferencesModal() {
  const modal = document.getElementById('modal-preferences');
  if (modal) {
    modal.classList.add('hidden');
    _releaseAccessibleModal(modal);
  }
}

async function saveUserPreferences() {
  const timezone = document.getElementById('pref-timezone').value;
  const language = document.getElementById('pref-language').value;
  const private_listening = document.getElementById('pref-private-listening').checked;

  try {
    const res = await fetch('/api/user/preferences', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ timezone, language, private_listening })
    });
    if (res.ok) {
      showToast('Preferences updated successfully!', 'success');
      closePreferencesModal();
      if (state.currentUser) {
        state.currentUser.preferences = { timezone, language, private_listening };
      }
    }
  } catch (e) {
    showToast('Failed to save preferences: ' + e, 'error');
  }
}

// ------------------- ACCESSIBLE MODALS, TERMS ACCEPTANCE, WHAT'S NEW & DATA DELETION -------------------
const WHATS_NEW_STORAGE_KEY = 'syncink_whats_new_seen_version';

function _getBrowserWhatsNewSeen() {
  try {
    return localStorage.getItem(WHATS_NEW_STORAGE_KEY) || '';
  } catch (_) {
    return '';
  }
}

function _setBrowserWhatsNewSeen(version) {
  if (!version) return;
  try {
    localStorage.setItem(WHATS_NEW_STORAGE_KEY, String(version));
  } catch (_) {}
}

function _getFocusableElements(container) {
  if (!container) return [];
  const selectors = 'a[href]:not([disabled]), button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  return Array.from(container.querySelectorAll(selectors)).filter(el => el.offsetParent !== null || el === document.activeElement);
}

function _releaseAccessibleModal(modalEl) {
  if (state._modalTrap && (!modalEl || state._modalTrap.modal === modalEl)) {
    document.removeEventListener('keydown', state._modalTrap.handler, true);
    const prev = state._modalTrap.previousFocus;
    state._modalTrap = null;
    if (prev && typeof prev.focus === 'function' && document.contains(prev)) {
      try { prev.focus(); } catch (_) {}
    }
  }
}

function _bindAccessibleModal(modalEl, { lockDismiss = false, initialFocusEl = null, onRequestClose = null } = {}) {
  _releaseAccessibleModal();
  const previousFocus = document.activeElement;
  const handler = (e) => {
    if (!modalEl || modalEl.classList.contains('hidden')) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      if (!lockDismiss && typeof onRequestClose === 'function') {
        onRequestClose();
      }
      return;
    }
    if (e.key === 'Tab') {
      const focusables = _getFocusableElements(modalEl);
      if (!focusables.length) {
        e.preventDefault();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey) {
        if (document.activeElement === first || !modalEl.contains(document.activeElement)) {
          e.preventDefault();
          last.focus();
        }
      } else {
        if (document.activeElement === last || !modalEl.contains(document.activeElement)) {
          e.preventDefault();
          first.focus();
        }
      }
    }
  };
  document.addEventListener('keydown', handler, true);
  state._modalTrap = { modal: modalEl, handler, previousFocus };

  requestAnimationFrame(() => {
    const focusables = _getFocusableElements(modalEl);
    const target = (initialFocusEl && !initialFocusEl.disabled) ? initialFocusEl : focusables[0];
    if (target && typeof target.focus === 'function') {
      try { target.focus(); } catch (_) {}
    }
  });
}

function _isLegalModalOpen() {
  const m = document.getElementById('modal-legal-consent');
  return Boolean(m && !m.classList.contains('hidden'));
}

function _isLegalGateBlocking() {
  return Boolean(state.currentUser && state.legal && !state.legal.accepted);
}

function handleLegalAcceptanceRequired(payload) {
  if (!state.currentUser) return;
  if (!state.legal) {
    state.legal = {
      policy_version: (payload && payload.policy_version) || '2026-12-17',
      accepted: false,
      needs_acceptance: true
    };
  } else {
    state.legal.accepted = false;
    state.legal.needs_acceptance = true;
    if (payload && payload.policy_version) state.legal.policy_version = payload.policy_version;
  }
  if (!_isLegalModalOpen()) {
    openLegalConsentModal();
  }
}

function openLegalConsentModal() {
  const wnModal = document.getElementById('modal-whats-new');
  if (wnModal && !wnModal.classList.contains('hidden')) {
    wnModal.classList.add('hidden');
  }
  closePreferencesModal();
  const modal = document.getElementById('modal-legal-consent');
  if (!modal) return;
  const verEl = document.getElementById('legal-consent-version');
  if (verEl && state.legal && state.legal.policy_version) {
    verEl.innerText = `Policy version ${state.legal.policy_version}`;
  }
  const cb = document.getElementById('legal-consent-checkbox');
  const acceptBtn = document.getElementById('btn-legal-accept');
  const errEl = document.getElementById('legal-consent-error');
  if (cb) cb.checked = false;
  if (acceptBtn) acceptBtn.disabled = true;
  if (errEl) {
    errEl.classList.add('hidden');
    errEl.innerText = '';
  }
  resolveStaticRouteLinks();
  modal.classList.remove('hidden');
  initIcons(modal);
  _bindAccessibleModal(modal, { lockDismiss: true, initialFocusEl: cb });
}

function onLegalCheckboxChange() {
  const cb = document.getElementById('legal-consent-checkbox');
  const btn = document.getElementById('btn-legal-accept');
  if (btn) btn.disabled = !(cb && cb.checked);
}

async function acceptLegalPolicies() {
  const cb = document.getElementById('legal-consent-checkbox');
  const btn = document.getElementById('btn-legal-accept');
  const errEl = document.getElementById('legal-consent-error');
  if (!cb || !cb.checked) {
    if (errEl) {
      errEl.innerText = 'Please check the box agreeing to the Terms of Use and Privacy Policy.';
      errEl.classList.remove('hidden');
    }
    return;
  }
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/legal/accept', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        accepted: true,
        policy_version: (state.legal && state.legal.policy_version) || '2026-12-17'
      })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      if (errEl) {
        errEl.innerText = data.error || 'Could not record policy acceptance.';
        errEl.classList.remove('hidden');
      }
      if (data.policy_version && state.legal) state.legal.policy_version = data.policy_version;
      if (btn) btn.disabled = false;
      return;
    }
    state.legal = data.legal;
    const modal = document.getElementById('modal-legal-consent');
    if (modal) {
      modal.classList.add('hidden');
      _releaseAccessibleModal(modal);
    }
    showToast('Policies accepted. Welcome to SyncInk Radio!', 'success');
    await loadServers();
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      initWebSocket();
    } else if (state.activeGuildId) {
      state.ws.send(JSON.stringify({ type: 'subscribe', guild_id: state.activeGuildId }));
    }
    await checkSpotifyStatus();
    if (state.currentView && state.currentView !== 'overview') {
      navigateTo(state.currentView);
    } else {
      loadOverviewData();
    }
    await evaluatePostAuthModals();
  } catch (err) {
    if (errEl) {
      errEl.innerText = 'Network error saving your acceptance. Please try again.';
      errEl.classList.remove('hidden');
    }
    if (btn) btn.disabled = false;
  }
}

async function declineLegalPolicies() {
  const btn = document.getElementById('btn-legal-decline');
  if (btn) btn.disabled = true;
  try {
    await fetch('/api/legal/decline', { method: 'POST' });
  } catch (_) {}
  const modal = document.getElementById('modal-legal-consent');
  if (modal) {
    modal.classList.add('hidden');
    _releaseAccessibleModal(modal);
  }
  if (btn) btn.disabled = false;
  if (state.ws) {
    try { state.ws.close(); } catch (_) {}
  }
  state.servers = [];
  state.activeGuildId = null;
  await checkAuthStatus();
  showToast('You declined the policies and were signed out.', 'info');
  switchView('overview');
}

async function evaluatePostAuthModals() {
  if (_isLegalGateBlocking()) {
    openLegalConsentModal();
    return;
  }
  let wn = state.whatsNew;
  if (!wn) {
    try {
      const res = await fetch('/api/whats-new');
      if (res.ok) {
        wn = await res.json();
        state.whatsNew = wn;
      }
    } catch (_) {}
  }
  if (!wn || !wn.version) return;

  const browserSeenSame = _getBrowserWhatsNewSeen() === wn.version;
  if (state.currentUser && !state.currentUser.is_demo) {
    if (wn.seen) {
      _setBrowserWhatsNewSeen(wn.version);
      return;
    }
    if (browserSeenSame) {
      // Do not repeat What's New in the same browser for the same version; sync silently
      try {
        await fetch('/api/whats-new/seen', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ version: wn.version })
        });
        wn.seen = true;
      } catch (_) {}
      return;
    }
    openWhatsNewModal({ manual: false });
    return;
  }

  if (!browserSeenSame && !wn.seen) {
    openWhatsNewModal({ manual: false });
  }
}

async function openWhatsNewModal({ manual = false } = {}) {
  if (!manual && (_isLegalGateBlocking() || _isLegalModalOpen())) {
    return;
  }
  if (_isLegalModalOpen()) {
    return;
  }
  let wn = state.whatsNew;
  if (!wn) {
    try {
      const res = await fetch('/api/whats-new');
      if (res.ok) {
        wn = await res.json();
        state.whatsNew = wn;
      }
    } catch (_) {}
  }
  if (!wn) return;

  const modal = document.getElementById('modal-whats-new');
  if (!modal) return;
  const verEl = document.getElementById('whats-new-version-label');
  const titleEl = document.getElementById('whats-new-title');
  const subEl = document.getElementById('whats-new-subtitle');
  const listEl = document.getElementById('whats-new-items-list');
  const ctaBtn = document.getElementById('btn-whats-new-try-filters');

  if (verEl) verEl.innerText = `Version ${wn.version}`;
  if (titleEl) titleEl.innerText = wn.title || "What's New";
  if (subEl) subEl.innerText = wn.subtitle || '';
  if (ctaBtn && wn.cta_label) ctaBtn.innerText = wn.cta_label;
  if (listEl) {
    listEl.innerHTML = (wn.items || []).slice(0, 4).map(item => `
      <li class="p-3 rounded-xl bg-[#14131a] border border-brand-border/40 space-y-1">
        <p class="text-xs font-bold text-white">${escapeHtml(item.title || '')}</p>
        <p class="text-[11px] text-[#B8B7C7] leading-relaxed">${escapeHtml(item.description || '')}</p>
      </li>
    `).join('');
  }

  modal.classList.remove('hidden');
  initIcons(modal);
  _bindAccessibleModal(modal, {
    lockDismiss: false,
    initialFocusEl: ctaBtn,
    onRequestClose: closeWhatsNewModal
  });
}

function handleWhatsNewBackdropClick(e) {
  if (e && e.target === e.currentTarget) {
    closeWhatsNewModal();
  }
}

async function closeWhatsNewModal() {
  const modal = document.getElementById('modal-whats-new');
  if (modal && !modal.classList.contains('hidden')) {
    modal.classList.add('hidden');
    _releaseAccessibleModal(modal);
  }
  const ver = state.whatsNew && state.whatsNew.version;
  if (ver) {
    _setBrowserWhatsNewSeen(ver);
    state.whatsNew.seen = true;
    try {
      await fetch('/api/whats-new/seen', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version: ver })
      });
    } catch (_) {}
  }
}

async function tryFiltersFromWhatsNew() {
  const targetView = (state.whatsNew && state.whatsNew.cta_view) || 'filters';
  await closeWhatsNewModal();
  navigateTo(targetView);
}

function openDeleteAccountDataModal() {
  if (!state.currentUser || state.currentUser.is_demo || String(state.currentUser.id) === '999888777') {
    showToast('Sign in with Discord to delete personal account data.', 'warning');
    return;
  }
  closePreferencesModal();
  const modal = document.getElementById('modal-delete-account-data');
  if (!modal) return;
  const input = document.getElementById('delete-data-confirm-input');
  const confirmBtn = document.getElementById('btn-confirm-delete-data');
  const errEl = document.getElementById('delete-data-error');
  if (input) input.value = '';
  if (confirmBtn) confirmBtn.disabled = true;
  if (errEl) {
    errEl.classList.add('hidden');
    errEl.innerText = '';
  }
  modal.classList.remove('hidden');
  initIcons(modal);
  _bindAccessibleModal(modal, {
    lockDismiss: false,
    initialFocusEl: input,
    onRequestClose: closeDeleteAccountDataModal
  });
}

function handleDeleteDataBackdropClick(e) {
  if (e && e.target === e.currentTarget) {
    closeDeleteAccountDataModal();
  }
}

function closeDeleteAccountDataModal() {
  const modal = document.getElementById('modal-delete-account-data');
  if (modal) {
    modal.classList.add('hidden');
    _releaseAccessibleModal(modal);
  }
}

function onDeleteConfirmInput() {
  const input = document.getElementById('delete-data-confirm-input');
  const btn = document.getElementById('btn-confirm-delete-data');
  if (btn) {
    btn.disabled = (input ? input.value.trim().toUpperCase() : '') !== 'DELETE';
  }
}

async function confirmDeleteAllUserData() {
  const input = document.getElementById('delete-data-confirm-input');
  const btn = document.getElementById('btn-confirm-delete-data');
  const errEl = document.getElementById('delete-data-error');
  if (!input || input.value.trim().toUpperCase() !== 'DELETE') return;
  if (btn) btn.disabled = true;

  try {
    const res = await fetch('/api/user/data', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmation: 'DELETE' })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      if (errEl) {
        errEl.innerText = data.error || 'Could not delete personal data.';
        errEl.classList.remove('hidden');
      }
      if (btn) btn.disabled = false;
      return;
    }

    try {
      localStorage.removeItem('syncink_active_guild_id');
    } catch (_) {}
    closeDeleteAccountDataModal();
    if (state.ws) {
      try { state.ws.close(); } catch (_) {}
    }
    state.servers = [];
    state.activeGuildId = null;
    state.legal = null;
    await checkAuthStatus();
    await checkSpotifyStatus();
    switchView('overview');
    showToast('All your personal SyncInk Radio data has been permanently deleted.', 'success');
  } catch (err) {
    if (errEl) {
      errEl.innerText = 'Network error while deleting data. Please try again.';
      errEl.classList.remove('hidden');
    }
    if (btn) btn.disabled = false;
  }
}

// ------------------- UTILITIES & TOAST NOTIFICATIONS -------------------
function formatDuration(seconds) {
  if (!seconds || isNaN(seconds) || seconds < 0) return '00:00';
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  const hrs = Math.floor(mins / 60);
  if (hrs > 0) {
    const remMins = mins % 60;
    return `${hrs}:${remMins < 10 ? '0' : ''}${remMins}:${secs < 10 ? '0' : ''}${secs}`;
  }
  return `${mins < 10 ? '0' : ''}${mins}:${secs < 10 ? '0' : ''}${secs}`;
}

function formatRelativeTime(dateStr) {
  if (!dateStr) return '';
  if (dateStr === 'Now Playing') return 'Now Playing';
  try {
    let s = String(dateStr).trim();
    if (s.includes(' ') && !s.includes('T')) {
      s = s.replace(' ', 'T') + 'Z';
    } else if (!s.endsWith('Z') && !s.includes('+') && !s.includes('-')) {
      s += 'Z';
    }
    const d = new Date(s);
    if (isNaN(d.getTime())) return dateStr;
    const now = new Date();
    const diffSec = Math.floor((now - d) / 1000);
    if (diffSec < 0) return 'Just now';
    if (diffSec < 60) return 'Just now';
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
  } catch (e) {
    return dateStr;
  }
}

function escapeHtml(text) {
  if (!text) return '';
  return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

const _toastCooldowns = new Map();

function formatDashboardError(err, fallback = 'Something went wrong. Please try again.') {
  let raw = '';
  if (typeof err === 'string') {
    raw = err;
  } else if (err && typeof err === 'object') {
    raw = err.error || err.message || '';
  }
  let text = String(raw || '').replace(/\s+/g, ' ').trim();
  const noisyPrefixes = /^(?:Error|TypeError|SyntaxError|ReferenceError|Failed to execute command|Failed to load settings|Failed to save settings|Failed to tune station|Failed to save favorite|Failed to update Audia settings|Error playing playlist|Error importing playlist|Error syncing playlist|Error disconnecting Spotify|Failed to remove track|Failed to create playlist|Failed to add track):\s*/i;
  for (let i = 0; i < 3; i++) {
    const stripped = text.replace(noisyPrefixes, '').trim();
    if (stripped === text) break;
    text = stripped;
  }

  if (!text || text === '[object Object]') return fallback;
  if (/<!doctype|<html|unexpected token|unexpected non-whitespace|json\.parse|not valid json/i.test(text)) {
    return 'Server returned an unexpected response. Please try again.';
  }
  if (/failed to fetch|networkerror|network request failed|load failed|err_connection/i.test(text)) {
    return 'Could not reach the server. Check your connection.';
  }
  if (/aborterror|timed out|timeout/i.test(text)) {
    return 'Request timed out. Please try again.';
  }
  if (/traceback|nameerror|attributeerror|keyerror|valueerror/i.test(text)) {
    return fallback;
  }

  if (text.length > 120) {
    const cut = text.slice(0, 117);
    const lastSpace = cut.lastIndexOf(' ');
    return (lastSpace > 70 ? cut.slice(0, lastSpace) : cut).trim() + '...';
  }
  return text;
}

async function readApiPayload(res, fallbackError = 'Request failed. Please try again.') {
  const status = res.status;
  let rawText = '';
  try {
    rawText = await res.text();
  } catch (_) {
    rawText = '';
  }

  let data = null;
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch (_) {
      data = null;
    }
  }

  if (res.ok) {
    return { ok: true, status, data: data || {}, error: null };
  }

  let statusFallback = fallbackError;
  if (status === 401) statusFallback = 'Authentication required. Please log in with Discord.';
  else if (status === 403) statusFallback = 'You do not have permission for this action.';
  else if (status === 404) statusFallback = 'Requested item could not be found.';
  else if (status === 429) statusFallback = 'Too many requests. Please wait a moment.';
  else if (status >= 500) statusFallback = 'Something went wrong on the server. Please try again.';

  const rawMsg = data && typeof data.error === 'string' ? data.error : statusFallback;
  return {
    ok: false,
    status,
    data,
    error: formatDashboardError(rawMsg, statusFallback)
  };
}

function _scheduleToastDismiss(toast, durationMs) {
  if (toast._dismissTimer) {
    clearTimeout(toast._dismissTimer);
  }
  if (toast._removeTimer) {
    clearTimeout(toast._removeTimer);
  }
  toast.style.opacity = '1';
  toast.style.transition = '';
  toast._dismissTimer = setTimeout(() => {
    toast.style.opacity = '0';
    toast.style.transition = 'opacity 0.25s ease';
    toast._removeTimer = setTimeout(() => toast.remove(), 260);
  }, durationMs);
}

function showToast(message, type = 'info', options = {}) {
  const container = document.getElementById('toast-container');
  if (!container) return;

  const cleanMessage = type === 'error'
    ? formatDashboardError(message)
    : String(message || '').replace(/\s+/g, ' ').trim();
  if (!cleanMessage) return;

  const replaceKey = options.replaceKey || '';
  const dedupeKey = `${type}::${cleanMessage.toLowerCase()}`;
  const now = Date.now();
  const durationMs = type === 'error' ? 4500 : 3500;

  let existing = null;
  if (replaceKey) {
    existing = Array.from(container.children).find(el => el.dataset && el.dataset.toastKey === replaceKey) || null;
  }
  if (!existing && type === 'error') {
    existing = Array.from(container.children).find(el => el.classList && el.classList.contains('toast-error')) || null;
  }
  if (!existing) {
    existing = Array.from(container.children).find(el => el.dataset && el.dataset.dedupeKey === dedupeKey) || null;
  }

  if (!existing && !options.force) {
    const lastShown = _toastCooldowns.get(dedupeKey) || 0;
    if (now - lastShown < 2500) {
      return;
    }
  }
  _toastCooldowns.set(dedupeKey, now);

  let iconName = 'info';
  let iconClass = 'text-brand-secondary';
  if (type === 'success') {
    iconName = 'check-circle';
    iconClass = 'text-brand-secondary';
  } else if (type === 'warning') {
    iconName = 'alert-triangle';
    iconClass = 'text-brand-secondary';
  } else if (type === 'error') {
    iconName = 'alert-circle';
    iconClass = 'text-rose-400';
  }

  const toast = existing || document.createElement('div');
  toast.className = `toast toast-${type}`;
  if (replaceKey) {
    toast.dataset.toastKey = replaceKey;
  } else if (toast.dataset.toastKey && !existing) {
    delete toast.dataset.toastKey;
  }
  toast.dataset.dedupeKey = dedupeKey;

  toast.innerHTML = `
    <i data-lucide="${iconName}" class="w-4 h-4 ${iconClass} shrink-0 mt-0.5"></i>
    <span class="flex-1 min-w-0 break-words whitespace-normal leading-snug">${escapeHtml(cleanMessage)}</span>
    <button type="button" onclick="this.closest('.toast')?.remove()" class="text-[#6B6A78] hover:text-white shrink-0 -mr-1 ml-1 transition-colors" aria-label="Dismiss notification">
      <i data-lucide="x" class="w-3.5 h-3.5"></i>
    </button>
  `;

  if (!existing) {
    while (container.children.length >= 2) {
      const oldest = container.firstElementChild;
      if (oldest._dismissTimer) clearTimeout(oldest._dismissTimer);
      if (oldest._removeTimer) clearTimeout(oldest._removeTimer);
      oldest.remove();
    }
    container.appendChild(toast);
  }

  initIcons();
  _scheduleToastDismiss(toast, durationMs);
}

// ------------------- URL QUERY PARAMETER HANDLING -------------------
function checkUrlParams() {
  const fullSearch = window.location.search || (window.location.hash.includes('?') ? '?' + window.location.hash.split('?')[1] : '');
  const urlParams = new URLSearchParams(fullSearch);
  if (urlParams.get('spotify_connected') === 'true') {
    showToast('Spotify account successfully connected to SyncInk Radio!', 'success');
    cleanUrlParam('spotify_connected');
  } else if (urlParams.get('spotify_error')) {
    showToast('Spotify connection failed: ' + decodeURIComponent(urlParams.get('spotify_error')), 'error');
    cleanUrlParam('spotify_error');
  }
}

function cleanUrlParam(param) {
  try {
    const url = new URL(window.location.href);
    url.searchParams.delete(param);
    let hash = window.location.hash;
    if (hash.includes(param)) {
      const parts = hash.split('?');
      if (parts[1]) {
        const hp = new URLSearchParams(parts[1]);
        hp.delete(param);
        const rest = hp.toString();
        hash = parts[0] + (rest ? '?' + rest : '');
      }
    }
    const cleanUrl = url.pathname + (url.search ? url.search : '') + hash;
    window.history.replaceState({}, document.title, cleanUrl);
  } catch (e) {
    // Ignore error
  }
}

// ------------------- SPOTIFY ACCOUNT DASHBOARD INTEGRATION -------------------
async function checkSpotifyStatus() {
  try {
    const res = await fetch('/api/spotify/status');
    const data = await res.json();
    state.spotify = data;

    const badge = document.getElementById('spotify-lib-badge');
    const desc = document.getElementById('spotify-lib-desc');
    const actions = document.getElementById('spotify-lib-actions');
    const prefDesc = document.getElementById('pref-spotify-status-desc');
    const prefBtnWrap = document.getElementById('pref-spotify-btn-container');
    const quickImportWrap = document.getElementById('spotify-quick-import-wrap');

    if (data.connected) {
      const displayName = escapeHtml(data.display_name || 'Spotify User');
      if (badge) {
        badge.className = 'px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30';
        badge.textContent = 'Connected';
      }
      if (desc) {
        desc.innerHTML = `Linked as <strong class="text-white">@${displayName}</strong> • Stream private playlists and sync taste profiles with Audia AI.`;
      }
      if (actions) {
        actions.innerHTML = `
          <button onclick="openImportPlaylistModal()" class="px-3 py-1.5 rounded-xl text-xs font-bold bg-[#1db954] hover:bg-[#1ed760] text-black transition-all flex items-center gap-1.5 shadow-md shadow-[#1db954]/20">
            <i data-lucide="folder-down" class="w-3.5 h-3.5"></i> My Playlists
          </button>
          <button onclick="openImportPlaylistModal(true)" class="px-3 py-1.5 rounded-xl text-xs font-semibold text-emerald-400 bg-emerald-500/10 border border-emerald-500/30 hover:bg-emerald-500/20 transition-all flex items-center gap-1">
            <i data-lucide="plus" class="w-3.5 h-3.5"></i> Add Public Playlist
          </button>
          <button onclick="openSpotifyDisconnectModal()" class="px-3 py-1.5 rounded-xl text-xs font-semibold text-rose-400 bg-rose-500/10 border border-rose-500/30 hover:bg-rose-500/20 transition-all flex items-center gap-1">
            <i data-lucide="unlink" class="w-3.5 h-3.5"></i> Unlink
          </button>
        `;
      }
      if (prefDesc) {
        prefDesc.innerHTML = `Connected as <span class="text-white font-semibold">${displayName}</span>`;
      }
      if (prefBtnWrap) {
        prefBtnWrap.innerHTML = `
          <button type="button" onclick="openSpotifyDisconnectModal()" class="px-3 py-1.5 rounded-xl text-xs font-semibold text-rose-400 bg-rose-500/10 border border-rose-500/30 hover:bg-rose-500/20 transition-all">
            Disconnect
          </button>
        `;
      }
      if (quickImportWrap) {
        quickImportWrap.classList.remove('hidden');
        loadUserSpotifyPlaylists();
      }
    } else {
      if (badge) {
        badge.className = 'px-2 py-0.5 rounded-full text-[10px] font-semibold bg-white/10 text-[#9E9EAD]';
        badge.textContent = 'Not Connected';
      }
      if (desc) {
        desc.textContent = 'Connect your Spotify account to import personal playlists and sync taste profiles with Audia AI.';
      }
      if (actions) {
        actions.innerHTML = `
          <button id="btn-spotify-connect" onclick="connectSpotify()" class="px-4 py-2 rounded-xl text-xs font-bold bg-[#1db954] hover:bg-[#1ed760] text-black transition-all flex items-center gap-1.5 shadow-lg shadow-[#1db954]/20">
            <i data-lucide="link" class="w-3.5 h-3.5"></i> Connect Spotify
          </button>
        `;
      }
      if (prefDesc) {
        prefDesc.textContent = 'Not connected';
      }
      if (prefBtnWrap) {
        prefBtnWrap.innerHTML = `
          <button type="button" onclick="connectSpotify()" class="px-3 py-1.5 rounded-xl text-xs font-bold bg-[#1db954] hover:bg-[#1ed760] text-black transition-all flex items-center gap-1 shadow-md shadow-[#1db954]/20">
            <i data-lucide="link" class="w-3 h-3"></i> Connect
          </button>
        `;
      }
      if (quickImportWrap) {
        quickImportWrap.classList.add('hidden');
      }
    }
    initIcons();
  } catch (err) {
    console.warn('[Spotify Status Check Error]', err);
  }
}

function connectSpotify() {
  if (!state.currentUser) {
    showToast('Please log in with Discord first to connect your Spotify account!', 'warning');
    return;
  }
  window.location.href = `${BASE_PATH}/api/spotify/connect`;
}

function openSpotifyDisconnectModal() {
  const modal = document.getElementById('modal-confirm-spotify-disconnect');
  if (modal) modal.classList.remove('hidden');
}

function closeSpotifyDisconnectModal(e) {
  if (e && e.target !== e.currentTarget && e.target !== document.getElementById('modal-confirm-spotify-disconnect')) return;
  const modal = document.getElementById('modal-confirm-spotify-disconnect');
  if (modal) modal.classList.add('hidden');
}

async function performSpotifyDisconnect() {
  try {
    const res = await fetch('/api/spotify/disconnect', { method: 'POST' });
    const result = await readApiPayload(res, 'Failed to disconnect Spotify.');
    const data = result.data || {};
    if (result.ok && data.success) {
      showToast('Spotify account disconnected successfully.', 'info');
      closeSpotifyDisconnectModal();
      await checkSpotifyStatus();
    } else {
      showToast(result.error || 'Failed to disconnect Spotify.', 'error');
    }
  } catch (err) {
    showToast(formatDashboardError(err, 'Could not disconnect Spotify.'), 'error');
  }
}

async function loadUserSpotifyPlaylists() {
  const select = document.getElementById('spotify-quick-playlist-select');
  if (!select) return;

  try {
    const res = await fetch('/api/spotify/playlists');
    if (!res.ok) return;
    const data = await res.json();
    if (data.playlists && Array.isArray(data.playlists)) {
      state.spotifyPlaylists = data.playlists;
      if (data.playlists.length > 0) {
        let html = '<option value="">Select a playlist to auto-fill...</option>';
        data.playlists.forEach((p) => {
          html += `<option value="${escapeHtml(p.url)}" data-name="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${p.tracks_total} tracks)</option>`;
        });
        select.innerHTML = html;
      } else {
        select.innerHTML = '<option value="">No playlists saved yet — paste a link below!</option>';
      }
    }
  } catch (e) {
    console.warn('[Load Spotify Playlists Error]', e);
  }
}

async function quickAddSpotifyPlaylist() {
  const input = document.getElementById('spotify-quick-add-url');
  if (!input) return;
  const url = input.value.trim();
  if (!url) {
    showToast('Please paste a public Spotify playlist link!', 'warning');
    return;
  }

  const btn = document.getElementById('btn-quick-add-spotify');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i data-lucide="loader" class="w-3 h-3 animate-spin"></i><span>Syncing...</span>';
    initIcons();
  }

  try {
    const res = await fetch('/api/spotify/playlists/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: url })
    });
    const result = await readApiPayload(res, 'Failed to sync Spotify playlist.');
    const data = result.data || {};
    if (result.ok && data.success && data.playlist) {
      showToast(`Added "${data.playlist.name}" (${data.playlist.tracks_total} tracks) to your Spotify library!`, 'success');
      input.value = '';
      await loadUserSpotifyPlaylists();
      onSelectSpotifyQuickPlaylist(data.playlist.url);
      const urlInput = document.getElementById('import-playlist-url');
      if (urlInput) urlInput.value = data.playlist.url;
      const nameInput = document.getElementById('import-playlist-name');
      if (nameInput) nameInput.value = data.playlist.name;
    } else {
      showToast(result.error || 'Failed to sync Spotify playlist. Please ensure the link is public.', 'error');
    }
  } catch (err) {
    showToast(formatDashboardError(err, 'Could not sync Spotify playlist.'), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<i data-lucide="plus" class="w-3 h-3"></i><span>Sync Link</span>';
      initIcons();
    }
  }
}

function onSelectSpotifyQuickPlaylist(url) {
  if (!url) return;
  const select = document.getElementById('spotify-quick-playlist-select');
  const opt = select ? select.options[select.selectedIndex] : null;
  const pName = opt ? opt.getAttribute('data-name') : '';

  const urlInput = document.getElementById('import-playlist-url');
  if (urlInput) urlInput.value = url;

  const nameInput = document.getElementById('import-playlist-name');
  if (nameInput && (!nameInput.value.trim() || importDestMode === 'new')) {
    nameInput.value = pName;
  }
}

// ------------------- ROUTE LINK & LIVE SIDEBAR TELEMETRY -------------------
function resolveStaticRouteLinks() {
  document.querySelectorAll('a[data-route-link]').forEach(el => {
    const target = el.getAttribute('data-route-link');
    if (target) {
      el.href = `${BASE_PATH}/${target}`;
    }
  });
}

async function refreshSidebarStatus() {
  const dotIds = ['gateway-dot', 'mobile-gateway-dot'];
  const pingIds = ['sidebar-status-ping', 'mobile-status-ping'];
  const railDot = document.getElementById('gateway-dot-rail');

  try {
    const res = await fetch('/api/status', { cache: 'no-store' });
    if (!res.ok) return;
    const d = await res.json();
    const isOp = d.status === 'operational' || d.is_online;
    const pingText = (typeof d.ping_ms === 'number')
      ? `${d.ping_ms} ms`
      : (typeof d.db_latency_ms === 'number' ? `${d.db_latency_ms} ms` : 'Live');

    dotIds.forEach(id => {
      const dot = document.getElementById(id);
      if (dot) {
        dot.className = isOp
          ? 'w-2.5 h-2.5 rounded-full bg-emerald-400 shrink-0 shadow-[0_0_8px_rgba(52,211,153,0.6)]'
          : 'w-2.5 h-2.5 rounded-full bg-brand-secondary shrink-0';
      }
    });
    if (railDot) {
      railDot.className = isOp
        ? 'absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-emerald-400'
        : 'absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-brand-secondary';
    }
    pingIds.forEach(id => {
      const el = document.getElementById(id);
      if (el) {
        const badgeCls = id === 'sidebar-status-ping' ? ' nav-badge' : '';
        el.textContent = pingText;
        el.className = isOp
          ? `ml-auto font-mono text-[11px] font-semibold text-emerald-400 tabular-nums${badgeCls}`
          : `ml-auto font-mono text-[11px] font-semibold text-brand-secondary tabular-nums${badgeCls}`;
      }
    });
  } catch (e) {
    dotIds.forEach(id => {
      const dot = document.getElementById(id);
      if (dot) dot.className = 'w-2.5 h-2.5 rounded-full bg-rose-400 shrink-0';
    });
    if (railDot) railDot.className = 'absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-rose-400';
    pingIds.forEach(id => {
      const el = document.getElementById(id);
      if (el) {
        const badgeCls = id === 'sidebar-status-ping' ? ' nav-badge' : '';
        el.textContent = 'Offline';
        el.className = `ml-auto font-mono text-[11px] font-semibold text-rose-400 tabular-nums${badgeCls}`;
      }
    });
  }
}

// ------------------- AUDIO FILTERS & CUSTOM STUDIO -------------------
const FILTER_DEFAULT_PARAMS = {
  bass: 0.0,
  mid: 0.0,
  treble: 0.0,
  speed: 1.0,
  pitch: 1.0,
  rotation: 0.0,
  reverb: 0.0,
  width: 0.0
};

const FILTER_SVG_MAP = {
  off: 'static/filter-icons/filter_off.svg',
  mobile_clarity: 'static/filter-icons/filter_mobile.svg',
  spatial_8d: 'static/filter-icons/filter_spatial8d.svg',
  concert_hall: 'static/filter-icons/filter_concert_hall.svg',
  live_arena: 'static/filter-icons/filter_live_arena.svg',
  studio_master: 'static/filter-icons/filter_studio_master.svg',
  deep_bass: 'static/filter-icons/filter_deep_bass.svg',
  crystal_vocals: 'static/filter-icons/filter_crystal_vocals.svg',
  vocal_reduction: 'static/filter-icons/filter_vocal_reduction.svg',
  lofi_lounge: 'static/filter-icons/filter_lofi_lounge.svg',
  nightfall: 'static/filter-icons/filter_nightfall.svg',
  slowed_reverie: 'static/filter-icons/filter_slowed_reverie.svg',
  vintage_vinyl: 'static/filter-icons/filter_vintage_vinyl.svg',
  cinematic: 'static/filter-icons/filter_cinematic.svg',
  underwater: 'static/filter-icons/filter_underwater.svg',
  custom: 'static/filter-icons/filter_custom.svg'
};

function formatFilterParamValue(key, rawVal) {
  const v = Number.isFinite(Number(rawVal)) ? Number(rawVal) : 0;
  const rounded = Math.round(v * 100) / 100;
  if (key === 'bass' || key === 'mid' || key === 'treble') {
    const sign = rounded > 0 ? '+' : '';
    return `${sign}${rounded} dB`;
  }
  if (key === 'speed' || key === 'pitch') {
    return `${rounded.toFixed(2)}x`;
  }
  if (key === 'width' && rounded > 0) {
    return `+${rounded}`;
  }
  return `${rounded}`;
}

function getFilterSvgPath(filterId) {
  const key = (filterId || 'off').toLowerCase();
  const rel = FILTER_SVG_MAP[key] || 'static/filter-icons/filter_off.svg';
  return BASE_PATH ? `${BASE_PATH}/${rel}` : rel;
}

function showFilterErrorBanner(message) {
  const banner = document.getElementById('filters-error-banner');
  const txt = document.getElementById('filters-error-text');
  if (!banner || !txt) return;
  const clean = formatDashboardError(message, 'Could not update audio filter.');
  state.filters.lastError = clean;
  txt.textContent = clean;
  banner.classList.remove('hidden');
}

function hideFilterErrorBanner() {
  const banner = document.getElementById('filters-error-banner');
  if (banner) banner.classList.add('hidden');
  state.filters.lastError = null;
}

function syncFiltersStateFromPlayback(data, options = {}) {
  if (!data || typeof data !== 'object') return;
  const f = state.filters;
  const fromLocal = !!options.fromLocalApply;
  const localBusy = !fromLocal && (
    f.draggingKeys.size > 0 ||
    f._pendingApplyCount > 0 ||
    (Date.now() - (f._lastLocalCommitAt || 0) < 1800)
  );

  if (data.is_live_radio !== undefined) {
    f.isLiveRadio = !!data.is_live_radio;
  }
  if (data.current_track !== undefined) {
    f.nothingPlaying = !data.current_track;
  }

  if (!localBusy) {
    if (data.active_filter !== undefined) {
      f.activeFilter = String(data.active_filter || 'off').toLowerCase();
    }
    if (data.active_filter_name !== undefined) {
      f.activeFilterName = String(data.active_filter_name || 'Off (Clean Default)');
    }
    if (data.active_speed !== undefined) {
      f.activeSpeed = Number(data.active_speed || 1.0);
    }
    if (data.active_filter_headphones !== undefined) {
      f.headphonesRecommended = !!data.active_filter_headphones;
    }
    if (data.active_filter_speed_locked !== undefined) {
      f.speedDisabledForLive = !!data.active_filter_speed_locked;
    }
    if (data.active_filter_params && typeof data.active_filter_params === 'object') {
      f.activeParams = Object.assign({}, FILTER_DEFAULT_PARAMS, data.active_filter_params);
      refreshFilterSlidersFromState();
    }
  }

  // Update sidebar & mobile nav active filter badge without touching scroll or layout
  ['nav-filter-active-badge', 'mobile-nav-filter-badge'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (f.activeFilter && f.activeFilter !== 'off') {
      const nextBadge = f.activeFilter === 'custom' ? 'EQ' : 'ON';
      if (el.textContent !== nextBadge) el.textContent = nextBadge;
      el.classList.remove('hidden');
    } else {
      el.classList.add('hidden');
    }
  });

  if (state.currentView === 'filters' && f.loaded) {
    renderFiltersHeaderAndNotices();
    syncFilterCardsVisualState();
    syncCustomStudioLockState();
  }
}

async function loadFiltersView() {
  hideFilterErrorBanner();
  const groupsEl = document.getElementById('filters-groups-container');
  const slidersEl = document.getElementById('filters-custom-sliders-grid');

  if (!state.currentUser) {
    state.filters.loaded = false;
    state.filters.canControl = false;
    state.filters.permissionReason = 'Sign in with Discord to view and control server audio filters.';
    renderFiltersHeaderAndNotices();
    if (groupsEl) {
      groupsEl.innerHTML = `
        <div class="glass-panel p-8 rounded-3xl text-center border border-brand-primary/30 space-y-3">
          <h3 class="text-lg font-bold text-white">Discord Login Required</h3>
          <p class="text-xs sm:text-sm text-[#9E9EAD] max-w-md mx-auto">Sign in with your Discord account to access live audio presets, Custom Studio sliders, and saved mixes for your server.</p>
          <a href="${BASE_PATH}/api/auth/discord/login" class="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold bg-[#8232FC] hover:bg-[#9F5CFC] text-white transition-colors">
            Login with Discord
          </a>
        </div>`;
    }
    if (slidersEl) slidersEl.innerHTML = '';
    return;
  }

  if (String(state.currentUser.id) === '999888777' || !state.activeGuildId) {
    state.filters.loaded = false;
    state.filters.canControl = false;
    state.filters.permissionReason = String(state.currentUser.id) === '999888777'
      ? 'Demo mode cannot inspect or change live Discord server filters. Log in with Discord first.'
      : 'Select a Discord server in the top bar to manage its audio filters.';
    renderFiltersHeaderAndNotices();
    if (groupsEl) groupsEl.innerHTML = '';
    if (slidersEl) slidersEl.innerHTML = '';
    return;
  }

  state.filters.loading = true;
  renderFiltersHeaderAndNotices();

  try {
    const res = await fetch(`/api/servers/${state.activeGuildId}/filters`, { cache: 'no-store' });
    const result = await readApiPayload(res, 'Could not load audio filters for this server.');
    if (!result.ok) {
      const errMsg = result.error || 'Could not load audio filters.';
      showFilterErrorBanner(errMsg);
      if (groupsEl) groupsEl.innerHTML = '';
      if (slidersEl) slidersEl.innerHTML = '';
      state.filters.loaded = false;
      return;
    }

    const d = result.data || {};
    state.filters.loaded = true;
    state.filters.activeFilter = (d.active_filter || 'off').toLowerCase();
    state.filters.activeFilterName = d.active_filter_name || 'Off (Clean Default)';
    state.filters.activeParams = Object.assign({}, FILTER_DEFAULT_PARAMS, d.active_params || {});
    state.filters.activeSpeed = Number(d.active_speed || 1.0);
    state.filters.headphonesRecommended = !!d.headphones_recommended;
    state.filters.speedDisabledForLive = !!d.speed_disabled_for_live;
    state.filters.nothingPlaying = !!d.nothing_playing;
    state.filters.isLiveRadio = !!d.is_live_radio;
    state.filters.canControl = !!d.can_control;
    state.filters.permissionReason = d.permission_reason || null;
    state.filters.groups = Array.isArray(d.groups) ? d.groups : [];
    state.filters.customSpecs = Array.isArray(d.custom_params) ? d.custom_params : [];
    state.filters.savedPresets = Array.isArray(d.saved_presets) ? d.saved_presets : [];

    renderFiltersHeaderAndNotices();
    renderFilterGroupsGrid();
    renderCustomFilterStudio();
    renderSavedCustomPresetsSelect();
  } catch (err) {
    showFilterErrorBanner(formatDashboardError(err, 'Failed to fetch audio filters.'));
  } finally {
    state.filters.loading = false;
  }
}

function renderFiltersHeaderAndNotices() {
  const f = state.filters;
  const activeId = f.activeFilter || 'off';
  const svgEl = document.getElementById('filters-active-svg');
  const headingEl = document.getElementById('filters-page-heading');
  const subtitleEl = document.getElementById('filters-active-subtitle');
  const speedEl = document.getElementById('filters-speed-pill');
  const hpEl = document.getElementById('filters-headphones-pill');
  const noticeEl = document.getElementById('filters-notice-banner');
  const offBtn = document.getElementById('btn-filters-turn-off');

  if (svgEl && svgEl.getAttribute('src') !== getFilterSvgPath(activeId)) {
    svgEl.src = getFilterSvgPath(activeId);
  }
  if (headingEl) {
    const nextHeading = activeId === 'off'
      ? 'Off (Clean Default)'
      : (f.activeFilterName || activeId);
    if (headingEl.textContent !== nextHeading) headingEl.textContent = nextHeading;
  }
  if (subtitleEl) {
    let matchedDesc = 'Natural 48 kHz clean audio.';
    if (activeId === 'custom') {
      matchedDesc = 'Custom Mixing Desk active.';
    } else {
      for (const grp of f.groups || []) {
        const hit = (grp.filters || []).find(item => item.id === activeId);
        if (hit && hit.description) {
          matchedDesc = hit.description;
          break;
        }
      }
    }
    if (subtitleEl.textContent !== matchedDesc) subtitleEl.textContent = matchedDesc;
  }
  if (speedEl) {
    const nextSpd = `${Number(f.activeSpeed || 1.0).toFixed(2)}x`;
    if (speedEl.textContent !== nextSpd) speedEl.textContent = nextSpd;
  }
  if (hpEl) {
    hpEl.classList.toggle('hidden', !f.headphonesRecommended);
  }
  if (offBtn) {
    offBtn.disabled = !f.canControl || f.applyingId !== null || activeId === 'off';
  }

  if (noticeEl) {
    let tone = '';
    let msg = '';
    if (!f.canControl && f.permissionReason) {
      tone = 'border-amber-400/35 bg-amber-500/10 text-amber-100';
      msg = f.permissionReason;
    } else if (f.isLiveRadio) {
      tone = 'border-[#8232FC]/40 bg-[#8232FC]/10 text-[#E4E3F0]';
      msg = 'Live Radio active: Tone & Space apply live; Speed and Pitch stay locked at 1.00x.';
    } else if (f.nothingPlaying) {
      tone = 'border-white/10 bg-[#101014] text-[#D1D0DF]';
      msg = 'Nothing is playing — select a filter or dial faders to arm for your next track.';
    }
    if (msg) {
      const nextCls = `mt-3.5 px-3.5 py-2.5 rounded-xl border text-xs flex items-center gap-2.5 ${tone}`;
      if (noticeEl.className !== nextCls) noticeEl.className = nextCls;
      if (noticeEl.textContent !== msg) noticeEl.textContent = msg;
      noticeEl.classList.remove('hidden');
    } else {
      noticeEl.classList.add('hidden');
    }
  }
}

function renderFilterGroupsGrid() {
  const container = document.getElementById('filters-groups-container');
  if (!container) return;
  const f = state.filters;
  container.innerHTML = '';

  for (const grp of f.groups || []) {
    const section = document.createElement('section');
    section.className = 'space-y-2.5';
    section.setAttribute('aria-label', grp.title);

    const headerRow = document.createElement('div');
    headerRow.className = 'flex items-center justify-between px-0.5';
    headerRow.innerHTML = `
      <h3 class="text-xs font-mono uppercase tracking-wider font-semibold text-[#D1D0DF]">${escapeHtml(grp.title)}</h3>
      <span class="text-[11px] font-mono text-[#6B6A78]">${(grp.filters || []).length}</span>`;
    section.appendChild(headerRow);

    const grid = document.createElement('div');
    grid.className = 'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5';

    for (const item of grp.filters || []) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.filterId = item.id;
      const isActive = f.activeFilter === item.id;
      const isLoading = f.applyingId === item.id;
      btn.className = `filter-card${isActive ? ' filter-card-active' : ''}${isLoading ? ' filter-card-loading' : ''}`;
      btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
      if (isLoading) btn.setAttribute('aria-busy', 'true');
      btn.disabled = !f.canControl || (f.applyingId !== null && item.id !== 'custom');

      const svgSrc = BASE_PATH ? `${BASE_PATH}/${item.svg_url}` : item.svg_url;
      const hpTag = item.headphones_recommended
        ? '<span class="px-1.5 py-0.5 rounded bg-[#101014] text-[#B882FA] text-[10px] font-medium border border-white/10">Headphones</span>'
        : '';

      btn.innerHTML = `
        <div class="w-full flex items-center justify-between gap-2">
          <div class="w-9 h-9 rounded-lg bg-[#101014] border border-white/10 flex items-center justify-center p-1.5 shrink-0">
            <img src="${escapeHtml(svgSrc)}" alt="" class="w-full h-full object-contain" aria-hidden="true">
          </div>
          <div class="filter-card-badge-slot flex items-center gap-1.5">
            ${isLoading ? '<span class="filter-spinner" aria-hidden="true"></span><span class="text-[11px] font-mono text-[#B882FA]">Applying</span>' : (isActive ? '<span class="px-2 py-0.5 rounded bg-[#8232FC] text-white text-[10px] font-mono font-bold tracking-wide">ACTIVE</span>' : '')}
          </div>
        </div>
        <div class="w-full min-w-0 space-y-0.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="text-sm font-semibold text-white truncate">${escapeHtml(item.name)}</span>
            ${hpTag}
          </div>
          <p class="text-xs text-[#8C8B9C] leading-snug line-clamp-2">${escapeHtml(item.description)}</p>
        </div>`;

      btn.addEventListener('click', () => {
        if (item.id === 'custom') {
          focusCustomFilterStudio();
        } else {
          applyGuildFilter(item.id);
        }
      });

      grid.appendChild(btn);
    }

    section.appendChild(grid);
    container.appendChild(section);
  }
}

function syncFilterCardsVisualState() {
  const f = state.filters;
  document.querySelectorAll('#filters-groups-container .filter-card[data-filter-id]').forEach(btn => {
    const id = btn.getAttribute('data-filter-id');
    const isActive = f.activeFilter === id;
    const isLoading = f.applyingId === id;
    btn.classList.toggle('filter-card-active', isActive);
    btn.classList.toggle('filter-card-loading', isLoading);
    btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
    if (isLoading) btn.setAttribute('aria-busy', 'true');
    else btn.removeAttribute('aria-busy');
    btn.disabled = !f.canControl || (f.applyingId !== null && id !== 'custom');

    const slot = btn.querySelector('.filter-card-badge-slot');
    if (slot) {
      const nextMode = isLoading ? 'loading' : (isActive ? 'active' : 'idle');
      if (slot.dataset.badgeMode !== nextMode) {
        slot.dataset.badgeMode = nextMode;
        if (nextMode === 'loading') {
          slot.innerHTML = '<span class="filter-spinner" aria-hidden="true"></span><span class="text-[11px] font-mono text-[#B882FA]">Applying</span>';
        } else if (nextMode === 'active') {
          slot.innerHTML = '<span class="px-2 py-0.5 rounded bg-[#8232FC] text-white text-[10px] font-mono font-bold tracking-wide">ACTIVE</span>';
        } else {
          slot.innerHTML = '';
        }
      }
    }
  });
}

const STUDIO_CONSOLE_BAYS = [
  { id: 'tone', title: 'Tone', keys: ['bass', 'mid', 'treble'] },
  { id: 'time', title: 'Time', keys: ['speed', 'pitch'] },
  { id: 'space', title: 'Space', keys: ['rotation', 'reverb', 'width'] }
];

const STUDIO_SHORT_LABELS = {
  bass: 'Bass',
  mid: 'Mid',
  treble: 'Treble',
  speed: 'Speed',
  pitch: 'Pitch',
  rotation: '8D',
  reverb: 'Reverb',
  width: 'Width'
};

function snapFaderValue(spec, rawVal) {
  const min = Number(spec.min);
  const max = Number(spec.max);
  const step = Number(spec.step) || 0.05;
  const clamped = Math.max(min, Math.min(max, Number(rawVal)));
  const snapped = min + Math.round((clamped - min) / step) * step;
  return Math.max(min, Math.min(max, Math.round(snapped * 100) / 100));
}

function updateFilterEqCurveSVG() {
  const pathEl = document.getElementById('filters-eq-curve-path');
  const areaEl = document.getElementById('filters-eq-curve-area');
  const readoutEl = document.getElementById('filters-eq-readout');
  const p = state.filters.activeParams || FILTER_DEFAULT_PARAMS;
  const bass = Number(p.bass || 0);
  const mid = Number(p.mid || 0);
  const treble = Number(p.treble || 0);

  if (readoutEl) {
    readoutEl.textContent = `Bass ${formatFilterParamValue('bass', bass)} · Mid ${formatFilterParamValue('mid', mid)} · Treble ${formatFilterParamValue('treble', treble)}`;
  }
  if (!pathEl || !areaEl) return;

  const width = 600;
  const baseY = 65; // 0 dB centerline
  const pxPerDb = 4.0; // +-14 dB -> ~9..121px inside 130px viewBox
  const minF = 20;
  const maxF = 20000;
  const logMin = Math.log10(minF);
  const logSpan = Math.log10(maxF) - logMin;
  const points = [];
  const samples = 56;

  for (let i = 0; i <= samples; i++) {
    const frac = i / samples;
    const freq = Math.pow(10, logMin + frac * logSpan);
    const lowShelf = 1.0 / (1.0 + Math.pow(freq / 115.0, 2.2));
    const midBell = Math.exp(-Math.pow(Math.log10(freq / 1000.0) / 0.42, 2));
    const highShelf = 1.0 / (1.0 + Math.pow(4200.0 / freq, 2.2));
    const db = Math.max(-14, Math.min(14, bass * lowShelf + mid * midBell + treble * highShelf));
    const x = Math.round(frac * width * 10) / 10;
    const y = Math.round((baseY - db * pxPerDb) * 10) / 10;
    points.push(`${x},${y}`);
  }

  const lineD = `M${points.join(' L')}`;
  const areaD = `${lineD} L${width},${baseY} L0,${baseY} Z`;
  pathEl.setAttribute('d', lineD);
  areaEl.setAttribute('d', areaD);
}

function setSliderVisualAndState(key, value) {
  const f = state.filters;
  const spec = f._sliderSpecMap[key];
  const nextVal = spec ? snapFaderValue(spec, value) : Number(value);
  f.activeParams[key] = nextVal;

  const channel = document.querySelector(`.studio-channel[data-slider-row="${key}"]`);
  const slider = document.getElementById(`filter-slider-${key}`);
  const valEl = document.getElementById(`filter-val-${key}`);

  if (slider && Number(slider.value) !== nextVal) {
    slider.value = String(nextVal);
  }
  if (valEl) {
    valEl.textContent = formatFilterParamValue(key, nextVal);
  }
  if (channel && spec) {
    const span = Math.max(1e-6, spec.max - spec.min);
    const pct = Math.max(0, Math.min(100, ((nextVal - spec.min) / span) * 100));
    const neutralPct = Math.max(0, Math.min(100, ((spec.default - spec.min) / span) * 100));
    const fillStart = Math.min(pct, neutralPct);
    const fillSize = Math.abs(pct - neutralPct);
    channel.style.setProperty('--fader-pct', `${pct.toFixed(2)}%`);
    channel.style.setProperty('--neutral-pct', `${neutralPct.toFixed(2)}%`);
    channel.style.setProperty('--fill-start', `${fillStart.toFixed(2)}%`);
    channel.style.setProperty('--fill-size', `${fillSize.toFixed(2)}%`);
  }
  if (key === 'bass' || key === 'mid' || key === 'treble') {
    updateFilterEqCurveSVG();
  }
}

function resetSingleFilterParam(key) {
  const f = state.filters;
  if (!f.canControl) {
    showFilterErrorBanner(f.permissionReason || 'You do not have DJ permission to change filters on this server.');
    return;
  }
  const spec = f._sliderSpecMap[key];
  const dft = spec ? spec.default : FILTER_DEFAULT_PARAMS[key];
  if (f.isLiveRadio && (key === 'speed' || key === 'pitch')) return;
  f._lastLocalCommitAt = Date.now();
  setSliderVisualAndState(key, dft);
  commitCustomFilterSliders();
}

function renderCustomFilterStudio() {
  const grid = document.getElementById('filters-custom-sliders-grid');
  if (!grid) return;
  const f = state.filters;
  grid.innerHTML = '';

  const specByKey = {};
  for (const spec of f.customSpecs || []) {
    specByKey[spec.key] = spec;
  }
  f._sliderSpecMap = specByKey;

  for (const bay of STUDIO_CONSOLE_BAYS) {
    const bayEl = document.createElement('div');
    bayEl.className = 'studio-bay';
    bayEl.dataset.bay = bay.id;
    bayEl.innerHTML = `
      <div class="flex items-center justify-between border-b border-white/10 pb-2">
        <span class="text-[11px] font-mono uppercase tracking-widest font-semibold text-[#B882FA]">${escapeHtml(bay.title)}</span>
        <span class="text-[10px] font-mono text-[#6B6A78]">${bay.keys.length} ch</span>
      </div>`;

    const chList = document.createElement('div');
    chList.className = 'studio-bay-channels';

    for (const key of bay.keys) {
      const spec = specByKey[key];
      if (!spec) continue;
      const curVal = Number(f.activeParams[key] !== undefined ? f.activeParams[key] : spec.default);
      const shortLabel = STUDIO_SHORT_LABELS[key] || spec.label;

      const wrap = document.createElement('div');
      wrap.className = 'studio-channel';
      wrap.dataset.sliderRow = key;

      wrap.innerHTML = `
        <div class="studio-channel-head flex items-center justify-between gap-2 w-full">
          <div class="min-w-0 flex items-center gap-1.5">
            <label for="filter-slider-${escapeHtml(key)}" class="text-xs font-semibold text-white truncate">${escapeHtml(shortLabel)}</label>
            <span id="filter-live-tag-${escapeHtml(key)}" class="hidden px-1 py-0.5 rounded bg-amber-500/15 text-amber-200 text-[9px] font-mono">1.00x</span>
          </div>
          <span id="filter-val-${escapeHtml(key)}" class="studio-channel-val px-2 py-0.5 rounded bg-[#101014] border border-white/10 text-[#D1D0DF] font-mono text-[11px] font-semibold tabular-nums">${escapeHtml(formatFilterParamValue(key, curVal))}</span>
        </div>
        <div class="studio-fader-track" data-fader-track="${escapeHtml(key)}" title="Double-tap or double-click to reset ${escapeHtml(spec.label)}">
          <input
            id="filter-slider-${escapeHtml(key)}"
            type="range"
            class="studio-fader-input"
            min="${spec.min}"
            max="${spec.max}"
            step="${spec.step}"
            value="${curVal}"
            aria-label="${escapeHtml(spec.label)}"
          >
          <div class="studio-fader-rail">
            <div class="studio-fader-neutral-mark" aria-hidden="true"></div>
            <div class="studio-fader-fill" aria-hidden="true"></div>
            <div class="studio-fader-cap" aria-hidden="true"></div>
          </div>
        </div>
        <div class="studio-channel-scale md:hidden flex justify-between w-full text-[10px] font-mono text-[#6B6A78] tabular-nums">
          <span>${escapeHtml(formatFilterParamValue(key, spec.min))}</span>
          <span>${escapeHtml(formatFilterParamValue(key, spec.default))}</span>
          <span>${escapeHtml(formatFilterParamValue(key, spec.max))}</span>
        </div>`;

      const slider = wrap.querySelector('input[type="range"]');
      const track = wrap.querySelector('.studio-fader-track');
      let lastTapTime = 0;

      track.addEventListener('dblclick', (ev) => {
        if (!f.canControl || slider.disabled) return;
        ev.preventDefault();
        lastTapTime = 0;
        resetSingleFilterParam(key);
      });

      track.addEventListener('pointerdown', (ev) => {
        if (!f.canControl || slider.disabled) return;
        if (ev.pointerType === 'mouse' && ev.button !== 0) return;

        const rect = track.getBoundingClientRect();
        const isVertical = window.matchMedia('(min-width: 768px)').matches;

        if (ev.pointerType === 'touch') {
          const startX = ev.clientX;
          const startY = ev.clientY;
          let mode = 'pending';
          let movedPx = 0;
          let scrubOriginX = startX;
          let scrubOriginY = startY;
          let scrubBaseVal = Number(f.activeParams[key] !== undefined ? f.activeParams[key] : spec.default);
          const pid = ev.pointerId;

          const cleanup = () => {
            window.removeEventListener('pointermove', onTouchMove);
            window.removeEventListener('pointerup', onTouchEnd);
            window.removeEventListener('pointercancel', onTouchCancel);
            wrap.classList.remove('is-scrubbing');
            f.draggingKeys.delete(key);
          };

          const onTouchMove = (mv) => {
            if (mv.pointerId !== pid) return;
            const dx = mv.clientX - startX;
            const dy = mv.clientY - startY;
            const absX = Math.abs(dx);
            const absY = Math.abs(dy);
            movedPx = Math.max(movedPx, Math.hypot(dx, dy));

            if (mode === 'scrolling') return;
            if (mode === 'pending') {
              if (!isVertical) {
                if (absY >= 7 && absY > absX * 1.15) {
                  mode = 'scrolling';
                  return;
                }
                if (absX >= 10 && absX > absY * 1.35) {
                  mode = 'scrubbing';
                  scrubOriginX = mv.clientX;
                  scrubOriginY = mv.clientY;
                  scrubBaseVal = Number(f.activeParams[key] !== undefined ? f.activeParams[key] : spec.default);
                  f.draggingKeys.add(key);
                  f._lastLocalCommitAt = Date.now();
                  wrap.classList.add('is-scrubbing');
                  try { track.setPointerCapture(pid); } catch (_) {}
                }
              } else {
                if (absY >= 10 && absY > absX * 1.25) {
                  mode = 'scrubbing';
                  scrubOriginX = mv.clientX;
                  scrubOriginY = mv.clientY;
                  scrubBaseVal = Number(f.activeParams[key] !== undefined ? f.activeParams[key] : spec.default);
                  f.draggingKeys.add(key);
                  f._lastLocalCommitAt = Date.now();
                  wrap.classList.add('is-scrubbing');
                } else if (absX >= 8 && absX > absY * 1.2) {
                  mode = 'scrolling';
                }
              }
            }

            if (mode === 'scrubbing') {
              const spanPx = !isVertical ? Math.max(120, rect.width) : Math.max(100, rect.height);
              const deltaPx = !isVertical ? (mv.clientX - scrubOriginX) : (scrubOriginY - mv.clientY);
              const deltaFrac = deltaPx / spanPx;
              setSliderVisualAndState(key, scrubBaseVal + deltaFrac * (spec.max - spec.min));
            }
          };

          const onTouchEnd = (upEv) => {
            if (upEv.pointerId !== pid) return;
            const finalMode = mode;
            const finalMove = movedPx;
            cleanup();
            if (finalMode === 'scrubbing') {
              f._lastLocalCommitAt = Date.now();
              commitCustomFilterSliders();
            } else if (finalMode === 'pending' && finalMove < 10) {
              const now = Date.now();
              if (now - lastTapTime <= 320) {
                lastTapTime = 0;
                resetSingleFilterParam(key);
              } else {
                lastTapTime = now;
              }
            }
          };

          const onTouchCancel = (cEv) => {
            if (cEv.pointerId !== pid) return;
            cleanup();
          };

          window.addEventListener('pointermove', onTouchMove, { passive: true });
          window.addEventListener('pointerup', onTouchEnd);
          window.addEventListener('pointercancel', onTouchCancel);
          return;
        }

        // Mouse or Pen: immediate drag/click on vertical or horizontal rail
        ev.preventDefault();
        try { slider.focus({ preventScroll: true }); } catch (_) {}
        const pid = ev.pointerId;
        const calcMouseVal = (clEv) => {
          const r = track.getBoundingClientRect();
          const pad = isVertical ? 8 : 12;
          const frac = isVertical
            ? (r.bottom - pad - clEv.clientY) / Math.max(1, r.height - pad * 2)
            : (clEv.clientX - r.left - pad) / Math.max(1, r.width - pad * 2);
          return spec.min + Math.max(0, Math.min(1, frac)) * (spec.max - spec.min);
        };

        f.draggingKeys.add(key);
        f._lastLocalCommitAt = Date.now();
        wrap.classList.add('is-scrubbing');
        try { track.setPointerCapture(pid); } catch (_) {}
        setSliderVisualAndState(key, calcMouseVal(ev));

        const onMouseMove = (mv) => {
          if (mv.pointerId !== pid) return;
          setSliderVisualAndState(key, calcMouseVal(mv));
        };
        const onMouseDone = (upEv) => {
          if (upEv.pointerId !== pid) return;
          window.removeEventListener('pointermove', onMouseMove);
          window.removeEventListener('pointerup', onMouseDone);
          window.removeEventListener('pointercancel', onMouseDone);
          wrap.classList.remove('is-scrubbing');
          f.draggingKeys.delete(key);
          f._lastLocalCommitAt = Date.now();
          commitCustomFilterSliders();
        };
        window.addEventListener('pointermove', onMouseMove);
        window.addEventListener('pointerup', onMouseDone);
        window.addEventListener('pointercancel', onMouseDone);
      });

      // Keyboard & programmatic range input synchronization
      slider.addEventListener('focus', () => wrap.classList.add('is-focused'));
      slider.addEventListener('blur', () => wrap.classList.remove('is-focused'));

      slider.addEventListener('input', () => {
        f._lastLocalCommitAt = Date.now();
        setSliderVisualAndState(key, parseFloat(slider.value));
      });

      slider.addEventListener('keydown', (ev) => {
        if (ev.repeat && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'PageUp', 'PageDown'].includes(ev.key)) {
          f.keyRepeating.add(key);
        }
      });
      slider.addEventListener('keyup', () => {
        if (f.keyRepeating.has(key)) {
          f.keyRepeating.delete(key);
          f._lastLocalCommitAt = Date.now();
          commitCustomFilterSliders();
        }
      });

      slider.addEventListener('change', () => {
        f.draggingKeys.delete(key);
        if (f.keyRepeating.has(key)) return;
        f._lastLocalCommitAt = Date.now();
        commitCustomFilterSliders();
      });

      chList.appendChild(wrap);
    }

    bayEl.appendChild(chList);
    grid.appendChild(bayEl);
  }

  refreshFilterSlidersFromState();
  updateFilterEqCurveSVG();

  const saveInput = document.getElementById('filter-preset-save-name');
  if (saveInput && !saveInput._filterBound) {
    saveInput._filterBound = true;
    saveInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        saveCustomFilterPreset();
      }
    });
  }

  syncCustomStudioLockState();
}

function refreshFilterSlidersFromState() {
  const f = state.filters;
  for (const key of Object.keys(FILTER_DEFAULT_PARAMS)) {
    if (f.draggingKeys.has(key)) continue;
    const val = Number(f.activeParams[key] !== undefined ? f.activeParams[key] : FILTER_DEFAULT_PARAMS[key]);
    setSliderVisualAndState(key, val);
  }
  updateFilterEqCurveSVG();
}

function syncCustomStudioLockState() {
  const f = state.filters;
  const liveLock = !!f.isLiveRadio;
  const liveChip = document.getElementById('filters-live-lock-chip');
  if (liveChip) liveChip.classList.toggle('hidden', !liveLock);

  for (const key of Object.keys(FILTER_DEFAULT_PARAMS)) {
    const slider = document.getElementById(`filter-slider-${key}`);
    const tag = document.getElementById(`filter-live-tag-${key}`);
    const ch = document.querySelector(`.studio-channel[data-slider-row="${key}"]`);
    const isSpeedParam = (key === 'speed' || key === 'pitch');
    const lockedHere = liveLock && isSpeedParam;
    if (slider) {
      slider.disabled = !f.canControl || lockedHere;
    }
    if (ch) {
      ch.classList.toggle('is-locked', !f.canControl || lockedHere);
    }
    if (tag) {
      tag.classList.toggle('hidden', !lockedHere);
    }
  }

  const resetBtn = document.getElementById('btn-custom-reset');
  const saveBtn = document.getElementById('btn-custom-save');
  const loadBtn = document.getElementById('btn-custom-load');
  const delBtn = document.getElementById('btn-custom-delete');
  const hasSaved = (f.savedPresets || []).length > 0;
  if (resetBtn) resetBtn.disabled = !f.canControl || f.applyingId !== null;
  if (saveBtn) saveBtn.disabled = !state.currentUser || !f.canControl;
  if (loadBtn) loadBtn.disabled = !f.canControl || !hasSaved || f.applyingId !== null;
  if (delBtn) delBtn.disabled = !state.currentUser || !hasSaved;
}

function renderSavedCustomPresetsSelect() {
  const sel = document.getElementById('filter-saved-presets-select');
  if (!sel) return;
  const presets = state.filters.savedPresets || [];
  const prev = sel.value;
  sel.innerHTML = '';
  if (!presets.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No saved presets yet';
    sel.appendChild(opt);
  } else {
    for (const p of presets) {
      const opt = document.createElement('option');
      opt.value = p.preset_name;
      opt.textContent = p.preset_name;
      if (p.preset_name === prev) opt.selected = true;
      sel.appendChild(opt);
    }
  }
  syncCustomStudioLockState();
}

function focusCustomFilterStudio() {
  const panel = document.getElementById('filters-custom-panel');
  if (panel) {
    panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    const firstSlider = document.getElementById('filter-slider-bass');
    if (firstSlider && !firstSlider.disabled) {
      setTimeout(() => firstSlider.focus({ preventScroll: true }), 180);
    }
  }
}

async function applyGuildFilter(filterId, extraPayload = {}) {
  if (!state.currentUser) {
    showFilterErrorBanner('Please sign in with Discord to change audio filters.');
    return false;
  }
  if (!state.activeGuildId) {
    showFilterErrorBanner('Select a Discord server first.');
    return false;
  }
  if (!state.filters.canControl) {
    showFilterErrorBanner(state.filters.permissionReason || 'You do not have DJ permission to change filters on this server.');
    return false;
  }

  hideFilterErrorBanner();
  state.filters.applyingId = filterId;
  state.filters._pendingApplyCount += 1;
  state.filters._lastLocalCommitAt = Date.now();
  syncFilterCardsVisualState();
  renderFiltersHeaderAndNotices();

  try {
    const body = Object.assign({ filter: filterId }, extraPayload);
    const res = await fetch(`/api/servers/${state.activeGuildId}/filters`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const result = await readApiPayload(res, 'Could not apply audio filter.');
    if (!result.ok) {
      const errMsg = result.error || 'Could not apply audio filter.';
      showFilterErrorBanner(errMsg);
      showToast(errMsg, 'error', { replaceKey: 'filters-status' });
      return false;
    }

    const data = result.data || {};
    state.filters._lastLocalCommitAt = Date.now();
    if (data.state) {
      state.playback = Object.assign({}, state.playback, data.state);
      syncFiltersStateFromPlayback(data.state, { fromLocalApply: true });
    }
    if (data.message) {
      showToast(data.message, 'success', { replaceKey: 'filters-status' });
    }
    return true;
  } catch (err) {
    const errMsg = formatDashboardError(err, 'Network error while applying audio filter.');
    showFilterErrorBanner(errMsg);
    showToast(errMsg, 'error', { replaceKey: 'filters-status' });
    return false;
  } finally {
    state.filters._pendingApplyCount = Math.max(0, state.filters._pendingApplyCount - 1);
    state.filters.applyingId = null;
    syncFilterCardsVisualState();
    renderFiltersHeaderAndNotices();
    syncCustomStudioLockState();
  }
}

function commitCustomFilterSliders() {
  const params = {};
  for (const key of Object.keys(FILTER_DEFAULT_PARAMS)) {
    const slider = document.getElementById(`filter-slider-${key}`);
    const val = slider ? parseFloat(slider.value) : Number(state.filters.activeParams[key] ?? FILTER_DEFAULT_PARAMS[key]);
    params[key] = Number.isFinite(val) ? val : FILTER_DEFAULT_PARAMS[key];
  }
  state.filters.activeParams = Object.assign({}, params);
  const allNeutral = Object.keys(FILTER_DEFAULT_PARAMS).every(
    k => Math.abs(params[k] - FILTER_DEFAULT_PARAMS[k]) <= 0.001
  );
  if (allNeutral) {
    return applyGuildFilter('off');
  }
  return applyGuildFilter('custom', { params });
}

function resetCustomFilterSliders() {
  state.filters.activeParams = Object.assign({}, FILTER_DEFAULT_PARAMS);
  refreshFilterSlidersFromState();
  return applyGuildFilter('off');
}

async function saveCustomFilterPreset() {
  if (!state.currentUser) {
    showFilterErrorBanner('Sign in with Discord to save custom presets.');
    return false;
  }
  const nameInput = document.getElementById('filter-preset-save-name');
  const rawName = (nameInput ? nameInput.value : '').trim();
  if (rawName.length < 2) {
    showFilterErrorBanner('Enter a preset name of at least 2 characters before saving.');
    if (nameInput) nameInput.focus();
    return false;
  }
  hideFilterErrorBanner();

  try {
    const res = await fetch('/api/filters/presets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: rawName, params: state.filters.activeParams })
    });
    const result = await readApiPayload(res, 'Could not save custom preset.');
    if (!result.ok) {
      showFilterErrorBanner(result.error || 'Could not save custom preset.');
      return false;
    }
    const d = result.data || {};
    state.filters.savedPresets = Array.isArray(d.saved_presets) ? d.saved_presets : state.filters.savedPresets;
    renderSavedCustomPresetsSelect();
    const sel = document.getElementById('filter-saved-presets-select');
    if (sel && d.preset_name) sel.value = d.preset_name;
    if (nameInput) nameInput.value = '';
    showToast(d.message || `Saved preset '${d.preset_name}'.`, 'success', { replaceKey: 'filters-status' });
    return true;
  } catch (err) {
    showFilterErrorBanner(formatDashboardError(err, 'Failed to save custom preset.'));
    return false;
  }
}

async function loadSelectedCustomFilterPreset() {
  const sel = document.getElementById('filter-saved-presets-select');
  const pname = sel ? sel.value : '';
  if (!pname) {
    showFilterErrorBanner('Select a saved preset to load.');
    return false;
  }
  const found = (state.filters.savedPresets || []).find(p => p.preset_name === pname);
  if (found && found.params) {
    state.filters.activeParams = Object.assign({}, FILTER_DEFAULT_PARAMS, found.params);
    refreshFilterSlidersFromState();
  }
  return applyGuildFilter('custom', { preset_name: pname });
}

async function deleteSelectedCustomFilterPreset() {
  if (!state.currentUser) {
    showFilterErrorBanner('Sign in with Discord to delete saved presets.');
    return false;
  }
  const sel = document.getElementById('filter-saved-presets-select');
  const pname = sel ? sel.value : '';
  if (!pname) {
    showFilterErrorBanner('Select a saved preset to delete.');
    return false;
  }
  hideFilterErrorBanner();

  try {
    const res = await fetch(`/api/filters/presets/${encodeURIComponent(pname)}`, {
      method: 'DELETE'
    });
    const result = await readApiPayload(res, 'Could not delete custom preset.');
    if (!result.ok) {
      showFilterErrorBanner(result.error || 'Could not delete custom preset.');
      return false;
    }
    const d = result.data || {};
    state.filters.savedPresets = Array.isArray(d.saved_presets) ? d.saved_presets : [];
    renderSavedCustomPresetsSelect();
    showToast(d.message || `Deleted preset '${pname}'.`, 'success', { replaceKey: 'filters-status' });
    return true;
  } catch (err) {
    showFilterErrorBanner(formatDashboardError(err, 'Failed to delete preset.'));
    return false;
  }
}
