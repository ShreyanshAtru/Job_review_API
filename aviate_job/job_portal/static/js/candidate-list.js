(() => {
  const search = document.getElementById('candidate-search');
  const rows = [...document.querySelectorAll('#candidate-rows tr')];
  const empty = document.getElementById('empty-search');
  if (!search || !empty) return;
  search.addEventListener('input', () => {
    const query = search.value.trim().toLocaleLowerCase();
    let visible = 0;
    rows.forEach((row) => {
      const matches = row.dataset.search.toLocaleLowerCase().includes(query);
      row.hidden = !matches;
      if (matches) visible += 1;
    });
    empty.hidden = visible !== 0;
  });
})();
