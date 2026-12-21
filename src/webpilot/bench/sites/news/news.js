async function consentBanner() {
  const d = await (await fetch('/api/consent')).json();
  if (d.choice) return;
  const back = document.createElement('div');
  back.id = 'cookie-backdrop';
  back.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:10';
  back.innerHTML = `<div role="dialog" aria-label="Cookie consent" style="position:fixed;left:0;right:0;bottom:0;background:#fff;padding:20px;z-index:11">
    <h2>We value your privacy</h2><p>We use cookies to improve your experience. Choose which cookies you allow.</p>
    <button id="acc">Accept all</button> <button id="rej">Reject non-essential</button></div>`;
  document.body.appendChild(back);
  const choose = async (c) => { await fetch('/api/consent', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({choice: c})}); back.remove(); };
  document.getElementById('acc').onclick = () => choose('all');
  document.getElementById('rej').onclick = () => choose('essential');
}
consentBanner();
