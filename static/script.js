// === State ===
let currentMode = "job_seeker";
let barChart = null;
let radarChart = null;
let lastMatchResult = null;

const DIM_COLORS = ["#4A90D9", "#06B6D4", "#22C55E", "#8B5CF6"];
const DIM_LABELS = ["技能匹配", "经验匹配", "教育匹配", "项目匹配"];
const DIM_KEYS = ["skill_match", "experience_match", "education_match", "project_match"];
const DIM_ID = ["skill", "exp", "edu", "proj"];

// === Init ===
document.addEventListener("DOMContentLoaded", () => {
  initCharCounts();
  checkApiKey();
  loadHistory();
});

// === Mode Switch ===
document.querySelectorAll(".mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document
      .querySelectorAll(".mode-btn")
      .forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    currentMode = btn.dataset.mode;
  });
});

// === Char Counters ===
function initCharCounts() {
  ["jd-text", "resume-text"].forEach((id) => {
    const el = document.getElementById(id);
    el.addEventListener("input", () => updateCharCount(id));
  });
}

function updateCharCount(textareaId) {
  const el = document.getElementById(textareaId);
  const len = el.value.length;
  const countId = textareaId === "jd-text" ? "jd-count" : "resume-count";
  const max = textareaId === "jd-text" ? 3000 : 5000;
  const countEl = document.getElementById(countId);

  countEl.textContent = `${len} / ${max}`;
  countEl.classList.remove("warn", "error");
  if (len > max) countEl.classList.add("error");
  else if (len > max * 0.9) countEl.classList.add("warn");
}

// === File Upload ===
function handleFileUpload(input, targetId) {
  var file = input.files[0];
  if (!file) return;

  // File size check (10MB)
  if (file.size > 10 * 1024 * 1024) {
    showError("文件过大（超过10MB），请精简后上传");
    input.value = "";
    return;
  }

  var ext = file.name.split(".").pop().toLowerCase();
  if (ext !== "txt" && ext !== "pdf") {
    showError("不支持的文件格式（." + ext + "），请上传 .txt 或 .pdf 文件");
    input.value = "";
    return;
  }

  if (ext === "pdf") {
    uploadAndParsePDF(file, targetId);
    input.value = "";
    return;
  }

  // TXT: client-side encoding detection
  var reader = new FileReader();
  reader.onload = function (e) {
    var buffer = new Uint8Array(e.target.result);
    var text = "";

    if (buffer.length >= 3 && buffer[0] === 0xEF && buffer[1] === 0xBB && buffer[2] === 0xBF) {
      text = decodeWith("utf-8", buffer.slice(3));
    } else if (buffer.length >= 2 && buffer[0] === 0xFF && buffer[1] === 0xFE) {
      text = decodeWith("utf-16le", buffer.slice(2));
    } else if (buffer.length >= 2 && buffer[0] === 0xFE && buffer[1] === 0xFF) {
      text = decodeWith("utf-16be", buffer.slice(2));
    } else {
      text = decodeWith("utf-8", buffer);
      if (hasReplacements(text)) {
        var gbkText = tryDecode(buffer, ["gb18030", "gbk", "gb2312"]);
        if (gbkText !== null && !hasReplacements(gbkText)) {
          text = gbkText;
        }
      }
    }

    if (!text.trim()) {
      showError("文件内容为空，请检查文件（提示：确保文件是纯文本格式，不是Word或PDF）");
      input.value = "";
      return;
    }

    document.getElementById(targetId).value = text;
    updateCharCount(targetId);
  };
  reader.onerror = function () {
    showError("文件读取失败，请确认文件未损坏，可尝试用记事本打开后复制粘贴内容");
  };
  reader.readAsArrayBuffer(file);
  input.value = "";
}

