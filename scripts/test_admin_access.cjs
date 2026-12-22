// npm install --prefix .venv --no-audit --no-fund --save-exact playwright-core@1.58.2
// node scripts/test_admin_access.cjs
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const {chromium, request} = require('../.venv/node_modules/playwright-core');

const web = 'http://localhost:3000';
const api = 'http://127.0.0.1:8000';
const routes = new Map([
  ['/admin/scylla', 'ScyllaDB Lab'],
  ['/admin', 'Обзор кинотеатра'],
]);

async function authenticate() {
  const context = await request.newContext({baseURL: api});
  try {
    const client = await context.post('/auth/register', {data: {
      email: `lab3-access-${randomUUID()}@example.com`,
      password: randomUUID(),
      full_name: 'Lab 3 access test',
    }});
    assert.equal(client.status(), 201, 'Client registration failed');
    const admin = await context.post('/auth/login', {data: {
      email: process.env.ADMIN_EMAIL || 'admin@cinema.local',
      password: process.env.ADMIN_PASSWORD || 'AdminDemo123!',
    }});
    assert.equal(admin.status(), 200, 'Admin login failed');
    return {client: await client.json(), admin: await admin.json()};
  } finally {
    await context.dispose();
  }
}

async function checkPages(browser, role, session) {
  const context = await browser.newContext({baseURL: web});
  try {
    if (session) {
      assert.equal(session.user.role, role);
      await context.addInitScript(({token, user}) => {
        localStorage.setItem('cinema_token', token);
        localStorage.setItem('cinema_user', JSON.stringify(user));
      }, session);
    }

    const page = await context.newPage();
    for (const [path, title] of routes) {
      await page.goto(path, {waitUntil: 'domcontentloaded'});
      const heading = page.getByRole('heading', {name: title, exact: true});
      if (role === 'admin') {
        await heading.waitFor({timeout: 10_000});
        assert.equal(new URL(page.url()).pathname, path);
      } else {
        await page.waitForURL(role === 'guest' ? '/login' : '/', {timeout: 10_000});
        assert.equal(await heading.count(), 0, 'Admin heading remained visible after redirection');
      }
      console.log(`PASS ${role} ${path}`);
    }
  } finally {
    await context.close();
  }
}

async function main() {
  const {client, admin} = await authenticate();
  const browser = await chromium.launch({channel: 'msedge'});
  try {
    let failed = false;
    for (const [role, session] of [['guest', null], ['client', client], ['admin', admin]]) {
      try {
        await checkPages(browser, role, session);
      } catch (error) {
        failed = true;
        console.error(`FAIL ${role} ${error.message}`);
      }
    }
    if (failed) process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
