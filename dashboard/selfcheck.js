/* 面板自检：占位符 / 外链 / 顶栏不透明 / 产物体量。用法：node dashboard/selfcheck.js */
'use strict';
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..');
const tpl = fs.readFileSync(path.join(root, 'dashboard', 'template.html'), 'utf8');
const css = fs.readFileSync(path.join(root, 'dashboard', 'styles.css'), 'utf8');
const js = fs.readFileSync(path.join(root, 'dashboard', 'app.js'), 'utf8');
const htmlPath = path.join(root, 'analyzer', 'out', 'dashboard.html');
const html = fs.existsSync(htmlPath) ? fs.readFileSync(htmlPath, 'utf8') : '';

let bad = 0;
function check(ok, label, detail) {
  if (!ok) bad++;
  console.log((ok ? 'PASS  ' : 'FAIL  ') + label + (detail ? '  ->  ' + detail : ''));
}
function count(s, needle) { return s.split(needle).length - 1; }

for (const ph of ['__GP_STYLES__', '__GP_APP_JS__', '__GP_REPORT_JSON__']) {
  check(count(tpl, ph) === 1, 'template 占位符各 1 次: ' + ph, 'count=' + count(tpl, ph));
}
check(count(js, '__GP_') === 0 && count(css, '__GP_') === 0, 'app.js / styles.css 不含占位符');
check(tpl.indexOf('window.GP_REPORT') > 0, '数据注入到 window.GP_REPORT');
check(tpl.indexOf('window.GP_REPORT') < tpl.indexOf('<script>' + '__GP_APP_JS__'), '数据注入在 app.js 之前');

check(html.length > 0, 'out/dashboard.html 已生成', Math.round(fs.statSync(htmlPath).size / 1024) + ' KB');
if (html) {
  check(count(html, '__GP_') === 0, '产物无 __GP_ 残留', 'count=' + count(html, '__GP_'));
  check(!/https?:\/\//.test(html), '产物无 http(s) 外链');
  check(!/<link/i.test(html), '产物无 <link 标签');
  check(!/src\s*=\s*"http/i.test(html), '产物无远程 src');
  check(!/<img/i.test(html), '产物无 <img 资源');
  const assigns = html.match(/window\.GP_REPORT = \{/g) || [];
  check(assigns.length === 1, '产物里数据赋值脚本唯一（window.GP_REPORT = {…}）', 'count=' + assigns.length);
}
check(!/document\.write/.test(js), 'app.js 不用 document.write');

const topbar = (css.match(/\.topbar\{[^}]*\}/) || [''])[0];
check(/background:#[0-9a-fA-F]{3,8}/.test(topbar) && !/rgba?\(/.test(topbar.split('box-shadow')[0]),
  '顶栏背景为不透明实色（任意视口宽度都完整覆盖）', topbar.slice(0, 90));
check(/position:sticky;top:0/.test(topbar), '顶栏 sticky 到 top:0');

console.log('');
console.log('files: template.html ' + tpl.split('\n').length + ' 行, styles.css ' + css.split('\n').length +
  ' 行, app.js ' + js.split('\n').length + ' 行');
console.log(bad === 0 ? 'ALL CHECKS PASSED' : bad + ' CHECK(S) FAILED');
process.exit(bad === 0 ? 0 : 1);
