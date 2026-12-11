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
    gallery: "Quản lý gallery",
    history: "Lịch sử truy vấn",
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
    if (name === "history") refreshDashboard();
    galleryScanActive = name === "gallery";
    clearTimeout(galleryScanTimer);
    if (galleryScanActive) {
      refreshGallery();
      scanGalleryFolder();
      if ($("#gallery-batch").open) refreshProcessing();
    }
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
    const preview = item.image
      ? `<img src="${escapeHtml(item.image)}" alt="Kết quả hạng ${item.rank}: ${escapeHtml(item.species_name)}" loading="lazy">`
      : '<div class="result-image-unavailable">Ảnh không khả dụng</div>';
    return `<article class="result-card">
      <span class="rank-badge">#${item.rank}</span>
      ${preview}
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
      renderHistory(data.history);
      updateSearchButton();
      if (showFeedback) showToast("Đã làm mới", "Lịch sử đã được cập nhật.");
    } catch (error) {
      if (showFeedback) showToast("Không thể làm mới", error.message, true);
    }
  }

  // Liệt kê lịch sử truy vấn kèm thời gian và số ứng viên.
  function renderHistory(rows) {
    $("#history-count").textContent = `${rows.length} bản ghi`;
    $("#history-list").innerHTML = rows.length ? rows.map((row) => {
      // SQLite CURRENT_TIMESTAMP is UTC but has no timezone suffix.
      const timestamp = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(row.created_at)
        ? `${row.created_at.replace(" ", "T")}Z` : row.created_at;
      const date = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" }).format(new Date(timestamp));
      return `<button class="history-item" type="button" data-query-id="${row.query_id}"><span class="history-icon">#${row.query_id}</span><span><strong>Lượt tìm kiếm</strong><small>${date}</small></span><small>${formatNumber(row.duration_ms)} ms</small></button>`;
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
  let processingBusy = false;
  let processingPoll = null;

  // Gửi yêu cầu POST JSON và trả về dữ liệu hoặc ném lỗi.
  async function postJson(url, body) {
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
    const total = Math.max(Number(job?.total) || 0, 0);
    const completed = Math.min(Math.max(Number(job?.completed) || 0, 0), total);
    $("#processing-job").textContent = job ? (phases[job.phase] || "Xử lý ảnh")
      : "Chọn một thao tác ở trên để bắt đầu. Ảnh đã xử lý được giữ lại.";
    if (job?.status === "completed" && !total && !job.result?.segmentation?.succeeded) {
      $("#processing-job").textContent = "Không có ảnh cần xử lý ở bước này.";
    }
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

  // Theo dõi tác vụ hàng loạt và làm mới danh sách ảnh khi tác vụ kết thúc.
  async function refreshProcessing() {
    clearTimeout(processingPoll);
    try {
      const response = await fetch(apiUrl("/api/processing"));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không đọc được trạng thái");
      const finished = processingBusy && !data.busy;
      processingBusy = data.busy;
      $("#gallery-batch").classList.toggle("is-processing", data.busy);
      renderProcessingStatus(data);
      renderProcessingNotice(data.job);
      $$("[data-processing-action]").forEach((button) => {
        button.disabled = data.busy || !data.total ||
          (button.dataset.processingAction === "extract_features" && !data.cutouts);
      });
      $("#processing-cancel").disabled = !data.busy;
      const scope = $("#processing-scope");
      scope.disabled = data.busy;
      $("#processing-scope option[value='5']").disabled = data.total < 5;
      if (data.total < 5) scope.value = "";
      if (data.busy) processingPoll = setTimeout(refreshProcessing, 1800);
      if (finished) {
        refreshGallery();
        refreshDashboard(false);
      }
    } catch (error) {
      $("#processing-job").textContent = error.message;
      $("#processing-job-status").textContent = "Không tải được trạng thái";
      $("#processing-job-status").dataset.state = "failed";
      if (processingBusy) processingPoll = setTimeout(refreshProcessing, 3000);
    }
  }

  $("#gallery-batch").addEventListener("toggle", (event) => {
    if (event.currentTarget.open) refreshProcessing();
  });

  $$("[data-processing-action]").forEach((button) => button.addEventListener("click", async () => {
    try {
      $$("[data-processing-action]").forEach((item) => item.disabled = true);
      const value = $("#processing-scope").value;
      await postJson(apiUrl("/api/processing"), { action: button.dataset.processingAction, limit: value ? Number(value) : null });
      processingBusy = true;
      await refreshProcessing();
    } catch (error) { showToast("Không chạy được", error.message, true); refreshProcessing(); }
  }));
  $("#processing-cancel").addEventListener("click", async () => {
    try { await postJson(apiUrl("/api/processing/cancel"), {}); refreshProcessing(); }
    catch (error) { showToast("Không dừng được", error.message, true); }
  });
  // ------------------------------------------------------------------ Quản lý gallery
  const galleryState = { view: "active", offset: 0, pageSize: 24 };
  const galleryImportBatch = 5;
  const galleryActions = { active: ["remove"], pending: ["approve", "reject"], removed: ["restore"] };
  const galleryActionText = {
    approve: ["Đã đưa ảnh vào gallery", "Ảnh sẽ xuất hiện trong kết quả tìm kiếm."],
    reject: ["Đã loại ảnh", "Ảnh nằm trong tab Đã xóa / loại và không dùng để tìm kiếm."],
    remove: ["Đã xóa khỏi gallery", "Có thể khôi phục ở tab Đã xóa / loại."],
    restore: ["Đã khôi phục ảnh", "Ảnh được dùng lại để tìm kiếm."],
  };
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
  let galleryRequest = 0;
  async function refreshGallery() {
    const request = ++galleryRequest;
    const species = $("#gallery-filter").value;
    const query = `/api/gallery?view=${galleryState.view}&offset=${galleryState.offset}&limit=${galleryState.pageSize}${species ? `&species=${encodeURIComponent(species)}` : ""}`;
    try {
      const response = await fetch(apiUrl(query));
      const data = await response.json();
      if (request !== galleryRequest) return;
      if (!response.ok) throw new Error(data.error?.message || "Không tải được gallery");
      const lastOffset = Math.max(0, Math.ceil(data.total / data.limit) - 1) * data.limit;
      if (data.offset > lastOffset) {
        galleryState.offset = lastOffset;
        return refreshGallery();
      }
      renderGallery(data);
    } catch (error) {
      if (request === galleryRequest) $("#gallery-grid").innerHTML = `<p>${escapeHtml(error.message)}</p>`;
    }
  }

  // Hiển thị lưới ảnh gallery, số đếm từng tab và phân trang.
  function renderGallery(data) {
    Object.entries(data.counts).forEach(([view, value]) => {
      const badge = $(`[data-count="${view}"]`);
      if (badge) badge.textContent = Number(value).toLocaleString("vi-VN");
    });
    const options = data.species.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("");
    const filter = $("#gallery-filter");
    const selected = filter.value;
    filter.innerHTML = `<option value="">Tất cả</option>${options}`;
    filter.value = data.species.includes(selected) ? selected : "";

    const allowed = galleryActions[data.view];
    $$("[data-gallery-action]").forEach((button) => button.classList.toggle("is-hidden", !allowed.includes(button.dataset.galleryAction)));
    $("#gallery-select-page").checked = false;
    const statusLabel = { approved: "Đang dùng", pending: "Chờ duyệt", rejected: "Đã loại", removed: "Đã xóa" };
    const showMask = data.view !== "active";
    $("#gallery-grid").classList.toggle("is-dense", !showMask);
    $("#gallery-grid").innerHTML = data.items.map((item) => `<article class="mask-review-card">
        <div class="mask-pair${showMask ? "" : " is-single"}"><figure><img src="${item.image_url}" alt="Ảnh ${escapeHtml(item.species)} #${item.image_id}" loading="lazy"><figcaption>${item.cutout_url ? "Ảnh dùng tính đặc trưng" : "Ảnh nguồn"}</figcaption></figure>
        ${showMask ? `<figure class="transparent-preview">${item.cutout_url ? `<img src="${item.cutout_url}" alt="Mask tách nền #${item.image_id}" loading="lazy">` : "<p>Chưa tách nền</p>"}<figcaption>PNG tách nền</figcaption></figure>` : ""}</div>
        <label><input class="gallery-checkbox" type="checkbox" value="${item.image_id}"> ${escapeHtml(item.species)} · #${item.image_id}</label>
        <p>${item.quality_status === "pending" && !item.ready ? "Chờ xử lý ảnh" : statusLabel[item.quality_status] || item.quality_status}</p>
      </article>`).join("") || `<p>${{ active: "Gallery chưa có ảnh đang dùng.", pending: "Không có ảnh nào chờ duyệt.", removed: "Chưa có ảnh bị xóa hoặc loại." }[data.view]}</p>`;
    const pageCount = Math.ceil(data.total / data.limit);
    const pageSelect = $("#gallery-page-select");
    pageSelect.innerHTML = pageCount
      ? Array.from({ length: pageCount }, (_, index) => `<option value="${index * data.limit}">${index + 1}</option>`).join("")
      : '<option value="0">—</option>';
    pageSelect.value = String(data.offset);
    pageSelect.disabled = pageCount < 2;
    $("#gallery-page").textContent = pageCount ? `/ ${pageCount} · ${data.total} ảnh` : "0 ảnh";
    $("#gallery-prev").disabled = data.offset === 0;
    $("#gallery-next").disabled = data.offset + data.limit >= data.total;
    window.FaunaMotion?.reveal($("#gallery-grid"));
  }

  $("#gallery-filter").addEventListener("change", () => { galleryState.offset = 0; refreshGallery(); });
  $("#gallery-page-select").addEventListener("change", (event) => {
    galleryState.offset = Number(event.target.value);
    refreshGallery();
  });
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
      await postJson(apiUrl("/api/gallery/update"), { image_ids: ids, action });
      showToast(...galleryActionText[action]);
      await refreshGallery();
      refreshDashboard(false);
    } catch (error) { showToast("Không cập nhật được", error.message, true); }
  }));

  let galleryScanActive = false;
  let galleryScanTimer;
  let scanInFlight = false;
  let galleryImporting = false;
  let lastScanItems;
  const galleryScanInterval = 10000;

  function updateScanImportButton() {
    $("#gallery-scan-import").disabled = galleryImporting || !$$(".gallery-scan-checkbox:checked").length;
  }

  async function scanGalleryFolder() {
    clearTimeout(galleryScanTimer);
    if (!galleryScanActive || galleryImporting || scanInFlight) return;
    if (document.hidden) {
      galleryScanTimer = setTimeout(scanGalleryFolder, galleryScanInterval);
      return;
    }
    scanInFlight = true;
    try {
      const response = await fetch(apiUrl("/api/gallery/scan"), { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Không quét được thư mục");
      if (galleryScanActive && !galleryImporting) renderScan(data);
    } catch (error) {
      if (galleryScanActive && !galleryImporting) $("#gallery-scan-summary").textContent = error.message;
    } finally {
      scanInFlight = false;
      if (galleryScanActive && !galleryImporting) {
        galleryScanTimer = setTimeout(scanGalleryFolder, galleryScanInterval);
      }
    }
  }

  // Hiển thị ảnh quét được kèm trạng thái và cho chọn để nhập.
  function renderScan(data) {
    $("#gallery-scan-folder").textContent = data.folder;
    const ready = data.items.filter((item) => item.status === "new").length;
    $("#gallery-scan-summary").textContent = data.total
      ? `${data.total} ảnh mới · ${ready} ảnh nhập được${data.total > data.items.length ? ` · đang hiện ${data.items.length} ảnh đầu` : ""}`
      : "Không có ảnh mới trong thư mục";
    const signature = JSON.stringify(data.items);
    if (signature === lastScanItems) return;
    lastScanItems = signature;
    const selected = new Set($$(".gallery-scan-checkbox:checked").map((checkbox) => checkbox.value));
    $("#gallery-scan-select").checked = false;
    const statusText = { new: "Ảnh mới", duplicate: "Trùng ảnh đã có", invalid: "Không đọc được" };
    $("#gallery-scan-grid").innerHTML = data.items.map((item) => `<article class="mask-review-card scan-card" data-status="${item.status}">
        <div class="mask-pair is-single"><figure><img src="${item.preview_url}" alt="${escapeHtml(item.filename)}" loading="lazy"></figure></div>
        <label><input class="gallery-scan-checkbox" type="checkbox" value="${escapeHtml(item.path)}" ${item.status !== "new" ? "disabled" : selected.has(item.path) ? "checked" : ""}> ${escapeHtml(item.species || "Chưa rõ loài")}</label>
        <p>${item.message ? escapeHtml(item.message) : (statusText[item.status] || item.status)}</p>
        <small title="${escapeHtml(item.path)}">${escapeHtml(item.filename)}</small>
      </article>`).join("");
    updateScanImportButton();
  }

  $("#gallery-scan-select").addEventListener("change", (event) => {
    $$(".gallery-scan-checkbox:not(:disabled)").forEach((checkbox) => checkbox.checked = event.target.checked);
    updateScanImportButton();
  });
  $("#gallery-scan-grid").addEventListener("change", updateScanImportButton);
  $("#gallery-scan-import").addEventListener("click", async () => {
    const paths = $$(".gallery-scan-checkbox:checked").map((checkbox) => checkbox.value);
    if (!paths.length || galleryImporting) return;
    const button = $("#gallery-scan-import");
    galleryImporting = true;
    button.classList.add("is-loading");
    updateScanImportButton();
    const added = [];
    const errors = [];
    try {
      for (let start = 0; start < paths.length; start += galleryImportBatch) {
        const batch = paths.slice(start, start + galleryImportBatch);
        $("#gallery-scan-progress").textContent = `Đang nhập ${Math.min(start + batch.length, paths.length)}/${paths.length} ảnh…`;
        const data = await postJson(apiUrl("/api/gallery/scan/import"), { paths: batch });
        added.push(...data.added);
        errors.push(...data.errors);
      }
    } catch (error) {
      errors.push({ filename: "Yêu cầu", message: error.message });
    } finally {
      galleryImporting = false;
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

  const initialView = location.hash.slice(1);
  activateView(pageNames[initialView] ? initialView : "search", false);
  refreshDashboard(false);
})();
