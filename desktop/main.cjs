const { app, BrowserWindow, Menu, session } = require('electron');
const { promises: fs } = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
let window, allowed = null;
const launcher = path.join(__dirname, 'launcher.html');
const launcherURL = pathToFileURL(launcher).href;
const config = () => path.join(app.getPath('userData'), 'server.json');

function parseURL(input) {
  const url = new URL(input);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) throw Error('Укажите адрес HTTP или HTTPS');
  return url.origin;
}
async function configure() {
  allowed = null;
  await window.loadFile(launcher);
}
async function connect(input) {
  const target = parseURL(input);
  const old = allowed;
  allowed = target;
  try {
    await window.loadURL(target);
    await fs.writeFile(config(), JSON.stringify({server:target}));
  } catch (e) {
    allowed = old;
    throw e;
  }
}
function isTrusted(url) {
  return url === launcherURL || (allowed !== null && (() => {
    try { return new URL(url).origin === allowed; } catch { return false; }
  })());
}
async function start() {
  window = new BrowserWindow({
    title:'MSRPO Chat', width:1120, height:760, minWidth:390, minHeight:560,
    webPreferences:{contextIsolation:true,nodeIntegration:false,sandbox:true}
  });
  window.webContents.setWindowOpenHandler(() => ({action:'deny'}));
  for (const event of ['will-navigate','will-redirect']) {
    window.webContents.on(event,(e,url) => {
      if (window.webContents.getURL() === launcherURL && url.startsWith('msrpo-config:')) {
        e.preventDefault();
        const value = new URL(url).searchParams.get('server') || '';
        connect(value).catch(() => configure().then(() => window.webContents.executeJavaScript(
          "document.getElementById('error').textContent='Не удалось подключиться. Проверьте адрес и запуск сервера.'"
        )));
      } else if (!isTrusted(url)) e.preventDefault();
    });
  }
  Menu.setApplicationMenu(Menu.buildFromTemplate([{label:'Чат',submenu:[
    {label:'Сменить сервер',click:configure},{role:'reload',label:'Обновить'},{role:'quit',label:'Выйти'}
  ]}]));
  try {
    const {server} = JSON.parse(await fs.readFile(config(),'utf8'));
    await connect(server);
  } catch { await configure(); }
}
app.whenReady().then(() => {
  session.defaultSession.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false));
  session.defaultSession.setPermissionCheckHandler(()=>false);
  return start();
});
app.on('window-all-closed',()=>app.quit());
