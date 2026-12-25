(() => {
  const list = document.querySelector("[data-resume-status-url][data-resume-events-url]");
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

  function updateStatus(resumeId, status) {
    const badge = badges.get(String(resumeId));
    if (!badge || !labels[status]) return;

    badge.dataset.status = status;
    badge.className = `resume-status resume-status-${status}`;
    badge.textContent = labels[status];

    const retryForm = retryForms.get(String(resumeId));
    if (retryForm) retryForm.hidden = status !== "failed";
  }

  function hasActiveResume() {
    return [...badges.values()].some((badge) => activeStatuses.has(badge.dataset.status));
  }

  async function syncCurrentStatuses() {
    try {
      const response = await fetch(list.dataset.resumeStatusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!response.ok) return;

      const payload = await response.json();
      for (const resume of payload.resumes || []) updateStatus(resume.id, resume.status);
    } catch {
      // Redis events continue to update the page if this snapshot request fails.
    }
  }

  if (!hasActiveResume()) return;

  const events = new EventSource(list.dataset.resumeEventsUrl);
  events.addEventListener("ready", async () => {
    await syncCurrentStatuses();
    if (!hasActiveResume()) events.close();
  });
  events.addEventListener("resume-status", (event) => {
    try {
      const update = JSON.parse(event.data);
      updateStatus(update.resume_id, update.status);
      if (!hasActiveResume()) events.close();
    } catch {
      // Ignore malformed notifications and keep the stream open.
    }
  });
})();
