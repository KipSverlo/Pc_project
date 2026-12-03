const dialog = document.querySelector('#checkout');
const form = document.querySelector('#order-form');
const submit = form.querySelector('[type=submit]');
const message = document.querySelector('#order-message');
const csrf = document.querySelector('meta[name=csrf-token]').content;
const summary = document.querySelector('#checkout-summary');
const rub = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', maximumFractionDigits: 2, minimumFractionDigits: 0});
let payload;
let revision = 0;

export async function requestJSON(path, data, signal) {
  const response = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
    body: JSON.stringify(data),
    signal,
  });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Попробуйте ещё раз.');
  return result;
}

function showMessage(text, error = false) {
  message.textContent = text;
  message.classList.toggle('error', error);
}

export async function openCheckout(value) {
  const current = ++revision;
  payload = null;
  summary.replaceChildren();
  submit.disabled = true;
  showMessage('Проверяем состав, цену и наличие…');
  if (!dialog.open) dialog.showModal();
  try {
    const quote = await requestJSON('/api/quote', value);
    if (current !== revision) return;
    const list = document.createElement('ul');
    for (const item of quote.components) {
      const row = document.createElement('li');
      row.textContent = item.name + ' · ' + rub.format(item.price);
      list.append(row);
    }
    const total = document.createElement('strong');
    total.textContent = (quote.name ? quote.name + ' · ' : '') + 'Итого ' + rub.format(quote.total_price);
    summary.append(total, list);
    const notes = [
      ...(quote.demo ? ['Демонстрационный заказ. Используйте вымышленные контакты.'] : []),
      ...(quote.needs_review ? ['Отмеченные позиции требуют уточнения у менеджера.'] : []),
      ...quote.checks,
    ];
    if (notes.length) {
      const note = document.createElement('p');
      note.textContent = notes.join(' ');
      summary.append(note);
    }
    const blocking = [...quote.errors];
    if (quote.out_of_stock.length) blocking.push('Нет в наличии: ' + quote.out_of_stock.join(', '));
    showMessage(blocking.join(' '), blocking.length > 0);
    if (blocking.length) return;
    payload = {...value, expected_total: quote.total_price, quote_revision: quote.revision, request_id: crypto.randomUUID()};
    submit.disabled = false;
  } catch (error) {
    if (current === revision) showMessage(error.message, true);
  }
}

document.querySelector('#close-checkout').onclick = () => dialog.close();
dialog.addEventListener('close', () => { revision++; payload = null; });
document.querySelectorAll('[data-build]').forEach(button => {
  button.onclick = () => openCheckout({type: 'ready', build_id: Number(button.dataset.build)});
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (!payload) return;
  submit.disabled = true;
  showMessage('Оформляем заказ…');
  const data = Object.fromEntries(new FormData(form));
  data.consent = form.querySelector('[name=consent]').checked;
  try {
    const result = await requestJSON('/api/orders', {...payload, ...data});
    if (result.recovery_code) {
      try {
        sessionStorage.setItem('neon-recovery:' + result.id, result.recovery_code);
      } catch {
        showMessage('Сохраните код доступа: ' + result.recovery_code);
        const link = document.createElement('a');
        link.href = result.url;
        link.textContent = 'Открыть заказ №' + result.id;
        summary.prepend(link);
        return;
      }
    }
    location.assign(result.url);
  } catch (error) {
    showMessage(error.message, true);
    submit.disabled = false;
  }
});