function uploadAndParsePDF(file, targetId) {
  var formData = new FormData();
  formData.append("file", file);

  // Show loading
  var loading = document.getElementById("loading");
  var loadingText = document.getElementById("loading-text");
  loading.style.display = "block";
  loadingText.textContent = "正在解析PDF文件...";
  document.getElementById("match-btn").disabled = true;

  fetch("/api/parse-file", {
    method: "POST",
    body: formData,
  })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      loading.style.display = "none";
      document.getElementById("match-btn").disabled = false;
      if (data.error) {
        showError(data.error);
        return;
      }
      document.getElementById(targetId).value = data.text;
      updateCharCount(targetId);
    })
    .catch(function () {
      loading.style.display = "none";
      document.getElementById("match-btn").disabled = false;
      showError("PDF解析失败，请检查网络或尝试粘贴文字");
    });
}

function decodeWith(encoding, buffer) {
  try {
    return new TextDecoder(encoding).decode(buffer);
  } catch (e) {
    return "";
  }
}

function tryDecode(buffer, encodings) {
  for (var i = 0; i < encodings.length; i++) {
    try {
      var result = new TextDecoder(encodings[i]).decode(buffer);
      return result;
    } catch (e) {
      continue;
    }
  }
  return null;
}

function hasReplacements(text) {
  // Check for U+FFFD replacement characters indicating encoding mismatch
  return text.indexOf("�") !== -1;
}

function clearInput(type) {
  document.getElementById(`${type}-text`).value = "";
  document.getElementById(`${type}-file`).value = "";
  updateCharCount(`${type}-text`);
}

// === API Key ===
function checkApiKey() {
  fetch("/api/config")
    .then((r) => r.json())
    .then((data) => {
      if (!data.has_api_key) {
        showApiKeyModal();
      }
    })
    .catch(() => {});
}

function showApiKeyModal() {
  document.getElementById("api-modal").style.display = "flex";
  document.getElementById("api-key-input").value = "";
  document.getElementById("api-key-msg").style.display = "none";
}

function closeApiKeyModal() {
  document.getElementById("api-modal").style.display = "none";
}

function saveApiKey() {
  const key = document.getElementById("api-key-input").value.trim();
  const msg = document.getElementById("api-key-msg");

  if (!key) {
    msg.style.display = "block";
    msg.className = "modal-msg error";
    msg.textContent = "请输入 API Key";
    return;
  }

  if (!key.startsWith("sk-")) {
    msg.style.display = "block";
    msg.className = "modal-msg error";
    msg.textContent = "API Key 格式不正确，应以 sk- 开头";
    return;
  }

  fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: key }),
  })
    .then((r) => r.json())
    .then((data) => {
      if (data.error) {
        msg.style.display = "block";
        msg.className = "modal-msg error";
        msg.textContent = data.error;
      } else {
        msg.style.display = "block";
        msg.className = "modal-msg success";
        msg.textContent = "API Key 保存成功";
        setTimeout(closeApiKeyModal, 1200);
        document.getElementById("api-key-banner").style.display = "none";
      }
    })
    .catch(() => {
      msg.style.display = "block";
      msg.className = "modal-msg error";
      msg.textContent = "保存失败，请检查网络";
    });
}

// === Text Validation & Cleaning ===
function cleanText(text) {
  return text
    .replace(/[​-‍﻿‪-‮⁠-⁤­͏᠎⠀￼]/g, "")
    .replace(/\r\n/g, "\n")
    .replace(/\n{4,}/g, "\n\n\n")
    .replace(/[ \t]{3,}/g, "  ")
    .trim();
}

function calcMeaningfulRatio(text) {
  var cjk = text.match(/[一-鿿]/g) || [];
  var words = text.match(/[a-zA-Z]+/g) || [];
  var digits = text.match(/\d+/g) || [];
  var meaningful = cjk.length + words.length + digits.length;
  var total = text.replace(/\s/g, "").length || 1;
  return meaningful / Math.max(total / 2, 1);
}

