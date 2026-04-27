/* Stealth overrides — inject via CDP trước khi page JS chạy.
   Dựa trên puppeteer-extra-plugin-stealth, adapted cho Chrome/nodriver. */

(() => {
  /* 1. navigator.webdriver — dùng Proxy để override kể cả khi non-configurable */
  try {
    Object.defineProperty(navigator, 'webdriver', {
      get: () => undefined,
      configurable: true,
    });
  } catch (_) {
    // Fallback: wrap navigator bằng Proxy
    const navProxy = new Proxy(navigator, {
      get(target, key) {
        if (key === 'webdriver') return undefined;
        const val = target[key];
        return typeof val === 'function' ? val.bind(target) : val;
      }
    });
    try { Object.defineProperty(window, 'navigator', { get: () => navProxy }); } catch (_) {}
  }

  /* 2. navigator.plugins — Chrome thật có nhiều plugin */
  const makePlugin = (name, filename, desc, mimeTypes) => {
    const plugin = Object.create(Plugin.prototype);
    Object.defineProperty(plugin, 'name',        { get: () => name });
    Object.defineProperty(plugin, 'filename',    { get: () => filename });
    Object.defineProperty(plugin, 'description', { get: () => desc });
    Object.defineProperty(plugin, 'length',      { get: () => mimeTypes.length });
    mimeTypes.forEach((mt, i) => {
      const mimeType = Object.create(MimeType.prototype);
      Object.defineProperty(mimeType, 'type',        { get: () => mt.type });
      Object.defineProperty(mimeType, 'suffixes',    { get: () => mt.suffixes });
      Object.defineProperty(mimeType, 'description', { get: () => '' });
      Object.defineProperty(mimeType, 'enabledPlugin',{ get: () => plugin });
      Object.defineProperty(plugin, i, { get: () => mimeType });
    });
    return plugin;
  };

  const plugins = [
    makePlugin('PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format',
      [{ type: 'application/pdf', suffixes: 'pdf' },
       { type: 'text/pdf',        suffixes: 'pdf' }]),
    makePlugin('Chrome PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format',
      [{ type: 'application/pdf', suffixes: 'pdf' },
       { type: 'text/pdf',        suffixes: 'pdf' }]),
    makePlugin('Chromium PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format',
      [{ type: 'application/pdf', suffixes: 'pdf' },
       { type: 'text/pdf',        suffixes: 'pdf' }]),
    makePlugin('Microsoft Edge PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format',
      [{ type: 'application/pdf', suffixes: 'pdf' },
       { type: 'text/pdf',        suffixes: 'pdf' }]),
    makePlugin('WebKit built-in PDF', 'internal-pdf-viewer', 'Portable Document Format',
      [{ type: 'application/pdf', suffixes: 'pdf' },
       { type: 'text/pdf',        suffixes: 'pdf' }]),
  ];

  Object.defineProperty(navigator, 'plugins', {
    get: () => {
      const arr = [...plugins];
      arr.__proto__ = PluginArray.prototype;
      Object.defineProperty(arr, 'item',   { value: (i) => arr[i] });
      Object.defineProperty(arr, 'namedItem', { value: (n) => arr.find(p => p.name === n) || null });
      Object.defineProperty(arr, 'refresh',   { value: () => {} });
      return arr;
    }
  });

  /* 3. navigator.languages */
  Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN', 'vi', 'en-US', 'en'] });

  /* 4. window.chrome — Chrome thật có object này */
  if (!window.chrome) {
    window.chrome = {
      app: { isInstalled: false, InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' }, RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' } },
      runtime: {
        OnInstalledReason: { CHROME_UPDATE: 'chrome_update', INSTALL: 'install', SHARED_MODULE_UPDATE: 'shared_module_update', UPDATE: 'update' },
        OnRestartRequiredReason: { APP_UPDATE: 'app_update', GC_UPDATE: 'gc_update', OS_UPDATE: 'os_update' },
        PlatformArch: { ARM: 'arm', ARM64: 'arm64', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
        PlatformNaclArch: { ARM: 'arm', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
        PlatformOs: { ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac', OPENBSD: 'openbsd', WIN: 'win' },
        RequestUpdateCheckStatus: { NO_UPDATE: 'no_update', THROTTLED: 'throttled', UPDATE_AVAILABLE: 'update_available' },
      }
    };
  }

  /* 5. Permissions API — automation trả về 'denied', thật trả về 'prompt' */
  const origQuery = window.Permissions && window.Permissions.prototype.query;
  if (origQuery) {
    window.Permissions.prototype.query = function(params) {
      return origQuery.call(this, params).then(result => {
        if (params.name === 'notifications') {
          Object.defineProperty(result, 'state', { get: () => 'prompt' });
        }
        return result;
      }).catch(() => ({ state: 'prompt' }));
    };
  }

  /* 6. WebGL vendor/renderer — hide "Google SwiftShader" (headless signal) */
  const getParamProto = WebGLRenderingContext.prototype.getParameter;
  WebGLRenderingContext.prototype.getParameter = function(param) {
    if (param === 37445) return 'Intel Inc.';         // UNMASKED_VENDOR_WEBGL
    if (param === 37446) return 'Intel Iris OpenGL Engine'; // UNMASKED_RENDERER_WEBGL
    return getParamProto.call(this, param);
  };
  if (window.WebGL2RenderingContext) {
    const getParam2Proto = WebGL2RenderingContext.prototype.getParameter;
    WebGL2RenderingContext.prototype.getParameter = function(param) {
      if (param === 37445) return 'Intel Inc.';
      if (param === 37446) return 'Intel Iris OpenGL Engine';
      return getParam2Proto.call(this, param);
    };
  }

  /* 7. iframe contentWindow.navigator.webdriver */
  const origAttach = HTMLIFrameElement.prototype.attachShadow;
  const origCreateElement = document.createElement.bind(document);

  /* 8. CDP source URL leak — Error stack không chứa "puppeteer" hay "nodriver" path */
  // (nodriver không để path trong stack, nhưng phòng thủ thêm)
  const origPrepareStack = Error.prepareStackTrace;
  if (origPrepareStack) {
    Error.prepareStackTrace = (err, stack) => {
      const clean = stack.filter(f => {
        const src = f.getFileName() || '';
        return !/(nodriver|puppeteer|playwright|selenium|webdriver)/i.test(src);
      });
      return origPrepareStack(err, clean);
    };
  }

  /* 9. window.cdc_* artifacts từ chromedriver — xoá nếu có */
  for (const key of Object.keys(window)) {
    if (/^cdc_/.test(key)) {
      try { delete window[key]; } catch (_) {}
    }
  }
})();
