import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AccountAutomationCard } from '../components/AccountAutomationCard';

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const ACCOUNT = {
  id: 'a'.repeat(32),
  name: '主号',
  phone_masked: '138****0000',
  status: 'active',
  switches: { 'star-day': true, 'daily-gold': true, 'net-age': true },
};

describe('AccountAutomationCard', () => {
  afterEach(() => vi.restoreAllMocks());

  it('turns a single account off without touching the other timed modules', async () => {
    const calls: Array<Record<string, unknown>> = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/automation') {
        return jsonResponse({
          features: [
            { id: 'star-day', title: '星动日' },
            { id: 'daily-gold', title: '天天转金喜' },
            { id: 'net-age', title: '网龄惊喜礼' },
          ],
          accounts: [ACCOUNT],
        });
      }
      if (url === '/api/automation/switch') {
        calls.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);
        return jsonResponse({
          message: '星动日自动任务已关闭，仅手动可用',
          account: { ...ACCOUNT, switches: { ...ACCOUNT.switches, 'star-day': false } },
        });
      }
      return jsonResponse({});
    });

    render(<AccountAutomationCard />);

    expect(await screen.findByText('主号')).toBeInTheDocument();
    const switches = screen.getAllByRole('switch');
    expect(switches).toHaveLength(3);

    fireEvent.click(switches[0]!);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toEqual({ id: ACCOUNT.id, feature: 'star-day', enabled: false });
    expect(await screen.findByText(/已关闭/)).toBeInTheDocument();
    expect(screen.getAllByRole('switch')[0]).not.toBeChecked();
    expect(screen.getAllByRole('switch')[1]).toBeChecked();
  });

  it('shows the server message when the switch cannot be saved', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/automation') {
        return jsonResponse({ features: [{ id: 'star-day', title: '星动日' }], accounts: [ACCOUNT] });
      }
      return jsonResponse({ error: '账号已退出，请刷新账号列表。' }, 404);
    });

    render(<AccountAutomationCard />);
    fireEvent.click((await screen.findAllByRole('switch'))[0]!);
    expect(await screen.findByText('账号已退出，请刷新账号列表。')).toBeInTheDocument();
  });
});