function isValidText(text) {
  if (!text) return { ok: false, msg: "请填写完整内容后再提交" };
  var cleaned = cleanText(text);
  if (!cleaned) return { ok: false, msg: "内容无效，请填写正规文字信息" };
  var ratio = calcMeaningfulRatio(cleaned);
  if (ratio < 0.15 && cleaned.length > 50) return { ok: false, msg: "内容无效，请填写正规文字信息" };
  var letters = (cleaned.match(/[a-zA-Z一-鿿]/g) || []).length;
  if (letters < 5 && cleaned.length > 30) return { ok: false, msg: "内容无效，请填写正规文字信息" };
  return { ok: true, text: cleaned };
}

// === Match ===
function startMatch() {
  var jdRaw = document.getElementById("jd-text").value;
  var resumeRaw = document.getElementById("resume-text").value;

  // Validate & clean
  var jdCheck = isValidText(jdRaw);
  if (!jdCheck.ok) return showError("岗位JD：" + jdCheck.msg);
  var resumeCheck = isValidText(resumeRaw);
  if (!resumeCheck.ok) return showError("简历：" + resumeCheck.msg);

  var jdText = jdCheck.text;
  var resumeText = resumeCheck.text;

  // Length validation
  if (jdText.length < 200) return showError("JD内容过短，请补充完整岗位职责与要求");
  if (jdText.length > 3000) return showError("JD内容过长，请精简至3000字以内");
  if (resumeText.length < 200) return showError("简历内容过短，请补充完整经历信息");
  if (resumeText.length > 5000) return showError("简历内容过长，请精简至5000字以内");

  // Hide previous results & error
  document.getElementById("results").style.display = "none";
  document.getElementById("error-msg").style.display = "none";

  // Show loading
  const loading = document.getElementById("loading");
  const loadingText = document.getElementById("loading-text");
  loading.style.display = "block";
  document.getElementById("match-btn").disabled = true;

  const phases = [
    "正在解析岗位要求...",
    "正在解析候选人简历...",
    "正在进行AI四维匹配分析...",
    "正在生成匹配报告...",
  ];
  let phaseIdx = 0;
  loadingText.textContent = phases[0];
  const phaseInterval = setInterval(() => {
    phaseIdx = Math.min(phaseIdx + 1, phases.length - 1);
    loadingText.textContent = phases[phaseIdx];
  }, 2000);

  function _doRequest() {
    fetch("/api/match", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        jd_text: jdText,
        resume_text: resumeText,
        mode: currentMode,
      }),
    })
      .then((r) => r.json())
      .then((data) => {
        if (data.queued) {
          clearInterval(phaseInterval);
          loadingText.textContent = data.message;
          setTimeout(_doRequest, 3000);
          return;
        }

        clearInterval(phaseInterval);
        loading.style.display = "none";
        document.getElementById("match-btn").disabled = false;

        if (data.error) {
          if (data.error.includes("API Key")) {
            showError("请先配置 DeepSeek API Key");
            showApiKeyModal();
          } else {
            showError(data.error);
          }
          return;
        }

        lastMatchResult = data;
        renderResults(data);
        document.getElementById("results").scrollIntoView({ behavior: "smooth" });
      })
      .catch((err) => {
        clearInterval(phaseInterval);
        loading.style.display = "none";
        document.getElementById("match-btn").disabled = false;
        showError("网络异常，请检查网络后重新尝试");
      });
  }

  _doRequest();
}

