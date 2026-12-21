async function api(path, body) {
  const opts = body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {};
  const r = await fetch('/api/' + path, opts);
  const data = await r.json();
  return {ok: r.ok, data};
}
function money(v) { return '$' + v.toFixed(2); }
async function renderCartCount() {
  const {data} = await api('cart');
  const n = data.items.reduce((a, i) => a + i.qty, 0);
  const el = document.getElementById('cartlink');
  if (el) el.textContent = 'Cart (' + n + ')';
}
