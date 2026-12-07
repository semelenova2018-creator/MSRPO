import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
const cli = 'node_modules/@capacitor/cli/bin/capacitor';
function cap(...args) {
  const r = spawnSync(process.execPath, [cli, ...args], {stdio:'inherit'});
  if (r.status !== 0) process.exit(r.status || 1);
}
const configFile = 'capacitor.config.json';
const rawConfig = fs.readFileSync(configFile, 'utf8');
const useLan = process.argv.includes('--lan');
const manifest = 'android/app/src/main/AndroidManifest.xml';
try {
  if (useLan) {
    const cfg = JSON.parse(rawConfig);
    cfg.server = {androidScheme:'http', cleartext:true};
    fs.writeFileSync(configFile, JSON.stringify(cfg,null,2));
  }
  if (!fs.existsSync('android')) cap('add','android');
  cap('sync','android');
  const xml = fs.readFileSync(manifest,'utf8').replace(/\s+android:usesCleartextTraffic="[^"]*"/g,'');
  fs.writeFileSync(manifest, useLan ? xml.replace('<application','<application android:usesCleartextTraffic="true"') : xml);
} finally {
  if (useLan) fs.writeFileSync(configFile, rawConfig);
}
