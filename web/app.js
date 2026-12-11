(() => {
  const RECENT_KEY = "dspaceklip_recent_ai_instructions";

  const state = {
    user: null,
    transactions: [],
    topups: [],
    qrisOrders: [],
    payment: { mode: "simulation", midtrans_configured: false, is_production: false, expiry_minutes: 15, client_key: "", snap_js_url: "" },
    selectedPackageId: "nova",
    selectedPaymentMethod: "qris",
    selectedPaymentLabel: "QRIS",
    activeQrisOrder: null,
    qrisPollTimer: null,
    qrisCountdownTimer: null,
    packages: [],
    cost720: 10,
    cost1080: 12,
    preview: null,
    aspectRatio: "9:16",
    layoutMode: "auto",
    subtitleStyle: "casual",
    subtitleColor: "",
    subtitleSize: "medium",
    subtitlePosition: "bottom",
    titleStyle: "kutipan_terang",
    titleColor: "",
    titleSize: "medium",
    titleDuration: 3.0,
    activeJobId: null,
    pollTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  const LAYOUT_LABELS = {
    auto: "Auto (Wajah Pembicara)",
    fit_blur: "Fit Penuh + Blur",
    crop_1_1_blur: "Crop 1:1 + Blur",
    split: "Split (2 Kamera)",
    gameplay: "Gameplay (Facecam + Layar)",
  };

  const SUB_LABELS = {
    casual: "Casual",
    default: "Default",
    pill: "Pill",
    glow: "Glow",
    kinetik: "Kinetik",
    hormozi: "Hormozi",
    karaoke_box: "Karaoke Box",
    neon_magenta: "Neon Pink",
    sinema: "Sinema",
    outline_tebal: "Outline Tebal",
    retro_arcade: "Retro Pixel",
    glass_frost: "Kaca Frost",
    fire_pop: "Api Viral",
    minimal_serif: "Editorial",
    comic_boom: "Komik Pop",
    cyber_glitch: "Cyber Glitch",
  };

  const TITLE_LABELS = {
    kutipan_terang: "Kutipan Terang",
    minimal: "Minimal",
    keramat: "Keramat",
    glitch: "Glitch",
    breaking_news: "Breaking News",
    kaca_blur: "Kaca Blur",
    kuning_tegas: "Kuning Tegas",
    pita_gradien: "Pita Gradien",
    sorot_kolase: "Sorot Kolase",
    sorot_tembus: "Sorot Tembus",
    sorot_kartu: "Sorot Kartu",
    lebur: "Lebur",
    tumpuk: "Tumpuk",
    pita_garis: "Pita",
    kliping: "Kliping",
    sobek: "Sobek",
    cari: "Cari",
    papan: "Papan",
    dialog: "Dialog",
    elegan: "Elegan",
  };

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  function parseTimestampInput(raw) {
    const s = (raw || "").trim();
    if (!s) return null;
    if (/^\d+$/.test(s)) return Number(s) * 60;
    const parts = s.split(":").map((p) => Number(p));
    if (parts.some((n) => Number.isNaN(n) || n < 0)) return null;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return null;
  }

  function formatSec(sec) {
    const total = Math.max(0, Math.round(sec || 0));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function formatHms(sec) {
    const total = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function appendQueryParam(url, key, val) {
    if (!url) return "";
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}${encodeURIComponent(key)}=${encodeURIComponent(val)}`;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // --- Navigation ---
  function switchTab(tab) {
    document.querySelectorAll("[data-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tab);
    });
    $("tabCreate").classList.toggle("hidden", tab !== "create");
    $("tabClips").classList.toggle("hidden", tab !== "clips");
    if ($("tabTopup")) {
      $("tabTopup").classList.toggle("hidden", tab !== "topup");
    }
    if ($("tabAdmin")) {
      $("tabAdmin").classList.toggle("hidden", tab !== "admin");
    }
    if (tab === "clips") loadGallery();
    if (tab === "topup") renderTopupPage();
    if (tab === "admin") loadAdminPanel();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btnGoToGallery").addEventListener("click", () => switchTab("clips"));
  const collapseBtn = $("btnCollapseSidebar");
  if (collapseBtn) {
    collapseBtn.addEventListener("click", () => {
      $("sidebar").classList.toggle("collapsed");
    });
  }

  // --- Recent AI Instructions ---
  function loadRecentInstructions() {
    try {
      const saved = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      return Array.isArray(saved) ? saved : [];
    } catch {
      return [];
    }
  }

  function saveRecentInstruction(text) {
    const clean = (text || "").trim();
    if (!clean) return;
    const list = loadRecentInstructions().filter((t) => t !== clean);
    list.unshift(clean);
    localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, 5)));
    renderRecentChips();
  }

  function renderRecentChips() {
    const row = $("recentChipsRow");
    const items = loadRecentInstructions();
    if (!items.length) {
      row.classList.add("hidden");
      return;
    }
    row.classList.remove("hidden");
    row.innerHTML = `<span class="cn-chips-title">Terakhir:</span>`;
    items.forEach((txt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cn-chip";
      btn.textContent = txt.length > 46 ? txt.slice(0, 45) + "…" : txt;
      btn.title = txt;
      btn.addEventListener("click", () => {
        $("aiInstruction").value = txt;
        updateSummary();
      });
      row.appendChild(btn);
    });
  }

  $("exampleChipsRow").addEventListener("click", (e) => {
    const chip = e.target.closest(".cn-chip, .ds-chip, .chip");
    if (!chip) return;
    $("aiInstruction").value = chip.dataset.prompt || chip.textContent;
    updateSummary();
  });

  $("aiInstruction").addEventListener("input", updateSummary);

  // --- Summary Updater ---
  function updateSummary() {
    const subOn = $("toggleSubtitles").checked;
    const titleOn = $("toggleOpeningTitle").checked;
    const instr = $("aiInstruction").value.trim();

    $("sumLayout").textContent = `${LAYOUT_LABELS[state.layoutMode] || state.layoutMode} (${state.aspectRatio})`;
    $("sumSub").textContent = subOn ? `Aktif (${SUB_LABELS[state.subtitleStyle] || state.subtitleStyle})` : "Nonaktif";
    $("sumTitle").textContent = titleOn
      ? `${state.titleDuration} detik (${TITLE_LABELS[state.titleStyle] || state.titleStyle})`
      : "Nonaktif";
    if ($("subSelectedLabel")) {
      $("subSelectedLabel").textContent = subOn ? (SUB_LABELS[state.subtitleStyle] || state.subtitleStyle) : "Nonaktif";
    }
    if ($("titleSelectedLabel")) {
      $("titleSelectedLabel").textContent = titleOn ? (TITLE_LABELS[state.titleStyle] || state.titleStyle) : "Nonaktif";
    }
    $("sumAi").textContent = instr
      ? (instr.length > 26 ? instr.slice(0, 25) + "…" : instr)
      : "Momen viral terbaik";

    const len = $("clipLengthSelect").value;
    const res = $("toggle1080p").checked ? "1080p" : "720p";
    const langMap = { auto: "Otomatis", id: "Indonesia", en: "English" };
    const lang = langMap[$("languageSelect").value] || "Otomatis";
    $("advancedSummary").textContent = `${len}s · ${res} · ${lang}`;
    updateBillingUI();
  }

  function currentJobCost() {
    return $("toggle1080p").checked ? state.cost1080 : state.cost720;
  }

  function updateBillingUI() {
    const u = state.user;
    if (!u) return;

    const isAdmin = u.role === "admin";
    const cost = currentJobCost();
    const hasCredits = u.credits >= cost;
    const hasTrial = u.free_trials_remaining > 0;

    // Header pill
    if (isAdmin) {
      $("headerCreditText").textContent = "Admin • Unlimited";
      $("btnHeaderTopup").classList.add("hidden");
    } else if (hasCredits) {
      $("headerCreditText").textContent = `${u.credits} Kredit`;
      $("btnHeaderTopup").classList.remove("hidden");
    } else if (hasTrial) {
      $("headerCreditText").textContent = `${u.credits} cr • 1x Gratis`;
      $("btnHeaderTopup").classList.remove("hidden");
    } else {
      $("headerCreditText").textContent = `${u.credits} Kredit`;
      $("btnHeaderTopup").classList.remove("hidden");
    }

    const chipEl = $("headerUserChip");
    if (chipEl) {
      const safeEmail = escapeHtml(u.email || u.username);
      const avatarHtml = u.avatar_url
        ? `<img class="cn-user-avatar" src="${escapeHtml(u.avatar_url)}" alt="" referrerpolicy="no-referrer" />`
        : "";
      chipEl.innerHTML = `${avatarHtml}<span class="cn-user-chip-text">${safeEmail}</span>`;
      chipEl.title = `${u.display_name} • ${u.email || u.username} (${u.role})`;
    }

    // Watermark enforcement indicator when user is on 1x free trial
    const wmInput = $("watermarkInput");
    const wmHint = $("wmLockHint");
    const usingTrial = !isAdmin && !hasCredits && hasTrial;
    if (usingTrial) {
      wmInput.value = "dspaceklip";
      wmInput.readOnly = true;
      wmInput.style.opacity = "0.75";
      if (wmHint) wmHint.classList.remove("hidden");
    } else {
      if (wmInput.readOnly && wmInput.value === "dspaceklip") wmInput.value = "";
      wmInput.readOnly = false;
      wmInput.style.opacity = "1";
      if (wmHint) wmHint.classList.add("hidden");
    }

    // Action bar billing chip
    const chip = $("sumBilling");
    if (chip) {
      chip.classList.remove("warn");
      if (isAdmin) {
        chip.innerHTML = `<b>Biaya:</b> Gratis (Admin)`;
      } else if (hasCredits) {
        chip.innerHTML = `<b>Biaya:</b> ${cost} Kredit (Tanpa Watermark)`;
      } else if (hasTrial) {
        chip.innerHTML = `<b>Biaya:</b> 1x Gratis (Watermark dspaceklip)`;
      } else {
        chip.classList.add("warn");
        chip.innerHTML = `<b>Saldo Kurang:</b> Butuh ${cost} Kredit`;
      }
    }
  }

  // --- Interactive Style Selectors ---
  $("btnToggleSlice").addEventListener("click", () => {
    $("sliceDrawer").classList.toggle("open");
  });

  $("btnToggleAspect").addEventListener("click", () => {
    state.aspectRatio = state.aspectRatio === "9:16" ? "1:1" : "9:16";
    $("aspectLabel").textContent = state.aspectRatio;
    updateSummary();
  });

  $("layoutGrid").addEventListener("click", (e) => {
    const card = e.target.closest(".cn-tpl-card, .ds-visual-card, .style-card");
    if (!card) return;
    $("layoutGrid").querySelectorAll(".cn-tpl-card, .ds-visual-card, .style-card").forEach((c) => c.classList.remove("selected"));
    card.classList.add("selected");
    state.layoutMode = card.dataset.layout;
    updateSummary();
  });

  $("subtitleStyleGrid").addEventListener("click", (e) => {
    const card = e.target.closest(".cn-tpl-card, .ds-visual-card, .style-card");
    if (!card) return;
    $("subtitleStyleGrid").querySelectorAll(".cn-tpl-card, .ds-visual-card, .style-card").forEach((c) => c.classList.remove("selected"));
    card.classList.add("selected");
    state.subtitleStyle = card.dataset.substyle;
    updateSummary();
  });

  $("titleStyleGrid").addEventListener("click", (e) => {
    const card = e.target.closest(".cn-tpl-card, .ds-visual-card, .style-card");
    if (!card) return;
    $("titleStyleGrid").querySelectorAll(".cn-tpl-card, .ds-visual-card, .style-card").forEach((c) => c.classList.remove("selected"));
    card.classList.add("selected");
    state.titleStyle = card.dataset.titlestyle;
    updateSummary();
  });

  // Expand / collapse extra template rows via down-arrow buttons next to Warna & ukuran
  function bindTemplateExpand(btnId, extraRowId) {
    const btn = $(btnId);
    const row = $(extraRowId);
    if (!btn || !row) return;
    btn.addEventListener("click", () => {
      const willExpand = row.classList.contains("hidden");
      row.classList.toggle("hidden", !willExpand);
      btn.classList.toggle("expanded", willExpand);
      btn.setAttribute("aria-expanded", String(willExpand));
    });
  }

  bindTemplateExpand("btnSubMore", "subExtraRow");
  bindTemplateExpand("btnTitleMore", "titleExtraRow");

  $("toggleSubtitles").addEventListener("change", () => {
    $("subtitleGroup").classList.toggle("disabled-group", !$("toggleSubtitles").checked);
    updateSummary();
  });

  $("toggleOpeningTitle").addEventListener("change", () => {
    $("titleGroup").classList.toggle("disabled-group", !$("toggleOpeningTitle").checked);
    updateSummary();
  });

  $("btnSubCustomize").addEventListener("click", () => {
    $("subCustomizeDrawer").classList.toggle("open");
  });

  $("btnTitleCustomize").addEventListener("click", () => {
    $("titleCustomizeDrawer").classList.toggle("open");
  });

  $("subColorSwatches").addEventListener("click", (e) => {
    const sw = e.target.closest(".swatch");
    if (!sw) return;
    $("subColorSwatches").querySelectorAll(".swatch").forEach((s) => s.classList.remove("active"));
    sw.classList.add("active");
    state.subtitleColor = sw.dataset.color || "";
  });

  $("titleColorSwatches").addEventListener("click", (e) => {
    const sw = e.target.closest(".swatch");
    if (!sw) return;
    $("titleColorSwatches").querySelectorAll(".swatch").forEach((s) => s.classList.remove("active"));
    sw.classList.add("active");
    state.titleColor = sw.dataset.color || "";
  });

  document.querySelectorAll(".cn-seg, .ds-seg, .seg-btns").forEach((group) => {
    group.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      group.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const seg = group.dataset.seg;
      if (seg === "subSize") state.subtitleSize = btn.dataset.val;
      if (seg === "subPos") state.subtitlePosition = btn.dataset.val;
      if (seg === "titleSize") state.titleSize = btn.dataset.val;
      if (seg === "titleDur") {
        state.titleDuration = Number(btn.dataset.val);
        updateSummary();
      }
    });
  });

  // Advanced pills
  $("advancedHeader").addEventListener("click", () => {
    const pills = $("advancedPills");
    const collapsed = pills.classList.toggle("hidden");
    $("advancedChevron").style.transform = collapsed ? "rotate(180deg)" : "";
  });

  $("clipLengthSelect").addEventListener("change", updateSummary);
  $("languageSelect").addEventListener("change", updateSummary);
  $("toggle1080p").addEventListener("change", () => {
    $("hdPill").classList.toggle("active-pill", $("toggle1080p").checked);
    updateSummary();
  });
  $("toggleCta").addEventListener("change", () => {
    const on = $("toggleCta").checked;
    $("ctaPill").classList.toggle("active-pill", on);
    $("ctaTextPill").classList.toggle("hidden", !on);
  });

  // --- YouTube Video Preview ---
  async function fetchPreview() {
    const url = $("youtubeUrlInput").value.trim();
    if (!url) {
      showToast("Tempel link YouTube terlebih dahulu.");
      return;
    }
    const btn = $("btnFetchPreview");
    btn.disabled = true;
    btn.textContent = "Memuat...";
    try {
      const resp = await fetch("/api/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "URL YouTube tidak valid");

      state.preview = data;
      $("thumbEmpty").classList.add("hidden");
      const img = $("previewThumb");
      img.src = data.thumbnail;
      img.classList.remove("hidden");

      const dur = $("previewDuration");
      if (data.duration_text && data.duration_text !== "--:--") {
        dur.textContent = data.duration_text;
        dur.classList.remove("hidden");
      } else {
        dur.classList.add("hidden");
      }

      $("previewTitle").textContent = data.title || "Video YouTube";
      $("previewChannel").textContent = data.channel || "YouTube";

      const cacheEl = $("cacheTag");
      if (data.is_cached_video && data.is_cached_transcript) {
        cacheEl.textContent = "✓ Video & transkrip sudah di-cache (proses super cepat)";
        cacheEl.classList.remove("hidden");
      } else if (data.is_cached_video) {
        cacheEl.textContent = "✓ Video sudah di-cache lokal";
        cacheEl.classList.remove("hidden");
      } else {
        cacheEl.classList.add("hidden");
      }
    } catch (err) {
      showToast(err.message || "Gagal memuat preview video");
    } finally {
      btn.disabled = false;
      btn.textContent = "Muat Video";
    }
  }

  $("btnFetchPreview").addEventListener("click", fetchPreview);
  $("youtubeUrlInput").addEventListener("paste", () => {
    setTimeout(() => {
      const val = $("youtubeUrlInput").value.trim();
      if (val.includes("youtube.com") || val.includes("youtu.be")) fetchPreview();
    }, 100);
  });
  $("youtubeUrlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      fetchPreview();
    }
  });

  function formatBytes(bytes) {
    const b = Number(bytes || 0);
    if (b <= 0) return "0 MB";
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(0)} KB`;
    return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  }

  // --- Confirmation Modal for Deleting Content ---
  let pendingDeleteAction = null;

  function openDeleteModal({ title, desc, showCacheOption = false, onConfirm }) {
    $("deleteModalTitleText").textContent = title;
    $("deleteModalDesc").textContent = desc;
    $("deleteCacheCheck").checked = false;
    $("deleteCacheWrap").classList.toggle("hidden", !showCacheOption);
    pendingDeleteAction = onConfirm;
    $("deleteModal").classList.remove("hidden");
  }

  function closeDeleteModal() {
    $("deleteModal").classList.add("hidden");
    pendingDeleteAction = null;
  }

  $("btnCancelDelete").addEventListener("click", closeDeleteModal);
  $("deleteModal").addEventListener("click", (e) => {
    if (e.target === $("deleteModal")) closeDeleteModal();
  });

  $("btnConfirmDelete").addEventListener("click", async () => {
    if (!pendingDeleteAction) return;
    const btn = $("btnConfirmDelete");
    btn.disabled = true;
    btn.textContent = "Menghapus...";
    try {
      await pendingDeleteAction($("deleteCacheCheck").checked);
      closeDeleteModal();
    } catch (err) {
      showToast(err.message || "Gagal menghapus konten");
    } finally {
      btn.disabled = false;
      btn.textContent = "Ya, Hapus";
    }
  });

  async function copyText(text, okMsg) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(okMsg);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      showToast(okMsg);
    }
  }

  function renderHashtagChipsHtml(tags) {
    return (tags || [])
      .map((t) => `<span class="hashtag-chip" data-tag="${escapeHtml(t)}" title="Klik untuk salin">${escapeHtml(t)}</span>`)
      .join("");
  }

  // --- Clip Edit Quota (Max 3 Edits within 3 Hours -> Permanent Lock) ---
  let activeEditContext = null;
  let editSaveInFlight = false;
  let clipEditTicker = null;

  function computeClipEditState(clip, groupMeta = null) {
    const maxEdits = Number(clip?.max_edits || 3);
    const editCount = Number(clip?.edit_count || 0);
    const editsRemaining = Math.max(0, maxEdits - editCount);
    const nowSec = Date.now() / 1000;
    const createdTs = Number(clip?.created_ts || groupMeta?.created_ts || 0);
    const expiresAt = Number(clip?.edit_expires_at || (createdTs ? createdTs + 3 * 3600 : 0));
    const secsRemaining = expiresAt > 0
      ? Math.max(0, Math.floor(expiresAt - nowSec))
      : Math.max(0, Number(clip?.edit_seconds_remaining || 0));
    const isLegacy = Boolean(groupMeta?.is_legacy);

    let locked = Boolean(clip?.edit_locked);
    let lockReason = clip?.edit_lock_reason || "";
    if (isLegacy) {
      locked = true;
      lockReason = "Klip CLI lama tidak dapat diedit.";
    } else if (editCount >= maxEdits) {
      locked = true;
      lockReason = `Batas maksimal ${maxEdits}x edit telah habis (terkunci permanen).`;
    } else if (expiresAt > 0 && secsRemaining <= 0) {
      locked = true;
      lockReason = "Batas waktu edit 3 jam telah berakhir (terkunci permanen).";
    }
    return { maxEdits, editCount, editsRemaining, expiresAt, secsRemaining, locked, lockReason };
  }

  function updateEditDurPreview() {
    const el = $("editDurPreview");
    if (!el) return;
    const s = parseFloat($("editStartSec").value);
    const e = parseFloat($("editEndSec").value);
    if (!Number.isNaN(s) && !Number.isNaN(e) && e > s) {
      el.textContent = `(durasi ${Math.round(e - s)}d)`;
    } else {
      el.textContent = "";
    }
  }

  function syncEditSectionVisibility() {
    const subSec = $("editSubFields")?.closest(".cn-edit-section");
    if (subSec) subSec.classList.toggle("dimmed", !$("editSubEnabled").checked);
    const titleSec = $("editTitleFields")?.closest(".cn-edit-section");
    if (titleSec) titleSec.classList.toggle("dimmed", !$("editTitleEnabled").checked);
  }

  function tickClipEditCountdowns() {
    const nowSec = Date.now() / 1000;
    document.querySelectorAll(".clip-edit-countdown[data-edit-expires]").forEach((el) => {
      const exp = Number(el.dataset.editExpires || 0);
      if (!exp) return;
      const rem = Math.max(0, Math.floor(exp - nowSec));
      el.textContent = formatHms(rem);
      if (rem <= 0) {
        const bar = el.closest(".clip-edit-bar");
        const card = el.closest(".clip-card");
        if (bar && !bar.classList.contains("locked")) {
          bar.classList.add("locked");
          bar.innerHTML = `<span class="clip-edit-quota">&#128274; Terkunci Permanen &middot; Batas 3 jam berakhir</span>`;
        }
        const editBtn = card?.querySelector("[data-edit-item]");
        if (editBtn) {
          editBtn.disabled = true;
          editBtn.textContent = "🔒 Terkunci";
          editBtn.title = "Batas waktu edit 3 jam telah berakhir (terkunci permanen).";
        }
      }
    });

    if (activeEditContext && $("editClipModal") && !$("editClipModal").classList.contains("hidden")) {
      const st = computeClipEditState(activeEditContext.clip, activeEditContext.groupMeta);
      if ($("editQuotaBadge")) {
        $("editQuotaBadge").textContent = st.locked
          ? "EDIT TERKUNCI PERMANEN"
          : `SISA EDIT: ${st.editsRemaining}/${st.maxEdits} · SISA WAKTU ${formatHms(st.secsRemaining)}`;
      }
      if (st.locked && !editSaveInFlight) {
        $("btnSaveClipEdit").disabled = true;
        $("btnSaveClipEdit").textContent = "Edit Terkunci Permanen";
      }
    }
  }

  function ensureClipEditTicker() {
    if (clipEditTicker) return;
    clipEditTicker = setInterval(tickClipEditCountdowns, 1000);
  }

  function openEditClipModal(groupId, clip, groupMeta, onEdited) {
    const st = computeClipEditState(clip, groupMeta);
    if (st.locked) {
      showToast(st.lockReason || "Klip ini sudah terkunci permanen dan tidak bisa diedit lagi.");
      return;
    }

    activeEditContext = { groupId, clip, groupMeta, onEdited };
    const cfg = { ...(groupMeta?.settings || {}), ...(clip.edit_settings || {}) };

    $("editModalTitle").textContent = `Edit Klip #${clip.index || 1}`;
    $("editQuotaBadge").textContent = `SISA EDIT: ${st.editsRemaining}/${st.maxEdits} · SISA WAKTU ${formatHms(st.secsRemaining)}`;

    $("editClipTitle").value = clip.title || "";
    $("editStartSec").value = Number(clip.start_time || 0).toFixed(1);
    $("editEndSec").value = Number(clip.end_time || 30).toFixed(1);
    $("editLayoutMode").value = cfg.layout_mode || "auto";
    $("editAspectRatio").value = cfg.aspect_ratio || "9:16";

    $("editSubEnabled").checked = cfg.subtitles !== undefined ? Boolean(cfg.subtitles) : true;
    $("editSubStyle").value = cfg.subtitle_style || "casual";
    $("editSubColor").value = cfg.subtitle_color || "";
    $("editSubSize").value = cfg.subtitle_size || "medium";
    $("editSubPos").value = cfg.subtitle_position || "bottom";

    $("editTitleEnabled").checked = cfg.opening_title !== undefined ? Boolean(cfg.opening_title) : true;
    $("editTitleStyle").value = cfg.title_style || "kutipan_terang";
    $("editTitleColor").value = cfg.title_color || "";
    $("editTitleSize").value = cfg.title_size || "medium";
    $("editTitleDuration").value = String(Math.round(Number(cfg.title_duration || 3)));

    const isFreeWm = Boolean(groupMeta?.watermarked);
    const wmInp = $("editWatermark");
    if (isFreeWm) {
      wmInp.value = "dspaceklip";
      wmInp.readOnly = true;
      wmInp.style.opacity = "0.75";
      $("editWmHint").classList.remove("hidden");
    } else {
      wmInp.value = cfg.watermark_text || "";
      wmInp.readOnly = false;
      wmInp.style.opacity = "1";
      $("editWmHint").classList.add("hidden");
    }

    $("editCtaEnabled").checked = Boolean(cfg.cta_enabled);
    $("editCtaText").value = cfg.cta_text || "Follow untuk part selanjutnya!";

    const saveBtn = $("btnSaveClipEdit");
    saveBtn.disabled = false;
    saveBtn.textContent = `Simpan & Render Ulang (Edit ke-${st.editCount + 1}/${st.maxEdits})`;

    updateEditDurPreview();
    syncEditSectionVisibility();
    $("editClipModal").classList.remove("hidden");
    ensureClipEditTicker();
  }

  function closeEditClipModal() {
    if (editSaveInFlight) return;
    $("editClipModal").classList.add("hidden");
    activeEditContext = null;
  }

  if ($("btnCloseEditModal")) $("btnCloseEditModal").addEventListener("click", closeEditClipModal);
  if ($("btnCancelClipEdit")) $("btnCancelClipEdit").addEventListener("click", closeEditClipModal);
  if ($("editClipModal")) {
    $("editClipModal").addEventListener("click", (e) => {
      if (e.target === $("editClipModal")) closeEditClipModal();
    });
  }
  if ($("editStartSec")) $("editStartSec").addEventListener("input", updateEditDurPreview);
  if ($("editEndSec")) $("editEndSec").addEventListener("input", updateEditDurPreview);
  if ($("editSubEnabled")) $("editSubEnabled").addEventListener("change", syncEditSectionVisibility);
  if ($("editTitleEnabled")) $("editTitleEnabled").addEventListener("change", syncEditSectionVisibility);

  if ($("editClipForm")) {
    $("editClipForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!activeEditContext || editSaveInFlight) return;
      const { groupId, clip, groupMeta, onEdited } = activeEditContext;
      const st = computeClipEditState(clip, groupMeta);
      if (st.locked) {
        showToast(st.lockReason || "Edit klip sudah terkunci permanen.");
        closeEditClipModal();
        return;
      }

      const startSec = parseFloat($("editStartSec").value);
      const endSec = parseFloat($("editEndSec").value);
      if (Number.isNaN(startSec) || Number.isNaN(endSec) || endSec <= startSec + 2.0) {
        showToast("Durasi klip minimal 3 detik (waktu selesai harus lebih besar dari waktu mulai).");
        return;
      }
      if (endSec - startSec > 180.0) {
        showToast("Durasi maksimal edit klip adalah 180 detik.");
        return;
      }

      const payload = {
        title: $("editClipTitle").value.trim() || clip.title,
        start_time: startSec,
        end_time: endSec,
        layout_mode: $("editLayoutMode").value,
        aspect_ratio: $("editAspectRatio").value,
        subtitles: $("editSubEnabled").checked,
        subtitle_style: $("editSubStyle").value,
        subtitle_color: $("editSubColor").value || null,
        subtitle_size: $("editSubSize").value,
        subtitle_position: $("editSubPos").value,
        opening_title: $("editTitleEnabled").checked,
        title_style: $("editTitleStyle").value,
        title_color: $("editTitleColor").value || null,
        title_size: $("editTitleSize").value,
        title_duration: Number($("editTitleDuration").value || 3),
        watermark_text: $("editWatermark").value.trim(),
        cta_enabled: $("editCtaEnabled").checked,
        cta_text: $("editCtaText").value.trim() || "Follow untuk part selanjutnya!",
      };

      const saveBtn = $("btnSaveClipEdit");
      editSaveInFlight = true;
      saveBtn.disabled = true;
      saveBtn.textContent = "Merender ulang video...";

      try {
        const resp = await fetch(
          `/api/clips/${encodeURIComponent(groupId)}/item/${clip.index || 1}/edit`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          }
        );
        const res = await resp.json();
        if (!resp.ok) {
          throw new Error(res.detail || "Gagal menyimpan edit video");
        }
        const updatedClip = res.clip;
        editSaveInFlight = false;
        closeEditClipModal();
        if (updatedClip.edit_locked) {
          showToast(`Edit ${updatedClip.edit_count}/${updatedClip.max_edits} selesai — klip kini terkunci permanen.`);
        } else {
          showToast(`Klip berhasil diedit! Sisa kuota edit: ${updatedClip.edits_remaining}/${updatedClip.max_edits}`);
        }
        if (onEdited) onEdited(updatedClip);
      } catch (err) {
        editSaveInFlight = false;
        saveBtn.disabled = false;
        saveBtn.textContent = `Simpan & Render Ulang (Edit ke-${st.editCount + 1}/${st.maxEdits})`;
        showToast(err.message || "Gagal merender ulang klip");
      }
    });
  }

  // --- Clip Card Renderer ---
  function renderClipCards(container, shorts, groupId = null, onDeleted = null, groupMeta = null, onEdited = null) {
    container.innerHTML = "";
    if (!shorts || !shorts.length) {
      container.innerHTML = `<div class="empty-state">Tidak ada klip yang tersisa.</div>`;
      return;
    }
    ensureClipEditTicker();
    shorts.forEach((s, idx) => {
      const card = document.createElement("div");
      card.className = "clip-card";
      const clipIndex = s.index || idx + 1;
      const sizeStr = s.file_size ? ` · ${formatBytes(s.file_size)}` : "";
      const timeText = `${formatSec(s.start_time)} → ${formatSec(s.end_time)} (${Math.round(s.duration || 0)}d)${sizeStr}`;
      let clipTags = Array.isArray(s.hashtags) ? [...s.hashtags] : [];
      const editSt = computeClipEditState(s, groupMeta);
      const videoDlHref = s.video_url ? appendQueryParam(s.video_url, "download", "1") : "";
      const srtDlHref = s.subtitle_url ? appendQueryParam(s.subtitle_url, "download", "1") : "";

      const editBarHtml = groupId
        ? editSt.locked
          ? `<div class="clip-edit-bar locked" title="${escapeHtml(editSt.lockReason)}">
               <span class="clip-edit-quota">&#128274; Terkunci Permanen &middot; ${escapeHtml(editSt.lockReason || "Edit habis")}</span>
             </div>`
          : `<div class="clip-edit-bar">
               <span class="clip-edit-quota">&#9998; Edit tersisa ${editSt.editsRemaining}/${editSt.maxEdits}</span>
               <span>Sisa waktu <span class="clip-edit-countdown" data-edit-expires="${editSt.expiresAt}">${formatHms(editSt.secsRemaining)}</span></span>
             </div>`
        : "";

      const editBtnHtml = groupId
        ? editSt.locked
          ? `<button type="button" class="btn-dl edit" data-edit-item="${clipIndex}" disabled title="${escapeHtml(editSt.lockReason)}">&#128274; Terkunci</button>`
          : `<button type="button" class="btn-dl edit" data-edit-item="${clipIndex}" title="Edit klip (maks 3x dalam 3 jam)">&#9998; Edit (${editSt.editsRemaining}/${editSt.maxEdits})</button>`
        : "";

      card.innerHTML = `
        <div class="clip-video-wrap">
          ${
            s.video_url
              ? `<video controls playsinline preload="metadata" src="${escapeHtml(s.video_url)}"></video>`
              : `<div style="padding:20px;color:#fca5a5;font-size:12px;">Gagal render: ${escapeHtml(s.error || "Error")}</div>`
          }
          <span class="score-pill">Skor ${s.score || 0}/100</span>
        </div>
        <div class="clip-body">
          <div class="clip-title">#${idx + 1} ${escapeHtml(s.title)}</div>
          <div class="clip-time">${timeText}</div>
          ${s.hook_sentence ? `<div class="clip-hook">&ldquo;${escapeHtml(s.hook_sentence)}&rdquo;</div>` : ""}
          ${s.virality_reason ? `<div class="clip-reason">${escapeHtml(s.virality_reason)}</div>` : ""}
          <div class="clip-hashtags-box">
            <div class="clip-hashtags-head">
              <span class="clip-hashtags-label">Hashtag Viral</span>
              <div class="clip-hashtags-tools">
                <button type="button" class="tag-mini-btn" data-copy-tags>Salin</button>
                <button type="button" class="tag-mini-btn" data-copy-caption title="Salin judul + hook + hashtag">Caption</button>
                ${groupId ? `<button type="button" class="tag-mini-btn" data-regen-tags title="Buat ulang hashtag dengan Gemini AI">&#10024; AI</button>` : ""}
              </div>
            </div>
            <div class="clip-hashtags-list">${renderHashtagChipsHtml(clipTags)}</div>
          </div>
          ${editBarHtml}
          <div class="clip-actions">
            ${s.video_url ? `<a class="btn-dl" href="${escapeHtml(videoDlHref)}">Unduh MP4</a>` : ""}
            ${editBtnHtml}
            ${s.subtitle_url ? `<a class="btn-dl outline" href="${escapeHtml(srtDlHref)}">SRT</a>` : ""}
            ${
              groupId
                ? `<button type="button" class="btn-dl danger" data-del-item="${clipIndex}" title="Hapus klip ini">
                     <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/></svg>
                     Hapus
                   </button>`
                : ""
            }
          </div>
        </div>
      `;

      const editItemBtn = card.querySelector("[data-edit-item]");
      if (editItemBtn && groupId && !editSt.locked) {
        editItemBtn.addEventListener("click", () => {
          openEditClipModal(groupId, s, groupMeta, (updatedClip) => {
            if (onEdited) {
              onEdited(updatedClip);
            } else {
              loadGallery();
            }
          });
        });
      }

      const tagsListEl = card.querySelector(".clip-hashtags-list");
      tagsListEl.addEventListener("click", (e) => {
        const chip = e.target.closest(".hashtag-chip");
        if (chip) copyText(chip.dataset.tag || chip.textContent, `Disalin: ${chip.textContent}`);
      });

      card.querySelector("[data-copy-tags]").addEventListener("click", () => {
        if (!clipTags.length) return;
        copyText(clipTags.join(" "), `${clipTags.length} hashtag berhasil disalin!`);
      });

      card.querySelector("[data-copy-caption]").addEventListener("click", () => {
        const parts = [s.title || ""];
        if (s.hook_sentence) parts.push(`"${s.hook_sentence}"`);
        if (clipTags.length) parts.push("", clipTags.join(" "));
        copyText(parts.join("\n"), "Caption + hashtag berhasil disalin!");
      });

      const regenBtn = card.querySelector("[data-regen-tags]");
      if (regenBtn && groupId) {
        regenBtn.addEventListener("click", async () => {
          regenBtn.disabled = true;
          regenBtn.textContent = "…";
          try {
            const resp = await fetch(
              `/api/clips/${encodeURIComponent(groupId)}/item/${clipIndex}/hashtags`,
              { method: "POST" }
            );
            const res = await resp.json();
            if (!resp.ok) throw new Error(res.detail || "Gagal generate hashtag");
            clipTags = res.hashtags || [];
            tagsListEl.innerHTML = renderHashtagChipsHtml(clipTags);
            showToast("Hashtag viral diperbarui oleh Gemini AI!");
          } catch (err) {
            showToast(err.message || "Gagal memperbarui hashtag");
          } finally {
            regenBtn.disabled = false;
            regenBtn.innerHTML = "&#10024; AI";
          }
        });
      }

      const delItemBtn = card.querySelector("[data-del-item]");
      if (delItemBtn && groupId) {
        delItemBtn.addEventListener("click", () => {
          openDeleteModal({
            title: "Hapus Klip Ini?",
            desc: `Klip "#${idx + 1} ${s.title}"${s.file_size ? ` (${formatBytes(s.file_size)})` : ""} beserta file subtitle-nya akan dihapus permanen.`,
            showCacheOption: false,
            onConfirm: async () => {
              const resp = await fetch(
                `/api/clips/${encodeURIComponent(groupId)}/item/${clipIndex}`,
                { method: "DELETE" }
              );
              const res = await resp.json();
              if (!resp.ok) throw new Error(res.detail || "Gagal menghapus klip");
              showToast(`Klip dihapus (${formatBytes(res.freed_bytes)} dibebaskan)`);
              if (onDeleted) onDeleted(clipIndex);
              refreshClipBadge();
            },
          });
        });
      }

      container.appendChild(card);
    });
  }

  // --- Start Generation Job ---
  function updateStagePills(stage) {
    const order = ["download", "transcribe", "highlights", "render", "done"];
    const curIdx = order.indexOf(stage);
    document.querySelectorAll(".stage-pill").forEach((pill) => {
      const pIdx = order.indexOf(pill.dataset.stage);
      pill.classList.remove("active", "done");
      if (curIdx >= 0 && pIdx < curIdx) pill.classList.add("done");
      else if (stage === "done") pill.classList.add("done");
      else if (pIdx === curIdx) pill.classList.add("active");
    });
  }

  function setGenerateBtnState(disabled, label) {
    const btn = $("btnGenerate");
    btn.disabled = disabled;
    const span = btn.querySelector("span");
    if (span) span.textContent = label;
    else btn.textContent = label;
  }

  async function startJob() {
    const url = $("youtubeUrlInput").value.trim();
    if (!url) {
      showToast("Masukkan link YouTube terlebih dahulu.");
      $("youtubeUrlInput").focus();
      return;
    }

    const aiInstruction = $("aiInstruction").value.trim();
    if (aiInstruction) saveRecentInstruction(aiInstruction);

    const payload = {
      url,
      ai_instruction: aiInstruction,
      layout_mode: state.layoutMode,
      aspect_ratio: state.aspectRatio,
      subtitles: $("toggleSubtitles").checked,
      subtitle_style: state.subtitleStyle,
      subtitle_color: state.subtitleColor || null,
      subtitle_size: state.subtitleSize,
      subtitle_position: state.subtitlePosition,
      opening_title: $("toggleOpeningTitle").checked,
      title_style: state.titleStyle,
      title_color: state.titleColor || null,
      title_size: state.titleSize,
      title_duration: state.titleDuration,
      clip_length: $("clipLengthSelect").value,
      download_format: $("toggle1080p").checked ? "1080" : "720",
      language: $("languageSelect").value === "auto" ? null : $("languageSelect").value,
      clip_start_sec: parseTimestampInput($("clipStartMin").value),
      clip_end_sec: parseTimestampInput($("clipEndMin").value),
      watermark_text: $("watermarkInput").value.trim(),
      cta_enabled: $("toggleCta").checked,
      cta_text: $("ctaTextInput").value.trim() || "Follow untuk part selanjutnya!",
      video_title: state.preview ? state.preview.title : null,
      video_channel: state.preview ? state.preview.channel : null,
      video_thumbnail: state.preview ? state.preview.thumbnail : null,
      video_duration: state.preview ? state.preview.duration : null,
    };

    // Pre-check credits on client for instant Top-Up UX (backend also enforces strictly!)
    if (state.user && state.user.role !== "admin") {
      const cost = currentJobCost();
      if (state.user.credits < cost && state.user.free_trials_remaining <= 0) {
        showToast(`Saldo kurang (butuh ${cost} kredit). Silakan Top Up terlebih dahulu.`);
        openTopupModal();
        return;
      }
    }

    setGenerateBtnState(true, "Sedang Memproses...");

    $("progressCard").classList.add("visible");
    $("latestResults").classList.add("hidden");
    $("progressMsg").textContent = "Memulai pipeline pembuatan 3 klip...";
    $("progressPct").textContent = "2%";
    $("progressFill").style.width = "2%";
    $("logBox").textContent = "Mengirim permintaan ke server dspaceklip...";
    updateStagePills("download");
    $("progressCard").scrollIntoView({ behavior: "smooth", block: "nearest" });

    try {
      const resp = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (resp.status === 402) {
        $("progressCard").classList.remove("visible");
        setGenerateBtnState(false, "Buat 3 Klip Sekarang");
        showToast(data.detail || "Kredit tidak cukup. Silakan Top Up.");
        openTopupModal();
        return;
      }
      if (!resp.ok) throw new Error(data.detail || "Gagal memulai proses");

      if (data.user) {
        state.user = data.user;
        updateBillingUI();
      }
      if (data.billing_mode === "free_trial") {
        showToast("Menggunakan 1x jatah gratis (watermark dspaceklip otomatis aktif).");
      } else if (data.billing_mode === "credits") {
        showToast(`-${data.credits_charged} kredit dipotong. Memproses 3 klip tanpa watermark...`);
      }

      state.activeJobId = data.job_id;
      pollJob(data.job_id);
    } catch (err) {
      $("progressMsg").textContent = `Gagal: ${err.message}`;
      setGenerateBtnState(false, "Buat 3 Klip Sekarang");
      showToast(err.message);
    }
  }

  function pollJob(jobId) {
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      try {
        const resp = await fetch(`/api/jobs/${jobId}`);
        if (!resp.ok) return;
        const job = await resp.json();

        $("progressMsg").textContent = job.message || "Memproses...";
        $("progressPct").textContent = `${job.progress || 0}%`;
        $("progressFill").style.width = `${job.progress || 0}%`;
        updateStagePills(job.stage);

        if (job.logs && job.logs.length) {
          const box = $("logBox");
          box.textContent = job.logs.join("\n");
          box.scrollTop = box.scrollHeight;
        }

        if (job.user) {
          state.user = job.user;
          updateBillingUI();
        }

        if (job.status === "done") {
          clearInterval(state.pollTimer);
          setGenerateBtnState(false, "Buat 3 Klip Sekarang");
          showToast("3 klip momen terbaik berhasil dibuat!");
          if (job.result && job.result.shorts) {
            let currentShorts = [...job.result.shorts];
            const gid = job.result.id || jobId;
            const gMeta = job.result;
            const rerenderLatest = (removedIndex) => {
              currentShorts = currentShorts.filter((x) => x.index !== removedIndex);
              renderClipCards($("latestClipsGrid"), currentShorts, gid, rerenderLatest, gMeta, onLatestEdited);
            };
            const onLatestEdited = (updatedClip) => {
              currentShorts = currentShorts.map((x) => (x.index === updatedClip.index ? updatedClip : x));
              renderClipCards($("latestClipsGrid"), currentShorts, gid, rerenderLatest, gMeta, onLatestEdited);
            };
            $("latestResults").classList.remove("hidden");
            renderClipCards($("latestClipsGrid"), currentShorts, gid, rerenderLatest, gMeta, onLatestEdited);
            $("latestResults").scrollIntoView({ behavior: "smooth" });
          }
          refreshClipBadge();
          loadAccount();
        } else if (job.status === "error") {
          clearInterval(state.pollTimer);
          setGenerateBtnState(false, "Buat 3 Klip Sekarang");
          showToast(job.message || job.error || "Terjadi kesalahan saat memproses");
          loadAccount();
        }
      } catch {
        // retry next tick
      }
    }, 1500);
  }

  $("btnGenerate").addEventListener("click", startJob);

  // --- Klip Saya Gallery ---
  async function loadGallery() {
    const container = $("galleryContainer");
    container.innerHTML = `<div class="empty-state">Memuat daftar klip...</div>`;
    try {
      const resp = await fetch("/api/clips");
      const data = await resp.json();
      const groups = data.groups || [];
      updateClipBadgeCount(groups);

      const hasGroups = groups.length > 0;
      $("btnDeleteAll").classList.toggle("hidden", !hasGroups);
      $("storagePill").classList.toggle("hidden", !hasGroups);
      if (hasGroups) {
        $("storagePill").textContent = `Total: ${formatBytes(data.total_size || 0)}`;
      }

      if (!hasGroups) {
        container.innerHTML = `
          <div class="empty-state">
            Belum ada klip yang dibuat. Buka tab <strong>Buat Klip</strong> dan tempel URL YouTube untuk mulai!
          </div>`;
        return;
      }

      container.innerHTML = "";
      groups.forEach((g) => {
        const block = document.createElement("div");
        block.className = "group-block";
        const instrBadge = g.ai_instruction
          ? `<span class="cn-chip" style="cursor:default;">Instruksi AI: ${escapeHtml(g.ai_instruction)}</span>`
          : "";
        const sizeBadge = g.total_size ? ` &middot; ${formatBytes(g.total_size)}` : "";
        block.innerHTML = `
          <div class="group-head">
            <div class="group-meta">
              ${g.video_thumbnail ? `<img class="group-thumb" src="${escapeHtml(g.video_thumbnail)}" alt="" />` : ""}
              <div>
                <div style="font-weight:700;font-size:14px;">${escapeHtml(g.video_title || "Klip YouTube")}</div>
                <div style="font-size:12px;color:var(--text-dim);">
                  ${escapeHtml(g.video_channel || "YouTube")} &middot; ${escapeHtml(g.created_at || "")}
                  &middot; ${(g.shorts || []).length} klip${sizeBadge}
                </div>
              </div>
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              ${instrBadge}
              <button type="button" class="btn-danger-sm" data-del-group="${escapeHtml(g.id)}">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/></svg>
                Hapus Proyek
              </button>
            </div>
          </div>
          <div class="clips-grid"></div>
        `;
        renderClipCards(
          block.querySelector(".clips-grid"),
          g.shorts || [],
          g.id,
          () => loadGallery(),
          g,
          () => loadGallery()
        );
        const delBtn = block.querySelector("[data-del-group]");
        if (delBtn) {
          delBtn.addEventListener("click", () => {
            openDeleteModal({
              title: "Hapus Proyek Klip?",
              desc: `Proyek "${g.video_title || g.id}" beserta ${(g.shorts || []).length} klip (${formatBytes(g.total_size || 0)}) akan dihapus permanen.`,
              showCacheOption: Boolean(g.video_id),
              onConfirm: async (deleteCache) => {
                const url = `/api/clips/${encodeURIComponent(g.id)}?delete_cache=${deleteCache ? 1 : 0}`;
                const resp = await fetch(url, { method: "DELETE" });
                const res = await resp.json();
                if (!resp.ok) throw new Error(res.detail || "Gagal menghapus proyek");
                showToast(`Proyek dihapus (${formatBytes(res.freed_bytes)} dibebaskan)`);
                loadGallery();
              },
            });
          });
        }
        container.appendChild(block);
      });
    } catch {
      container.innerHTML = `<div class="empty-state">Gagal memuat daftar klip.</div>`;
    }
  }

  $("btnDeleteAll").addEventListener("click", () => {
    openDeleteModal({
      title: "Hapus Semua Konten?",
      desc: "Seluruh klip MP4 & subtitle yang sudah jadi di Klip Saya akan dihapus permanen dari disk.",
      showCacheOption: true,
      onConfirm: async (deleteCache) => {
        const resp = await fetch(`/api/clips?delete_cache=${deleteCache ? 1 : 0}`, {
          method: "DELETE",
        });
        const res = await resp.json();
        if (!resp.ok) throw new Error(res.detail || "Gagal menghapus semua klip");
        showToast(`Semua konten dihapus (${formatBytes(res.freed_bytes)} dibebaskan)`);
        loadGallery();
      },
    });
  });

  function updateClipBadgeCount(groups) {
    const count = groups.reduce((acc, g) => acc + (g.shorts ? g.shorts.length : 0), 0);
    $("clipCountBadge").textContent = String(count);
    const mobileBadge = $("mobileClipCountBadge");
    if (mobileBadge) {
      mobileBadge.textContent = String(count);
      mobileBadge.classList.toggle("hidden", count === 0);
    }
  }

  async function refreshClipBadge() {
    try {
      const resp = await fetch("/api/clips");
      const data = await resp.json();
      updateClipBadgeCount(data.groups || []);
    } catch {}
  }

  $("btnRefreshClips").addEventListener("click", loadGallery);

  // --- Account, Top-Up Modal & Logout ---
  function fmtRp(num) {
    return "Rp" + Math.round(Number(num || 0)).toLocaleString("id-ID");
  }

  async function loadAccount() {
    const resp = await fetch("/api/auth/me");
    const data = await resp.json();
    if (!data || !data.authenticated || !data.user) {
      window.location.href = "/login";
      return false;
    }
    state.user = data.user;
    state.transactions = data.transactions || [];
    state.topups = data.topups || [];
    state.qrisOrders = data.qris_orders || [];
    if (data.payment) {
      state.payment = data.payment;
      if (state.payment.midtrans_configured && state.payment.client_key) {
        ensureMidtransSnapLoaded();
      }
    }
    if (data.pricing) {
      state.cost720 = data.pricing.cost_720p || 10;
      state.cost1080 = data.pricing.cost_1080p || 12;
      state.packages = data.pricing.packages || [];
    }

    const isAdmin = state.user.role === "admin";
    $("navAdmin").classList.toggle("hidden", !isAdmin);
    $("mobileNavAdmin").classList.toggle("hidden", !isAdmin);
    $("mobileBottomNav").classList.toggle("has-admin", isAdmin);

    updateBillingUI();
    renderTopupPage();
    if (isAdmin) refreshAdminBadge();
    return true;
  }

  function stopQrisTimers() {
    if (state.qrisPollTimer) {
      clearInterval(state.qrisPollTimer);
      state.qrisPollTimer = null;
    }
    if (state.qrisCountdownTimer) {
      clearInterval(state.qrisCountdownTimer);
      state.qrisCountdownTimer = null;
    }
  }

  function calcPkgInvoice(pkg) {
    const subtotal = Number(pkg?.subtotal_idr ?? pkg?.price_idr ?? 0);
    const taxRate = Number(pkg?.tax_rate ?? 11);
    const tax = pkg?.tax_idr != null ? Number(pkg.tax_idr) : Math.round((subtotal * taxRate) / 100);
    const total = pkg?.total_idr != null ? Number(pkg.total_idr) : subtotal + tax;
    return { subtotal, taxRate, tax, total };
  }

  function showQrisPopupState(which) {
    if ($("qrisPopupLoading")) $("qrisPopupLoading").classList.toggle("hidden", which !== "loading");
    if ($("qrisPopupError")) $("qrisPopupError").classList.toggle("hidden", which !== "error");
    if ($("invoiceView")) $("invoiceView").classList.toggle("hidden", which !== "invoice");
    const showTimer = which === "invoice" && state.activeQrisOrder && state.activeQrisOrder.status === "pending";
    if ($("qrisCountdown")) $("qrisCountdown").classList.toggle("hidden", !showTimer);
  }

  let _snapScriptPromise = null;
  function ensureMidtransSnapLoaded() {
    if (window.snap && typeof window.snap.pay === "function") {
      return Promise.resolve(true);
    }
    const clientKey = state.payment?.client_key || "";
    const scriptUrl = state.payment?.snap_js_url || "";
    if (!clientKey || !scriptUrl) {
      return Promise.resolve(false);
    }
    if (_snapScriptPromise) return _snapScriptPromise;
    _snapScriptPromise = new Promise((resolve) => {
      const existing = document.querySelector("script[data-midtrans-snap]");
      if (existing) existing.remove();
      const s = document.createElement("script");
      s.src = scriptUrl;
      s.setAttribute("data-client-key", clientKey);
      s.setAttribute("data-midtrans-snap", "1");
      s.async = true;
      s.onload = () => resolve(Boolean(window.snap && typeof window.snap.pay === "function"));
      s.onerror = () => resolve(false);
      document.head.appendChild(s);
    });
    return _snapScriptPromise;
  }

  async function launchMidtransDirect(order) {
    if (!order || !order.snap_token) return false;
    const loaded = await ensureMidtransSnapLoaded();
    if (loaded && window.snap && typeof window.snap.pay === "function") {
      try {
        // Hide our modal so ONLY the direct Midtrans payment popup appears (no "Snap Checkout" screen!)
        $("qrisPopupModal").classList.add("hidden");
        window.snap.pay(order.snap_token, {
          onSuccess: () => {
            pollQrisStatus(true);
          },
          onPending: () => {
            renderInvoiceModal(order);
            pollQrisStatus(false);
          },
          onError: () => {
            showToast("Pembayaran belum selesai. Kamu bisa melanjutkan dari invoice ini.");
            renderInvoiceModal(order);
            pollQrisStatus(false);
          },
          onClose: () => {
            // Show invoice modal so user sees their invoice + PPN 11% and can resume or check status
            if (state.activeQrisOrder && state.activeQrisOrder.order_id === order.order_id) {
              renderInvoiceModal(state.activeQrisOrder);
              pollQrisStatus(false);
            }
          },
        });
        return true;
      } catch {}
    }
    return false;
  }

  function openQrisPopupShell() {
    $("qrisPopupModal").classList.remove("hidden");
  }

  function closeQrisPopup() {
    stopQrisTimers();
    state.activeQrisOrder = null;
    $("qrisPopupModal").classList.add("hidden");
  }

  function updateQrisCountdown() {
    const ord = state.activeQrisOrder;
    if (!ord || ord.status !== "pending") return;
    const rem = Math.max(0, Math.floor((ord.expires_at || 0) - Date.now() / 1000));
    const mm = String(Math.floor(rem / 60)).padStart(2, "0");
    const ss = String(rem % 60).padStart(2, "0");
    $("qrisCountdown").textContent = rem > 0 ? `${mm}:${ss}` : "Habis";
    if (rem <= 0) {
      pollQrisStatus(false);
    }
  }

  function printInvoice(order) {
    if (!order) return;
    const invNo = order.invoice_number || `INV-${order.order_id}`;
    const subtotal = Number(order.subtotal_idr || order.amount_idr || 0);
    const tax = Number(order.tax_idr || 0);
    const taxRate = Number(order.tax_rate || 11);
    const total = Number(order.amount_idr || subtotal + tax);
    const isPaid = order.status === "paid";
    const statusLabel = isPaid ? "LUNAS (PAID)" : order.status === "pending" ? "MENUNGGU PEMBAYARAN" : String(order.status || "").toUpperCase();
    const buyer = order.email || state.user?.email || "-";
    const method = order.payment_label || "QRIS";
    const dateStr = order.paid_at || order.created_at || new Date().toISOString().slice(0, 19).replace("T", " ");

    const w = window.open("", "_blank", "width=760,height=860");
    if (!w) {
      showToast("Izinkan popup browser untuk mencetak / menyimpan PDF Invoice.");
      return;
    }
    w.document.write(`<!DOCTYPE html>
<html lang="id"><head><meta charset="UTF-8"><title>${escapeHtml(invNo)} — dspaceklip</title>
<style>
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;background:#f8fafc;margin:0;padding:32px;}
  .box{max-width:640px;margin:0 auto;background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:32px;box-shadow:0 10px 30px rgba(15,23,42,.08);}
  .top{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #e2e8f0;padding-bottom:18px;margin-bottom:20px;}
  .brand{font-size:22px;font-weight:900;color:#0f766e;letter-spacing:-0.02em;}
  .sub{font-size:12px;color:#64748b;margin-top:3px;}
  .badge{padding:5px 12px;border-radius:999px;font-size:11px;font-weight:800;background:${isPaid ? "#dcfce7" : "#fef3c7"};color:${isPaid ? "#166534" : "#92400e"};}
  .meta{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:22px;font-size:13px;}
  .meta span{display:block;font-size:11px;color:#64748b;margin-bottom:2px;}
  table{width:100%;border-collapse:collapse;margin-bottom:18px;font-size:13.5px;}
  th{text-align:left;padding:10px 8px;border-bottom:1px solid #cbd5e1;color:#475569;font-size:12px;}
  td{padding:11px 8px;border-bottom:1px solid #f1f5f9;}
  td.r,th.r{text-align:right;}
  .tot td{border-top:2px solid #0f172a;border-bottom:none;font-size:16px;font-weight:900;color:#0f766e;padding-top:14px;}
  .foot{font-size:12px;color:#64748b;border-top:1px dashed #cbd5e1;padding-top:14px;line-height:1.5;}
  @media print{body{background:#fff;padding:0;}.box{box-shadow:none;border:none;}}
</style></head><body>
  <div class="box">
    <div class="top">
      <div><div class="brand">dspaceklip</div><div class="sub">AI Cinema Video Clipper &bull; Invoice Resmi</div></div>
      <div style="text-align:right;"><div class="badge">${statusLabel}</div><div class="sub" style="margin-top:6px;">${escapeHtml(invNo)}</div></div>
    </div>
    <div class="meta">
      <div><span>Ditagihkan Kepada</span><strong>${escapeHtml(buyer)}</strong></div>
      <div><span>Tanggal Transaksi</span><strong>${escapeHtml(dateStr)}</strong></div>
      <div><span>Metode Pembayaran</span><strong>${escapeHtml(method)}</strong></div>
      <div><span>Order ID</span><strong>${escapeHtml(order.order_id)}</strong></div>
    </div>
    <table>
      <thead><tr><th>Deskripsi Produk</th><th class="r">Jumlah</th></tr></thead>
      <tbody>
        <tr><td>${escapeHtml(order.package_name)} (${Number(order.credits || 0).toLocaleString("id-ID")} Kredit dspaceklip)</td><td class="r">${fmtRp(subtotal)}</td></tr>
        <tr><td>PPN (${taxRate}%)</td><td class="r">${fmtRp(tax)}</td></tr>
        <tr class="tot"><td>Total ${isPaid ? "Dibayar" : "Tagihan"}</td><td class="r">${fmtRp(total)}</td></tr>
      </tbody>
    </table>
    <div class="foot">
      Kredit berlaku selamanya tanpa hangus dan otomatis masuk ke akun ${escapeHtml(buyer)} segera setelah pembayaran terkonfirmasi.<br/>
      Terima kasih telah menggunakan <strong>dspaceklip</strong>.
    </div>
  </div>
  <script>window.onload = () => window.print();</script>
</body></html>`);
    w.document.close();
  }

  function renderInvoiceModal(order) {
    state.activeQrisOrder = order;
    openQrisPopupShell();
    showQrisPopupState("invoice");

    const isPaid = order.status === "paid";
    const isPending = order.status === "pending";
    const isSim = order.provider === "simulation";
    const isQrisDirect = order.checkout_type === "qris" && Boolean(order.qr_image || order.qr_image_url || order.qr_fallback_image);
    const isVaDirect = order.checkout_type === "va" && Boolean(order.va_number);
    const isSnap = order.checkout_type === "snap" && Boolean(order.snap_token || order.snap_redirect_url);

    const invNo = order.invoice_number || `INV-${order.order_id}`;
    const subtotal = Number(order.subtotal_idr || order.amount_idr || 0);
    const tax = Number(order.tax_idr || 0);
    const total = Number(order.amount_idr || subtotal + tax);

    $("qrisPopupBadge").textContent = isPaid
      ? "INVOICE LUNAS • KREDIT MASUK"
      : isSim
        ? "INVOICE SIMULASI LOKAL"
        : `INVOICE • ${(order.payment_label || "PEMBAYARAN").toUpperCase()}`;
    $("qrisPopupTitle").textContent = isPaid
      ? `Pembayaran Berhasil — ${order.package_name}`
      : `Invoice Pembayaran — ${order.package_name}`;

    // Paid celebration banner
    $("invPaidBanner").classList.toggle("hidden", !isPaid);
    if (isPaid) {
      $("invPaidTitle").textContent = `Pembayaran Lunas! +${Number(order.credits || 0).toLocaleString("id-ID")} Kredit Masuk`;
      $("invPaidSub").textContent = `Saldo ${order.package_name} otomatis masuk ke ${order.email || state.user?.email || "akun kamu"}. Watermark dspaceklip kini nonaktif.`;
    }

    // Direct QRIS section (only when pending + direct QRIS)
    $("invQrisBox").classList.toggle("hidden", !(isPending && isQrisDirect));
    if (isPending && isQrisDirect) {
      const qrSrc = order.qr_image || order.qr_image_url || order.qr_fallback_image || "";
      const img = $("qrisQrImage");
      img.onerror = () => {
        if (order.qr_fallback_image && img.src !== order.qr_fallback_image) {
          img.src = order.qr_fallback_image;
        }
      };
      img.src = qrSrc;
      const dlBtn = $("btnDownloadQris");
      if (dlBtn) {
        dlBtn.href = order.qr_fallback_image || qrSrc || "#";
        dlBtn.download = `qris-${order.order_id}.png`;
        dlBtn.classList.toggle("hidden", !qrSrc);
      }
      const deepBtn = $("btnOpenDeeplink");
      if (deepBtn) {
        deepBtn.href = order.deeplink_url || "#";
        deepBtn.classList.toggle("hidden", !order.deeplink_url);
      }
    }

    // Direct VA section (only when pending + direct VA)
    $("invVaBox").classList.toggle("hidden", !(isPending && isVaDirect));
    if (isPending && isVaDirect) {
      $("invVaBankBadge").textContent = `${order.va_bank || "BANK"} VIRTUAL ACCOUNT`;
      $("invVaNumber").textContent = order.va_number;
      const hasBiller = Boolean(order.biller_code);
      $("invBillerRow").classList.toggle("hidden", !hasBiller);
      if (hasBiller) $("invBillerCode").textContent = order.biller_code;
    }

    // Populate Official Invoice Sheet (Subtotal + PPN 11% = Total)
    $("invNumber").textContent = invNo;
    $("invBuyerEmail").textContent = order.email || state.user?.email || "-";
    $("invPayMethod").textContent = order.payment_label || "QRIS";
    $("invDate").textContent = order.paid_at || order.created_at || "-";
    $("invOrderId").textContent = order.order_id;
    $("invItemName").textContent = `${order.package_name} (${Number(order.credits || 0).toLocaleString("id-ID")} Kredit)`;
    $("invSubtotalText").textContent = fmtRp(subtotal);
    $("invTaxText").textContent = fmtRp(tax);
    $("invTotalText").textContent = fmtRp(total);

    const pill = $("invStatusPill");
    pill.className = `inv-status-pill ${isPaid ? "paid" : isPending ? "pending" : "failed"}`;
    pill.textContent = isPaid
      ? "✓ LUNAS"
      : isPending
        ? "MENUNGGU BAYAR"
        : order.status === "expired"
          ? "KEDALUWARSA"
          : order.status === "cancelled"
            ? "DIBATALKAN"
            : "GAGAL";

    // Status bar
    const statusBar = $("invStatusBar");
    statusBar.classList.toggle("hidden", isPaid);
    statusBar.classList.toggle("expired", !isPending);
    if (isPending) {
      $("invStatusBarText").textContent = isSim
        ? "Mode Simulasi lokal aktif. Klik tombol kuning di bawah untuk tes pembayaran masuk otomatis."
        : "Menunggu pembayaran... Sistem mengecek otomatis tiap 3 detik dan langsung menambahkan kredit saat lunas.";
    } else if (!isPaid) {
      $("invStatusBarText").textContent = `Invoice ini berstatus ${pill.textContent.toLowerCase()}. Tutup lalu klik Beli lagi untuk membuat transaksi baru.`;
    }

    // Buttons
    const payNowBtn = $("btnPayNowSnap");
    if (payNowBtn) {
      payNowBtn.classList.toggle("hidden", !(isPending && isSnap));
      payNowBtn.textContent = `Bayar ${fmtRp(total)} lewat ${order.payment_label || "Midtrans"}`;
    }
    const payLink = $("btnOpenPayLink");
    if (payLink) {
      payLink.href = order.snap_redirect_url || "#";
      payLink.classList.toggle("hidden", !(isPending && isSnap && order.snap_redirect_url));
    }

    const simBtn = $("btnSimulateQris");
    simBtn.classList.toggle("hidden", !(isPending && isSim));
    simBtn.disabled = false;
    simBtn.textContent = "⚡ Simulasikan Sudah Bayar (Test Otomatis)";

    $("btnCheckQris").classList.toggle("hidden", !isPending);
    $("btnSuccessStartClip").classList.toggle("hidden", !isPaid);
    $("btnCancelQrisOrder").classList.toggle("hidden", !isPending);

    updateQrisCountdown();
  }

  async function handleQrisPaid(order, freshUser) {
    stopQrisTimers();
    if (freshUser) {
      state.user = freshUser;
      updateBillingUI();
    }
    renderInvoiceModal(order);
    showToast(`Pembayaran lunas! +${order.credits} kredit otomatis masuk ke saldo kamu.`);
    await loadAccount();
  }

  async function pollQrisStatus(isManual = false) {
    const ord = state.activeQrisOrder;
    if (!ord || !ord.order_id) return;
    const btn = $("btnCheckQris");
    if (isManual && btn) {
      btn.disabled = true;
      btn.textContent = "Mengecek...";
    }
    try {
      const r = await fetch(`/api/payments/qris/${encodeURIComponent(ord.order_id)}/status`);
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || "Gagal memeriksa status pembayaran");
      const updated = res.order;
      state.activeQrisOrder = updated;
      if (updated.status === "paid") {
        await handleQrisPaid(updated, res.user);
        return;
      }
      if (!$("qrisPopupModal").classList.contains("hidden")) {
        renderInvoiceModal(updated);
      }
      if (updated.status !== "pending") {
        stopQrisTimers();
        renderInvoiceModal(updated);
        await loadAccount();
      } else if (isManual) {
        showToast("Pembayaran belum diterima. Pastikan transfer / scan sudah selesai.");
      }
    } catch (err) {
      if (isManual) showToast(err.message);
    } finally {
      if (isManual && btn) {
        btn.disabled = false;
        btn.textContent = "Cek Status";
      }
    }
  }

  async function startQrisPayment(packageId, paymentMethod = "qris") {
    const pkg = (state.packages || []).find((p) => p.id === packageId) || (state.packages || [])[0];
    if (!pkg) return;
    state.selectedPackageId = pkg.id;
    state.selectedPaymentMethod = paymentMethod || "qris";
    const inv = calcPkgInvoice(pkg);

    stopQrisTimers();
    openQrisPopupShell();
    $("qrisPopupBadge").textContent = "MEMPROSES PEMBAYARAN";
    $("qrisPopupTitle").textContent = `Menyiapkan ${state.selectedPaymentLabel || "Pembayaran"}...`;
    $("qrisLoadingTitle").textContent = `Menyiapkan pembayaran ${state.selectedPaymentLabel || ""} & invoice...`;
    $("qrisLoadingSub").textContent = `${pkg.name} · Total ${fmtRp(inv.total)} (termasuk PPN 11%)`;
    showQrisPopupState("loading");

    const buyBtn = $("btnBuySelectedPkg");
    if (buyBtn) buyBtn.disabled = true;

    try {
      const r = await fetch("/api/payments/qris/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          package_id: pkg.id,
          payment_method: state.selectedPaymentMethod,
        }),
      });
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || "Gagal membuat transaksi pembayaran");

      const order = res.order;
      state.activeQrisOrder = order;
      state.qrisCountdownTimer = setInterval(updateQrisCountdown, 1000);
      state.qrisPollTimer = setInterval(() => pollQrisStatus(false), 3000);

      // If Midtrans Snap token returned, launch Midtrans directly WITHOUT showing a "Snap Checkout" screen!
      if (order.checkout_type === "snap" && order.snap_token) {
        const opened = await launchMidtransDirect(order);
        if (!opened) {
          renderInvoiceModal(order);
        }
      } else {
        // Direct QRIS or Direct Virtual Account -> show unified Invoice + Payment directly!
        renderInvoiceModal(order);
      }
      await loadAccount();
    } catch (err) {
      $("qrisPopupTitle").textContent = "Gagal Memproses Pembayaran";
      $("qrisErrorText").textContent = err.message || "Terjadi kesalahan saat membuat transaksi pembayaran.";
      showQrisPopupState("error");
    } finally {
      if (buyBtn) buyBtn.disabled = false;
    }
  }

  async function openOrderInvoice(orderId, autoLaunchPayment = false) {
    stopQrisTimers();
    openQrisPopupShell();
    $("qrisPopupBadge").textContent = "MEMUAT INVOICE";
    $("qrisPopupTitle").textContent = "Memuat Invoice Pembayaran...";
    $("qrisLoadingTitle").textContent = "Mengambil detail invoice...";
    $("qrisLoadingSub").textContent = orderId;
    showQrisPopupState("loading");
    try {
      const r = await fetch(`/api/payments/qris/${encodeURIComponent(orderId)}/status`);
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || "Gagal membuka invoice");
      const order = res.order;
      state.activeQrisOrder = order;
      if (order.status === "paid") {
        await handleQrisPaid(order, res.user);
        return;
      }
      if (order.status === "pending") {
        state.qrisCountdownTimer = setInterval(updateQrisCountdown, 1000);
        state.qrisPollTimer = setInterval(() => pollQrisStatus(false), 3000);
        if (autoLaunchPayment && order.checkout_type === "snap" && order.snap_token) {
          const opened = await launchMidtransDirect(order);
          if (opened) return;
        }
      }
      renderInvoiceModal(order);
    } catch (err) {
      $("qrisPopupTitle").textContent = "Gagal Memuat Invoice";
      $("qrisErrorText").textContent = err.message;
      showQrisPopupState("error");
    }
  }

  function renderSelectedPackageDetail() {
    const pkgs = state.packages || [];
    if (!pkgs.length) return;
    let idx = pkgs.findIndex((p) => p.id === state.selectedPackageId);
    if (idx < 0) {
      idx = pkgs.findIndex((p) => p.popular);
      if (idx < 0) idx = 0;
      state.selectedPackageId = pkgs[idx].id;
    }
    const pkg = pkgs[idx];
    const shortName = pkg.short_name || pkg.name.replace(/^Paket\s+/i, "");

    // Sync active state on cards
    document.querySelectorAll("#topupPkgGrid .tp-pkg-card").forEach((el) => {
      el.classList.toggle("selected", el.dataset.pkgId === pkg.id);
    });

    $("selPkgHeadline").textContent = `${shortName}, ${pkg.credits.toLocaleString("id-ID")} kredit = ${pkg.videos} video, hingga ${pkg.clips} klip`;
    $("selPkgRate").textContent = `${fmtRp(pkg.per_clip_idr)}/klip · Tanpa watermark dspaceklip`;
    $("selPkgSubCheck").textContent = `3 klip momen terbaik per video · Fokus kamera pembicara aktif`;

    // Smart upsell row to next tier
    const upsellBtn = $("selPkgUpsell");
    const nextPkg = pkgs[idx + 1] || null;
    if (nextPkg) {
      const nextName = nextPkg.short_name || nextPkg.name.replace(/^Paket\s+/i, "");
      const diff = Math.max(0, nextPkg.price_idr - pkg.price_idr);
      upsellBtn.classList.remove("is-max");
      upsellBtn.dataset.upsellPkg = nextPkg.id;
      $("upsellTitle").textContent = `Tambah ${fmtRp(diff)} jadi ${nextName}`;
      $("upsellSub").textContent = `hingga ${nextPkg.clips} klip (${nextPkg.credits.toLocaleString("id-ID")} kredit), hanya ${fmtRp(nextPkg.per_clip_idr)}/klip`;
      upsellBtn.querySelector(".tp-chevron").classList.remove("hidden");
    } else {
      upsellBtn.classList.add("is-max");
      upsellBtn.dataset.upsellPkg = "";
      $("upsellTitle").textContent = `✓ Paket ${shortName} adalah pilihan paling hemat per klip!`;
      $("upsellSub").textContent = `Hemat ${pkg.discount_pct || 42}% · cuma ${fmtRp(pkg.per_clip_idr)} per klip siap upload`;
      upsellBtn.querySelector(".tp-chevron").classList.add("hidden");
    }

    const buyBtn = $("btnBuySelectedPkg");
    if (buyBtn) {
      buyBtn.textContent = `Beli ${shortName} · ${fmtRp(pkg.price_idr)}`;
    }
  }

  function renderTopupPage() {
    const u = state.user;
    if (!u) return;

    if ($("topupPageBalance")) {
      $("topupPageBalance").textContent = u.role === "admin" ? "Unlimited (Admin)" : `${u.credits.toLocaleString("id-ID")} kredit`;
    }
    const trialPill = $("topupPageTrialPill");
    if (trialPill) {
      const showTrial = u.role !== "admin" && u.free_trials_remaining > 0;
      trialPill.classList.toggle("hidden", !showTrial);
      if (showTrial) trialPill.textContent = `${u.free_trials_remaining}x Gratis Tersisa (Watermark)`;
    }

    // Payment gateway mode banner
    const mode = state.payment?.mode || "simulation";
    const banner = $("qrisModeBanner");
    const modeText = $("qrisModeText");
    const guideBtn = $("btnToggleMidtransGuide");
    if (banner && modeText) {
      banner.classList.toggle("sim", mode === "simulation");
      if (mode === "midtrans_prod") {
        modeText.textContent = "🟢 Pembayaran Otomatis Aktif (QRIS, Virtual Account & E-Wallet) — harga paket + PPN 11% pada invoice";
        if (guideBtn) guideBtn.classList.add("hidden");
      } else if (mode === "midtrans_sandbox") {
        modeText.textContent = "🟡 Mode Uji Midtrans Sandbox Aktif — pembayaran otomatis + PPN 11% pada invoice";
        if (guideBtn) guideBtn.classList.add("hidden");
      } else {
        modeText.textContent = "🧪 Mode Simulasi Lokal — uji pembayaran + invoice PPN 11% otomatis";
        if (guideBtn) guideBtn.classList.remove("hidden");
      }
    }

    // Pending unpaid order reminder banner (top of Top Up page)
    const pendingBanner = $("tpPendingBanner");
    if (pendingBanner) {
      const nowSec = Date.now() / 1000;
      const latestPending = (state.qrisOrders || []).find(
        (q) => q.status === "pending" && Number(q.expires_at || 0) > nowSec
      );
      if (latestPending) {
        const expDate = new Date(Number(latestPending.expires_at) * 1000);
        const hh = String(expDate.getHours()).padStart(2, "0");
        const mm = String(expDate.getMinutes()).padStart(2, "0");
        $("tpPendingTitle").textContent = `Pembayaran ${latestPending.package_name} ${fmtRp(latestPending.amount_idr)} belum selesai`;
        $("tpPendingSub").textContent = `${latestPending.credits.toLocaleString("id-ID")} kredit masuk setelah dibayar. Link berlaku sampai pukul ${hh}:${mm}.`;
        $("btnResumePendingPay").dataset.orderId = latestPending.order_id;
        pendingBanner.classList.remove("hidden");
      } else {
        pendingBanner.classList.add("hidden");
      }
    }

    // Render 4 Selectable Package Cards
    const pkgGrid = $("topupPkgGrid");
    if (pkgGrid) {
      pkgGrid.innerHTML = "";
      (state.packages || []).forEach((pkg) => {
        const shortName = pkg.short_name || pkg.name.replace(/^Paket\s+/i, "");
        const card = document.createElement("button");
        card.type = "button";
        card.className = `tp-pkg-card${pkg.id === state.selectedPackageId ? " selected" : ""}`;
        card.dataset.pkgId = pkg.id;
        const ribbonHtml = pkg.best_value
          ? `<span class="tp-pkg-ribbon">&#9889; Termurah per klip</span>`
          : "";
        const discHtml =
          pkg.discount_pct && pkg.discount_pct > 0
            ? `<span class="tp-disc-pill">-${pkg.discount_pct}%</span><span class="tp-strike">${fmtRp(pkg.original_price_idr)}</span>`
            : `<span class="tp-pkg-credits-note">${pkg.credits} kredit · ${pkg.videos} video</span>`;
        card.innerHTML = `
          ${ribbonHtml}
          <span class="tp-pkg-name">${escapeHtml(shortName)}</span>
          <span class="tp-pkg-clips">hingga <strong>${pkg.clips} klip</strong></span>
          <span class="tp-pkg-price">${fmtRp(pkg.price_idr)}</span>
          <div class="tp-pkg-disc-row">${discHtml}</div>
        `;
        card.addEventListener("click", () => {
          state.selectedPackageId = pkg.id;
          renderSelectedPackageDetail();
        });
        pkgGrid.appendChild(card);
      });
      renderSelectedPackageDetail();
    }

    // History list
    const txBox = $("userTxList");
    const rowsHtml = [];
    const qrisCount = (state.qrisOrders || []).length;
    const txCount = (state.transactions || []).length;
    if ($("historySummarySub")) {
      $("historySummarySub").textContent =
        qrisCount + txCount > 0
          ? `${qrisCount} invoice QRIS · ${txCount} aktivitas kredit`
          : "Pemakaian kredit dan invoice QRIS";
    }

    (state.qrisOrders || []).slice(0, 8).forEach((q) => {
      const isPending = q.status === "pending" && q.expires_at > Date.now() / 1000;
      let statusEl = `<span class="cn-tx-neg">${escapeHtml(q.status)}</span>`;
      if (q.status === "paid") {
        statusEl = `<span class="cn-tx-pos">&#10003; Lunas (+${q.credits} cr)</span>`;
      } else if (isPending) {
        statusEl = `<button type="button" class="cn-tx-reopen" data-reopen-pay="${escapeHtml(q.order_id)}">Bayar</button>`;
      } else if (q.status === "expired" || q.status === "pending") {
        statusEl = `<span class="cn-tx-neg">Kedaluwarsa</span>`;
      } else if (q.status === "cancelled") {
        statusEl = `<span class="cn-tx-neg">Dibatalkan</span>`;
      }
      const methodLabel = q.payment_label || "QRIS";
      const invLabel = q.invoice_number || `INV-${q.order_id}`;
      rowsHtml.push(`
        <div class="cn-tx-row">
          <div>
            <div style="font-weight:600;color:#e2e8f0;">${escapeHtml(q.package_name)} &middot; ${escapeHtml(methodLabel)} (${fmtRp(q.amount_idr)})</div>
            <div style="font-size:11px;color:var(--text-dim);">${escapeHtml(invLabel)} &middot; ${escapeHtml(q.created_at || "")}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
            ${statusEl}
            <button type="button" class="cn-tx-reopen" style="background:rgba(255,255,255,0.06);border-color:var(--hairline-strong);color:#cbd5e1;" data-view-invoice="${escapeHtml(q.order_id)}">Invoice</button>
          </div>
        </div>
      `);
    });
    (state.topups || []).slice(0, 3).forEach((t) => {
      const stMap = {
        pending: `<span class="cn-tx-pend">Menunggu Admin</span>`,
        approved: `<span class="cn-tx-pos">+${t.credits} cr (Disetujui)</span>`,
        rejected: `<span class="cn-tx-neg">Ditolak</span>`,
      };
      rowsHtml.push(`
        <div class="cn-tx-row">
          <div>
            <div style="font-weight:600;color:#e2e8f0;">Top Up Manual ${escapeHtml(t.package_name)} (${fmtRp(t.price_idr)})</div>
            <div style="font-size:11px;color:var(--text-dim);">${escapeHtml(t.created_at || "")}${t.note ? ` · ${escapeHtml(t.note)}` : ""}</div>
          </div>
          ${stMap[t.status] || escapeHtml(t.status)}
        </div>
      `);
    });
    (state.transactions || []).slice(0, 10).forEach((tx) => {
      let badge = `<span class="cn-tx-pos">0</span>`;
      if (tx.delta_credits > 0) badge = `<span class="cn-tx-pos">+${tx.delta_credits} cr</span>`;
      else if (tx.delta_credits < 0) badge = `<span class="cn-tx-neg">${tx.delta_credits} cr</span>`;
      else if (tx.delta_trial < 0) badge = `<span class="cn-tx-pend">1x Gratis</span>`;
      else if (tx.delta_trial > 0) badge = `<span class="cn-tx-pos">+1x Gratis</span>`;
      rowsHtml.push(`
        <div class="cn-tx-row">
          <div>
            <div style="color:#cbd5e1;">${escapeHtml(tx.reason)}</div>
            <div style="font-size:11px;color:var(--text-dim);">${escapeHtml(tx.created_at || "")}</div>
          </div>
          ${badge}
        </div>
      `);
    });
    if (txBox) {
      txBox.innerHTML = rowsHtml.length
        ? rowsHtml.join("")
        : `<div style="font-size:12px;color:var(--text-dim);padding:8px;">Belum ada riwayat transaksi kredit atau pembayaran QRIS.</div>`;

      txBox.querySelectorAll("[data-reopen-pay]").forEach((btn) => {
        btn.addEventListener("click", () => openOrderInvoice(btn.dataset.reopenPay, true));
      });
      txBox.querySelectorAll("[data-view-invoice]").forEach((btn) => {
        btn.addEventListener("click", () => openOrderInvoice(btn.dataset.viewInvoice, false));
      });
    }
  }

  function getSelectedPackage() {
    const pkgs = state.packages || [];
    return pkgs.find((p) => p.id === state.selectedPackageId) || pkgs.find((p) => p.popular) || pkgs[0] || null;
  }

  function selectPaymentMethod(method, label) {
    state.selectedPaymentMethod = method || "qris";
    state.selectedPaymentLabel = label || "QRIS";

    // Highlight QRIS row or sub-chip
    const qrisBtn = $("pmOptQris");
    if (qrisBtn) qrisBtn.classList.toggle("selected", state.selectedPaymentMethod === "qris" && state.selectedPaymentLabel === "QRIS");

    document.querySelectorAll("#payMethodModal .pm-sub-chip").forEach((chip) => {
      const match =
        chip.dataset.payMethod === state.selectedPaymentMethod &&
        (chip.dataset.payLabel || chip.textContent) === state.selectedPaymentLabel;
      chip.classList.toggle("selected", match);
    });

    const isVa = ["bca_va", "mandiri_va", "bri_va", "bni_va", "permata_va"].includes(state.selectedPaymentMethod);
    const isWallet = ["gopay", "shopeepay"].includes(state.selectedPaymentMethod) || state.selectedPaymentLabel.includes("DANA");
    if ($("pmToggleVa")) $("pmToggleVa").classList.toggle("selected", isVa);
    if ($("pmToggleWallet")) $("pmToggleWallet").classList.toggle("selected", isWallet);

    const pkg = getSelectedPackage();
    if (pkg && $("btnConfirmPayMethod")) {
      const inv = calcPkgInvoice(pkg);
      $("btnConfirmPayMethod").textContent = `Bayar ${fmtRp(inv.total)} lewat ${state.selectedPaymentLabel}`;
    }
  }

  function openPayMethodModal(packageId = "") {
    if (packageId && (state.packages || []).some((p) => p.id === packageId)) {
      state.selectedPackageId = packageId;
      renderSelectedPackageDetail();
    }
    const pkg = getSelectedPackage();
    if (!pkg) return;
    const inv = calcPkgInvoice(pkg);

    $("pmTitle").textContent = `Beli ${pkg.name}`;
    $("pmPrice").textContent = fmtRp(inv.total);
    $("pmSub").textContent = `${pkg.credits.toLocaleString("id-ID")} kredit = ${pkg.videos} video. Masuk ke saldo kamu begitu dibayar.`;
    if ($("pmSubtotal")) $("pmSubtotal").textContent = fmtRp(inv.subtotal);
    if ($("pmTax")) $("pmTax").textContent = fmtRp(inv.tax);
    if ($("pmTotal")) $("pmTotal").textContent = fmtRp(inv.total);

    // Reset accordions & default to QRIS (Recommended)
    if ($("pmToggleVa")) $("pmToggleVa").setAttribute("aria-expanded", "false");
    if ($("pmSubVa")) $("pmSubVa").classList.add("hidden");
    if ($("pmToggleWallet")) $("pmToggleWallet").setAttribute("aria-expanded", "false");
    if ($("pmSubWallet")) $("pmSubWallet").classList.add("hidden");
    selectPaymentMethod("qris", "QRIS");

    $("payMethodModal").classList.remove("hidden");
  }

  function closePayMethodModal() {
    $("payMethodModal").classList.add("hidden");
  }

  function openTopupModal(autoPackageId = "") {
    const legacyMap = { lite: "orbit", creator: "nova", pro: "nebula", agency: "supernova" };
    const mappedId = legacyMap[autoPackageId] || autoPackageId;
    if (mappedId && (state.packages || []).some((p) => p.id === mappedId)) {
      state.selectedPackageId = mappedId;
    }
    switchTab("topup");
    if (mappedId && (state.packages || []).some((p) => p.id === mappedId)) {
      openPayMethodModal(mappedId);
    }
  }

  $("btnOpenTopup").addEventListener("click", () => switchTab("topup"));
  $("btnHeaderTopup").addEventListener("click", () => switchTab("topup"));
  if ($("btnTopupBackCreate")) {
    $("btnTopupBackCreate").addEventListener("click", () => switchTab("create"));
  }
  if ($("btnResumePendingPay")) {
    $("btnResumePendingPay").addEventListener("click", (e) => {
      const oid = e.currentTarget.dataset.orderId;
      if (oid) openOrderInvoice(oid, true);
    });
  }
  if ($("selPkgUpsell")) {
    $("selPkgUpsell").addEventListener("click", () => {
      const targetId = $("selPkgUpsell").dataset.upsellPkg;
      if (targetId) {
        state.selectedPackageId = targetId;
        renderSelectedPackageDetail();
      }
    });
  }
  if ($("btnToggleAllFeatures")) {
    $("btnToggleAllFeatures").addEventListener("click", () => {
      const btn = $("btnToggleAllFeatures");
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      $("selPkgAllFeatures").classList.toggle("hidden", !open);
    });
  }
  if ($("btnToggleHistory")) {
    $("btnToggleHistory").addEventListener("click", () => {
      const btn = $("btnToggleHistory");
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      $("historyBodyWrap").classList.toggle("hidden", !open);
    });
  }
  if ($("btnBuySelectedPkg")) {
    $("btnBuySelectedPkg").addEventListener("click", () => {
      openPayMethodModal(state.selectedPackageId);
    });
  }

  // Step 1: Payment Method Picker Modal Controls
  if ($("btnClosePayMethod")) {
    $("btnClosePayMethod").addEventListener("click", closePayMethodModal);
  }
  if ($("payMethodModal")) {
    $("payMethodModal").addEventListener("click", (e) => {
      if (e.target === $("payMethodModal")) closePayMethodModal();
    });
  }
  if ($("pmOptQris")) {
    $("pmOptQris").addEventListener("click", () => {
      if ($("pmToggleVa")) $("pmToggleVa").setAttribute("aria-expanded", "false");
      if ($("pmSubVa")) $("pmSubVa").classList.add("hidden");
      if ($("pmToggleWallet")) $("pmToggleWallet").setAttribute("aria-expanded", "false");
      if ($("pmSubWallet")) $("pmSubWallet").classList.add("hidden");
      selectPaymentMethod("qris", "QRIS");
    });
  }
  if ($("pmToggleVa")) {
    $("pmToggleVa").addEventListener("click", () => {
      const btn = $("pmToggleVa");
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      $("pmSubVa").classList.toggle("hidden", !open);
      if (open && $("pmToggleWallet")) {
        $("pmToggleWallet").setAttribute("aria-expanded", "false");
        $("pmSubWallet").classList.add("hidden");
      }
    });
  }
  if ($("pmToggleWallet")) {
    $("pmToggleWallet").addEventListener("click", () => {
      const btn = $("pmToggleWallet");
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      $("pmSubWallet").classList.toggle("hidden", !open);
      if (open && $("pmToggleVa")) {
        $("pmToggleVa").setAttribute("aria-expanded", "false");
        $("pmSubVa").classList.add("hidden");
      }
    });
  }
  document.querySelectorAll("#payMethodModal .pm-sub-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      selectPaymentMethod(chip.dataset.payMethod, chip.dataset.payLabel || chip.textContent.trim());
    });
  });
  if ($("btnConfirmPayMethod")) {
    $("btnConfirmPayMethod").addEventListener("click", () => {
      closePayMethodModal();
      startQrisPayment(state.selectedPackageId, state.selectedPaymentMethod);
    });
  }
  if ($("btnPayOtherMethods")) {
    $("btnPayOtherMethods").addEventListener("click", () => {
      closePayMethodModal();
      startQrisPayment(state.selectedPackageId, "all");
    });
  }

  // Step 2: Dedicated QRIS / Midtrans Snap Popup Modal Controls
  $("btnCloseQrisPopup").addEventListener("click", closeQrisPopup);
  $("qrisPopupModal").addEventListener("click", (e) => {
    if (e.target === $("qrisPopupModal")) closeQrisPopup();
  });
  if ($("btnRetryQris")) {
    $("btnRetryQris").addEventListener("click", () => startQrisPayment(state.selectedPackageId, state.selectedPaymentMethod));
  }
  if ($("btnDismissQrisError")) {
    $("btnDismissQrisError").addEventListener("click", closeQrisPopup);
  }
  if ($("btnToggleMidtransGuide")) {
    $("btnToggleMidtransGuide").addEventListener("click", () => {
      $("midtransSetupGuide").classList.toggle("hidden");
    });
  }
  if ($("btnCheckQris")) {
    $("btnCheckQris").addEventListener("click", () => pollQrisStatus(true));
  }
  if ($("btnPrintInvoice")) {
    $("btnPrintInvoice").addEventListener("click", () => {
      if (state.activeQrisOrder) printInvoice(state.activeQrisOrder);
    });
  }
  if ($("btnCopyVa")) {
    $("btnCopyVa").addEventListener("click", () => {
      const va = $("invVaNumber")?.textContent?.trim();
      if (va && va !== "-") copyText(va, "Nomor Virtual Account disalin!");
    });
  }
  if ($("btnPayNowSnap")) {
    $("btnPayNowSnap").addEventListener("click", () => {
      if (state.activeQrisOrder) launchMidtransDirect(state.activeQrisOrder);
    });
  }
  if ($("btnSimulateQris")) {
    $("btnSimulateQris").addEventListener("click", async () => {
      const ord = state.activeQrisOrder;
      if (!ord) return;
      const btn = $("btnSimulateQris");
      btn.disabled = true;
      btn.textContent = "Memproses pembayaran...";
      try {
        const r = await fetch(`/api/payments/qris/${encodeURIComponent(ord.order_id)}/simulate-pay`, {
          method: "POST",
        });
        const res = await r.json();
        if (!r.ok) throw new Error(res.detail || "Gagal simulasi pembayaran");
        await handleQrisPaid(res.order, res.user);
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
        btn.textContent = "⚡ Simulasikan Sudah Bayar (Test Otomatis)";
      }
    });
  }
  if ($("btnCancelQrisOrder")) {
    $("btnCancelQrisOrder").addEventListener("click", async () => {
      const ord = state.activeQrisOrder;
      if (ord && ord.status === "pending") {
        try {
          await fetch(`/api/payments/qris/${encodeURIComponent(ord.order_id)}/cancel`, { method: "POST" });
          showToast("Transaksi dibatalkan.");
        } catch {}
      }
      closeQrisPopup();
      loadAccount();
    });
  }
  if ($("btnSuccessStartClip")) {
    $("btnSuccessStartClip").addEventListener("click", () => {
      closeQrisPopup();
      switchTab("create");
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if ($("editClipModal") && !$("editClipModal").classList.contains("hidden")) {
        closeEditClipModal();
      } else if ($("payMethodModal") && !$("payMethodModal").classList.contains("hidden")) {
        closePayMethodModal();
      } else if (!$("qrisPopupModal").classList.contains("hidden")) {
        closeQrisPopup();
      }
    }
  });

  $("btnLogout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/";
  });

  // --- Admin Panel (Role: admin) ---
  async function refreshAdminBadge() {
    if (!state.user || state.user.role !== "admin") return;
    try {
      const resp = await fetch("/api/admin/overview");
      if (!resp.ok) return;
      const data = await resp.json();
      const pending = (data.topups || []).filter((t) => t.status === "pending").length;
      $("adminPendingBadge").textContent = String(pending);
      $("adminPendingBadge").classList.toggle("hidden", pending === 0);
      $("mobileAdminPendingBadge").textContent = String(pending);
      $("mobileAdminPendingBadge").classList.toggle("hidden", pending === 0);
    } catch {}
  }

  async function loadAdminPanel() {
    if (!state.user || state.user.role !== "admin") return;
    if ($("adminQrisList")) $("adminQrisList").innerHTML = `<div class="cn-muted-note">Memuat transaksi QRIS...</div>`;
    $("adminUsersList").innerHTML = `<div class="cn-muted-note">Memuat daftar user...</div>`;
    try {
      const resp = await fetch("/api/admin/overview");
      if (!resp.ok) throw new Error("Akses admin ditolak");
      const data = await resp.json();
      const users = data.users || [];
      const topups = data.topups || [];
      const qrisOrders = data.qris_orders || [];
      const normalUsers = users.filter((u) => u.role === "user");
      const pendingTopups = topups.filter((t) => t.status === "pending").length;
      const pendingQris = qrisOrders.filter((q) => q.status === "pending").length;
      const totalCredits = normalUsers.reduce((acc, u) => acc + (u.credits || 0), 0);

      $("kpiUsers").textContent = String(normalUsers.length);
      $("kpiPending").textContent = String(pendingTopups + pendingQris);
      $("kpiCredits").textContent = `${totalCredits.toLocaleString("id-ID")} cr`;
      $("adminPendingBadge").textContent = String(pendingTopups);
      $("adminPendingBadge").classList.toggle("hidden", pendingTopups === 0);
      $("mobileAdminPendingBadge").textContent = String(pendingTopups);
      $("mobileAdminPendingBadge").classList.toggle("hidden", pendingTopups === 0);

      if ($("adminPaymentModeBadge")) {
        const pm = data.payment_mode || "simulation";
        $("adminPaymentModeBadge").textContent =
          pm === "midtrans_prod" ? "MIDTRANS LIVE" : pm === "midtrans_sandbox" ? "MIDTRANS SANDBOX" : "SIMULASI LOKAL";
      }

      // Render Automatic QRIS Orders
      const qrisEl = $("adminQrisList");
      if (qrisEl) {
        if (!qrisOrders.length) {
          qrisEl.innerHTML = `<div class="cn-muted-note">Belum ada transaksi QRIS dari user.</div>`;
        } else {
          qrisEl.innerHTML = "";
          qrisOrders.forEach((q) => {
            const row = document.createElement("div");
            row.className = "cn-admin-row";
            const stMap = {
              paid: `<span class="cn-tx-pos">&#10003; Lunas Otomatis (+${q.credits} cr)</span>`,
              pending: `<span class="cn-tx-pend">Menunggu Scan QRIS</span>`,
              expired: `<span class="cn-tx-neg">Kedaluwarsa</span>`,
              cancelled: `<span class="cn-tx-neg">Dibatalkan</span>`,
              failed: `<span class="cn-tx-neg">Gagal</span>`,
            };
            const provBadge =
              q.provider === "simulation"
                ? `<span class="cn-provider-badge email">Simulasi</span>`
                : `<span class="cn-provider-badge google">${q.provider === "midtrans_prod" ? "Midtrans Live" : "Midtrans Sandbox"}</span>`;
            const buyerEmail = q.email || q.username || "";
            const invNo = q.invoice_number || `INV-${q.order_id}`;
            const methodLabel = q.payment_label || "QRIS";
            row.innerHTML = `
              <div class="cn-admin-row-info">
                <strong>${escapeHtml(q.display_name)} <span style="color:var(--teal-bright);font-weight:600;">(${escapeHtml(buyerEmail)})</span> &mdash; ${escapeHtml(q.package_name)}</strong>
                ${provBadge}
                <div class="cn-admin-row-meta">
                  <code>${escapeHtml(invNo)}</code> &bull; ${escapeHtml(methodLabel)} &bull; ${fmtRp(q.amount_idr)} (incl. PPN 11%) &bull; <strong>+${q.credits} Kredit</strong> &bull; ${escapeHtml(q.paid_at || q.created_at || "")}
                </div>
              </div>
              <div class="cn-admin-controls">
                ${stMap[q.status] || escapeHtml(q.status)}
                <button type="button" class="cn-pill-btn" style="padding:4px 10px;font-size:11px;" data-admin-inv="${escapeHtml(q.order_id)}">Invoice</button>
              </div>
            `;
            const invBtn = row.querySelector("[data-admin-inv]");
            if (invBtn) {
              invBtn.addEventListener("click", () => openOrderInvoice(q.order_id, false));
            }
            qrisEl.appendChild(row);
          });
        }
      }

      // Render Legacy Manual Top-Ups (only show panel if there are records)
      const legacyPanel = $("adminLegacyTopupsPanel");
      if (legacyPanel) {
        legacyPanel.classList.toggle("hidden", !topups.length);
      }
      const topupsEl = $("adminTopupsList");
      if (!topups.length) {
        topupsEl.innerHTML = `<div class="cn-muted-note">Belum ada permintaan top-up manual.</div>`;
      } else {
        topupsEl.innerHTML = "";
        topups.forEach((t) => {
          const row = document.createElement("div");
          row.className = "cn-admin-row";
          const statusHtml =
            t.status === "pending"
              ? `<button type="button" class="cn-btn-load" style="padding:7px 14px;font-size:12px;" data-approve="${t.id}">Setujui (+${t.credits} cr)</button>
                 <button type="button" class="btn-danger-sm" data-reject="${t.id}">Tolak</button>`
              : t.status === "approved"
                ? `<span class="cn-tx-pos">&#10003; Disetujui</span>`
                : `<span class="cn-tx-neg">Ditolak</span>`;
          const buyerEmail = t.email || t.username || "";
          row.innerHTML = `
            <div class="cn-admin-row-info">
              <strong>${escapeHtml(t.display_name)} <span style="color:var(--teal-bright);font-weight:600;">(${escapeHtml(buyerEmail)})</span> &mdash; ${escapeHtml(t.package_name)}</strong>
              <div class="cn-admin-row-meta">
                ${fmtRp(t.price_idr)} &bull; <strong>+${t.credits} Kredit</strong> &bull; ${escapeHtml(t.created_at || "")}
                ${t.note ? ` &bull; Catatan: ${escapeHtml(t.note)}` : ""}
              </div>
            </div>
            <div class="cn-admin-controls">${statusHtml}</div>
          `;
          const appBtn = row.querySelector("[data-approve]");
          if (appBtn) {
            appBtn.addEventListener("click", async () => {
              appBtn.disabled = true;
              const r = await fetch(`/api/admin/topups/${t.id}/approve`, { method: "POST" });
              if (r.ok) {
                showToast(`Top Up ${buyerEmail} (+${t.credits} kredit) disetujui!`);
                loadAdminPanel();
              }
            });
          }
          const rejBtn = row.querySelector("[data-reject]");
          if (rejBtn) {
            rejBtn.addEventListener("click", async () => {
              rejBtn.disabled = true;
              const r = await fetch(`/api/admin/topups/${t.id}/reject`, { method: "POST" });
              if (r.ok) {
                showToast(`Top Up ${buyerEmail} ditolak.`);
                loadAdminPanel();
              }
            });
          }
          topupsEl.appendChild(row);
        });
      }

      // Render Users & Per-User Credit Controls
      const usersEl = $("adminUsersList");
      usersEl.innerHTML = "";
      users.forEach((u) => {
        const row = document.createElement("div");
        row.className = "cn-admin-row";
        const trialLabel =
          u.role === "admin"
            ? "Admin Unlimited"
            : u.free_trials_remaining > 0
              ? `Gratis: ${u.free_trials_remaining}x tersisa`
              : "Gratis: sudah dipakai";
        const userEmail = u.email || u.username;
        const provClass = u.auth_provider === "google" ? "google" : "email";
        const provLabel = u.auth_provider === "google" ? "Gmail" : "Email";
        const avatarImg = u.avatar_url
          ? `<img class="cn-user-avatar" src="${escapeHtml(u.avatar_url)}" alt="" referrerpolicy="no-referrer" style="vertical-align:middle;margin-right:6px;" />`
          : "";
        row.innerHTML = `
          <div class="cn-admin-row-info">
            <strong>${avatarImg}${escapeHtml(u.display_name)} <span style="color:var(--teal-bright);font-weight:500;">(${escapeHtml(userEmail)})</span></strong>
            <span class="${u.role === "admin" ? "cn-tag-amber" : "cn-tag-teal"}" style="margin-left:6px;font-size:10px;">${escapeHtml(u.role.toUpperCase())}</span>
            <span class="cn-provider-badge ${provClass}">${provLabel}</span>
            <div class="cn-admin-row-meta">
              Saldo: <strong style="color:#fcd34d;">${u.role === "admin" ? "Unlimited" : `${u.credits} Kredit`}</strong>
              &bull; ${trialLabel} &bull; ${u.total_clips_generated} klip dibuat
            </div>
          </div>
          <div class="cn-admin-controls">
            ${
              u.role === "user"
                ? `<button type="button" class="cn-pill-btn" data-grant="100">+100 cr</button>
                   <button type="button" class="cn-pill-btn" data-grant="300">+300 cr</button>
                   <input type="number" class="cn-mini-input" style="width:82px;padding:5px 8px;" placeholder="+/- cr" data-custom-input />
                   <button type="button" class="cn-btn-load" style="padding:6px 12px;font-size:12px;" data-custom-apply>Atur</button>`
                : `<span class="cn-muted-note">Role Pengelola</span>`
            }
          </div>
        `;

        async function adjust(delta, reason) {
          const r = await fetch(`/api/admin/users/${u.id}/credits`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ delta_credits: delta, reason }),
          });
          const res = await r.json();
          if (!r.ok) throw new Error(res.detail || "Gagal mengubah kredit");
          showToast(`Saldo ${userEmail} sekarang ${res.user.credits} kredit.`);
          loadAdminPanel();
        }

        row.querySelectorAll("[data-grant]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const amt = Number(btn.dataset.grant);
            adjust(amt, `Pemberian paket +${amt} kredit oleh Admin`).catch((e) => showToast(e.message));
          });
        });

        const applyBtn = row.querySelector("[data-custom-apply]");
        if (applyBtn) {
          applyBtn.addEventListener("click", () => {
            const inp = row.querySelector("[data-custom-input]");
            const val = parseInt(inp.value, 10);
            if (!val || Number.isNaN(val)) {
              showToast("Masukkan angka kredit (contoh: 50 atau -10)");
              return;
            }
            adjust(val, `Penyesuaian manual oleh Admin (${val > 0 ? "+" : ""}${val} kredit)`).catch((e) =>
              showToast(e.message)
            );
          });
        }
        usersEl.appendChild(row);
      });
    } catch (err) {
      $("adminUsersList").innerHTML = `<div class="cn-muted-note">${escapeHtml(err.message)}</div>`;
    }
  }

  $("btnRefreshAdmin").addEventListener("click", loadAdminPanel);

  $("adminCreateUserForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await fetch("/api/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: $("newUserName").value.trim(),
          email: $("newUserEmail").value.trim(),
          password: $("newUserPassword").value,
        }),
      });
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || "Gagal membuat user");
      $("newUserName").value = "";
      $("newUserEmail").value = "";
      $("newUserPassword").value = "";
      showToast(`Akun user ${res.user.email} dibuat (1x gratis siap pakai).`);
      loadAdminPanel();
    } catch (err) {
      showToast(err.message);
    }
  });

  // --- Init ---
  async function init() {
    renderRecentChips();
    const ok = await loadAccount();
    if (!ok) return;
    updateSummary();
    refreshClipBadge();

    // Auto-open Top-Up QRIS modal if redirected from landing page pricing link
    const params = new URLSearchParams(window.location.search);
    const autoTopup = params.get("topup");
    if (autoTopup) {
      openTopupModal(autoTopup);
    }
  }

  init();
})();
