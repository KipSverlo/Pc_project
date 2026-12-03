import assert from 'node:assert/strict';
import {mkdir, writeFile} from 'node:fs/promises';

const server = process.env.PC_BROWSER_URL || 'http://127.0.0.1:8010';
const debuggerUrl = process.env.PC_BROWSER_CDP || 'http://127.0.0.1:9225';
const tabs = await (await fetch(debuggerUrl + '/json')).json();
const socket = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error('Browser connection timeout')), 8000);
  socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, {once: true});
  socket.addEventListener('error', error => { clearTimeout(timer); reject(error); }, {once: true});
});

let sequence = 0;
const pending = new Map();
const errors = [];
socket.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const reply = pending.get(message.id);
    pending.delete(message.id);
    if (!reply) return;
    if (message.error) reply.reject(Error(message.error.message));
    else reply.resolve(message.result);
  } else if (message.method === 'Runtime.exceptionThrown') {
    errors.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
  }
};

function cmd(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(Error('Browser command timed out: ' + method));
    }, 8000);
    pending.set(id, {
      resolve: value => { clearTimeout(timer); resolve(value); },
      reject: error => { clearTimeout(timer); reject(error); },
    });
    socket.send(JSON.stringify({id, method, params}));
  });
}

async function evaluate(expression) {
  const reply = await cmd('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
  if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception?.description || reply.exceptionDetails.text);
  return reply.result.value;
}

async function until(expression, label) {
  for (let attempts = 0; attempts < 80; attempts++) {
    try {
      if (await evaluate(expression)) return;
    } catch {
      // The document can be replaced during navigation.
    }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw Error('Timed out: ' + label);
}

async function visit(path, selector) {
  await cmd('Page.navigate', {url: server + path});
  await until('location.pathname === ' + JSON.stringify(path.split('?')[0]) +
              ' && !!document.querySelector(' + JSON.stringify(selector) + ')', path);
  assert.equal(await evaluate('document.documentElement.scrollWidth > innerWidth'), false, path + ' overflow');
}

async function screenshot(name) {
  if (!process.env.PC_BROWSER_SCREENSHOTS) return;
  await mkdir('logs', {recursive: true});
  const shot = await cmd('Page.captureScreenshot', {format: 'png'});
  await writeFile('logs/' + name + '.png', Buffer.from(shot.data, 'base64'));
}

async function checkout() {
  await until("!document.querySelector('#order-form [type=submit]').disabled", 'server quote');
  assert.match(await evaluate("document.querySelector('#checkout-summary').textContent"), /Итого/);
  await evaluate(`(() => {
    const form = document.querySelector('#order-form');
    form.elements.customer_name.value = 'Тестовый покупатель';
    form.elements.phone.value = '+70000000000';
    form.elements.consent.checked = true;
    form.querySelector('[type=submit]').click();
  })()`);
  await until("!!document.querySelector('#order-page') && !document.querySelector('#recovery-panel').hidden", 'order page');
  assert.match(await evaluate("document.querySelector('#order-page').textContent"), /Не оплачено/);
}

try {
  await cmd('Page.enable');
  await cmd('Runtime.enable');
  await cmd('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false});
  await visit('/', '#hero-scene');
  await visit('/catalog', '.store-card');
  await visit('/catalog/7', '.product-art');
  await visit('/compare?left=7&right=11', 'tbody');
  assert.match(await evaluate("document.querySelector('tbody').textContent"), /Данные не добавлены/);
  await visit('/builds', '[data-build]');
  await evaluate("document.querySelector('.build-example').scrollIntoView()");
  await until("document.querySelector('.build-example img').naturalWidth > 0", 'photo example');
  await until("typeof document.querySelector('[data-build]').onclick === 'function'", 'ready checkout handler');
  await evaluate("document.querySelector('[data-build]').click()");
  await checkout();
  await evaluate("document.querySelector('#saved-code').click()");
  await screenshot('ready-order');

  await visit('/configurator', '#products');
  await until("!!document.querySelector('#products button')", 'configurator catalog');
  await evaluate("document.querySelector('#products button').click()");
  const cpu = "Array.from(document.querySelectorAll('#categories button')).find(b => b.textContent.startsWith('Процессор'))";
  await evaluate(cpu + '.click(); document.querySelectorAll("#products button")[1].click()');
  await until("document.querySelector('#warnings').textContent.includes('не совпадают')", 'server socket conflict');
  assert.equal(await evaluate("document.querySelector('#checkout-button').disabled"), true);
  await evaluate('document.querySelector("#products button").click()');
  await until("!document.querySelector('#checkout-button').disabled", 'compatible quote');
  assert.equal(await evaluate('!!document.querySelector("#scene canvas")'), true, 'WebGL canvas');
  await screenshot('configurator');
  await evaluate('document.querySelector("#checkout-button").click()');
  await checkout();
  await evaluate(`(() => {
    const form = document.querySelector('#message-form');
    form.elements.message.value = 'Проверка переписки';
    form.querySelector('button').click();
  })()`);
  await until("document.querySelector('.chat-list')?.textContent.includes('Проверка переписки')", 'chat');

  const admin = process.env.ADMIN_USERNAME && process.env.ADMIN_PASSWORD;
  if (admin) {
    const order = await evaluate('location.pathname');
    await visit('/admin/login', 'input[autocomplete=username]');
    await evaluate(`(() => {
      const form = document.querySelector('main form');
      form.elements.username.value = ${JSON.stringify(process.env.ADMIN_USERNAME)};
      form.elements.password.value = ${JSON.stringify(process.env.ADMIN_PASSWORD)};
      form.querySelector('button').click();
    })()`);
    await until("location.pathname === '/admin' && !!document.querySelector('#orders')", 'admin login');
    await visit('/admin' + order, '#order-page');
    assert.match(await evaluate("document.querySelector('#chat').textContent"), /Проверка переписки/);
    await visit('/admin/components/edit/1', '.edit-panel');
  }

  await cmd('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await visit('/catalog', '.store-card');
  await evaluate("document.querySelector('#mobile-links summary').click()");
  assert.equal(await evaluate("document.querySelector('#mobile-links').open"), true);
  await cmd('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]});
  await visit('/builds', '.build-example');
  await evaluate("document.querySelector('.build-example').scrollIntoView()");
  await until("document.querySelector('.build-example img').naturalWidth > 0", 'mobile photo');
  assert.equal(await evaluate("getComputedStyle(document.querySelector('main h1')).animationName"), 'none');
  assert.equal(await evaluate("document.documentElement.scrollWidth > innerWidth"), false);
  await visit('/compare?left=7&right=11', '.store-table');
  await visit('/configurator', '#products');
  await screenshot('mobile');
  assert.deepEqual(errors, []);
  console.log('Browser paths: catalog, comparison, both checkouts, server compatibility, WebGL, chat, mobile' +
              (admin ? ', admin' : '') + ' — OK');
} finally {
  socket.close();
}

