(() => {
  const shell = document.querySelector("[data-tailor-shell]");
  const form = document.querySelector("[data-jd-form]");
  const overlay = document.querySelector("[data-loading-overlay]");

  // Mode switching (Paste text vs Use URL)
  if (form) {
    const radios = [...form.querySelectorAll('input[name="input_mode"]')];
    const panes = [...form.querySelectorAll(".job-input-pane")];
    const textArea = form.querySelector("#job-description");
    const urlInput = form.querySelector("#job-url");
    const count = form.querySelector("[data-character-count]");
    const actionInput = form.querySelector("[data-jd-action]");
    const submitButton = form.querySelector(".analyze-button");
    const resumeSelect = form.querySelector("#resume-select");

    function syncMode() {
      if (!radios.length) return;
      const mode = radios.find((radio) => radio.checked)?.value || "text";
      for (const pane of panes) pane.hidden = pane.dataset.mode !== mode;
      for (const radio of radios) {
        radio.closest(".mode-tab")?.classList.toggle("is-selected", radio.checked);
      }
      if (textArea) textArea.required = mode === "text";
      if (urlInput) urlInput.required = mode === "url";
      if (actionInput) actionInput.value = mode === "url" ? "extract" : "analyze";
      if (submitButton) {
        submitButton.innerHTML = mode === "url"
          ? '<span class="button-spark">✦</span> Read job page <span>↗</span>'
          : '<span class="button-spark">✦</span> Compare my resume <span>↗</span>';
      }
    }

    function syncCount() {
      if (count && textArea) {
        count.textContent = `${textArea.value.length.toLocaleString()} / 24,000`;
      }
    }

    function highlightActiveCard(resumeId) {
      document.querySelectorAll("[data-doc-card]").forEach((card) => {
        card.classList.toggle("is-active", card.dataset.resumeId === resumeId);
      });
    }

    for (const radio of radios) radio.addEventListener("change", syncMode);
    textArea?.addEventListener("input", syncCount);
    resumeSelect?.addEventListener("change", () => highlightActiveCard(resumeSelect.value));

    form.addEventListener("submit", () => {
      const isUrlMode = actionInput?.value === "extract";
      if (submitButton) {
        submitButton.disabled = true;
        submitButton.innerHTML = isUrlMode
          ? '<span class="button-spark">✦</span> Reading job page…'
          : '<span class="button-spark">✦</span> Comparing resume…';
      }
      if (overlay) {
        overlay.hidden = false;
        const titleEl = overlay.querySelector("[data-loading-title]");
        const subEl = overlay.querySelector("[data-loading-subtitle]");
        if (isUrlMode) {
          if (titleEl) titleEl.textContent = "Reading the job page…";
          if (subEl) subEl.textContent = "Fetching only the submitted URL so you can review the text first.";
        } else {
          const steps = [
            ["Comparing requirements…", "Matching skills and retrieving supporting resume passages."],
            ["Checking semantic fit…", "Asking the AI coach what should stay and what needs updating."],
            ["Verifying quotes & evals…", "Checking grounding so nothing gets fabricated."],
          ];
          let idx = 0;
          const tick = () => {
            if (idx >= steps.length) return;
            if (titleEl) titleEl.textContent = steps[idx][0];
            if (subEl) subEl.textContent = steps[idx][1];
            idx += 1;
          };
          tick();
          window.setInterval(tick, 3200);
        }
      }
    });

    syncMode();
    syncCount();
  }

  // Center-pane tabs (Suggestions / Resume Preview / Job Description)
  if (shell) {
    const tabButtons = [...shell.querySelectorAll("[data-tab-btn]")];
    const tabPanels = [...shell.querySelectorAll("[data-tab-panel]")];

    function activateTab(tabName) {
      for (const btn of tabButtons) {
        const active = btn.dataset.tabBtn === tabName;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
      }
      for (const panel of tabPanels) {
        const active = panel.dataset.tabPanel === tabName;
        panel.classList.toggle("is-active", active);
        panel.hidden = !active;
      }
    }

    for (const btn of tabButtons) {
      btn.addEventListener("click", () => activateTab(btn.dataset.tabBtn));
    }
    shell.querySelectorAll("[data-jump-tab]").forEach((btn) => {
      btn.addEventListener("click", () => activateTab(btn.dataset.jumpTab));
    });

    // Animate SVG gauge needle sweep on right sidebar
    const gaugeWrap = shell.querySelector("[data-gauge-value]");
    const needle = shell.querySelector("[data-gauge-needle]");
    if (gaugeWrap && needle) {
      const value = Math.max(0, Math.min(100, Number(gaugeWrap.dataset.gaugeValue) || 0));
      const targetAngle = -90 + (value / 100) * 180;
      needle.style.transformOrigin = "90px 88px";
      needle.style.transform = "rotate(-90deg)";
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          needle.style.transform = `rotate(${targetAngle}deg)`;
        });
      });
    }
  }
})();
