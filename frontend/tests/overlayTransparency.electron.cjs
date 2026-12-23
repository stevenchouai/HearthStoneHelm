// Run after the frontend build with desktop/node_modules/.bin/electron frontend/tests/overlayTransparency.electron.cjs
const { app, BrowserWindow, ipcMain } = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const project = path.resolve(__dirname, '../..');
app.setPath('userData', fs.mkdtempSync(path.join(os.tmpdir(), 'hpc-overlay-render-')));
app.dock?.hide();
app.on('window-all-closed', () => {});

async function inspectOverlay(dark, kind) {
  const window = new BrowserWindow({
    show: false,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    width: 950,
    height: 560,
    webPreferences: {
      preload: path.join(project, 'desktop/preload.cjs'),
      additionalArguments: ['--hs-match-overlay'],
      backgroundThrottling: false,
    },
  });
  try {
    const measured = new Promise(resolve => ipcMain.once('hs:match-layout', resolve));
    const fixture = {
      id: kind,
      kind,
      dark,
      window: { x: 0, y: 0, width: 950, height: 560 },
      ...(kind === 'arena'
        ? { phase: 'TICKET_ENTRY', active: true, entryRequired: true, cards: [], hotkey: 'Ctrl+Q' }
        : { phase: '备战', automatic: true, standby: true, deck: '标准', plan: { steps: [] }, operations: [], events: [] }),
    };
    ipcMain.once('hs:match-ready', ({ sender }) => sender.send('hs:match-data', fixture));
    await window.loadFile(path.join(process.argv[2] || path.join(project, 'frontend/dist'), 'index.html'));
    await measured;
    const sample = await window.webContents.capturePage({ x: 760, y: 400, width: 1, height: 1 });
    const bitmap = sample.getBitmap();
    assert.ok(bitmap.length >= 4, 'Electron captured a pixel');
    assert.equal(bitmap[3], 0, `The ${dark ? 'dark' : 'light'} overlay is transparent from its first paint`);
    const insideSidebar = await window.webContents.capturePage({ x: 28, y: 32, width: 1, height: 1 });
    assert.ok(insideSidebar.getBitmap()[3] > 0, 'The sidebar itself paints over the game');
    return await window.webContents.executeJavaScript(`(() => {
      const panel = document.querySelector('.match-hud');
      const sidebar = getComputedStyle(panel);
      const advice = panel.querySelector('.hud-advice');
      const adviceStyle = advice && getComputedStyle(advice);
      return {
        brand: panel.querySelector('header strong')?.textContent,
        logo: panel.querySelector('header img')?.getAttribute('src'),
        statusBadge: Boolean(panel.querySelector('header .hud-live')),
        metadata: Boolean(panel.querySelector('.hud-meta')),
        background: sidebar.backgroundColor,
        border: sidebar.borderColor,
        radius: sidebar.borderRadius,
        padding: sidebar.paddingInline,
        adviceRail: adviceStyle && [adviceStyle.borderInlineStartWidth, adviceStyle.borderInlineStartColor],
      };
    })()`);
  } finally {
    window.destroy();
  }
}

app.whenReady().then(async () => {
  for (const dark of [false, true]) {
    const ladder = await inspectOverlay(dark, 'match');
    const arena = await inspectOverlay(dark, 'arena');
    assert.deepEqual(arena, ladder, `Arena and ladder share the same sidebar chrome in the ${dark ? 'dark' : 'light'} theme`);
  }
  console.log('Arena and ladder sidebar styles match, with transparent first paint in both themes');
  app.exit(0);
}).catch(error => {
  console.error(error);
  app.exit(1);
});
setTimeout(() => {
  console.error('Timed out waiting for the Electron overlay');
  app.exit(2);
}, 15000).unref();
