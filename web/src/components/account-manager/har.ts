type JsonObject = Record<string, unknown>;

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readPostData(postData: unknown): JsonObject {
  if (!isObject(postData)) return {};
  let text = typeof postData.text === 'string' ? postData.text : '';
  if (text && String(postData.encoding || '').toLowerCase() === 'base64') {
    try {
      text = atob(text);
    } catch {
      return {};
    }
  }
  if (text) {
    try {
      const value = JSON.parse(text);
      if (isObject(value)) return value;
    } catch {
      if (text.includes('=')) {
        const params = new URLSearchParams(text);
        return Object.fromEntries(params.entries());
      }
    }
    return {};
  }
  const params = postData.params;
  if (Array.isArray(params)) {
    return Object.fromEntries(
      params
        .filter((item): item is JsonObject => isObject(item) && typeof item.name === 'string')
        .map((item) => [String(item.name), item.value == null ? '' : String(item.value)]),
    );
  }
  return {};
}

function autoLoginPath(url: string): boolean {
  try {
    return /\/autologin$/i.test(new URL(url).pathname.replace(/\/+$/, ''));
  } catch {
    return false;
  }
}

function phoneFrom(value: JsonObject): string {
  for (const key of ['phone', 'tel', 'cellNum']) {
    const candidate = value[key];
    if (typeof candidate === 'string' && /^1[3-9]\d{9}$/.test(candidate.trim())) {
      return candidate.trim();
    }
  }
  return '';
}

export function extractDeviceProfile(text: string): { device: string; fromHar: boolean } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error('文件不是有效的 JSON 或 HAR。');
  }
  if (!isObject(parsed) || !isObject(parsed.log) || !Array.isArray(parsed.log.entries)) {
    return { device: text, fromHar: false };
  }
  const candidates = parsed.log.entries
    .filter((entry): entry is JsonObject => isObject(entry) && isObject(entry.request))
    .map((entry) => {
      const request = entry.request as JsonObject;
      return {
        started: typeof entry.startedDateTime === 'string' ? entry.startedDateTime : '',
        url: typeof request.url === 'string' ? request.url : '',
        method: String(request.method || 'GET').toUpperCase(),
        body: readPostData(request.postData),
      };
    })
    .filter((item) => item.method === 'POST' && autoLoginPath(item.url))
    .sort((left, right) => left.started.localeCompare(right.started));

  for (let index = candidates.length - 1; index >= 0; index -= 1) {
    const item = candidates[index];
    if (!item) continue;
    const template = isObject(item.body.template) ? item.body.template : item.body;
    const xk = item.body.xk ?? template.xk;
    if (typeof xk !== 'string' || !xk.trim()) continue;
    const phone = phoneFrom(template);
    return {
      device: JSON.stringify({
        ...(phone ? { phone } : {}),
        url: item.url,
        xk: xk.trim(),
        template,
      }),
      fromHar: true,
    };
  }
  throw new Error('HAR 里没有找到含 xk 的 autoLogin 请求，请抓手机 APP 的登录请求再导出。');
}
