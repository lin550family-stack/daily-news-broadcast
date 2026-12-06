(() => {
  'use strict';

  const STORAGE_KEYS = {
    mode: 'dnb_mode',
    rate: 'dnb_rate',
    voiceZh: 'dnb_voice_zh',
    voiceEn: 'dnb_voice_en',
    autoScroll: 'dnb_autoscroll',
    theme: 'dnb_theme',
  };

  const SPEED_STEPS = [0.85, 1, 1.15, 1.25, 1.5];
  const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

  const synth = typeof window !== 'undefined' && 'speechSynthesis' in window
    ? window.speechSynthesis
    : null;

  const state = {
    broadcast: null,
    indexData: null,
    activeDate: null,
    mode: loadPref(STORAGE_KEYS.mode, 'bilingual', ['bilingual', 'zh', 'en']),
    scope: 'all',
    rate: clampRate(parseFloat(loadPref(STORAGE_KEYS.rate, '1', null))),
    voiceZhURI: loadPref(STORAGE_KEYS.voiceZh, '', null),
    voiceEnURI: loadPref(STORAGE_KEYS.voiceEn, '', null),
    autoScroll: loadPref(STORAGE_KEYS.autoScroll, 'true', ['true', 'false']) !== 'false',
    voices: [],
    queue: [],
    currentIndex: 0,
    status: 'idle', // 'idle' | 'playing' | 'paused'
    runToken: 0,
    interTimer: null,
    watchdogTimer: null,
    activeUtterance: null, // module reference prevents GC cutting off onend
    audioCtx: null,
    wakeLock: null,
  };

  const els = {};

  function $(id) {
    return document.getElementById(id);
  }

  function loadPref(key, fallback, allowed) {
    try {
      const val = localStorage.getItem(key);
      if (val === null || val === '') return fallback;
      if (Array.isArray(allowed) && !allowed.includes(val)) return fallback;
      return val;
    } catch (_) {
      return fallback;
    }
  }

  function savePref(key, value) {
    try {
      localStorage.setItem(key, String(value));
    } catch (_) {}
  }

  function clampRate(val) {
    if (!Number.isFinite(val)) return 1;
    return Math.min(1.8, Math.max(0.75, Math.round(val * 100) / 100));
  }

  function formatRate(rate) {
    return Number.isInteger(rate) ? `${rate}.0x` : `${rate}x`;
  }

  function normalizeLang(lang) {
    return String(lang || '').replace(/_/g, '-').trim().toLowerCase();
  }

  function initDomRefs() {
    els.lineBanner = $('line-banner');
    els.btnOpenExternal = $('btn-open-external');
    els.unsupportedBanner = $('unsupported-banner');
    els.dateSelect = $('date-select');
    els.btnSettings = $('btn-settings');
    els.btnTheme = $('btn-theme');
    els.mastheadDate = $('masthead-date');
    els.mastheadMeta = $('masthead-meta');

    els.btnHeroPlay = $('btn-hero-play');
    els.heroPlayIcon = $('hero-play-icon');
    els.heroPlayLabel = $('hero-play-label');
    els.heroSummary = $('hero-summary');
    els.heroVoiceHint = $('hero-voice-hint');
    els.modeControl = $('mode-control');
    els.scopeControl = $('scope-control');
    els.btnSpeedCycle = $('btn-speed-cycle');

    els.settingsDrawer = $('settings-drawer');
    els.selectVoiceZh = $('select-voice-zh');
    els.selectVoiceEn = $('select-voice-en');
    els.btnTestZh = $('btn-test-zh');
    els.btnTestEn = $('btn-test-en');
    els.speedPresets = $('speed-presets');
    els.toggleAutoscroll = $('toggle-autoscroll');
    els.wakelockStatus = $('wakelock-status');

    els.loadingState = $('loading-state');
    els.errorState = $('error-state');
    els.errorStateMessage = $('error-state-message');
    els.btnRetryLoad = $('btn-retry-load');
    els.broadcastBody = $('broadcast-body');
    els.openingBlocks = $('opening-blocks');
    els.closingBlocks = $('closing-blocks');
    els.sectionTaiwan = $('section-taiwan');
    els.sectionInternational = $('section-international');
    els.taiwanList = $('taiwan-list');
    els.internationalList = $('international-list');

    els.dockProgressFill = $('dock-progress-fill');
    els.dockStatus = $('dock-status');
    els.dockCounter = $('dock-counter');
    els.dockTitle = $('dock-title');
    els.btnPrev = $('btn-prev');
    els.btnPlayPause = $('btn-play-pause');
    els.dockPlayIcon = $('dock-play-icon');
    els.btnNext = $('btn-next');
    els.btnStop = $('btn-stop');
    els.btnDockSpeed = $('btn-dock-speed');
  }

  /* ========================================================================
     Environment Checks (LINE WebView & Web Speech API)
     ======================================================================== */

  function checkEnvironment() {
    const ua = navigator.userAgent || '';
    if (/Line\//i.test(ua) && els.lineBanner && els.btnOpenExternal) {
      try {
        const extUrl = new URL(window.location.href);
        extUrl.searchParams.set('openExternalBrowser', '1');
        els.btnOpenExternal.href = extUrl.toString();
      } catch (_) {
        els.btnOpenExternal.href = '?openExternalBrowser=1';
      }
      els.lineBanner.hidden = false;
    }

    if (!synth) {
      if (els.unsupportedBanner) els.unsupportedBanner.hidden = false;
      if (els.heroVoiceHint) {
        els.heroVoiceHint.textContent = '目前瀏覽器不支援 Web Speech API，請改用 Safari、Chrome 或 Edge 開啟以使用語音朗讀。';
      }
    }
  }

  function unlockAudioSession() {
    try {
      const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextCtor) return;
      if (!state.audioCtx) {
        state.audioCtx = new AudioContextCtor();
      }
      if (state.audioCtx.state === 'suspended') {
        state.audioCtx.resume().catch(() => {});
      }
    } catch (_) {}
  }

  /* ========================================================================
     Wake Lock
     ======================================================================== */

  function updateWakeLockBadge(label, isOn) {
    if (!els.wakelockStatus) return;
    els.wakelockStatus.textContent = label;
    els.wakelockStatus.classList.toggle('is-on', Boolean(isOn));
  }

  async function acquireWakeLock() {
    if (!('wakeLock' in navigator) || typeof navigator.wakeLock.request !== 'function') {
      updateWakeLockBadge('此裝置不支援', false);
      return;
    }
    if (state.wakeLock) return;
    try {
      const sentinel = await navigator.wakeLock.request('screen');
      state.wakeLock = sentinel;
      updateWakeLockBadge('已鎖定螢幕常亮', true);
      sentinel.addEventListener('release', () => {
        if (state.wakeLock === sentinel) {
          state.wakeLock = null;
          if (state.status !== 'playing') {
            updateWakeLockBadge('待機中', false);
          }
        }
      });
    } catch (_) {
      updateWakeLockBadge('待機中', false);
    }
  }

  async function releaseWakeLock() {
    if (!state.wakeLock) {
      updateWakeLockBadge('wakeLock' in navigator ? '待機中' : '此裝置不支援', false);
      return;
    }
    const sentinel = state.wakeLock;
    state.wakeLock = null;
    try {
      await sentinel.release();
    } catch (_) {}
    updateWakeLockBadge('待機中', false);
  }

  /* ========================================================================
     Voices Discovery & Matching
     ======================================================================== */

  function refreshVoices() {
    if (!synth) return;
    let list = [];
    try {
      list = synth.getVoices() || [];
    } catch (_) {
      list = [];
    }
    state.voices = list;
    populateVoiceSelects();
  }

  function scoreChineseVoice(voice) {
    const lang = normalizeLang(voice.lang);
    const name = (voice.name || '').toLowerCase();
    const isCantonese =
      lang.startsWith('yue') ||
      lang.startsWith('zh-hk') ||
      name.includes('cantonese') ||
      name.includes('粵') ||
      name.includes('sinji') ||
      name.includes('善怡') ||
      name.includes('hong kong') ||
      name.includes('香港');

    if (!lang.startsWith('zh') && !lang.startsWith('cmn') && !lang.startsWith('yue')) {
      return -1;
    }
    if (isCantonese) return 1;

    let score = 0;
    if (lang === 'zh-cn' || lang === 'zh-hans-cn' || lang === 'cmn-hans-cn' || lang === 'zh-hans') {
      score += 120;
    } else if (lang === 'zh-sg' || lang === 'cmn-hans' || lang === 'cmn-cn') {
      score += 105;
    } else if (lang === 'zh-tw' || lang === 'zh-hant-tw' || lang === 'cmn-hant-tw' || lang.startsWith('cmn')) {
      score += 65;
    } else if (lang.startsWith('zh')) {
      score += 50;
    }

    const isNovelty = /\b(eddy|flo|grandma|grandpa|reed|rocko|sandy|shelley)\b/.test(name);
    if (isNovelty) score -= 50;

    if (
      name.includes('tingting') ||
      name.includes('ting-ting') ||
      name.includes('婷婷') ||
      name.includes('xiaoxiao') ||
      name.includes('yunxi') ||
      name.includes('yunyang') ||
      name.includes('xiaoyi') ||
      name.includes('google 普通话') ||
      name.includes('普通话') ||
      name.includes('普通話')
    ) {
      score += 40;
    } else if (
      name.includes('lili') ||
      name.includes('麗麗') ||
      name.includes('yu-shu') ||
      name.includes('yushu') ||
      name.includes('meiling') ||
      name.includes('yaoyao') ||
      name.includes('kangkang') ||
      name.includes('huihui') ||
      name.includes('mandarin') ||
      name.includes('china')
    ) {
      score += 25;
    }

    if (name.includes('siri') || name.includes('natural') || name.includes('google') || name.includes('enhanced') || name.includes('premium')) {
      score += 15;
    }
    if (voice.localService) score += 5;
    if (voice.default) score += 3;
    return Math.max(2, score);
  }

  function scoreEnglishVoice(voice) {
    const lang = normalizeLang(voice.lang);
    const name = (voice.name || '').toLowerCase();
    let score = 0;
    if (lang === 'en-us') score += 100;
    else if (lang === 'en-gb') score += 70;
    else if (lang.startsWith('en-')) score += 50;
    else if (lang === 'en') score += 40;
    else return -1;

    if (name.includes('samantha') || name.includes('ava') || name.includes('allison') || name.includes('aria') || name.includes('jenny') || name.includes('daniel')) score += 25;
    if (name.includes('google us english') || name.includes('natural') || name.includes('enhanced') || name.includes('premium')) score += 20;
    if (voice.localService) score += 5;
    if (voice.default) score += 3;
    return score;
  }

  function getSortedVoices(langGroup) {
    const scorer = langGroup === 'zh' ? scoreChineseVoice : scoreEnglishVoice;
    return state.voices
      .map((voice) => ({ voice, score: scorer(voice) }))
      .filter((entry) => entry.score >= 0)
      .sort((a, b) => b.score - a.score)
      .map((entry) => entry.voice);
  }

  function pickVoice(langGroup) {
    if (!state.voices.length) return null;
    const savedURI = langGroup === 'zh' ? state.voiceZhURI : state.voiceEnURI;
    if (savedURI) {
      const exact = state.voices.find((v) => v.voiceURI === savedURI);
      if (exact) return exact;
    }
    const candidates = getSortedVoices(langGroup);
    return candidates[0] || null;
  }

  function populateVoiceSelects() {
    if (!els.selectVoiceZh || !els.selectVoiceEn) return;

    const fillSelect = (selectEl, langGroup, savedURI, autoLabel) => {
      const candidates = getSortedVoices(langGroup);
      selectEl.innerHTML = '';

      const autoOpt = document.createElement('option');
      autoOpt.value = '';
      autoOpt.textContent = candidates.length
        ? `${autoLabel}（${candidates[0].name}）`
        : `${autoLabel}（系統預設）`;
      selectEl.appendChild(autoOpt);

      candidates.forEach((voice) => {
        const opt = document.createElement('option');
        opt.value = voice.voiceURI;
        const cleanLang = voice.lang.replace(/_/g, '-');
        opt.textContent = `${voice.name} [${cleanLang}]`;
        selectEl.appendChild(opt);
      });

      const hasSaved = savedURI && candidates.some((v) => v.voiceURI === savedURI);
      selectEl.value = hasSaved ? savedURI : '';
    };

    fillSelect(els.selectVoiceZh, 'zh', state.voiceZhURI, '自動最佳普通話（zh-CN）');
    fillSelect(els.selectVoiceEn, 'en', state.voiceEnURI, '自動最佳美式英文');
  }

  /* ========================================================================
     Queue Builder & Text Chunking
     ======================================================================== */

  function splitIntoChunks(text, langGroup) {
    const cleaned = String(text || '').replace(/\s+/g, ' ').trim();
    if (!cleaned) return [];

    const maxLen = langGroup === 'zh' ? 88 : 160;
    if (cleaned.length <= maxLen) return [cleaned];

    const sentencePattern = langGroup === 'zh'
      ? /[^。！？；\n]+[。！？；]?/g
      : /[^.!?\n]+[.!?]+(?:\s+|$)|[^.!?\n]+$/g;

    const rawSentences = cleaned.match(sentencePattern) || [cleaned];
    const chunks = [];
    let buffer = '';

    const flushBuffer = () => {
      if (buffer.trim()) {
        chunks.push(buffer.trim());
        buffer = '';
      }
    };

    const splitOversized = (sentence) => {
      const subPattern = langGroup === 'zh'
        ? /[^，、：]+[，、：]?/g
        : /[^,;:\s]+[,;:]?\s*/g;
      const parts = sentence.match(subPattern) || [sentence];
      let subBuf = '';
      for (const part of parts) {
        if ((subBuf + part).length > maxLen && subBuf.trim()) {
          chunks.push(subBuf.trim());
          subBuf = part;
        } else if (part.length > maxLen) {
          if (subBuf.trim()) {
            chunks.push(subBuf.trim());
            subBuf = '';
          }
          for (let i = 0; i < part.length; i += maxLen) {
            chunks.push(part.slice(i, i + maxLen).trim());
          }
        } else {
          subBuf += part;
        }
      }
      if (subBuf.trim()) chunks.push(subBuf.trim());
    };

    for (const raw of rawSentences) {
      const sentence = raw.trim();
      if (!sentence) continue;
      if (sentence.length > maxLen) {
        flushBuffer();
        splitOversized(sentence);
        continue;
      }
      const joiner = langGroup === 'zh' ? '' : ' ';
      if (buffer && (buffer.length + joiner.length + sentence.length) > maxLen) {
        flushBuffer();
      }
      buffer = buffer ? `${buffer}${joiner}${sentence}` : sentence;
    }
    flushBuffer();

    return chunks.length ? chunks : [cleaned];
  }

  function buildQueue(data, mode, scope) {
    if (!data) return [];
    const queue = [];

    const pushLang = (segment) => {
      if (mode === 'bilingual' || mode === segment.lang) {
        queue.push(segment);
      }
    };

    // Opening
    pushLang({
      itemId: 'opening',
      cardId: 'card-opening',
      lang: 'zh',
      badge: '開場白 · 中文',
      title: `${data.date} ${data.weekday_zh} 晨間播報`,
      text: data.opening.zh,
    });
    pushLang({
      itemId: 'opening',
      cardId: 'card-opening',
      lang: 'en',
      badge: 'Opening · English',
      title: `${data.date} ${data.weekday_en} Morning Briefing`,
      text: data.opening.en,
    });

    const addSection = (sectionKey, items) => {
      const isTw = sectionKey === 'taiwan';
      const introZh = isTw
        ? '接下來為您播報今日台灣十大頭條新聞。'
        : '接下來為您播報今日國際十大頭條新聞。';
      const introEn = isTw
        ? "Now, let's turn to Taiwan's top ten headlines."
        : "Now, let's look at today's top ten international headlines.";

      pushLang({
        itemId: `intro-${sectionKey}`,
        cardId: isTw ? 'section-taiwan' : 'section-international',
        lang: 'zh',
        badge: isTw ? '台灣頭條導言' : '國際頭條導言',
        title: isTw ? '台灣 10 大頭條新聞' : '國際 10 大頭條新聞',
        text: introZh,
      });
      pushLang({
        itemId: `intro-${sectionKey}`,
        cardId: isTw ? 'section-taiwan' : 'section-international',
        lang: 'en',
        badge: isTw ? 'Taiwan Intro' : 'World Intro',
        title: isTw ? 'Top 10 Taiwan Headlines' : 'Top 10 International Headlines',
        text: introEn,
      });

      items.forEach((item) => {
        const labelPrefix = isTw ? '台灣' : '國際';
        const enPrefix = isTw ? 'Taiwan' : 'World';
        pushLang({
          itemId: item.id,
          cardId: `card-${item.id}`,
          lang: 'zh',
          badge: `${labelPrefix} #${item.number} · 中文`,
          title: item.title_zh,
          text: `第 ${item.number} 則，${item.title_zh}。${item.zh}`,
        });
        pushLang({
          itemId: item.id,
          cardId: `card-${item.id}`,
          lang: 'en',
          badge: `${enPrefix} #${item.number} · English`,
          title: item.title_en,
          text: `Headline ${item.number}: ${item.title_en}. ${item.en}`,
        });
      });
    };

    if (scope === 'all' || scope === 'taiwan') {
      addSection('taiwan', data.taiwan || []);
    }
    if (scope === 'all' || scope === 'international') {
      addSection('international', data.international || []);
    }

    // Closing
    pushLang({
      itemId: 'closing',
      cardId: 'card-closing',
      lang: 'zh',
      badge: '結語 · 中文',
      title: '今日新聞播報結語',
      text: data.closing.zh,
    });
    pushLang({
      itemId: 'closing',
      cardId: 'card-closing',
      lang: 'en',
      badge: 'Closing · English',
      title: 'Broadcast Sign-Off',
      text: data.closing.en,
    });

    return queue;
  }

  function estimateMinutes(queue, rate) {
    if (!queue.length) return 0;
    let seconds = 0;
    for (const seg of queue) {
      if (seg.lang === 'zh') {
        seconds += seg.text.length / 3.85;
      } else {
        const words = seg.text.split(/\s+/).filter(Boolean).length;
        seconds += words / 2.45;
      }
    }
    const adjusted = seconds / (rate || 1);
    return Math.max(1, Math.round(adjusted / 60));
  }

  /* ========================================================================
     Speech Engine (Mobile-Safe State Machine)
     ======================================================================== */

  function clearTimers() {
    if (state.interTimer !== null) {
      clearTimeout(state.interTimer);
      state.interTimer = null;
    }
    if (state.watchdogTimer !== null) {
      clearTimeout(state.watchdogTimer);
      state.watchdogTimer = null;
    }
  }

  function cancelSpeechHard() {
    clearTimers();
    state.activeUtterance = null;
    if (!synth) return;
    try {
      if (synth.paused) synth.resume();
    } catch (_) {}
    try {
      synth.cancel();
    } catch (_) {}
  }

  function pausePlayback() {
    state.runToken += 1;
    cancelSpeechHard();
    if (state.status === 'playing') {
      state.status = 'paused';
    }
    releaseWakeLock();
    syncPlaybackUI();
  }

  function stopPlayback() {
    state.runToken += 1;
    cancelSpeechHard();
    state.status = 'idle';
    state.currentIndex = 0;
    releaseWakeLock();
    syncPlaybackUI();
  }

  function startPlaybackAt(index, fromUserGesture = false) {
    if (!synth) {
      if (els.unsupportedBanner) els.unsupportedBanner.hidden = false;
      return;
    }
    if (!state.queue.length) return;

    const safeIndex = Math.max(0, Math.min(index, state.queue.length - 1));
    state.runToken += 1;
    const token = state.runToken;

    if (fromUserGesture) {
      unlockAudioSession();
    }
    cancelSpeechHard();

    state.currentIndex = safeIndex;
    state.status = 'playing';
    acquireWakeLock();
    syncPlaybackUI(true);

    const segment = state.queue[safeIndex];
    const chunks = splitIntoChunks(segment.text, segment.lang);
    speakSegmentChunks(token, safeIndex, chunks, 0);
  }

  function speakSegmentChunks(token, segmentIndex, chunks, chunkIndex) {
    if (token !== state.runToken || state.status !== 'playing') return;

    if (chunkIndex >= chunks.length) {
      const nextIndex = segmentIndex + 1;
      if (nextIndex >= state.queue.length) {
        // Finished whole queue
        state.runToken += 1;
        state.status = 'idle';
        state.currentIndex = 0;
        state.activeUtterance = null;
        releaseWakeLock();
        syncPlaybackUI();
        if (els.dockStatus) els.dockStatus.textContent = '播報完成';
        if (els.dockTitle) els.dockTitle.textContent = '今日新聞播報已全部朗讀完畢';
        return;
      }

      const currSeg = state.queue[segmentIndex];
      const nextSeg = state.queue[nextIndex];
      const delayMs = currSeg.itemId === nextSeg.itemId ? 180 : 360;

      state.interTimer = setTimeout(() => {
        if (token !== state.runToken || state.status !== 'playing') return;
        state.currentIndex = nextIndex;
        syncPlaybackUI(true);
        const nextChunks = splitIntoChunks(nextSeg.text, nextSeg.lang);
        speakSegmentChunks(token, nextIndex, nextChunks, 0);
      }, delayMs);
      return;
    }

    const segment = state.queue[segmentIndex];
    const textChunk = chunks[chunkIndex];
    const utterance = new SpeechSynthesisUtterance(textChunk);

    const targetLang = segment.lang === 'zh' ? 'zh-CN' : 'en-US';
    utterance.lang = targetLang;

    const voice = pickVoice(segment.lang);
    if (voice) {
      utterance.voice = voice;
      // Preserve clean BCP-47 tag if voice uses underscores (Android)
      const normalized = voice.lang.replace(/_/g, '-');
      if (normalized) utterance.lang = normalized;
    }

    utterance.rate = clampRate(state.rate);
    utterance.pitch = 1.0;

    let started = false;
    let settled = false;

    const armWatchdog = (ms) => {
      if (state.watchdogTimer !== null) clearTimeout(state.watchdogTimer);
      state.watchdogTimer = setTimeout(() => {
        if (settled || token !== state.runToken || state.status !== 'playing') return;
        const stillBusy = synth && (synth.speaking || synth.pending);
        if (!started && !stillBusy) {
          // Engine dropped utterance silently; advance cleanly
          settled = true;
          speakSegmentChunks(token, segmentIndex, chunks, chunkIndex + 1);
        } else if (started && !stillBusy) {
          settled = true;
          speakSegmentChunks(token, segmentIndex, chunks, chunkIndex + 1);
        } else {
          armWatchdog(3500);
        }
      }, ms);
    };

    utterance.onstart = () => {
      if (token !== state.runToken) return;
      started = true;
      armWatchdog(Math.max(9000, Math.round((textChunk.length * 420) / utterance.rate)));
    };

    utterance.onend = () => {
      if (settled || token !== state.runToken) return;
      settled = true;
      clearTimers();
      state.activeUtterance = null;
      speakSegmentChunks(token, segmentIndex, chunks, chunkIndex + 1);
    };

    utterance.onerror = (event) => {
      if (settled || token !== state.runToken) return;
      settled = true;
      clearTimers();
      state.activeUtterance = null;

      const errType = event && event.error ? String(event.error) : '';
      if (errType === 'canceled' || errType === 'interrupted') {
        return;
      }
      if (errType === 'not-allowed') {
        state.runToken += 1;
        state.status = 'paused';
        releaseWakeLock();
        syncPlaybackUI();
        if (els.dockStatus) els.dockStatus.textContent = '需要點擊啟動';
        if (els.dockTitle) els.dockTitle.textContent = '瀏覽器限制自動語音，請點擊播放鍵繼續';
        return;
      }
      // Recover gracefully on transient synthesis errors
      speakSegmentChunks(token, segmentIndex, chunks, chunkIndex + 1);
    };

    state.activeUtterance = utterance;
    armWatchdog(9000);

    try {
      synth.speak(utterance);
    } catch (_) {
      clearTimers();
      state.activeUtterance = null;
      state.runToken += 1;
      state.status = 'idle';
      releaseWakeLock();
      syncPlaybackUI();
    }
  }

  function speakVoiceSample(langGroup) {
    if (!synth) return;
    // Stop active news playback cleanly before voice test
    state.runToken += 1;
    cancelSpeechHard();
    if (state.status === 'playing') {
      state.status = 'paused';
    }
    releaseWakeLock();
    syncPlaybackUI();
    unlockAudioSession();

    const sampleText = langGroup === 'zh'
      ? '各位早安，歡迎收聽每日雙語新聞播報。'
      : 'Good morning. Welcome to today\'s bilingual news broadcast.';
    const utterance = new SpeechSynthesisUtterance(sampleText);
    utterance.lang = langGroup === 'zh' ? 'zh-CN' : 'en-US';
    const voice = pickVoice(langGroup);
    if (voice) {
      utterance.voice = voice;
      const normalized = voice.lang.replace(/_/g, '-');
      if (normalized) utterance.lang = normalized;
    }
    utterance.rate = clampRate(state.rate);
    state.activeUtterance = utterance;
    utterance.onend = () => {
      if (state.activeUtterance === utterance) state.activeUtterance = null;
    };
    utterance.onerror = () => {
      if (state.activeUtterance === utterance) state.activeUtterance = null;
    };
    try {
      synth.speak(utterance);
    } catch (_) {}
  }

  /* ========================================================================
     UI Rendering & Synchronization
     ======================================================================== */

  function createLanguageBlock(itemId, lang, text) {
    const block = document.createElement('div');
    block.className = `lang-block lang-block--${lang}`;
    block.dataset.itemId = itemId;
    block.dataset.lang = lang;

    const top = document.createElement('div');
    top.className = 'lang-block__top';

    const playPill = document.createElement('button');
    playPill.type = 'button';
    playPill.className = `lang-play-pill lang-play-pill--${lang}`;
    playPill.dataset.action = lang === 'zh' ? 'play-zh' : 'play-en';
    playPill.dataset.itemId = itemId;
    playPill.textContent = lang === 'zh' ? '▶ 中文播報' : '▶ English Broadcast';

    const eq = document.createElement('span');
    eq.className = 'eq-bars';
    eq.setAttribute('aria-hidden', 'true');
    eq.innerHTML = '<span></span><span></span><span></span>';

    top.appendChild(playPill);
    top.appendChild(eq);

    const p = document.createElement('p');
    p.className = 'lang-block__text';
    p.textContent = text;

    block.appendChild(top);
    block.appendChild(p);
    return block;
  }

  function createStoryCard(item, sectionType) {
    const card = document.createElement('article');
    card.id = `card-${item.id}`;
    card.className = 'story-card';
    card.dataset.cardId = item.id;

    const header = document.createElement('div');
    header.className = 'story-card__header';

    const meta = document.createElement('div');
    meta.className = 'story-card__meta';

    const rank = document.createElement('span');
    rank.className = `story-rank ${sectionType === 'taiwan' ? 'story-rank--tw' : 'story-rank--intl'}`;
    rank.textContent = `${sectionType === 'taiwan' ? '台灣' : '國際'} #${item.number}`;

    const source = document.createElement('span');
    source.className = 'story-source';
    source.textContent = item.source;

    meta.appendChild(rank);
    meta.appendChild(source);

    const playBtn = document.createElement('button');
    playBtn.type = 'button';
    playBtn.className = 'card-play-btn';
    playBtn.dataset.action = 'play-card';
    playBtn.dataset.itemId = item.id;
    playBtn.setAttribute('aria-label', `從第 ${item.number} 則開始播報`);
    playBtn.innerHTML = '<span aria-hidden="true">▶</span> 播報此則';

    header.appendChild(meta);
    header.appendChild(playBtn);

    const titleZh = document.createElement('h3');
    titleZh.className = 'story-headline-zh';
    titleZh.textContent = item.title_zh;

    const titleEn = document.createElement('p');
    titleEn.className = 'story-headline-en';
    titleEn.textContent = item.title_en;

    const blocks = document.createElement('div');
    blocks.className = 'story-card__blocks';
    blocks.appendChild(createLanguageBlock(item.id, 'zh', item.zh));
    blocks.appendChild(createLanguageBlock(item.id, 'en', item.en));

    card.appendChild(header);
    card.appendChild(titleZh);
    card.appendChild(titleEn);
    card.appendChild(blocks);
    return card;
  }

  function renderBroadcast(data) {
    state.broadcast = data;

    if (els.mastheadDate) {
      els.mastheadDate.textContent = `${data.date}（${data.weekday_zh} · ${data.weekday_en}）`;
    }
    if (els.mastheadMeta) {
      const twCount = Array.isArray(data.taiwan) ? data.taiwan.length : 0;
      const intlCount = Array.isArray(data.international) ? data.international.length : 0;
      els.mastheadMeta.textContent = `台灣 ${twCount} 大頭條 + 國際 ${intlCount} 大頭條`;
    }

    els.openingBlocks.innerHTML = '';
    els.openingBlocks.appendChild(createLanguageBlock('opening', 'zh', data.opening.zh));
    els.openingBlocks.appendChild(createLanguageBlock('opening', 'en', data.opening.en));

    els.taiwanList.innerHTML = '';
    (data.taiwan || []).forEach((item) => {
      els.taiwanList.appendChild(createStoryCard(item, 'taiwan'));
    });

    els.internationalList.innerHTML = '';
    (data.international || []).forEach((item) => {
      els.internationalList.appendChild(createStoryCard(item, 'international'));
    });

    els.closingBlocks.innerHTML = '';
    els.closingBlocks.appendChild(createLanguageBlock('closing', 'zh', data.closing.zh));
    els.closingBlocks.appendChild(createLanguageBlock('closing', 'en', data.closing.en));

    els.loadingState.hidden = true;
    els.errorState.hidden = true;
    els.broadcastBody.hidden = false;
    els.btnHeroPlay.disabled = !synth;

    applyScopeVisibility();
    rebuildQueue(true);
  }

  function applyScopeVisibility() {
    if (els.sectionTaiwan) {
      els.sectionTaiwan.hidden = state.scope === 'international';
    }
    if (els.sectionInternational) {
      els.sectionInternational.hidden = state.scope === 'taiwan';
    }
  }

  function rebuildQueue(resetIndex = true) {
    state.queue = buildQueue(state.broadcast, state.mode, state.scope);
    if (resetIndex) {
      state.currentIndex = 0;
    } else if (state.currentIndex >= state.queue.length) {
      state.currentIndex = 0;
    }
    syncPlaybackUI(false);
  }

  function syncModeAndScopeControls() {
    if (els.modeControl) {
      els.modeControl.querySelectorAll('[data-mode]').forEach((btn) => {
        const active = btn.dataset.mode === state.mode;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
    }

    if (els.scopeControl) {
      els.scopeControl.querySelectorAll('[data-scope]').forEach((btn) => {
        const active = btn.dataset.scope === state.scope;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
    }

    const rateLabel = formatRate(state.rate);
    if (els.btnSpeedCycle) els.btnSpeedCycle.textContent = rateLabel;
    if (els.btnDockSpeed) els.btnDockSpeed.textContent = rateLabel;
    if (els.speedPresets) {
      els.speedPresets.querySelectorAll('[data-rate]').forEach((btn) => {
        const presetRate = parseFloat(btn.dataset.rate);
        btn.classList.toggle('is-active', Math.abs(presetRate - state.rate) < 0.01);
      });
    }
    if (els.toggleAutoscroll) {
      els.toggleAutoscroll.checked = state.autoScroll;
    }
  }

  function syncPlaybackUI(shouldScroll = false) {
    const total = state.queue.length;
    const isPlaying = state.status === 'playing';
    const isPaused = state.status === 'paused';
    const currentSeg = total && (isPlaying || isPaused) ? state.queue[state.currentIndex] : null;
    const mins = estimateMinutes(state.queue, state.rate);

    // Hero primary button & summary
    if (els.heroPlayIcon) {
      els.heroPlayIcon.textContent = isPlaying ? '⏸' : '▶';
    }
    if (els.heroPlayLabel) {
      if (isPlaying) {
        els.heroPlayLabel.textContent = '暫停播報';
      } else if (isPaused) {
        els.heroPlayLabel.textContent = '繼續播報';
      } else if (state.mode === 'zh') {
        els.heroPlayLabel.textContent = '開始純中文播報';
      } else if (state.mode === 'en') {
        els.heroPlayLabel.textContent = '開始純英文播報';
      } else {
        els.heroPlayLabel.textContent = '開始中英文播報';
      }
    }

    if (els.heroSummary) {
      if (!total) {
        els.heroSummary.textContent = '正在載入今日新聞播報…';
      } else if (isPlaying || isPaused) {
        els.heroSummary.textContent = `第 ${state.currentIndex + 1} / ${total} 段 · 約 ${mins} 分鐘`;
      } else {
        els.heroSummary.textContent = `共 ${total} 段 · 約 ${mins} 分鐘`;
      }
    }

    // Sticky bottom dock
    if (els.dockPlayIcon) {
      els.dockPlayIcon.textContent = isPlaying ? '⏸' : '▶';
    }
    if (els.dockCounter) {
      els.dockCounter.textContent = total
        ? `${(isPlaying || isPaused) ? state.currentIndex + 1 : 0} / ${total}`
        : '0 / 0';
    }
    if (els.dockProgressFill) {
      const pct = total && (isPlaying || isPaused)
        ? Math.round(((state.currentIndex + 1) / total) * 100)
        : 0;
      els.dockProgressFill.style.width = `${pct}%`;
    }

    if (currentSeg) {
      if (els.dockStatus) {
        els.dockStatus.textContent = isPlaying ? `播報中 · ${currentSeg.badge}` : `已暫停 · ${currentSeg.badge}`;
      }
      if (els.dockTitle) {
        els.dockTitle.textContent = currentSeg.title;
      }
    } else if (state.broadcast) {
      if (els.dockStatus) els.dockStatus.textContent = '準備就緒';
      if (els.dockTitle) {
        els.dockTitle.textContent = `${state.broadcast.date} 每日雙語新聞（共 ${total} 段）`;
      }
    }

    // Clear old highlights
    document.querySelectorAll('.story-card.is-playing-card').forEach((el) => {
      el.classList.remove('is-playing-card');
    });
    document.querySelectorAll('.lang-block.is-speaking').forEach((el) => {
      el.classList.remove('is-speaking');
    });

    if (currentSeg && isPlaying) {
      const cardEl = document.getElementById(currentSeg.cardId);
      if (cardEl && cardEl.classList.contains('story-card')) {
        cardEl.classList.add('is-playing-card');
      }
      const selector = `.lang-block[data-item-id="${CSS.escape(currentSeg.itemId)}"][data-lang="${currentSeg.lang}"]`;
      const blockEl = document.querySelector(selector);
      if (blockEl) {
        blockEl.classList.add('is-speaking');
        if (shouldScroll && state.autoScroll) {
          blockEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
      } else if (shouldScroll && state.autoScroll && cardEl) {
        cardEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }
  }

  /* ========================================================================
     Data Fetching & Archive Switching
     ======================================================================== */

  async function fetchJsonNoCache(url) {
    const sep = url.includes('?') ? '&' : '?';
    const busted = `${url}${sep}t=${Date.now()}`;
    const res = await fetch(busted, { cache: 'no-store' });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} (${url})`);
    }
    return res.json();
  }

  function getRequestedDateFromUrl() {
    try {
      const params = new URLSearchParams(window.location.search);
      const qDate = params.get('date');
      if (qDate && DATE_RE.test(qDate)) return qDate;
    } catch (_) {}

    const hash = (window.location.hash || '').replace(/^#/, '').trim();
    if (DATE_RE.test(hash)) return hash;
    return null;
  }

  function syncUrlDateParam(dateStr) {
    try {
      const url = new URL(window.location.href);
      if (dateStr) {
        url.searchParams.set('date', dateStr);
      }
      window.history.replaceState({}, '', url.toString());
    } catch (_) {}
  }

  function populateDateSelect(indexData, activeDate) {
    if (!els.dateSelect) return;
    const dates = Array.isArray(indexData?.dates) ? indexData.dates : [];
    els.dateSelect.innerHTML = '';

    if (!dates.length) {
      const opt = document.createElement('option');
      opt.value = activeDate || '';
      opt.textContent = activeDate || '今日最新';
      els.dateSelect.appendChild(opt);
      return;
    }

    dates.forEach((entry, idx) => {
      const opt = document.createElement('option');
      opt.value = entry.date;
      const suffix = idx === 0 ? ' · 最新' : '';
      opt.textContent = `${entry.date} (${entry.weekday_zh || ''})${suffix}`;
      els.dateSelect.appendChild(opt);
    });

    if (activeDate && dates.some((d) => d.date === activeDate)) {
      els.dateSelect.value = activeDate;
    } else {
      els.dateSelect.value = dates[0].date;
    }
  }

  async function loadBroadcastData(targetDate = null) {
    stopPlayback();
    els.loadingState.hidden = false;
    els.errorState.hidden = true;
    els.broadcastBody.hidden = true;
    els.btnHeroPlay.disabled = true;

    try {
      let indexData = null;
      try {
        indexData = await fetchJsonNoCache('./data/index.json');
        state.indexData = indexData;
      } catch (_) {
        indexData = null;
      }

      const desiredDate = targetDate || getRequestedDateFromUrl() || indexData?.latest || null;
      let broadcastData = null;

      if (desiredDate && DATE_RE.test(desiredDate)) {
        try {
          broadcastData = await fetchJsonNoCache(`./data/${desiredDate}.json`);
        } catch (_) {
          broadcastData = await fetchJsonNoCache('./data/latest.json');
        }
      } else {
        broadcastData = await fetchJsonNoCache('./data/latest.json');
      }

      state.activeDate = broadcastData.date;
      populateDateSelect(indexData, broadcastData.date);
      renderBroadcast(broadcastData);
    } catch (err) {
      els.loadingState.hidden = true;
      els.broadcastBody.hidden = true;
      els.errorState.hidden = false;
      if (els.errorStateMessage) {
        els.errorStateMessage.textContent = `載入失敗：${err.message || '請稍後再試'}`;
      }
    }
  }

  /* ========================================================================
     Event Handlers
     ======================================================================== */

  function handlePrimaryPlayToggle() {
    if (state.status === 'playing') {
      pausePlayback();
    } else if (state.status === 'paused') {
      startPlaybackAt(state.currentIndex, true);
    } else {
      startPlaybackAt(0, true);
    }
  }

  function handleModeChange(newMode) {
    if (newMode === state.mode) return;
    const wasPlaying = state.status === 'playing';
    const currentItemId = state.queue[state.currentIndex]?.itemId || null;

    state.runToken += 1;
    cancelSpeechHard();
    state.mode = newMode;
    savePref(STORAGE_KEYS.mode, newMode);
    syncModeAndScopeControls();

    state.queue = buildQueue(state.broadcast, state.mode, state.scope);
    let nextIdx = 0;
    if (currentItemId && (wasPlaying || state.status === 'paused')) {
      const found = state.queue.findIndex((seg) => seg.itemId === currentItemId);
      if (found >= 0) nextIdx = found;
    }

    if (wasPlaying && state.queue.length) {
      startPlaybackAt(nextIdx, true);
    } else {
      state.status = 'idle';
      state.currentIndex = nextIdx;
      releaseWakeLock();
      syncPlaybackUI(false);
    }
  }

  function handleScopeChange(newScope) {
    if (newScope === state.scope) return;
    const wasPlaying = state.status === 'playing';

    state.runToken += 1;
    cancelSpeechHard();
    state.scope = newScope;
    syncModeAndScopeControls();
    applyScopeVisibility();

    state.queue = buildQueue(state.broadcast, state.mode, state.scope);
    if (wasPlaying && state.queue.length) {
      startPlaybackAt(0, true);
    } else {
      state.status = 'idle';
      state.currentIndex = 0;
      releaseWakeLock();
      syncPlaybackUI(false);
    }
  }

  function handleRateChange(newRate) {
    const clamped = clampRate(newRate);
    state.rate = clamped;
    savePref(STORAGE_KEYS.rate, clamped);
    syncModeAndScopeControls();

    if (state.status === 'playing') {
      // Restart current segment cleanly at new speed
      startPlaybackAt(state.currentIndex, true);
    } else {
      syncPlaybackUI(false);
    }
  }

  function cycleSpeed() {
    const idx = SPEED_STEPS.findIndex((s) => Math.abs(s - state.rate) < 0.01);
    const next = SPEED_STEPS[(idx + 1) % SPEED_STEPS.length];
    handleRateChange(next);
  }

  function handleJumpToItem(itemId, preferredLang = null) {
    if (!state.broadcast) return;

    // Ensure scope includes the item if user clicked a visible item
    if (preferredLang && state.mode !== 'bilingual' && state.mode !== preferredLang) {
      state.mode = 'bilingual';
      savePref(STORAGE_KEYS.mode, 'bilingual');
      syncModeAndScopeControls();
      state.queue = buildQueue(state.broadcast, state.mode, state.scope);
    }

    const idx = state.queue.findIndex((seg) => {
      if (seg.itemId !== itemId) return false;
      return preferredLang ? seg.lang === preferredLang : true;
    });

    if (idx >= 0) {
      startPlaybackAt(idx, true);
    }
  }

  function toggleTheme() {
    const root = document.documentElement;
    const currentExplicit = root.getAttribute('data-theme');
    const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    const currentlyDark = currentExplicit === 'dark' || (!currentExplicit && prefersDark);
    const nextTheme = currentlyDark ? 'light' : 'dark';
    root.setAttribute('data-theme', nextTheme);
    savePref(STORAGE_KEYS.theme, nextTheme);
  }

  function bindEvents() {
    els.btnHeroPlay.addEventListener('click', handlePrimaryPlayToggle);
    els.btnPlayPause.addEventListener('click', handlePrimaryPlayToggle);

    els.btnPrev.addEventListener('click', () => {
      if (!state.queue.length) return;
      const target = Math.max(0, state.currentIndex - 1);
      startPlaybackAt(target, true);
    });

    els.btnNext.addEventListener('click', () => {
      if (!state.queue.length) return;
      const target = Math.min(state.queue.length - 1, state.currentIndex + 1);
      startPlaybackAt(target, true);
    });

    els.btnStop.addEventListener('click', stopPlayback);

    els.modeControl.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-mode]');
      if (!btn) return;
      handleModeChange(btn.dataset.mode);
    });

    els.scopeControl.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-scope]');
      if (!btn) return;
      handleScopeChange(btn.dataset.scope);
    });

    els.btnSpeedCycle.addEventListener('click', cycleSpeed);
    els.btnDockSpeed.addEventListener('click', cycleSpeed);

    els.speedPresets.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-rate]');
      if (!btn) return;
      handleRateChange(parseFloat(btn.dataset.rate));
    });

    els.btnSettings.addEventListener('click', () => {
      const willOpen = els.settingsDrawer.hidden;
      els.settingsDrawer.hidden = !willOpen;
      els.btnSettings.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });

    els.btnTheme.addEventListener('click', toggleTheme);

    els.selectVoiceZh.addEventListener('change', (e) => {
      state.voiceZhURI = e.target.value;
      savePref(STORAGE_KEYS.voiceZh, state.voiceZhURI);
      if (state.status === 'playing' && state.queue[state.currentIndex]?.lang === 'zh') {
        startPlaybackAt(state.currentIndex, true);
      }
    });

    els.selectVoiceEn.addEventListener('change', (e) => {
      state.voiceEnURI = e.target.value;
      savePref(STORAGE_KEYS.voiceEn, state.voiceEnURI);
      if (state.status === 'playing' && state.queue[state.currentIndex]?.lang === 'en') {
        startPlaybackAt(state.currentIndex, true);
      }
    });

    els.btnTestZh.addEventListener('click', () => speakVoiceSample('zh'));
    els.btnTestEn.addEventListener('click', () => speakVoiceSample('en'));

    els.toggleAutoscroll.addEventListener('change', (e) => {
      state.autoScroll = Boolean(e.target.checked);
      savePref(STORAGE_KEYS.autoScroll, state.autoScroll ? 'true' : 'false');
    });

    els.dateSelect.addEventListener('change', (e) => {
      const selectedDate = e.target.value;
      if (!DATE_RE.test(selectedDate)) return;
      syncUrlDateParam(selectedDate);
      loadBroadcastData(selectedDate);
    });

    els.btnRetryLoad.addEventListener('click', () => {
      loadBroadcastData(state.activeDate);
    });

    // Delegated clicks inside broadcast script cards
    els.broadcastBody.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-action]');
      if (!btn) return;
      const action = btn.dataset.action;
      const itemId = btn.dataset.itemId;
      if (!itemId) return;

      if (action === 'play-card') {
        handleJumpToItem(itemId, null);
      } else if (action === 'play-zh') {
        handleJumpToItem(itemId, 'zh');
      } else if (action === 'play-en') {
        handleJumpToItem(itemId, 'en');
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && state.status === 'playing') {
        acquireWakeLock();
      }
    });

    window.addEventListener('pagehide', () => {
      cancelSpeechHard();
      releaseWakeLock();
    });
  }

  /* ========================================================================
     Bootstrap
     ======================================================================== */

  function init() {
    initDomRefs();
    checkEnvironment();
    syncModeAndScopeControls();
    updateWakeLockBadge('wakeLock' in navigator ? '待機中' : '此裝置不支援', false);
    bindEvents();

    if (synth) {
      refreshVoices();
      if (typeof synth.addEventListener === 'function') {
        synth.addEventListener('voiceschanged', refreshVoices);
      } else {
        synth.onvoiceschanged = refreshVoices;
      }
      setTimeout(refreshVoices, 250);
      setTimeout(refreshVoices, 1000);
    }

    loadBroadcastData();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
