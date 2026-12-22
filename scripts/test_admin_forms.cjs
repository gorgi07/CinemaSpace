// npm install --prefix .venv --no-audit --no-fund --save-exact playwright-core@1.58.2
// node scripts/test_admin_forms.cjs
const assert = require('node:assert/strict');
const {chromium, request} = require('../.venv/node_modules/playwright-core');

const web = 'http://localhost:3000';
const api = 'http://127.0.0.1:8000';
const film = {
  id: 21, title: 'Проверочный фильм', description: 'Описание',
  genre: 'Драма', duration_min: 110, rating: '12+', poster_url: '', active: true,
};
const templates = [
  {id: 31, name: 'Шаблон премьеры', subject: 'Премьера', body: 'Приглашение на премьеру', category_slug: 'schedule'},
  {id: 32, name: 'Шаблон акции', subject: 'Акция', body: 'Условия акции', category_slug: 'promotions'},
];
const fixtures = {
  '/movies': [film],
  '/halls': [{id: 11, name: 'Проверочный зал', rows: 5, seats_per_row: 9}],
  '/screenings': [],
  '/categories': {categories: [
    {slug: 'general', name: 'Общие'},
    {slug: 'schedule', name: 'Расписание'},
    {slug: 'promotions', name: 'Акции'},
  ]},
  '/admin/users': [{id: 41, email: 'client@example.com', full_name: 'Проверочный клиент', role: 'client'}],
  '/admin/templates': templates,
  '/admin/notifications': [],
};
const mutations = {
  'POST /admin/screenings': {id: 51},
  'POST /admin/movies': {id: 52},
  [`PATCH /admin/movies/${film.id}`]: {id: film.id},
  'POST /admin/notifications/send': {sent_to: 1},
};

async function login() {
  const context = await request.newContext({baseURL: api});
  try {
    const response = await context.post('/auth/login', {data: {
      email: process.env.ADMIN_EMAIL || 'admin@cinema.local',
      password: process.env.ADMIN_PASSWORD || 'AdminDemo123!',
    }});
    assert.equal(response.status(), 200, 'Не удалось войти как администратор');
    const session = await response.json();
    assert.equal(session.user.role, 'admin');
    return session;
  } finally {
    await context.dispose();
  }
}

async function submit(page, button, method, path) {
  const [response] = await Promise.all([
    page.waitForResponse(response => response.request().method() === method &&
      new URL(response.url()).pathname === path),
    button.click(),
  ]);
  assert.ok(response.ok(), `Проверочный ответ ${method} ${path} должен быть успешным`);
  return response.request().postDataJSON();
}

async function checkPrice(page) {
  await page.goto('/admin/sessions');
  const form = page.locator('form').filter({has: page.getByRole('button', {name: 'Создать сеанс'})});
  const start = '2037-01-02T18:30';
  const price = form.getByLabel(/Цена.*(?:₽|руб)/i);
  const button = form.getByRole('button', {name: 'Создать сеанс'});
  for (const [rubles, cents] of [['650,50', 65050], ['650.05', 65005]]) {
    await form.getByLabel('Фильм').selectOption({label: film.title});
    await form.getByLabel(/^Зал/).selectOption({label: 'Проверочный зал'});
    await form.getByLabel('Дата и время').fill(start);
    await price.fill('');
    await price.pressSequentially(rubles);
    const data = await submit(page, button, 'POST', '/admin/screenings');
    assert.equal(data.price_cents, cents, `Цена ${rubles} должна уйти целым числом копеек`);
    assert.equal(data.movie_id, film.id);
    assert.equal(data.hall_id, 11);
    assert.equal(data.start_at, await page.evaluate(local => new Date(local).toISOString(), start));
  }
}

async function checkTemplate(page) {
  await page.goto('/admin/notifications');
  const button = page.getByRole('button', {name: 'Отправить уведомление', exact: true});
  const form = page.locator('form').filter({has: button});
  await form.getByLabel('Получатель').selectOption('41');
  const select = form.getByLabel(/шаблон/i);
  for (const template of templates) {
    await select.selectOption({label: template.name});
    assert.equal(await select.inputValue(), String(template.id), 'Выбранный шаблон должен оставаться видимым');
    assert.equal(await form.getByLabel('Тема', {exact: true}).inputValue(), template.subject);
    assert.equal(await form.getByLabel(/^Текст/).inputValue(), template.body);
    assert.equal(await form.getByLabel(/^Категория/).inputValue(), template.category_slug);
  }
  const data = await submit(page, button, 'POST', '/admin/notifications/send');
  const selected = templates[1];
  assert.equal(data.user_id, 41);
  assert.equal(data.subject, selected.subject);
  assert.equal(data.body, selected.body);
  assert.equal(data.category_slug, selected.category_slug);
}

