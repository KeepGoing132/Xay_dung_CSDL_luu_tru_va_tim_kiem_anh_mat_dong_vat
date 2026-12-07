(() => {
  "use strict";

  // Tìm phần tử DOM đầu tiên khớp selector trong phạm vi root.
  const $ = (selector, root = document) => root.querySelector(selector);
  // Lấy mảng tất cả phần tử DOM khớp selector trong phạm vi root.
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const profile = window.__PROFILE__;
  const featureInfo = window.__FEATURES__;
  const featureKeys = featureInfo.map((item) => item.key);
  // Tra nhãn hiển thị tiếng Việt của một đặc trưng theo khóa.
  const featureLabel = (key) => featureInfo.find((item) => item.key === key)?.label || key;
  // Ghép tham số profile hiện hành vào URL trước khi gọi API.
  const apiUrl = (url) => `${url}${url.includes("?") ? "&" : "?"}profile=${encodeURIComponent(profile)}`;
  const state = {
    stats: window.__INITIAL_STATS__ || {},
    history: [],
    imageWidth: 0,
    imageHeight: 0,
    previewUrl: null,
    imageReady: false,
    searching: false,
    toastTimer: null,
  };

  $$("svg:not(.svg-sprite)").forEach((svg) => {
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
  });

  const pageNames = {
    search: "Tìm kiếm ảnh",
    dataset: "Sức khỏe dữ liệu",
    processing: "Xử lý ảnh",
    normalize: "Chuẩn hóa ảnh",
    gallery: "Quản lý gallery",
    history: "Lịch sử truy vấn",
    method: "Phương pháp",
  };

  // Chuyển ký tự đặc biệt thành thực thể HTML để chèn an toàn.
  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  // Định dạng số theo kiểu vi-VN với số chữ số thập phân chỉ định.
  function formatNumber(value, digits = 1) {
    return Number(value || 0).toLocaleString("vi-VN", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  // Sinh thẻ SVG tham chiếu biểu tượng sprite theo tên.
  function icon(name) {
    return `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
  }

  // Hiện thông báo nổi với tiêu đề, nội dung và cờ lỗi rồi tự ẩn.
  function showToast(title, message, isError = false) {
    const toast = $("#toast");
    $("#toast-title").textContent = title;
    $("#toast-message").textContent = message;
    toast.classList.toggle("is-error", isError);
    toast.classList.add("is-visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 5200);
  }

  $("#toast button").addEventListener("click", () => $("#toast").classList.remove("is-visible"));

  // Chuyển trang: bật view, cập nhật menu, hash và nạp dữ liệu trang.
  function activateView(name, updateHash = true) {
    if (!pageNames[name]) name = "search";
    $$(".view").forEach((view) => view.classList.toggle("is-active", view.id === `view-${name}`));
    $$(".nav-item").forEach((item) => {
      const active = item.dataset.view === name;
      item.classList.toggle("is-active", active);
      if (active) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    });
    $("#page-name").textContent = pageNames[name];
    $(".sidebar").classList.remove("is-open");
    $(".mobile-menu").setAttribute("aria-expanded", "false");
    if (updateHash) history.replaceState(null, "", `#${name}`);
    if (name === "dataset" || name === "history") refreshDashboard();
    if (name === "processing") refreshProcessing(true);
    if (name === "gallery") { refreshGallery(); scanGalleryFolder(); }
    if (name === "normalize") loadSpeciesList();
    window.FaunaMotion?.enter($(`#view-${name}`));
    window.scrollTo({ top: 0, behavior: window.FaunaMotion?.scrollBehavior() || "auto" });
  }

  $$("[data-view]").forEach((button) => button.addEventListener("click", () => activateView(button.dataset.view)));
  $$("[data-view-link]").forEach((link) => link.addEventListener("click", (event) => {
    event.preventDefault();
    activateView(link.dataset.viewLink);
  }));
  $(".mobile-menu").addEventListener("click", (event) => {
    const open = $(".sidebar").classList.toggle("is-open");
    event.currentTarget.setAttribute("aria-expanded", String(open));
  });

  const uploadZone = $("#upload-zone");
  const imageInput = $("#image-input");
  const imagePreview = $("#image-preview");
  const cropInputs = [$("#crop-x"), $("#crop-y"), $("#crop-size")];

  ["dragenter", "dragover"].forEach((name) => uploadZone.addEventListener(name, (event) => {
    event.preventDefault();
    uploadZone.classList.add("is-dragging");
  }));
  ["dragleave", "drop"].forEach((name) => uploadZone.addEventListener(name, (event) => {
    event.preventDefault();
    uploadZone.classList.remove("is-dragging");
  }));
  uploadZone.addEventListener("drop", (event) => {
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    imageInput.files = transfer.files;
    showSelectedImage(file);
  });
  imageInput.addEventListener("change", () => showSelectedImage(imageInput.files[0]));

  // Kiểm tra tệp ảnh, tạo xem trước và bật vùng cắt crop.
  function showSelectedImage(file) {
    if (!file) return clearImage();
    resetImagePreview();
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) {
      showToast("Tệp không được hỗ trợ", "Hãy chọn ảnh JPG, PNG hoặc WebP.", true);
      clearImage();
      return;
    }
    if (file.size > 20 * 1024 * 1024) {
      showToast("Ảnh quá lớn", "Kích thước tối đa là 20 MB.", true);
      clearImage();
      return;
    }
    const previewUrl = URL.createObjectURL(file);
    state.previewUrl = previewUrl;
    imagePreview.onload = () => {
      if (state.previewUrl !== previewUrl) return;
      state.imageWidth = imagePreview.naturalWidth;
      state.imageHeight = imagePreview.naturalHeight;
      state.imageReady = true;
      setupCropControls();
      $("#image-meta").textContent = `${file.name} · ${state.imageWidth}×${state.imageHeight}`;
      $("#image-preview-wrap").classList.remove("is-hidden");
      uploadZone.classList.add("is-hidden");
      $("#clear-image").classList.remove("is-hidden");
      updateSearchButton();
      requestAnimationFrame(updateCropFrame);
    };
    imagePreview.onerror = () => {
      if (state.previewUrl !== previewUrl) return;
      clearImage();
      showToast("Không đọc được ảnh", "Tệp có thể bị hỏng. Hãy chọn một ảnh JPG, PNG hoặc WebP khác.", true);
    };
    imagePreview.src = previewUrl;
  }

  // Xóa ảnh xem trước, thu hồi blob URL và đặt lại giao diện.
  function resetImagePreview() {
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = null;
    state.imageWidth = state.imageHeight = 0;
    state.imageReady = false;
    imagePreview.onload = imagePreview.onerror = null;
    imagePreview.removeAttribute("src");
    $("#image-meta").textContent = "";
    $("#image-preview-wrap").classList.add("is-hidden");
    uploadZone.classList.remove("is-hidden");
    $("#clear-image").classList.add("is-hidden");
    $("#use-crop").checked = false;
    $("#crop-controls").classList.add("is-disabled");
    $("#crop-frame").classList.add("is-hidden");
    updateSearchButton();
  }
  // Xóa tệp đã chọn và khôi phục khu vực tải ảnh.
  function clearImage() {
    imageInput.value = "";
    resetImagePreview();
  }
  $("#clear-image").addEventListener("click", clearImage);

  // Khởi tạo thanh trượt crop theo kích thước ảnh vừa chọn.
  function setupCropControls() {
    const maxSize = Math.min(state.imageWidth, state.imageHeight);
    const size = $("#crop-size");
    size.max = String(maxSize);
    size.value = String(maxSize);
    $("#crop-x").value = "0";
    $("#crop-y").value = "0";
    updateCropRanges();
  }

  // Giới hạn giá trị crop theo kích thước ảnh và vẽ lại khung cắt.
  function updateCropRanges() {
    const size = Number($("#crop-size").value);
    const x = $("#crop-x");
    const y = $("#crop-y");
    x.max = String(Math.max(0, state.imageWidth - size));
    y.max = String(Math.max(0, state.imageHeight - size));
    x.value = String(Math.min(Number(x.value), Number(x.max)));
    y.value = String(Math.min(Number(y.value), Number(y.max)));
    $("#crop-x-output").textContent = x.value;
    $("#crop-y-output").textContent = y.value;
    $("#crop-size-output").textContent = `${size}px`;
    cropInputs.forEach(updateRangeFill);
    updateCropFrame();
  }

  // Định vị khung cắt trên ảnh xem trước theo tỉ lệ hiển thị.
  function updateCropFrame() {
    const frame = $("#crop-frame");
    if (!$("#use-crop").checked || !state.imageWidth) {
      frame.classList.add("is-hidden");
      return;
    }
    const imageRect = imagePreview.getBoundingClientRect();
    const wrapRect = $("#image-preview-wrap").getBoundingClientRect();
    // object-fit: contain centers the pixels inside the image element's box.
    const scale = Math.min(imageRect.width / state.imageWidth, imageRect.height / state.imageHeight);
    const insetX = (imageRect.width - state.imageWidth * scale) / 2;
    const insetY = (imageRect.height - state.imageHeight * scale) / 2;
    const x = Number($("#crop-x").value) * scale + imageRect.left - wrapRect.left + insetX;
    const y = Number($("#crop-y").value) * scale + imageRect.top - wrapRect.top + insetY;
    const size = Number($("#crop-size").value) * scale;
    Object.assign(frame.style, { left: `${x}px`, top: `${y}px`, width: `${size}px`, height: `${size}px` });
    frame.classList.remove("is-hidden");
  }

  $("#use-crop").addEventListener("change", (event) => {
    $("#crop-controls").classList.toggle("is-disabled", !event.target.checked);
    updateCropFrame();
  });
  cropInputs.forEach((input) => input.addEventListener("input", updateCropRanges));
  window.addEventListener("resize", updateCropFrame);

  const weightInputs = featureKeys.map((key) => $(`#${key}-weight`));
  // Tô màu phần đã chọn của thanh trượt theo giá trị hiện tại.
  function updateRangeFill(input) {
    const min = Number(input.min || 0);
    const max = Number(input.max || 100);
    const fill = ((Number(input.value) - min) / Math.max(max - min, 1)) * 100;
    input.style.setProperty("--fill", `${fill}%`);
  }
  // Cập nhật phần trăm từng trọng số và tổng trọng số đặc trưng.
  function updateWeights() {
    let total = 0;
    weightInputs.forEach((input) => {
      const value = Number(input.value);
      total += value;
      $(`#${input.id.replace("-weight", "-output")}`).textContent = `${Math.round(value * 100)}%`;
      updateRangeFill(input);
    });
    $("#weight-total").textContent = `Tổng ${Math.round(total * 100)}%`;
    $("#weight-total").style.color = total > 0 ? "" : "var(--danger)";
    updateSearchButton();
  }
  weightInputs.forEach((input) => input.addEventListener("input", () => {
    $("#weight-preset").value = "custom";
    updateWeights();
  }));
  $("#weight-preset").addEventListener("change", (event) => {
    const preset = window.__WEIGHT_PRESETS__[Number(event.target.value)];
    if (!preset) return;
    weightInputs.forEach((input) => { input.value = preset.weights[input.name] ?? 0; });
    updateWeights();
  });
  updateWeights();

  // Bật nút tìm kiếm khi đủ ảnh, trọng số và gallery sẵn sàng.
  function updateSearchButton() {
    const hasWeight = weightInputs.some((input) => Number(input.value) > 0);
    $("#search-button").disabled = state.searching || !state.imageReady || !imageInput.files.length || !state.stats.gallery_ready || !hasWeight;
  }

  $("#search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("#search-button");
    if (button.disabled) return;
    const payload = new FormData();
    payload.append("image", imageInput.files[0]);
    weightInputs.forEach((input) => payload.append(input.name, input.value));
    payload.append("use_crop", String($("#use-crop").checked));
    if ($("#use-crop").checked) {
      payload.append("crop_x", $("#crop-x").value);
      payload.append("crop_y", $("#crop-y").value);
      payload.append("crop_size", $("#crop-size").value);
    }

    state.searching = true;
    button.classList.add("is-loading");
    button.disabled = true;
    $(".results-panel").setAttribute("aria-busy", "true");
    document.body.classList.add("is-searching");
    try {
      const response = await fetch(apiUrl("/api/search"), { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(`${data.error?.code || "ERROR"}: ${data.error?.message || "Không thể tìm kiếm"}`);
      renderSearchResults(data);
      showToast("Tìm kiếm hoàn tất", `Đã xếp hạng ${data.candidate_count} ứng viên và lưu query #${data.query_id}.`);
      refreshDashboard(false);
    } catch (error) {
      showToast("Không thể tìm kiếm", error.message, true);
    } finally {
      state.searching = false;
      button.classList.remove("is-loading");
      $(".results-panel").setAttribute("aria-busy", "false");
      document.body.classList.remove("is-searching");
      updateSearchButton();
    }
  });

  // Sinh HTML thẻ kết quả gồm hạng, ảnh, loài và điểm tổng.
  function resultCard(item) {
    return `<article class="result-card">
      <span class="rank-badge">#${item.rank}</span>
      <img src="${item.image}" alt="Kết quả hạng ${item.rank}: ${escapeHtml(item.species_name)}" loading="lazy">
      <h3 title="${escapeHtml(item.species_name)}">${escapeHtml(item.species_name)}</h3>
      <p><span>ID ${item.image_id}</span><strong>${Number(item.scores?.total ?? item.total_score).toFixed(4)}</strong></p>
    </article>`;
  }

  // Hiển thị kết quả tìm kiếm, biểu đồ điểm, bảng chi tiết và cảnh báo.
  function renderSearchResults(data) {
    $("#empty-results").classList.add("is-hidden");
    $("#results-content").classList.remove("is-hidden");
    $("#query-id").textContent = `#${data.query_id}`;
    $("#result-summary").textContent = `So sánh trên ${data.candidate_count} ứng viên · điểm chưa làm tròn khi xếp hạng`;
    $("#result-grid").innerHTML = data.items.map(resultCard).join("");

    const timing = data.timings;
    const metrics = [
      ["Ứng viên", data.candidate_count],
      ["Tiền xử lý", `${formatNumber(timing.preprocess_ms)} ms`],
      ["Trích xuất", `${formatNumber(timing.extract_ms)} ms`],
      ["Xếp hạng", `${formatNumber(timing.rank_ms)} ms`],
      ["Xử lý truy hồi", `${formatNumber(timing.processing_ms)} ms`],
      ["Tách nền", `${formatNumber(timing.segmentation_ms)} ms`],
      ["Chuẩn bị phản hồi", `${formatNumber(timing.preview_ms)} ms`],
      ["Tổng phía máy chủ", `${formatNumber(timing.request_ms)} ms`],
    ];
    $("#metric-row").innerHTML = metrics.map(([label, value]) => `<div class="metric"><small>${label}</small><strong>${value}</strong></div>`).join("");

    const maxScore = Math.max(...data.items.map((item) => item.scores.total), .001);
    $("#contribution-chart").innerHTML = data.items.map((item) => {
      const factor = 118 / maxScore;
      return `<div class="bar-column"><div class="stack-bar" style="height:${Math.max(item.scores.total * factor, 4)}px">
        ${featureKeys.map((key) => `<span class="${key}" style="height:${item.contributions[key] * factor}px" title="${escapeHtml(featureLabel(key))} ${item.contributions[key].toFixed(4)}"></span>`).join("")}
      </div><label>#${item.rank} · ${item.scores.total.toFixed(3)}</label></div>`;
    }).join("");

    $("#score-table-body").innerHTML = data.items.map((item) => `<tr>
      <td>#${item.rank}</td><td><img class="table-image" src="${item.image}" alt=""></td><td>${escapeHtml(item.species_name)}</td>
      ${featureKeys.map((key) => `<td>${item.scores[key].toFixed(4)}</td>`).join("")}
      <td>${item.scores.total.toFixed(4)}</td><td>${escapeHtml(featureLabel(item.strongest.toLowerCase()))}</td></tr>`).join("");

    $("#feature-rgb").src = data.query.rgb;
    $("#feature-hog").src = data.query.hog;
    $("#hog-caption").textContent = data.query.preview_notes?.hog || "Hướng gradient · HOG";
    $("#spatial-prior-figure").classList.toggle("is-hidden", !data.query.spatial_prior);
    if (data.query.spatial_prior) $("#feature-spatial-prior").src = data.query.spatial_prior;
    renderRegionalHsvChart(data.query.spatial_hsv_bins);
    renderVladChart(data.query.rootsift_vlad_clusters, data.query.preview_notes?.rootsift_vlad);
    $("#extra-feature-previews").innerHTML = Object.entries(data.query.extra_vectors || {}).map(([key, values]) => {
      const maximum = Math.max(...values, .001);
      return `<article class="extra-feature color-${key}"><strong>${escapeHtml(featureLabel(key))} · ${values.length} chiều</strong><p>Giá trị vector theo thứ tự cấu hình; rê chuột vào cột để xem từng chiều.</p><div class="vector-scroll"><div class="vector-bars">${values.map((value, index) => `<i style="height:${Math.max(value / maximum * 90, 1)}px" title="Chiều ${index}: ${value.toFixed(6)}"></i>`).join("")}</div></div></article>`;
    }).join("");

    $("#warning-list").innerHTML = data.warnings.map((warning) => {
      const text = warning === "candidate_cache_hit"
        ? "Đã dùng cache vector gallery đã xác thực để giảm thời gian tải cơ sở dữ liệu."
        : warning;
      return `<div class="warning-item">${escapeHtml(text)}</div>`;
    }).join("");
    window.FaunaMotion?.celebrate($("#results-content"));
    $("#results-content").scrollIntoView({ behavior: window.FaunaMotion?.scrollBehavior() || "auto", block: "start" });
  }

  // Vẽ biểu đồ cột các cụm VLAD của vector truy vấn.
  function renderVladChart(values, note) {
    const figure = $("#vlad-figure");
    if (!figure || !Array.isArray(values) || !values.length) {
      figure?.classList.add("is-hidden");
      return;
    }
    figure.classList.remove("is-hidden");
    if (note) $("#vlad-caption").textContent = note;
    const max = Math.max(...values, .001);
    $("#vlad-chart").innerHTML = values.map((value, index) => `<span class="vlad-cluster" style="height:${Math.max(value / max * 88, 3)}%" title="Cụm ${index}: ${Number(value).toFixed(4)}"></span>`).join("");
  }

  // Vẽ biểu đồ cột phân bố màu HSV theo vùng của ảnh truy vấn.
  function renderRegionalHsvChart(values) {
    const colors = ["#e95b45", "#f39a32", "#ded54f", "#68bd68", "#44bfc3", "#4d8de3", "#765ed6", "#cc5fb3"];
    const max = Math.max(...values, .001);
    $("#hsv-chart").innerHTML = values.map((value, index) => `<span class="hsv-bin" style="height:${Math.max(value / max * 88, 3)}%;--bin-color:${colors[index]}" title="Bin ${index}: ${Number(value).toFixed(4)}"></span>`).join("");
  }

  // Tải thống kê và lịch sử truy vấn từ /api/dashboard rồi hiển thị.
  async function refreshDashboard(showFeedback = false) {
    try {
      const response = await fetch(apiUrl("/api/dashboard"));
      if (!response.ok) throw new Error("Không tải được dữ liệu dashboard");
      const data = await response.json();
      state.stats = data.stats;
      state.history = data.history;
      renderStats(data.stats);
      renderHistory(data.history);
      updateSearchButton();
      if (showFeedback) showToast("Đã làm mới", "Thống kê và lịch sử đã được cập nhật.");
    } catch (error) {
      if (showFeedback) showToast("Không thể làm mới", error.message, true);
    }
  }

  // Hiển thị thẻ thống kê, biểu đồ loài và danh sách cấu hình.
  function renderStats(stats) {
    const splitTotals = stats.split_totals || {};
    const splits = Object.keys(splitTotals).filter((key) => Number(splitTotals[key] || 0) > 0);
    const splitNote = splits.length ? `Trong CSDL: ${splits.join(" · ")}` : "Chưa nhập ảnh nào vào CSDL";
    const datasetSplits = stats.dataset_splits || {};
    const validationCount = Number(datasetSplits.validation ?? stats.validation ?? 0);
    const validationNote = validationCount > 0
      ? "Chọn cấu hình và trọng số" : "Bộ ảnh hiện hành không tách validation";
    const testCount = Number(datasetSplits.test ?? stats.test ?? 0);
    const testNote = testCount > 0 ? "Tách riêng, không nhập CSDL" : "Chưa có tập test độc lập";
    const entries = [
      ["Tổng ảnh", stats.total_images, splitNote, false],
      ["Gallery hợp lệ", stats.valid_candidates, `${stats.approved_gallery} ảnh được duyệt; đã kiểm tra file và vector`, true],
      ["Validation", validationCount, validationNote, false],
      ["Test", testCount, testNote, false],
      ["Lượt truy vấn", stats.searches, "Đã lưu trong SQLite", false],
    ];
    $("#stats-grid").innerHTML = entries.map(([label, value, note, featured]) => `<article class="stat-card${featured ? " featured" : ""}"><small>${label}</small><strong>${Number(value).toLocaleString("vi-VN")}</strong><span>${note}</span></article>`).join("");
    const badge = $("#health-badge");
    badge.classList.toggle("is-warning", !stats.acceptance_ready);
    badge.innerHTML = stats.acceptance_ready
      ? `${icon("check")}Đủ 500 ứng viên hợp lệ`
      : `${icon("info")}Chưa đủ 500 ứng viên hợp lệ`;

    $("#gallery-issues").innerHTML = (stats.rejected_candidates || []).map((item) => `<div class="warning-item">Ảnh #${item.image_id} · ${escapeHtml(item.processed_path)}: ${escapeHtml(item.reason)}</div>`).join("");
    const maxSpecies = Math.max(...stats.by_species.map((item) => item.total), 1);
    const approvedBySpecies = Object.fromEntries((stats.by_species || []).map((item) => [item.species, item.total]));
    const galleryTotals = stats.dataset_gallery_by_species || {};
    const chartSpecies = Object.keys(galleryTotals).length
      ? Object.keys(galleryTotals).sort().map((name) => ({species: name, total: galleryTotals[name], approved: approvedBySpecies[name] || 0}))
      : (stats.by_species || []).map((item) => ({species: item.species, total: item.total, approved: item.total}));
    $("#species-chart").innerHTML = chartSpecies.map((item) => {
      const outer = Math.max(item.total / maxSpecies * 255, 4);
      const inner = item.total ? Math.max(item.approved / maxSpecies * 255, 0) : 0;
      return `<div class="species-bar" title="${escapeHtml(item.species)}: ${item.total} ảnh gallery, ${item.approved} đã duyệt"><span>${item.total}</span><i style="height:${outer}px"><b style="height:${inner}px"></b></i><small>${escapeHtml(item.species)}</small></div>`;
    }).join("") || `<p class="vector-meta">Chưa có ảnh gallery trong manifest nguồn.</p>`;
    $("#config-list").innerHTML = stats.configs.map((item) => {
      const type = String(item.feature_type).toLowerCase();
      return `<article class="config-item color-${type}"><span>${escapeHtml(item.feature_type)}</span><div><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.preprocess_version)}</small></div><code>${Number(item.dimension).toLocaleString("vi-VN")}D</code></article>`;
    }).join("");
    const navCount = $(".nav-count");
    if (navCount) navCount.textContent = stats.valid_candidates;
    window.FaunaMotion?.reveal($("#view-dataset"));
  }

  // Liệt kê lịch sử truy vấn kèm thời gian và số ứng viên.
  function renderHistory(rows) {
    $("#history-count").textContent = `${rows.length} bản ghi`;
    $("#history-list").innerHTML = rows.length ? rows.map((row) => {
      // SQLite CURRENT_TIMESTAMP is UTC but has no timezone suffix.
      const timestamp = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(row.created_at)
        ? `${row.created_at.replace(" ", "T")}Z` : row.created_at;
      const date = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" }).format(new Date(timestamp));
      return `<button class="history-item" type="button" data-query-id="${row.query_id}"><span class="history-icon">#${row.query_id}</span><span><strong>${row.candidate_count} ứng viên</strong><small>${date}</small></span><small>${formatNumber(row.duration_ms)} ms</small></button>`;
    }).join("") : `<div class="history-placeholder"><h2>Chưa có truy vấn</h2><p>Thực hiện một lần tìm kiếm để bắt đầu.</p></div>`;
    $$(".history-item", $("#history-list")).forEach((button) => button.addEventListener("click", () => loadHistoryDetail(button.dataset.queryId, button)));
    window.FaunaMotion?.reveal($("#history-list"));
  }

  // Tải chi tiết một truy vấn đã lưu và hiện top kết quả.
  async function loadHistoryDetail(queryId, button) {
    $$(".history-item").forEach((item) => item.classList.toggle("is-active", item === button));
    const detail = $("#history-detail");
    detail.setAttribute("aria-busy", "true");
    detail.innerHTML = `<div class="history-placeholder"><div class="button-loading" style="display:flex"><i></i>Đang tải query #${queryId}…</div></div>`;
    try {
      const response = await fetch(apiUrl(`/api/history/${queryId}`));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không tải được truy vấn");
      detail.innerHTML = `<div class="results-heading"><div><p class="eyebrow"><span></span>Saved result</p><h2>Truy vấn #${queryId}</h2><p>Top 5 đã lưu nguyên vẹn trong SQLite</p></div></div><div class="history-results">${data.items.map(resultCard).join("")}</div>`;
      window.FaunaMotion?.reveal(detail);
    } catch (error) {
      detail.innerHTML = `<div class="history-placeholder"><h2>Không thể tải</h2><p>${escapeHtml(error.message)}</p></div>`;
    } finally {
      detail.setAttribute("aria-busy", "false");
    }
  }

  $("#refresh-history").addEventListener("click", () => refreshDashboard(true));
  let reviewOffset = 0;
  let processingBusy = false;
  let lastReviewSignature = "";
  let processingPoll = null;
  const reviewPageSize = 24;

  // Gửi yêu cầu POST JSON và trả về dữ liệu hoặc ném lỗi.
  async function processingRequest(url, body) {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || "Không thực hiện được tác vụ");
    return data;
  }

  // Hiện thông báo khi tác vụ xử lý bị dừng hoặc gián đoạn.
  function renderProcessingNotice(job) {
    const variants = {
      cancelled: { tone: "paused", title: "Tác vụ đã dừng", label: "Có thể tiếp tục", icon: "pause" },
      interrupted: { tone: "warning", title: "Tác vụ bị gián đoạn", label: "Chạy lại để tiếp tục", icon: "info" },
    };
    const variant = variants[job?.status] || { tone: "error", title: "Không thể hoàn tất tác vụ", label: "Cần kiểm tra", icon: "alert" };
    const notice = $("#processing-error");
    notice.dataset.state = variant.tone;
    $("#processing-notice-title").textContent = variant.title;
    $("#processing-notice-label").textContent = variant.label;
    $("#processing-notice-icon use").setAttribute("href", `#i-${variant.icon}`);
    let message = job?.error || "";
    if (job?.status === "cancelled" && message === "Đã dừng; ảnh và vector thành công được giữ để tiếp tục") {
      message = "Ảnh và vector đã xử lý thành công được giữ lại. Chạy lại tác vụ để tiếp tục từ phần đã hoàn thành.";
    } else if (job?.status === "interrupted" && message === "Server restarted; run again to resume validated images") {
      message = "Server đã khởi động lại. Chạy lại tác vụ để tiếp tục với các ảnh đã được kiểm tra.";
    }
    $("#processing-notice-message").textContent = message;
    notice.classList.toggle("is-hidden", !message);
  }

  // Cập nhật số liệu, trạng thái và tiến độ pipeline xử lý ảnh.
  function renderProcessingStatus(data) {
    // Định dạng số đếm theo kiểu vi-VN cho bảng trạng thái xử lý.
    const count = (value) => Number(value || 0).toLocaleString("vi-VN");
    $("#processing-cutout-count").textContent = count(data.cutouts);
    $("#processing-source-count").textContent = `Trên ${count(data.total)} ảnh nguồn`;
    $("#processing-imported-count").textContent = count(data.imported);
    $("#processing-approved-count").textContent = count(data.approved_gallery);
    $("#processing-output-folder").textContent = data.output_folder || "—";
    $("#processing-database").textContent = data.database || "—";

    const job = data.job;
    const statuses = { running: "Đang chạy", completed: "Hoàn tất", failed: "Có lỗi", cancelled: "Đã dừng", interrupted: "Bị gián đoạn" };
    const phases = { starting: "Đang chuẩn bị xử lý ảnh", remove_background: "Tách nền ảnh nguồn",
      prepare_pca: "Kiểm tra mô hình PCA cho HOG", pca_extract: "Trích HOG gallery để học PCA",
      pca_fit: "Học PCA từ gallery", pca_save: "Lưu mô hình PCA",
      prepare_codebook: "Chuẩn bị codebook VLAD", prepare_calibration: "Chuẩn bị thang khoảng cách",
      extract_features: "Trích đặc trưng và lưu vào cơ sở dữ liệu" };
    $("#processing-job-status").textContent = job ? (statuses[job.status] || job.status) : "Chưa có tác vụ";
    $("#processing-job-status").dataset.state = job?.status || "idle";
    $("#processing-job").textContent = job ? (phases[job.phase] || "Xử lý ảnh")
      : "Chọn một thao tác ở trên để bắt đầu. Ảnh đã xử lý được giữ lại.";
    const total = Math.max(Number(job?.total) || 0, 0);
    const completed = Math.min(Math.max(Number(job?.completed) || 0, 0), total);
    $("#processing-progress-block").classList.toggle("is-hidden", !job || (!total && job.status !== "running"));
    const progress = $("#processing-progress");
    progress.max = Math.max(total, 1);
    if (total > 0) progress.value = completed;
    else progress.removeAttribute("value");
    $("#processing-progress-count").textContent = total ? `${count(completed)} / ${count(total)} ảnh` : "Đang chuẩn bị…";
    $("#processing-progress-percent").textContent = total ? `${Math.round(completed / total * 100)}%` : "";
    $("#processing-source").textContent = job?.source || "";
    $("#processing-source").title = job?.source || "";
    $("#processing-source").classList.toggle("is-hidden", !job?.source);
  }

  // Tải trạng thái xử lý, danh sách mask và tự thăm dò khi đang chạy.
  async function refreshProcessing(force = false) {
    clearTimeout(processingPoll);
    try {
      const response = await fetch(`/api/processing?offset=${reviewOffset}&limit=${reviewPageSize}&ready_only=${$("#review-ready-only").checked}`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không đọc được trạng thái");
      processingBusy = data.busy;
      $(".processing-panel").classList.toggle("is-processing", data.busy);
      renderProcessingStatus(data);
      $$("[data-processing-action]").forEach((button) => {
        button.disabled = data.busy || (button.dataset.processingAction === "extract_features" && !data.cutouts);
      });
      $("#processing-cancel").disabled = !data.busy;
      $("#processing-scope").disabled = data.busy;
      $("#review-approve").disabled = data.busy;
      $("#review-reject").disabled = data.busy;
      const job = data.job;
      renderProcessingNotice(job);
      const signature = JSON.stringify(data.items);
      if (force || signature !== lastReviewSignature) {
        lastReviewSignature = signature;
        $("#review-select-page").checked = false;
        const statusLabel = { approved: "Đã duyệt", pending: "Cần duyệt mask", rejected: "Đã loại", not_imported: "Chưa lưu đặc trưng" };
        $("#mask-review-grid").innerHTML = data.items.map((item) => `<article class="mask-review-card">
          <div class="mask-pair"><figure><img src="${item.original_url}" alt="Ảnh nguồn ${escapeHtml(item.species)}" loading="lazy"><figcaption>Ảnh nguồn</figcaption></figure>
          <figure class="transparent-preview">${item.mask_url ? `<img src="${item.mask_url}" alt="Mask tách nền" loading="lazy">` : `<div class="mask-placeholder">Chưa tách nền</div>`}<figcaption>PNG tách nền</figcaption></figure></div>
          <label><input class="mask-review-checkbox" type="checkbox" value="${item.source_id}" ${item.image_id ? "" : "disabled"}> ${escapeHtml(item.species)} · ${escapeHtml(item.split)}</label>
          <p>${statusLabel[item.quality_status] || item.quality_status}</p><small>${escapeHtml(item.source_path)}</small></article>`).join("") || "<p>Chưa có ảnh tách nền. Chạy bước 1 hoặc bỏ chọn bộ lọc để xem ảnh nguồn.</p>";
        window.FaunaMotion?.reveal($("#mask-review-grid"));
      }
      $("#review-page").textContent = data.page_total ? `Trang ${Math.floor(reviewOffset / reviewPageSize) + 1}/${Math.ceil(data.page_total / reviewPageSize)}` : "0 ảnh";
      $("#review-prev").disabled = reviewOffset === 0;
      $("#review-next").disabled = reviewOffset + reviewPageSize >= data.page_total;
      if (data.busy) processingPoll = setTimeout(() => refreshProcessing(), 1800);
      if (job?.status === "completed") refreshDashboard(false);
    } catch (error) {
      $("#processing-job").textContent = error.message;
      $("#processing-job-status").textContent = "Không tải được trạng thái";
      $("#processing-job-status").dataset.state = "failed";
      if (processingBusy) processingPoll = setTimeout(() => refreshProcessing(), 3000);
    }
  }

  $$("[data-processing-action]").forEach((button) => button.addEventListener("click", async () => {
    try {
      $$("[data-processing-action]").forEach((item) => item.disabled = true);
      const value = $("#processing-scope").value;
      await processingRequest("/api/processing", { action: button.dataset.processingAction, limit: value ? Number(value) : null });
      await refreshProcessing(true);
    } catch (error) { showToast("Không chạy được", error.message, true); refreshProcessing(); }
  }));
  $("#processing-cancel").addEventListener("click", async () => {
    try { await processingRequest("/api/processing/cancel", {}); refreshProcessing(); }
    catch (error) { showToast("Không dừng được", error.message, true); }
  });
  $("#review-select-page").addEventListener("change", (event) => {
    $$(".mask-review-checkbox:not(:disabled)").forEach((checkbox) => checkbox.checked = event.target.checked);
  });
  // Gửi các ảnh đã chọn lên API để duyệt hoặc loại mask.
  async function reviewMasks(status) {
    const ids = $$(".mask-review-checkbox:checked").map((checkbox) => Number(checkbox.value));
    if (!ids.length) return showToast("Chọn ảnh trước", "Xem mask rồi đánh dấu các ảnh muốn dùng hoặc loại.");
    try {
      await processingRequest("/api/processing/review", { source_ids: ids, quality_status: status });
      await refreshProcessing(true); refreshDashboard(false);
    } catch (error) { showToast("Không cập nhật được", error.message, true); }
  }
  $("#review-approve").addEventListener("click", () => reviewMasks("approved"));
  $("#review-reject").addEventListener("click", () => reviewMasks("rejected"));
  $("#review-prev").addEventListener("click", () => { reviewOffset = Math.max(0, reviewOffset - reviewPageSize); refreshProcessing(true); });
  $("#review-ready-only").addEventListener("change", () => { reviewOffset = 0; refreshProcessing(true); });
  $("#review-next").addEventListener("click", () => { reviewOffset += reviewPageSize; refreshProcessing(true); });
  // ------------------------------------------------------------------ Quản lý gallery
  const galleryState = { view: "active", offset: 0, pageSize: 24, files: [], adding: false };
  const galleryUploadBatch = 5;
  const galleryActions = { active: ["remove"], pending: ["approve", "reject"], removed: ["restore"] };
  const galleryActionText = {
    approve: ["Đã đưa ảnh vào gallery", "Ảnh sẽ xuất hiện trong kết quả tìm kiếm."],
    reject: ["Đã loại ảnh", "Ảnh nằm trong tab Đã xóa / loại và không dùng để tìm kiếm."],
    remove: ["Đã xóa khỏi gallery", "Có thể khôi phục ở tab Đã xóa / loại."],
    restore: ["Đã khôi phục ảnh", "Ảnh được dùng lại để tìm kiếm."],
  };
  // Kiểm tra tệp có phải ảnh JPG, PNG hoặc WebP hợp lệ.
  const isImageFile = (file) => /^image\/(jpeg|png|webp)$/.test(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name);

  // Lọc danh sách tệp đã chọn và hiển thị số ảnh hợp lệ.
  function setGalleryFiles(files) {
    const all = [...files];
    galleryState.files = all.filter(isImageFile);
    const skipped = all.length - galleryState.files.length;
    $("#gallery-selection").textContent = galleryState.files.length
      ? `Đã chọn ${galleryState.files.length} ảnh${skipped ? ` · bỏ qua ${skipped} tệp không phải ảnh` : ""}`
      : (skipped ? `Không có ảnh hợp lệ trong ${skipped} tệp đã chọn` : "Chưa chọn ảnh nào");
    updateGalleryAddButton();
  }

  // Bật nút thêm ảnh khi đã chọn ảnh và nhập tên loài.
  function updateGalleryAddButton() {
    $("#gallery-add-button").disabled = galleryState.adding || !galleryState.files.length || !$("#gallery-species").value.trim();
  }

  // Thả thư mục: duyệt đệ quy bằng File System Entry API của trình duyệt.
  async function entryFiles(entry) {
    if (entry.isFile) return [await new Promise((resolve, reject) => entry.file(resolve, reject))];
    if (!entry.isDirectory) return [];
    const reader = entry.createReader();
    const children = [];
    for (;;) {
      const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      if (!batch.length) break;
      children.push(...batch);
    }
    return (await Promise.all(children.map(entryFiles))).flat();
  }

  const galleryDrop = $("#gallery-drop");
  ["dragenter", "dragover"].forEach((name) => galleryDrop.addEventListener(name, (event) => {
    event.preventDefault();
    galleryDrop.classList.add("is-dragging");
  }));
  ["dragleave", "drop"].forEach((name) => galleryDrop.addEventListener(name, (event) => {
    event.preventDefault();
    galleryDrop.classList.remove("is-dragging");
  }));
  galleryDrop.addEventListener("drop", async (event) => {
    const entries = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
    try {
      setGalleryFiles(entries.length ? (await Promise.all(entries.map(entryFiles))).flat() : event.dataTransfer.files);
    } catch (error) {
      showToast("Không đọc được thư mục", error.message, true);
    }
  });
  $("#gallery-files").addEventListener("change", (event) => setGalleryFiles(event.target.files));
  $("#gallery-folder").addEventListener("change", (event) => setGalleryFiles(event.target.files));
  $("#gallery-species").addEventListener("input", updateGalleryAddButton);

  $("#gallery-add-button").addEventListener("click", async () => {
    const species = $("#gallery-species").value.trim();
    const files = galleryState.files;
    if (!files.length || !species) return;
    const button = $("#gallery-add-button");
    galleryState.adding = true;
    button.classList.add("is-loading");
    updateGalleryAddButton();
    const added = [];
    const errors = [];
    try {
      for (let start = 0; start < files.length; start += galleryUploadBatch) {
        const batch = files.slice(start, start + galleryUploadBatch);
        $("#gallery-add-progress").textContent = `Đang tách nền và trích đặc trưng ${Math.min(start + batch.length, files.length)}/${files.length} ảnh…`;
        const payload = new FormData();
        payload.append("species", species);
        batch.forEach((file) => payload.append("images", file, file.webkitRelativePath || file.name));
        const response = await fetch(apiUrl("/api/gallery/images"), { method: "POST", body: payload });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error?.message || "Không thêm được ảnh");
        added.push(...data.added);
        errors.push(...data.errors);
      }
    } catch (error) {
      errors.push({ filename: "Yêu cầu", message: error.message });
    } finally {
      galleryState.adding = false;
      button.classList.remove("is-loading");
      $("#gallery-add-errors").innerHTML = errors.map((item) => `<div class="warning-item">${escapeHtml(item.filename)}: ${escapeHtml(item.message)}</div>`).join("");
      if (added.length) {
        setGalleryFiles([]);
        $("#gallery-files").value = "";
        $("#gallery-folder").value = "";
        showToast("Đã thêm ảnh", `${added.length} ảnh đang chờ duyệt mask${errors.length ? ` · ${errors.length} ảnh lỗi` : ""}.`);
        selectGalleryView("pending");
      } else {
        updateGalleryAddButton();
        if (errors.length) showToast("Không thêm được ảnh", `${errors.length} ảnh lỗi, xem chi tiết bên dưới.`, true);
      }
    }
  });

  // Đổi tab gallery, đặt lại phân trang và tải danh sách tương ứng.
  function selectGalleryView(view) {
    galleryState.view = view;
    galleryState.offset = 0;
    $$(".gallery-tab").forEach((tab) => {
      const active = tab.dataset.galleryView === view;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", String(active));
    });
    refreshGallery();
  }
  $$(".gallery-tab").forEach((tab) => tab.addEventListener("click", () => selectGalleryView(tab.dataset.galleryView)));

  // Tải danh sách ảnh gallery theo tab, bộ lọc và trang hiện tại.
  async function refreshGallery() {
    const species = $("#gallery-filter").value;
    const query = `/api/gallery?view=${galleryState.view}&offset=${galleryState.offset}&limit=${galleryState.pageSize}${species ? `&species=${encodeURIComponent(species)}` : ""}`;
    try {
      const response = await fetch(apiUrl(query));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không tải được gallery");
      renderGallery(data);
    } catch (error) {
      $("#gallery-grid").innerHTML = `<p>${escapeHtml(error.message)}</p>`;
    }
  }

  // Hiển thị lưới ảnh gallery, số đếm từng tab và phân trang.
  function renderGallery(data) {
    Object.entries(data.counts).forEach(([view, value]) => {
      const badge = $(`[data-count="${view}"]`);
      if (badge) badge.textContent = Number(value).toLocaleString("vi-VN");
    });
    const options = data.species.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("");
    $("#gallery-species-list").innerHTML = options;
    const filter = $("#gallery-filter");
    const selected = filter.value;
    filter.innerHTML = `<option value="">Tất cả</option>${options}`;
    filter.value = data.species.includes(selected) ? selected : "";

    const allowed = galleryActions[data.view];
    $$("[data-gallery-action]").forEach((button) => button.classList.toggle("is-hidden", !allowed.includes(button.dataset.galleryAction)));
    $("#gallery-select-page").checked = false;
    const statusLabel = { approved: "Đang dùng", pending: "Chờ duyệt mask", rejected: "Đã xóa / loại" };
    const showMask = data.view !== "active";
    $("#gallery-grid").classList.toggle("is-dense", !showMask);
    $("#gallery-grid").innerHTML = data.items.map((item) => `<article class="mask-review-card">
        <div class="mask-pair${showMask ? "" : " is-single"}"><figure><img src="${item.image_url}" alt="Ảnh ${escapeHtml(item.species)} #${item.image_id}" loading="lazy"><figcaption>Ảnh dùng tính đặc trưng</figcaption></figure>
        ${showMask ? `<figure class="transparent-preview"><img src="${item.cutout_url}" alt="Mask tách nền #${item.image_id}" loading="lazy"><figcaption>PNG tách nền</figcaption></figure>` : ""}</div>
        <label><input class="gallery-checkbox" type="checkbox" value="${item.image_id}"> ${escapeHtml(item.species)} · #${item.image_id}</label>
        <p>${statusLabel[item.quality_status] || item.quality_status}${item.uploaded ? " · thêm từ giao diện" : ""}</p>
      </article>`).join("") || `<p>${{ active: "Gallery chưa có ảnh đang dùng.", pending: "Không có ảnh nào chờ duyệt.", removed: "Chưa có ảnh bị xóa hoặc loại." }[data.view]}</p>`;
    $("#gallery-page").textContent = data.total ? `Trang ${Math.floor(data.offset / data.limit) + 1}/${Math.ceil(data.total / data.limit)} · ${data.total} ảnh` : "0 ảnh";
    $("#gallery-prev").disabled = data.offset === 0;
    $("#gallery-next").disabled = data.offset + data.limit >= data.total;
    window.FaunaMotion?.reveal($("#gallery-grid"));
  }

  $("#gallery-filter").addEventListener("change", () => { galleryState.offset = 0; refreshGallery(); });
  $("#gallery-select-page").addEventListener("change", (event) => {
    $$(".gallery-checkbox").forEach((checkbox) => checkbox.checked = event.target.checked);
  });
  $("#gallery-prev").addEventListener("click", () => { galleryState.offset = Math.max(0, galleryState.offset - galleryState.pageSize); refreshGallery(); });
  $("#gallery-next").addEventListener("click", () => { galleryState.offset += galleryState.pageSize; refreshGallery(); });
  $$("[data-gallery-action]").forEach((button) => button.addEventListener("click", async () => {
    const action = button.dataset.galleryAction;
    const ids = $$(".gallery-checkbox:checked").map((checkbox) => Number(checkbox.value));
    if (!ids.length) return showToast("Chọn ảnh trước", "Đánh dấu các ảnh muốn thao tác.");
    if (action === "remove" && !confirm(`Xóa ${ids.length} ảnh khỏi gallery? Ảnh không bị mất và có thể khôi phục ở tab Đã xóa / loại.`)) return;
    try {
      await processingRequest(apiUrl("/api/gallery/update"), { image_ids: ids, action });
      showToast(...galleryActionText[action]);
      await refreshGallery();
      refreshDashboard(false);
    } catch (error) { showToast("Không cập nhật được", error.message, true); }
  }));

  // Quét thư mục ảnh gốc: ảnh chép tay vào images512/<loài>/ hiện ở đây để nhập vào gallery.
  let galleryScanning = false;
  // Bật nút nhập khi có ảnh quét mới được chọn và không đang xử lý.
  function updateScanImportButton() {
    $("#gallery-scan-import").disabled = galleryScanning || !$$(".gallery-scan-checkbox:checked").length;
  }

  // Gọi API quét thư mục nguồn để tìm ảnh mới chưa nhập gallery.
  async function scanGalleryFolder(showFeedback = false) {
    const button = $("#gallery-scan-button");
    button.disabled = true;
    $("#gallery-scan-summary").textContent = "Đang quét…";
    try {
      const response = await fetch(apiUrl("/api/gallery/scan"));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không quét được thư mục");
      renderScan(data);
      if (showFeedback) showToast("Đã quét thư mục", data.total ? `Tìm thấy ${data.total} ảnh mới.` : "Không có ảnh mới.");
    } catch (error) {
      $("#gallery-scan-summary").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  // Hiển thị ảnh quét được kèm trạng thái và cho chọn để nhập.
  function renderScan(data) {
    $("#gallery-scan-folder").textContent = data.folder;
    const ready = data.items.filter((item) => item.status === "new").length;
    $("#gallery-scan-summary").textContent = data.total
      ? `${data.total} ảnh mới · ${ready} ảnh nhập được${data.total > data.items.length ? ` · đang hiện ${data.items.length} ảnh đầu` : ""}`
      : "Không có ảnh mới trong thư mục";
    $("#gallery-scan-select").checked = false;
    const statusText = { new: "Ảnh mới", duplicate: "Trùng ảnh đã có", invalid: "Không đọc được" };
    $("#gallery-scan-grid").innerHTML = data.items.map((item) => `<article class="mask-review-card scan-card" data-status="${item.status}">
        <div class="mask-pair is-single"><figure><img src="${item.preview_url}" alt="${escapeHtml(item.filename)}" loading="lazy"></figure></div>
        <label><input class="gallery-scan-checkbox" type="checkbox" value="${escapeHtml(item.path)}" ${item.status === "new" ? "" : "disabled"}> ${escapeHtml(item.species || "Chưa rõ loài")}</label>
        <p>${item.message ? escapeHtml(item.message) : (statusText[item.status] || item.status)}</p>
        <small title="${escapeHtml(item.path)}">${escapeHtml(item.filename)}</small>
      </article>`).join("");
    updateScanImportButton();
  }

  $("#gallery-scan-button").addEventListener("click", () => scanGalleryFolder(true));
  $("#gallery-scan-select").addEventListener("change", (event) => {
    $$(".gallery-scan-checkbox:not(:disabled)").forEach((checkbox) => checkbox.checked = event.target.checked);
    updateScanImportButton();
  });
  $("#gallery-scan-grid").addEventListener("change", updateScanImportButton);
  $("#gallery-scan-import").addEventListener("click", async () => {
    const paths = $$(".gallery-scan-checkbox:checked").map((checkbox) => checkbox.value);
    if (!paths.length) return;
    const button = $("#gallery-scan-import");
    galleryScanning = true;
    button.classList.add("is-loading");
    updateScanImportButton();
    const added = [];
    const errors = [];
    try {
      for (let start = 0; start < paths.length; start += galleryUploadBatch) {
        const batch = paths.slice(start, start + galleryUploadBatch);
        $("#gallery-scan-progress").textContent = `Đang nhập ${Math.min(start + batch.length, paths.length)}/${paths.length} ảnh…`;
        const data = await processingRequest(apiUrl("/api/gallery/scan/import"), { paths: batch, species: $("#gallery-species").value.trim() || null });
        added.push(...data.added);
        errors.push(...data.errors);
      }
    } catch (error) {
      errors.push({ filename: "Yêu cầu", message: error.message });
    } finally {
      galleryScanning = false;
      button.classList.remove("is-loading");
      $("#gallery-scan-errors").innerHTML = errors.map((item) => `<div class="warning-item">${escapeHtml(item.filename)}: ${escapeHtml(item.message)}</div>`).join("");
      if (added.length) {
        showToast("Đã nhập ảnh từ thư mục", `${added.length} ảnh đang chờ duyệt mask${errors.length ? ` · ${errors.length} ảnh lỗi` : ""}.`);
        selectGalleryView("pending");
      } else if (errors.length) {
        showToast("Không nhập được ảnh", `${errors.length} ảnh lỗi, xem chi tiết bên dưới.`, true);
      }
      await scanGalleryFolder();
    }
  });

  // ------------------------------------------------------------------ Pipeline chuẩn hóa ảnh
  const norm = { file: null, width: 0, height: 0, url: null, running: false, lastCrop: null };
  const normCropInputs = ["x", "y", "size"].map((key) => $(`#norm-crop-${key}`));

  // Nạp danh sách loài vào gợi ý nhập liệu ở trang chuẩn hóa.
  async function loadSpeciesList() {
    try {
      const response = await fetch(apiUrl("/api/gallery?limit=1"));
      const data = await response.json();
      if (response.ok) $("#gallery-species-list").innerHTML = data.species.map((name) => `<option value="${escapeHtml(name)}">`).join("");
    } catch (error) { /* danh sách gợi ý loài không bắt buộc */ }
  }

  // Trả về vùng crop hiện tại hoặc null nếu không bật cắt.
  function normCrop() {
    if (!$("#norm-use-crop").checked) return null;
    return { x: Number($("#norm-crop-x").value), y: Number($("#norm-crop-y").value), size: Number($("#norm-crop-size").value) };
  }

  // Định vị khung cắt trên ảnh xem trước ở trang chuẩn hóa.
  function updateNormFrame() {
    const frame = $("#norm-crop-frame");
    const crop = normCrop();
    if (!crop || !norm.width) { frame.classList.add("is-hidden"); return; }
    const image = $("#norm-preview");
    const imageRect = image.getBoundingClientRect();
    const wrapRect = $("#norm-preview-wrap").getBoundingClientRect();
    const scale = Math.min(imageRect.width / norm.width, imageRect.height / norm.height);
    const insetX = (imageRect.width - norm.width * scale) / 2;
    const insetY = (imageRect.height - norm.height * scale) / 2;
    Object.assign(frame.style, {
      left: `${crop.x * scale + imageRect.left - wrapRect.left + insetX}px`,
      top: `${crop.y * scale + imageRect.top - wrapRect.top + insetY}px`,
      width: `${crop.size * scale}px`, height: `${crop.size * scale}px`,
    });
    frame.classList.remove("is-hidden");
  }

  // Giới hạn giá trị crop chuẩn hóa và làm mới khung cắt.
  function updateNormRanges() {
    const size = Number($("#norm-crop-size").value);
    const x = $("#norm-crop-x");
    const y = $("#norm-crop-y");
    x.max = String(Math.max(0, norm.width - size));
    y.max = String(Math.max(0, norm.height - size));
    x.value = String(Math.min(Number(x.value), Number(x.max)));
    y.value = String(Math.min(Number(y.value), Number(y.max)));
    $("#norm-crop-x-output").textContent = x.value;
    $("#norm-crop-y-output").textContent = y.value;
    $("#norm-crop-size-output").textContent = `${size}px`;
    normCropInputs.forEach(updateRangeFill);
    updateNormFrame();
  }

  // Kiểm tra và nạp ảnh vào trang chuẩn hóa kèm xem trước.
  function selectNormFile(file) {
    if (!file) return;
    if (!/^image\/(jpeg|png|webp)$/.test(file.type) || file.size > 20 * 1024 * 1024) {
      showToast("Tệp không hợp lệ", "Hãy chọn ảnh JPG, PNG hoặc WebP tối đa 20 MB.", true);
      return;
    }
    if (norm.url) URL.revokeObjectURL(norm.url);
    norm.file = file;
    norm.url = URL.createObjectURL(file);
    const image = $("#norm-preview");
    image.onload = () => {
      norm.width = image.naturalWidth;
      norm.height = image.naturalHeight;
      const side = Math.min(norm.width, norm.height);
      $("#norm-crop-size").max = String(side);
      $("#norm-crop-size").value = String(side);
      $("#norm-crop-x").value = String(Math.floor((norm.width - side) / 2));
      $("#norm-crop-y").value = String(Math.floor((norm.height - side) / 2));
      $("#norm-meta").textContent = `${file.name} · ${norm.width}×${norm.height}`;
      $("#norm-preview-wrap").classList.remove("is-hidden");
      $("#norm-upload").classList.add("is-hidden");
      $("#norm-run").disabled = false;
      $("#norm-save").classList.add("is-hidden");
      updateNormRanges();
    };
    image.onerror = () => showToast("Không đọc được ảnh", "Tệp có thể bị hỏng.", true);
    image.src = norm.url;
  }

  const normUpload = $("#norm-upload");
  ["dragenter", "dragover"].forEach((name) => normUpload.addEventListener(name, (event) => { event.preventDefault(); normUpload.classList.add("is-dragging"); }));
  ["dragleave", "drop"].forEach((name) => normUpload.addEventListener(name, (event) => { event.preventDefault(); normUpload.classList.remove("is-dragging"); }));
  normUpload.addEventListener("drop", (event) => selectNormFile(event.dataTransfer.files[0]));
  $("#norm-input").addEventListener("change", (event) => selectNormFile(event.target.files[0]));
  $("#norm-preview-wrap").addEventListener("click", () => $("#norm-input").click());
  $("#norm-use-crop").addEventListener("change", (event) => {
    $("#norm-crop-controls").classList.toggle("is-disabled", !event.target.checked);
    updateNormFrame();
  });
  normCropInputs.forEach((input) => input.addEventListener("input", updateNormRanges));
  window.addEventListener("resize", updateNormFrame);

  // Tạo FormData chứa tham số crop cho yêu cầu chuẩn hóa.
  function normPayload() {
    const payload = new FormData();
    const crop = normCrop();
    payload.append("use_crop", String(Boolean(crop)));
    if (crop) {
      payload.append("crop_x", crop.x);
      payload.append("crop_y", crop.y);
      payload.append("crop_size", crop.size);
    }
    return payload;
  }

  // Hiển thị các bước pipeline chuẩn hóa kèm ảnh và thông số.
  function renderNormSteps(data) {
    const labels = { width: "rộng", height: "cao", x: "x", y: "y", size: "cạnh", sha256: "SHA-256", coverage: "giữ lại %", soft_edge: "biên mềm %" };
    $("#norm-steps").innerHTML = `<div class="norm-flow">${data.steps.map((step, index) => `
      <article class="norm-step${step.key === "segment" ? " transparent-preview" : ""}">
        <span class="norm-index">${index + 1}</span>
        <img src="${step.image}" alt="${escapeHtml(step.title)}">
        <h3>${escapeHtml(step.title)}</h3>
        <p>${escapeHtml(step.description)}</p>
        <dl>${Object.entries(step.meta).filter(([key]) => key !== "ms").map(([key, value]) => `<div><dt>${labels[key] || key}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}
          <div><dt>thời gian</dt><dd>${formatNumber(step.meta.ms)} ms</dd></div></dl>
      </article>`).join("")}</div>`;
    $("#norm-summary").textContent = `Ảnh ${data.original.width}×${data.original.height} · vùng cắt (${data.crop.x}, ${data.crop.y}) cạnh ${data.crop.size}px · tổng ${formatNumber(data.total_ms)} ms`;
    window.FaunaMotion?.reveal($("#norm-steps"));
  }

  $("#norm-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!norm.file || norm.running) return;
    const button = $("#norm-run");
    norm.running = true;
    button.classList.add("is-loading");
    button.disabled = true;
    try {
      const payload = normPayload();
      payload.append("image", norm.file);
      const response = await fetch(apiUrl("/api/normalize"), { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không chuẩn hóa được ảnh");
      norm.lastCrop = normCrop();
      renderNormSteps(data);
      $("#norm-save").classList.remove("is-hidden");
    } catch (error) {
      showToast("Không chạy được pipeline", error.message, true);
    } finally {
      norm.running = false;
      button.classList.remove("is-loading");
      button.disabled = !norm.file;
    }
  });

  $("#norm-add").addEventListener("click", async () => {
    const species = $("#norm-species").value.trim();
    if (!species) return showToast("Thiếu tên loài", "Nhập hoặc chọn tên loài trước khi thêm.", true);
    if (JSON.stringify(normCrop()) !== JSON.stringify(norm.lastCrop)) {
      return showToast("Vùng cắt đã đổi", "Chạy lại pipeline để xem kết quả với vùng cắt mới trước khi thêm.", true);
    }
    const button = $("#norm-add");
    button.disabled = true;
    try {
      const payload = normPayload();
      payload.append("species", species);
      payload.append("images", norm.file, norm.file.name);
      const response = await fetch(apiUrl("/api/gallery/images"), { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không thêm được ảnh");
      if (data.errors.length) throw new Error(data.errors[0].message);
      showToast("Đã thêm vào gallery", "Ảnh đang chờ duyệt ở trang Quản lý gallery.");
    } catch (error) {
      showToast("Không thêm được ảnh", error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  const initialView = location.hash.slice(1);
  activateView(pageNames[initialView] ? initialView : "search", false);
  renderStats(state.stats);
  refreshDashboard(false);
})();