function renderResults(data) {
  const mm = data.match_result.matching_matrix;
  const jd = data.jd_parsed;
  const resume = data.resume_parsed;

  // Summary
  document.getElementById("r-job-title").textContent = jd.job_title || "-";
  const tags = resume.skills
    ? resume.skills
        .slice(0, 6)
        .map((s) => `<span style="display:inline-block;background:var(--primary-light);color:var(--primary);padding:2px 10px;border-radius:12px;margin:2px;font-size:13px;">${escHtml(s)}</span>`)
        .join(" ")
    : "-";
  document.getElementById("r-skills-tags").innerHTML = tags;

  // Score cards
  DIM_KEYS.forEach((key, i) => {
    const score = mm[key] || 0;
    document.getElementById("sc-" + DIM_ID[i]).textContent = score;
    document.getElementById("sc-" + DIM_ID[i]).className =
      "score-value " + scoreClass(score);
    const fill = document.getElementById("sf-" + DIM_ID[i]);
    fill.style.width = score + "%";
    fill.style.background = DIM_COLORS[i];
  });

  const total = mm.total_score || 0;
  document.getElementById("sc-total").textContent = total;
  document.getElementById("sc-total").className =
    "score-value score-value-lg " + scoreClass(total);

  // Charts
  renderBarChart(mm);
  renderRadarChart(mm);

  // Conclusion
  const summary = data.match_result.summary || "";
  const cls = conclusionClass(total);
  document.getElementById("conclusion-summary").textContent = summary;
  document.getElementById("conclusion-summary").className =
    "conclusion-text " + cls;

  // Highlights
  const highlights = data.match_result.highlights || [];
  const hlList = document.getElementById("conclusion-highlights");
  hlList.innerHTML = highlights
    .map((h) => `<li>${escHtml(h)}</li>`)
    .join("");

  // Suggestions
  const sugCard = document.getElementById("suggestion-card");
  const sugContent = document.getElementById("suggestion-content");
  const suggestions = data.match_result.suggestions || {};

  // Show suggestions only in job_seeker mode
  sugCard.style.display = currentMode === "job_seeker" ? "" : "none";

  if (currentMode === "job_seeker") {
    const sugLabels = { skills: "技能", experience: "经验", projects: "项目" };
    let sugHtml = "";
    for (const [key, label] of Object.entries(sugLabels)) {
      const text = suggestions[key] || "";
      const isGood = text.includes("无需优化") || text.includes("匹配良好");
      sugHtml += `
        <div class="suggestion-item ${isGood ? "good" : ""}">
          <div class="sug-label">${label}</div>
          <div class="sug-text">${escHtml(text || "暂无建议")}</div>
        </div>`;
    }
    sugContent.innerHTML = sugHtml;
  }

  document.getElementById("results").style.display = "";
}

function renderBarChart(mm) {
  const ctx = document.getElementById("bar-chart").getContext("2d");
  if (barChart) barChart.destroy();

  const scores = DIM_KEYS.map((k) => mm[k] || 0);

  barChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels: DIM_LABELS,
      datasets: [
        {
          data: scores,
          backgroundColor: DIM_COLORS.map((c) => c + "CC"),
          borderColor: DIM_COLORS,
          borderWidth: 1.5,
          borderRadius: 6,
          borderSkipped: false,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: true,
      scales: {
        y: { beginAtZero: true, max: 100, ticks: { callback: (v) => v + "分" } },
      },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: (ctx) => ` ${ctx.raw} 分` } },
      },
    },
  });
}