async function checkFilm(page) {
  await page.goto('/admin/movies');
  const title = page.getByLabel('Название', {exact: true});
  const duration = page.getByLabel(/(?:Продолжительность|Длительность).*мин/i);
  await title.fill('Новый проверочный фильм');
  await duration.fill('');
  assert.equal(await duration.inputValue(), '', 'Длительность должна очищаться полностью при создании');
  await duration.pressSequentially('96');
  const created = await submit(page, page.getByRole('button', {name: 'Добавить фильм'}), 'POST', '/admin/movies');
  assert.equal(created.title, 'Новый проверочный фильм');
  assert.equal(created.duration_min, 96);

  await page.locator('.manage-row').filter({hasText: film.title}).getByRole('button', {name: 'Изменить'}).click();
  assert.equal(await duration.inputValue(), String(film.duration_min));
  await duration.fill('');
  assert.equal(await duration.inputValue(), '', 'Длительность должна очищаться полностью при редактировании');
  await duration.pressSequentially('125');
  const updated = await submit(page, page.getByRole('button', {name: 'Сохранить', exact: true}),
    'PATCH', `/admin/movies/${film.id}`);
  assert.equal(updated.title, film.title);
  assert.equal(updated.duration_min, 125);
}

async function checkDateYear(page, path, label) {
  await page.goto(path);
  const field = page.getByLabel(label, {exact: true});
  assert.equal(await field.getAttribute('max'), '9999-12-31T23:59');
  // Start with populated date segments and focus on the day, without fill() moving focus.
  await field.evaluate(input => {
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setValue.call(input, '2026-02-01T10:00');
    input.dispatchEvent(new Event('input', {bubbles: true}));
  });
  await field.focus();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.type('123456');
  const value = await field.inputValue();
  assert.match(value, /^1234-02-01T\d{2}:\d{2}$/, `Поле «${label}» должно принимать четыре цифры в год`);
  assert.notEqual(value.slice(11), '10:00', 'После четвёртой цифры фокус должен перейти к времени');
}

async function main() {
  const session = await login();
  const browser = await chromium.launch({channel: 'msedge'});
  const context = await browser.newContext({baseURL: web, locale: 'ru-RU', timezoneId: 'Europe/Moscow'});
  const unexpectedMutations = [];
  try {
    await context.addInitScript(({token, user}) => {
      localStorage.setItem('cinema_token', token);
      localStorage.setItem('cinema_user', JSON.stringify(user));
    }, session);
    await context.route(url => url.port === '8000', async route => {
      const request = route.request();
      const method = request.method();
      const path = new URL(request.url()).pathname;
      const headers = {
        'access-control-allow-origin': web,
        'access-control-allow-headers': 'authorization, content-type',
        'access-control-allow-methods': 'GET, POST, PATCH, OPTIONS',
      };
      if (method === 'OPTIONS') return route.fulfill({status: 204, headers});
      if (method === 'GET') {
        if (Object.hasOwn(fixtures, path)) return route.fulfill({json: fixtures[path], headers});
        return route.continue();
      }
      const key = `${method} ${path}`;
      if (Object.hasOwn(mutations, key)) {
        return route.fulfill({status: method === 'POST' ? 201 : 200, json: mutations[key], headers});
      }
      unexpectedMutations.push(key);
      return route.fulfill({status: 405, json: {detail: 'Unexpected test request'}, headers});
    });

    const checks = [
      ['цены в рублях', checkPrice],
      ['смена шаблона', checkTemplate],
      ['длительность фильма', checkFilm],
      ['год сеанса', page => checkDateYear(page, '/admin/sessions', 'Дата и время')],
      ['год начала периода ScyllaDB', page => checkDateYear(page, '/admin/scylla', 'Начало периода (UTC)')],
      ['год конца периода ScyllaDB', page => checkDateYear(page, '/admin/scylla', 'Конец периода (UTC)')],
    ];
    for (const [name, check] of checks) {
      const page = await context.newPage();
      page.setDefaultTimeout(7500);
      try {
        await check(page);
        console.log(`PASS ${name}`);
      } catch (error) {
        process.exitCode = 1;
        console.error(`FAIL ${name}`, error.message);
      } finally {
        await page.close();
      }
    }
    assert.deepEqual(unexpectedMutations, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
