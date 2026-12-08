import { describe, expect, it } from 'vitest';
import { extractDeviceProfile } from '../components/account-manager/har';

const URL = 'https://client.app.coc.10086.cn/biz-orange/LN/uamrandcodelogin/autoLogin?x=1';

function harWith(body: Record<string, unknown>, extraEntries: Array<Record<string, unknown>> = []) {
  return JSON.stringify({
    log: {
      entries: [
        ...extraEntries,
        {
          startedDateTime: '2026-12-08T09:49:00.000Z',
          request: {
            method: 'POST',
            url: URL,
            postData: { mimeType: 'application/json', text: JSON.stringify(body) },
          },
        },
      ],
    },
  });
}

describe('account HAR import', () => {
  it('extracts the autoLogin request and never requires the phone field', () => {
    const result = extractDeviceProfile(harWith({
      ak: 'device-ak',
      imei: 'oaid:unit',
      tel: '99999999999',
      xk: 'phone-xk',
    }));
    expect(result.fromHar).toBe(true);
    const parsed = JSON.parse(result.device) as Record<string, unknown>;
    expect(parsed).toMatchObject({ url: URL, xk: 'phone-xk' });
    expect(parsed.template).toMatchObject({ ak: 'device-ak', imei: 'oaid:unit' });
    expect(parsed.phone).toBeUndefined();
  });

  it('recovers the phone from a real tel field and keeps the newest autoLogin entry', () => {
    const older = {
      startedDateTime: '2026-12-08T09:00:00.000Z',
      request: {
        method: 'POST',
        url: URL,
        postData: { text: JSON.stringify({ tel: '13800000000', xk: 'old-xk' }) },
      },
    };
    const result = extractDeviceProfile(harWith({ tel: '13900000000', xk: 'new-xk' }, [older]));
    const parsed = JSON.parse(result.device) as Record<string, unknown>;
    expect(parsed.phone).toBe('13900000000');
    expect(parsed.xk).toBe('new-xk');
  });

  it('treats a non-HAR JSON device profile as-is', () => {
    const profile = '{"phone":"13800000000","xk":"unit-xk"}';
    expect(extractDeviceProfile(profile)).toEqual({ device: profile, fromHar: false });
  });

  it('reports a HAR without an autoLogin request', () => {
    const empty = JSON.stringify({ log: { entries: [] } });
    expect(() => extractDeviceProfile(empty)).toThrow(/autoLogin/);
  });
});