function renderRadarChart(mm) {
  const ctx = document.getElementById("radar-chart").getContext("2d");
  if (radarChart) radarChart.destroy();

  const scores = DIM_KEYS.map((k) => mm[k] || 0);

  radarChart = new Chart(ctx, {
    type: "radar",
    data: {
      labels: DIM_LABELS,
      datasets: [
        {
          data: scores,
          backgroundColor: "rgba(74,144,217,0.15)",
          borderColor: "#4A90D9",
          borderWidth: 2,
          pointBackgroundColor: DIM_COLORS,
          pointBorderColor: "#fff",
          pointBorderWidth: 2,
          pointRadius: 5,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: true,
      scales: {
        r: { beginAtZero: true, max: 100, ticks: { stepSize: 20, backdropColor: "transparent" } },
      },
      plugins: { legend: { display: false } },
    },
  });
}

// === History ===
function toggleHistory() {
  const body = document.getElementById("history-body");
  const toggle = document.getElementById("history-toggle");
  const isHidden = body.style.display === "none";
  body.style.display = isHidden ? "" : "none";
  toggle.classList.toggle("open", isHidden);
}

function loadHistory() {
  fetch("/api/history")
    .then((r) => r.json())
    .then((data) => {
      const list = document.getElementById("history-list");
      const empty = document.getElementById("history-empty");

      if (!data || data.length === 0) {
        list.style.display = "none";
        empty.style.display = "";
        return;
      }

      empty.style.display = "none";
      list.style.display = "";

      list.innerHTML = data
        .map(
          (h) => `
        <li onclick="loadHistoryDetail(${h.id})">
          <div>
            <div class="h-title">${escHtml(h.job_title)}</div>
            <div class="h-time">${h.created_at} · ${h.mode === "hr" ? "HR模式" : "求职者模式"}</div>
          </div>
          <span class="h-score" style="background:${scoreBg(h.total_score)};color:#fff;">${h.total_score}</span>
        </li>`
        )
        .join("");
    })
    .catch(() => {});
}

function loadHistoryDetail(id) {
  document.getElementById("error-msg").style.display = "none";
  fetch(`/api/history/${id}`)
    .then((r) => r.json())
    .then((data) => {
      if (!data || !data.match_data) {
        showError("历史记录数据异常，请重新匹配");
        return;
      }
      lastMatchResult = {
        jd_parsed: data.jd_data || {},
        resume_parsed: data.resume_data || {},
        match_result: data.match_data,
      };
      if (data.mode) currentMode = data.mode;
      try {
        renderResults(lastMatchResult);
        document.getElementById("results").scrollIntoView({ behavior: "smooth" });
      } catch (e) {
        showError("历史记录渲染失败：" + e.message);
      }
    })
    .catch((err) => {
      showError("加载历史记录失败，请检查网络");
      console.error("History load error:", err);
    });
}

function clearHistory() {
  if (!confirm("确定清空所有历史记录？此操作不可撤销。")) return;
  fetch("/api/history", { method: "DELETE" })
    .then(() => {
      document.getElementById("history-list").innerHTML = "";
      document.getElementById("history-list").style.display = "none";
      document.getElementById("history-empty").style.display = "";
    })
    .catch(() => showError("清空失败"));
}

function saveToHistory() {
  if (!lastMatchResult) return;
  loadHistory();
  showError("已保存到历史记录");
  const errEl = document.getElementById("error-msg");
  errEl.classList.remove("card-error");
  errEl.style.background = "#F0FDF4";
  errEl.style.borderColor = "#BBF7D0";
  errEl.style.color = "#166534";
  setTimeout(() => {
    errEl.style.background = "";
    errEl.style.borderColor = "";
    errEl.style.color = "";
    errEl.classList.add("card-error");
    errEl.style.display = "none";
  }, 3000);
}

function clearMatch() {
  document.getElementById("results").style.display = "none";
  document.getElementById("error-msg").style.display = "none";
  if (barChart) barChart.destroy();
  if (radarChart) radarChart.destroy();
  barChart = null;
  radarChart = null;
  lastMatchResult = null;
}

// === Helpers ===
function showError(msg) {
  const el = document.getElementById("error-msg");
  el.textContent = msg;
  el.style.display = "";
  el.onclick = () => (el.style.display = "none");
  el.scrollIntoView({ behavior: "smooth" });
}

function escHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function scoreClass(s) {
  if (s >= 85) return "score-high";
  if (s >= 60) return "score-mid";
  return "score-low";
}

function conclusionClass(s) {
  if (s >= 85) return "match-high";
  if (s >= 75) return "match-good";
  if (s >= 60) return "match-normal";
  return "match-low";
}

function scoreBg(s) {
  if (s >= 85) return "#22C55E";
  if (s >= 60) return "#F59E0B";
  return "#EF4444";
}

// Close modal on overlay click
document.addEventListener("click", (e) => {
  if (e.target.id === "api-modal") closeApiKeyModal();
});
