(() => {
  const form = document.getElementById('status-form');
  if (!form) return;
  const statusLabel = document.getElementById('candidate-status');
  const message = document.getElementById('status-message');
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.submitter;
    if (!button) return;
    const buttons = [...form.querySelectorAll('button')];
    buttons.forEach((item) => { item.disabled = true; });
    message.textContent = 'Saving decision…';
    try {
      const response = await fetch(form.dataset.url, {
        method: 'PATCH',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': form.querySelector('[name=csrfmiddlewaretoken]').value,
        },
        body: JSON.stringify({ status: button.value }),
      });
      const result = await response.json();
      if (!response.ok) {
        const detail = result.message;
        const reason = typeof detail === 'string' ? detail : JSON.stringify(detail);
        throw new Error(reason || 'Unable to update the candidate status.');
      }
      statusLabel.textContent = result.status;
      statusLabel.className = 'status-pill status-' + result.status.toLowerCase();
      message.textContent = 'Decision saved: ' + result.status + '.';
    } catch (error) {
      message.textContent = error.message || 'Unable to update the candidate status.';
    } finally {
      buttons.forEach((item) => { item.disabled = false; });
    }
  });
})();
