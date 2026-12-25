(() => {
  const list = document.querySelector("[data-resume-status-url]");
  if (!list) return;

  const badges = new Map(
    [...list.querySelectorAll("[data-resume-status]")].map((badge) => [badge.dataset.resumeId, badge]),
  );
  const retryForms = new Map(
    [...list.querySelectorAll("[data-resume-retry]")].map((form) => [form.dataset.resumeId, form]),
  );
  const labels = {
    queued: "Pending",
    processing: "In progress",
    ready: "Completed",
    failed: "Error",
    uploaded: "Uploaded · not parsed",
  };
  const activeStatuses = new Set(["queued", "processing"]);

  const hasActiveResume = () =>
    [...badges.values()].some((badge) => activeStatuses.has(badge.dataset.status));

  async function refreshStatuses() {
    try {
      const response = await fetch(list.dataset.resumeStatusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("Resume status request failed.");

      const payload = await response.json();
      for (const resume of payload.resumes || []) {
        const badge = badges.get(String(resume.id));
        if (!badge || !labels[resume.status]) continue;

        badge.dataset.status = resume.status;
        badge.className = `resume-status resume-status-${resume.status}`;
        badge.textContent = labels[resume.status];

        const retryForm = retryForms.get(String(resume.id));
        if (retryForm) retryForm.hidden = resume.status !== "failed";
      }
    } catch {
      // Keep the last known status and try again while any resume is active.
    }

    if (hasActiveResume()) window.setTimeout(refreshStatuses, 4000);
  }

  if (hasActiveResume()) window.setTimeout(refreshStatuses, 1500);
})();
